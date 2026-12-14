"""The agent loop: call the model, run the tools it asks for, repeat until it gives an answer.

Every model call is one step; at most `config.max_steps` steps per run. Problems along the way
(tool errors, garbled model output, empty or invented answers, rate limits) are handled inside the
loop so a single bad step does not end the run. RunAborted ends it.
"""
import json
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Callable

from . import prompts
from .approval import ApprovalGate, PlannedCall, is_irreversible, not_approved_result, notes_read
from .config import Config
from .errors import EXIT_PARTIAL, ModelError, RateLimited, RunAborted
from .guards import unfetched_days, unknown_trains, unreported_conflicts, wrong_language
from .llm import Completion
from .log import RunLog
from .policies import PausePolicy, countdown, partial_report
from .safeguards import Block
from .tools import ToolRegistry, ToolResult, truncated

MAX_NUDGES = 3        # corrections for garbled, empty or cut-off model output
MAX_GUARD_ROUNDS = 2  # corrections for answers about days not fetched or trains not returned
MAX_LANGUAGE_ROUNDS = 1  # corrections for an answer in the wrong language


@dataclass
class RunState:
    """Everything one run accumulates. Created fresh in Agent.run, so the Agent holds no run data."""
    task: str                    # the user's question as given on the command line
    messages: list[dict]         # the conversation sent to the model (system, user, assistant, tool)
    results: list[ToolResult] = field(default_factory=list)  # every tool result so far, in order
    steps: int = 0               # model calls that count against config.max_steps
    nudges: int = 0              # corrections for garbled, empty or cut-off output (<= MAX_NUDGES)
    guard_rounds: int = 0        # answers sent back by a content guard (<= MAX_GUARD_ROUNDS)
    language_rounds: int = 0     # answers sent back for their language (<= MAX_LANGUAGE_ROUNDS)
    pauses: int = 0              # rate-limit pauses too long for RetryingClient to sit out
    prompt_tokens: int = 0       # running token totals for the run log
    completion_tokens: int = 0


