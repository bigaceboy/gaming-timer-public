from __future__ import annotations

import calendar as calendar_module
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import atexit
import ctypes
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import struct
import sys
import queue
import tempfile
import threading
import time as time_module
import tkinter as tk
from tkinter import simpledialog
from typing import Any, Callable
from urllib.request import Request, urlopen
import wave

import psutil
try:
    import winsound
except Exception:  # pragma: no cover - optional dependency
    winsound = None

try:
    from screeninfo import get_monitors
except Exception:  # pragma: no cover - optional dependency
    get_monitors = None

try:
    import pystray
    from PIL import Image, ImageDraw
except Exception:  # pragma: no cover - optional dependency
    pystray = None
    Image = None
    ImageDraw = None

try:
    from winotify import Notification, audio
except Exception:  # pragma: no cover - optional dependency
    Notification = None
    audio = None


_SINGLETON_LOCK_PATH = Path(tempfile.gettempdir()) / "gaming_timer_desktop_agent.lock"
_ALIVE_PATH = Path(tempfile.gettempdir()) / "gaming_timer_desktop_agent.alive"
_STOPPED_PATH = Path(tempfile.gettempdir()) / "gaming_timer_desktop_agent.stopped"
_singleton_lock_handle = None


def _mark_parent_stopped() -> None:
    try:
        _STOPPED_PATH.write_text(str(time_module.time()), encoding="utf-8")
    except Exception:
        pass


def _clear_parent_stopped() -> None:
    try:
        _STOPPED_PATH.unlink(missing_ok=True)
    except Exception:
        pass

OVERLAY_SCALE_MIN = 0.75
OVERLAY_SCALE_MAX = 1.5
OVERLAY_SCALE_DEFAULT = 1.0
OVERLAY_SCALE_STEP = 0.1
# Quick size presets (phone Small / Medium / Large buttons)
OVERLAY_SCALE_PRESETS = {
    "small": 0.85,
    "medium": 1.0,
    "large": 1.25,
}
# Minimum free-resize window size (pixels)
OVERLAY_RESIZE_MIN_W = 280
OVERLAY_RESIZE_MIN_H = 320
OVERLAY_RESIZE_GRIP_PX = 18


def _process_looks_like_agent(proc: psutil.Process) -> bool:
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
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False
    except Exception:
        return False
    return False


def _agent_process_still_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        return _process_looks_like_agent(psutil.Process(pid))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False
    except Exception:
        return False


