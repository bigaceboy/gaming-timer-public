from __future__ import annotations

import os
import sys

import uvicorn


def _set_process_priority_below_normal() -> None:
    """Lower backend priority so games keep more CPU while the timer runs."""
    if sys.platform != "win32":
        return
    try:
        import psutil

        proc = psutil.Process(os.getpid())
        # BELOW_NORMAL_PRIORITY_CLASS on Windows
        below_normal = getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", None)
        if below_normal is not None:
            proc.nice(below_normal)
        else:
            proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if hasattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS") else 10)
    except Exception:
        try:
            import psutil

            # Fall back to portable nice increment if class constants unavailable.
            proc = psutil.Process(os.getpid())
            current = proc.nice()
            if isinstance(current, int) and current < 10:
                proc.nice(10)
        except Exception:
            pass


def main() -> None:
    _set_process_priority_below_normal()
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()