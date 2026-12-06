# Kid's Gaming Timer

Parent-controlled gaming time tracker for a Windows child PC, with a phone dashboard for rules and remote actions.

**Install location (child PC):**  
`%LocalAppData%\GamingTimerDesktopAgent\`

**Built package:**  
`dist\desktop-agent-bundle\`

---

## Privacy

The hostnames, device names and names in this public copy are placeholders on purpose, to protect a child's privacy; set your own values in config/secrets.

Copy `gaming-timer.local.json.example` to gitignored `gaming-timer.local.json`, and `desktop_agent.env.example` to gitignored `desktop_agent.env`. In GitHub Actions, set the secret `CHILD_UPDATE_URL`. Example Funnel URL: `https://your-child-pc.your-tailnet.ts.net`.

Before exposing the update endpoint (`POST /api/control/apply-update`) via Tailscale Funnel, add authentication. Funnel publishes that URL on the internet, and anyone who can reach it can install a new build on the child PC. This project does not implement that check.

---

## Deploy an update (manual)

GitHub Actions does **not** push to the child PC on every commit. Deploys run only when you start the workflow yourself.

1. The child PC must already have the Tailscale receiver update (USB once).
2. The child PC is on, and Tailscale Funnel is up.
3. Secret: repo **Settings → Secrets and variables → Actions → `CHILD_UPDATE_URL`** = your own Funnel URL, for example `https://your-child-pc.your-tailnet.ts.net`.
4. **Actions → Build and push to the child PC → Run workflow**.

From the parent PC, double-click `Push-GamingTimerUpdate.cmd` instead. It reads `-TargetUrl`, the `CHILD_UPDATE_URL` environment variable, or `gaming-timer.local.json`. It will not guess a hostname.

---

## What it does

| Piece | Role |
|--------|------|
| **Desktop agent** (`GamingTimerDesktopAgent.exe`) | Detects games, tracks time, shows timer UI, alarms, enforces parent controls |
| **Backend** (`GamingTimerBackend.exe`) | Local FastAPI + SQLite API and phone HTML dashboard on `127.0.0.1:8000` |
| **Watchdog** | Scheduled task that restarts agent/backend after sleep or crashes |
| **Phone dashboard** | Rules, status, restarts, alarms, Low Resource Mode, overlay size (via Tailscale Funnel) |

Communication model: phones talk to the **child PC** (Funnel → local backend). The parent PC does not need to host the server.

**Timer dies after a few minutes / won’t stay active?** See [WATCHDOG-AND-STABILITY.md](WATCHDOG-AND-STABILITY.md) (root causes, diagnosis, child vs parent PC, enable/disable watchdog).

---

## Project layout (source)

```
desktop_agent/main.py     # Overlay, detection, enforcement, tray
backend/main.py           # API + dashboard HTML + SQLite
scripts/
  build_desktop_agent_bundle.ps1
  Update-GamingTimer.ps1 / .cmd
  backend_entrypoint.py
  setup_watchdog.ps1, setup_agent_autostart.ps1
  start_*.ps1, gaming_timer_watchdog.ps1
installer/GamingTimerDesktopAgent.iss
desktop_agent.env.example # copy to desktop_agent.env (gitignored)
gaming-timer.local.json.example  # copy to gaming-timer.local.json (gitignored)
```

---

## Build (parent PC)

```bat
Build-Desktop-Agent-Bundle.cmd
```

Or:

```powershell
.\scripts\build_desktop_agent_bundle.ps1
```

