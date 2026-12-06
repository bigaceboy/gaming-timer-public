"""Parent-stop flag so the watchdog does not revive a timer a parent just quit."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

STOPPED_FLAG_NAME = "gaming_timer_desktop_agent.stopped"


def stopped_flag_path() -> Path:
    return Path(tempfile.gettempdir()) / STOPPED_FLAG_NAME


def mark_agent_parent_stopped() -> Path:
    path = stopped_flag_path()
    path.write_text(str(time.time()), encoding="utf-8")
    return path


def clear_agent_parent_stopped() -> None:
    try:
        stopped_flag_path().unlink(missing_ok=True)
    except OSError:
        pass


def is_agent_parent_stopped() -> bool:
    try:
        return stopped_flag_path().exists()
    except OSError:
        return False


def should_watchdog_start_agent(*, agent_running: bool, parent_stopped: bool) -> bool:
    if agent_running or parent_stopped:
        return False
    return True
