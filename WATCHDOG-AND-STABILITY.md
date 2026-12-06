# Watchdog, persistence, and “timer won’t stay active”

Notes from the **2026-08** outage investigation so we don’t re-learn this later.

**Child PC:** keep the watchdog **on** — that is what restarts the timer after sleep, crash, or reboot.

**Parent / dev PC:** watchdog is **not needed** if you only install to test. Use `Disable-Watchdog.cmd` or remove the scheduled tasks (see below).

---

## Pieces that must stay up (child PC)

| Piece | Role |
|--------|------|
| **Desktop agent** (`GamingTimerDesktopAgent.exe`) | Overlay, game detection, alarms, enforcement |
| **Backend** (`GamingTimerBackend.exe`) | Local API + phone dashboard on `127.0.0.1:8000` |
| **Watchdog** (scheduled task every 1 minute) | Restarts agent/backend if they die |
| **Logon tasks** (optional but recommended) | Start agent/backend after login |

Install folder:

```text
%LocalAppData%\GamingTimerDesktopAgent\
```

Built package (copy this whole folder for install/update):

```text
dist\desktop-agent-bundle\
```

---

## Symptom we hit

- Timer appeared after phone restart (backend / desktop app / watchdog).
- After a few minutes it vanished and stayed gone until another phone restart.
- Parent could restart from the phone, but nothing kept it alive on its own.

---

## Root causes (fixed in source + rebuild)

### 1. Watchdog never recognized a running agent (primary)

`gaming_timer_watchdog.ps1` matched process name `GamingTimerDesktopAgent`, but **WMI/CIM reports** `GamingTimerDesktopAgent.exe`.

Effect:

1. Every minute: “Agent not running; starting.”
2. New instance starts and **kills the previous one** (singleton).
3. Looks like the timer works briefly, then dies.

Historical log on a test install had **thousands** of “Agent not running; starting” lines.

**Fix:** match names with or without `.exe`. Also treat a process started in the last ~2 minutes as “already up” so concurrent watchdog runs don’t spawn a storm.

### 2. Watchdog launcher missing / disabled

Scheduled task runs:

```text
wscript.exe //B …\run_watchdog_hidden.vbs
```

If that VBS is renamed (e.g. `run_watchdog_hidden.vbs.disabled`) or deleted, the task fails every minute (**Last Result: 1**) and never restarts anything.

**Fix:** `setup_watchdog.ps1` always rewrites the VBS and removes common `.disabled` / `.bak` leftovers.

### 3. Laptop power settings blocked the task

`schtasks` defaults often include:

- **No Start On Batteries**
- **Stop On Battery Mode**

On a laptop off AC power, the watchdog never runs.

**Fix:** after creating tasks, clear those flags (`DisallowStartIfOnBatteries` / `StopIfGoingOnBatteries` = false, `StartWhenAvailable` = true).

### 4. Broken / stale backend exe

An old installed `GamingTimerBackend.exe` crashed immediately with:

```text
ModuleNotFoundError: No module named 'backend'
```

Phone controls only work when a **working** backend is listening. Always update with a full rebuilt bundle, not random old exes.

### 5. Agent tick / restart-action edge cases

- If the UI tick threw once and didn’t reschedule, the `.alive` file went stale and the watchdog could kill the process.
- A leftover pending `restart_desktop_app` remote action could make a new agent **quit on first control poll** (~8s).

**Fixes:**

- Background thread keeps the alive file fresh; tick always re-arms itself.
- Backend completes/expires restart actions so the agent doesn’t self-quit in a loop.
- Watchdog stale threshold is more generous and checks for a live overlay window before killing.

---

## Health signals (how the watchdog decides)

| Signal | Location | Meaning |
|--------|----------|---------|
| Process present | `GamingTimerDesktopAgent.exe` (or python `-m desktop_agent.main`) | Agent process exists |
| Alive file | `%TEMP%\gaming_timer_desktop_agent.alive` | Agent main loop / heartbeat thread is running |
| Lock file | `%TEMP%\gaming_timer_desktop_agent.lock` | Singleton holder PID |
| Backend HTTP | `http://127.0.0.1:8000/` | API up |
| Watchdog log | `%LocalAppData%\GamingTimerDesktopAgent\logs\watchdog.log` | Starts / kills / failures |

Healthy pattern: agent starts once; later watchdog runs do **not** spam “Agent not running; starting.”

Unhealthy pattern: “Agent not running; starting.” every minute for hours.

---

## Update the child PC (correct path)

