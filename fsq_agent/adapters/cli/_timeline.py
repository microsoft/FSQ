# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Borderless omp-style Rich live timeline renderer for interactive CLI TTY runs."""

from __future__ import annotations

import contextlib
import sys
from typing import Any, TextIO

from rich.console import Console
from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text

from ._formatting import TimelineEventSummary, summarize_progress_event
from ._osc import emit_osc_7501

# Restrained omp-inspired palette (auto-downgrades cleanly on 256/16-color terminals;
# every line also carries explicit symbols/text so color never carries unique meaning).
_ACCENT = "#7aa2f7"
_CYAN = "#7dcfff"
_SUCCESS = "#9ece6a"
_WARNING = "#e0af68"
_ERROR = "#f7768e"
_MUTED = "#6c7086"

# Internal per-step strict-replay micro-phases that only update the transient spinner
# unless accompanied by a distinct message/detail.
_TRANSIENT_MICRO_PHASES = frozenset({"prepare", "invoke", "settle", "finalize"})


def _format_duration(duration_ms: int | None) -> str | None:
    if duration_ms is None or duration_ms < 0:
        return None
    if duration_ms < 1000:
        return f"{duration_ms}ms"
    return f"{duration_ms / 1000:.1f}s"


def render_timeline_line(summary: TimelineEventSummary) -> Text:
    """Format one normalized timeline event as a borderless Rich Text line."""
    if summary.kind == "phase":
        parts: list[tuple[str, str]] = [("◆ ", f"bold {_ACCENT}"), (summary.phase, f"bold {_ACCENT}")]
        if summary.detail:
            parts.extend([("  ", ""), (summary.detail, _MUTED)])
        return Text.assemble(*parts)

    if summary.kind == "case":
        prefix = f"Case {summary.case_index}/{summary.total_cases}" if summary.case_index is not None and summary.total_cases is not None else "Case"
        parts = [("\n┃ ", f"bold {_ACCENT}"), (prefix, f"bold {_CYAN}"), ("  ", ""), (summary.case_id or summary.title, "bold")]
        if summary.detail:
            parts.extend([("  ", ""), (summary.detail, _MUTED)])
        return Text.assemble(*parts)

    if summary.kind == "tool_start":
        out = Text()
        out.append("● ", style=f"bold {_WARNING}")
        out.append(summary.tool_name or "tool", style="bold")
        if summary.args:
            out.append(" ")
            out.append(summary.args, style=_MUTED)
        return out

    if summary.kind == "tool_ok":
        duration = _format_duration(summary.duration_ms)
        detail = summary.detail or summary.tool_name or "ok"
        parts = [("  ⎿  ", _MUTED), ("✓ ", _SUCCESS), (detail, _MUTED)]
        if duration:
            parts.append((f"  ({duration})", _MUTED))
        return Text.assemble(*parts)

    if summary.kind == "tool_fail":
        duration = _format_duration(summary.duration_ms)
        detail = summary.detail or summary.tool_name or "failed"
        parts = [("  ⎿  ", _MUTED), ("✗ ", f"bold {_ERROR}"), (detail, _ERROR)]
        if duration:
            parts.append((f"  ({duration})", _MUTED))
        return Text.assemble(*parts)

    if summary.kind == "error":
        label = summary.title or "Error"
        parts = [("✗ ", f"bold {_ERROR}"), (label, f"bold {_ERROR}")]
        if summary.detail:
            parts.extend([("  ", ""), (summary.detail, _ERROR)])
        return Text.assemble(*parts)

    # kind == "note"
    parts = [("  · ", _MUTED)]
    if summary.title:
        parts.append((summary.title, _CYAN if summary.title in {"reason", "agent"} else _MUTED))
        if summary.detail:
            parts.append(("  ", ""))
    if summary.detail:
        parts.append((summary.detail, _MUTED))
    return Text.assemble(*parts)


class RichTimelineProgress:
    """Interactive TTY progress sink with a transient Rich spinner and OSC 7501 status."""

    def __init__(self, *, stream: TextIO | None = None, enable_osc: bool = True) -> None:
        self._stream: TextIO = stream if stream is not None else sys.stdout
        self._enable_osc = enable_osc
        self._console = Console(file=self._stream, highlight=False, soft_wrap=True)
        self._spinner = Spinner("dots", text=Text("Working...", style=_MUTED), style=_ACCENT)
        self._live: Live | None = None
        self._started = False
        self._finished = False
        self._last_phase_line: tuple[str, str | None] | None = None
        self._tool_calls: dict[tuple[str, str, str], dict[str, Any]] = {}

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._finished = False
        emit_osc_7501("working", stream=self._stream, enabled=self._enable_osc)
        with contextlib.suppress(UnicodeEncodeError, OSError):
            self._live = Live(
                self._spinner,
                console=self._console,
                transient=True,
                refresh_per_second=12,
                auto_refresh=False,
            )
            self._live.start(refresh=False)

    def __call__(self, event: dict[str, object]) -> None:
        if not self._started:
            self.start()
        summary = summarize_progress_event(event, tool_calls=self._tool_calls)
        if summary is None:
            return
        if summary.kind == "phase":
            if summary.phase in _TRANSIENT_MICRO_PHASES and (not summary.detail or summary.detail.casefold() == summary.phase.casefold()):
                self._update_spinner(summary.phase)
                return
            key = (summary.phase, summary.detail)
            if key == self._last_phase_line:
                return
            self._last_phase_line = key
            self._update_spinner(summary.detail or summary.phase)
        elif summary.kind == "case":
            self._update_spinner(f"Running {summary.case_id or summary.title}...")
        elif summary.kind == "tool_start":
            self._update_spinner(f"Running {summary.tool_name or 'tool'}...")

        self._print_line(render_timeline_line(summary))

    def finish(self, *, ok: bool = True) -> None:
        if self._finished:
            return
        self._finished = True
        if self._live is not None:
            with contextlib.suppress(UnicodeEncodeError, OSError):
                self._live.stop()
            self._live = None
        if self._started:
            emit_osc_7501("done" if ok else "error", stream=self._stream, enabled=self._enable_osc)

    def _update_spinner(self, label: str) -> None:
        self._spinner.text = Text(label, style=_MUTED)
        if self._live is not None:
            with contextlib.suppress(UnicodeEncodeError, OSError):
                self._live.refresh()

    def _print_line(self, line: Text) -> None:
        try:
            self._console.print(line)
        except UnicodeEncodeError:
            encoding = getattr(self._stream, "encoding", None) or "ascii"
            safe_text = line.plain.encode(encoding, errors="replace").decode(encoding, errors="replace")
            with contextlib.suppress(OSError):
                self._stream.write(f"{safe_text}\n")
                self._stream.flush()
        except OSError:
            return

    def __enter__(self) -> RichTimelineProgress:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.finish(ok=exc_type is None)
