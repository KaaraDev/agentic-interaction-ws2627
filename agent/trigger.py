"""The context trigger: python -m agent --trigger (exercise 6).

No task is given. On every run the agent reads context.json under DATA_BASE_URL (current time,
quiet hours, signals) and decides in code, not the model, whether there is anything to do:

  within the quiet hours  -> nothing, and it says why
  no signal               -> nothing, and it says why
  otherwise               -> the signals become one task for the normal agent loop

A single run, as a cron entry would start it: no service, no loop. NOW (same format as 'now' in the
context) replaces the time from the context. Whether an action is asked about or carried out
directly is still decided by CONDITION (agent/approval.py), not by the trigger.
"""
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Callable

from . import prompts
from .approval import PlannedCall
from .config import Config
from .errors import ConfigError, RunAborted, ToolError
from .guards import fitting_connections
from .tools import ToolResult
from .tools.data import fetch_json, to_json

CONTEXT_PATH = 'context.json'
DEFAULT_HOME = 'Ulm'

ActionCheck = Callable[[PlannedCall, list[ToolResult]], ToolResult | None]


@dataclass(frozen=True)
class Decision:
    """What the trigger decided, and everything the log needs to show why."""
    act: bool
    decision: str            # 'act', 'quiet_hours' or 'no_signal'
    reason: str              # one sentence for the user; printed to stdout when not acting
    now: datetime
    now_source: str          # 'NOW' (environment), 'context' (context.json) or 'clock' (no context)
    quiet_hours: list | None
    signals: list[dict]
    home: str

    def log_args(self) -> dict:
        """The args of the 'trigger' event: what the decision was based on."""
        return {'decision': self.decision, 'reason': self.reason, 'now': self.now.isoformat(timespec='minutes'),
                'now_source': self.now_source, 'quiet_hours': self.quiet_hours, 'signals': self.signals}

    def task(self) -> str:
        """The task the signals are turned into (only when acting)."""
        return prompts.trigger_task(self.signals, self.now, self.home)

    def action_check(self) -> ActionCheck | None:
        """The feasibility check for irreversible actions of this run, if a signal needs one."""
        if any(s.get('type') == 'travel_time' for s in self.signals):
            return travel_block_check(self.now)
        return None


def load_context(config: Config) -> dict | None:
    """context.json as a dict, read again on every run; None if there is none (HTTP 404 = no data)."""
    try:
        data = fetch_json(config.data_base_url, CONTEXT_PATH)
    except ToolError as e:
        raise RunAborted(f"Cannot read the context: {e}") from None
    if data is not None and not isinstance(data, dict):
        raise RunAborted(f"{CONTEXT_PATH} is not a JSON object: not acting.")
    return data


def decide(context: dict | None, config: Config) -> Decision:
    """Quiet hours first, then signals. Raises RunAborted if the context cannot be read safely:
    when it is unclear whether the moment is right, the agent does not act."""
    if context is None:
        now, source = (_parse_now(config.now), 'NOW') if config.now else \
            (datetime.now().replace(second=0, microsecond=0), 'clock')
        return Decision(False, 'no_signal', f"Nothing done: there is no context ({CONTEXT_PATH} not found), "
                        "so there is no signal to act on.", now, source, None, [], DEFAULT_HOME)

    now, source = _now(context, config)
    quiet_raw = context.get('quiet_hours')
    quiet = _quiet_hours(quiet_raw)
    signals = context.get('signals') or []
    if not isinstance(signals, list):
        raise RunAborted(f"{CONTEXT_PATH} has invalid signals {signals!r}: expected a list. Not acting.")
    signals = [s for s in signals if isinstance(s, dict)]
    home = str(context.get('home') or DEFAULT_HOME)
    when = now.strftime('%a %d %b %Y, %H:%M')

    def decision(act, kind, reason):
        return Decision(act, kind, reason, now, source, quiet_raw, signals, home)

    if quiet and in_quiet_hours(now.time(), *quiet):
        waiting = f" ({len(signals)} signal{'s' if len(signals) != 1 else ''} in the context)" if signals else ""
        return decision(False, 'quiet_hours', f"Nothing done: {when} is within the quiet hours "
                        f"{quiet[0]:%H:%M}–{quiet[1]:%H:%M}, so the agent stays silent{waiting}.")
    if not signals:
        return decision(False, 'no_signal', f"Nothing done: there is no signal in the context at {when}, "
                        "so there is nothing to do.")
    outside = f"outside the quiet hours {quiet[0]:%H:%M}–{quiet[1]:%H:%M}" if quiet else "no quiet hours set"
    kinds = ', '.join(str(s.get('type') or 'unknown') for s in signals)
    return decision(True, 'act', f"Acting on signal {kinds} at {when} ({outside}).")


