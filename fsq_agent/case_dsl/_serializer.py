# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fsq_agent.models import CapabilityRegistrySnapshot, CaseLifecycleSettings, FsqCase, FsqCaseHook

from ._validation import FsqCaseValidator, canonical_value

INHERITED_LIFECYCLE_COMMENT_PREFIX = "# Inherited from fsq.yaml ("


def _format_hook_actions_summary(hooks: object) -> list[str]:
    if not hooks:
        return []
    items: list[str] = []
    for hook in hooks:  # type: ignore[union-attr]
        actions = getattr(hook, "actions", ()) or ()
        for action in actions:
            action_name = getattr(action, "action_name", "")
            value = str(getattr(action, "value", "")).replace("\r", " ").replace("\n", " ").strip()
            if not value:
                continue
            if action_name == "runCase":
                items.append(value)
            elif action_name:
                items.append(f"{action_name}:{value}")
    return items


def format_inherited_lifecycle_comment(platform: str, case_lifecycle: object | None) -> str | None:
    """Format the single read-only header comment describing inherited fsq.yaml platform hooks."""
    if case_lifecycle is None:
        return None
    parts: list[str] = []
    start_items = _format_hook_actions_summary(getattr(case_lifecycle, "on_case_start", None))
    complete_items = _format_hook_actions_summary(getattr(case_lifecycle, "on_case_complete", None))
    if start_items:
        parts.append(f"onCaseStart=[{', '.join(start_items)}]")
    if complete_items:
        parts.append(f"onCaseComplete=[{', '.join(complete_items)}]")
    if not parts:
        return None
    return f"{INHERITED_LIFECYCLE_COMMENT_PREFIX}{platform}): {'; '.join(parts)}"


def extract_inherited_lifecycle_header(content: str) -> str | None:
    """Extract a leading read-only inherited-lifecycle header comment if present on line 1."""
    if not content:
        return None
    first_line = content.splitlines()[0] if content.splitlines() else ""
    if not first_line.startswith(INHERITED_LIFECYCLE_COMMENT_PREFIX):
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in first_line):
        return None
    return first_line


def serialize_case_hooks(hooks: Sequence[FsqCaseHook]) -> list[dict[str, object]]:
    """Serialize FsqCaseHook entries into YAML action-mapping form."""
    entries: list[dict[str, object]] = []
    for hook in hooks:
        entry: dict[str, object] = {}
        for action in hook.actions:
            if action.action_name in entry:
                if hook.timeout_seconds is not None:
                    entry["timeoutSec"] = int(hook.timeout_seconds) if hook.timeout_seconds.is_integer() else hook.timeout_seconds
                entries.append(entry)
                entry = {}
            entry[action.action_name] = action.value
        if entry:
            if hook.timeout_seconds is not None:
                entry["timeoutSec"] = int(hook.timeout_seconds) if hook.timeout_seconds.is_integer() else hook.timeout_seconds
            entries.append(entry)
    return entries


def serialize_case_lifecycle(case_lifecycle: CaseLifecycleSettings) -> dict[str, list[dict[str, object]]]:
    """Serialize CaseLifecycleSettings into YAML mapping form accepted by fsq.yaml."""
    payload: dict[str, list[dict[str, object]]] = {}
    if case_lifecycle.on_case_start:
        payload["onCaseStart"] = serialize_case_hooks(case_lifecycle.on_case_start)
    if case_lifecycle.on_case_complete:
        payload["onCaseComplete"] = serialize_case_hooks(case_lifecycle.on_case_complete)
    return payload


class _CanonicalDumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True

    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


class FsqCaseSerializer:
    def __init__(self, registry_snapshot: CapabilityRegistrySnapshot):
        self.validator = FsqCaseValidator(registry_snapshot)

    def normalize(self, case: FsqCase) -> FsqCase:
        self.validator.validate(case)
        commands = []
        for index, command in enumerate(case.commands):
            _, capability, params, timeout = self.validator.command(case, command, index)
            if timeout is not None:
                params["timeout"] = timeout
            commands.append({capability.replay.alias: params})
        return case.model_copy(deep=True, update={"commands": commands})

    def serialize(self, case: FsqCase, *, header_comment: str | None = None) -> bytes:
        normalized = self.normalize(case)
        metadata = canonical_value(normalized.config)
        for public, hooks in [("onCaseStart", normalized.config.on_case_start), ("onCaseComplete", normalized.config.on_case_complete)]:
            metadata[public] = serialize_case_hooks(hooks)
        text = yaml.dump_all([metadata, normalized.commands], Dumper=_CanonicalDumper, allow_unicode=True, sort_keys=False, default_flow_style=False, indent=2, width=1000000, line_break="\n")
        body = text.rstrip("\n") + "\n"
        if header_comment is not None:
            cleaned = header_comment.strip()
            if cleaned.startswith("#") and "\n" not in cleaned and "\r" not in cleaned:
                body = f"{cleaned}\n{body}"
        return body.encode("utf-8")
