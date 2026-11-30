"""Appointment tool: adds one appointment to the local calendar file var/calendar.jsonl.

The only tool with an effect. It never touches the mock data; get_calendar_day still reads only
from there. One JSON line per appointment, with the same fields as the mock appointments.
"""
import json
import re
import uuid
from datetime import date
from pathlib import Path

from ..errors import ToolError
from .base import Tool
from .data import iso_day, to_json

NAME = 'create_appointment'
CALENDAR_FILE = Path(__file__).resolve().parents[2] / 'var' / 'calendar.jsonl'
_TIME = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')


def _hhmm(value, field: str) -> str:
    """The time as HH:MM ('9:05' -> '09:05'); raises ToolError if it is no 24-hour time."""
    match = _TIME.match(str(value or '').strip())
    if not match:
        raise ToolError(f"Invalid {field} time {value!r}, expected HH:MM (24-hour clock).")
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def _appointment(day, start, end, title, location='') -> dict:
    """The appointment as it is stored; raises ToolError for invalid arguments."""
    day, start, end = iso_day(day), _hhmm(start, 'start'), _hhmm(end, 'end')
    if end <= start:
        raise ToolError(f"The end time {end} must be after the start time {start}.")
    title = str(title or '').strip()
    if not title:
        raise ToolError("The appointment needs a title.")
    return {"id": f"agent-{uuid.uuid4().hex[:8]}", "date": day, "start": start, "end": end,
            "all_day": False, "title": title, "location": str(location or '').strip()}


def describe(day=None, start=None, end=None, title=None, location='') -> str:
    """What the call would do, in words for the user. Raises ToolError for invalid arguments."""
    a = _appointment(day, start, end, title, location)
    weekday = date.fromisoformat(a['date']).strftime('%a')
    place = f" at {a['location']}" if a['location'] else ''
    return f"Create appointment \"{a['title']}\" on {weekday} {a['date']}, {a['start']}–{a['end']}{place}"


def appointment_tool(calendar_file: Path = CALENDAR_FILE) -> Tool:
    """The create_appointment tool, writing to `calendar_file` (var/calendar.jsonl by default)."""
    def create_appointment(day, start, end, title, location='') -> str:
        """Validate, append one JSON line, and return the stored appointment (empty fields left out)."""
        appointment = _appointment(day, start, end, title, location)
        calendar_file.parent.mkdir(parents=True, exist_ok=True)
        with open(calendar_file, 'a', encoding='utf-8') as f:
            f.write(json.dumps(appointment, ensure_ascii=False) + '\n')
        return to_json({"created": True, "appointment": {k: v for k, v in appointment.items() if v != ''}})

    return Tool(
        name=NAME,
        description=("Adds one new appointment to the user's calendar. It cannot change or delete "
                     "existing appointments."),
        parameters={
            "type": "object",
            "properties": {
                "day": {"type": "string", "description": "Day in ISO format YYYY-MM-DD, e.g. 2026-10-29."},
                "start": {"type": "string", "description": "Start time HH:MM (24-hour clock), e.g. 17:00."},
                "end": {"type": "string", "description": "End time HH:MM (24-hour clock), after the start."},
                "title": {"type": "string", "description": "Short title of the appointment."},
                "location": {"type": "string",
                             "description": "Place, only if the user named one; otherwise leave it out."},
            },
            "required": ["day", "start", "end", "title"],
        },
        func=create_appointment,
        describe=describe,  # validates as well: an invalid call is never put to the user
    )
