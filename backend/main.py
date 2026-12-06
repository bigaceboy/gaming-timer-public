from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from backend.agent_stop import (
    clear_agent_parent_stopped,
    is_agent_parent_stopped,
    mark_agent_parent_stopped,
)
from backend.time_status import day_time_status, is_no_tech_day, session_counts_toward_elapsed

try:
    import psutil
except Exception:  # pragma: no cover - optional at import time
    psutil = None  # type: ignore


def _set_backend_process_priority_below_normal() -> None:
    """Lower backend priority so games keep more CPU (also applied from entrypoint)."""
    if sys.platform != "win32" or psutil is None:
        return
    try:
        proc = psutil.Process(os.getpid())
        below = getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", None)
        if below is not None:
            proc.nice(below)
        else:
            proc.nice(10)
    except Exception:
        pass

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
DB_PATH = Path(os.getenv("GAMING_TIMER_DB_PATH", DATA_DIR / "gaming_timer.sqlite3"))

ALARM_SOUND_OPTIONS = [
    {"key": "mixkit-ambulance-siren-us-1642.wav", "label": "Ambulance siren"},
    {"key": "soundreality-civil-defense-siren-128262.mp3", "label": "Civil defense siren"},
    {"key": "ribhavagrawal-alarm-siren-sound-effect-type-01-294194.mp3", "label": "Alarm siren"},
    {"key": "11325622-air-raid-siren-sound-effect-241383.mp3", "label": "Air raid siren"},
]
ALARM_SOUND_ALLOWED = {option["key"] for option in ALARM_SOUND_OPTIONS}
ALARM_SOUND_DEFAULT_KEY = ALARM_SOUND_OPTIONS[0]["key"]
ALARM_LOUDNESS_ALLOWED = {"quiet", "normal", "loud"}

DEFAULT_RULES: dict[str, Any] = {
    "daily_limit_minutes": 120,
    "allowed_start": "07:00",
    "allowed_end": "20:00",
    "warning_minutes": [15, 5, 1],
    "block_when_over": False,
    "alarm_interval_minutes": 5,
    "alarm_loudness_mode": "normal",
    "alarm_sound_key": ALARM_SOUND_DEFAULT_KEY,
    "gaming_days": [0, 1, 2, 3, 4, 5, 6],
    "no_tech_warning_interval_minutes": 15,
}

HEARTBEAT_STALE_SECONDS = int(os.getenv("GAMING_TIMER_HEARTBEAT_STALE_SECONDS", "90"))
QUIT_PASSCODE_SETTING_KEY = "quit_passcode_hash"
PASSCODE_HASH_PREFIX = "gaming-timer-quit-v1:"
ALARM_INTERVAL_SETTING_KEY = "alarm_interval_minutes"
ALARM_LOUDNESS_SETTING_KEY = "alarm_loudness_mode"
ALARM_SOUND_SETTING_KEY = "alarm_sound_key"
GAMING_DAYS_SETTING_KEY = "gaming_days"
NO_TECH_INTERVAL_SETTING_KEY = "no_tech_warning_interval_minutes"
OVERLAY_SCALE_SETTING_KEY = "overlay_scale"
OVERLAY_SCALE_MIN = 0.75
OVERLAY_SCALE_MAX = 1.5
OVERLAY_SCALE_DEFAULT = 1.0
LOW_RESOURCE_MODE_SETTING_KEY = "low_resource_mode"
ELAPSED_RESET_AT_SETTING_KEY = "elapsed_reset_at"
WATCHDOG_TASK_NAME = "Gaming Timer Watchdog"
# Keep heartbeat history bounded so status queries stay cheap.
HEARTBEAT_RETENTION_DAYS = int(os.getenv("GAMING_TIMER_HEARTBEAT_RETENTION_DAYS", "7"))

REMOTE_ACTION_STATUS_PENDING = "pending"
REMOTE_ACTION_STATUS_DONE = "done"
REMOTE_ACTION_STATUS_ERROR = "error"

TIME_RE = re.compile(r"^\d{2}:\d{2}$")


class RuleUpdate(BaseModel):
    daily_limit_minutes: int = Field(ge=0, le=24 * 60)
    allowed_start: str
    allowed_end: str
    warning_minutes: list[int] = Field(default_factory=lambda: [15, 5, 1])
    block_when_over: bool = False
    alarm_interval_minutes: int = Field(default=5, ge=1, le=60)
    alarm_loudness_mode: str = "normal"
    alarm_sound_key: str = ALARM_SOUND_DEFAULT_KEY
    gaming_days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    no_tech_warning_interval_minutes: int = Field(default=15, ge=1, le=180)


class Heartbeat(BaseModel):
    device_id: str
    status: str = "ok"
    current_game: str | None = None
    process_name: str | None = None
    remaining_seconds: int | None = None
    internet_block_active: bool = False
    internet_block_remaining_seconds: int = 0
    monitor_only: bool = False
    gaming_disabled: bool = False
    elapsed_today_seconds: float | None = None
    over_limit_seconds: float | None = None
    time_left_seconds: float | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class QuitPasscodeUpdate(BaseModel):
    passcode: str | None = None


class QuitPasscodeVerify(BaseModel):
    passcode: str


class RemoteActionRequest(BaseModel):
    device_id: str | None = None


class InternetOffRequest(RemoteActionRequest):
    duration_minutes: int = Field(default=15, ge=1, le=24 * 60)


class TestAlarmRequest(RemoteActionRequest):
    loudness_mode: str | None = None
    alarm_sound_key: str | None = None


class RemoteActionComplete(BaseModel):
    action_id: int
    status: str = Field(default=REMOTE_ACTION_STATUS_DONE)
    detail: str | None = None


class ParentAlertCreate(BaseModel):
    device_id: str | None = None
    alert_type: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=300)
    event_key: str | None = None


class ManualTimeAdd(BaseModel):
    minutes: int = Field(ge=1, le=24 * 60)
    note: str | None = None


class OverlayScaleUpdate(BaseModel):
    scale: float = Field(ge=OVERLAY_SCALE_MIN, le=OVERLAY_SCALE_MAX)


class LowResourceModeUpdate(BaseModel):
    enabled: bool = False


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clamp_overlay_scale(value: Any) -> float:
    try:
        scale = float(value)
    except Exception:
        scale = OVERLAY_SCALE_DEFAULT
    scale = max(OVERLAY_SCALE_MIN, min(OVERLAY_SCALE_MAX, scale))
    return round(scale, 2)


def _get_overlay_scale() -> float:
    return _clamp_overlay_scale(_get_setting(OVERLAY_SCALE_SETTING_KEY, str(OVERLAY_SCALE_DEFAULT)))


def _set_overlay_scale(scale: float) -> float:
    clamped = _clamp_overlay_scale(scale)
    _set_setting(OVERLAY_SCALE_SETTING_KEY, str(clamped))
    return clamped


def _get_low_resource_mode() -> bool:
    raw = _get_setting(LOW_RESOURCE_MODE_SETTING_KEY, "0").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _set_low_resource_mode(enabled: bool) -> bool:
    value = "1" if enabled else "0"
    _set_setting(LOW_RESOURCE_MODE_SETTING_KEY, value)
    return bool(enabled)


def _prune_old_heartbeats(db: sqlite3.Connection) -> None:
    """Drop heartbeats older than retention window (cheap maintenance on insert)."""
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, HEARTBEAT_RETENTION_DAYS))).isoformat()
        db.execute("DELETE FROM heartbeats WHERE created_at < ?", (cutoff,))
    except Exception:
        pass


def _creation_flags_no_window() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0


def _candidate_install_dirs() -> list[Path]:
    dirs: list[Path] = []
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "GamingTimerDesktopAgent"
    if local.exists():
        dirs.append(local)
    # Frozen backend exe directory (installed bundle)
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).resolve().parent)
    # Dev / project layouts
    dirs.append(APP_DIR.parent)
    dirs.append(APP_DIR)
    # De-dupe while preserving order
    seen: set[str] = set()
    unique: list[Path] = []
    for path in dirs:
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return unique


def _process_looks_like_agent(proc: Any) -> bool:
    if psutil is None:
        return False
    try:
        name = str(proc.name() or "").lower()
        if name in {"gamingtimerdesktopagent.exe", "gamingtimerdesktopagent"}:
            return True
        if name not in {"python.exe", "pythonw.exe", "python"}:
            return False
        cmdline = proc.cmdline()
        normalized = [str(part).strip().strip('"').strip("'").lower() for part in cmdline]
        for idx, part in enumerate(normalized):
            if part == "-m" and idx + 1 < len(normalized) and normalized[idx + 1] == "desktop_agent.main":
                return True
        if normalized and normalized[-1].endswith(("desktop_agent\\main.py", "desktop_agent/main.py")):
            return True
    except Exception:
        return False
    return False


def _kill_desktop_agent_processes() -> int:
    if psutil is None:
        # Fallback: taskkill by image name only
        try:
            subprocess.run(
                ["taskkill", "/F", "/IM", "GamingTimerDesktopAgent.exe"],
                check=False,
                capture_output=True,
                text=True,
                creationflags=_creation_flags_no_window(),
                timeout=30,
            )
        except Exception:
            pass
        return 0

    killed = 0
    for proc in list(psutil.process_iter(["pid"])):
        try:
            if not _process_looks_like_agent(proc):
                continue
            pid = int(proc.pid)
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            if not psutil.pid_exists(pid):
                killed += 1
        except Exception:
            continue
    return killed


def _clear_agent_lock_files() -> None:
    temp = Path(tempfile.gettempdir())
    for name in ("gaming_timer_desktop_agent.lock", "gaming_timer_desktop_agent.alive"):
        path = temp / name
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass


def _start_desktop_agent() -> str:
    creationflags = _creation_flags_no_window()
    for base in _candidate_install_dirs():
        force_script = base / "start_desktop_agent.ps1"
        scripts_force = base / "scripts" / "start_desktop_agent.ps1"
        for script in (force_script, scripts_force):
            if script.exists():
                subprocess.Popen(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-WindowStyle",
                        "Hidden",
                        "-File",
                        str(script),
                        "-ForceRestart",
                    ],
                    cwd=str(script.parent if script.parent.name != "scripts" else script.parent.parent),
                    creationflags=creationflags,
                )
                return f"Started via {script.name} -ForceRestart"

        launcher = base / "Run-GamingTimer-Agent.cmd"
        if launcher.exists():
            subprocess.Popen(
                ["cmd.exe", "/c", str(launcher)],
                cwd=str(base),
                creationflags=creationflags,
            )
            return f"Started via {launcher.name}"

        exe = base / "GamingTimerDesktopAgent.exe"
        if exe.exists():
            subprocess.Popen([str(exe)], cwd=str(base), creationflags=creationflags)
            return f"Started via {exe.name}"

        pythonw = base / ".venv" / "Scripts" / "pythonw.exe"
        python = base / ".venv" / "Scripts" / "python.exe"
        py = pythonw if pythonw.exists() else python
        if py.exists() and (base / "desktop_agent" / "main.py").exists():
            subprocess.Popen(
                [str(py), "-u", "-m", "desktop_agent.main"],
                cwd=str(base),
                creationflags=creationflags,
            )
            return f"Started via {py.name} -m desktop_agent.main"

    raise RuntimeError("Could not find desktop agent launcher on this PC.")


def _restart_desktop_app_local() -> dict[str, Any]:
    clear_agent_parent_stopped()
    killed = _kill_desktop_agent_processes()
    _clear_agent_lock_files()
    time.sleep(0.35)
    # Second pass in case a race left a peer alive
    killed += _kill_desktop_agent_processes()
    _clear_agent_lock_files()
    time.sleep(0.2)
    started = _start_desktop_agent()
    return {"killed": killed, "started": started}


def _stop_desktop_app_local() -> dict[str, Any]:
    """Parent stop: kill the overlay and leave a flag so the watchdog does not revive it."""
    mark_agent_parent_stopped()
    killed = _kill_desktop_agent_processes()
    _clear_agent_lock_files()
    time.sleep(0.2)
    killed += _kill_desktop_agent_processes()
    return {"killed": killed, "parent_stopped": True}