Output: `dist\desktop-agent-bundle\` (exes, install/update scripts, alarms, docs).

---

## First install (child PC)

1. Copy the whole `desktop-agent-bundle` folder to the child PC.
2. Run **`Install-GamingTimer-Agent.cmd`**.
3. Complete Tailscale/Funnel prompts on first install.
4. Use the printed phone URL (or `Open-Phone-Dashboard.url`) on iPhones → Safari → Add to Home Screen.

Install **never deletes** an existing install folder. It preserves `backend-data\`, `desktop_agent.env`, and the phone URL if already present.

---

## Later upgrades (critical)

### Correct way

1. Build a new bundle on the parent PC.
2. Copy the **entire** `desktop-agent-bundle` folder to a **flash drive or Desktop** on the child PC.
3. Run **`Update-GamingTimer.cmd`** from that copy (not from the install folder).

Flash drive updates are fully supported and recommended.

### What Update does

- Stops agent/backend
- Copies **program files only** into `%LocalAppData%\GamingTimerDesktopAgent`
- **Never deletes** the install folder root
- Backs up `backend-data\` → `backend-data.backup-*` (keeps last 3)
- Preserves: `backend-data\`, `desktop_agent.env`, `Open-Phone-Dashboard.url`, logs
- Re-enables watchdog/autostart and restarts backend + overlay
- Logs to `logs\update.log`

### What Update refuses

- Running from inside the already-installed folder
- Running when the update package lives under the install tree
- Overwriting protected user data files
- Any recursive delete of the install directory

### Do **not** use for upgrades

| File | Purpose |
|------|---------|
| **`DANGER-Uninstall-GamingTimer-Agent.cmd`** | Full remove only — requires typing `YES`, backs up DB first |
| **`Uninstall-GamingTimer-Agent.cmd`** | Shim that redirects to the DANGER script |

**Incident note (2026-08):** A prior outage wiped the install folder. Investigation found **Update does not wipe the folder**. The only scripted full wipe was the old silent uninstall (`rmdir /S /Q`). Uninstall is now confirmation-gated and renames to make mistakes harder.

---

## Protected data (always preserve on update)

| Path | Contents |
|------|----------|
| `backend-data\` | SQLite rules, sessions, settings, heartbeats |
| `desktop_agent.env` | Local API base URL / device id |
| `Open-Phone-Dashboard.url` | Phone dashboard URL |
| `logs\` | Agent/backend/update logs |
| `backend-data.backup-*` | Automatic DB backups from Update |

Uninstall (if ever used) copies `backend-data` to:

`%LocalAppData%\GamingTimerDesktopAgent-DataBackup\`

before removing program files.

---

## Performance (resource use)

The agent used to poll aggressively while gaming. Current defaults are gentler (minute-level accuracy is enough for daily limits).

| Mode | Tick interval (approx.) | Notes |
|------|-------------------------|--------|
| Active (playing) | ~10s | Full process scan most ticks skipped while PID known |
| Idle | ~20s | Lighter detection |
| **Low Resource Mode** | ~20s active / ~45s idle | Phone dashboard toggle |

Also:

- Process priority **Below Normal** for agent and backend
- UI queue ~250ms (was 50ms)
- Control poll ~8s (was 2s)
- While a session PID is alive: most ticks only check that PID (cheap)
- Calendar/progress redraw only when values change

### Low Resource Mode

- Toggle: phone dashboard → **Performance** card
- Desktop overlay shows a yellow banner: **LOW RESOURCE MODE — slower scans for smoother gaming**
- API: `GET/PUT /api/low-resource-mode`

---

## Desktop window / taskbar

- Normal Windows window (not always-on-top; not borderless-only)
- **Minimize (`−`)** in-window and in the title bar: hides display only; agent keeps running
- Close (X) also minimizes (quit still requires parent passcode via tray)
- Taskbar title shows remaining time / overtime / no-tech
- Taskbar icon colored **blue** (time left) or **red** (overtime or no-tech day)
- Small / Medium / Large overlay presets still controlled from the phone
- Free resize still supported

---

## Phone dashboard features (high level)

- Daily limit, allowed hours, warnings, alarm sound/loudness/interval
- Gaming days vs no-tech days
- Live time left / over / elapsed
- Shutdown games, internet off/on, monitor-only, disable gaming
- Restart backend / desktop app / watchdog
- Test/stop alarm, manual time add, overlay size
- Quit passcode protection
- Low Resource Mode

Dashboard HTML is served by the backend (`backend/main.py`).

---

## Development notes

- Python 3.13 venv: `.venv`
- Requirements: `requirements.txt` (FastAPI, uvicorn, psutil, pystray, Pillow, etc.)
- Dev agent: `python -m desktop_agent.main` (after env + backend up)
- Dev backend: `uvicorn backend.main:app --host 127.0.0.1 --port 8000`
- Env file: copy `desktop_agent.env.example` to `desktop_agent.env` (`GAMING_TIMER_API_BASE_URL`, `GAMING_TIMER_DEVICE_ID`, optional poll overrides)

Optional env overrides (desktop agent):

- `GAMING_TIMER_POLL_SECONDS` / `GAMING_TIMER_POLL_IDLE_SECONDS`
- `GAMING_TIMER_CONTROL_POLL_SECONDS`
- `GAMING_TIMER_UI_QUEUE_MS`
- Low-resource variants: `GAMING_TIMER_LR_*`

---

## Safety checklist for parents

1. **Upgrades:** flash drive (or Desktop copy) → `Update-GamingTimer.cmd` only.  
2. **Never** run Uninstall to “refresh” the app.  
3. After update, phone dashboard should still load; rules should match previous settings.  
4. If something fails mid-update, install folder and `backend-data` should still exist; check `logs\update.log`.  
5. Full wipe of the install folder is not expected from Update — investigate Uninstall or manual folder delete if it happens again.

---

## Changelog (recent work, 2026-07 / 2026-08)

- Resource reductions: slower polling, PID-sticky tracking while gaming, Below Normal priority  
- Overlay: minimizable normal window, taskbar time + blue/red icon, Low Resource badge  
- Phone: Low Resource Mode toggle  
- **Safe Update** rewrite: no install-folder delete, DB backup, integrity checks, logging  
- **Uninstall** hardened: `DANGER-…` name, type YES, backup DB first  
- Install/Inno: never clobber env/phone URL when already present  

---

## Bundle entry points (child)

| Script | Use when |
|--------|----------|
| `Install-GamingTimer-Agent.cmd` | First install (or reinstall without wiping data) |
| `Update-GamingTimer.cmd` | Every upgrade (from USB/Desktop copy of new bundle) |
| `Run-GamingTimer-Agent.cmd` / `Run-GamingTimer-Backend.cmd` | Manual start |
| `Enable-*/Disable-*` | Autostart / watchdog helpers |
| `Setup-Tailscale-Funnel.cmd` | Phone public URL (usually first install only) |
| `DANGER-Uninstall-GamingTimer-Agent.cmd` | Permanent removal only |

---

*Last updated: 2026-08-07*