def _list_other_agent_pids(exclude_pid: int | None = None) -> list[int]:
    self_pid = int(exclude_pid if exclude_pid is not None else os.getpid())
    pids: list[int] = []
    try:
        for proc in psutil.process_iter(["pid"]):
            try:
                pid = int(proc.info.get("pid") or proc.pid)
            except Exception:
                continue
            if pid <= 0 or pid == self_pid:
                continue
            try:
                if _process_looks_like_agent(proc):
                    pids.append(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            except Exception:
                continue
    except Exception:
        pass
    return pids


def _kill_other_agent_instances(exclude_pid: int | None = None) -> int:
    """Terminate every other desktop-agent process so only one instance remains."""
    killed = 0
    for pid in _list_other_agent_pids(exclude_pid=exclude_pid):
        try:
            proc = psutil.Process(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        except Exception:
            continue
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        except Exception:
            pass
        try:
            proc.wait(timeout=2)
        except (psutil.TimeoutExpired, psutil.NoSuchProcess):
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
        except Exception:
            pass
        if not psutil.pid_exists(pid):
            killed += 1
            print(f"[gaming-timer] Stopped older desktop agent pid={pid}", flush=True)
    return killed


def _clear_stale_singleton_files() -> None:
    try:
        if _SINGLETON_LOCK_PATH.exists():
            raw = _SINGLETON_LOCK_PATH.read_text(encoding="utf-8").strip()
            try:
                lock_pid = int(raw)
            except ValueError:
                lock_pid = 0
            if lock_pid <= 0 or lock_pid == os.getpid() or not _agent_process_still_running(lock_pid):
                _SINGLETON_LOCK_PATH.unlink(missing_ok=True)
    except Exception:
        try:
            _SINGLETON_LOCK_PATH.unlink(missing_ok=True)
        except Exception:
            pass


def _release_singleton_lock() -> None:
    global _singleton_lock_handle
    try:
        if _singleton_lock_handle is not None:
            if sys.platform == "win32":
                import msvcrt

                try:
                    _singleton_lock_handle.seek(0)
                    msvcrt.locking(_singleton_lock_handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            _singleton_lock_handle.close()
            _singleton_lock_handle = None
        if _SINGLETON_LOCK_PATH.exists():
            try:
                raw = _SINGLETON_LOCK_PATH.read_text(encoding="utf-8").strip()
                if raw == str(os.getpid()):
                    _SINGLETON_LOCK_PATH.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass


def _acquire_singleton_lock(retry: int = 0) -> bool:
    global _singleton_lock_handle
    current_pid = os.getpid()
    try:
        _singleton_lock_handle = open(_SINGLETON_LOCK_PATH, "a+b")
        if sys.platform == "win32":
            import msvcrt

            try:
                msvcrt.locking(_singleton_lock_handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                _singleton_lock_handle.seek(0)
                raw = _singleton_lock_handle.read().decode("utf-8", errors="ignore").strip()
                try:
                    existing_pid = int(raw)
                except ValueError:
                    existing_pid = 0
                _singleton_lock_handle.close()
                _singleton_lock_handle = None
                if existing_pid != current_pid and _agent_process_still_running(existing_pid):
                    # Force single-instance: stop the older holder, then retry.
                    try:
                        old = psutil.Process(existing_pid)
                        old.terminate()
                        try:
                            old.wait(timeout=2)
                        except psutil.TimeoutExpired:
                            old.kill()
                        print(
                            f"[gaming-timer] Stopped lock-holder desktop agent pid={existing_pid}",
                            flush=True,
                        )
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                    except Exception as exc:
                        print(f"[gaming-timer] Could not stop lock-holder pid={existing_pid}: {exc}", flush=True)
                        return False
                    time_module.sleep(0.25)
                try:
                    _SINGLETON_LOCK_PATH.unlink(missing_ok=True)
                except Exception:
                    return False
                if retry >= 3:
                    return False
                return _acquire_singleton_lock(retry=retry + 1)
        _singleton_lock_handle.seek(0)
        _singleton_lock_handle.truncate()
        _singleton_lock_handle.write(str(current_pid).encode("utf-8"))
        _singleton_lock_handle.flush()
        atexit.register(_release_singleton_lock)
        return True
    except Exception:
        return False


def _ensure_single_agent_instance() -> bool:
    """Kill peer agents, clear stale locks, and acquire the singleton lock."""
    killed = _kill_other_agent_instances()
    if killed:
        time_module.sleep(0.35)
    _clear_stale_singleton_files()
    if _acquire_singleton_lock():
        return True
    # One more aggressive pass if another instance raced us.
    _kill_other_agent_instances()
    time_module.sleep(0.35)
    _clear_stale_singleton_files()
    return _acquire_singleton_lock()


def _clamp_overlay_scale(value: float) -> float:
    try:
        scale = float(value)
    except Exception:
        scale = OVERLAY_SCALE_DEFAULT
    scale = max(OVERLAY_SCALE_MIN, min(OVERLAY_SCALE_MAX, scale))
    return round(scale, 2)


def _set_process_priority_below_normal() -> None:
    """Prefer Below Normal so games keep more CPU while the timer is running."""
    if sys.platform != "win32":
        return
    try:
        proc = psutil.Process(os.getpid())
        below = getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", None)
        if below is not None:
            proc.nice(below)
            print("[gaming-timer] Process priority set to Below Normal", flush=True)
            return
        # Portable fallback if class constant is missing.
        proc.nice(10)
        print("[gaming-timer] Process priority lowered (nice=10)", flush=True)
    except Exception as exc:
        print(f"[gaming-timer] Could not set process priority: {exc}", flush=True)


def _app_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _load_env_file(path: Path, *, override: bool = False) -> None:
    try:
        if not path.exists():
            return
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if not key:
                continue
            if override:
                os.environ[key] = value
            else:
                os.environ.setdefault(key, value)
    except Exception as exc:
        print(f"[gaming-timer] Could not load env file {path}: {exc}", flush=True)


def _load_runtime_settings() -> None:
    base = _app_base_dir()
    _load_env_file(base / ".env")
    _load_env_file(base / "desktop_agent.env", override=True)
    _load_env_file(base / "config" / "desktop_agent.env", override=True)


_load_runtime_settings()

APP_NAME = "Kid's Gaming Timer"
API_BASE_URL = os.getenv("GAMING_TIMER_API_BASE_URL", "http://127.0.0.1:8000")
DEVICE_ID = os.getenv("GAMING_TIMER_DEVICE_ID", socket.gethostname())
# Defaults are intentionally gentle: accurate-to-the-minute is enough for daily limits.
# Env overrides still work for power users.
POLL_SECONDS = int(os.getenv("GAMING_TIMER_POLL_SECONDS", "30"))  # active (session / recent play)
POLL_IDLE_SECONDS = int(os.getenv("GAMING_TIMER_POLL_IDLE_SECONDS", "60"))
RULE_REFRESH_SECONDS = int(os.getenv("GAMING_TIMER_RULE_REFRESH_SECONDS", "20"))
# Parent phone controls (monitor-only, restarts, etc.) are applied on this poll interval.
CONTROL_POLL_SECONDS = int(os.getenv("GAMING_TIMER_CONTROL_POLL_SECONDS", "20"))
UI_QUEUE_MS = int(os.getenv("GAMING_TIMER_UI_QUEUE_MS", "400"))
HEARTBEAT_SECONDS = int(os.getenv("GAMING_TIMER_HEARTBEAT_SECONDS", "60"))
BACKEND_CHECK_SECONDS = int(os.getenv("GAMING_TIMER_BACKEND_CHECK_SECONDS", "180"))
# Low Resource Mode (phone toggle) — even slower probing while still functional.
LR_POLL_SECONDS = int(os.getenv("GAMING_TIMER_LR_POLL_SECONDS", "45"))
LR_POLL_IDLE_SECONDS = int(os.getenv("GAMING_TIMER_LR_POLL_IDLE_SECONDS", "90"))
LR_CONTROL_POLL_SECONDS = int(os.getenv("GAMING_TIMER_LR_CONTROL_POLL_SECONDS", "30"))
LR_UI_QUEUE_MS = int(os.getenv("GAMING_TIMER_LR_UI_QUEUE_MS", "500"))
LR_RULE_REFRESH_SECONDS = int(os.getenv("GAMING_TIMER_LR_RULE_REFRESH_SECONDS", "30"))
# While a known game PID is alive, only do a full process scan every N ticks.
SESSION_FULL_SCAN_EVERY_N_TICKS = int(os.getenv("GAMING_TIMER_SESSION_FULL_SCAN_EVERY", "8"))
ACTIVE_CPU_THRESHOLD = float(os.getenv("GAMING_TIMER_ACTIVE_CPU_THRESHOLD", "3.0"))
INPUT_IDLE_MAX_SECONDS = int(os.getenv("GAMING_TIMER_INPUT_IDLE_SECONDS", "45"))
MIN_VISIBLE_WINDOW_AREA = int(os.getenv("GAMING_TIMER_MIN_WINDOW_AREA", "120000"))
# Taskbar time colors (dynamic window icon; Windows does not recolor title text).
TASKBAR_COLOR_REMAINING = (37, 99, 235)  # blue
TASKBAR_COLOR_ALERT = (220, 38, 38)  # red

ALARM_SOUND_ALLOWED = {
    "mixkit-ambulance-siren-us-1642.wav",
    "soundreality-civil-defense-siren-128262.mp3",
    "ribhavagrawal-alarm-siren-sound-effect-type-01-294194.mp3",
    "11325622-air-raid-siren-sound-effect-241383.mp3",
}
ALARM_SOUND_DEFAULT_KEY = "mixkit-ambulance-siren-us-1642.wav"

OVERLAY_BG = "#000000"
_CALENDAR_CELL_WIDTH = 52
_CALENDAR_CELL_PADX = 1
_CALENDAR_COLUMNS = 7
CALENDAR_GRID_WIDTH = (_CALENDAR_COLUMNS * _CALENDAR_CELL_WIDTH) + ((_CALENDAR_COLUMNS - 1) * (_CALENDAR_CELL_PADX * 2))
OVERLAY_CONTENT_PADX = 14
OVERLAY_OUTER_PADX = 16
OVERLAY_WIDTH = CALENDAR_GRID_WIDTH + (OVERLAY_CONTENT_PADX * 2) + (OVERLAY_OUTER_PADX * 2)
PROGRESS_BAR_HEIGHT = 14
PROGRESS_PURPLE = "#7c3aed"
PROGRESS_RED = "#dc2626"
PROGRESS_TRACK = "#1a1a1a"
PROGRESS_LIMIT_MARKER = "#ffffff"
CALENDAR_BORDER_COLOR = "#ffffff"
CALENDAR_CELL_BORDER_COLOR = "#ffffff"
CALENDAR_TODAY_BORDER_COLOR = "#ffffff"
CALENDAR_TODAY_BORDER_THICKNESS = 3

KNOWN_LAUNCHER_PROCESSES = {
    "steam.exe",
    "steamwebhelper.exe",
    "epicgameslauncher.exe",
    "epicwebhelper.exe",
    "battle.net.exe",
    "battlenet.exe",
    "leagueclient.exe",
    "riotclientservices.exe",
    "ubisoftconnect.exe",
    "eadesktop.exe",
    "eaapp.exe",
    "robloxplayerlauncher.exe",
    "robloxgamelauncher.exe",
    "robloxupdater.exe",
}

KNOWN_GAME_PROCESSES = {
    "robloxplayerbeta.exe",
    "minecraft.exe",
    "minecraft.windows.exe",
    "javaw.exe",
    "valorant.exe",
    "league of legends.exe",
    "fortniteclient-win64-shipping.exe",
    "gta5.exe",
    "aces.exe",
    "ffxiv_dx11.exe",
    "cs2.exe",
    "rustclient.exe",
    "theforest.exe",
    "eldenring.exe",
    "overwatch.exe",
    "solitaire.exe",
    "gamecollectionapp.exe",
    "mahjong.exe",
    "jigsaw.exe",
    "minesweeper.exe",
    "chess.exe",
    "freecell.exe",
    "spider.exe",
    "candycrushsaga.exe",
    "candycrushsodasaga.exe",
    "wordament.exe",
    "ultimatewordgames.exe",
    "microsoftultimatewordgames.exe",
}

UWP_GAME_HOST_PROCESSES = {
    "applicationframehost.exe",
}

# UWP games draw their window through ApplicationFrameHost; match title + running process.
UWP_FRAME_GAME_RULES: list[tuple[tuple[str, ...], str, str]] = [
    (
        (
            "solitaire",
            "casual games",
            "freecell",
            "spider",
            "tri peaks",
            "pyramid",
            "klondike",
            "mahjong",
            "jigsaw",
            "minesweeper",
            "daily challenges",
        ),
        "solitaire.exe",
        "Microsoft Solitaire",
    ),
    (("mahjong",), "mahjong.exe", "Mahjong"),
    (("jigsaw",), "jigsaw.exe", "Jigsaw"),
    (("minesweeper",), "minesweeper.exe", "Minesweeper"),
    (("candy crush soda",), "candycrushsodasaga.exe", "Candy Crush Soda"),
    (("candy crush",), "candycrushsaga.exe", "Candy Crush"),
    (("wordament",), "wordament.exe", "Wordament"),
    (("ultimate word games",), "microsoftultimatewordgames.exe", "Ultimate Word Games"),
    (("ultimate word games",), "ultimatewordgames.exe", "Ultimate Word Games"),
]

WINDOWS_STORE_GAME_PACKAGE_HINTS = (
    "solitaire",
    "mahjong",
    "jigsaw",
    "minesweeper",
    "minecraft",
    "forza",
    "halo",
    "candycrush",
    "wordament",
    "casual",
    "gamepass",
    "gaming",
)

WINDOWS_STORE_NON_GAME_PACKAGE_HINTS = (
    "windowsstore",
    "storepurchaseapp",
    "xboxgamingoverlay",
    "gamingapp",
    "edge.gameassist",
    "photos",
    "camera",
    "calculator",
    "paint",
    "notepad",
    "terminal",
    "widgets",
    "copilot",
    "outlook",
    "teams",
    "onedrive",
    "weather",
    "news",
    "spotify",
    "netflix",
    "disney",
)

KNOWN_NON_GAME_STEAM_CHILDREN = {
    "steamwebhelper.exe",
    "discord.exe",
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "explorer.exe",
    "code.exe",
    "notepad.exe",
}

ROBLOX_GAME_CMDLINE_HINTS = {
    "placeid",
    "gameid",
    "launchmode:play",
    "join",
    "startgame",
    "gamejoin",
    "roblox-player:",
    "gameinfo:",
}

ROBLOX_NON_GAME_CMDLINE_HINTS = {
    "--app",
    "roblox.com/home",
    "roblox.com/discover",
    "roblox.com/login",
    "roblox.com/catalog",
    "roblox.com/avatar",
}


@dataclass
class Rules:
    daily_limit_minutes: int = 120
    allowed_start: str = "07:00"
    allowed_end: str = "20:00"
    warning_minutes: list[int] = field(default_factory=lambda: [15, 5, 1])
    block_when_over: bool = False
    alarm_interval_minutes: int = 5
    alarm_loudness_mode: str = "normal"
    alarm_sound_key: str = ALARM_SOUND_DEFAULT_KEY
    gaming_days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    no_tech_warning_interval_minutes: int = 15

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> "Rules":
        try:
            alarm_interval = int(payload.get("alarm_interval_minutes", 5))
        except Exception:
            alarm_interval = 5
        alarm_interval = max(1, min(60, alarm_interval))

        alarm_loudness = str(payload.get("alarm_loudness_mode", "normal")).strip().lower()
        if alarm_loudness not in {"quiet", "normal", "loud"}:
            alarm_loudness = "normal"

        alarm_sound_key = str(payload.get("alarm_sound_key", ALARM_SOUND_DEFAULT_KEY)).strip()
        if alarm_sound_key not in ALARM_SOUND_ALLOWED:
            alarm_sound_key = ALARM_SOUND_DEFAULT_KEY

        raw_gaming_days = payload.get("gaming_days", [0, 1, 2, 3, 4, 5, 6])
        parsed_gaming_days: list[int] = []
        if isinstance(raw_gaming_days, list):
            for value in raw_gaming_days:
                try:
                    day = int(value)
                except Exception:
                    continue
                if 0 <= day <= 6:
                    parsed_gaming_days.append(day)
        gaming_days = sorted(set(parsed_gaming_days)) or [0, 1, 2, 3, 4, 5, 6]

        try:
            no_tech_warning_interval_minutes = int(payload.get("no_tech_warning_interval_minutes", 15))
        except Exception:
            no_tech_warning_interval_minutes = 15
        no_tech_warning_interval_minutes = max(1, min(180, no_tech_warning_interval_minutes))

        return cls(
            daily_limit_minutes=int(payload.get("daily_limit_minutes", 120)),
            allowed_start=str(payload.get("allowed_start", "07:00")),
            allowed_end=str(payload.get("allowed_end", "20:00")),
            warning_minutes=[int(v) for v in payload.get("warning_minutes", [15, 5, 1])],
            block_when_over=bool(payload.get("block_when_over", False)),
            alarm_interval_minutes=alarm_interval,
            alarm_loudness_mode=alarm_loudness,
            alarm_sound_key=alarm_sound_key,
            gaming_days=gaming_days,
            no_tech_warning_interval_minutes=no_tech_warning_interval_minutes,
        )


@dataclass
class GameSession:
    game_name: str
    process_name: str
    started_at: datetime
    session_id: int | None = None
    pid: int | None = None  # tracked so we can skip full process scans while gaming
    warnings_sent: set[int] = field(default_factory=set)
    limit_notified: bool = False
    window_notified: bool = False
    limit_violation_started_at: datetime | None = None
    window_violation_started_at: datetime | None = None
    limit_siren_interval_sent: int = 0
    window_siren_interval_sent: int = 0
    limit_popup_shown: bool = False
    no_tech_violation_started_at: datetime | None = None
    no_tech_warning_interval_sent: int = 0


@dataclass
class DetectionResult:
    game_name: str
    process_name: str
    pid: int


class GameDetector:
    def __init__(self) -> None:
        self.active_cpu_threshold = ACTIVE_CPU_THRESHOLD
        self.input_idle_max_seconds = INPUT_IDLE_MAX_SECONDS
        self.min_visible_window_area = MIN_VISIBLE_WINDOW_AREA
        self._roblox_candidate_started_at: dict[int, float] = {}
        self._roblox_confirm_seconds = 12.0

    def detect(self, *, light: bool = False) -> DetectionResult | None:
        """Detect an actively played game.

        light=True: foreground-first only (no full process table scan). Used while
        already tracking a session or in Low Resource Mode idle probes.
        """
        foreground_pid = self._foreground_window_pid()
        recent_input = self._seconds_since_last_input() <= self.input_idle_max_seconds

        # Cheap path: if the foreground process is itself a known game, skip full scan.
        fast = self._detect_foreground_known_game(foreground_pid, recent_input)
        if fast is not None:
            return fast

        if light:
            # Skip UWP full-table scan and Steam heuristics in light mode.
            return None

        uwp_result = self._detect_uwp_frame_game(foreground_pid, recent_input)
        if uwp_result is not None:
            return uwp_result

        active_candidates: list[tuple[str, str, psutil.Process, bool, bool, float, bool]] = []

        for proc in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
            try:
                name = (proc.info.get("name") or "").lower()
                exe = (proc.info.get("exe") or "").lower()
                exe_name = (os.path.basename(exe) or "").lower()
                cmdline = " ".join(proc.info.get("cmdline") or []).lower()

                if self._is_known_launcher(name, exe_name):
                    continue

                matched = self._match_known_game_process(name=name, exe_name=exe_name, cmdline=cmdline)
                if not matched:
                    # Heuristic path: real game started from Steam but not in static known list.
                    if self._looks_like_steam_game(proc, name, exe_name, exe, cmdline, foreground_pid, recent_input):
                        active_candidates.append((
                            self._friendly_name(name or exe_name or "Steam Game"),
                            name or exe_name or "steam-game.exe",
                            proc,
                            True,
                            proc.pid == foreground_pid,
                            0.0,
                            False,
                        ))
                    continue

                roblox_has_game_hint = False
                if matched == "robloxplayerbeta.exe":
                    roblox_has_game_hint = self._roblox_has_game_hint(cmdline)

                window_visible = self._has_visible_window(proc.pid)
                in_foreground = proc.pid == foreground_pid
                cpu = proc.cpu_percent(interval=None)

                active_candidates.append((self._friendly_name(matched), matched, proc, window_visible, in_foreground, cpu, roblox_has_game_hint))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if not active_candidates:
            return None

        # Only count games that are clearly being played: visible, foreground, recent user input.
        now_mono = time_module.monotonic()
        seen_roblox_pids: set[int] = set()
        for game_name, process_name, proc, window_visible, in_foreground, cpu, roblox_has_game_hint in active_candidates:
            if not (window_visible and in_foreground and recent_input):
                if process_name == "robloxplayerbeta.exe":
                    self._roblox_candidate_started_at.pop(int(proc.pid), None)
                continue

            if process_name == "robloxplayerbeta.exe" and not roblox_has_game_hint:
                # Some Roblox launches omit useful args. In that case, require
                # signs of active gameplay instead of counting immediately.
                pid = int(proc.pid)
                seen_roblox_pids.add(pid)
                if float(cpu or 0.0) < float(self.active_cpu_threshold):
                    self._roblox_candidate_started_at.pop(pid, None)
                    continue

                started_at = self._roblox_candidate_started_at.get(pid)
                if started_at is None:
                    self._roblox_candidate_started_at[pid] = now_mono
                    continue

                if (now_mono - started_at) < self._roblox_confirm_seconds:
                    continue

            return DetectionResult(game_name=game_name, process_name=process_name, pid=proc.pid)

        # Clean out stale Roblox candidate entries.
        if self._roblox_candidate_started_at:
            stale = [pid for pid in self._roblox_candidate_started_at.keys() if pid not in seen_roblox_pids]
            for pid in stale:
                self._roblox_candidate_started_at.pop(pid, None)

        return None

    def _detect_foreground_known_game(
        self, foreground_pid: int | None, recent_input: bool
    ) -> DetectionResult | None:
        """O(1) check: is the focused process a known game? Avoids process_iter."""
        if not recent_input or foreground_pid is None:
            return None
        try:
            proc = psutil.Process(int(foreground_pid))
            name = (proc.name() or "").lower()
            exe = ""
            try:
                exe = (proc.exe() or "").lower()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                exe = ""
            exe_name = (os.path.basename(exe) or "").lower()
            if self._is_known_launcher(name, exe_name):
                return None
            cmdline = ""
            try:
                cmdline = " ".join(proc.cmdline() or []).lower()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                cmdline = ""
            matched = self._match_known_game_process(name=name, exe_name=exe_name, cmdline=cmdline)
            if not matched:
                return None
            if not self._has_visible_window(int(foreground_pid)):
                return None
            if matched == "robloxplayerbeta.exe" and not self._roblox_has_game_hint(cmdline):
                cpu = 0.0
                try:
                    cpu = float(proc.cpu_percent(interval=None) or 0.0)
                except Exception:
                    cpu = 0.0
                if cpu < float(self.active_cpu_threshold):
                    return None
            return DetectionResult(
                game_name=self._friendly_name(matched),
                process_name=matched,
                pid=int(foreground_pid),
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return None
        except Exception:
            return None

    def launcher_open(self) -> bool:
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                name = (proc.info.get("name") or "").lower()
                exe = (proc.info.get("exe") or "").lower()
                exe_name = (os.path.basename(exe) or "").lower()
                if self._is_known_launcher(name, exe_name):
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False

    @staticmethod
    def _match_known_game_process(name: str, exe_name: str, cmdline: str) -> str | None:
        process_name = name or exe_name
        if not process_name:
            return None

        if process_name == "javaw.exe" and "minecraft" not in cmdline:
            return None

        if process_name in KNOWN_GAME_PROCESSES:
            return process_name

        return None

    @staticmethod
    def _is_known_launcher(name: str, exe_name: str) -> bool:
        value = name or exe_name
        if not value:
            return False
        return value in KNOWN_LAUNCHER_PROCESSES

    def _looks_like_steam_game(
        self,
        proc: psutil.Process,
        name: str,
        exe_name: str,
        exe: str,
        cmdline: str,
        foreground_pid: int | None,
        recent_input: bool,
    ) -> bool:
        process_name = name or exe_name
        if not process_name or process_name in KNOWN_NON_GAME_STEAM_CHILDREN:
            return False
        if self._is_known_launcher(name, exe_name):
            return False
        if not self._has_visible_window(proc.pid):
            return False
        if foreground_pid is None or proc.pid != foreground_pid:
            return False
        if not recent_input:
            return False
        exe_hint = "steamapps\\common\\" in (exe or "")
        cmdline_hint = "steamapps\\common\\" in (cmdline or "")
        ancestor_hint = self._has_ancestor_in(proc, {"steam.exe"})
        return exe_hint or cmdline_hint or ancestor_hint

    @staticmethod
    def _roblox_has_game_hint(cmdline: str) -> bool:
        text = str(cmdline or "").lower()
        if not text:
            return False

        return any(token in text for token in ROBLOX_GAME_CMDLINE_HINTS)

    @staticmethod
    def _roblox_has_non_game_hint(cmdline: str) -> bool:
        text = str(cmdline or "").lower()
        if not text:
            return False

        has_non_game_hint = any(token in text for token in ROBLOX_NON_GAME_CMDLINE_HINTS)
        return has_non_game_hint

    @staticmethod
    def _has_parent_in(proc: psutil.Process, names: set[str]) -> bool:
        try:
            parent = proc.parent()
            if not parent:
                return False
            parent_name = (parent.name() or "").lower()
            return parent_name in names
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False

    @staticmethod
    def _has_ancestor_in(proc: psutil.Process, names: set[str], max_depth: int = 8) -> bool:
        try:
            current = proc.parent()
            depth = 0
            while current is not None and depth < max_depth:
                current_name = (current.name() or "").lower()
                if current_name in names:
                    return True
                current = current.parent()
                depth += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False
        return False

    @staticmethod
    def _foreground_window_pid() -> int | None:
        if sys.platform != "win32":
            return None
        try:
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            if not hwnd:
                return None
            pid = ctypes.c_ulong(0)
            ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return int(pid.value) if pid.value else None
        except Exception:
            return None

    @staticmethod
    def _foreground_window_title() -> str:
        if sys.platform != "win32":
            return ""
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return ""
            length = int(user32.GetWindowTextLengthW(hwnd)) + 1
            if length <= 1:
                return ""
            buffer = ctypes.create_unicode_buffer(length)
            user32.GetWindowTextW(hwnd, buffer, length)
            return str(buffer.value or "").strip()
        except Exception:
            return ""

    def _detect_uwp_frame_game(self, foreground_pid: int | None, recent_input: bool) -> DetectionResult | None:
        if not recent_input or foreground_pid is None:
            return None

        try:
            host_name = (psutil.Process(foreground_pid).name() or "").lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return None

        if host_name not in UWP_GAME_HOST_PROCESSES:
            return None
        if not self._has_visible_window(foreground_pid):
            return None

        title = self._foreground_window_title().lower()
        if not title:
            return None

        running_games: dict[str, psutil.Process] = {}
        store_game_candidates: list[tuple[str, str, psutil.Process]] = []
        for proc in psutil.process_iter(["pid", "name", "exe"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name in KNOWN_GAME_PROCESSES:
                    running_games[name] = proc
                exe = str(proc.info.get("exe") or "")
                package_id = self._windows_store_package_id(exe)
                if not package_id:
                    continue
                if self._is_non_game_store_package(package_id):
                    continue
                friendly = self._friendly_name_from_store_package(package_id, name)
                if friendly:
                    store_game_candidates.append((friendly, name or package_id, proc))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        for title_hints, process_name, friendly_name in UWP_FRAME_GAME_RULES:
            proc = running_games.get(process_name)
            if proc is None:
                continue
            if any(hint in title for hint in title_hints):
                return DetectionResult(game_name=friendly_name, process_name=process_name, pid=proc.pid)

        if store_game_candidates:
            for friendly_name, process_name, proc in store_game_candidates:
                friendly_lower = friendly_name.lower()
                process_lower = process_name.lower()
                if friendly_lower and friendly_lower in title:
                    return DetectionResult(game_name=friendly_name, process_name=process_name, pid=proc.pid)
                if process_lower.endswith(".exe"):
                    stem = process_lower[:-4]
                    if stem and stem in title:
                        return DetectionResult(game_name=friendly_name, process_name=process_name, pid=proc.pid)

        return None

    @staticmethod
    def _windows_store_package_id(exe_path: str) -> str | None:
        lower = str(exe_path or "").lower().replace("/", "\\")
        marker = "\\windowsapps\\"
        if marker not in lower:
            return None
        tail = lower.split(marker, 1)[1]
        package_folder = tail.split("\\", 1)[0]
        if not package_folder:
            return None
        return package_folder.split("_", 1)[0]

    @classmethod
    def _is_non_game_store_package(cls, package_id: str) -> bool:
        lower = str(package_id or "").lower()
        return any(hint in lower for hint in WINDOWS_STORE_NON_GAME_PACKAGE_HINTS)

    @classmethod
    def _friendly_name_from_store_package(cls, package_id: str, process_name: str) -> str | None:
        lower = str(package_id or "").lower()
        if cls._is_non_game_store_package(lower):
            return None
        if not any(hint in lower for hint in WINDOWS_STORE_GAME_PACKAGE_HINTS):
            return None

        mapping = {
            "microsoft.microsoftsolitairecollection": "Microsoft Solitaire",
            "microsoft.mahjong": "Mahjong",
            "microsoft.jigsaw": "Jigsaw",
            "microsoft.minesweeper": "Minesweeper",
            "microsoft.minecraftuwp": "Minecraft",
            "minecraft": "Minecraft",
            "king.com.candycrushsaga": "Candy Crush",
            "king.com.candycrushsodasaga": "Candy Crush Soda",
            "microsoft.microsoftwordament": "Wordament",
            "microsoft.microsoftultimatewordgames": "Ultimate Word Games",
        }
        for key, friendly in mapping.items():
            if key in lower:
                return friendly

        if process_name in KNOWN_GAME_PROCESSES:
            return GameDetector._friendly_name(process_name)

        leaf = lower.split(".")[-1]
        if leaf:
            return leaf.replace("microsoft", "").title() or None
        return None

    @staticmethod
    def _seconds_since_last_input() -> float:
        if sys.platform != "win32":
            return 0.0

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(LASTINPUTINFO)
        try:
            if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
                return 0.0
            tick_now = ctypes.windll.kernel32.GetTickCount()
            elapsed_ms = max(0, int(tick_now) - int(info.dwTime))
            return elapsed_ms / 1000.0
        except Exception:
            return 0.0

    def _has_visible_window(self, pid: int) -> bool:
        if sys.platform != "win32":
            return True

        user32 = ctypes.windll.user32

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        found = {"visible": False}

        @WNDENUMPROC
        def _callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True

            window_pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
            if int(window_pid.value) != int(pid):
                return True

            if user32.IsIconic(hwnd):
                return True

            rect = RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True

            width = max(0, rect.right - rect.left)
            height = max(0, rect.bottom - rect.top)
            area = width * height
            if area < self.min_visible_window_area:
                return True

            found["visible"] = True
            return False

        try:
            user32.EnumWindows(_callback, 0)
        except Exception:
            return False

        return found["visible"]

    @staticmethod
    def _friendly_name(process_name: str) -> str:
        mapping = {
            "robloxplayerbeta.exe": "Roblox",
            "minecraft.exe": "Minecraft",
            "minecraft.windows.exe": "Minecraft",
            "javaw.exe": "Java Game / Minecraft",
            "aces.exe": "War Thunder",
            "valorant.exe": "VALORANT",
            "leagueclient.exe": "League of Legends",
            "battle.net.exe": "Battle.net",
            "battlenet.exe": "Battle.net",
            "solitaire.exe": "Microsoft Solitaire",
            "mahjong.exe": "Mahjong",
            "jigsaw.exe": "Jigsaw",
            "minesweeper.exe": "Minesweeper",
            "candycrushsaga.exe": "Candy Crush",
            "candycrushsodasaga.exe": "Candy Crush Soda",
            "wordament.exe": "Wordament",
            "ultimatewordgames.exe": "Ultimate Word Games",
            "microsoftultimatewordgames.exe": "Ultimate Word Games",
        }
        return mapping.get(process_name.lower(), process_name)


class DesktopAgentApp:
    def __init__(self) -> None:
        _set_process_priority_below_normal()
        self.rules = Rules()
        self.detector = GameDetector()
        self.session: GameSession | None = None
        self.session_start_remote_id: int | None = None
        self.running = True
        self._last_heartbeat = 0.0
        self._last_control_poll = 0.0
        self._last_backend_check = 0.0
        self.tray_available = False
        self._tray_icon = None
        self._tray_restart_scheduled = False
        self._last_tick_mono = time_module.monotonic()
        self._startup_mono = time_module.monotonic()
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._overlay_withdrawn = False
        self._user_hidden = False
        self._previous_completed_seconds = 0.0
        self._last_elapsed_today = 0.0
        self._last_over_limit_seconds = 0.0
        self._last_time_left_seconds = 0.0
        self._daily_limit_popup_shown_date: str | None = None
        self._last_raw_daily_remaining: float | None = None
        self._limit_reached_dialog_open = False
        self._daily_limit_violation_started_at: datetime | None = None
        self._daily_limit_siren_interval_sent: int = 0
        self._last_detected_game_at: float = 0.0
        # Longer grace: games last minutes; fewer false ends between loads.
        self._detection_grace_seconds: float = 45.0
        self._siren_dialog_open = False
        self._no_tech_dialog_open = False
        self._last_no_tech_immediate_popup_date: str | None = None
        self._sent_parent_alert_keys: set[str] = set()
        self._siren_stop_event = threading.Event()
        self._internet_unblock_event = threading.Event()
        self._internet_block_active = False
        self._internet_block_until: float | None = None
        self.monitor_only = False
        self.gaming_disabled = False
        # Performance knobs (Low Resource Mode from phone dashboard).
        self.low_resource_mode = False
        self._session_tick_count = 0
        self._idle_tick_count = 0
        self._last_calendar_key: str | None = None
        self._last_taskbar_title: str | None = None
        self._last_taskbar_color_key: str | None = None
        self._last_progress_signature: str | None = None
        self._taskbar_photo: tk.PhotoImage | None = None
        self._cleanup_internet_block_rules()
        self._active_alarm_popup: tk.Toplevel | None = None
        self._mci_alarm_alias = "gaming_timer_alarm"
        self._mci_alarm_active = False
        self._custom_alarm_file: Path | None = self._find_custom_alarm_file()
        self._siren_wave_files = self._prepare_siren_wave_files()
        self.root = tk.Tk()
        self.root.title(APP_NAME)
        # Normal window: minimizable/restorable; alarms (not always-on-top) are the nudge.
        self.root.overrideredirect(False)
        try:
            self.root.attributes("-topmost", False)
        except Exception:
            pass
        self.root.attributes("-alpha", 1.0)
        self.root.resizable(True, True)
        self.root.minsize(OVERLAY_RESIZE_MIN_W, OVERLAY_RESIZE_MIN_H)
        self.root.configure(bg=OVERLAY_BG)

        self.window_state = tk.StringVar(value="Idle")
        self.game_state = tk.StringVar(value="Monitoring…")
        self.time_state = tk.StringVar(value="--:--")
        self.over_time_state = tk.StringVar(value="")
        self.detail_state = tk.StringVar(value=API_BASE_URL)
        self.day_banner_prefix_state = tk.StringVar(value="Today is Monday, a ")
        self.day_banner_kind_state = tk.StringVar(value="tech")
        self.day_banner_suffix_state = tk.StringVar(value=" day. Have a great day!")
        self.day_kind_label: tk.Label | None = None
        self._low_resource_badge: tk.Label | None = None
        self._calendar_month_label: tk.Label | None = None
        self._calendar_cells: list[tuple[tk.Frame, tk.Label]] = []
        self._drag_start_x = 0
        self._drag_start_y = 0
        self._overlay_initial_position_set = False
        self._overlay_scale = OVERLAY_SCALE_DEFAULT
        self._overlay_scale_loaded = False
        self._ui_container: tk.Frame | None = None
        self._resizing = False
        self._resize_start_x = 0
        self._resize_start_y = 0
        self._resize_start_w = 0
        self._resize_start_h = 0
        self._build_ui()
        self._position_overlay_initial()
        self._install_close_guard()
        self._start_background_workers()
        self._refresh_previous_completed_seconds()
        # Load saved scale shortly after UI is up (backend may not be ready yet).
        self.root.after(800, self._sync_overlay_scale_from_backend)

    def _sc(self, value: float) -> int:
        return max(1, int(round(float(value) * self._overlay_scale)))

    def _font(self, size: int, weight: str = "normal") -> tuple[str, int] | tuple[str, int, str]:
        scaled = max(6, self._sc(size))
        if weight and weight != "normal":
            return ("Segoe UI", scaled, weight)
        return ("Segoe UI", scaled)

    def _scaled_calendar_grid_width(self) -> int:
        cell = self._sc(_CALENDAR_CELL_WIDTH)
        pad = max(1, self._sc(_CALENDAR_CELL_PADX))
        return (_CALENDAR_COLUMNS * cell) + ((_CALENDAR_COLUMNS - 1) * (pad * 2))

    def _scaled_overlay_width(self) -> int:
        return self._scaled_calendar_grid_width() + (self._sc(OVERLAY_CONTENT_PADX) * 2) + (self._sc(OVERLAY_OUTER_PADX) * 2)

    def _scaled_overlay_height(self) -> int:
        return self._sc(580)

    def _build_ui(self) -> None:
        content_padx = self._sc(OVERLAY_CONTENT_PADX)
        outer_padx = self._sc(OVERLAY_OUTER_PADX)
        grid_w = self._scaled_calendar_grid_width()

        container = tk.Frame(self.root, bg=OVERLAY_BG, padx=outer_padx, pady=self._sc(14))
        container.pack(fill="y", expand=False)
        self._ui_container = container

        # Title row + in-window minimize (Windows-style "−"): hides display only; agent keeps running.
        title_row = tk.Frame(container, bg=OVERLAY_BG)
        title_row.pack(anchor="w", fill="x")

        title = tk.Label(
            title_row,
            text=APP_NAME,
            fg="#f9fafb",
            bg=OVERLAY_BG,
            font=self._font(14, "bold"),
        )
        title.pack(side="left", anchor="w")

        minimize_btn = tk.Button(
            title_row,
            text="\u2212",  # minus sign, like the Windows caption minimize glyph
            command=self.hide_window,
            fg="#e5e7eb",
            bg="#1f2937",
            activeforeground="#ffffff",
            activebackground="#374151",
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground="#4b5563",
            font=self._font(14, "bold"),
            width=3,
            cursor="hand2",
            takefocus=0,
        )
        minimize_btn.pack(side="right", padx=(self._sc(8), 0))
        self._bind_drag(title_row)
        self._bind_drag(title)

        subtitle = tk.Label(
            container,
            textvariable=self.detail_state,
            fg="#9ca3af",
            bg=OVERLAY_BG,
            font=self._font(9),
        )
        subtitle.pack(anchor="w", pady=(0, self._sc(4)))

        # High-visibility Low Resource Mode badge (shown only when mode is ON).
        self._low_resource_badge = tk.Label(
            container,
            text="LOW RESOURCE MODE",
            fg="#0f172a",
            bg="#fbbf24",
            font=self._font(10, "bold"),
            padx=self._sc(8),
            pady=self._sc(3),
        )
        # Packed/unpacked by _refresh_low_resource_badge(); default hidden.
        self._refresh_low_resource_badge()

        day_banner_row = tk.Frame(container, bg=OVERLAY_BG)
        day_banner_row.pack(anchor="w", pady=(0, self._sc(8)), fill="x")

        day_banner_prefix = tk.Label(
            day_banner_row,
            textvariable=self.day_banner_prefix_state,
            fg="#bbf7d0",
            bg=OVERLAY_BG,
            font=self._font(11, "bold"),
            justify="left",
            anchor="w",
        )
        day_banner_prefix.pack(side="left")

        self.day_kind_label = tk.Label(
            day_banner_row,
            textvariable=self.day_banner_kind_state,
            fg="#86efac",
            bg=OVERLAY_BG,
            font=self._font(11, "bold"),
            justify="left",
            anchor="w",
        )
        self.day_kind_label.pack(side="left")

        day_banner_suffix = tk.Label(
            day_banner_row,
            textvariable=self.day_banner_suffix_state,
            fg="#bbf7d0",
            bg=OVERLAY_BG,
            font=self._font(11, "bold"),
            justify="left",
            anchor="w",
        )
        day_banner_suffix.pack(side="left")

        card = tk.Frame(container, bg=OVERLAY_BG, bd=0, highlightthickness=1, highlightbackground="#374151")
        card.pack(fill="y", expand=False)

        state_label = tk.Label(
            card,
            textvariable=self.window_state,
            fg="#86efac",
            bg=OVERLAY_BG,
            font=self._font(11, "bold"),
        )
        state_label.pack(anchor="w", padx=content_padx, pady=(self._sc(12), 0))

        game_label = tk.Label(
            card,
            textvariable=self.game_state,
            fg="#f9fafb",
            bg=OVERLAY_BG,
            font=self._font(12, "bold"),
            wraplength=grid_w,
            justify="left",
        )
        game_label.pack(anchor="w", padx=content_padx, pady=(self._sc(4), 0))

        self.time_label = tk.Label(
            card,
            textvariable=self.time_state,
            fg="#e5e7eb",
            bg=OVERLAY_BG,
            font=self._font(13, "bold"),
            wraplength=grid_w,
            justify="left",
            anchor="w",
        )
        self.time_label.pack(anchor="w", padx=content_padx, pady=(self._sc(10), 0))

        self.over_time_label = tk.Label(
            card,
            textvariable=self.over_time_state,
            fg="#fb923c",
            bg=OVERLAY_BG,
            font=self._font(12, "bold"),
            wraplength=grid_w,
            justify="left",
            anchor="w",
        )
        self.over_time_label.pack(anchor="w", padx=content_padx, pady=(self._sc(4), 0))

        self._build_progress_bar(card)

        self._build_calendar_ui(card)

        # Bottom-right resize grip (overrideredirect windows have no OS chrome).
        self._add_resize_grip(container)

        for widget in (
            container,
            card,
            title,
            subtitle,
            day_banner_row,
            day_banner_prefix,
            self.day_kind_label,
            day_banner_suffix,
            state_label,
            game_label,
            self.time_label,
            self.over_time_label,
        ):
            self._bind_drag(widget)

        self._refresh_day_banner()
        self._refresh_calendar()

    def _build_progress_bar(self, parent: tk.Widget) -> None:
        grid_w = self._scaled_calendar_grid_width()
        bar_h = self._sc(PROGRESS_BAR_HEIGHT)
        self.progress_canvas = tk.Canvas(
            parent,
            width=grid_w,
            height=bar_h,
            bg=OVERLAY_BG,
            highlightthickness=0,
            bd=0,
        )
        self.progress_canvas.pack(anchor="w", padx=self._sc(OVERLAY_CONTENT_PADX), pady=(self._sc(12), self._sc(8)))
        self._bind_drag(self.progress_canvas)
        self._update_progress_bar()

    def _update_progress_bar(self, *, force: bool = False) -> None:
        canvas = getattr(self, "progress_canvas", None)
        if canvas is None:
            return

        # Only redraw when the displayed progress actually changes (coarse seconds).
        elapsed_i = int(self._elapsed_today())
        limit_i = int(max(0.0, float(self.rules.daily_limit_minutes or 0) * 60.0))
        signature = f"{elapsed_i}:{limit_i}:{self._overlay_scale}"
        if not force and signature == self._last_progress_signature:
            return
        self._last_progress_signature = signature

        canvas.delete("all")

        width = self._scaled_calendar_grid_width()
        height = self._sc(PROGRESS_BAR_HEIGHT)
        try:
            canvas.configure(width=width, height=height)
        except Exception:
            pass
        canvas.create_rectangle(0, 0, width, height, fill=PROGRESS_TRACK, outline="")

        limit_seconds = max(0.0, float(self.rules.daily_limit_minutes or 0) * 60.0)
        if limit_seconds <= 0:
            pct = self._progress_toward_stop_time() / 100.0
            if pct > 0:
                canvas.create_rectangle(0, 0, width * pct, height, fill=PROGRESS_PURPLE, outline="")
            return

        elapsed = max(0.0, self._elapsed_today())
        over_seconds = max(0.0, elapsed - limit_seconds)
        until_end = self._seconds_until_allowed_end()
        scale_max = max(limit_seconds + until_end, limit_seconds + over_seconds, 1.0)

        limit_x = (limit_seconds / scale_max) * width
        elapsed_x = min((elapsed / scale_max) * width, float(width))
        purple_end = min(elapsed_x, limit_x)

        if purple_end > 0:
            canvas.create_rectangle(0, 0, purple_end, height, fill=PROGRESS_PURPLE, outline="")

        if over_seconds > 0 and elapsed_x > limit_x:
            canvas.create_rectangle(limit_x, 0, elapsed_x, height, fill=PROGRESS_RED, outline="")

        marker_w = max(1, self._sc(2))
        marker_x = max(0.0, min(float(width - marker_w), limit_x - (marker_w / 2.0)))
        canvas.create_rectangle(marker_x, 0, marker_x + marker_w, height, fill=PROGRESS_LIMIT_MARKER, outline="")

    def _build_calendar_ui(self, parent: tk.Widget) -> None:
        cell_w = self._sc(_CALENDAR_CELL_WIDTH)
        cell_padx = max(1, self._sc(_CALENDAR_CELL_PADX))
        header_h = self._sc(16)
        day_h = self._sc(34)

        cal_border = tk.Frame(
            parent,
            bg=OVERLAY_BG,
            highlightthickness=1,
            highlightbackground=CALENDAR_BORDER_COLOR,
            highlightcolor=CALENDAR_BORDER_COLOR,
        )
        cal_border.pack(anchor="w", padx=self._sc(OVERLAY_CONTENT_PADX), pady=(0, self._sc(8)))

        cal_outer = tk.Frame(cal_border, bg=OVERLAY_BG)
        cal_outer.pack(padx=1, pady=1)

        self._calendar_month_label = tk.Label(
            cal_outer,
            text="",
            fg="#f9fafb",
            bg=OVERLAY_BG,
            font=self._font(10, "bold"),
            anchor="w",
        )
        self._calendar_month_label.pack(anchor="w", pady=(0, self._sc(4)))

        headers = tk.Frame(cal_outer, bg=OVERLAY_BG)
        headers.pack(anchor="w")
        for col, name in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]):
            headers.columnconfigure(col, weight=0, minsize=cell_w)
            header_cell = tk.Frame(
                headers,
                bg=OVERLAY_BG,
                width=cell_w,
                height=header_h,
            )
            header_cell.grid(row=0, column=col, padx=cell_padx, pady=1, sticky="nsew")
            header_cell.grid_propagate(False)
            header = tk.Label(
                header_cell,
                text=name,
                fg="#9ca3af",
                bg=OVERLAY_BG,
                font=self._font(8, "bold"),
                anchor="center",
            )
            header.place(relx=0.5, rely=0.5, anchor="center")
            self._bind_drag(header_cell)
            self._bind_drag(header)

        days_frame = tk.Frame(cal_outer, bg=OVERLAY_BG)
        days_frame.pack(anchor="w")

        for col in range(_CALENDAR_COLUMNS):
            days_frame.columnconfigure(col, weight=0, minsize=cell_w)

        self._calendar_cells = []
        for row in range(6):
            for col in range(7):
                cell = tk.Frame(
                    days_frame,
                    bg=OVERLAY_BG,
                    width=cell_w,
                    height=day_h,
                    highlightthickness=1,
                    highlightbackground=CALENDAR_CELL_BORDER_COLOR,
                    highlightcolor=CALENDAR_CELL_BORDER_COLOR,
                )
                cell.grid(row=row, column=col, padx=cell_padx, pady=1, sticky="nsew")
                cell.grid_propagate(False)
                day_label = tk.Label(
                    cell,
                    text="",
                    fg="#f9fafb",
                    bg=OVERLAY_BG,
                    font=self._font(8, "bold"),
                    anchor="nw",
                    justify="left",
                )
                day_label.place(x=self._sc(3), y=self._sc(2))
                self._calendar_cells.append((cell, day_label))
                self._bind_drag(cell)
                self._bind_drag(day_label)

        for widget in (cal_border, cal_outer, headers, days_frame):
            self._bind_drag(widget)

    def _gaming_days_set(self) -> set[int]:
        return set(getattr(self.rules, "gaming_days", [0, 1, 2, 3, 4, 5, 6]) or [0, 1, 2, 3, 4, 5, 6])

    def _is_gaming_day_for_date(self, day: date) -> bool:
        return day.weekday() in self._gaming_days_set()

    def _refresh_calendar(self, *, force: bool = False) -> None:
        if not self._calendar_cells or self._calendar_month_label is None:
            return

        now = datetime.now()
        # Calendar only changes with date or gaming-days rules — skip full reconfigure otherwise.
        days_key = ",".join(str(d) for d in sorted(self._gaming_days_set()))
        calendar_key = f"{now.date().isoformat()}:{days_key}:{self._overlay_scale}"
        if not force and calendar_key == self._last_calendar_key:
            return
        self._last_calendar_key = calendar_key

        self._calendar_month_label.configure(text=now.strftime("%B %Y"))
        weeks = calendar_module.monthcalendar(now.year, now.month)
        cell_idx = 0

        for week in weeks:
            for day in week:
                if cell_idx >= len(self._calendar_cells):
                    break
                cell, day_label = self._calendar_cells[cell_idx]
                cell_idx += 1
                if day == 0:
                    cell.configure(bg=OVERLAY_BG, highlightthickness=0)
                    day_label.configure(text="", bg=OVERLAY_BG)
                    continue

                day_date = date(now.year, now.month, day)
                is_tech_day = self._is_gaming_day_for_date(day_date)
                bg = "#166534" if is_tech_day else OVERLAY_BG
                is_today = day == now.day
                today_border = CALENDAR_TODAY_BORDER_COLOR if is_today else CALENDAR_CELL_BORDER_COLOR
                cell.configure(
                    bg=bg,
                    highlightthickness=CALENDAR_TODAY_BORDER_THICKNESS if is_today else 1,
                    highlightbackground=today_border,
                    highlightcolor=today_border,
                )
                day_font = self._font(9, "bold") if is_today else self._font(8, "bold")
                day_label.configure(text=str(day), bg=bg, fg="#f9fafb", font=day_font)

        for idx in range(cell_idx, len(self._calendar_cells)):
            cell, day_label = self._calendar_cells[idx]
            cell.configure(bg=OVERLAY_BG, highlightthickness=0)
            day_label.configure(text="", bg=OVERLAY_BG)

    def _bind_drag(self, widget: tk.Widget) -> None:
        widget.bind("<ButtonPress-1>", self._on_drag_start)
        widget.bind("<B1-Motion>", self._on_drag_motion)

    def _on_drag_start(self, event: tk.Event) -> None:
        if self._resizing:
            return
        self._drag_start_x = int(event.x_root)
        self._drag_start_y = int(event.y_root)

    def _on_drag_motion(self, event: tk.Event) -> None:
        if self._resizing:
            return
        dx = int(event.x_root) - self._drag_start_x
        dy = int(event.y_root) - self._drag_start_y
        if dx == 0 and dy == 0:
            return

        x = self.root.winfo_x() + dx
        y = self.root.winfo_y() + dy
        self.root.geometry(f"+{x}+{y}")
        self._drag_start_x = int(event.x_root)
        self._drag_start_y = int(event.y_root)

    def _add_resize_grip(self, parent: tk.Widget) -> None:
        """Corner grip so users can freely resize the borderless overlay."""
        grip_size = max(OVERLAY_RESIZE_GRIP_PX, self._sc(OVERLAY_RESIZE_GRIP_PX))
        grip_row = tk.Frame(parent, bg=OVERLAY_BG)
        grip_row.pack(fill="x", pady=(self._sc(4), 0))
        grip = tk.Label(
            grip_row,
            text="◢",
            fg="#9ca3af",
            bg=OVERLAY_BG,
            font=self._font(12, "bold"),
            cursor="size_nw_se",
            width=2,
        )
        grip.pack(side="right", padx=(0, self._sc(2)), pady=(0, self._sc(2)))
        # Do not bind move-drag on the grip — only resize handlers.
        grip.bind("<ButtonPress-1>", self._on_resize_start)
        grip.bind("<B1-Motion>", self._on_resize_motion)
        grip.bind("<ButtonRelease-1>", self._on_resize_end)
        self._resize_grip = grip
        # Keep a small hit area consistent with scaled UI
        try:
            grip.configure(width=max(2, grip_size // 8))
        except Exception:
            pass

    def _on_resize_start(self, event: tk.Event) -> None:
        self._resizing = True
        self._resize_start_x = int(event.x_root)
        self._resize_start_y = int(event.y_root)
        self.root.update_idletasks()
        self._resize_start_w = max(OVERLAY_RESIZE_MIN_W, int(self.root.winfo_width() or 0))
        self._resize_start_h = max(OVERLAY_RESIZE_MIN_H, int(self.root.winfo_height() or 0))

    def _on_resize_motion(self, event: tk.Event) -> None:
        if not self._resizing:
            return
        dw = int(event.x_root) - self._resize_start_x
        dh = int(event.y_root) - self._resize_start_y
        width = max(OVERLAY_RESIZE_MIN_W, self._resize_start_w + dw)
        height = max(OVERLAY_RESIZE_MIN_H, self._resize_start_h + dh)
        try:
            x = int(self.root.winfo_x())
            y = int(self.root.winfo_y())
        except Exception:
            x, y = 100, 100
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _on_resize_end(self, event: tk.Event) -> None:
        if not self._resizing:
            return
        self._resizing = False
        try:
            width = max(OVERLAY_RESIZE_MIN_W, int(self.root.winfo_width() or 0))
        except Exception:
            width = OVERLAY_RESIZE_MIN_W
        # Map free pixel width back onto the scale factor used by layout rebuild.
        base_w = float(OVERLAY_WIDTH) if OVERLAY_WIDTH else 400.0
        scale = _clamp_overlay_scale(width / base_w)
        self._apply_overlay_scale(scale, persist=True)

    def _install_close_guard(self) -> None:
        # Close (X) and the in-window "−" both hide the display only; agent stays running.
        # Real quit still goes through tray → Quit → parent passcode.
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        self.root.bind("<Unmap>", self._on_window_unmap)
        self.root.bind("<Control-Shift-H>", lambda _event: self._toggle_overlay())
        self.root.bind("<Control-plus>", lambda _event: self._nudge_overlay_scale(OVERLAY_SCALE_STEP))
        self.root.bind("<Control-equal>", lambda _event: self._nudge_overlay_scale(OVERLAY_SCALE_STEP))
        self.root.bind("<Control-minus>", lambda _event: self._nudge_overlay_scale(-OVERLAY_SCALE_STEP))
        self.root.bind("<Control-KP_Add>", lambda _event: self._nudge_overlay_scale(OVERLAY_SCALE_STEP))
        self.root.bind("<Control-KP_Subtract>", lambda _event: self._nudge_overlay_scale(-OVERLAY_SCALE_STEP))
        # Native edge/corner resize: map final size back onto overlay scale presets.
        self.root.bind("<Configure>", self._on_window_configure)
        # Ensure the OS title-bar minimize box is enabled (standard Windows caption buttons).
        self.root.after(100, self._ensure_windows_minimize_box)

    def _on_window_unmap(self, _event: tk.Event | None = None) -> None:
        """User minimized via OS caption or our button — do not treat as exit."""
        # Intentionally empty: keep agent running; taskbar title still shows remaining time.
        return

    def _ensure_windows_minimize_box(self) -> None:
        """Make sure the native title bar includes the minimize (−) button on Windows."""
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.root.winfo_id())
            # Walk up to the top-level frame HWND Tk embeds in.
            user32 = ctypes.windll.user32
            GWL_STYLE = -16
            WS_MINIMIZEBOX = 0x00020000
            WS_MAXIMIZEBOX = 0x00010000
            WS_SYSMENU = 0x00080000
            WS_CAPTION = 0x00C00000
            GetWindowLong = user32.GetWindowLongW
            SetWindowLong = user32.SetWindowLongW
            GetParent = user32.GetParent
            # Climb to root owner window.
            root_hwnd = hwnd
            for _ in range(8):
                parent = int(GetParent(root_hwnd) or 0)
                if parent == 0:
                    break
                root_hwnd = parent
            style = int(GetWindowLong(root_hwnd, GWL_STYLE))
            new_style = style | WS_MINIMIZEBOX | WS_SYSMENU | WS_CAPTION
            # Keep maximize available for a normal window feel (optional but expected).
            new_style |= WS_MAXIMIZEBOX
            if new_style != style:
                SetWindowLong(root_hwnd, GWL_STYLE, new_style)
                # Force non-client area redraw so caption buttons appear.
                SWP_NOSIZE = 0x0001
                SWP_NOMOVE = 0x0002
                SWP_NOZORDER = 0x0004
                SWP_FRAMECHANGED = 0x0020
                user32.SetWindowPos(
                    root_hwnd,
                    0,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_FRAMECHANGED,
                )
        except Exception as exc:
            print(f"[gaming-timer] Could not ensure minimize box: {exc}", flush=True)

    def _on_window_configure(self, event: tk.Event) -> None:
        # Only react to root geometry changes (not child widgets).
        if event.widget is not self.root:
            return
        if self._resizing:
            return
        # Debounce free-resize → scale via existing end handler path only when user finishes;
        # Configure fires often, so we do not persist here.

    def _toggle_overlay(self) -> None:
        try:
            state = str(self.root.state())
        except Exception:
            state = "normal"
        if state == "iconic" or self._overlay_is_hidden():
            self.show_window(force=True)
        else:
            self.hide_window()

    def _start_background_workers(self) -> None:
        threading.Thread(target=self._rule_refresh_loop, daemon=True).start()
        threading.Thread(target=self._tray_loop, daemon=True, name="gaming-timer-tray").start()
        # Independent of the UI tick: keep the watchdog alive file fresh even if
        # a long game scan or network call stalls the main-thread tick once.
        threading.Thread(target=self._alive_heartbeat_loop, daemon=True, name="gaming-timer-alive").start()
        self.root.after(self._ui_queue_ms(), self._process_ui_queue)
        self.root.after(1000, self._tick)

    def _ui_queue_ms(self) -> int:
        return LR_UI_QUEUE_MS if self.low_resource_mode else UI_QUEUE_MS

    def _poll_seconds(self) -> int:
        """Adaptive tick interval: longer when idle; Low Resource Mode is slower still."""
        active = self.session is not None or (
            (time_module.monotonic() - self._last_detected_game_at) < max(60.0, self._detection_grace_seconds * 2)
        )
        if self.low_resource_mode:
            return LR_POLL_SECONDS if active else LR_POLL_IDLE_SECONDS
        return POLL_SECONDS if active else POLL_IDLE_SECONDS

    def _control_poll_seconds(self) -> int:
        return LR_CONTROL_POLL_SECONDS if self.low_resource_mode else CONTROL_POLL_SECONDS

    def _rule_refresh_seconds(self) -> int:
        return LR_RULE_REFRESH_SECONDS if self.low_resource_mode else RULE_REFRESH_SECONDS

    def _process_ui_queue(self) -> None:
        if not self.running:
            return
        while True:
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception as exc:
                print(f"[gaming-timer] UI callback failed: {exc}", flush=True)
        self.root.after(self._ui_queue_ms(), self._process_ui_queue)

    def _run_on_ui_thread(self, callback: Callable[[], None]) -> None:
        if threading.current_thread() is threading.main_thread():
            callback()
            return
        self._ui_queue.put(callback)

    def _is_on_any_monitor(self) -> bool:
        self.root.update_idletasks()
        width = max(200, int(self.root.winfo_width() or 0))
        height = max(120, int(self.root.winfo_height() or 0))
        x = int(self.root.winfo_x())
        y = int(self.root.winfo_y())
        if get_monitors:
            try:
                for mon in get_monitors():
                    if (
                        x + width > mon.x
                        and x < mon.x + mon.width
                        and y + height > mon.y
                        and y < mon.y + mon.height
                    ):
                        return True
            except Exception:
                return True
        return True

    def _overlay_needs_show(self) -> bool:
        if self._overlay_is_hidden():
            return True
        return not self._is_on_any_monitor()

    def _overlay_is_hidden(self) -> bool:
        if self._overlay_withdrawn:
            return True
        try:
            return float(self.root.attributes("-alpha")) < 0.1
        except Exception:
            try:
                return not bool(self.root.winfo_viewable())
            except Exception:
                return True

    def _apply_rules_from_backend(self) -> None:
        """Pull rules + today's elapsed from the backend and redraw the overlay."""
        self.rules = self.fetch_rules()
        self._refresh_previous_completed_seconds()
        self._sync_overlay_scale_from_backend()
        self._sync_low_resource_mode_from_backend()
        self._run_on_ui_thread(self._refresh_enforcement_ui)

    def _rule_refresh_loop(self) -> None:
        while self.running:
            try:
                self._apply_rules_from_backend()
            except Exception as exc:  # pragma: no cover - runtime resilience
                print(f"[gaming-timer] Could not refresh rules: {exc}", flush=True)
            # Re-read interval each cycle so Low Resource Mode takes effect without restart.
            for _ in range(max(10, self._rule_refresh_seconds())):
                if not self.running:
                    return
                time_module.sleep(1)

    def _on_system_resume(self, gap_seconds: float) -> None:
        print(f"[gaming-timer] System resume detected ({gap_seconds:.0f}s since last tick)", flush=True)
        self._last_backend_check = 0.0

        def _recover_overlay() -> None:
            # Recover the overlay after sleep only when he is not in a game.
            # deiconify/lift during fullscreen play steals focus and drops the title.
            if self.session is None:
                if self._overlay_is_hidden() or self._overlay_withdrawn or not self._is_on_any_monitor():
                    self._show_window_impl(force=True)
            self._refresh_calendar()
            self.root.update_idletasks()

        self._run_on_ui_thread(_recover_overlay)
        self._schedule_tray_refresh()

    def _schedule_tray_refresh(self) -> None:
        if self._tray_restart_scheduled or pystray is None:
            return
        self._tray_restart_scheduled = True

        def _restart() -> None:
            time_module.sleep(1.5)
            try:
                if self._tray_icon is not None:
                    self._tray_icon.stop()
            except Exception:
                pass
            self._tray_icon = None
            self.tray_available = False
            self._tray_restart_scheduled = False
            threading.Thread(target=self._tray_loop, daemon=True, name="gaming-timer-tray").start()

        threading.Thread(target=_restart, daemon=True, name="gaming-timer-tray-restart").start()

    def _touch_alive_file(self) -> None:
        try:
            _ALIVE_PATH.write_text(str(time_module.time()), encoding="utf-8")
        except Exception:
            pass

    def _alive_heartbeat_loop(self) -> None:
        """Touch the watchdog alive file on a background timer.

        The scheduled-task watchdog treats a stale alive file as a dead agent and
        force-kills it. That must not depend solely on the Tk UI tick succeeding.
        """
        while self.running:
            self._touch_alive_file()
            time_module.sleep(20)

    def _log_runtime_error(self, where: str, exc: BaseException) -> None:
        msg = f"[gaming-timer] {where}: {exc}"
        print(msg, flush=True)
        try:
            log_dir = _app_base_dir() / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / "desktop_agent_runtime.log"
            stamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"[{stamp}] {where}: {exc}\n")
        except Exception:
            pass

    def _schedule_next_tick(self) -> None:
        if not self.running:
            return
        try:
            delay_ms = max(1000, int(self._poll_seconds()) * 1000)
            self.root.after(delay_ms, self._tick)
        except Exception as exc:
            self._log_runtime_error("schedule_next_tick failed", exc)

    def _tick(self) -> None:
        if not self.running:
            return

        # Always re-arm the next tick, even if this one throws — otherwise the
        # overlay freezes, the alive file goes stale, and the watchdog kills us.
        try:
            self._touch_alive_file()

            now = time_module.monotonic()
            tick_gap = now - self._last_tick_mono
            self._last_tick_mono = now
            if tick_gap > max(self._poll_seconds() * 4, 60) and (now - self._startup_mono) > 60:
                self._on_system_resume(tick_gap)

            if now - self._last_heartbeat >= HEARTBEAT_SECONDS:
                self.send_heartbeat()
                self._last_heartbeat = now

            if now - self._last_control_poll >= self._control_poll_seconds():
                self._last_control_poll = now
                self._check_remote_controls()

            if now - self._last_backend_check >= BACKEND_CHECK_SECONDS:
                self._last_backend_check = now
                if not self._is_backend_running():
                    self._restart_backend()

            detected = self._detect_game_thrifty()
            if detected:
                self._last_detected_game_at = time_module.monotonic()
                self._handle_game_running(detected.game_name, detected.process_name, pid=detected.pid)
            else:
                if (
                    self.session is not None
                    and (time_module.monotonic() - self._last_detected_game_at) <= self._detection_grace_seconds
                    and self._session_still_alive()
                ):
                    self._handle_game_running(
                        self.session.game_name,
                        self.session.process_name,
                        pid=self.session.pid,
                    )
                else:
                    self._handle_no_game()

            # Keep last values fresh for heartbeats so the phone dashboard can show
            # exactly the same numbers the overlay is displaying (prevents confusion).
            self._last_elapsed_today = self._elapsed_today()
            if not self._is_gaming_day_today():
                self._last_time_left_seconds = 0.0
                self._last_over_limit_seconds = self._last_elapsed_today
            else:
                limit_s = (self.rules.daily_limit_minutes or 0) * 60
                self._last_over_limit_seconds = max(0.0, self._last_elapsed_today - limit_s)
                self._last_time_left_seconds = max(0.0, limit_s - self._last_elapsed_today)

            # Do not steal focus during an active game. Fullscreen titles often
            # report the overlay as hidden; lifting it kicks the player out.
            if (
                self.session is None
                and not getattr(self, "_user_hidden", False)
                and self._overlay_is_hidden()
            ):
                self.show_window()
        except Exception as exc:
            self._log_runtime_error("tick error", exc)
        finally:
            self._schedule_next_tick()

    @staticmethod
    def _pid_alive(pid: int | None) -> bool:
        if not pid or int(pid) <= 0:
            return False
        try:
            proc = psutil.Process(int(pid))
            if not proc.is_running():
                return False
            # Zombie processes count as not alive for our purposes.
            try:
                if proc.status() == psutil.STATUS_ZOMBIE:
                    return False
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False
        except Exception:
            return False

    def _session_still_alive(self) -> bool:
        if not self.session:
            return False
        if self._pid_alive(self.session.pid):
            return True
        # Fallback by process name if PID was recycled or never set.
        return self._is_process_running(self.session.process_name)

    def _detect_game_thrifty(self) -> DetectionResult | None:
        """Prefer cheap checks while a known game is already being timed.

        Full process table scans are the main CPU cost during active play; skip them
        most ticks when we already have a live session PID.
        """
        if self.session is not None and self._pid_alive(self.session.pid):
            self._session_tick_count += 1
            every = max(2, SESSION_FULL_SCAN_EVERY_N_TICKS)
            # Most ticks: trust the tracked PID (O(1)). Occasional full/light rescan
            # catches game switches without hammering the process list every interval.
            if self._session_tick_count % every != 0:
                return DetectionResult(
                    game_name=self.session.game_name,
                    process_name=self.session.process_name,
                    pid=int(self.session.pid or 0),
                )
            # Periodic light rescan (foreground-first) while playing.
            light = self.detector.detect(light=True)
            if light is not None:
                return light
            return DetectionResult(
                game_name=self.session.game_name,
                process_name=self.session.process_name,
                pid=int(self.session.pid or 0),
            )

        self._session_tick_count = 0
        self._idle_tick_count += 1
        # Idle: full scan only every other tick (or every 3rd in Low Resource Mode).
        full_every = 3 if self.low_resource_mode else 2
        use_light = (self._idle_tick_count % full_every) != 0
        return self.detector.detect(light=use_light)

    def _is_process_running(self, process_name: str) -> bool:
        target = str(process_name or "").strip().lower()
        if not target:
            return False
        for proc in psutil.process_iter(["name"]):
            try:
                name = (proc.info.get("name") or "").strip().lower()
                if name == target:
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            except Exception:
                continue
        return False

    def _handle_game_running(self, game_name: str, process_name: str, pid: int | None = None) -> None:
        now = datetime.now()
        started_new_session = False
        if self.session is None or self.session.process_name != process_name:
            self._end_session()
            started_at = now
            # Try to attach to an existing open session in the backend so that play time
            # continues accurately even if the agent was restarted mid-session.
            try:
                today = now.date().isoformat()
                data = self._json_request("GET", f"{API_BASE_URL}/api/sessions?limit=20")
                for s in data.get("sessions", []):
                    if str(s.get("started_at", "")).startswith(today) and not s.get("ended_at") and not s.get("duration_seconds"):
                        started_at = datetime.fromisoformat(str(s.get("started_at")))
                        self.session_start_remote_id = s.get("id")
                        break
            except Exception:
                pass
            self.session = GameSession(
                game_name=game_name,
                process_name=process_name,
                started_at=started_at,
                pid=int(pid) if pid else None,
            )
            if not self.session_start_remote_id:
                self.session_start_remote_id = self.start_session(self.session)
            self.notify("Game detected", f"Tracking {game_name}.")
            started_new_session = True
        elif self.session is not None and pid:
            # Keep PID fresh if the game relaunched under a new process.
            self.session.pid = int(pid)

        if self.gaming_disabled:
            self._shutdown_all_games_now()
            self._update_overlay("Gaming disabled", game_name, None)
            return

        if self.monitor_only:
            # Track time but no enforcement (warnings, sirens, kills, auto blocks)
            self._update_overlay("Monitoring only", game_name, None)
            return

        if started_new_session and not self._is_gaming_day_today() and self.session is not None:
            self.session.no_tech_violation_started_at = self.session.started_at
            self.session.no_tech_warning_interval_sent = 0
            today_key = now.date().isoformat()
            self._send_parent_alert(
                alert_type="no_tech_day_play",
                title="No-tech day alert",
                message=f"{game_name} started on a no-tech day.",
                # Intentionally no event key so each newly started game session alerts parents.
                event_key=None,
            )
            if self._last_no_tech_immediate_popup_date != today_key:
                self._show_no_tech_popup(game_name)
                self._last_no_tech_immediate_popup_date = today_key

        total_elapsed = self._elapsed_today()
        raw_remaining = self.rules.daily_limit_minutes * 60 - total_elapsed
        daily_remaining = max(0.0, raw_remaining)
        over_limit_seconds = max(0.0, -raw_remaining)
        minutes_left = max(0, int(daily_remaining // 60))
        outside_allowed_window = self._allowed_window_remaining() <= 0

        if outside_allowed_window:
            if not self.session.window_notified:
                self.session.window_notified = True
                self.notify("Gaming timer", f"{game_name} is outside the allowed play window.")
                self._send_parent_alert(
                    alert_type="outside_allowed_hours",
                    title="Outside allowed hours",
                    message=f"{game_name} is running outside allowed hours.",
                    event_key=f"outside-window:{DEVICE_ID}:{now.date().isoformat()}",
                )
        else:
            self.session.window_notified = False
            self.session.window_violation_started_at = None
            self.session.window_siren_interval_sent = 0

        for warning in sorted(self.rules.warning_minutes, reverse=True):
            if minutes_left <= warning and warning not in self.session.warnings_sent:
                self.session.warnings_sent.add(warning)
                self.notify("Gaming timer warning", f"{warning} minute(s) left for {game_name}.")

        crossed_daily_limit = (
            raw_remaining <= 0
            and self._last_raw_daily_remaining is not None
            and self._last_raw_daily_remaining > 0
        )
        self._last_raw_daily_remaining = raw_remaining

        if crossed_daily_limit:
            today_key = now.date().isoformat()
            self.session.limit_notified = True
            self.session.limit_popup_shown = True
            self.notify("Time is up", f"{game_name} has reached the daily limit.")
            self._send_parent_alert(
                alert_type="daily_limit_exceeded",
                title="Daily limit exceeded",
                message=f"{game_name} has reached the daily gaming limit.",
                event_key=f"over-limit-cross:{DEVICE_ID}:{today_key}:{int(now.timestamp())}",
            )
            self._show_limit_reached_popup()
            self._daily_limit_popup_shown_date = today_key

        is_no_tech_day = not self._is_gaming_day_today()
        self._update_overlay(
            "Outside allowed window" if outside_allowed_window else ("No-tech violation" if is_no_tech_day else "Playing"),
            game_name,
            daily_remaining,
            over_limit_seconds=over_limit_seconds,
            show_no_tech_elapsed=is_no_tech_day,
        )

        self._handle_violation_sirens(
            now=now,
            game_name=game_name,
            over_daily_limit=(daily_remaining <= 0),
            outside_allowed_window=outside_allowed_window,
            over_limit_seconds=over_limit_seconds,
        )

        self._handle_no_tech_day_warnings(now=now, game_name=game_name)

    def _is_gaming_day_today(self) -> bool:
        return self._is_gaming_day_for_date(datetime.now().date())

    def _handle_no_tech_day_warnings(self, now: datetime, game_name: str) -> None:
        if not self.session:
            return

        is_no_tech_day = not self._is_gaming_day_today()
        if not is_no_tech_day:
            self.session.no_tech_violation_started_at = None
            self.session.no_tech_warning_interval_sent = 0
            return

        if self.session.no_tech_violation_started_at is None:
            self.session.no_tech_violation_started_at = self.session.started_at
            self.session.no_tech_warning_interval_sent = 0
            return

        # Use total gaming time today (same source as the overlay/progress bar) so
        # no-tech alarms stay aligned with what the display shows.
        elapsed_seconds = max(0.0, self._elapsed_today())
        interval_seconds = max(60, int(self.rules.no_tech_warning_interval_minutes) * 60)
        interval = int(elapsed_seconds // interval_seconds)
        if interval < 1 or interval <= self.session.no_tech_warning_interval_sent:
            return

        self.session.no_tech_warning_interval_sent = interval
        interval_mins = int(self.rules.no_tech_warning_interval_minutes)
        threshold_mins = interval * interval_mins
        alarm_message = (
            f"{game_name} has been gaming for {self._format_minutes_phrase(threshold_mins)} "
            f"on a no-tech day."
        )
        self._show_siren_popup("No-tech day", alarm_message)
        # Also send a parent alert for the recurring no-tech (optional but useful for notifications)
        self._send_parent_alert(
            alert_type="no_tech_day_ongoing",
            title="No-tech day ongoing",
            message=alarm_message,
            event_key=f"no-tech-ongoing:{DEVICE_ID}:{now.date().isoformat()}:{interval}",
        )

    def _show_no_tech_popup(self, game_name: str) -> None:
        if self._no_tech_dialog_open:
            return

        self._no_tech_dialog_open = True
        self.notify("No-tech day", "This is a no-tech day.")

        popup = tk.Toplevel(self.root)
        popup.title("No-tech day")
        popup.configure(bg="#1e293b")
        popup.attributes("-topmost", True)
        popup.resizable(False, False)

        width, height = 600, 300
        self._center_window(popup, width, height)

        frame = tk.Frame(popup, bg="#1e293b", padx=22, pady=20)
        frame.pack(fill="both", expand=True)

        tk.Label(
            frame,
            text="This is a no-tech day",
            fg="#f8fafc",
            bg="#1e293b",
            font=("Segoe UI", 28, "bold"),
        ).pack(pady=(24, 12))

        tk.Label(
            frame,
            text=f"{game_name} is running.",
            fg="#cbd5e1",
            bg="#1e293b",
            font=("Segoe UI", 14, "bold"),
        ).pack(pady=(0, 22))

        def _ack() -> None:
            self._no_tech_dialog_open = False
            try:
                popup.destroy()
            except Exception:
                pass

        tk.Button(
            frame,
            text="OK",
            font=("Segoe UI", 14, "bold"),
            padx=20,
            pady=8,
            command=_ack,
        ).pack()

        popup.protocol("WM_DELETE_WINDOW", _ack)

        try:
            popup.grab_set()
            popup.focus_force()
        except Exception:
            pass

    def _handle_violation_sirens(
        self,
        now: datetime,
        game_name: str,
        over_daily_limit: bool,
        outside_allowed_window: bool,
        over_limit_seconds: float,
    ) -> None:
        if not self.session:
            return

        interval_mins = max(1, int(self.rules.alarm_interval_minutes))

        if over_daily_limit:
            interval_seconds = max(60, interval_mins * 60)
            interval = int(max(0.0, float(over_limit_seconds)) // interval_seconds)
            if interval >= 1 and interval > self._daily_limit_siren_interval_sent:
                self._daily_limit_siren_interval_sent = interval
                self._show_siren_popup(
                    "Time limit exceeded",
                    f"{game_name} is still running {self._format_seconds(over_limit_seconds)} past the daily limit.",
                )
        else:
            self._daily_limit_violation_started_at = None
            self._daily_limit_siren_interval_sent = 0

        if outside_allowed_window:
            # Track violation per gaming session so idle time between sessions does not
            # advance the alarm clock ahead of the on-screen elapsed timer.
            if self.session.window_violation_started_at is None:
                self.session.window_violation_started_at = now
                self.session.window_siren_interval_sent = 0
            self._trigger_recurring_siren(
                started_at=self.session.window_violation_started_at,
                already_sent=self.session.window_siren_interval_sent,
                set_sent=lambda interval: setattr(self.session, "window_siren_interval_sent", interval),
                title="Outside allowed hours",
                message_builder=lambda threshold_mins: (
                    f"{game_name} has been gaming for {self._format_minutes_phrase(threshold_mins)} "
                    f"outside allowed hours."
                ),
            )
        else:
            self.session.window_violation_started_at = None
            self.session.window_siren_interval_sent = 0

    def _trigger_recurring_siren(
        self,
        started_at: datetime,
        already_sent: int,
        set_sent,
        title: str,
        message: str = "",
        interval_minutes: int | None = None,
        *,
        message_builder: Callable[[int], str] | None = None,
    ) -> None:
        if interval_minutes is None:
            interval_minutes = int(self.rules.alarm_interval_minutes)
        interval_seconds = max(60, int(interval_minutes) * 60)
        seconds_since = (datetime.now() - started_at).total_seconds()
        interval = int(seconds_since // interval_seconds)
        if interval < 1 or interval <= already_sent:
            return

        set_sent(interval)
        threshold_mins = interval * int(interval_minutes)
        popup_message = message_builder(threshold_mins) if message_builder else message
        self._show_siren_popup(title, popup_message)

    def _show_limit_reached_popup(self) -> None:
        if self._limit_reached_dialog_open:
            return
        self._limit_reached_dialog_open = True
        popup = tk.Toplevel(self.root)
        popup.title("Gaming Time Has Ended")
        popup.configure(bg="#0b1220")
        popup.attributes("-topmost", True)
        popup.resizable(False, False)

        width, height = 800, 500
        self._center_window(popup, width, height)

        frame = tk.Frame(popup, bg="#0b1220", padx=30, pady=24)
        frame.pack(fill="both", expand=True)

        tk.Label(
            frame,
            text="Gaming Time Has Ended",
            fg="#f8fafc",
            bg="#0b1220",
            font=("Segoe UI", 40, "bold"),
            wraplength=720,
            justify="center",
        ).pack(pady=(40, 22))

        tk.Label(
            frame,
            text="Daily gaming limit reached.",
            fg="#cbd5e1",
            bg="#0b1220",
            font=("Segoe UI", 20, "bold"),
        ).pack(pady=(0, 28))

        def _close() -> None:
            self._limit_reached_dialog_open = False
            try:
                popup.destroy()
            except Exception:
                pass

        tk.Button(
            frame,
            text="OK",
            font=("Segoe UI", 18, "bold"),
            padx=28,
            pady=10,
            command=_close,
        ).pack()

        popup.protocol("WM_DELETE_WINDOW", _close)
        try:
            popup.grab_set()
            popup.focus_force()
        except Exception:
            pass

    def _show_siren_popup(
        self,
        title: str,
        message: str,
        loudness_override: str | None = None,
        sound_key_override: str | None = None,
        force_restart: bool = False,
    ) -> None:
        if self._siren_dialog_open:
            if not force_restart:
                return
            self._stop_active_alarm(from_remote=False)

        # Alarm popups are Toplevel children; they won't show if the overlay root is withdrawn.
        self.show_window(force=True)
        try:
            self.root.update_idletasks()
        except Exception:
            pass

        self._siren_dialog_open = True
        self._play_siren_sound(loudness_override=loudness_override, sound_key_override=sound_key_override)

        popup = tk.Toplevel(self.root)
        popup.title(title)
        popup.configure(bg="#7f1d1d")
        popup.attributes("-topmost", True)
        popup.resizable(False, False)

        width, height = 720, 420
        self._center_window(popup, width, height)

        frame = tk.Frame(popup, bg="#7f1d1d", padx=24, pady=22)
        frame.pack(fill="both", expand=True)

        tk.Label(
            frame,
            text="⚠ ALARM",
            fg="#fff1f2",
            bg="#7f1d1d",
            font=("Segoe UI", 34, "bold"),
        ).pack(pady=(26, 10))

        tk.Label(
            frame,
            text=message,
            fg="#ffe4e6",
            bg="#7f1d1d",
            font=("Segoe UI", 18, "bold"),
            wraplength=640,
            justify="center",
        ).pack(pady=(0, 26))

        self._active_alarm_popup = popup

        def _silence() -> None:
            self._stop_active_alarm(from_remote=False)

        tk.Button(
            frame,
            text="Silence Alarm",
            font=("Segoe UI", 16, "bold"),
            padx=24,
            pady=10,
            command=_silence,
        ).pack()

        popup.protocol("WM_DELETE_WINDOW", _silence)

        try:
            popup.transient(self.root)
            popup.lift()
            popup.attributes("-topmost", True)
            popup.update_idletasks()
            popup.grab_set()
            popup.focus_force()
        except Exception:
            pass

    def _play_siren_sound(self, loudness_override: str | None = None, sound_key_override: str | None = None) -> None:
        mode = str(loudness_override or getattr(self.rules, "alarm_loudness_mode", "normal") or "normal").strip().lower()
        if mode not in {"quiet", "normal", "loud"}:
            mode = "normal"

        self._siren_stop_event.clear()

        preferred_sound = sound_key_override or getattr(self.rules, "alarm_sound_key", None)
        self._custom_alarm_file = self._find_custom_alarm_file(preferred_sound)
        if self._custom_alarm_file is not None and self._custom_alarm_file.exists():
            if self._start_custom_alarm_loop(self._custom_alarm_file):
                return

        if winsound is not None:
            wav_path = self._siren_wave_files.get(mode)
            if wav_path is not None and wav_path.exists():
                try:
                    winsound.PlaySound(str(wav_path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
                    return
                except Exception:
                    pass

        profile = {
            "quiet": {"cycles": 8, "step_ms": 40, "min_hz": 760, "max_hz": 1320, "step_hz": 80},
            "normal": {"cycles": 12, "step_ms": 45, "min_hz": 700, "max_hz": 1450, "step_hz": 70},
            "loud": {"cycles": 16, "step_ms": 50, "min_hz": 640, "max_hz": 1650, "step_hz": 65},
        }
        cfg = profile.get(mode, profile["normal"])

        def _worker() -> None:
            if winsound is not None:
                try:
                    for _ in range(int(cfg["cycles"])):
                        if self._siren_stop_event.is_set():
                            break
                        # Sweep up (police-siren style)
                        hz = int(cfg["min_hz"])
                        while hz <= int(cfg["max_hz"]):
                            if self._siren_stop_event.is_set():
                                break
                            winsound.Beep(hz, int(cfg["step_ms"]))
                            hz += int(cfg["step_hz"])

                        # Sweep down
                        hz = int(cfg["max_hz"])
                        while hz >= int(cfg["min_hz"]):
                            if self._siren_stop_event.is_set():
                                break
                            winsound.Beep(hz, int(cfg["step_ms"]))
                            hz -= int(cfg["step_hz"])
                    return
                except Exception:
                    pass

            try:
                for _ in range(int(cfg["cycles"]) * 3):
                    if self._siren_stop_event.is_set():
                        break
                    self.root.bell()
                    time_module.sleep(0.18)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _stop_siren_sound(self) -> None:
        self._siren_stop_event.set()

        if self._mci_alarm_active:
            try:
                self._mci_send(f"stop {self._mci_alarm_alias}")
                self._mci_send(f"close {self._mci_alarm_alias}")
            except Exception:
                pass
            self._mci_alarm_active = False

        if winsound is not None:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass

    def _resource_roots(self) -> list[Path]:
        roots = [_app_base_dir()]
        try:
            frozen_meipass = getattr(sys, "_MEIPASS", None)
            if frozen_meipass:
                roots.append(Path(frozen_meipass))
        except Exception:
            pass
        return roots

    def _find_custom_alarm_file(self, preferred_key: str | None = None) -> Path | None:
        base = _app_base_dir()
        env_value = str(os.getenv("GAMING_TIMER_ALARM_SOUND_FILE", "")).strip()

        candidates: list[Path] = []
        preferred = str(preferred_key or "").strip()
        if preferred in ALARM_SOUND_ALLOWED:
            for root in self._resource_roots():
                candidates.extend(
                    [
                        root / preferred,
                        root / "alarm-sounds" / preferred,
                        root / "assets" / preferred,
                    ]
                )

        # Fallback from environment only after trying explicit selected sound.
        if env_value:
            env_path = Path(env_value)
            if not env_path.is_absolute():
                env_path = base / env_path
            candidates.append(env_path)

        for root in self._resource_roots():
            candidates.extend(
                [
                    root / "alarm_sound.wav",
                    root / "alarm_sound.mp3",
                    root / "alarm.wav",
                    root / "alarm.mp3",
                ]
            )

        for candidate in candidates:
            try:
                if candidate.exists() and candidate.is_file() and candidate.suffix.lower() in {".wav", ".mp3"}:
                    return candidate
            except Exception:
                continue
        return None

    def _mci_send(self, command: str) -> bool:
        if sys.platform != "win32":
            return False
        try:
            result = ctypes.windll.winmm.mciSendStringW(command, None, 0, None)
            return int(result) == 0
        except Exception:
            return False

    def _start_custom_alarm_loop(self, path: Path) -> bool:
        if sys.platform != "win32":
            return False

        safe_path = str(path).replace('"', '""')
        self._mci_send(f"close {self._mci_alarm_alias}")

        media_type = "waveaudio" if path.suffix.lower() == ".wav" else "mpegvideo"
        open_ok = self._mci_send(f'open "{safe_path}" type {media_type} alias {self._mci_alarm_alias}')
        if not open_ok:
            return False

        play_ok = self._mci_send(f"play {self._mci_alarm_alias} repeat")
        if not play_ok:
            self._mci_send(f"close {self._mci_alarm_alias}")
            return False

        self._mci_alarm_active = True
        return True

    def _stop_active_alarm(self, from_remote: bool) -> None:
        self._siren_dialog_open = False
        self._stop_siren_sound()

        popup = self._active_alarm_popup
        self._active_alarm_popup = None
        if popup is not None:
            try:
                if popup.winfo_exists():
                    popup.destroy()
            except Exception:
                pass

        if from_remote:
            self.notify("Parent control", "Alarm stopped remotely.")

    def _prepare_siren_wave_files(self) -> dict[str, Path]:
        base = _app_base_dir()
        specs = {
            "quiet": (780.0, 1280.0, 1.8),
            "normal": (700.0, 1450.0, 1.55),
            "loud": (620.0, 1680.0, 1.35),
        }
        files: dict[str, Path] = {}

        for mode, spec in specs.items():
            path = base / f"siren_{mode}.wav"
            try:
                if not path.exists():
                    self._write_siren_wave(path, spec[0], spec[1], spec[2])
                files[mode] = path
            except Exception:
                continue
        return files

    @staticmethod
    def _write_siren_wave(path: Path, low_hz: float, high_hz: float, period_seconds: float) -> None:
        sample_rate = 22050
        duration_seconds = 6.0
        amplitude = 0.33

        frame_count = int(sample_rate * duration_seconds)
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)

            frames = bytearray()
            for i in range(frame_count):
                t = i / sample_rate
                phase = (t % period_seconds) / period_seconds
                if phase < 0.5:
                    freq = low_hz + ((high_hz - low_hz) * (phase / 0.5))
                else:
                    freq = high_hz - ((high_hz - low_hz) * ((phase - 0.5) / 0.5))

                # Blend fundamental + harmonic for a fuller siren tone.
                tone = (
                    math.sin(2.0 * math.pi * freq * t) * 0.78
                    + math.sin(2.0 * math.pi * (freq * 2.0) * t) * 0.22
                )
                sample = int(max(-1.0, min(1.0, tone * amplitude)) * 32767)
                frames.extend(struct.pack("<h", sample))

            wav_file.writeframes(frames)

    def _center_window(self, window: tk.Toplevel, width: int, height: int) -> None:
        try:
            screen_w = self.root.winfo_screenwidth()
            screen_h = self.root.winfo_screenheight()
            x = max(0, int((screen_w - width) / 2))
            y = max(0, int((screen_h - height) / 2))
            window.geometry(f"{width}x{height}+{x}+{y}")
        except Exception:
            window.geometry(f"{width}x{height}+120+120")

    def _handle_no_game(self) -> None:
        if self.session is not None:
            self._end_session()
        self.session = None
        self.session_start_remote_id = None
        # Launcher scan is another full process_iter — only run occasionally while idle.
        launcher_every = 4 if self.low_resource_mode else 3
        check_launcher = (self._idle_tick_count % launcher_every) == 0
        if check_launcher and self.detector.launcher_open():
            self._update_overlay("Idle", "Launcher open (not actively gaming)", None)
        else:
            self._update_overlay("Idle", "Monitoring…", None)

    def _check_remote_controls(self) -> None:
        try:
            data = self._json_request("GET", f"{API_BASE_URL}/api/control/next?device_id={DEVICE_ID}")
        except Exception:
            return

        action = data.get("action")
        if not action:
            return

        action_id = int(action.get("action_id", 0) or 0)
        action_name = str(action.get("action") or "")
        payload = action.get("payload") or {}
        status = "done"
        detail = ""

        try:
            if action_name == "shutdown_games":
                terminated = self._shutdown_all_games_now()
                detail = f"Terminated {terminated} process(es)."
            elif action_name == "internet_off":
                minutes = max(1, int(payload.get("duration_minutes", 15)))
                self._schedule_internet_off(minutes)
                detail = f"Scheduled internet off for {minutes} minute(s)."
            elif action_name == "internet_on":
                self._remove_internet_block()
                detail = "Internet re-enabled immediately by parent command."
            elif action_name == "enable_monitor_mode":
                self._set_monitor_only(True)
                detail = "Monitor only mode enabled."
            elif action_name == "disable_monitor_mode":
                self._set_monitor_only(False)
                detail = "Monitor only mode disabled."
            elif action_name == "disable_gaming":
                self._set_gaming_disabled(True)
                detail = "Gaming disabled."
            elif action_name == "enable_gaming":
                self._set_gaming_disabled(False)
                detail = "Gaming enabled."
            elif action_name == "restart_backend":
                # Prefer backend-owned detached relaunch. Still try a local start if down.
                self._restart_backend()
                detail = "Backend restart/ensure-running handled by desktop agent fallback."
            elif action_name == "set_overlay_scale":
                scale = _clamp_overlay_scale(payload.get("scale", OVERLAY_SCALE_DEFAULT))
                self._run_on_ui_thread(lambda s=scale: self._apply_overlay_scale(s, persist=False))
                detail = f"Overlay scale set to {scale:.2f}."
            elif action_name == "set_low_resource_mode":
                enabled = bool(payload.get("enabled", False))
                self.low_resource_mode = enabled
                self._run_on_ui_thread(self._refresh_low_resource_badge)
                detail = f"Low Resource Mode {'enabled' if enabled else 'disabled'}."
                self.notify(
                    "Performance",
                    "Low Resource Mode " + ("ON — slower scans for smoother gaming." if enabled else "OFF."),
                )
            elif action_name == "restart_desktop_app":
                # Backend already kills + relaunches us via /api/control/restart-desktop-app.
                # Do NOT quit here: a leftover pending action used to make every new instance
                # exit on first poll (~8s), which looked like "timer dies after a few minutes".
                detail = "Desktop app restart acknowledged (no self-exit; backend owns relaunch)."
            elif action_name == "reload_rules":
                self._apply_rules_from_backend()
                detail = "Rules reloaded from backend."
            elif action_name == "reset_today_time":
                self._apply_timer_reset()
                detail = "Today's used time was reset."
            elif action_name == "reset_timer":
                self._apply_timer_reset()
                detail = "Reset in-memory session timer state."
            elif action_name == "test_alarm":
                loudness = str(payload.get("loudness_mode") or "").strip().lower()
                if loudness not in {"quiet", "normal", "loud"}:
                    loudness = None
                self._show_siren_popup(
                    "Alarm test",
                    "This is a parent-triggered alarm test.",
                    loudness_override=loudness,
                    sound_key_override=str(payload.get("alarm_sound_key") or "").strip() or None,
                    force_restart=True,
                )
                detail = f"Played test alarm ({loudness or self.rules.alarm_loudness_mode})."
            elif action_name == "stop_alarm":
                self._stop_active_alarm(from_remote=True)
                detail = "Alarm stop command applied."
            else:
                status = "error"
                detail = f"Unknown action: {action_name}"
        except Exception as exc:
            status = "error"
            detail = str(exc)

        try:
            self._json_request(
                "POST",
                f"{API_BASE_URL}/api/control/complete",
                {"action_id": action_id, "status": status, "detail": detail},
            )
        except Exception:
            pass

    def _shutdown_all_games_now(self) -> int:
        targets = set(KNOWN_GAME_PROCESSES) | set(KNOWN_LAUNCHER_PROCESSES)
        terminated = 0
        for proc in psutil.process_iter(["name"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name and name in targets:
                    proc.kill()
                    terminated += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            except Exception:
                continue
        self.notify("Parent control", f"Shut down {terminated} game/launcher process(es).")
        return terminated

    def _apply_timer_reset(self) -> None:
        self._previous_completed_seconds = 0.0
        self._run_on_ui_thread(self._refresh_enforcement_ui)
        if not self.session:
            self.notify("Parent control", "Today's used time was reset.")
            return

        self.session.started_at = datetime.now()
        self.session.warnings_sent.clear()
        self.session.limit_notified = False
        self.session.window_notified = False
        self.session.limit_violation_started_at = None
        self.session.window_violation_started_at = None
        self.session.limit_siren_interval_sent = 0
        self.session.window_siren_interval_sent = 0
        self.session.limit_popup_shown = False
        self.session.no_tech_violation_started_at = None
        self.session.no_tech_warning_interval_sent = 0
        self.notify("Parent control", "Today's used time was reset.")

    def _cleanup_internet_block_rules(self) -> None:
        """Remove any firewall rules we previously created for internet blocking.
        Safe to call anytime; leaves other firewall rules alone.
        """
        try:
            cmd = 'Remove-NetFirewallRule -DisplayName "GamingTimer-InternetBlock*" -ErrorAction SilentlyContinue'
            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except Exception:
            pass

    def _remove_internet_block(self) -> None:
        """Immediately remove any active internet block (firewall rules) and clear state."""
        self._internet_unblock_event.set()
        self._cleanup_internet_block_rules()
        if self._internet_block_active:
            self._internet_block_active = False
            self._internet_block_until = None
            try:
                self.notify("Parent control", "Internet has been re-enabled (parent command or timer).")
            except Exception:
                pass

    def _apply_internet_block(self, minutes: int) -> None:
        """Apply a broad outbound internet block using Windows Firewall, while explicitly
        allowing Tailscale traffic so the phone dashboard (via Funnel) and remote control
        remain working. This replaces the old adapter-disable approach that would kill
        Tailscale and orphan the phone app.
        """
        if not self._is_windows_admin():
            raise RuntimeError("Internet control needs administrator privileges on the child PC.")

        self._cleanup_internet_block_rules()
        self._internet_unblock_event.clear()
        self._internet_block_active = True
        self._internet_block_until = time_module.time() + (max(1, minutes) * 60)

        # Build the PowerShell that creates safe block + Tailscale allow rules.
        # Order: first the broad block, then specific allows (allows should take precedence for matching traffic).
        ps_commands = [
            # Clean again just in case
            'Remove-NetFirewallRule -DisplayName "GamingTimer-InternetBlock*" -ErrorAction SilentlyContinue | Out-Null',
            # Broad block for everything outbound (the punishment)
            'New-NetFirewallRule -DisplayName "GamingTimer-InternetBlock-All" -Direction Outbound -Action Block -Enabled True -Profile Any | Out-Null',
            # Allow the Tailscale executable (common install locations)
            r'New-NetFirewallRule -DisplayName "GamingTimer-InternetBlock-Allow-TS-Exe" -Program "C:\Program Files\Tailscale\tailscale.exe" -Direction Outbound -Action Allow -Enabled True | Out-Null',
            r'New-NetFirewallRule -DisplayName "GamingTimer-InternetBlock-Allow-TS-Exe86" -Program "C:\Program Files (x86)\Tailscale\tailscale.exe" -Direction Outbound -Action Allow -Enabled True | Out-Null',
            # Allow Tailscale's main WireGuard port (helps even if exe path varies)
            'New-NetFirewallRule -DisplayName "GamingTimer-InternetBlock-Allow-TS-Port" -Direction Outbound -Protocol UDP -LocalPort 41641 -Action Allow -Enabled True | Out-Null',
            'New-NetFirewallRule -DisplayName "GamingTimer-InternetBlock-Allow-TS-PortTcp" -Direction Outbound -Protocol TCP -LocalPort 41641 -Action Allow -Enabled True | Out-Null',
            # Allow traffic on the Tailscale virtual adapter/interface if present
            'New-NetFirewallRule -DisplayName "GamingTimer-InternetBlock-Allow-TS-If" -Direction Outbound -InterfaceAlias "*Tailscale*" -Action Allow -Enabled True | Out-Null',
        ]
        create_cmd = "; ".join(ps_commands)

        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", create_cmd],
                check=False,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.notify("Parent control", f"Internet blocked for {minutes} minute(s). (Tailscale/phone control preserved)")
        except Exception as exc:
            self._internet_block_active = False
            self._internet_block_until = None
            self.notify("Parent control", f"Internet block setup failed: {exc}")
            return

        def _worker() -> None:
            # Use short sleeps so we can react to an immediate "unblock" from the phone
            total_seconds = max(60, int(minutes) * 60)
            for _ in range(total_seconds):
                if self._internet_unblock_event.is_set():
                    break
                time_module.sleep(1)
            # Always clean up on exit of the timer (or early cancel)
            self._remove_internet_block()

        threading.Thread(target=_worker, daemon=True).start()

    def _schedule_internet_off(self, minutes: int) -> None:
        # Kept for backward compatibility with the action name; delegates to the safe implementation.
        self._apply_internet_block(minutes)

    def _set_monitor_only(self, enabled: bool) -> None:
        self.monitor_only = bool(enabled)
        self._refresh_enforcement_ui()
        self.notify("Parent control", "Monitor only mode " + ("enabled" if enabled else "disabled"))

    def _set_gaming_disabled(self, disabled: bool) -> None:
        self.gaming_disabled = bool(disabled)
        self._refresh_enforcement_ui()
        if disabled:
            self._shutdown_all_games_now()
        self.notify("Parent control", "Gaming " + ("disabled" if disabled else "enabled"))

    def _restart_backend(self) -> None:
        if self._is_backend_running():
            return
        try:
            base = _app_base_dir()
            python = base / ".venv" / "Scripts" / "python.exe"
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            if python.exists():
                subprocess.Popen(
                    [str(python), "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"],
                    cwd=str(base),
                    creationflags=creationflags,
                )
            else:
                launchers = [base / "Run-GamingTimer-Backend.cmd", base / "Start-Backend.cmd"]
                launcher = next((path for path in launchers if path.exists()), None)
                if launcher is None:
                    self.notify("System", "Backend launcher not found")
                    return
                subprocess.Popen(
                    [str(launcher)],
                    cwd=str(base),
                    creationflags=creationflags,
                )
            self.notify("System", "Attempted to restart local backend")
        except Exception as exc:
            self.notify("System", f"Backend restart failed: {exc}")

    def _is_backend_running(self) -> bool:
        try:
            with urlopen(f"{API_BASE_URL}/", timeout=2) as response:
                return int(getattr(response, "status", 200) or 200) < 500
        except Exception:
            pass
        try:
            for proc in psutil.process_iter(["name", "cmdline"]):
                name = (proc.info.get("name") or "").lower()
                if name == "gamingtimerbackend.exe":
                    return True
                if name in {"python.exe", "pythonw.exe"}:
                    cmdline = " ".join(proc.info.get("cmdline") or []).lower()
                    if "uvicorn" in cmdline and "backend.main" in cmdline:
                        return True
        except Exception:
            pass
        return False

    def _refresh_enforcement_ui(self) -> None:
        # Update overlay text and force visible
        try:
            is_no_tech_day = not self._is_gaming_day_today()
            remaining = None
            if self.session:
                remaining = max(0, int(self.rules.daily_limit_minutes * 60 - self._elapsed_today()))
            self._update_overlay(
                self.window_state.get() or "Idle",
                self.game_state.get() or "Monitoring…",
                remaining,
                show_no_tech_elapsed=is_no_tech_day and self.session is not None,
            )
            if self.session is None:
                self.show_window()
        except Exception:
            pass

    @staticmethod
    def _is_windows_admin() -> bool:
        if sys.platform != "win32":
            return False
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    def _update_overlay(
        self,
        state: str,
        game_name: str,
        remaining: float | None,
        over_limit_seconds: float = 0.0,
        *,
        show_no_tech_elapsed: bool = False,
    ) -> None:
        self._refresh_day_banner()
        self.window_state.set(state)
        self.game_state.set(game_name)
        extras = []
        if getattr(self, 'monitor_only', False): extras.append('MONITORING ONLY')
        if getattr(self, 'gaming_disabled', False): extras.append('GAMING DISABLED')
        if getattr(self, '_internet_block_active', False): extras.append('INTERNET DISABLED')
        if getattr(self, 'low_resource_mode', False): extras.append('LOW RESOURCE')
        self.detail_state.set(' | '.join(extras) if extras else API_BASE_URL)
        self._refresh_low_resource_badge()

        is_no_tech = not self._is_gaming_day_today()
        display_remaining = remaining
        display_over = max(0.0, float(over_limit_seconds or 0.0))

        if remaining is None:
            self.time_state.set(self._idle_time_text())
            idle_over_limit_seconds = display_over
            if idle_over_limit_seconds <= 0:
                idle_over_limit_seconds = self._over_limit_today_seconds()
            display_over = idle_over_limit_seconds
            display_remaining = max(0.0, float(self.rules.daily_limit_minutes or 0) * 60.0 - self._elapsed_today())

            if idle_over_limit_seconds > 0:
                self.over_time_state.set(f"Time over: +{self._format_seconds(idle_over_limit_seconds)}")
                self.over_time_label.configure(fg="#f87171")
            else:
                self.over_time_state.set("")
                self.over_time_label.configure(fg="#fb923c")
            self.time_label.configure(font=self._font(13, "bold"))
            self._update_progress_bar()
            self._update_taskbar_display(
                remaining_seconds=display_remaining,
                over_limit_seconds=display_over,
                is_no_tech_day=is_no_tech,
                idle=True,
            )
            return
        self.time_label.configure(font=self._font(22, "bold"))
        if show_no_tech_elapsed:
            elapsed = max(0.0, self._elapsed_today())
            self.time_state.set(self._format_seconds(elapsed))
            self.over_time_state.set(f"NO-TECH · +{self._format_seconds(elapsed)}")
            self.over_time_label.configure(fg="#f87171")
        else:
            self.time_state.set(self._format_seconds(remaining))
            if over_limit_seconds > 0:
                self.over_time_state.set(f"Time over: +{self._format_seconds(over_limit_seconds)}")
                self.over_time_label.configure(fg="#f87171")
            else:
                self.over_time_state.set("")
                self.over_time_label.configure(fg="#fb923c")
        self._update_progress_bar()
        self._update_taskbar_display(
            remaining_seconds=max(0.0, float(remaining or 0.0)),
            over_limit_seconds=display_over,
            is_no_tech_day=is_no_tech or show_no_tech_elapsed,
            idle=False,
        )

    def _over_limit_today_seconds(self) -> float:
        if self.rules.daily_limit_minutes <= 0:
            return 0.0
        limit_seconds = max(0.0, float(self.rules.daily_limit_minutes) * 60.0)
        return max(0.0, self._elapsed_today() - limit_seconds)

    def _refresh_day_banner(self) -> None:
        now = datetime.now()
        day_name = now.strftime("%A")
        is_tech_day = self._is_gaming_day_today()
        day_kind = "tech" if is_tech_day else "no-tech"
        self.day_banner_prefix_state.set(f"Today is {day_name}, a ")
        self.day_banner_kind_state.set(day_kind)
        self.day_banner_suffix_state.set(" day. Have a great day!")
        if self.day_kind_label is not None:
            self.day_kind_label.configure(fg="#86efac" if is_tech_day else "#fca5a5")
        self._refresh_calendar()

    def _update_taskbar_display(
        self,
        *,
        remaining_seconds: float,
        over_limit_seconds: float,
        is_no_tech_day: bool,
        idle: bool = False,
    ) -> None:
        """Show remaining/over time on the taskbar title; color via dynamic window icon.

        Windows does not recolor taskbar title text, so we use a blue/red icon.
        """
        over = max(0.0, float(over_limit_seconds or 0.0))
        remaining = max(0.0, float(remaining_seconds or 0.0))
        alert = is_no_tech_day or over > 0

        if is_no_tech_day:
            elapsed = max(0.0, self._elapsed_today())
            title = f"NO-TECH · {self._format_seconds(elapsed)} · {APP_NAME}"
            short = self._format_seconds(elapsed)
            color = TASKBAR_COLOR_ALERT
            color_key = "red-notech"
        elif over > 0:
            title = f"+{self._format_seconds(over)} OVER · {APP_NAME}"
            short = f"+{self._format_seconds(over)}"
            color = TASKBAR_COLOR_ALERT
            color_key = "red-over"
        else:
            title = f"{self._format_seconds(remaining)} left · {APP_NAME}"
            short = self._format_seconds(remaining)
            color = TASKBAR_COLOR_REMAINING
            color_key = "blue-left"

        if title != self._last_taskbar_title:
            try:
                self.root.title(title)
            except Exception:
                pass
            self._last_taskbar_title = title

        # Icon: update when color band changes or the minute display rolls (keeps cost low).
        icon_key = f"{color_key}:{short[:5] if len(short) >= 5 else short}"
        if icon_key != self._last_taskbar_color_key:
            self._last_taskbar_color_key = icon_key
            self._set_taskbar_icon(color, short if not idle else short[:5])
            self._set_taskbar_progress_state(alert=alert, remaining=remaining, over=over)

    def _set_taskbar_icon(self, rgb: tuple[int, int, int], time_text: str) -> None:
        if Image is None or ImageDraw is None:
            return
        try:
            import base64
            import io

            size = 64
            img = Image.new("RGB", (size, size), color=rgb)
            draw = ImageDraw.Draw(img)
            # Compact time string for the icon (Windows scales it down).
            label = (time_text or "")[-5:] if len(time_text or "") > 5 else (time_text or "")
            draw.rectangle((4, 4, size - 5, size - 5), outline=(255, 255, 255), width=2)
            if ":" in label:
                draw.text((10, 20), label, fill=(255, 255, 255))
            else:
                draw.text((8, 22), label[:6], fill=(255, 255, 255))

            # Tk PhotoImage data= expects base64-encoded PNG/GIF.
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            photo = tk.PhotoImage(data=b64)
            self._taskbar_photo = photo  # keep reference alive
            self.root.iconphoto(True, photo)
        except Exception as exc:
            print(f"[gaming-timer] Could not set taskbar icon: {exc}", flush=True)

    def _set_taskbar_progress_state(self, *, alert: bool, remaining: float, over: float) -> None:
        """Optional Windows taskbar progress cue under the button (green/red)."""
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.root.winfo_id())
            # ITaskbarList3 COM is heavy to set up each tick; use a lightweight approach:
            # SetProgressState via ole32 is complex from pure ctypes. Skip if unavailable.
            # We rely primarily on title + colored icon; this is a best-effort no-op shell.
            _ = (hwnd, alert, remaining, over)
        except Exception:
            pass

    def _refresh_previous_completed_seconds(self) -> None:
        """Fetch sum of completed session durations for today from backend.
        Called at startup and after ending sessions so we have a stable base.
        """
        today = datetime.now().date().isoformat()
        total = 0.0
        reset_at = ""
        try:
            dash = self._json_request("GET", f"{API_BASE_URL}/api/dashboard-data")
            reset_at = str(dash.get("elapsed_reset_at") or "")
        except Exception:
            dash = None
        try:
            data = self._json_request(
                "GET",
                f"{API_BASE_URL}/api/sessions?limit=500",
            )
            for session in data.get("sessions", []):
                started_at = str(session.get("started_at", ""))
                if not started_at.startswith(today):
                    continue
                if reset_at and started_at < reset_at:
                    continue
                dur = session.get("duration_seconds") or 0
                total += float(dur)
        except Exception:
            pass
        self._previous_completed_seconds = total

    def _elapsed_today(self) -> float:
        if self.session:
            current = (datetime.now() - self.session.started_at).total_seconds()
            return self._previous_completed_seconds + current
        return self._previous_completed_seconds

    def _idle_time_text(self) -> str:
        lines: list[str] = []
        if self._has_custom_stop_time():
            lines.append(f"Stop gaming at: {self._format_clock(self.rules.allowed_end)}")

        if not self._is_gaming_day_today():
            elapsed = max(0.0, self._elapsed_today())
            lines.append("Time left: 00:00")
            if elapsed > 0:
                lines.append(f"No-tech play: {self._format_seconds(elapsed)}")
            else:
                lines.append("No-tech day")
        elif self.rules.daily_limit_minutes > 0:
            remaining = max(0, self.rules.daily_limit_minutes * 60 - self._elapsed_today())
            lines.append(f"Time left: {self._format_seconds(remaining)}")

        if not lines:
            return "No daily time limit set"
        return "\n".join(lines)

    def _progress_toward_stop_time(self) -> float:
        try:
            if not self._has_custom_stop_time():
                return 0.0
            now = datetime.now()
            start = self._parse_hhmm(self.rules.allowed_start)
            end = self._parse_hhmm(self.rules.allowed_end)
            start_dt = datetime.combine(now.date(), start)
            end_dt = datetime.combine(now.date(), end)

            if start <= end:
                total = max(1.0, (end_dt - start_dt).total_seconds())
                elapsed = (now - start_dt).total_seconds()
                return max(0.0, min(100.0, (max(0.0, elapsed) / total) * 100))

            # Overnight window (e.g., 8pm -> 2am).
            if now.time() >= start:
                total = max(1.0, (datetime.combine(now.date() + timedelta(days=1), end) - start_dt).total_seconds())
                elapsed = (now - start_dt).total_seconds()
                return max(0.0, min(100.0, (max(0.0, elapsed) / total) * 100))

            if now.time() < end:
                total = max(1.0, (end_dt - datetime.combine(now.date() - timedelta(days=1), start)).total_seconds())
                elapsed = (datetime.combine(now.date(), now.time()) - datetime.combine(now.date() - timedelta(days=1), start)).total_seconds()
                return max(0.0, min(100.0, (max(0.0, elapsed) / total) * 100))
        except Exception:
            pass

        return 0.0

    def _has_custom_stop_time(self) -> bool:
        return bool(self.rules.allowed_end and self.rules.allowed_end != "23:59")

    @staticmethod
    def _format_clock(hhmm: str) -> str:
        try:
            parsed = datetime.strptime(hhmm, "%H:%M")
            return parsed.strftime("%I:%M %p").lstrip("0")
        except Exception:
            return hhmm

    def _seconds_until_allowed_end(self) -> float:
        try:
            now = datetime.now()
            end = self._parse_hhmm(self.rules.allowed_end)
            end_dt = datetime.combine(now.date(), end)
            limit_seconds = max(0.0, float(self.rules.daily_limit_minutes or 0) * 60.0)
            if now >= end_dt:
                return max(900.0, limit_seconds * 0.25)
            return max(60.0, (end_dt - now).total_seconds())
        except Exception:
            return 3600.0

    def _allowed_window_remaining(self) -> float:
        try:
            now = datetime.now()
            start = self._parse_hhmm(self.rules.allowed_start)
            end = self._parse_hhmm(self.rules.allowed_end)
        except Exception:
            return float(self.rules.daily_limit_minutes * 60)

        start_dt = datetime.combine(now.date(), start)
        end_dt = datetime.combine(now.date(), end)

        if start <= end:
            if now < start_dt or now >= end_dt:
                return 0.0
            return (end_dt - now).total_seconds()

        # Window wraps around midnight.
        if now.time() >= start:
            return (datetime.combine(now.date() + timedelta(days=1), end) - now).total_seconds()
        if now.time() < end:
            return (end_dt - now).total_seconds()
        return 0.0

    @staticmethod
    def _parse_hhmm(value: str) -> time:
        hours, minutes = value.split(":", 1)
        return time(hour=int(hours), minute=int(minutes))

    def _attempt_block(self, process_name: str) -> None:
        try:
            for proc in psutil.process_iter(["name"]):
                if (proc.info.get("name") or "").lower() == process_name.lower():
                    proc.kill()
        except Exception as exc:  # pragma: no cover - best-effort enforcement
            print(f"[gaming-timer] Could not block {process_name}: {exc}", flush=True)

    def _end_session(self) -> None:
        if not self.session:
            return
        ended_at = datetime.now()
        duration_seconds = int((ended_at - self.session.started_at).total_seconds())
        if self.session_start_remote_id is not None:
            try:
                self.end_session(self.session_start_remote_id, ended_at, duration_seconds)
            except Exception as exc:  # pragma: no cover - network resilience
                print(f"[gaming-timer] Could not end session remotely: {exc}", flush=True)
        self._previous_completed_seconds += max(0.0, float(duration_seconds))
        self.session = None
        self.session_start_remote_id = None

    def fetch_rules(self) -> Rules:
        payload = self._json_request("GET", f"{API_BASE_URL}/api/rules")
        return Rules.from_api(payload)

    def start_session(self, session: GameSession) -> int | None:
        payload = {
            "device_id": DEVICE_ID,
            "game_name": session.game_name,
            "process_name": session.process_name,
            "started_at": session.started_at.isoformat(),
            "metadata": {"host": DEVICE_ID},
        }
        result = self._json_request("POST", f"{API_BASE_URL}/api/sessions/start", payload)
        return result.get("session_id")

    def end_session(self, session_id: int, ended_at: datetime, duration_seconds: int) -> None:
        payload = {
            "session_id": session_id,
            "ended_at": ended_at.isoformat(),
            "duration_seconds": duration_seconds,
        }
        self._json_request("POST", f"{API_BASE_URL}/api/sessions/end", payload)

    def _quit_requires_passcode(self) -> bool:
        try:
            result = self._json_request("GET", f"{API_BASE_URL}/api/quit-passcode")
            return bool(result.get("enabled"))
        except Exception as exc:
            self.notify("Quit blocked", f"Could not verify quit protection status: {exc}")
            return True

    def _verify_quit_passcode(self, passcode: str) -> bool:
        try:
            result = self._json_request("POST", f"{API_BASE_URL}/api/quit-passcode/verify", {"passcode": passcode})
            return bool(result.get("ok"))
        except Exception as exc:
            self.notify("Quit blocked", f"Could not verify passcode with server: {exc}")
            return False

    def request_quit(self) -> None:
        def _on_ui_thread() -> None:
            if not self._quit_requires_passcode():
                self.quit()
                return

            code = simpledialog.askstring(
                "Parent Passcode",
                "Enter 4-digit parent passcode to quit:",
                show="*",
                parent=self.root,
            )
            if code is None:
                return

            code = code.strip()
            if len(code) != 4 or not code.isdigit():
                self.notify("Quit blocked", "Passcode must be exactly 4 digits.")
                return

            if self._verify_quit_passcode(code):
                self.quit()
            else:
                self.notify("Quit blocked", "Incorrect passcode.")

        self.root.after(0, _on_ui_thread)

    def send_heartbeat(self) -> None:
        now_ts = time_module.time()
        remaining_block = 0
        if self._internet_block_active and self._internet_block_until:
            remaining_block = max(0, int(self._internet_block_until - now_ts))

        payload = {
            "device_id": DEVICE_ID,
            "status": "running",
            "current_game": self.session.game_name if self.session else None,
            "process_name": self.session.process_name if self.session else None,
            "remaining_seconds": None if self.session is None else max(0, int(self._last_time_left_seconds)),
            "internet_block_active": bool(self._internet_block_active),
            "internet_block_remaining_seconds": remaining_block,
            "monitor_only": bool(self.monitor_only),
            "gaming_disabled": bool(self.gaming_disabled),
            "elapsed_today_seconds": self._last_elapsed_today,
            "over_limit_seconds": self._last_over_limit_seconds,
            "time_left_seconds": self._last_time_left_seconds,
            "payload": {"device": DEVICE_ID},
        }
        try:
            self._json_request("POST", f"{API_BASE_URL}/api/heartbeat", payload)
        except Exception:
            pass

    def _json_request(self, method: str, url: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = None
        headers = {"Content-Type": "application/json"}
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
        request = Request(url, data=body, headers=headers, method=method)
        with urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    def _send_parent_alert(self, alert_type: str, title: str, message: str, event_key: str | None = None) -> None:
        normalized_key = (event_key or "").strip() or None
        if normalized_key and normalized_key in self._sent_parent_alert_keys:
            return

        payload = {
            "device_id": DEVICE_ID,
            "alert_type": str(alert_type or "").strip(),
            "title": str(title or "").strip(),
            "message": str(message or "").strip(),
            "event_key": normalized_key,
        }

        try:
            self._json_request("POST", f"{API_BASE_URL}/api/parent-alert", payload)
            if normalized_key:
                self._sent_parent_alert_keys.add(normalized_key)
        except Exception as exc:
            print(f"[gaming-timer] Could not send parent alert: {exc}", flush=True)

    def _position_overlay_initial(self) -> None:
        """Place the overlay once at startup. After that, respect user drag position."""
        if self._overlay_initial_position_set:
            return
        self.root.update_idletasks()
        width, height = self._scaled_overlay_width(), self._scaled_overlay_height()
        self.root.geometry(f"{width}x{height}+100+100")
        self._overlay_initial_position_set = True

    def _nudge_overlay_scale(self, delta: float) -> None:
        self._apply_overlay_scale(self._overlay_scale + delta, persist=True)

    def _sync_overlay_scale_from_backend(self) -> None:
        """Fetch saved scale from backend and apply if changed."""
        try:
            data = self._json_request("GET", f"{API_BASE_URL}/api/overlay-scale")
            scale = _clamp_overlay_scale(data.get("scale", OVERLAY_SCALE_DEFAULT))
        except Exception:
            if not self._overlay_scale_loaded:
                self._overlay_scale_loaded = True
            return
        self._overlay_scale_loaded = True
        if abs(scale - self._overlay_scale) < 0.009:
            return
        if threading.current_thread() is threading.main_thread():
            self._apply_overlay_scale(scale, persist=False)
        else:
            self._run_on_ui_thread(lambda s=scale: self._apply_overlay_scale(s, persist=False))

    def _sync_low_resource_mode_from_backend(self) -> None:
        """Pick up Low Resource Mode from backend (phone dashboard toggle)."""
        try:
            data = self._json_request("GET", f"{API_BASE_URL}/api/low-resource-mode")
            enabled = bool(data.get("enabled", False))
        except Exception:
            return
        if enabled == self.low_resource_mode:
            return
        self.low_resource_mode = enabled
        print(
            f"[gaming-timer] Low Resource Mode {'enabled' if enabled else 'disabled'} (from backend)",
            flush=True,
        )
        self._run_on_ui_thread(self._refresh_low_resource_badge)

    def _refresh_low_resource_badge(self) -> None:
        """Show or hide the yellow LOW RESOURCE MODE banner on the overlay."""
        badge = getattr(self, "_low_resource_badge", None)
        if badge is None:
            return
        try:
            if getattr(self, "low_resource_mode", False):
                if not badge.winfo_ismapped():
                    badge.pack(anchor="w", fill="x", pady=(0, self._sc(8)))
                badge.configure(text="LOW RESOURCE MODE — slower scans for smoother gaming")
            else:
                if badge.winfo_ismapped():
                    badge.pack_forget()
        except Exception:
            pass

    def _persist_overlay_scale(self, scale: float) -> None:
        try:
            self._json_request(
                "PUT",
                f"{API_BASE_URL}/api/overlay-scale",
                {"scale": scale},
            )
        except Exception as exc:
            print(f"[gaming-timer] Could not save overlay scale: {exc}", flush=True)

    def _apply_overlay_scale(self, scale: float, *, persist: bool = False) -> None:
        new_scale = _clamp_overlay_scale(scale)
        if abs(new_scale - self._overlay_scale) < 0.009 and self._ui_container is not None:
            if persist:
                threading.Thread(target=self._persist_overlay_scale, args=(new_scale,), daemon=True).start()
            return

        try:
            x = int(self.root.winfo_x())
            y = int(self.root.winfo_y())
        except Exception:
            x, y = 100, 100

        self._overlay_scale = new_scale
        for child in list(self.root.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self._calendar_cells = []
        self.day_kind_label = None
        self._low_resource_badge = None
        self._calendar_month_label = None
        self._last_calendar_key = None
        self._last_progress_signature = None
        self._build_ui()
        self.root.update_idletasks()
        width, height = self._scaled_overlay_width(), self._scaled_overlay_height()
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self._overlay_initial_position_set = True
        print(f"[gaming-timer] Overlay scale set to {new_scale:.2f}", flush=True)
        if persist:
            threading.Thread(target=self._persist_overlay_scale, args=(new_scale,), daemon=True).start()

    def _ensure_window_on_screen(self) -> None:
        self.root.update_idletasks()
        width = max(200, int(self.root.winfo_width() or 0))
        height = max(120, int(self.root.winfo_height() or 0))
        x = int(self.root.winfo_x())
        y = int(self.root.winfo_y())

        if get_monitors:
            try:
                monitors = get_monitors()
                for mon in monitors:
                    intersects = (
                        x + width > mon.x
                        and x < mon.x + mon.width
                        and y + height > mon.y
                        and y < mon.y + mon.height
                    )
                    if intersects:
                        return
            except Exception:
                pass

        # Off-screen or monitor list unavailable -> nudge to a known visible location.
        self.root.geometry(f"{width}x{height}+100+100")

    def _set_overlay_visible(self, visible: bool) -> None:
        """Show/hide the timer window. Normal chrome: no always-on-top, free minimize."""
        if visible:
            try:
                self.root.deiconify()
                self.root.state("normal")
            except Exception:
                pass
            try:
                self.root.attributes("-alpha", 1.0)
            except Exception:
                pass
            try:
                self.root.attributes("-topmost", False)
            except Exception:
                pass
            self._overlay_withdrawn = False
        else:
            # Hide to tray (not destroy); keep process running.
            try:
                self.root.withdraw()
            except Exception:
                pass
            self._overlay_withdrawn = True

    def _show_window_impl(self, *, force: bool = False) -> None:
        if not self.running:
            return
        self._user_hidden = False
        if not force and not self._overlay_is_hidden() and self._is_on_any_monitor():
            return
        recovering = force or self._overlay_is_hidden() or self._overlay_withdrawn or not self._is_on_any_monitor()
        self._set_overlay_visible(True)
        if not self._is_on_any_monitor():
            self._ensure_window_on_screen()
        self.root.update_idletasks()
        if recovering and self.session is None:
            try:
                self.root.lift()
            except Exception:
                pass
            print(f"[gaming-timer] Window shown (geometry: {self.root.geometry()})", flush=True)

    def show_window(self, *, force: bool = False) -> None:
        self._run_on_ui_thread(lambda: self._show_window_impl(force=force))

    def hide_window(self) -> None:
        """Minimize/hide the timer display only — tracking, alarms, and backend stay active.

        Used by the in-window "−" button, the Windows title-bar minimize, and the close (X)
        button. Time remaining remains visible on the taskbar button title/icon.
        """
        self._user_hidden = False  # minimized, not fully withdrawn; still "present" on taskbar

        def _minimize() -> None:
            try:
                self.root.iconify()
            except Exception:
                try:
                    self.root.withdraw()
                    self._overlay_withdrawn = True
                except Exception:
                    pass

        if threading.current_thread() is threading.main_thread():
            _minimize()
        else:
            self._run_on_ui_thread(_minimize)

    def hide_to_tray(self) -> None:
        """Fully withdraw the window (tray-only); used by tray menu Hide."""
        if not self.tray_available:
            self.notify(APP_NAME, "Tray icon is still starting. Please try Hide again in a moment.")
            return
        self._user_hidden = True
        self._run_on_ui_thread(lambda: self._set_overlay_visible(False))
        self.notify(APP_NAME, "Timer hidden. Use the system tray icon to show it again.")

    def notify(self, title: str, message: str) -> None:
        print(f"[gaming-timer] {title}: {message}", flush=True)
        if Notification is not None:
            try:
                toast = Notification(app_id=APP_NAME, title=title, msg=message, duration="short")
                if audio is not None:
                    toast.set_audio(audio.Default, loop=False)
                toast.show()
                return
            except Exception:
                pass
        if sys.platform == "win32":
            try:
                ctypes.windll.user32.MessageBoxW(0, message, title, 0x40 | 0x1000)
            except Exception:
                pass

    def _tray_loop(self) -> None:
        if pystray is None or Image is None or ImageDraw is None:
            return
        try:
            image = Image.new("RGB", (64, 64), color="#111827")
            draw = ImageDraw.Draw(image)
            # Original retro controller-style icon; not a copyrighted character.
            draw.rounded_rectangle((6, 18, 58, 46), radius=14, fill="#7c3aed")
            draw.ellipse((12, 22, 24, 34), fill="#e5e7eb")
            draw.ellipse((40, 22, 52, 34), fill="#e5e7eb")
            draw.rectangle((26, 25, 38, 31), fill="#e5e7eb")
            draw.rectangle((30, 21, 34, 35), fill="#e5e7eb")
            draw.rectangle((18, 28, 22, 32), fill="#111827")
            draw.rectangle((42, 28, 46, 32), fill="#111827")
            draw.rectangle((29, 27, 35, 29), fill="#111827")

            menu = pystray.Menu(
                pystray.MenuItem("Show timer", lambda icon, item: self.show_window(force=True)),
                pystray.MenuItem("Minimize", lambda icon, item: self.hide_window()),
                pystray.MenuItem("Hide to tray", lambda icon, item: self.hide_to_tray()),
                pystray.MenuItem("Quit", lambda icon, item: self.request_quit()),
            )
            icon = pystray.Icon(APP_NAME, image, APP_NAME, menu)
            self._tray_icon = icon
            self.tray_available = True
            icon.run()
            self.tray_available = False
            if self._tray_icon is icon:
                self._tray_icon = None
        except Exception as exc:  # pragma: no cover - optional feature
            print(f"[gaming-timer] Tray icon unavailable: {exc}", flush=True)
            self.show_window()
            self.notify("Tray icon unavailable", "Could not create system tray icon. The overlay window will stay visible. Run from a console (not .cmd) after `pip install -r requirements.txt` in the venv to see the error details.")
            self.show_window()
            self.notify("Tray icon unavailable", "Could not create system tray icon (common when running from source without full deps). The overlay will stay visible. Install requirements and run from a console to see the exact error.")

    @staticmethod
    def _format_minutes_phrase(minutes: int) -> str:
        total_minutes = max(1, int(minutes))
        if total_minutes == 1:
            return "1 minute"
        return f"{total_minutes} minutes"

    def _format_seconds(self, seconds: float) -> str:
        total = max(0, int(seconds))
        hours, remainder = divmod(total, 3600)
        minutes, secs = divmod(remainder, 60)
        if hours:
            return f"{hours:02d}:{minutes:02d}:{secs:02d}"
        return f"{minutes:02d}:{secs:02d}"

    def quit(self) -> None:
        self.running = False
        _mark_parent_stopped()
        self._stop_siren_sound()
        self._end_session()
        try:
            if self._tray_icon is not None:
                self._tray_icon.stop()
        except Exception:
            pass
        self._tray_icon = None
        _release_singleton_lock()
        try:
            if _ALIVE_PATH.exists():
                _ALIVE_PATH.unlink(missing_ok=True)
        except Exception:
            pass

        def _destroy() -> None:
            try:
                self.root.destroy()
            except Exception:
                pass

        self.root.after(100, _destroy)

    def run(self) -> None:
        self.root.after(200, lambda: self._show_window_impl(force=True))
        try:
            self.root.mainloop()
        finally:
            self.running = False
            try:
                if self._tray_icon is not None:
                    self._tray_icon.stop()
            except Exception:
                pass
            self._tray_icon = None


def main() -> None:
    # Launching the exe (shortcut, phone restart, logon) is an intentional start.
    _clear_parent_stopped()
    if not _ensure_single_agent_instance():
        print("[gaming-timer] Another desktop agent is already running; exiting.", flush=True)
        return
    _set_process_priority_below_normal()
    app = DesktopAgentApp()
    try:
        app.run()
    except KeyboardInterrupt:
        app.quit()
    except Exception as exc:
        print(f"[gaming-timer] Fatal error: {exc}", flush=True)
        try:
            app.quit()
        except Exception:
            _release_singleton_lock()


if __name__ == "__main__":
    main()