def _stop_watchdog_local() -> dict[str, Any]:
    details: list[str] = []
    code, out = _schtasks(["/End", "/TN", WATCHDOG_TASK_NAME])
    if code == 0:
        details.append("Watchdog task stopped.")
    else:
        details.append(f"End task: {out or f'exit {code}'}")
    code, out = _schtasks(["/Change", "/TN", WATCHDOG_TASK_NAME, "/DISABLE"])
    if code == 0:
        details.append("Watchdog task disabled.")
        return {"ok": True, "detail": " ".join(details)}
    details.append(f"Disable task: {out or f'exit {code}'}")
    return {"ok": False, "detail": " ".join(details)}


def _schtasks(args: list[str]) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            ["schtasks.exe", *args],
            check=False,
            capture_output=True,
            text=True,
            creationflags=_creation_flags_no_window(),
            timeout=45,
        )
        output = ((completed.stdout or "") + (completed.stderr or "")).strip()
        return int(completed.returncode), output
    except Exception as exc:
        return 1, str(exc)


def _restart_watchdog_local() -> dict[str, Any]:
    details: list[str] = []
    code, out = _schtasks(["/Change", "/TN", WATCHDOG_TASK_NAME, "/ENABLE"])
    if code == 0:
        details.append("Watchdog task enabled.")
    else:
        details.append(f"Enable task: {out or f'exit {code}'}")

    code, out = _schtasks(["/Run", "/TN", WATCHDOG_TASK_NAME])
    if code == 0:
        details.append("Watchdog task started.")
        return {"ok": True, "detail": " ".join(details)}

    # Task missing or failed — try setup script from known install locations
    setup_ran = False
    creationflags = _creation_flags_no_window()
    for base in _candidate_install_dirs():
        for script in (base / "setup_watchdog.ps1", base / "scripts" / "setup_watchdog.ps1"):
            if not script.exists():
                continue
            try:
                completed = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(script),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    cwd=str(base),
                    creationflags=creationflags,
                    timeout=90,
                )
                setup_ran = True
                details.append(f"Ran {script.name} (exit {completed.returncode}).")
                break
            except Exception as exc:
                details.append(f"setup_watchdog failed: {exc}")
        if setup_ran:
            break
        enable_cmd = base / "Enable-Watchdog.cmd"
        if enable_cmd.exists():
            try:
                completed = subprocess.run(
                    ["cmd.exe", "/c", str(enable_cmd)],
                    check=False,
                    capture_output=True,
                    text=True,
                    cwd=str(base),
                    creationflags=creationflags,
                    timeout=90,
                )
                setup_ran = True
                details.append(f"Ran Enable-Watchdog.cmd (exit {completed.returncode}).")
                break
            except Exception as exc:
                details.append(f"Enable-Watchdog failed: {exc}")

    code, out = _schtasks(["/Run", "/TN", WATCHDOG_TASK_NAME])
    if code == 0:
        details.append("Watchdog task started after setup.")
        return {"ok": True, "detail": " ".join(details)}

    details.append(f"Run task failed: {out or f'exit {code}'}")
    return {"ok": setup_ran, "detail": " ".join(details)}


@contextmanager
def connect_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def init_db() -> None:
    with connect_db() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS rules (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                daily_limit_minutes INTEGER NOT NULL,
                allowed_start TEXT NOT NULL,
                allowed_end TEXT NOT NULL,
                warning_minutes_json TEXT NOT NULL,
                block_when_over INTEGER NOT NULL,
                no_tech_warning_interval_minutes INTEGER NOT NULL DEFAULT 15
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS game_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                game_name TEXT NOT NULL,
                process_name TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                duration_seconds INTEGER,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS heartbeats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS remote_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT,
                action TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL,
                detail TEXT,
                created_at TEXT NOT NULL,
                completed_at TEXT
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS parent_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT,
                alert_type TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                event_key TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(event_key)
            )
            """
        )
        row = db.execute("SELECT id FROM rules WHERE id = 1").fetchone()
        if not row:
            db.execute(
                """
                INSERT INTO rules (
                    id, daily_limit_minutes, allowed_start, allowed_end,
                    warning_minutes_json, block_when_over, no_tech_warning_interval_minutes
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    DEFAULT_RULES["daily_limit_minutes"],
                    DEFAULT_RULES["allowed_start"],
                    DEFAULT_RULES["allowed_end"],
                    json.dumps(DEFAULT_RULES["warning_minutes"]),
                    int(DEFAULT_RULES["block_when_over"]),
                    DEFAULT_RULES["no_tech_warning_interval_minutes"],
                ),
            )
        for key, value in (
            (ALARM_INTERVAL_SETTING_KEY, str(DEFAULT_RULES["alarm_interval_minutes"])),
            (ALARM_LOUDNESS_SETTING_KEY, DEFAULT_RULES["alarm_loudness_mode"]),
            (ALARM_SOUND_SETTING_KEY, DEFAULT_RULES["alarm_sound_key"]),
            (GAMING_DAYS_SETTING_KEY, json.dumps(DEFAULT_RULES["gaming_days"])),
            (OVERLAY_SCALE_SETTING_KEY, str(OVERLAY_SCALE_DEFAULT)),
            (LOW_RESOURCE_MODE_SETTING_KEY, "0"),
        ):
            db.execute(
                "INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)",
                (key, value),
            )


def _get_setting(key: str, default: str) -> str:
    with connect_db() as db:
        row = db.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def _set_setting(key: str, value: str) -> None:
    with connect_db() as db:
        db.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def row_to_rules(row: sqlite3.Row) -> dict[str, Any]:
    try:
        warning_minutes = json.loads(row["warning_minutes_json"])
    except Exception:
        warning_minutes = DEFAULT_RULES["warning_minutes"]
    try:
        gaming_days = json.loads(_get_setting(GAMING_DAYS_SETTING_KEY, json.dumps(DEFAULT_RULES["gaming_days"])))
    except Exception:
        gaming_days = DEFAULT_RULES["gaming_days"]
    alarm_sound_key = _get_setting(ALARM_SOUND_SETTING_KEY, ALARM_SOUND_DEFAULT_KEY)
    if alarm_sound_key not in ALARM_SOUND_ALLOWED:
        alarm_sound_key = ALARM_SOUND_DEFAULT_KEY
    alarm_loudness = _get_setting(ALARM_LOUDNESS_SETTING_KEY, "normal").strip().lower()
    if alarm_loudness not in ALARM_LOUDNESS_ALLOWED:
        alarm_loudness = "normal"
    try:
        alarm_interval = int(_get_setting(ALARM_INTERVAL_SETTING_KEY, "5"))
    except Exception:
        alarm_interval = 5
    alarm_interval = max(1, min(60, alarm_interval))
    parsed_days = sorted({int(v) for v in gaming_days if 0 <= int(v) <= 6}) or DEFAULT_RULES["gaming_days"]
    return {
        "daily_limit_minutes": int(row["daily_limit_minutes"]),
        "allowed_start": str(row["allowed_start"]),
        "allowed_end": str(row["allowed_end"]),
        "warning_minutes": [int(v) for v in warning_minutes],
        "block_when_over": bool(row["block_when_over"]),
        "alarm_interval_minutes": alarm_interval,
        "alarm_loudness_mode": alarm_loudness,
        "alarm_sound_key": alarm_sound_key,
        "gaming_days": parsed_days,
        "no_tech_warning_interval_minutes": int(row["no_tech_warning_interval_minutes"]),
    }


def get_rules() -> dict[str, Any]:
    with connect_db() as db:
        row = db.execute("SELECT * FROM rules WHERE id = 1").fetchone()
    if not row:
        init_db()
        with connect_db() as db:
            row = db.execute("SELECT * FROM rules WHERE id = 1").fetchone()
    return row_to_rules(row)


def _validate_hhmm(value: str, field_name: str) -> str:
    value = str(value or "").strip()
    if not TIME_RE.match(value):
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}; use HH:MM")
    return value


def update_rules(rule_update: RuleUpdate) -> dict[str, Any]:
    allowed_start = _validate_hhmm(rule_update.allowed_start, "allowed_start")
    allowed_end = _validate_hhmm(rule_update.allowed_end, "allowed_end")
    loudness = (rule_update.alarm_loudness_mode or "normal").strip().lower()
    if loudness not in ALARM_LOUDNESS_ALLOWED:
        loudness = "normal"
    sound_key = (rule_update.alarm_sound_key or ALARM_SOUND_DEFAULT_KEY).strip()
    if sound_key not in ALARM_SOUND_ALLOWED:
        sound_key = ALARM_SOUND_DEFAULT_KEY
    gaming_days = sorted({int(v) for v in rule_update.gaming_days if 0 <= int(v) <= 6}) or DEFAULT_RULES["gaming_days"]
    warning_minutes = sorted({int(v) for v in rule_update.warning_minutes if int(v) > 0}, reverse=True) or DEFAULT_RULES["warning_minutes"]
    with connect_db() as db:
        db.execute(
            """
            UPDATE rules
               SET daily_limit_minutes = ?,
                   allowed_start = ?,
                   allowed_end = ?,
                   warning_minutes_json = ?,
                   block_when_over = ?,
                   no_tech_warning_interval_minutes = ?
             WHERE id = 1
            """,
            (
                int(rule_update.daily_limit_minutes),
                allowed_start,
                allowed_end,
                json.dumps(warning_minutes),
                int(bool(rule_update.block_when_over)),
                max(1, min(180, int(rule_update.no_tech_warning_interval_minutes))),
            ),
        )
    _set_setting(ALARM_INTERVAL_SETTING_KEY, str(max(1, min(60, int(rule_update.alarm_interval_minutes)))))
    _set_setting(ALARM_LOUDNESS_SETTING_KEY, loudness)
    _set_setting(ALARM_SOUND_SETTING_KEY, sound_key)
    _set_setting(GAMING_DAYS_SETTING_KEY, json.dumps(gaming_days))
    _enqueue_remote_action("reload_rules", payload={}, device_id=None)
    return get_rules()


def reset_rules() -> dict[str, Any]:
    with connect_db() as db:
        db.execute(
            """
            UPDATE rules
               SET daily_limit_minutes = ?,
                   allowed_start = ?,
                   allowed_end = ?,
                   warning_minutes_json = ?,
                   block_when_over = ?,
                   no_tech_warning_interval_minutes = ?
             WHERE id = 1
            """,
            (
                DEFAULT_RULES["daily_limit_minutes"],
                DEFAULT_RULES["allowed_start"],
                DEFAULT_RULES["allowed_end"],
                json.dumps(DEFAULT_RULES["warning_minutes"]),
                int(DEFAULT_RULES["block_when_over"]),
                DEFAULT_RULES["no_tech_warning_interval_minutes"],
            ),
        )
    _set_setting(ALARM_INTERVAL_SETTING_KEY, str(DEFAULT_RULES["alarm_interval_minutes"]))
    _set_setting(ALARM_LOUDNESS_SETTING_KEY, DEFAULT_RULES["alarm_loudness_mode"])
    _set_setting(ALARM_SOUND_SETTING_KEY, DEFAULT_RULES["alarm_sound_key"])
    _set_setting(GAMING_DAYS_SETTING_KEY, json.dumps(DEFAULT_RULES["gaming_days"]))
    _enqueue_remote_action("reset_timer", payload={}, device_id=None)
    _enqueue_remote_action("reload_rules", payload={}, device_id=None)
    return get_rules()


def _hash_passcode(passcode: str) -> str:
    digest = hashlib.sha256(f"{PASSCODE_HASH_PREFIX}{passcode}".encode("utf-8")).hexdigest()
    return digest


def _quit_passcode_enabled() -> bool:
    return bool(_get_setting(QUIT_PASSCODE_SETTING_KEY, "").strip())


