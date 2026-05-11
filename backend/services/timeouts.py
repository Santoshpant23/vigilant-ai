"""
Vigilant-AI — Deadline Wrappers for Sync External Calls
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Both the Gemini SDK and Actian Cortex SDK are synchronous. If their underlying
sockets hang, a request waiting on them will hang too — which is bad for any
real deployment.

This module provides a tiny helper that runs a callable in a worker thread and
raises TimeoutError if it doesn't complete within `seconds`.

NOTE: the worker thread itself is not cancelled when the deadline fires; we
just stop waiting. The downstream connection will eventually time out at the
TCP layer. This is intentional — Python can't safely kill a running thread.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import Any, Callable, TypeVar

# Re-export so callers can `except TimeoutError`. We use the stdlib name.
__all__ = ["with_deadline", "DeadlineExceeded"]


class DeadlineExceeded(TimeoutError):
    """Raised when a wrapped call exceeds its deadline. Subclasses TimeoutError
    so generic 'except TimeoutError' catches us too."""


# A single shared executor — bounded so a runaway caller can't spawn 10k threads.
_EXECUTOR = ThreadPoolExecutor(max_workers=16, thread_name_prefix="vigilant-deadline")


T = TypeVar("T")


def with_deadline(seconds: float, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run fn(*args, **kwargs) but raise DeadlineExceeded if it takes longer than
    `seconds` seconds."""
    future = _EXECUTOR.submit(fn, *args, **kwargs)
    try:
        return future.result(timeout=seconds)
    except FuturesTimeoutError as exc:
        raise DeadlineExceeded(
            f"call to {getattr(fn, '__name__', 'fn')} exceeded {seconds}s deadline"
        ) from exc