def in_quiet_hours(t: time, start: time, end: time) -> bool:
    """Whether `t` lies in [start, end); the interval wraps past midnight when start > end
    (22:00-07:00: 22:00 and 06:59 are quiet, 07:00 is not). start == end means no quiet hours."""
    if start == end:
        return False
    if start < end:
        return start <= t < end
    return t >= start or t < end


def travel_block_check(now: datetime) -> ActionCheck:
    """The feasibility check for a travel_time signal, in code.

    create_appointment may only run if it blocks the time of a connection that get_connections
    returned in this run as fitting the calendar (fits: true) and that has not left yet: the
    appointment's start/end must cover that train's departure and arrival on the same day.
    Anything else (e.g. a block 10:00-11:00 between two appointments that no train can bridge)
    is not carried out; the model gets prompts.not_feasible() as the result instead.
    """
    now = _wall_clock(now)

    def check(plan: PlannedCall, results: list[ToolResult]) -> ToolResult | None:
        if plan.tool != 'create_appointment':
            return None
        day, start, end = _day(plan.args.get('day')), _clock_or_none(plan.args.get('start')), \
            _clock_or_none(plan.args.get('end'))
        if day and start and end:
            for connection in fitting_connections(results):
                departure = _clock_or_none(connection.get('departure'))
                arrival = _clock_or_none(connection.get('arrival'))
                if (connection.get('date') == day.isoformat() and departure and arrival
                        and datetime.combine(day, departure) >= now and start <= departure and arrival <= end):
                    return None  # blocks a fitting train that has not left yet
        return ToolResult(plan.tool, plan.args, to_json({"created": False, "feasible": False, "reason": "not feasible",
                                                         "note": prompts.not_feasible()}), ok=False)

    return check


# ------------------------------------------------------------------ parsing the context

def _now(context: dict, config: Config) -> tuple[datetime, str]:
    """NOW from the environment if set, else 'now' from the context."""
    if config.now:
        return _parse_now(config.now), 'NOW'
    value = context.get('now')
    try:
        return _wall_clock(datetime.fromisoformat(str(value))), 'context'
    except ValueError:
        raise RunAborted(f"{CONTEXT_PATH} has no valid 'now' ({value!r}) and NOW is not set: not acting.") from None


def _parse_now(value: str) -> datetime:
    """NOW in the format of 'now' in the context (e.g. 2026-10-29T23:10); ConfigError (exit 1) if invalid."""
    try:
        return _wall_clock(datetime.fromisoformat(value))
    except ValueError:
        raise ConfigError(f"Invalid NOW={value!r}: expected the format of 'now' in {CONTEXT_PATH}, "
                          "e.g. NOW=2026-10-29T23:10.") from None


def _wall_clock(moment: datetime) -> datetime:
    """The local time as written: a UTC offset ('Z', '+01:00') is dropped, not converted. Quiet
    hours, departures and appointments are all local wall-clock times without an offset."""
    return moment.replace(tzinfo=None)


def _quiet_hours(value) -> tuple[time, time] | None:
    """(start, end) of the quiet hours; None if the context has none."""
    if value in (None, [], ''):
        return None
    try:
        start, end = value
        return _clock(start), _clock(end)
    except (TypeError, ValueError):
        raise RunAborted(f"{CONTEXT_PATH} has invalid quiet_hours {value!r}: expected [\"HH:MM\", \"HH:MM\"]. "
                         "Not acting.") from None


def _clock(value) -> time:
    """'07:00' or '7:00' -> time(7, 0); raises ValueError for anything else."""
    return datetime.strptime(str(value).strip(), '%H:%M').time()


def _clock_or_none(value) -> time | None:
    try:
        return _clock(value)
    except ValueError:
        return None


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None
