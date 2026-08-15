"""Process-wide shutdown flag shared by bin/loop and library spawn loops.

Set on SIGTERM/SIGINT by bin/loop. Spawn loops (dispatcher.run,
_periodic_brain_sweep) check it between brain ticks so a 30-180s
TimeoutStopSec is enough to quiesce — without this the for-loops keep
firing 143s+ director ticks back-to-back through the timeout window
and get SIGKILL'd mid-tick (root cause of 2026-05-06 17:19 crash).
"""
import threading

_stop = threading.Event()


def is_shutting_down() -> bool:
    return _stop.is_set()


def signal_shutdown() -> None:
    _stop.set()


def reset() -> None:
    _stop.clear()
