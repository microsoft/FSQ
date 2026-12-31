# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fsq_agent.models import ConfigurationError

if TYPE_CHECKING:
    from fsq_agent.models import CapabilityRegistrySnapshot, FsqCase

REPAIR_ASSERTION_WEAKENED_ERROR_CODE = "repair.assertion_weakened"
# Narrowing locator fields (e.g. adding parent_title / control_type / index to resolve multi-match ambiguity)
# is explicitly permitted, while assertion count, capability type, assertWithAI assertion/prompt text,
# optional=False, and all expected text/state fields remain strictly locked.
_MUTABLE_ASSERTION_LOCATOR_FIELDS = frozenset({"locator", "element", "target", "timeout", "reason", "anchor"})
_WAIT_ALIASES = frozenset({"waitMs", "wait_ms", "waitFor", "wait_for"})


@dataclass(frozen=True)
class _ExtractedAssertion:
    step_index: int
    capability_name: str
    alias: str
    params: dict[str, Any]


def _extract_command_alias_params(command: Any) -> tuple[str | None, dict[str, Any]]:
    if isinstance(command, str):
        return command, {}
    if isinstance(command, dict) and len(command) == 1:
        alias, payload = next(iter(command.items()))
        if isinstance(alias, str):
            return alias, (dict(payload) if isinstance(payload, dict) else {})
    return None, {}


def _extract_assertions(case: FsqCase, registry_snapshot: CapabilityRegistrySnapshot) -> list[_ExtractedAssertion]:
    assertions: list[_ExtractedAssertion] = []
    for index, raw_command in enumerate(case.commands):
        alias, params = _extract_command_alias_params(raw_command)
        if alias is None:
            continue
        capability = registry_snapshot.resolve(alias)
        if capability is not None and capability.step_kind == "assertion":
            assertions.append(
                _ExtractedAssertion(
                    step_index=index,
                    capability_name=capability.name,
                    alias=alias,
                    params=params,
                )
            )
    return assertions


def _assertion_matches(original: _ExtractedAssertion, candidate: _ExtractedAssertion) -> tuple[bool, str | None]:
    if original.capability_name != candidate.capability_name:
        return False, f"assertion capability changed from '{original.capability_name}' to '{candidate.capability_name}'"

    # Non-optional assertions cannot be weakened into optional assertions.
    if not bool(original.params.get("optional")) and bool(candidate.params.get("optional")):
        return False, f"assertion '{original.alias}' was weakened to optional=true"

    # assertWithAI prompt / assertion text is locked verbatim.
    if original.capability_name == "assert_with_ai" or original.alias == "assertWithAI":
        for text_key in ("assertion", "prompt"):
            if text_key in original.params and original.params.get(text_key) != candidate.params.get(text_key):
                return False, f"assertWithAI '{text_key}' text was modified"
        for locked_key in ("surface", "expect"):
            if locked_key in original.params and original.params.get(locked_key) is not None and original.params.get(locked_key) != candidate.params.get(locked_key):
                return False, f"assertWithAI '{locked_key}' field was modified"

    # Core expected fields on all assertions must not be deleted or modified.
    for key, orig_val in original.params.items():
        if key in _MUTABLE_ASSERTION_LOCATOR_FIELDS or key == "optional":
            continue
        if orig_val is None:
            continue
        if key not in candidate.params or candidate.params.get(key) != orig_val:
            return False, f"assertion '{original.alias}' expected field '{key}' was deleted or altered"

    return True, None


def validate_repair_assertion_guardrail(
    original_case: FsqCase,
    repaired_case: FsqCase,
    registry_snapshot: CapabilityRegistrySnapshot,
) -> None:
    """Deterministically enforce that auto-repair never deletes, downgrades, or weakens any assertion.

    Raises ConfigurationError with context code `repair.assertion_weakened` on any violation.
    """
    original_assertions = _extract_assertions(original_case, registry_snapshot)
    repaired_assertions = _extract_assertions(repaired_case, registry_snapshot)

    if len(repaired_assertions) < len(original_assertions):
        raise ConfigurationError(
            f"Auto-repair rejected: assertion count decreased from {len(original_assertions)} to {len(repaired_assertions)}.",
            context={"code": REPAIR_ASSERTION_WEAKENED_ERROR_CODE, "reason": "assertion_count_reduced"},
        )

    rep_cursor = 0
    for orig in original_assertions:
        matched = False
        first_mismatch_reason: str | None = None
        while rep_cursor < len(repaired_assertions):
            cand = repaired_assertions[rep_cursor]
            rep_cursor += 1
            ok, reason = _assertion_matches(orig, cand)
            if ok:
                matched = True
                break
            if first_mismatch_reason is None:
                first_mismatch_reason = reason
        if not matched:
            detail = first_mismatch_reason or f"original assertion at step {orig.step_index + 1} ({orig.alias}) was removed or altered"
            raise ConfigurationError(
                f"Auto-repair rejected: {detail}.",
                context={"code": REPAIR_ASSERTION_WEAKENED_ERROR_CODE, "step_index": orig.step_index, "reason": detail},
            )


def summarize_repair_changes(
    original_case: FsqCase,
    repaired_case: FsqCase,
    registry_snapshot: CapabilityRegistrySnapshot,
) -> list[str]:
    """Produce a concise deterministic summary of action-path changes made by guarded auto-repair."""
    orig_cmds = list(original_case.commands)
    rep_cmds = list(repaired_case.commands)
    changes: list[str] = []

    orig_pairs = [_extract_command_alias_params(cmd) for cmd in orig_cmds]
    rep_pairs = [_extract_command_alias_params(cmd) for cmd in rep_cmds]

    added_waits = sum(1 for alias, _ in rep_pairs if alias in _WAIT_ALIASES) - sum(1 for alias, _ in orig_pairs if alias in _WAIT_ALIASES)
    if added_waits > 0:
        changes.append(f"Added {added_waits} explicit wait step(s)")

    if len(rep_cmds) < len(orig_cmds):
        removed = len(orig_cmds) - len(rep_cmds)
        changes.append(f"Removed {removed} redundant action step(s) ({len(orig_cmds)} -> {len(rep_cmds)} steps)")
    elif len(rep_cmds) > len(orig_cmds) and added_waits <= 0:
        added = len(rep_cmds) - len(orig_cmds)
        changes.append(f"Added {added} action step(s) ({len(orig_cmds)} -> {len(rep_cmds)} steps)")

    modified_locators: list[int] = []
    for idx in range(min(len(orig_pairs), len(rep_pairs))):
        o_alias, o_params = orig_pairs[idx]
        r_alias, r_params = rep_pairs[idx]
        if o_alias == r_alias and o_params != r_params:
            if o_params.get("locator") != r_params.get("locator") or o_params.get("target") != r_params.get("target"):
                modified_locators.append(idx + 1)
    if modified_locators:
        steps_str = ", ".join(str(s) for s in modified_locators[:6])
        changes.append(f"Updated locator/target on step(s): {steps_str}")

    if not changes and orig_cmds != rep_cmds:
        changes.append("Adjusted action-path step parameters")

    orig_assertion_count = len(_extract_assertions(original_case, registry_snapshot))
    changes.append(f"0 assertions modified or removed ({orig_assertion_count} preserved)")
    return changes
