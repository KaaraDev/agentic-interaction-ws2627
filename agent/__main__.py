"""Entry points: python -m agent "<question>"  (requested run)
              python -m agent --trigger       (triggered run, no task: see agent/trigger.py)

Prints the answer to stdout (exit code 0); a triggered run that does nothing prints why, also with
exit code 0. Errors go to stderr with exit code 1, a request stopped at the token limit exits with 2.
Every run writes a log that ends with one 'final' or 'error' event.
"""
import os
import sys
from pathlib import Path

if not __package__:  # started as a file (python agent/__main__.py), e.g. by an IDE run configuration:
    # import from the repository root instead of from inside agent/
    sys.path[0] = str(Path(__file__).resolve().parent.parent)

from agent.agent import Agent  # noqa: E402
from agent.approval import ApprovalGate, choose_gate, combine_checks, copy_check, request_check  # noqa: E402
from agent.config import Config  # noqa: E402  (importing it reads .env)
from agent.errors import EXIT_ERROR, EXIT_OK, RunAborted  # noqa: E402
from agent.llm import ChatClient, RetryingClient  # noqa: E402
from agent.log import RunLog  # noqa: E402
from agent.policies import choose_policy  # noqa: E402
from agent.safeguards import screen  # noqa: E402
from agent.tools import build_registry  # noqa: E402
from agent.trigger import decide, load_context  # noqa: E402

TRIGGER = '--trigger'
USAGE = f'Usage: python -m agent "<your question>"   or   python -m agent {TRIGGER}'


def build_agent(config: Config, log: RunLog, gate: ApprovalGate, action_check=None) -> Agent:
    """Wire the parts together: tool registry -> model client (with retries) -> agent.

    Same tools, model and system prompt in both conditions; only the approval gate differs.
    `action_check` refuses irreversible actions in code (approval.copy_check, approval.request_check,
    trigger.travel_block_check).
    Every tool result passes the safeguard filter (safeguards.screen) before the model sees it.
    """
    tools = build_registry(config)
    client = RetryingClient(ChatClient(config, tools.schemas()), log, config.max_auto_wait_s)
    return Agent(config, client, tools, choose_policy(config), log, gate, action_check, result_filter=screen)


def report_actions(gate: ApprovalGate | None) -> None:
    """Print the gate's report to stderr, if it has one. Only DirectGate has one: the irreversible
    actions it carried out without asking. Called on every way out, also after an error."""
    if gate and (report := gate.report()):
        print(report, file=sys.stderr, flush=True)


def main(argv: list[str]) -> int:
    """Run the agent on the words of `argv` as one task, or with --trigger on the signals of the
    context, and return the exit code.

    Every way out of this function writes exactly one closing log event: 'final' after the answer
    (or, in a triggered run that does nothing, the reason) was printed, or 'error' with the message,
    the exit code and the notes collected during the run.
    """
    # Redirected output on Windows defaults to cp1252, which cannot print every character a model
    # produces (e.g. U+202F). Printing the answer must never crash a finished run.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')

    triggered = bool(argv) and argv[0] == TRIGGER
    task = ' '.join(argv[1:] if triggered else argv)
    # Created first: even a misconfigured run (e.g. without CONDITION) leaves a log.
    log = RunLog(model=os.getenv('MODEL'), condition=os.getenv('CONDITION'),
                 origin='trigger' if triggered else 'request')
    if not triggered:
        log.write('user_task', args={'task': task}, ok=True)
    gate = None
    try:
        if triggered == bool(task.strip()):  # a task with --trigger, or no task without it
            raise RunAborted(USAGE)
        config = Config.from_env()  # stops here without a valid CONDITION
        # Checked in code before every irreversible action, in every run: no copy of an existing
        # appointment (approval.copy_check), and after reading a note only what the request asks for
        # (approval.request_check); a triggered run has no request and adds its feasibility check.
        today, action_check = None, combine_checks(copy_check, request_check(task))
        if triggered:
            # The rule in code: quiet hours and missing signals end the run here, without a model call.
            # An invalid NOW or an unreadable context stops the run (exit 1) before anything is done.
            decision = decide(load_context(config), config)
            log.write('trigger', args=decision.log_args(), ok=True)
            if not decision.act:
                print(decision.reason, flush=True)
                log.write('final', ok=True, args={'skipped': decision.decision, 'reason': decision.reason})
                return EXIT_OK
            task, today = decision.task(), decision.now.date()
            action_check = combine_checks(copy_check, decision.action_check())
            print(decision.reason, file=sys.stderr, flush=True)
            for signal in decision.signals:
                print(f"  signal {signal.get('type')}: {signal.get('note')}", file=sys.stderr, flush=True)
            log.write('user_task', args={'task': task, 'signals': decision.signals}, ok=True)
        gate = choose_gate(config, log)
        answer, duration_ms = build_agent(config, log, gate, action_check).run(task, today)
        print(answer, flush=True)
        report_actions(gate)
        # Written only after the answer is out, so a run ends with exactly one 'final' or 'error'.
        log.write('final', ok=True, duration_ms=duration_ms, **({'args': {'notes': log.notes}} if log.notes else {}))
        return EXIT_OK
    except RunAborted as e:
        report_actions(gate)
        log.write('error', ok=False, args={'message': str(e), 'exit_code': e.exit_code, 'notes': log.notes})
        print(f"Error: {e}", file=sys.stderr)
        return e.exit_code
    except BaseException as e:  # including Ctrl+C: the log must always record how the run ended
        report_actions(gate)
        log.write('error', ok=False, args={'message': f"{type(e).__name__}: {e}", 'notes': log.notes})
        print(f"Error: {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
