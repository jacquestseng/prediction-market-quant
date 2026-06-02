"""5-minute paper-mode smoke run of src.live.runner.

Per CLAUDE.md T9 DoD: clean run, heartbeat every 60s, no exceptions,
fills log appended to.
"""
from __future__ import annotations

import asyncio
import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.config import reset_settings_cache
from src.live.runner import Runner


async def main(max_seconds: int = 300) -> None:
    reset_settings_cache()
    runner = Runner()
    try:
        await asyncio.wait_for(runner.run(), timeout=max_seconds)
    except asyncio.TimeoutError:
        print(f"[smoke] reached {max_seconds}s — clean exit")
    except Exception:
        import traceback
        traceback.print_exc()
        raise
    finally:
        await runner._shutdown()


if __name__ == "__main__":
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    asyncio.run(main(secs))