def _verify_passcode(passcode: str) -> bool:
    stored = _get_setting(QUIT_PASSCODE_SETTING_KEY, "")
    if not stored:
        return True
    candidate = _hash_passcode(passcode.strip())
    return hmac.compare_digest(stored, candidate)


def _enqueue_remote_action(action: str, payload: dict[str, Any] | None = None, device_id: str | None = None) -> int:
    with connect_db() as db:
        cursor = db.execute(
            """
            INSERT INTO remote_actions (device_id, action, payload_json, status, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                device_id,
                action,
                json.dumps(payload or {}),
                REMOTE_ACTION_STATUS_PENDING,
                now_iso(),
            ),
        )
        return int(cursor.lastrowid)


def _next_remote_action_for_device(device_id: str) -> dict[str, Any] | None:
    with connect_db() as db:
        row = db.execute(
            """
            SELECT id, device_id, action, payload_json, created_at
              FROM remote_actions
             WHERE status = ?
               AND (device_id IS NULL OR device_id = ?)
             ORDER BY id ASC
             LIMIT 1
            """,
            (REMOTE_ACTION_STATUS_PENDING, device_id),
        ).fetchone()
    if not row:
        return None
    return {
        "action_id": int(row["id"]),
        "device_id": row["device_id"],
        "action": str(row["action"]),
        "payload": json.loads(row["payload_json"] or "{}"),
        "created_at": row["created_at"],
    }


def _complete_remote_action(action_id: int, status: str, detail: str | None = None) -> None:
    status_value = status if status in {REMOTE_ACTION_STATUS_DONE, REMOTE_ACTION_STATUS_ERROR} else REMOTE_ACTION_STATUS_ERROR
    with connect_db() as db:
        db.execute(
            """
            UPDATE remote_actions
               SET status = ?, detail = ?, completed_at = ?
             WHERE id = ?
            """,
            (status_value, detail, now_iso(), action_id),
        )


def _expire_stale_control_actions(max_age_seconds: int = 120) -> int:
    """Mark old pending control actions done so a new agent does not re-run them.

    Especially important for restart_desktop_app: if it stays pending, every new
    agent instance will quit on its first control poll (~8s).
    """
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max(30, int(max_age_seconds)))).isoformat()
    except Exception:
        return 0
    dangerous = ("restart_desktop_app", "restart_backend")
    expired = 0
    try:
        with connect_db() as db:
            # Expire dangerous restart actions immediately if still pending.
            cursor = db.execute(
                f"""
                UPDATE remote_actions
                   SET status = ?, detail = ?, completed_at = ?
                 WHERE status = ?
                   AND action IN ({",".join("?" for _ in dangerous)})
                """,
                (
                    REMOTE_ACTION_STATUS_DONE,
                    "auto-expired restart action (prevent re-quit loop)",
                    now_iso(),
                    REMOTE_ACTION_STATUS_PENDING,
                    *dangerous,
                ),
            )
            expired += int(cursor.rowcount or 0)
            # Expire any other ancient pending actions.
            cursor = db.execute(
                """
                UPDATE remote_actions
                   SET status = ?, detail = ?, completed_at = ?
                 WHERE status = ?
                   AND created_at < ?
                """,
                (
                    REMOTE_ACTION_STATUS_DONE,
                    "auto-expired stale pending action",
                    now_iso(),
                    REMOTE_ACTION_STATUS_PENDING,
                    cutoff,
                ),
            )
            expired += int(cursor.rowcount or 0)
    except Exception:
        return expired
    return expired


def record_parent_alert(
    *,
    device_id: str | None,
    alert_type: str,
    title: str,
    message: str,
    event_key: str | None = None,
) -> dict[str, Any]:
    normalized_key = (event_key or "").strip() or None
    created_at = now_iso()
    with connect_db() as db:
        try:
            cursor = db.execute(
                """
                INSERT INTO parent_alerts (device_id, alert_type, title, message, event_key, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (device_id, alert_type, title, message, normalized_key, created_at),
            )
        except sqlite3.IntegrityError:
            return {"inserted": False, "duplicate": True, "created_at": created_at}
    return {"inserted": True, "duplicate": False, "id": int(cursor.lastrowid), "created_at": created_at}


def _recent_parent_alerts(limit: int = 20) -> list[dict[str, Any]]:
    with connect_db() as db:
        rows = db.execute(
            """
            SELECT id, device_id, alert_type, title, message, event_key, created_at
              FROM parent_alerts
             ORDER BY id DESC
             LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [
        {
            "id": row["id"],
            "device_id": row["device_id"],
            "alert_type": row["alert_type"],
            "title": row["title"],
            "message": row["message"],
            "event_key": row["event_key"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def list_sessions(limit: int = 25, device_id: str | None = None) -> dict[str, Any]:
    sql = "SELECT * FROM game_sessions"
    params: list[Any] = []
    if device_id:
        sql += " WHERE device_id = ?"
        params.append(device_id)
    sql += " ORDER BY started_at DESC LIMIT ?"
    params.append(limit)
    with connect_db() as db:
        rows = db.execute(sql, params).fetchall()
    return {
        "sessions": [
            {
                "id": row["id"],
                "device_id": row["device_id"],
                "game_name": row["game_name"],
                "process_name": row["process_name"],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"],
                "duration_seconds": row["duration_seconds"],
                "metadata": json.loads(row["metadata_json"] or "{}"),
            }
            for row in rows
        ]
    }


def _elapsed_today_seconds() -> float:
    today = datetime.now().date().isoformat()
    reset_at = _get_setting(ELAPSED_RESET_AT_SETTING_KEY, "").strip()
    with connect_db() as db:
        rows = db.execute(
            "SELECT started_at, ended_at, duration_seconds FROM game_sessions WHERE started_at LIKE ?",
            (today + "%",),
        ).fetchall()
    now_utc = datetime.now(timezone.utc)
    total = 0.0
    for row in rows:
        started_raw = str(row["started_at"] or "")
        if not session_counts_toward_elapsed(started_raw, reset_at):
            continue
        if row["duration_seconds"] is not None:
            total += float(row["duration_seconds"])
        elif started_raw:
            try:
                started = datetime.fromisoformat(started_raw)
                if started.tzinfo is None:
                    started = started.replace(tzinfo=timezone.utc)
                total += max(0.0, (now_utc - started).total_seconds())
            except Exception:
                pass
    return total


def _device_statuses() -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    with connect_db() as db:
        rows = db.execute(
            """
            SELECT h1.device_id, h1.created_at, h1.payload_json
              FROM heartbeats h1
              JOIN (
                SELECT device_id, MAX(id) AS max_id
                  FROM heartbeats
                 GROUP BY device_id
              ) latest ON latest.max_id = h1.id
             ORDER BY h1.created_at DESC
            """
        ).fetchall()
    statuses: list[dict[str, Any]] = []
    for row in rows:
        created = datetime.fromisoformat(str(row["created_at"]))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        age_seconds = max(0, int((now - created).total_seconds()))
        payload: dict[str, Any] = {}
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except Exception:
            payload = {}
        statuses.append(
            {
                "device_id": row["device_id"],
                "last_seen": row["created_at"],
                "age_seconds": age_seconds,
                "is_online": age_seconds <= HEARTBEAT_STALE_SECONDS,
                "current_game": payload.get("current_game"),
                "internet_block_active": bool(payload.get("internet_block_active", False)),
                "internet_block_remaining_seconds": int(payload.get("internet_block_remaining_seconds", 0) or 0),
                "monitor_only": bool(payload.get("monitor_only", False)),
                "gaming_disabled": bool(payload.get("gaming_disabled", False)),
                "elapsed_today_seconds": payload.get("elapsed_today_seconds"),
                "over_limit_seconds": payload.get("over_limit_seconds"),
                "time_left_seconds": payload.get("time_left_seconds"),
            }
        )
    return statuses


def _read_json(request: Request) -> dict[str, Any]:
    try:
        body = request.scope.get("body") or b"{}"
        if isinstance(body, bytes):
            return json.loads(body.decode("utf-8") or "{}")
        return json.loads(body or "{}")
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc


app = FastAPI(title="Kid's Gaming Timer")
init_db()


@app.on_event("startup")
def _on_startup_lower_priority() -> None:
    _set_backend_process_priority_below_normal()
    # Clear leftover restart actions from previous runs so a revived agent
    # does not immediately re-process restart_desktop_app / restart_backend.
    try:
        expired = _expire_stale_control_actions(max_age_seconds=30)
        if expired:
            print(f"[gaming-timer-backend] Expired {expired} stale remote action(s) on startup", flush=True)
    except Exception as exc:
        print(f"[gaming-timer-backend] Could not expire stale actions: {exc}", flush=True)


@app.middleware("http")
async def capture_body(request: Request, call_next):
    request.scope["body"] = await request.body()
    return await call_next(request)


@app.get("/manifest.json")
def manifest() -> JSONResponse:
    return JSONResponse(
        {
            "name": "Kid's Gaming Timer",
            "short_name": "Gaming Timer",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0f172a",
            "theme_color": "#7c3aed",
            "description": "Parent dashboard for Kid's Gaming Timer",
        }
    )


@app.get("/api/rules")
def api_get_rules() -> dict[str, Any]:
    return get_rules()


@app.put("/api/rules")
def api_put_rules(rule_update: RuleUpdate) -> dict[str, Any]:
    rules = update_rules(rule_update)
    return {"ok": True, "rules": rules}


@app.post("/api/rules/reset")
def api_reset_rules() -> dict[str, Any]:
    rules = reset_rules()
    return {"ok": True, "rules": rules}


@app.get("/api/sessions")
def api_list_sessions(limit: int = Query(default=25, ge=1, le=500), device_id: str | None = None) -> dict[str, Any]:
    return list_sessions(limit=limit, device_id=device_id)


@app.post("/api/sessions/start")
def start_session(request: Request) -> dict[str, Any]:
    data = _read_json(request)
    required = ["device_id", "game_name", "process_name", "started_at"]
    for field in required:
        if field not in data or not data[field]:
            raise HTTPException(status_code=400, detail=f"Missing field: {field}")
    with connect_db() as db:
        cursor = db.execute(
            """
            INSERT INTO game_sessions (device_id, game_name, process_name, started_at, metadata_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                data["device_id"],
                data["game_name"],
                data["process_name"],
                data["started_at"],
                json.dumps(data.get("metadata", {})),
            ),
        )
    return {"ok": True, "session_id": cursor.lastrowid}


@app.post("/api/sessions/end")
def end_session(request: Request) -> dict[str, Any]:
    data = _read_json(request)
    required = ["session_id", "ended_at", "duration_seconds"]
    for field in required:
        if field not in data:
            raise HTTPException(status_code=400, detail=f"Missing field: {field}")
    with connect_db() as db:
        db.execute(
            """
            UPDATE game_sessions
               SET ended_at = ?, duration_seconds = ?
             WHERE id = ?
            """,
            (data["ended_at"], int(data["duration_seconds"]), int(data["session_id"])),
        )
    return {"ok": True}


@app.post("/api/heartbeat")
def heartbeat(payload: Heartbeat) -> dict[str, Any]:
    with connect_db() as db:
        db.execute(
            "INSERT INTO heartbeats (device_id, status, payload_json, created_at) VALUES (?, ?, ?, ?)",
            (payload.device_id, payload.status, payload.model_dump_json(), now_iso()),
        )
        # Occasional prune keeps the table from growing without bound.
        _prune_old_heartbeats(db)
    return {"ok": True, "received_at": now_iso()}


@app.get("/api/quit-passcode")
def get_quit_passcode_status() -> dict[str, Any]:
    return {"enabled": _quit_passcode_enabled()}


@app.put("/api/quit-passcode")
def set_quit_passcode(payload: QuitPasscodeUpdate) -> dict[str, Any]:
    code = (payload.passcode or "").strip()
    if code and (len(code) != 4 or not code.isdigit()):
        raise HTTPException(status_code=400, detail="Passcode must be exactly 4 digits")
    if code:
        _set_setting(QUIT_PASSCODE_SETTING_KEY, _hash_passcode(code))
    else:
        _set_setting(QUIT_PASSCODE_SETTING_KEY, "")
    return {"ok": True, "enabled": _quit_passcode_enabled()}


@app.delete("/api/quit-passcode")
def clear_quit_passcode() -> dict[str, Any]:
    _set_setting(QUIT_PASSCODE_SETTING_KEY, "")
    return {"ok": True, "enabled": False}


@app.post("/api/quit-passcode/verify")
def verify_quit_passcode(payload: QuitPasscodeVerify) -> dict[str, Any]:
    return {"ok": _verify_passcode(payload.passcode)}


@app.post("/api/parent-alert")
def parent_alert(payload: ParentAlertCreate) -> dict[str, Any]:
    result = record_parent_alert(
        device_id=payload.device_id,
        alert_type=payload.alert_type,
        title=payload.title,
        message=payload.message,
        event_key=payload.event_key,
    )
    return {"ok": True, **result}


@app.post("/api/manual-time/add")
def add_manual_time(payload: ManualTimeAdd) -> dict[str, Any]:
    minutes = int(payload.minutes)
    ended_at = datetime.now(timezone.utc)
    started_at = ended_at.replace()  # copy
    started_at = ended_at - timedelta(minutes=minutes)
    metadata = {"manual": True, "note": (payload.note or "").strip()}
    with connect_db() as db:
        cursor = db.execute(
            """
            INSERT INTO game_sessions (
                device_id, game_name, process_name, started_at, ended_at, duration_seconds, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "manual",
                "Off-device gaming",
                "manual-entry",
                started_at.isoformat(),
                ended_at.isoformat(),
                minutes * 60,
                json.dumps(metadata),
            ),
        )
    _enqueue_remote_action("reload_rules", payload={}, device_id=None)
    return {"ok": True, "session_id": cursor.lastrowid, "duration_seconds": minutes * 60}


@app.post("/api/control/shutdown-games")
def control_shutdown_games(payload: RemoteActionRequest) -> dict[str, Any]:
    action_id = _enqueue_remote_action("shutdown_games", payload={}, device_id=(payload.device_id or None))
    return {"ok": True, "action_id": action_id}


@app.post("/api/control/internet-off")
def control_internet_off(payload: InternetOffRequest) -> dict[str, Any]:
    action_id = _enqueue_remote_action(
        "internet_off",
        payload={"duration_minutes": int(payload.duration_minutes)},
        device_id=(payload.device_id or None),
    )
    return {"ok": True, "action_id": action_id}


@app.post("/api/control/internet-on")
def control_internet_on(payload: RemoteActionRequest) -> dict[str, Any]:
    action_id = _enqueue_remote_action("internet_on", payload={}, device_id=(payload.device_id or None))
    return {"ok": True, "action_id": action_id}


@app.post("/api/control/enable-monitor-mode")
def control_enable_monitor_mode(payload: RemoteActionRequest) -> dict[str, Any]:
    action_id = _enqueue_remote_action("enable_monitor_mode", payload={}, device_id=(payload.device_id or None))
    return {"ok": True, "action_id": action_id}


@app.post("/api/control/disable-monitor-mode")
def control_disable_monitor_mode(payload: RemoteActionRequest) -> dict[str, Any]:
    action_id = _enqueue_remote_action("disable_monitor_mode", payload={}, device_id=(payload.device_id or None))
    return {"ok": True, "action_id": action_id}


@app.post("/api/control/disable-gaming")
def control_disable_gaming(payload: RemoteActionRequest) -> dict[str, Any]:
    action_id = _enqueue_remote_action("disable_gaming", payload={}, device_id=(payload.device_id or None))
    return {"ok": True, "action_id": action_id}


@app.post("/api/control/enable-gaming")
def control_enable_gaming(payload: RemoteActionRequest) -> dict[str, Any]:
    action_id = _enqueue_remote_action("enable_gaming", payload={}, device_id=(payload.device_id or None))
    return {"ok": True, "action_id": action_id}


def _restart_backend_local_detached() -> str:
    """Spawn a short-lived helper that restarts this backend after the HTTP response returns."""
    creationflags = _creation_flags_no_window()
    bases = _candidate_install_dirs()
    for base in bases:
        launcher = base / "Run-GamingTimer-Backend.cmd"
        exe = base / "GamingTimerBackend.exe"
        start_script = base / "start_backend.ps1"
        if not launcher.exists() and not exe.exists() and not start_script.exists():
            continue
        # PowerShell: wait briefly, kill backend processes, start launcher.
        # Runs detached so the current process can finish the HTTP response first.
        ps = f"""
Start-Sleep -Seconds 1
Get-Process -Name 'GamingTimerBackend' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 400
$install = '{str(base).replace("'", "''")}'
$cmd = Join-Path $install 'Run-GamingTimer-Backend.cmd'
$exe = Join-Path $install 'GamingTimerBackend.exe'
$ps1 = Join-Path $install 'start_backend.ps1'
if (Test-Path $cmd) {{
  Start-Process -FilePath 'cmd.exe' -ArgumentList @('/c', "`"$cmd`"") -WorkingDirectory $install -WindowStyle Hidden
}} elseif (Test-Path $exe) {{
  Start-Process -FilePath $exe -WorkingDirectory $install -WindowStyle Hidden
}} elseif (Test-Path $ps1) {{
  Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File',"`"$ps1`"") -WorkingDirectory $install -WindowStyle Hidden
}}
"""
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-Command",
                ps,
            ],
            cwd=str(base),
            creationflags=creationflags,
        )
        return f"Detached backend restart via {base}"
    raise RuntimeError("Could not find backend launcher on this PC.")


@app.post("/api/control/restart-backend")
def control_restart_backend(payload: RemoteActionRequest) -> dict[str, Any]:
    action_id = _enqueue_remote_action("restart_backend", payload={}, device_id=(payload.device_id or None))
    # Complete immediately — agent must not process this (and a new backend should not re-run it).
    _complete_remote_action(
        action_id=action_id,
        status=REMOTE_ACTION_STATUS_DONE,
        detail="restart_backend accepted; detached relaunch scheduled",
    )
    try:
        detail = _restart_backend_local_detached()
        return {"ok": True, "action_id": action_id, "detail": detail}
    except Exception as exc:
        _complete_remote_action(action_id=action_id, status=REMOTE_ACTION_STATUS_ERROR, detail=str(exc))
        raise HTTPException(status_code=500, detail=f"Backend restart failed: {exc}") from exc


_UPDATE_MAX_BYTES = 80 * 1024 * 1024
_UPDATE_REQUIRED_FILES = ("GamingTimerDesktopAgent.exe", "GamingTimerBackend.exe", "Update-GamingTimer.ps1")


def _safe_extract_zip(zip_path: Path, dest: Path) -> None:
    dest = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        uncompressed = 0
        for info in zf.infolist():
            if info.is_dir():
                continue
            uncompressed += int(info.file_size)
            if uncompressed > _UPDATE_MAX_BYTES:
                raise HTTPException(status_code=400, detail="Update zip is too large when unpacked.")
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts:
                raise HTTPException(status_code=400, detail=f"Unsafe path in zip: {info.filename}")
        zf.extractall(dest)


def _find_update_source_dir(root: Path) -> Path:
    if all((root / name).is_file() for name in _UPDATE_REQUIRED_FILES):
        return root
    for child in sorted(root.iterdir()):
        if child.is_dir() and all((child / name).is_file() for name in _UPDATE_REQUIRED_FILES):
            return child
    raise HTTPException(
        status_code=400,
        detail="Zip is not a Gaming Timer bundle (missing DesktopAgent.exe, Backend.exe, or Update-GamingTimer.ps1).",
    )


def _launch_noninteractive_update(source_dir: Path) -> str:
    script = source_dir / "Update-GamingTimer.ps1"
    log_path = Path(tempfile.gettempdir()) / "gaming_timer_remote_update.log"
    creationflags = _creation_flags_no_window()
    ps = f"""
Start-Sleep -Seconds 2
$src = '{str(source_dir).replace("'", "''")}'
$script = Join-Path $src 'Update-GamingTimer.ps1'
$log = '{str(log_path).replace("'", "''")}'
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script -NonInteractive *>> $log
"""
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-Command",
            ps,
        ],
        cwd=str(source_dir),
        creationflags=creationflags,
    )
    return str(log_path)


@app.post("/api/control/apply-update")
async def control_apply_update(package: UploadFile = File(...)) -> dict[str, Any]:
    """Receive a desktop-agent-bundle zip over Tailscale and run Safe Update on this PC."""
    filename = (package.filename or "update.zip").lower()
    if not filename.endswith(".zip"):
        raise HTTPException(status_code=400, detail="Upload a .zip of desktop-agent-bundle.")
    incoming = Path(tempfile.mkdtemp(prefix="gt-update-in-"))
    zip_path = incoming / "bundle.zip"
    extract_dir = incoming / "extracted"
    extract_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    try:
        with zip_path.open("wb") as fh:
            while True:
                chunk = await package.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > _UPDATE_MAX_BYTES:
                    raise HTTPException(status_code=400, detail="Update zip exceeds 80 MB.")
                fh.write(chunk)
        if written < 1000:
            raise HTTPException(status_code=400, detail="Update zip is empty.")
        _safe_extract_zip(zip_path, extract_dir)
        source_dir = _find_update_source_dir(extract_dir)
        log_path = _launch_noninteractive_update(source_dir)
        return {
            "ok": True,
            "detail": "Update received. This PC will copy program files and restart in a few seconds.",
            "bytes": written,
            "log": log_path,
        }
    except HTTPException:
        shutil.rmtree(incoming, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(incoming, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Apply update failed: {exc}") from exc


@app.post("/api/control/restart-desktop-app")
def control_restart_desktop_app(payload: RemoteActionRequest) -> dict[str, Any]:
    """Kill any desktop agent instances and start exactly one clean instance on this PC."""
    # Record + complete BEFORE launching the new agent so a control poll cannot
    # see a still-pending restart_desktop_app and self-quit (relaunch loop).
    action_id = _enqueue_remote_action("restart_desktop_app", payload={}, device_id=(payload.device_id or None))
    _complete_remote_action(
        action_id=action_id,
        status=REMOTE_ACTION_STATUS_DONE,
        detail="restart_desktop_app accepted; launching local replacement",
    )
    _expire_stale_control_actions(max_age_seconds=30)
    try:
        result = _restart_desktop_app_local()
        return {"ok": True, "action_id": action_id, **result}
    except Exception as exc:
        _complete_remote_action(action_id=action_id, status=REMOTE_ACTION_STATUS_ERROR, detail=str(exc))
        raise HTTPException(status_code=500, detail=f"Desktop app restart failed: {exc}") from exc


@app.post("/api/control/restart-watchdog")
def control_restart_watchdog(payload: RemoteActionRequest) -> dict[str, Any]:
    """Re-enable and run the Gaming Timer Watchdog scheduled task on this PC."""
    result = _restart_watchdog_local()
    if not result.get("ok"):
        raise HTTPException(status_code=500, detail=result.get("detail") or "Watchdog restart failed")
    return {"ok": True, "detail": result.get("detail")}


@app.post("/api/control/reset-today-time")
def control_reset_today_time(payload: RemoteActionRequest) -> dict[str, Any]:
    """Zero today's used gaming time. Session history is kept; the overlay gets a full limit again."""
    _set_setting(ELAPSED_RESET_AT_SETTING_KEY, datetime.now().isoformat())
    action_id = _enqueue_remote_action("reset_today_time", payload={}, device_id=(payload.device_id or None))
    _enqueue_remote_action("reload_rules", payload={}, device_id=(payload.device_id or None))
    return {"ok": True, "action_id": action_id, "elapsed_today_seconds": _elapsed_today_seconds()}


@app.post("/api/control/stop-desktop-app")
def control_stop_desktop_app(payload: RemoteActionRequest) -> dict[str, Any]:
    """Stop the overlay and keep it off until a parent starts it again."""
    try:
        result = _stop_desktop_app_local()
        return {"ok": True, **result}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Desktop app stop failed: {exc}") from exc


@app.post("/api/control/stop-watchdog")
def control_stop_watchdog(payload: RemoteActionRequest) -> dict[str, Any]:
    """Disable the watchdog scheduled task so it will not auto-restart the timer."""
    result = _stop_watchdog_local()
    if not result.get("ok"):
        raise HTTPException(status_code=500, detail=result.get("detail") or "Watchdog stop failed")
    return {"ok": True, "detail": result.get("detail")}


@app.get("/api/overlay-scale")
def get_overlay_scale() -> dict[str, Any]:
    return {"scale": _get_overlay_scale(), "min": OVERLAY_SCALE_MIN, "max": OVERLAY_SCALE_MAX}


@app.put("/api/overlay-scale")
def put_overlay_scale(payload: OverlayScaleUpdate) -> dict[str, Any]:
    scale = _set_overlay_scale(payload.scale)
    # Notify running agent promptly (also picked up on rule refresh).
    action_id = _enqueue_remote_action("set_overlay_scale", payload={"scale": scale}, device_id=None)
    return {"ok": True, "scale": scale, "action_id": action_id}


@app.get("/api/low-resource-mode")
def get_low_resource_mode() -> dict[str, Any]:
    return {"enabled": _get_low_resource_mode()}


@app.put("/api/low-resource-mode")
def put_low_resource_mode(payload: LowResourceModeUpdate) -> dict[str, Any]:
    enabled = _set_low_resource_mode(bool(payload.enabled))
    action_id = _enqueue_remote_action(
        "set_low_resource_mode",
        payload={"enabled": enabled},
        device_id=None,
    )
    return {"ok": True, "enabled": enabled, "action_id": action_id}


@app.post("/api/control/test-alarm")
def control_test_alarm(payload: TestAlarmRequest) -> dict[str, Any]:
    loudness = (payload.loudness_mode or "").strip().lower()
    if loudness and loudness not in ALARM_LOUDNESS_ALLOWED:
        loudness = ""
    sound_key = (payload.alarm_sound_key or "").strip()
    if sound_key and sound_key not in ALARM_SOUND_ALLOWED:
        sound_key = ""
    action_id = _enqueue_remote_action(
        "test_alarm",
        payload={"loudness_mode": loudness or None, "alarm_sound_key": sound_key or None},
        device_id=(payload.device_id or None),
    )
    return {"ok": True, "action_id": action_id}


@app.post("/api/control/stop-alarm")
def control_stop_alarm(payload: RemoteActionRequest) -> dict[str, Any]:
    action_id = _enqueue_remote_action("stop_alarm", payload={}, device_id=(payload.device_id or None))
    return {"ok": True, "action_id": action_id}


@app.get("/api/control/next")
def control_next(device_id: str = Query(..., min_length=1)) -> dict[str, Any]:
    # Never hand a restart_desktop_app back to the agent — backend owns relaunch.
    _expire_stale_control_actions(max_age_seconds=120)
    action = _next_remote_action_for_device(device_id=device_id)
    if not action:
        return {"ok": True, "action": None}
    # Extra guard: skip restart actions if any slipped through.
    if str(action.get("action") or "") in {"restart_desktop_app", "restart_backend"}:
        try:
            _complete_remote_action(
                action_id=int(action["action_id"]),
                status=REMOTE_ACTION_STATUS_DONE,
                detail="suppressed for agent (backend-owned control action)",
            )
        except Exception:
            pass
        return {"ok": True, "action": None}
    return {"ok": True, "action": action}


@app.post("/api/control/complete")
def control_complete(payload: RemoteActionComplete) -> dict[str, Any]:
    _complete_remote_action(action_id=int(payload.action_id), status=payload.status, detail=payload.detail)
    return {"ok": True}


@app.get("/api/dashboard-data")
def dashboard_data() -> dict[str, Any]:
    rules = get_rules()
    elapsed = _elapsed_today_seconds()
    devices = _device_statuses()
    reset_at = _get_setting(ELAPSED_RESET_AT_SETTING_KEY, "").strip()
    reset_ts = None
    if reset_at:
        try:
            reset_dt = datetime.fromisoformat(reset_at)
            reset_ts = reset_dt.timestamp()
        except Exception:
            reset_ts = None
    for device in devices:
        if device.get("is_online"):
            try:
                live = device.get("elapsed_today_seconds")
                last_seen = str(device.get("last_seen") or "")
                if live is None:
                    break
                if reset_ts is not None and last_seen:
                    last_dt = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=timezone.utc)
                    if last_dt.timestamp() < reset_ts:
                        break
                elapsed = float(live)
            except Exception:
                pass
            break
    no_tech = is_no_tech_day(rules.get("gaming_days"))
    times = day_time_status(
        elapsed_seconds=elapsed,
        daily_limit_minutes=int(rules.get("daily_limit_minutes") or 0),
        is_no_tech_day=no_tech,
    )
    return {
        "rules": rules,
        "sessions": list_sessions(limit=20)["sessions"],
        "devices": devices,
        "heartbeat_stale_seconds": HEARTBEAT_STALE_SECONDS,
        "server_time": now_iso(),
        "elapsed_today_seconds": elapsed,
        "raw_time_left_seconds": times["raw_time_left_seconds"],
        "time_left_seconds": times["time_left_seconds"],
        "over_limit_seconds": times["over_limit_seconds"],
        "is_no_tech_day": no_tech,
        "weekday_name": datetime.now().strftime("%A"),
        "agent_parent_stopped": is_agent_parent_stopped(),
        "elapsed_reset_at": _get_setting(ELAPSED_RESET_AT_SETTING_KEY, ""),
        "quit_passcode_enabled": _quit_passcode_enabled(),
        "overlay_scale": _get_overlay_scale(),
        "low_resource_mode": _get_low_resource_mode(),
        "parent_alerts": _recent_parent_alerts(limit=20),
    }


def _dashboard_html() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="theme-color" content="#7c3aed" />
  <link rel="manifest" href="/manifest.json" />
  <title>Kid's Gaming Timer</title>
  <style>
    :root { --bg:#0f172a; --card:#111827; --border:#334155; --text:#f8fafc; --muted:#94a3b8; --accent:#7c3aed; }
    * { box-sizing: border-box; }
    body { margin:0; font-family:Segoe UI, system-ui, sans-serif; background:linear-gradient(180deg,#0b1220,#111827); color:var(--text); }
    .wrap { max-width: 920px; margin: 0 auto; padding: 16px; }
    h1 { margin: 0 0 6px; font-size: 1.5rem; }
    .sub { color: var(--muted); margin-bottom: 16px; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 14px; margin-bottom: 14px; }
    .grid { display:grid; gap:10px; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); }
    label { display:block; font-size:.85rem; color:var(--muted); margin-bottom:4px; }
    input, select, button, textarea { width:100%; padding:10px; border-radius:10px; border:1px solid var(--border); background:#0b1220; color:var(--text); }
    button { cursor:pointer; background:var(--accent); border-color:#6d28d9; font-weight:600; }
    button.secondary { background:#1f2937; border-color:#475569; }
    .stats { display:grid; gap:10px; grid-template-columns: repeat(auto-fit,minmax(140px,1fr)); }
    .stat { background:#0b1220; border:1px solid var(--border); border-radius:12px; padding:10px; }
    .stat .k { color:var(--muted); font-size:.8rem; }
    .stat .v { font-size:1.2rem; font-weight:700; margin-top:4px; }
    .stat.alert { border-color: rgba(248,113,113,0.55); background: rgba(248,113,113,0.10); }
    .stat.alert .v { color:#f87171; }
    table { width:100%; border-collapse: collapse; font-size:.9rem; }
    th, td { border-bottom:1px solid var(--border); padding:8px 4px; text-align:left; vertical-align:top; }
    .small { color:var(--muted); font-size:.85rem; }
    .actions { display:flex; flex-wrap:wrap; gap:8px; }
    .actions button { width:auto; flex: 1 1 180px; }
    .install-banner { border:1px solid var(--border); border-radius:12px; padding:12px; margin-bottom:12px; }
    .day-grid { display:flex; flex-wrap:wrap; gap:8px; }
    .day-chip { display:inline-flex; flex-direction:column; align-items:center; gap:4px; margin:0; padding:8px 10px; border:1px solid var(--border); border-radius:10px; background:#0b1220; font-size:.9rem; color:var(--text); cursor:pointer; min-width:52px; }
    .day-chip input[type="checkbox"] { width:auto; padding:0; margin:0; flex:0 0 auto; accent-color:var(--accent); }
    .day-chip .day-name { font-size:.85rem; line-height:1.2; }
    #status { min-height: 1.2em; margin: 8px 0 0; }
    #offlineAlarmModal { display:none; position:fixed; inset:0; background:rgba(0,0,0,.72); z-index:30; padding:24px; }
    #offlineAlarmModal .panel { max-width:420px; margin:20vh auto; background:#1e293b; border:1px solid #f87171; border-radius:14px; padding:18px; }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>Kid's Gaming Timer</h1>
    <div class="sub">Parent phone dashboard — rules, live status, and remote controls</div>
    <div id="deviceStatusBanner" class="install-banner">
      <strong>Desktop agent status</strong>
      <div><span id="deviceStatusText">Checking device heartbeat…</span></div>
      <div style="margin-top:8px;"><button id="enableAlertsBtn" type="button" class="secondary">Enable phone alerts</button></div>
    </div>
    <div class="card">
      <div class="stats">
        <div class="stat"><div class="k">Daily limit</div><div class="v" id="dailyLimitDisplay">--</div></div>
        <div class="stat"><div class="k">Time left today</div><div class="v" id="timeLeftDisplay">--</div></div>
        <div class="stat"><div class="k">Time over today</div><div class="v" id="overLimitDisplay">--</div></div>
        <div class="stat"><div class="k">Elapsed today</div><div class="v" id="elapsedDisplay">--</div></div>
      </div>
      <div class="small" style="margin-top:10px;">Allowed window: <span id="windowDisplay">--</span> · Warnings: <span id="warningsDisplay">--</span></div>
      <div id="dayKindNote" class="small" style="margin-top:8px;"></div>
    </div>
    <div class="card">
      <h2 style="margin-top:0;">Rules</h2>
      <div class="grid">
        <div><label for="daily_limit_minutes">Daily limit (minutes)</label><input id="daily_limit_minutes" type="number" min="0" max="1440" /></div>
        <div><label for="warning_minutes">Warning minutes (comma-separated)</label><input id="warning_minutes" type="text" /></div>
        <div><label for="allowed_start">Allowed start</label><input id="allowed_start" type="time" /></div>
        <div><label for="allowed_end">Allowed end</label><input id="allowed_end" type="time" /></div>
        <div><label for="block_when_over">Block when over limit</label><select id="block_when_over"><option value="false">No</option><option value="true">Yes</option></select></div>
        <div><label for="alarm_interval_minutes">Alarm interval (minutes)</label><input id="alarm_interval_minutes" type="number" min="1" max="60" /></div>
        <div><label for="alarm_loudness_mode">Alarm loudness</label><select id="alarm_loudness_mode"><option value="quiet">Quiet</option><option value="normal">Normal</option><option value="loud">Loud</option></select></div>
        <div><label for="alarm_sound_key">Alarm sound</label><select id="alarm_sound_key">                <option value="mixkit-ambulance-siren-us-1642.wav">Ambulance siren</option>
                <option value="soundreality-civil-defense-siren-128262.mp3">Civil defense siren</option>
                <option value="ribhavagrawal-alarm-siren-sound-effect-type-01-294194.mp3">Alarm siren</option>
                <option value="11325622-air-raid-siren-sound-effect-241383.mp3">Air raid siren</option></select></div>
        <div><label for="no_tech_warning_interval_minutes">No-tech warning interval (minutes)</label><input id="no_tech_warning_interval_minutes" type="number" min="1" max="180" /></div>
      </div>
      <div style="margin-top:12px;">
        <div class="small" style="margin-bottom:6px;">Gaming days (tech days)</div>
        <div class="day-grid">
          <label class="day-chip"><input class="gaming-day-cb" type="checkbox" value="0" checked /><span class="day-name">Mon</span></label>
          <label class="day-chip"><input class="gaming-day-cb" type="checkbox" value="1" checked /><span class="day-name">Tue</span></label>
          <label class="day-chip"><input class="gaming-day-cb" type="checkbox" value="2" checked /><span class="day-name">Wed</span></label>
          <label class="day-chip"><input class="gaming-day-cb" type="checkbox" value="3" checked /><span class="day-name">Thu</span></label>
          <label class="day-chip"><input class="gaming-day-cb" type="checkbox" value="4" checked /><span class="day-name">Fri</span></label>
          <label class="day-chip"><input class="gaming-day-cb" type="checkbox" value="5" checked /><span class="day-name">Sat</span></label>
          <label class="day-chip"><input class="gaming-day-cb" type="checkbox" value="6" checked /><span class="day-name">Sun</span></label>
        </div>
      </div>
      <div class="actions" style="margin-top:12px;">
        <button id="saveBtn" type="button">Save settings</button>
        <button id="resetBtn" type="button" class="secondary">Reset defaults</button>
        <button id="refreshBtn" type="button" class="secondary">Refresh now</button>
      </div>
      <div id="status" class="small"></div>
    </div>
    <div class="card">
      <h2 style="margin-top:0;">Performance</h2>
      <div class="small">Low Resource Mode slows process scanning and overlay updates so gaming stays smooth. Time tracking stays close enough for daily limits (may miss a few minutes). Default scans are already minute-level; turn this on while he is playing if the PC still stutters.</div>
      <div class="actions" style="margin-top:10px;">
        <button id="lowResourceOnBtn" class="secondary" type="button">Enable Low Resource Mode</button>
        <button id="lowResourceOffBtn" class="secondary" type="button">Disable Low Resource Mode</button>
      </div>
      <div id="lowResourceStatus" class="small" style="margin-top:8px;">Status: …</div>
    </div>
    <div class="card">
      <h2 style="margin-top:0;">Quit protection</h2>
      <div class="grid" style="grid-template-columns: 1fr auto auto;">
        <div><label for="quit_passcode">4-digit parent passcode</label><input id="quit_passcode" type="password" maxlength="4" inputmode="numeric" /></div>
        <button id="saveQuitPasscodeBtn" type="button">Save passcode</button>
        <button id="clearQuitPasscodeBtn" type="button" class="secondary">Clear</button>
      </div>
      <div id="quitPasscodeStatus" class="small" style="margin-top:8px;"></div>
    </div>
    <div class="card">
      <h3 style="margin-top:0;">Manual parent controls</h3>
      <div class="small">Send immediate commands to the desktop agent.</div>
      <div class="grid" style="margin-top:10px; grid-template-columns: 1fr auto auto; align-items:end;">
        <div>
          <label for="internetOffMinutes">Internet off duration (minutes)</label>
          <select id="internetOffMinutes"><option value="15">15</option><option value="30">30</option><option value="60">60</option></select>
        </div>
        <button id="shutdownGamesBtn" class="secondary" type="button">Shut down all games now</button>
        <button id="internetOffBtn" class="secondary" type="button">Turn off internet now</button>
      </div>
      <div class="actions" style="margin-top:8px;">
        <button id="internetOnBtn" class="secondary" type="button">Re-enable internet now</button>
        <button id="disableGamingBtn" class="secondary" type="button">Disable gaming</button>
        <button id="enableGamingBtn" class="secondary" type="button">Enable gaming</button>
        <button id="enableMonitorBtn" class="secondary" type="button">Monitor only</button>
        <button id="disableMonitorBtn" class="secondary" type="button">Enforce rules</button>
        <button id="restartBackendBtn" class="secondary" type="button">Restart backend</button>
        <button id="restartDesktopBtn" class="secondary" type="button">Restart desktop app</button>
        <button id="stopDesktopBtn" class="secondary" type="button">Stop desktop app</button>
        <button id="restartWatchdogBtn" class="secondary" type="button">Restart watchdog</button>
        <button id="stopWatchdogBtn" class="secondary" type="button">Stop watchdog</button>
      </div>
      <div class="grid" style="margin-top:10px; grid-template-columns: 1fr auto; align-items:end;">
        <div>
          <label for="updatePackage">Remote update (zip of desktop-agent-bundle)</label>
          <input id="updatePackage" type="file" accept=".zip">
        </div>
        <button id="applyUpdateBtn" class="secondary" type="button">Push update to this PC</button>
      </div>
      <div class="actions" style="margin-top:8px;">
        <button id="testAlarmBtn" class="secondary" type="button">Test alarm on desktop</button>
        <button id="stopAlarmBtn" class="secondary" type="button">Stop alarm now</button>
      </div>
      <div class="grid" style="margin-top:10px; grid-template-columns: 1fr auto auto auto; align-items:end;">
        <div>
          <label for="overlayScaleDisplay">Desktop overlay size</label>
          <div id="overlayScaleDisplay" class="small">100% (Medium)</div>
        </div>
        <button id="overlaySmallBtn" class="secondary" type="button">Small</button>
        <button id="overlayMediumBtn" class="secondary" type="button">Medium</button>
        <button id="overlayLargeBtn" class="secondary" type="button">Large</button>
      </div>
      <div class="small" style="margin-top:8px;">Manual controls apply immediately (desktop updates within ~2 seconds) — no Save needed. Monitor only: track time but no auto blocks/kills/sirens. Overlay size is remembered; on the PC you can also drag the ◢ grip or use Ctrl+/Ctrl−.</div>
    </div>
    <div class="card">
      <h3 style="margin-top:0;">Add off-device gaming time</h3>
      <div class="small">Use for Xbox/PlayStation/Switch/mobile time.</div>
      <div class="grid" style="margin-top:10px; grid-template-columns: 160px 1fr auto; align-items:end;">
        <div><label for="manualTimeMinutes">Minutes</label><input id="manualTimeMinutes" type="number" min="1" max="1440" value="30" /></div>
        <div><label for="manualTimeNote">Note (optional)</label><input id="manualTimeNote" type="text" placeholder="e.g. Xbox session" /></div>
        <button id="addManualTimeBtn" type="button">Add time</button>
      </div>
      <div class="actions" style="margin-top:8px;">
        <button id="resetTodayBtn" class="secondary" type="button">Reset today's time</button>
      </div>
    </div>
    <div class="card">
      <h3 style="margin-top:0;">Recent sessions</h3>
      <table><thead><tr><th>Game</th><th>Device</th><th>Started</th><th>Duration</th></tr></thead><tbody id="sessionsBody"></tbody></table>
    </div>
    <div class="card">
      <h3 style="margin-top:0;">Parent alerts</h3>
      <table><thead><tr><th>When</th><th>Title</th><th>Message</th></tr></thead><tbody id="alertsBody"></tbody></table>
    </div>
  </div>
  <div id="offlineAlarmModal"><div class="panel"><strong>Device offline</strong><p id="offlineAlarmText"></p><button id="dismissAlarmBtn" type="button">Dismiss</button></div></div>
  <script>

    const statusEl = document.getElementById('status');
    const dailyLimitEl = document.getElementById('daily_limit_minutes');
    const warningEl = document.getElementById('warning_minutes');
    const allowedStartEl = document.getElementById('allowed_start');
    const allowedEndEl = document.getElementById('allowed_end');
    const blockWhenOverEl = document.getElementById('block_when_over');
    const alarmIntervalEl = document.getElementById('alarm_interval_minutes');
    const alarmLoudnessEl = document.getElementById('alarm_loudness_mode');
    const alarmSoundEl = document.getElementById('alarm_sound_key');
    const noTechIntervalEl = document.getElementById('no_tech_warning_interval_minutes');
    const dailyLimitDisplay = document.getElementById('dailyLimitDisplay');
    const timeLeftDisplay = document.getElementById('timeLeftDisplay');
    const overLimitDisplay = document.getElementById('overLimitDisplay');
    const elapsedDisplay = document.getElementById('elapsedDisplay');
    const windowDisplay = document.getElementById('windowDisplay');
    const warningsDisplay = document.getElementById('warningsDisplay');
    const dayKindNote = document.getElementById('dayKindNote');
    const sessionsBody = document.getElementById('sessionsBody');
    const alertsBody = document.getElementById('alertsBody');
    const deviceStatusBanner = document.getElementById('deviceStatusBanner');
    const deviceStatusText = document.getElementById('deviceStatusText');
    const enableAlertsBtn = document.getElementById('enableAlertsBtn');
    const offlineAlarmModal = document.getElementById('offlineAlarmModal');
    const offlineAlarmText = document.getElementById('offlineAlarmText');
    const dismissAlarmBtn = document.getElementById('dismissAlarmBtn');
    const quitPasscodeEl = document.getElementById('quit_passcode');
    const saveQuitPasscodeBtn = document.getElementById('saveQuitPasscodeBtn');
    const clearQuitPasscodeBtn = document.getElementById('clearQuitPasscodeBtn');
    const quitPasscodeStatusEl = document.getElementById('quitPasscodeStatus');
    const shutdownGamesBtn = document.getElementById('shutdownGamesBtn');
    const internetOffBtn = document.getElementById('internetOffBtn');
    const internetOnBtn = document.getElementById('internetOnBtn');
    const disableGamingBtn = document.getElementById('disableGamingBtn');
    const enableGamingBtn = document.getElementById('enableGamingBtn');
    const enableMonitorBtn = document.getElementById('enableMonitorBtn');
    const disableMonitorBtn = document.getElementById('disableMonitorBtn');
    const restartBackendBtn = document.getElementById('restartBackendBtn');
    const restartDesktopBtn = document.getElementById('restartDesktopBtn');
    const stopDesktopBtn = document.getElementById('stopDesktopBtn');
    const restartWatchdogBtn = document.getElementById('restartWatchdogBtn');
    const stopWatchdogBtn = document.getElementById('stopWatchdogBtn');
    const applyUpdateBtn = document.getElementById('applyUpdateBtn');
    const updatePackage = document.getElementById('updatePackage');
    const overlayScaleDisplay = document.getElementById('overlayScaleDisplay');
    const overlaySmallBtn = document.getElementById('overlaySmallBtn');
    const overlayMediumBtn = document.getElementById('overlayMediumBtn');
    const overlayLargeBtn = document.getElementById('overlayLargeBtn');
    const testAlarmBtn = document.getElementById('testAlarmBtn');
    const stopAlarmBtn = document.getElementById('stopAlarmBtn');
    let currentOverlayScale = 1.0;
    const OVERLAY_PRESETS = { small: 0.85, medium: 1.0, large: 1.25 };
    const internetOffMinutesEl = document.getElementById('internetOffMinutes');
    const manualTimeMinutesEl = document.getElementById('manualTimeMinutes');
    const manualTimeNoteEl = document.getElementById('manualTimeNote');
    const addManualTimeBtn = document.getElementById('addManualTimeBtn');
    const resetTodayBtn = document.getElementById('resetTodayBtn');
    const gamingDayCheckboxes = Array.from(document.querySelectorAll('.gaming-day-cb'));

    let hasUnsavedFormChanges = false;
    let refreshTimer = null;
    let offlineAlarmActive = false;
    let offlineAlarmAudio = null;
    let currentOfflineAlarmKey = null;
    let dismissedOfflineAlarmKey = null;
    const deviceOnlineState = new Map();

    function setStatus(text, ok = true) {
      statusEl.textContent = text;
      statusEl.style.color = ok ? '#86efac' : '#fca5a5';
    }

    function markFormDirty() { hasUnsavedFormChanges = true; }

    function secondsToDuration(totalSeconds) {
      const s = Math.max(0, Math.round(Number(totalSeconds) || 0));
      const h = Math.floor(s / 3600);
      const m = Math.floor((s % 3600) / 60);
      const sec = s % 60;
      if (h > 0) return `${h}h ${m}m`;
      return `${m}m ${sec}s`;
    }

    async function fetchJsonWithTimeout(url, options = {}, timeoutMs = 12000) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      try {
        const response = await fetch(url, { cache: 'no-store', signal: controller.signal, ...options });
        if (!response.ok) throw new Error(await response.text());
        return await response.json();
      } finally {
        clearTimeout(timer);
      }
    }

    function selectedGamingDays() {
      return gamingDayCheckboxes.filter(cb => cb.checked).map(cb => Number(cb.value));
    }

    function applyGamingDays(days) {
      const set = new Set((days || []).map(Number));
      gamingDayCheckboxes.forEach(cb => { cb.checked = set.has(Number(cb.value)); });
    }

    function updateQuitPasscodeUi(enabled) {
      quitPasscodeStatusEl.textContent = enabled ? 'Quit passcode is enabled.' : 'Quit passcode is not set.';
    }

    function stopOfflineAlarm() {
      offlineAlarmActive = false;
      if (offlineAlarmAudio) {
        try { offlineAlarmAudio.pause(); } catch (e) {}
        offlineAlarmAudio = null;
      }
      if (offlineAlarmModal) offlineAlarmModal.style.display = 'none';
    }

    function startOfflineAlarm(message, alarmKey) {
      currentOfflineAlarmKey = alarmKey;
      offlineAlarmActive = true;
      if (offlineAlarmModal) {
        offlineAlarmText.textContent = message;
        offlineAlarmModal.style.display = 'block';
      }
      if (window.AudioContext || window.webkitAudioContext) {
        try {
          const ctx = new (window.AudioContext || window.webkitAudioContext)();
          const osc = ctx.createOscillator();
          const gain = ctx.createGain();
          osc.type = 'square';
          osc.frequency.value = 880;
          gain.gain.value = 0.08;
          osc.connect(gain);
          gain.connect(ctx.destination);
          osc.start();
          offlineAlarmAudio = { pause: () => { try { osc.stop(); ctx.close(); } catch (e) {} } };
        } catch (e) {}
      }
    }

    async function triggerPhoneAlert(title, body) {
      if (!('Notification' in window)) return;
      if (Notification.permission !== 'granted') return;
      try { new Notification(title, { body }); } catch (e) {}
    }

    function renderDeviceStatus(devices) {
      if (!devices.length) {
        deviceStatusText.textContent = 'No desktop agent heartbeat received yet.';
        deviceStatusBanner.style.borderColor = 'rgba(251,191,36,0.45)';
        deviceStatusBanner.style.background = 'rgba(251,191,36,0.14)';
        deviceStatusBanner.style.color = '#fde68a';
        return;
      }
      for (const device of devices) deviceOnlineState.set(device.device_id, Boolean(device.is_online));
      const online = devices.filter(d => d.is_online);
      const offline = devices.filter(d => !d.is_online);
      if (online.length > 0) {
        const d = online[0];
        const modes = [];
        if (d.internet_block_active) {
          const remMin = Math.ceil((d.internet_block_remaining_seconds || 0) / 60);
          modes.push('INTERNET DISABLED' + (remMin > 0 ? ` (${remMin}m)` : ''));
        }
        if (d.monitor_only) modes.push('MONITOR ONLY');
        if (d.gaming_disabled) modes.push('GAMING DISABLED');
        let statusText = `${d.device_id} is online` + (modes.length ? ' — ' + modes.join(' · ') : '.');
        deviceStatusText.textContent = statusText;
        const blocked = modes.length > 0;
        deviceStatusBanner.style.borderColor = blocked ? 'rgba(248,113,113,0.6)' : 'rgba(34,197,94,0.45)';
        deviceStatusBanner.style.background = blocked ? 'rgba(248,113,113,0.18)' : 'rgba(34,197,94,0.14)';
        deviceStatusBanner.style.color = blocked ? '#fecaca' : '#bbf7d0';
        currentOfflineAlarmKey = null;
        dismissedOfflineAlarmKey = null;
        stopOfflineAlarm();
        return;
      }
      if (offline.length) {
        const first = offline[0];
        const msg = `${first.device_id} appears offline. Last seen ${first.age_seconds}s ago.`;
        const alarmKey = `${first.device_id}:${first.last_seen}`;
        if (dismissedOfflineAlarmKey !== alarmKey && !offlineAlarmActive) {
          startOfflineAlarm(msg, alarmKey);
          triggerPhoneAlert("Kid's Gaming Timer", msg);
        }
        deviceStatusText.textContent = msg;
        deviceStatusBanner.style.borderColor = 'rgba(248,113,113,0.5)';
        deviceStatusBanner.style.background = 'rgba(248,113,113,0.14)';
        deviceStatusBanner.style.color = '#fecaca';
      }
    }

    async function loadData() {
      const data = await fetchJsonWithTimeout('/api/dashboard-data');
      const rules = data.rules || {};
      if (!hasUnsavedFormChanges) {
        dailyLimitEl.value = rules.daily_limit_minutes;
        warningEl.value = (rules.warning_minutes || []).join(',');
        allowedStartEl.value = rules.allowed_start;
        allowedEndEl.value = rules.allowed_end;
        blockWhenOverEl.value = String(Boolean(rules.block_when_over));
        alarmIntervalEl.value = String(rules.alarm_interval_minutes || 5);
        alarmLoudnessEl.value = String(rules.alarm_loudness_mode || 'normal');
        alarmSoundEl.value = String(rules.alarm_sound_key || 'mixkit-ambulance-siren-us-1642.wav');
        noTechIntervalEl.value = String(rules.no_tech_warning_interval_minutes || 15);
        applyGamingDays(rules.gaming_days || [0,1,2,3,4,5,6]);
      }
      dailyLimitDisplay.textContent = secondsToDuration((rules.daily_limit_minutes || 0) * 60);
      const noTech = Boolean(data.is_no_tech_day);
      const elapsed = Number(data.elapsed_today_seconds || 0);
      const tl = noTech ? 0 : (data.time_left_seconds == null ? 0 : Number(data.time_left_seconds));
      const over = noTech ? elapsed : (data.over_limit_seconds == null ? 0 : Number(data.over_limit_seconds));
      timeLeftDisplay.textContent = secondsToDuration(tl);
      timeLeftDisplay.style.color = (noTech || tl <= 0) ? '#f87171' : (tl <= 600 ? '#fb923c' : '#86efac');
      overLimitDisplay.textContent = over > 0 ? '+' + secondsToDuration(over) : '—';
      overLimitDisplay.style.color = over > 0 ? '#f87171' : '';
      elapsedDisplay.textContent = secondsToDuration(elapsed);
      elapsedDisplay.style.color = (noTech && elapsed > 0) ? '#f87171' : '';
      timeLeftDisplay.parentElement.classList.toggle('alert', noTech || tl <= 0);
      overLimitDisplay.parentElement.classList.toggle('alert', over > 0);
      elapsedDisplay.parentElement.classList.toggle('alert', noTech && elapsed > 0);
      if (dayKindNote) {
        if (noTech) {
          const dayName = data.weekday_name || 'Today';
          dayKindNote.textContent = elapsed > 0
            ? `${dayName} is a no-tech day. Time left is 0. Play time is counted in red.`
            : `${dayName} is a no-tech day. Time left is 0.`;
          dayKindNote.style.color = '#fca5a5';
        } else {
          dayKindNote.textContent = '';
        }
      }
      windowDisplay.textContent = (rules.allowed_start || '--:--') + ' → ' + (rules.allowed_end || '--:--');
      warningsDisplay.textContent = (rules.warning_minutes || []).join(' min, ') + ' min';
      updateQuitPasscodeUi(Boolean(data.quit_passcode_enabled));
      if (data.overlay_scale != null) updateOverlayScaleDisplay(data.overlay_scale);
      updateLowResourceUi(Boolean(data.low_resource_mode));
      sessionsBody.innerHTML = (data.sessions || []).map(s => {
        const dur = s.duration_seconds != null ? secondsToDuration(s.duration_seconds) : 'active';
        return `<tr><td>${s.game_name}</td><td>${s.device_id}</td><td>${(s.started_at||'').slice(11,16)}</td><td>${dur}</td></tr>`;
      }).join('') || '<tr><td colspan="4">No sessions yet.</td></tr>';
      alertsBody.innerHTML = (data.parent_alerts || []).map(a =>
        `<tr><td>${a.created_at || ''}</td><td>${a.title}</td><td>${a.message}</td></tr>`
      ).join('') || '<tr><td colspan="3">No alerts yet.</td></tr>';
      renderDeviceStatus(data.devices || []);
      setStatus('Dashboard updated ' + new Date().toLocaleTimeString());
    }

    async function saveSettings() {
      const payload = {
        daily_limit_minutes: Number(dailyLimitEl.value || 0),
        allowed_start: allowedStartEl.value,
        allowed_end: allowedEndEl.value,
        warning_minutes: String(warningEl.value || '').split(',').map(v => Number(v.trim())).filter(v => !Number.isNaN(v)),
        block_when_over: blockWhenOverEl.value === 'true',
        alarm_interval_minutes: Number(alarmIntervalEl.value || 5),
        alarm_loudness_mode: alarmLoudnessEl.value,
        alarm_sound_key: alarmSoundEl.value,
        gaming_days: selectedGamingDays(),
        no_tech_warning_interval_minutes: Number(noTechIntervalEl.value || 15),
      };
      const response = await fetch('/api/rules', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), cache: 'no-store' });
      if (!response.ok) { setStatus('Could not save settings: ' + await response.text(), false); return; }
      hasUnsavedFormChanges = false;
      setStatus('Settings saved. Desktop overlay should update within about 20 seconds.');
      await loadData();
    }

    async function resetSettings() {
      if (!confirm('Reset all rules to defaults?')) return;
      const response = await fetch('/api/rules/reset', { method: 'POST', cache: 'no-store' });
      if (!response.ok) { setStatus('Reset failed: ' + await response.text(), false); return; }
      hasUnsavedFormChanges = false;
      setStatus('Rules reset to defaults.');
      await loadData();
    }

    async function saveQuitPasscode() {
      const code = String(quitPasscodeEl.value || '').trim();
      const response = await fetch('/api/quit-passcode', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ passcode: code }), cache: 'no-store' });
      if (!response.ok) { setStatus('Could not save passcode: ' + await response.text(), false); return; }
      quitPasscodeEl.value = '';
      setStatus('Quit passcode saved.');
      await loadData();
    }

    async function clearQuitPasscode() {
      const response = await fetch('/api/quit-passcode', { method: 'DELETE', cache: 'no-store' });
      if (!response.ok) { setStatus('Could not clear passcode: ' + await response.text(), false); return; }
      setStatus('Quit passcode cleared.');
      await loadData();
    }

    async function postControl(path, body = {}) {
      const response = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, cache: 'no-store', body: JSON.stringify(body) });
      if (!response.ok) throw new Error(await response.text());
    }

    async function sendShutdownGamesCommand() {
      if (!confirm('Shut down all detected games on the child PC now?')) return;
      try { await postControl('/api/control/shutdown-games'); setStatus('Shutdown-games command sent.'); }
      catch (e) { setStatus('Shutdown failed: ' + e.message, false); }
    }

    async function sendInternetOffCommand() {
      const mins = Number(internetOffMinutesEl.value || 15);
      if (!confirm(`Turn off internet on the child PC for ${mins} minutes?`)) return;
      try { await postControl('/api/control/internet-off', { duration_minutes: mins }); setStatus('Internet-off command sent.'); }
      catch (e) { setStatus('Internet-off failed: ' + e.message, false); }
    }

    async function sendInternetOnCommand() {
      if (!confirm('Re-enable internet on the child PC immediately?')) return;
      try { await postControl('/api/control/internet-on'); setStatus('Internet re-enable command sent.'); }
      catch (e) { setStatus('Internet-on failed: ' + e.message, false); }
    }

    async function sendDisableGaming() {
      try { await postControl('/api/control/disable-gaming'); setStatus('Disable gaming command sent.'); }
      catch (e) { setStatus(e.message, false); }
    }
    async function sendEnableGaming() {
      try { await postControl('/api/control/enable-gaming'); setStatus('Enable gaming command sent.'); }
      catch (e) { setStatus(e.message, false); }
    }
    async function sendEnableMonitor() {
      try {
        await postControl('/api/control/enable-monitor-mode');
        setStatus('Monitor-only mode sent — applies on desktop within ~8–15 seconds (no Save needed).');
      } catch (e) { setStatus(e.message, false); }
    }
    async function sendDisableMonitor() {
      try {
        await postControl('/api/control/disable-monitor-mode');
        setStatus('Rule enforcement sent — applies on desktop within ~8–15 seconds (no Save needed).');
      } catch (e) { setStatus(e.message, false); }
    }
    async function sendRestartBackend() {
      try {
        await postControl('/api/control/restart-backend');
        setStatus('Backend restart requested (immediate command).');
      } catch (e) { setStatus(e.message, false); }
    }

    async function sendRestartDesktopApp() {
      if (!confirm('Restart the desktop timer app on the child PC? This will close any duplicate instances and start one clean copy.')) return;
      try {
        await postControl('/api/control/restart-desktop-app');
        setStatus('Desktop app restart requested (immediate).');
      } catch (e) { setStatus('Desktop restart failed: ' + e.message, false); }
    }

    async function sendStopDesktopApp() {
      if (!confirm('Stop the desktop timer on the child PC? It will stay off until you restart it from this phone or start it on the PC. The watchdog will not bring it back.')) return;
      try {
        await postControl('/api/control/stop-desktop-app');
        setStatus('Desktop app stopped. It will stay off until you restart it.');
      } catch (e) { setStatus('Desktop stop failed: ' + e.message, false); }
    }

    async function sendRestartWatchdog() {
      if (!confirm('Re-enable and run the Gaming Timer Watchdog on the child PC?')) return;
      try {
        await postControl('/api/control/restart-watchdog');
        setStatus('Watchdog restart requested (immediate).');
      } catch (e) { setStatus('Watchdog restart failed: ' + e.message, false); }
    }

    async function sendStopWatchdog() {
      if (!confirm('Stop and disable the watchdog on the child PC? It will not auto-restart the timer until you tap Restart watchdog.')) return;
      try {
        await postControl('/api/control/stop-watchdog');
        setStatus('Watchdog stopped and disabled.');
      } catch (e) { setStatus('Watchdog stop failed: ' + e.message, false); }
    }

    async function sendApplyUpdate() {
      const file = updatePackage && updatePackage.files && updatePackage.files[0];
      if (!file) { setStatus('Choose a desktop-agent-bundle .zip first.', false); return; }
      if (!confirm('Push this update to the child PC over Tailscale? The timer will restart by itself. Rules and history are preserved.')) return;
      setStatus('Uploading update (' + Math.round(file.size / 1048576) + ' MB). Keep this page open...');
      try {
        const body = new FormData();
        body.append('package', file, file.name);
        const response = await fetch('/api/control/apply-update', { method: 'POST', body, cache: 'no-store' });
        const text = await response.text();
        if (!response.ok) throw new Error(text);
        setStatus('Update accepted. Overlay should come back in about 30–60 seconds. Refresh this page after that.');
      } catch (e) {
        setStatus('Remote update failed: ' + e.message, false);
      }
    }

    function overlayPresetLabel(scale) {
      const s = Number(scale) || 1.0;
      if (Math.abs(s - OVERLAY_PRESETS.small) < 0.03) return 'Small';
      if (Math.abs(s - OVERLAY_PRESETS.large) < 0.03) return 'Large';
      if (Math.abs(s - OVERLAY_PRESETS.medium) < 0.03) return 'Medium';
      return 'Custom';
    }

    function updateOverlayScaleDisplay(scale) {
      currentOverlayScale = Number(scale) || 1.0;
      if (overlayScaleDisplay) {
        overlayScaleDisplay.textContent =
          Math.round(currentOverlayScale * 100) + '% (' + overlayPresetLabel(currentOverlayScale) + ')';
      }
    }

    const lowResourceStatusEl = document.getElementById('lowResourceStatus');
    const lowResourceOnBtn = document.getElementById('lowResourceOnBtn');
    const lowResourceOffBtn = document.getElementById('lowResourceOffBtn');

    function updateLowResourceUi(enabled) {
      if (!lowResourceStatusEl) return;
      lowResourceStatusEl.textContent = enabled
        ? 'Status: ON — desktop agent uses slower scans (better for gaming performance).'
        : 'Status: OFF — normal (already gentle) scan intervals.';
      lowResourceStatusEl.style.color = enabled ? '#86efac' : 'var(--muted)';
    }

    async function setLowResourceMode(enabled) {
      try {
        const response = await fetch('/api/low-resource-mode', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          cache: 'no-store',
          body: JSON.stringify({ enabled: Boolean(enabled) }),
        });
        if (!response.ok) {
          setStatus('Could not set Low Resource Mode: ' + await response.text(), false);
          return;
        }
        const data = await response.json();
        updateLowResourceUi(Boolean(data.enabled));
        setStatus(
          data.enabled
            ? 'Low Resource Mode enabled — desktop applies within ~8–15 seconds.'
            : 'Low Resource Mode disabled — desktop applies within ~8–15 seconds.'
        );
      } catch (e) {
        setStatus('Low Resource Mode failed: ' + e.message, false);
      }
    }

    async function setOverlayScale(scale) {
      const clamped = Math.max(0.75, Math.min(1.5, Number(scale) || 1.0));
      const response = await fetch('/api/overlay-scale', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        cache: 'no-store',
        body: JSON.stringify({ scale: clamped }),
      });
      if (!response.ok) {
        setStatus('Could not set overlay size: ' + await response.text(), false);
        return;
      }
      const data = await response.json();
      updateOverlayScaleDisplay(data.scale);
      setStatus(
        'Overlay size set to ' + Math.round((data.scale || clamped) * 100) +
        '% (' + overlayPresetLabel(data.scale || clamped) + ') — applies within ~8–15 seconds.'
      );
    }

    async function sendTestAlarmCommand() {
      const response = await fetch('/api/control/test-alarm', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        cache: 'no-store',
        body: JSON.stringify({
          loudness_mode: String(alarmLoudnessEl.value || 'normal'),
          alarm_sound_key: String(alarmSoundEl.value || 'mixkit-ambulance-siren-us-1642.wav'),
        }),
      });
      if (!response.ok) {
        const text = await response.text();
        setStatus(`Could not send test alarm: ${text}`, false);
        return;
      }
      setStatus('Test alarm command sent. Desktop should play siren within ~5 seconds.');
    }

    async function sendStopAlarmCommand() {
      try { await postControl('/api/control/stop-alarm'); setStatus('Stop alarm command sent.'); }
      catch (e) { setStatus(e.message, false); }
    }

    async function addManualTime() {
      const minutes = Number(manualTimeMinutesEl.value || 0);
      if (minutes < 1) { setStatus('Enter at least 1 minute.', false); return; }
      const note = (manualTimeNoteEl.value || '').trim();
      const response = await fetch('/api/manual-time/add', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, cache: 'no-store',
        body: JSON.stringify({ minutes: Math.floor(minutes), note }),
      });
      if (!response.ok) { setStatus('Could not add manual time: ' + await response.text(), false); return; }
      manualTimeNoteEl.value = '';
      setStatus(`Added ${Math.floor(minutes)} minute(s) of off-device gaming time.`);
      await loadData();
    }

    async function resetTodayTime() {
      if (!confirm("Zero today's used time? He gets a full daily limit again. Session history is kept. The overlay updates in about 20 seconds.")) return;
      try {
        await postControl('/api/control/reset-today-time');
        setStatus("Today's time reset. Overlay should show a full limit within about 20 seconds.");
        await loadData();
      } catch (e) {
        setStatus('Reset today failed: ' + e.message, false);
      }
    }

    async function refreshApp() {
      try { await loadData(); } catch (e) { setStatus('Refresh failed: ' + e.message, false); }
    }

    document.getElementById('saveBtn').addEventListener('click', saveSettings);
    document.getElementById('resetBtn').addEventListener('click', resetSettings);
    document.getElementById('refreshBtn').addEventListener('click', refreshApp);
    saveQuitPasscodeBtn.addEventListener('click', saveQuitPasscode);
    clearQuitPasscodeBtn.addEventListener('click', clearQuitPasscode);
    shutdownGamesBtn.addEventListener('click', sendShutdownGamesCommand);
    internetOffBtn.addEventListener('click', sendInternetOffCommand);
    if (internetOnBtn) internetOnBtn.addEventListener('click', sendInternetOnCommand);
    if (disableGamingBtn) disableGamingBtn.addEventListener('click', sendDisableGaming);
    if (enableGamingBtn) enableGamingBtn.addEventListener('click', sendEnableGaming);
    if (enableMonitorBtn) enableMonitorBtn.addEventListener('click', sendEnableMonitor);
    if (disableMonitorBtn) disableMonitorBtn.addEventListener('click', sendDisableMonitor);
    if (restartBackendBtn) restartBackendBtn.addEventListener('click', sendRestartBackend);
    if (restartDesktopBtn) restartDesktopBtn.addEventListener('click', sendRestartDesktopApp);
    if (stopDesktopBtn) stopDesktopBtn.addEventListener('click', sendStopDesktopApp);
    if (restartWatchdogBtn) restartWatchdogBtn.addEventListener('click', sendRestartWatchdog);
    if (stopWatchdogBtn) stopWatchdogBtn.addEventListener('click', sendStopWatchdog);
    if (applyUpdateBtn) applyUpdateBtn.addEventListener('click', sendApplyUpdate);
    if (overlaySmallBtn) overlaySmallBtn.addEventListener('click', () => setOverlayScale(OVERLAY_PRESETS.small));
    if (overlayMediumBtn) overlayMediumBtn.addEventListener('click', () => setOverlayScale(OVERLAY_PRESETS.medium));
    if (overlayLargeBtn) overlayLargeBtn.addEventListener('click', () => setOverlayScale(OVERLAY_PRESETS.large));
    if (lowResourceOnBtn) lowResourceOnBtn.addEventListener('click', () => setLowResourceMode(true));
    if (lowResourceOffBtn) lowResourceOffBtn.addEventListener('click', () => setLowResourceMode(false));
    testAlarmBtn.addEventListener('click', sendTestAlarmCommand);
    stopAlarmBtn.addEventListener('click', sendStopAlarmCommand);
    addManualTimeBtn.addEventListener('click', addManualTime);
    if (resetTodayBtn) resetTodayBtn.addEventListener('click', resetTodayTime);
    enableAlertsBtn.addEventListener('click', async () => {
      if (!('Notification' in window)) { setStatus('Notifications not supported.', false); return; }
      const perm = await Notification.requestPermission();
      setStatus(perm === 'granted' ? 'Phone alerts enabled.' : 'Phone alerts not granted.', perm === 'granted');
    });
    dismissAlarmBtn.addEventListener('click', () => {
      dismissedOfflineAlarmKey = currentOfflineAlarmKey;
      stopOfflineAlarm();
    });
    [dailyLimitEl, warningEl, allowedStartEl, allowedEndEl, blockWhenOverEl, alarmIntervalEl, alarmLoudnessEl, alarmSoundEl, noTechIntervalEl]
      .forEach(el => { el.addEventListener('input', markFormDirty); el.addEventListener('change', markFormDirty); });
    gamingDayCheckboxes.forEach(cb => cb.addEventListener('change', markFormDirty));

    refreshApp();
    refreshTimer = setInterval(refreshApp, 15000);

  </script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def dashboard() -> HTMLResponse:
    return HTMLResponse(
        _dashboard_html(),
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )
