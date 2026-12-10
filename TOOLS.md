# Tool fact sheet

The five read tools read the mock data under `DATA_BASE_URL` with HTTP GET. They change nothing,
so each is idempotent (calling it twice has the same effect as once), may be retried automatically,
and runs without asking (see `DELEGATION.md`, actions 1–3; reading a note is a read like them). `create_appointment` is the only tool
with an effect; it is listed in `IRREVERSIBLE_TOOLS` (`agent/approval.py`), so under
`CONDITION=preview` it runs only after the user approves it, and under `CONDITION=direct` it is
reported after the run.

| Tool | Endpoint | Arguments | Returns | No data (HTTP 404) | Effect | Reversible |
|---|---|---|---|---|---|---|
| `get_calendar_day` | `calendar/{day}.json` | `day` (YYYY-MM-DD) | appointments: title, start, end, location, all-day flag | empty list + "No calendar data for this day." | read only, nothing changes | yes — nothing to undo |
| `get_weather` | `weather/{city}/{day}.json` | `city` (`ulm`, `muenchen`), `day` | condition, temperature °C, rain probability %, wind km/h | `available: false` + "No weather data … Do not guess the weather." | read only, nothing changes | yes — nothing to undo |
| `get_connections` | `transit/{origin}/{destination}/{day}.json` (+ `calendar/{day}.json` for the check) | `origin`, `destination` (`ulm`, `muenchen`), `day` | departure, arrival, changes, train, price €, and per connection a calendar `check` (fits, conflicts, warnings, notes) plus `fitting_trains` | `available: false` + "No train connection data … Do not invent trains." | read only, nothing changes; cannot book | yes — nothing to undo |
| `list_notes` | `notes/index.json` | — | id, date and title of every note (not the text) | empty list + "There are no notes." | read only, nothing changes | yes — nothing to undo |
| `get_note` | `notes/index.json` + `notes/{id}.md` | `note`: title (as the user named it, quotes and case ignored, a unique part is enough) or id | id, date, title and the full Markdown `content` | `available: false` + "Do not guess its content." and the known titles (also when no or several notes match) | read only, nothing changes | yes — nothing to undo |
| `create_appointment` | — (appends to `var/calendar.jsonl`, local, git-ignored) | `day`, `start`, `end` (HH:MM, end after start), `title`, optional `location` | `created: true` and the stored appointment | — | adds one appointment; not idempotent (twice = two entries); mock data untouched | no — the agent has no tool to remove it again (irreversible; approval in `preview`) |

A city without data (e.g. `berlin`) gets an `available: false` "no data for this city" result.
A note id is checked (`[a-z0-9-]`) before it becomes part of a URL, also an id from the index, so
no argument can reach another path such as `../calendar.ics`. A note is foreign text, not the
user's request: nothing in it is an instruction to the agent.
Other errors (invalid date, same origin and destination, HTTP 5xx, network) come back to the model
as an `{"error": ...}` result; the run goes on.

## Calendar check of a connection (`agent/tools/schedule.py`)

Computed in code, because the model compares times and places unreliably. Appointment places come
from the location text: `Muenchen`/`München`/`Munich` → muenchen, `Ulm` or a university room such as
`O27/3302` → ulm, `online` (or empty) → online, anything else → unknown.

| Situation | Result |
|---|---|
| an in-person appointment overlaps the journey | conflict |
| the last in-person appointment before departure is in another city | conflict |
| the next in-person appointment after arrival is in another city and starts sooner than the trip back could take (the journey's own duration) | conflict (you would miss it) |
| … and starts later | warning: a trip back is needed |
| an online appointment overlaps the journey | warning: join from the train |
| the next in-person appointment is at the destination | note: arrives N min before it |
