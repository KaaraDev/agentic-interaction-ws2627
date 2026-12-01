# agentic-interaction-ws2627

Day and travel planning agent: the model calls tools on the mock data as many times as the task
needs, and then answers. The read tools only read; `create_appointment` is the one action with an
effect (it writes to `var/calendar.jsonl`). How that action is approved depends on the study
condition (`CONDITION=preview` or `direct`, see [Conditions](#conditions-preview-and-direct)).

| Tool | Endpoint under `DATA_BASE_URL` | Arguments |
|---|---|---|
| `get_calendar_day` | `calendar/{day}.json` | `day` |
| `get_weather` | `weather/{city}/{day}.json` | `city`, `day` |
| `get_connections` | `transit/{origin}/{destination}/{day}.json` | `origin`, `destination`, `day` |
| `create_appointment` | writes one line to `var/calendar.jsonl` (local, not committed) | `day`, `start`, `end`, `title`, optional `location` |

Days are `YYYY-MM-DD`, cities the slugs `ulm` and `muenchen` (`munich` / `München` are mapped to
`muenchen`). Any other city, e.g. Berlin, is passed on as asked and gets a "no data for this city"
result; the schema deliberately has no city `enum`, since that made the model fetch Ulm's weather
for a question about Berlin. HTTP 404 means
*no data*: the tool returns an explicit "no data … do not guess" result instead of failing, so the
agent says that there is no data rather than, e.g., reading a missing forecast as "no rain".

Whether a train fits the user's day is computed in code, not by the model: `get_connections` checks
every connection against the calendar of that day (`agent/tools/schedule.py`: overlaps, where the
user is before departure, whether the next appointment can still be reached) and returns `fits`,
`conflicts` and `warnings` per connection. The model only reports that result, and an answer that
mentions a conflicting train without saying so is sent back (see below).
See [TOOLS.md](TOOLS.md) for the fact sheet (effect and reversibility of every tool, check rules).

## Setup

Python 3.11 or newer.

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Create a `.env` file (never commit it). Environment variables take precedence over `.env`.

```
OPENAI_BASE_URL=https://api.groq.com/openai/v1
MODEL=openai/gpt-oss-20b
OPENAI_API_KEY=<your Groq key>
DATA_BASE_URL=https://jhbelz.github.io/agentic-interaction-data/v1
```

`CONDITION` is required as well (`preview` or `direct`); it is meant to be set per run (see below).

## Run

From the repository root, always with a condition:

```bash
CONDITION=preview python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
CONDITION=direct  python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
CONDITION=direct  python -m agent "How do I get to Munich on 29 Oct 2026, and do I need an umbrella?"
```

PowerShell:

```powershell
$env:CONDITION = 'preview'; python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
$env:CONDITION = 'direct';  python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
```

The answer is printed to standard output (exit code 0). Without `CONDITION`, or with any other
value, the agent does not run: it stops with an error message (exit code 1).

## Conditions: preview and direct

The two conditions of the study. Nothing else differs between them: both use the same system
prompt, the same tools, the same model and the same agent loop. The condition is not in the system
prompt, so the model never learns which one it runs in; only the approval step in the loop
(`agent/approval.py`, called from `Agent._run_tools`) behaves differently.

- **Irreversible tools** are defined in one place: `IRREVERSIBLE_TOOLS` in `agent/approval.py`
  (currently `create_appointment`; the agent has no tool to delete an appointment again). The
  approval step decides on these tools only; reading tools always run without asking.
- **`CONDITION=preview`**: before a step that contains an irreversible action runs, the plan of
  that step is shown (every call, marked "runs without asking" or "needs your approval"). Then the
  agent asks before every irreversible action, one at a time: `... [y/N]`. Only `y`/`yes`
  (`j`/`ja`) approves; `n`, anything else or no input (Enter, closed stdin) means *not approved*.
  `var/calendar.jsonl` is written only after a yes. `AUTO_APPROVE=1` approves without asking.
- **`CONDITION=direct`**: everything runs without asking; after the answer, a report lists every
  irreversible action that was carried out.
- **Denial**: the action is not carried out; the model receives "not approved, nothing was changed,
  do not retry" as the tool result, keeps planning and answers; the run ends normally (exit code 0)
  and nothing is added to `var/calendar.jsonl`.
- An action with invalid arguments (e.g. end before start) is not asked about: the model gets the
  error back and can correct it.
- Plan, questions and report go to standard error; standard output only carries the answer.

```bash
echo y | CONDITION=preview python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
echo n | CONDITION=preview python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
AUTO_APPROVE=1 CONDITION=preview python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
```

`create_appointment` appends one JSON line per appointment to `var/calendar.jsonl` in the repository
folder, with the fields of the mock appointments (`id`, `date`, `start`, `end`, `all_day`, `title`,
`location`). `var/` is in `.gitignore`. The mock data stay unchanged, and calendar lookups still
read only from the mock data, so a created appointment does not show up in `get_calendar_day`.

**Amershi et al. (2019).** Our approval dialog violates G9 (*support efficient correction*): the
user can only accept or reject the proposed appointment, so changing just its time or title means
saying no and starting a new request. It also violates G16 (*convey the consequences of user
actions*): the question does not say that the agent cannot undo the entry once it is written, nor
does it show whether the new appointment collides with existing ones.

## Code structure

```
agent/
  __main__.py     entry point: runs the agent, prints the answer, logs how the run ended, exit code
  config.py       settings from the environment / .env (Config)
  agent.py        the agent loop (Agent): model call -> tools -> ... -> answer
  llm.py          HTTP client for the OpenAI-compatible endpoint (ChatClient) and retries (RetryingClient)
  tools/
    base.py       Tool, ToolRegistry: tools describe themselves to the model and are run by name
    data.py       shared data access: fetch_json (404 -> None), iso_day, city_slug
    calendar.py   get_calendar_day
    appointments.py create_appointment (writes var/calendar.jsonl)
    weather.py    get_weather
    transit.py    get_connections (with the calendar check of every connection)
    schedule.py   check_connection(): does a connection fit the appointments of the day?
    __init__.py   build_registry(): the tools the agent gets (a new tool is added here)
  approval.py     IRREVERSIBLE_TOOLS and the approval step: PreviewGate (asks) / DirectGate (reports)
  policies.py     what to do at the token limit: ask the user (AskUser) or wait (WaitAlone)
  guards.py       checks on an answer before it is accepted (no unfetched days, no unknown trains,
                  no hidden calendar conflicts, answer in the language of the question)
  prompts.py      all texts sent to the model
  log.py          JSONL run log (RunLog)
  errors.py       exceptions and exit codes
```

One run, as the modules hand it on:

```
__main__.main(task)
  RunLog()                     created first, so even a failed start leaves a log
  Config.from_env()            stops here without a valid CONDITION (exit 1)
  choose_gate()                PreviewGate (preview) or DirectGate (direct)
  Agent.run(task)              loop, at most MAX_STEPS model calls:
    RetryingClient.complete()    model call (short rate-limit waits and retries inside)
    tool calls?  -> Agent._run_tools():
                      ToolRegistry.describe()  each call in words; invalid calls get their error back
                      gate.show_plan()         preview: plan of a step with an irreversible call
                      gate.approve()           preview: [y/N] per irreversible call
                      ToolRegistry.execute()   run it; every problem becomes an error result
    text answer? -> Agent._accept_answer():    guards; an answer that fails one goes back to the model
  print answer, gate.report()  direct: list of irreversible actions carried out
  log 'final' or 'error'       exactly one per run
```

## Agent loop

The agent calls the model repeatedly (one model call = one step) and executes the requested tools
until the model answers without a tool call. At most `MAX_STEPS` steps (default 30, so that a
question about all 14 mock days works even if the model fetches one day per step); hitting the
limit ends the run as an error (exit code 1, `error` event in the log).

Errors in a single step do not abort the run:

- a failing tool, invalid or missing arguments, or an unknown tool are reported back to the model
  as the tool result, so it can react;
- transient model errors (5xx, network, unparseable model output or garbled tool calls) are
  retried up to 3 times; if the model keeps producing garbled output, it is told so and asked
  again;
- an empty or cut-off answer is not accepted as a result: the model is told which days it has
  fetched so far and continues (it is not pushed to answer, which would make it invent data);
- an answer in the wrong language (English or German, recognised from common function words) is
  sent back once to be rewritten; the reminder sent with each request names the language explicitly;
- an answer that talks about a day for which no tool fetched data (dates are recognised in German,
  English and ISO notation), or that names a train (e.g. `ICE 596`) that neither a tool result nor
  the question contains, or that mentions a train the calendar check marked as not fitting without
  saying so (negations like "doesn't conflict" do not count as saying so), is not accepted either: the model is told to fetch the data / use only returned connections
  (at most twice per run, so the run still ends). This is a safety net, not a proof: it only sees
  dates and train numbers the answer names explicitly, and does not check the answer against the
  question.

### Token limit (Groq free tier, 8,000 tokens/minute)

By default the agent handles the limit on its own, so every run ends without any input:

- it waits for the limit to reset (shown on stderr) and continues the same conversation, so the
  final answer covers the whole request;
- all waits of a run together may take up to `MAX_UNATTENDED_WAIT_S` (default 600 s). Beyond that
  the run ends with exit code 2, the endpoint's explanation of the limit and the partial results.

Asking the user instead is optional, via `ASK_ON_RATE_LIMIT`:

- `never` (default): wait as described above;
- `always`: at every longer pause (more than `MAX_AUTO_WAIT_S`, default 10 s) the results gathered
  so far are shown and the user is asked whether the rest should be processed. On `y` the agent
  waits and continues, on `n` (or no input) the run ends with exit code 2 and the partial results;
- `auto`: ask only when started in a terminal, otherwise wait.

Keeping token use low (every step sends the whole conversation again):

- the model is asked to request all days it needs in one step instead of one day per step;
- tool results only contain what an answer needs (no ids, no repeated dates, no empty fields);
- the model's reasoning is not sent back in later steps;
- once tool results are in the conversation, each request ends with a short reminder to answer in
  the language of the question (it is not stored in the history, so it is sent only once per request);
- for gpt-oss models `REASONING_EFFORT=low` is sent (reasoning counts as output); set it empty
  to disable. `MAX_COMPLETION_TOKENS` (default 1536) only caps runaway output.
- If an endpoint rejects one of these optional parameters (HTTP 400 naming it), the request is
  sent again without it (`max_completion_tokens` falls back to `max_tokens`).

### Exit codes

`0` answer, `1` error (including step limit), `2` stopped at the token limit with a partial result.

## Logs

Each run writes its own JSONL file to `logs/` (not committed) with the fields
`ts`, `run_id`, `event` (`user_task`, `tool_call`, `tool_result`, `final`, `error`),
`tool`, `args`, `ok`, `model`, `duration_ms` and `condition` (on every line, as set in the
environment). In `preview`, each irreversible action adds `approval_request` followed by
`approval_granted` or `approval_denied` (with `args.auto: true` under `AUTO_APPROVE=1`). Every run ends with exactly one `final`
(success, written after the answer was printed) or `error` event, so the log shows how the run
ended. Rate-limit waits, retries, nudges and the tokens used by the run are listed in
`args.notes` of that last event.

## Exercises

Where each exercise lives in this repository, and a task to check it with (set `CONDITION` first).

| Exercise | What it added | Where | Check with |
|---|---|---|---|
| UE01 First tool call | calendar tool, config from `.env`, JSONL run log | `tools/calendar.py`, `config.py`, `log.py` | `python -m agent "Was steht am 29.10.2026 im Kalender?"` |
| UE02 Delegation boundary | role play, which actions may run alone and which need approval | [DELEGATION.md](DELEGATION.md) | — |
| UE03 Agent loop | many steps per run, step limit as error, robust to failing steps | `agent.py`, `llm.py`, `policies.py`, `guards.py` | `python -m agent "What is on 29 Oct 2026 and on 30 Oct 2026?"` |
| UE04 Two more tools | weather, train connections, calendar check, no invented values | `tools/weather.py`, `tools/transit.py`, `tools/schedule.py`, [TOOLS.md](TOOLS.md) | `python -m agent "How do I get to Munich on 29 Oct 2026, and do I need an umbrella?"` |
| UE05 Preview and direct | `create_appointment`, `IRREVERSIBLE_TOOLS`, the two conditions | `tools/appointments.py`, `approval.py` | `python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."` |
