"""Process-level helpers for running under Docker or a service manager."""
from __future__ import annotations

import signal
import threading


def install_sigterm_handler():
    """Treat SIGTERM (docker stop, DSM restart) like Ctrl+C: the game stops cleanly where it is.

    State is safe anyway (every action is one transaction and an unfinished round resumes in place),
    this just makes the exit tidy and prints the usual "stopped, resume with --resume" message.
    Returns the previous handler, or None when not in the main thread (nothing is installed there)."""
    if threading.current_thread() is not threading.main_thread():
        return None

    def handler(signum, frame):
        raise KeyboardInterrupt

    return signal.signal(signal.SIGTERM, handler)
