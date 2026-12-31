# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fsq_agent.models import FsqCase

_LAUNCH_ALIASES = frozenset({"launchApp", "launch_app"})
_KILL_ALIASES = frozenset({"killApp", "kill_app"})
_SCROLL_ALIASES = frozenset({"scrollOn", "scroll_on"})
_WAIT_ALIASES = frozenset({"waitMs", "wait_ms"})
_RECOVERY_HINT_RE = re.compile(r"(?i)(accidental|workaround|fallback|retry|oops)")
_TIMESTAMP_TOKEN_RE = re.compile(r"20\d{6}")
_DYNAMIC_NUMERIC_AUTOMATION_ID_RE = re.compile(r"_\d+$")
_AUTOMATION_ID_FIELDS = ("automation_id", "parent_automation_id")
_EDGE_ANCHOR_LOW = 0.1
_EDGE_ANCHOR_HIGH = 0.9
_EXCESSIVE_SCROLL_THRESHOLD = 3
_LONG_FIXED_WAIT_MS = 3000


def _extract_command(command: Any) -> tuple[str | None, dict[str, Any]]:
    if isinstance(command, str):
        return command, {}
    if isinstance(command, dict) and len(command) == 1:
        alias, payload = next(iter(command.items()))
        return (alias if isinstance(alias, str) else None), (payload if isinstance(payload, dict) else {})
    return None, {}


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _find_precision_anchors(value: Any) -> list[tuple[float, float]]:
    hits: list[tuple[float, float]] = []
    if isinstance(value, dict):
        anchor = value.get("anchor")
        if isinstance(anchor, dict):
            x_val = anchor.get("x")
            y_val = anchor.get("y")
            if _is_finite_number(x_val) and _is_finite_number(y_val):
                x_num = float(x_val)
                y_num = float(y_val)
                if x_num < _EDGE_ANCHOR_LOW or x_num > _EDGE_ANCHOR_HIGH or y_num < _EDGE_ANCHOR_LOW or y_num > _EDGE_ANCHOR_HIGH:
                    hits.append((x_num, y_num))
        for key, item in value.items():
            if key == "anchor":
                continue
            if isinstance(item, (dict, list)):
                hits.extend(_find_precision_anchors(item))
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (dict, list)):
                hits.extend(_find_precision_anchors(item))
    return hits


def _find_dynamic_numeric_automation_ids(value: Any) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for field_name in _AUTOMATION_ID_FIELDS:
            raw = value.get(field_name)
            if isinstance(raw, str) and _DYNAMIC_NUMERIC_AUTOMATION_ID_RE.search(raw):
                hits.append((field_name, raw))
        for key, item in value.items():
            if key in _AUTOMATION_ID_FIELDS:
                continue
            if isinstance(item, (dict, list)):
                hits.extend(_find_dynamic_numeric_automation_ids(item))
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (dict, list)):
                hits.extend(_find_dynamic_numeric_automation_ids(item))
    return hits


def _scroll_direction_key(params: dict[str, Any]) -> tuple[str, Any] | None:
    direction = params.get("direction")
    if isinstance(direction, str) and direction.strip():
        return ("direction", direction.strip().lower())
    wheel_dist = params.get("wheel_dist")
    if _is_finite_number(wheel_dist) and float(wheel_dist) != 0.0:
        return ("wheel_dist", 1 if float(wheel_dist) > 0.0 else -1)
    if "delta_x" in params or "delta_y" in params:
        dx = params.get("delta_x", 0.0)
        dy = params.get("delta_y", 0.0)
        if _is_finite_number(dx) and _is_finite_number(dy):
            sx = 1 if float(dx) > 0.0 else (-1 if float(dx) < 0.0 else 0)
            sy = 1 if float(dy) > 0.0 else (-1 if float(dy) < 0.0 else 0)
            if sx != 0 or sy != 0:
                return ("delta", (sx, sy))
    return None


