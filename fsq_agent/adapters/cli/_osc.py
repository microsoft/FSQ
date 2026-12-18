# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""OSC 7501 terminal status notifications for orchestrators such as Herdr."""

from __future__ import annotations

import contextlib
import sys
from typing import Literal, TextIO

OscStatus = Literal["idle", "working", "blocked", "done", "error"]
OscBlockedKind = Literal["permission", "question", "auth"]

_VALID_STATUSES: frozenset[str] = frozenset({"idle", "working", "blocked", "done", "error"})
_VALID_KINDS: frozenset[str] = frozenset({"permission", "question", "auth"})


def format_osc_7501(
    status: OscStatus,
    *,
    kind: OscBlockedKind | None = None,
) -> str:
    """Return the raw OSC 7501 escape sequence for *status*."""
    if status not in _VALID_STATUSES:
        raise ValueError(f"Unsupported OSC 7501 status: {status!r}")
    payload = f"state={status}"
    if status == "blocked" and kind is not None:
        if kind not in _VALID_KINDS:
            raise ValueError(f"Unsupported OSC 7501 blocked kind: {kind!r}")
        payload = f"{payload}:kind={kind}"
    return f"\x1b]7501;{payload}\x07"


def emit_osc_7501(
    status: OscStatus,
    *,
    kind: OscBlockedKind | None = None,
    stream: TextIO | None = None,
    enabled: bool = True,
) -> bool:
    """Write an OSC 7501 status sequence to *stream* (defaults to ``sys.stdout``).

    Emits only when *enabled* is True and the target stream is an interactive TTY.
    Returns True when a sequence was emitted, False when skipped or on write failure.
    """
    if not enabled:
        return False
    target = stream if stream is not None else sys.stdout
    isatty = getattr(target, "isatty", None)
    if not callable(isatty) or not isatty():
        return False
    seq = format_osc_7501(status, kind=kind)
    with contextlib.suppress(OSError, ValueError):
        target.write(seq)
        target.flush()
        return True
    return False
