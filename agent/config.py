"""Settings from the environment.

The .env file is read when this module is imported; real environment variables take precedence
(load_dotenv does not override variables that are already set).
"""
import os
from dataclasses import dataclass

from dotenv import load_dotenv

from .errors import ConfigError

load_dotenv()

REQUIRED = ('OPENAI_BASE_URL', 'MODEL', 'OPENAI_API_KEY', 'DATA_BASE_URL')
CONDITIONS = ('preview', 'direct')  # study conditions, see agent/approval.py


@dataclass(frozen=True)
class Config:
    """All settings of one run, built once by from_env() and frozen for the run.

    temperature and max_pauses have no environment variable; they keep the defaults below.
    """
    # required
    base_url: str
    model: str
    api_key: str
    data_base_url: str
    condition: str                   # preview: show the plan and ask first; direct: run, report afterwards
    auto_approve: bool = False       # AUTO_APPROVE=1: preview approves without asking
    # --trigger only: NOW (same format as 'now' in context.json) replaces the time from the context;
    # kept as text here and parsed by agent/trigger.py, so a requested run never depends on it
    now: str | None = None
    # agent loop
    max_steps: int = 30              # model calls per run; reaching it ends the run as an error
    # model requests: only tokens actually used count against the limit, so this is a cap against
    # runaway output, not a saving; less reasoning does save tokens (reasoning counts as output)
    max_completion_tokens: int = 1536
    reasoning_effort: str = ''       # only understood by some models (gpt-oss); empty = not sent
    temperature: float = 0.3         # lower than the default: fewer malformed tool calls
    # token limit (HTTP 429)
    max_auto_wait_s: float = 10      # shorter waits are simply sat out
    max_unattended_wait_s: float = 600  # total waiting per run when not asking (all pauses together)
    max_pauses: int = 20             # pauses per run when not asking
    # Default: wait for the limit to reset on its own, so every run ends by itself without input.
    # 'always' asks the user at each longer pause; 'auto' asks only when started in a terminal.
    ask_on_rate_limit: str = 'never'  # never | always | auto

    @classmethod
    def from_env(cls) -> 'Config':
        """Read and validate the settings. Raises ConfigError (exit code 1) for a missing or invalid
        CONDITION, a missing required variable or a value that is not a number."""
        condition = os.getenv('CONDITION')
        if condition not in CONDITIONS:
            raise ConfigError(("CONDITION is not set" if condition is None else f"Invalid CONDITION={condition!r}")
                              + ": set CONDITION=preview (show the plan and ask before irreversible actions) "
                                "or CONDITION=direct (execute and report afterwards).")
        missing = [name for name in REQUIRED if not os.getenv(name)]
        if missing:
            raise ConfigError(f"Missing environment variables: {', '.join(missing)}")
        model = os.getenv('MODEL')
        try:
            return cls(
                base_url=os.getenv('OPENAI_BASE_URL').rstrip('/'),
                model=model,
                api_key=os.getenv('OPENAI_API_KEY'),
                data_base_url=os.getenv('DATA_BASE_URL').rstrip('/'),
                condition=condition,
                auto_approve=os.getenv('AUTO_APPROVE') == '1',
                now=(os.getenv('NOW') or '').strip() or None,
                max_steps=int(os.getenv('MAX_STEPS', cls.max_steps)),
                max_completion_tokens=int(os.getenv('MAX_COMPLETION_TOKENS', cls.max_completion_tokens)),
                reasoning_effort=os.getenv('REASONING_EFFORT', 'low' if 'gpt-oss' in model else ''),
                max_auto_wait_s=float(os.getenv('MAX_AUTO_WAIT_S', cls.max_auto_wait_s)),
                max_unattended_wait_s=float(os.getenv('MAX_UNATTENDED_WAIT_S', cls.max_unattended_wait_s)),
                ask_on_rate_limit=os.getenv('ASK_ON_RATE_LIMIT', cls.ask_on_rate_limit).lower(),
            )
        except ValueError as e:
            raise ConfigError(f"Invalid number in the configuration: {e}") from None
