# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from fsq_agent.agent_engine import EngineError, ModelRequest, OutputContract

if TYPE_CHECKING:
    from fsq_agent.agent_engine import ModelResult, ReasoningEffort
    from fsq_agent.providers import ModelProviderSession


class _RepairOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    summary: str = Field(min_length=1)
    changes: list[str] = Field(default_factory=list)
    repaired_case_yaml: str | None = Field(default=None, min_length=1)


def _repair_output(response: ModelResult) -> _RepairOutput:
    if not isinstance(response.parsed_output, _RepairOutput):
        raise EngineError("invalid_output", "Model provider returned an invalid case repair output.")
    return response.parsed_output


@dataclass(frozen=True)
class CaseRepairProposal:
    summary: str
    changes: tuple[str, ...]
    repaired_case_yaml: str | None = None


class CaseRepairAnalyzer:
    """Propose one guarded action-path repair after a failed cold strict replay."""

    def __init__(self, session: ModelProviderSession, *, reasoning_effort: ReasoningEffort = "mid") -> None:
        self._session = session
        self._reasoning_effort = reasoning_effort

    def repair(
        self,
        *,
        goal: str,
        candidate_case_yaml: str,
        failed_step: int | None,
        error_summary: str,
        diagnosis: dict[str, Any] | None = None,
        screenshot_paths: list[str] | None = None,
        uia_snapshot_excerpt: str | None = None,
    ) -> CaseRepairProposal:
        failed = False
        try:
            response = self._session.complete_sync(
                ModelRequest(
                    input=_repair_input(
                        goal=goal,
                        candidate_case_yaml=candidate_case_yaml,
                        failed_step=failed_step,
                        error_summary=error_summary,
                        diagnosis=diagnosis,
                        screenshot_paths=screenshot_paths,
                        uia_snapshot_excerpt=uia_snapshot_excerpt,
                    ),
                    output=OutputContract(name="case_repair", schema=_RepairOutput.model_json_schema(), parse=_RepairOutput.model_validate_json),
                    reasoning_effort=self._reasoning_effort,
                )
            )
            payload = _repair_output(response)
            return CaseRepairProposal(
                summary=payload.summary,
                changes=tuple(payload.changes),
                repaired_case_yaml=payload.repaired_case_yaml,
            )
        except BaseException:
            failed = True
            raise
        finally:
            try:
                self._session.close_sync()
            except BaseException:
                if not failed:
                    raise


def _repair_input(
    *,
    goal: str,
    candidate_case_yaml: str,
    failed_step: int | None,
    error_summary: str,
    diagnosis: dict[str, Any] | None,
    screenshot_paths: list[str] | None,
    uia_snapshot_excerpt: str | None,
) -> str:
    payload: dict[str, Any] = {
        "goal": goal,
        "failed_step": failed_step,
        "error_summary": error_summary,
    }
    if diagnosis:
        payload["diagnosis"] = diagnosis
    if screenshot_paths:
        payload["failure_screenshots"] = screenshot_paths[:4]
    if uia_snapshot_excerpt:
        payload["uia_snapshot_excerpt"] = uia_snapshot_excerpt[:8000]
    return (
        "You are performing a single-round guarded repair of a newly recorded FSQ Case whose cold strict replay failed. "
        "STRICT RULES:\n"
        "1. ONLY repair the action path: narrow ambiguous locators, add explicit readiness waits (e.g. waitFor/waitMs <= 3000ms), "
        "or remove redundant recovery/detour steps caused by Explore timeouts.\n"
        "2. STRICTLY FORBIDDEN to delete, downgrade, replace, or weaken ANY assertion step (assertVisible, assertText, assertWithAI, assertState, etc.). "
        "Every original assertion must remain in the Case with identical capability type, verbatim assertWithAI assertion/prompt text, and unchanged expected values.\n"
        "3. NEVER introduce absolute screen coordinates or pixel regions.\n"
        "4. Return JSON with: summary (short string), changes (list of concise change descriptions), and repaired_case_yaml (complete canonical FSQ YAML string, or null if no safe action-path fix is possible).\n\n"
        f"FAILURE_CONTEXT:\n{json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
        f"CANDIDATE_CASE_YAML:\n{candidate_case_yaml}"
    )