1. On parent PC: build  
   `Build-Desktop-Agent-Bundle.cmd`  
   → output `dist\desktop-agent-bundle\`
2. Copy the **entire** bundle folder to a USB stick or the child Desktop.
3. On child PC: run **`Update-GamingTimer.cmd`** from that copy  
   (**not** from inside the already-installed folder).
4. Optional: phone dashboard → **Restart watchdog** once.
5. Confirm the overlay stays up for 10–15+ minutes without touching the phone.

Update preserves:

- `backend-data\` (rules, sessions, settings)
- `desktop_agent.env`
- `Open-Phone-Dashboard.url`
- logs

---

## Enable / disable watchdog

From the install folder or a bundle:

| Action | Command |
|--------|---------|
| Enable / repair watchdog + logon tasks | `Enable-Watchdog.cmd` |
| Remove persistence tasks | `Disable-Watchdog.cmd` |

Or PowerShell:

```powershell
$install = Join-Path $env:LOCALAPPDATA 'GamingTimerDesktopAgent'

# Enable
powershell -NoProfile -ExecutionPolicy Bypass -File "$install\setup_watchdog.ps1" -InstallDir $install

# Disable / remove tasks
powershell -NoProfile -ExecutionPolicy Bypass -File "$install\setup_watchdog.ps1" -InstallDir $install -Remove
```

### Parent PC only (no watchdog wanted)

After testing, remove tasks so this machine doesn’t keep restarting a kid-timer:

```powershell
foreach ($tn in @(
  'Gaming Timer Watchdog',
  'Gaming Timer Agent',
  'GamingTimer Backend AutoStart'
)) {
  schtasks /Delete /TN $tn /F 2>$null
}
Get-Process GamingTimerDesktopAgent, GamingTimerBackend -ErrorAction SilentlyContinue |
  Stop-Process -Force -ErrorAction SilentlyContinue
```

(Done on the parent's laptop 2026-08 after the investigation; child PC should keep tasks.)

---

## Phone dashboard restarts

| Button | Intended effect |
|--------|-----------------|
| Restart desktop app | Kill agent instances; start one clean copy (backend-owned; agent must not re-quit on the same action) |
| Restart backend | Detached kill + relaunch of backend |
| Restart watchdog | Re-enable scheduled task and run it; may re-run `setup_watchdog.ps1` if missing |

If the phone can’t load the dashboard, the backend is down (or Funnel/Tailscale is down) — fix the child PC stack first.

---

## Quick diagnosis on the child PC

```powershell
$install = Join-Path $env:LOCALAPPDATA 'GamingTimerDesktopAgent'

# Processes
Get-Process GamingTimerDesktopAgent, GamingTimerBackend -ErrorAction SilentlyContinue

# Backend responding?
try { (Invoke-WebRequest http://127.0.0.1:8000/ -UseBasicParsing -TimeoutSec 3).StatusCode }
catch { "backend not reachable: $_" }

# Alive / lock
Get-Item $env:TEMP\gaming_timer_desktop_agent.alive, $env:TEMP\gaming_timer_desktop_agent.lock -ErrorAction SilentlyContinue |
  Select-Object Name, LastWriteTime

# Watchdog task
schtasks /Query /TN "Gaming Timer Watchdog" /V /FO LIST |
  Select-String 'Status|Last Result|Task To Run|Power Management|Scheduled Task State'

# Recent watchdog log
Get-Content "$install\logs\watchdog.log" -Tail 30 -ErrorAction SilentlyContinue

# VBS must exist (not only .disabled)
Get-ChildItem $install -Filter '*watchdog*'
Get-ChildItem $install -Filter '*vbs*'
```

| Check | Good | Bad |
|-------|------|-----|
| Agent process | 1 (sometimes 2 briefly with PyInstaller onefile) | 0, or many new PIDs every minute |
| Backend HTTP | 200 | timeout / connection refused |
| Alive file | Age under ~1–2 minutes | Missing for a long time while process exists |
| Task Last Result | 0 | 1 (often missing VBS) |
| Power Management | Empty / allows battery | “No Start On Batteries” |
| Watchdog log | Quiet after first start | “Agent not running” every minute |

Agent runtime errors (if tick fails):

```text
%LocalAppData%\GamingTimerDesktopAgent\logs\desktop_agent_runtime.log
```

---

## Source files to keep in sync

| File | Purpose |
|------|---------|
| `scripts/gaming_timer_watchdog.ps1` | Health check + start agent/backend |
| `scripts/setup_watchdog.ps1` | Install/remove tasks, restore VBS, battery flags |
| `scripts/run_watchdog_hidden.vbs` | Hidden launch of the PS1 |
| `scripts/start_desktop_agent.ps1` / `start_backend.ps1` | Launch helpers |
| `desktop_agent/main.py` | Alive file, singleton, control actions |
| `backend/main.py` | Phone API, restart endpoints, remote action expiry |

Bundle build copies these into `dist\desktop-agent-bundle\`.

---

## Do not

- Run **Update** from inside the already-installed folder.
- Use **DANGER-Uninstall** for upgrades (wipes program files after confirmation).
- Rely on a half-copied update (always copy the whole `desktop-agent-bundle` folder).
- Leave a test install on the parent PC with watchdog enabled unless you want it always running there.

---

## Related

- General install/update flow: [README.md](README.md)
- Bundle output: `dist\desktop-agent-bundle\`
- Child install path: `%LocalAppData%\GamingTimerDesktopAgent\`
