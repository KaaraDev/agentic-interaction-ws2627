"""Run log: one JSONL file per run in logs/, one line per event.

Events (interface specification): user_task, tool_call, tool_result, final, error; in the preview
condition also approval_request followed by approval_granted or approval_denied; a run started with
--trigger begins with a 'trigger' event (time, quiet hours, signals, decision). A 'guard_block' event
(between tool_call and tool_result) records a paragraph the safeguard filter withheld from a tool
result: tool, reason, and in args the rules that fired, where it was and its first characters.
Fields: ts, run_id, event, tool, args, ok, model, duration_ms, and on every line condition and
origin ('request' for python -m agent "<task>", 'trigger' for python -m agent --trigger).
"""
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent.parent / 'logs'


class RunLog:
    """Writes the events of one run to logs/<YYYYMMDD-HHMMSS>_<run_id>.jsonl.

    The file is opened for every event, so the log is complete up to the last event written even if
    the process is killed. Nothing is ever printed; the log is for checking a run afterwards.
    """

    def __init__(self, model: str | None, condition: str | None = None, log_dir: Path = LOG_DIR,
                 origin: str = 'request'):
        self.model = model
        self.condition = condition  # as set in the environment, even if invalid (then the run stops)
        self.origin = origin        # 'request' (a task was given) or 'trigger' (started by --trigger)
        self.run_id = uuid.uuid4().hex[:8]
        log_dir.mkdir(exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        self.path = log_dir / f'{stamp}_{self.run_id}.jsonl'
        # Waits, retries and nudges are no events of their own (the specification fixes the event
        # names); they are collected here and written into the args of the final / error event.
        self._notes: list[str] = []
        self.token_summary: str | None = None  # running total, replaced after every model call

    def note(self, text: str) -> None:
        """Remember something that is not an event of its own (a wait, a retry, a nudge, a guard)."""
        self._notes.append(text)

    @property
    def notes(self) -> list[str]:
        """All notes, plus the token total of the run if the endpoint reported usage."""
        return self._notes + ([self.token_summary] if self.token_summary else [])

    def write(self, event: str, **fields) -> None:
        """Append one event; `fields` are the other spec fields (tool, args, ok, duration_ms)."""
        entry = {
            'ts': datetime.now(timezone.utc).isoformat(),
            'run_id': self.run_id,
            'event': event,
            'model': self.model,
            'condition': self.condition,
            'origin': self.origin,
            **fields,
        }
        with open(self.path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(entry, ensure_ascii=False) + '\n')