def check_case_hygiene(case: FsqCase) -> list[str]:
    """Run deterministic, zero-LLM static hygiene checks on a parsed Case and return non-blocking warnings."""
    warnings: list[str] = []
    launch_count = 0
    kill_count = 0

    scroll_run_start: int | None = None
    scroll_run_dir: tuple[str, Any] | None = None
    scroll_run_len = 0

    def _flush_scroll_run(end_index: int) -> None:
        if scroll_run_start is not None and scroll_run_len >= _EXCESSIVE_SCROLL_THRESHOLD:
            warnings.append(
                f"case.hygiene.excessive_scrolls: steps {scroll_run_start}-{end_index} contain {scroll_run_len} "
                "consecutive same-direction scrollOn commands; consider direct navigation or a scoped scroll."
            )

    for index, raw_command in enumerate(case.commands):
        alias, params = _extract_command(raw_command)
        if alias is None:
            _flush_scroll_run(index - 1)
            scroll_run_start = None
            scroll_run_dir = None
            scroll_run_len = 0
            continue

        if alias in _LAUNCH_ALIASES:
            launch_count += 1
        elif alias in _KILL_ALIASES:
            kill_count += 1

        for field_name in ("target", "reason"):
            text_val = params.get(field_name)
            if isinstance(text_val, str):
                match = _RECOVERY_HINT_RE.search(text_val)
                if match:
                    warnings.append(
                        f"case.hygiene.recovery_target_hint: step {index} ({alias}) {field_name} contains recovery hint '{match.group(1).lower()}'; verify this step is not an accidental detour."
                    )
                    break

        for x_num, y_num in _find_precision_anchors(params):
            warnings.append(f"case.hygiene.precision_anchor: step {index} ({alias}) uses edge-adjacent anchor (x={x_num:g}, y={y_num:g}); prefer a scoped structural locator when possible.")
        for field_name, id_value in _find_dynamic_numeric_automation_ids(params):
            warnings.append(f"case.hygiene.dynamic_numeric_automation_id: step {index} ({alias}) {field_name} '{id_value}' ends with a dynamic numeric suffix; prefer a semantic locator.")

        if alias in _WAIT_ALIASES:
            duration_ms = params.get("duration_ms")
            if _is_finite_number(duration_ms) and float(duration_ms) > _LONG_FIXED_WAIT_MS:
                warnings.append(
                    f"case.hygiene.long_fixed_wait: step {index} ({alias}) uses a fixed wait of {int(duration_ms) if isinstance(duration_ms, int) else duration_ms}ms (> {_LONG_FIXED_WAIT_MS}ms); prefer a conditional wait."
                )

        extra_args = params.get("extra_args")
        if isinstance(extra_args, list):
            for arg_index, arg in enumerate(extra_args):
                if isinstance(arg, str) and _TIMESTAMP_TOKEN_RE.search(arg):
                    warnings.append(f"case.hygiene.timestamped_arg: step {index} ({alias}) extra_args[{arg_index}] contains a date/timestamp token; prefer a stable semantic name.")

        if alias in _SCROLL_ALIASES:
            direction_key = _scroll_direction_key(params)
            if direction_key is not None and direction_key == scroll_run_dir:
                scroll_run_len += 1
            else:
                _flush_scroll_run(index - 1)
                if direction_key is not None:
                    scroll_run_start = index
                    scroll_run_dir = direction_key
                    scroll_run_len = 1
                else:
                    scroll_run_start = None
                    scroll_run_dir = None
                    scroll_run_len = 0
        else:
            _flush_scroll_run(index - 1)
            scroll_run_start = None
            scroll_run_dir = None
            scroll_run_len = 0

    _flush_scroll_run(len(case.commands) - 1)

    if launch_count >= 2 or kill_count >= 1:
        warnings.insert(
            0,
            f"case.hygiene.multiple_launches: Case contains {launch_count} launchApp and {kill_count} killApp command(s); verify app restarts are required by the test goal.",
        )

    return warnings