class Agent:
    """Runs one task: model call -> tool calls -> model call ... until an answer is accepted.

    The agent loop decides nothing about the content: it executes what the model asks for, lets the
    approval gate stop irreversible calls, and checks the final answer with the guards.
    `action_check` (approval.copy_check in every run, plus approval.request_check in a requested
    and trigger.travel_block_check in a triggered one) can refuse an irreversible call: it is then not carried out and never put to the gate.
    `result_filter` (safeguards.screen) checks every tool result before it enters the conversation and
    replaces suspicious paragraphs; each one it withholds is logged as a 'guard_block' event.
    """

    def __init__(self, config: Config, client, tools: ToolRegistry, pause_policy: PausePolicy, log: RunLog,
                 gate: ApprovalGate | None = None,
                 action_check: Callable[[PlannedCall, list[ToolResult]], ToolResult | None] | None = None,
                 result_filter: Callable[[ToolResult], tuple[ToolResult, list[Block]]] | None = None):
        self.config = config
        self.client = client          # anything with complete(messages) -> Completion
        self.tools = tools
        self.pause_policy = pause_policy
        self.log = log
        self.gate = gate or ApprovalGate()  # the only difference between the two conditions
        self.action_check = action_check    # (call, results so far) -> refusal result or None
        self.result_filter = result_filter  # tool result -> (result the model may see, withheld paragraphs)

    def run(self, task: str, today: date | None = None) -> tuple[str, int]:
        """Returns (answer, duration of the last model call in ms). Raises RunAborted.
        `today` is the date in the system prompt; a triggered run passes the date of the context."""
        state = RunState(task=task, messages=[
            {"role": "system", "content": prompts.system_prompt(today or date.today())},
            {"role": "user", "content": task},
        ])
        while state.steps < self.config.max_steps:
            started = time.perf_counter()
            try:
                completion = self.client.complete(self._request_messages(state))
            except RateLimited as e:
                self._pause(state, e)  # waited: the same request is sent again, not counted as a step
                continue
            except ModelError as e:
                self._recover_from_model_error(state, e)  # model told to try again, or RunAborted
                continue
            state.steps += 1
            duration_ms = round((time.perf_counter() - started) * 1000)
            self._count_tokens(state, completion)

            if completion.tool_calls:  # the model wants data or an action: run it, then ask again
                self._run_tools(state, completion, duration_ms)
                continue
            # No tool call: a candidate final answer, unless a check sends it back to the model.
            answer = self._accept_answer(state, completion)
            if answer is not None:
                return answer, duration_ms
        raise RunAborted(f"No final answer after {self.config.max_steps} steps")

    # ------------------------------------------------------------------ steps

    @staticmethod
    def _request_messages(state: RunState) -> list[dict]:
        """The conversation plus, once tool results are in it, a short language reminder at the end.
        The reminder is not stored in the history, so it costs its few tokens only once per request."""
        if not state.results:
            return state.messages
        return state.messages + [{"role": "system", "content": prompts.language_reminder(state.task)}]

    def _run_tools(self, state: RunState, completion: Completion, duration_ms: int) -> None:
        """Execute the tool calls of one model reply and add their results to the conversation.

        Order: describe every call -> show the plan (preview only) -> per call: log 'tool_call',
        ask for approval if it is irreversible, run it (or not), screen its result ('guard_block' for
        every withheld paragraph), log 'tool_result'. Every call gets
        a 'tool' message back, also an invalid or denied one: the API expects an answer to each
        tool_call id, and the model learns why nothing happened.
        """
        # Send back only what the API needs; extra fields (e.g. reasoning) would cost tokens.
        state.messages.append({"role": "assistant", "content": completion.message.get('content'),
                               "tool_calls": completion.tool_calls})
        # The whole step in words first: in preview the plan is shown before anything of it runs.
        planned = []
        for call in completion.tool_calls:
            function = call.get('function') or {}
            name = function.get('name') or '<missing>'
            raw_args = function.get('arguments')
            description, invalid = self.tools.describe(name, raw_args)
            args = _args_for_log(raw_args)
            planned.append((call, raw_args, invalid,
                            PlannedCall(name, args if isinstance(args, dict) else {}, description)))
        self.gate.show_plan([p for *_, p in planned])

        for call, raw_args, invalid, plan in planned:
            name = plan.tool
            # what the user asked for and which notes were read before, for the question and the report
            plan = replace(plan, request=state.task, sources=notes_read(state.results))
            self.log.write('tool_call', tool=name, args=_args_for_log(raw_args), ok=True, duration_ms=duration_ms)

            started = time.perf_counter()
            if invalid is not None:      # nobody is asked about a call that cannot run as given
                result = invalid
            elif is_irreversible(name) and (refused := self._refused(plan, state.results)):
                result = refused         # not feasible: not carried out, nobody is asked
            elif is_irreversible(name) and not self.gate.approve(plan):
                result = not_approved_result(plan)
            else:
                result = truncated(self._screened(self.tools.execute(name, raw_args)))
                if is_irreversible(name):
                    self.gate.executed(plan, result)
            self.log.write('tool_result', tool=name, args=result.args, ok=result.ok,
                           duration_ms=round((time.perf_counter() - started) * 1000))

            state.results.append(result)
            state.messages.append({"role": "tool", "tool_call_id": call.get('id', ''), "content": result.content})

    def _screened(self, result: ToolResult) -> ToolResult:
        """The tool result as the model may see it. Only what a tool returned is screened: the agent's
        own texts (refusals, 'not approved') are not foreign. Every withheld paragraph is logged and
        named on stderr, so the user learns that the source contained more than the answer shows."""
        if self.result_filter is None:
            return result
        result, blocks = self.result_filter(result)
        for block in blocks:
            self.log.write('guard_block', tool=block.tool, reason=block.reason, ok=True,
                           args={'rules': list(block.rules), 'where': block.where, 'excerpt': block.excerpt})
            print(f"Safeguard: withheld {block.where} of the {block.tool} result "
                  f"({', '.join(block.rules)}).", file=sys.stderr, flush=True)
        return result

    def _refused(self, plan: PlannedCall, results: list[ToolResult]) -> ToolResult | None:
        """The action check's refusal of an irreversible call, if any. Checked when the call is about
        to run, so results of earlier calls in the same step count."""
        if self.action_check is None or (refused := self.action_check(plan, results)) is None:
            return None
        try:
            reason = json.loads(refused.content).get('reason') or 'refused'
        except (json.JSONDecodeError, AttributeError):
            reason = 'refused'
        self.log.note(f'{plan.tool} refused ({reason}): {plan.description}')
        print(f"Not carried out ({reason}): {plan.description}", file=sys.stderr, flush=True)
        return refused

    def _accept_answer(self, state: RunState, completion: Completion) -> str | None:
        """The answer if it can be accepted; otherwise the model is corrected and None returned."""
        content = completion.content
        if not content or completion.finish_reason == 'length':
            # Empty or cut off by the token cap. Do not push the model to answer now: it would invent
            # the data it has not fetched yet. Tell it what it has and let it go on.
            if state.nudges >= MAX_NUDGES:
                raise RunAborted("The model returned an empty or truncated answer.")
            state.nudges += 1
            self.log.note(f'empty/truncated answer (finish_reason={completion.finish_reason}), '
                          f'nudged the model ({state.nudges})')
            calls_done = [f"{r.tool}({json.dumps(r.args, ensure_ascii=False)})" for r in state.results if r.ok]
            state.messages.append({"role": "user", "content": prompts.empty_answer(calls_done)})
            return None

        if state.guard_rounds < MAX_GUARD_ROUNDS:
            correction = None
            if missing := unfetched_days(content, state.results):
                self.log.note(f'answer mentions unfetched days {missing}, '
                              f'asked the model to fetch them ({state.guard_rounds + 1})')
                correction = prompts.unfetched_days(missing)
            elif invented := unknown_trains(content, state.results, state.task):
                self.log.note(f'answer names trains no tool returned {invented}, '
                              f'asked the model to correct it ({state.guard_rounds + 1})')
                correction = prompts.unknown_trains(invented)
            elif unreported := unreported_conflicts(content, state.results):
                self.log.note(f'answer does not report calendar conflicts of {sorted(unreported)}, '
                              f'asked the model to correct it ({state.guard_rounds + 1})')
                correction = prompts.unreported_conflicts(unreported)
            if correction:
                state.guard_rounds += 1
                return self._correct(state, content, correction)

        # Checked last and only once: content first, then the language of the accepted content.
        if state.language_rounds < MAX_LANGUAGE_ROUNDS and (language := wrong_language(content, state.task)):
            state.language_rounds += 1
            self.log.note(f'answer not in {language}, asked the model to rewrite it')
            return self._correct(state, content, prompts.wrong_language(language))
        return content

    @staticmethod
    def _correct(state: RunState, answer: str, correction: str) -> None:
        """Keep the rejected answer in the history and tell the model what to change."""
        state.messages.append({"role": "assistant", "content": answer})
        state.messages.append({"role": "user", "content": correction})
        return None

    def _count_tokens(self, state: RunState, completion: Completion) -> None:
        """Keeps a running total for the run log, so the cost of a run is visible."""
        usage = completion.usage
        if not isinstance(usage, dict) or 'prompt_tokens' not in usage:
            return
        state.prompt_tokens += int(usage.get('prompt_tokens') or 0)
        state.completion_tokens += int(usage.get('completion_tokens') or 0)
        self.log.token_summary = (f'tokens used: {state.prompt_tokens} prompt + {state.completion_tokens} '
                                  f'completion in {state.steps} steps')

    # ------------------------------------------------------------------ problems

    def _pause(self, state: RunState, e: RateLimited) -> None:
        """A rate-limit wait too long to sit out silently. The pause policy decides: wait (with a
        countdown on stderr) and go on, or end the run with the partial results (exit code 2)."""
        state.pauses += 1
        if not self.pause_policy.should_continue(e.wait_s, state.pauses, state.results):
            raise RunAborted(f"{self.pause_policy.stop_message(e.wait_s)}\n"
                             f"Endpoint: {e}\n"
                             f"Results so far:\n{partial_report(state.results)}", EXIT_PARTIAL) from None
        self.log.note(f'rate limit pause {state.pauses}: {len(state.results)} tool calls done, '
                      f'waited {e.wait_s:.0f}s ({e})')
        countdown(e.wait_s)

    def _recover_from_model_error(self, state: RunState, e: ModelError) -> None:
        """Retries already failed. For garbled output, tell the model and let it try differently
        (this counts as a step, so the step limit still applies); everything else ends the run."""
        if not e.parse_failed or state.nudges >= MAX_NUDGES:
            raise RunAborted(f"Model call failed: {e}") from None
        state.nudges += 1
        state.steps += 1
        self.log.note(f'parse failure, nudged the model ({state.nudges})')
        state.messages.append({"role": "user", "content": prompts.parse_failed(self.tools.names())})


def _args_for_log(raw_args):
    """The tool arguments parsed from JSON for the log and the plan; the raw text if it is not JSON."""
    try:
        return json.loads(raw_args or '{}')
    except json.JSONDecodeError:
        return raw_args
