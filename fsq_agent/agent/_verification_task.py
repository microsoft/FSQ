# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from fsq_agent.agent._pre_plan import verification_goal_for_task
from fsq_agent.agent._structured_output import coerce_agent_final_output
from fsq_agent.models import AgentFinalOutput, StepResult, Task, ToolCallRecord


class VerificationEvidenceBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "verification_evidence_v1"
    verification_goal: str
    task: dict[str, Any]
    agent_claims: dict[str, Any] | None = None
    execution_steps: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    instructions: list[str] = Field(default_factory=list)


class VerificationEvidenceBuilder:
    def __init__(self, artifact_preview_chars: int = 12000) -> None:
        self.artifact_preview_chars = artifact_preview_chars

    def build(
        self,
        task: Task,
        results: list[StepResult],
        events_path: Path | None = None,
        image_root: Path | None = None,
    ) -> VerificationEvidenceBundle:
        _ = image_root
        report_dir = events_path.parent if events_path else None
        tool_calls = self._load_tool_calls(events_path)
        return VerificationEvidenceBundle(
            verification_goal=verification_goal_for_task(task),
            task=task.model_dump(mode="json"),
            agent_claims=self._agent_claims(results),
            execution_steps=[self._step_record(step) for step in results],
            tool_calls=tool_calls,
            artifacts=self._load_artifacts(report_dir),
            instructions=[
                "Use only the supplied evidence bundle.",
                "Treat agent_claims as claims, not proof.",
                "Check exactly the supplied verification_goal and do not infer extra final goals from key actions.",
                "Mark the verification_goal satisfied only when supplied events, tool outputs, or artifact excerpts support it.",
                "Mark the verification_goal unmet only when supplied evidence proves it did not happen or the required final state is false.",
                "For open browsing, inspection, or exploration, evidence of the requested authorized flow and truthful delivery of observations is sufficient. Do not invent a rigid QA assertion, exhaustive exploration, a known answer, or an unrequested state change; unauthorized effects are not completion.",
                "Explicit exact text, objective outcomes/answers, requested format and units/rounding, duration intervals, collection completeness, and no-extra-item requirements remain strict. Contradictory observed values prove the corresponding requirement unmet; missing required evidence is inconclusive, not success.",
                "Read observations in their visible UI context. A unit established by an active setting, recency established by visible ordering or timestamps, or an estimate identified by its associated status can support the goal without repeating a literal label. Do not guess a unit from a bare symbol, claim chronology from unexplained list position, or choose between materially different meanings without evidence.",
                "Check only requested scopes and qualifiers. Evidence of requested recorded activity need not prove all real-world activity. A supported positive finding does not require ruling out unrelated candidates unless the goal requires uniqueness, comparison, exhaustive coverage, or absence. Do not demand additional corroboration once the supplied evidence establishes all required criteria.",
                "For delegated choices on the matched target, require supplied evidence of a compliant available option and confirmed selection, or a context-grounded write at the semantically matching destination. Check disclosed ties against related source evidence. Do not invent observed facts, accept a substitute for a missing named target, or waive explicit restrictions including draft/no-save/no-send.",
                "For open relative windows, check matching substantive application records and observed device time when available. Accept a disclosed latest populated period or activity anchor when application evidence shows the relevant dataset is historical or stale. Verify dependent calculations/actions against that basis, not the wall-clock label alone. Never substitute for explicit dates or genuinely current requirements or infer a time zone or date rollover.",
                "Accept a count category as verified zero only when supplied evidence shows all relevant required sources and applicable scopes were fully checked across the requested window with no matches. Check disclosed coverage and gaps, supported totals, and requested downstream writes against verified inputs and observed saved state. Incomplete or inaccessible coverage is unverified, never zero.",
                "Evaluate independent deliverables separately, including when another part is blocked. Require evidence for necessary prerequisites before crediting dependent actions; partial completion is not overall success.",
                "Use status=inconclusive only when a specific required criterion remains unverified due to missing, truncated, or materially ambiguous evidence and the goal is not proven unmet. Missing evidence about optional details does not block success. An empty unmet_criteria list alone does not prove success.",
                "For visual assertions such as assertWithAI, do not re-inspect screenshot pixels. Verify that execution evidence contains the backend AI assertion tool result, including verdict metadata and screenshot artifact references, and that no supplied evidence contradicts that result.",
                "Android, iOS, and macOS visual outcome=inconclusive or Runner status=incomplete is an unverified assertion, never a negative verdict inferred from passed=false. A completed tool callback or summary envelope is transport success, not business success. Optional metadata cannot waive the unresolved assertion. Preserve its safe reason; do not rejudge its pixels. Only independently proven failures justify failure when an assertion remains unverified.",
                "Do not transform key actions into independent final verification requirements.",
                "When verification_goal requests a complete filename, preserve it literally, including no extension. A default .md suffix is not equivalent. Require supplied actual file-list/file-management evidence of full saved name and destination, not a title hiding extensions. Explicit draft/no-save restrictions win; do not infer a save requirement from action notes.",
                "Apply semantic URL equivalence: manual URL references such as bing.com or www.bing.com are semantically satisfied by browser-normalized URLs (such as http://www.bing.com/ or https://www.google.com/?zx=...) when host and target path match, unless the request explicitly requires exact raw URL formatting. Explicit literal constraints (complete filenames including extensionless names, exact codes/answers, units/rounding) remain strict.",
                'Apply authoritative empty-state equivalence: an explicit empty-results message (e.g., \'No results found for ...\') is sufficient proof of empty search results without requiring extra negative row enumeration, and an explicit empty-state message carrying an echoed query suffix or contextual qualifier (e.g., "No results found for \'mscaaa\'" or "No search results found for ...") satisfies a requested empty-state phrase such as "No results found" unless the request explicitly requires standalone exact-string equality.',
            ],
        )

    def build_json(self, task: Task, results: list[StepResult], events_path: Path | None = None) -> str:
        return self.build(task, results, events_path).model_dump_json(indent=2)

    def build_model_input(
        self,
        task: Task,
        results: list[StepResult],
        events_path: Path | None = None,
        image_root: Path | None = None,
    ) -> str:
        bundle = self.build(task, results, events_path, image_root)
        return bundle.model_dump_json(indent=2)

    def _agent_claims(self, results: list[StepResult]) -> dict[str, Any] | None:
        runner_steps = [step for step in results if step.tool_name == "agent_runtime.runner"]
        if not runner_steps:
            return None
        raw_output = runner_steps[-1].tool_output or runner_steps[-1].actual_outcome
        payload = raw_output if isinstance(raw_output, AgentFinalOutput) else coerce_agent_final_output(raw_output)
        if payload:
            return payload.model_dump(mode="json")
        return {"raw_output": str(raw_output)}

    def _step_record(self, step: StepResult) -> dict[str, Any]:
        return {
            "step_id": step.step_id,
            "status": step.status,
            "source": step.tool_name or "runtime",
            "outcome": step.actual_outcome,
            "error": step.error,
            "duration_ms": step.duration_ms,
            "screenshot_path": str(step.screenshot_path) if step.screenshot_path else None,
            "tool_output": self._compact_value(step.tool_output),
        }

    def _load_tool_calls(self, events_path: Path | None) -> list[dict[str, Any]]:
        if not events_path or not events_path.exists():
            return []
        starts: dict[str, dict[str, Any]] = {}
        calls: list[dict[str, Any]] = []
        for line in events_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            event_type = event.get("type")
            call_id = str(event.get("tool_call_id") or "")
            if event_type == "tool_call_started" and call_id:
                starts[call_id] = event
                continue
            if event_type not in {"tool_call_completed", "tool_call_failed"} or not call_id:
                continue
            start = starts.get(call_id, {})
            start_payload = start.get("payload") if isinstance(start.get("payload"), dict) else {}
            event_payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            tool_name = str(start.get("tool_name") or event.get("tool_name") or "unknown")
            record = ToolCallRecord(
                tool_call_id=call_id,
                tool_name=tool_name,
                tool_origin=self._tool_origin(tool_name, start_payload.get("tool_origin") or event_payload.get("tool_origin")),
                status="failed" if event_type == "tool_call_failed" else "completed",
                arguments=start.get("tool_arguments"),
                output_preview=event.get("tool_output_preview"),
                artifact_path=event_payload.get("artifact_path"),
                error=event.get("message") if event_type == "tool_call_failed" else None,
                started_sequence=start.get("sequence"),
                completed_sequence=event.get("sequence"),
                started_at=start.get("timestamp"),
                completed_at=event.get("timestamp"),
                duration_ms=event.get("duration_ms"),
            ).model_dump(mode="json")
            runner_result = event_payload.get("runner_result")
            if isinstance(runner_result, dict):
                # Durable execution facts must not depend on main-model retention.
                record["runner_result"] = runner_result
            calls.append(record)
        return calls

    def _load_artifacts(self, report_dir: Path | None) -> list[dict[str, Any]]:
        if not report_dir:
            return []
        artifacts_dir = report_dir / "artifacts" / "tools"
        if not artifacts_dir.exists():
            return []
        artifacts: list[dict[str, Any]] = []
        for path in sorted(artifacts_dir.glob("*.json")):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as exc:
                artifacts.append({"path": str(path), "error": str(exc)})
                continue
            artifacts.append(
                {
                    "path": str(path),
                    "content_chars": len(text),
                    "preview": self._preview(text),
                }
            )
        return artifacts

    def _preview(self, text: str) -> str:
        limit = self.artifact_preview_chars
        if len(text) <= limit:
            return text
        head = text[:limit]
        tail = text[-2000:] if len(text) > limit + 2000 else ""
        return f"{head}\n...[truncated {len(text) - len(head) - len(tail)} chars]...\n{tail}"

    def _compact_value(self, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, (dict, list, str, int, float, bool)):
            text = json.dumps(value, ensure_ascii=False, default=str) if not isinstance(value, str) else value
            return self._preview(text) if len(text) > self.artifact_preview_chars else value
        return self._preview(str(value))

    def _tool_origin(self, tool_name: str, explicit_origin: Any) -> str:
        if explicit_origin in {"agent_tool", "common", "platform", "harness", "runtime", "unknown"}:
            return str(explicit_origin)
        if tool_name == "unknown":
            return "unknown"
        return "unknown"


VERIFICATION_AGENT_INSTRUCTIONS = """You are an evidence-based automation result verifier.

Your only job is to determine whether the completed automation run satisfied the supplied verification_goal.

Rules:
- Use only the evidence bundle in the input. Do not assume facts that are not present in the verification goal, task text, execution records, tool outputs, or artifact excerpts.
- Treat the main agent's final output as a claim, not proof.
- Check exactly one final target: verification_goal.
- Do not infer extra final goals from key actions, planning records, file names, or intermediate operations.
- Mark the verification_goal as satisfied only when the supplied evidence supports it.
- Mark the verification_goal as unmet only when the supplied evidence proves the required action/state did not occur or a permanent execution failure prevents it.
- For open browsing, inspection, or exploration, accept evidence of the requested authorized flow plus truthful delivery of observations without unauthorized effects. Do not require an invented QA assertion, exhaustive exploration, a known answer, or an unrequested state change.
- Apply the evidence bundle's rules for delegated choices, contextual evidence, historical relative periods, and independent deliverables. Accept goal-relevant meanings established by observed UI context without demanding repeated labels or unrequested exhaustive proof. Accept only evidenced choices on the requested target within explicit constraints; never credit dependent actions without evidence of their prerequisites.
- Apply the evidence bundle's verified-zero rule: absent or incomplete coverage is unverified, never zero. For requested route attachment, require waypoint membership in the active builder; standalone details are not proof.
- Preserve every explicit objective constraint: exact text/answers, requested output format, units/rounding, complete collection coverage, duration intervals, and absence of extras. For example, "8 servings" is not "8 servings by", and 51:03 is outside 45-50 minutes. Supplied contradictory saved state proves that requirement unmet; genuinely missing required evidence is inconclusive. An answer in summary is still a claim and uncertainty elsewhere must not be mistaken for either proof or absence of that answer.
- If a specific required criterion remains unverified, identify it and the missing or ambiguous evidence and use status=inconclusive unless the verification_goal is proven unmet. If all required criteria are supported and no supplied evidence contradicts them, use status=success even if unrelated details remain unknown.
- When verification_goal explicitly requests a complete filename, including an extensionless name, treat it as exact identity: a default .md suffix is not equivalent. Verify full saved name and destination from actual file-list/file-management evidence, not a hidden-extension title. Missing identity evidence is inconclusive, not proof of a match. Explicit draft/no-save restrictions win; generated notes do not authorize a save or add final goals.
- Apply semantic URL equivalence and authoritative empty-state equivalence: manual URL references such as bing.com or www.bing.com are semantically satisfied by browser-normalized URLs (such as http://www.bing.com/ or https://www.google.com/?zx=...) when host and target path match, unless the request explicitly requires exact raw URL formatting; an explicit empty-results message (e.g., "No results found for ...") is sufficient proof of empty search results without requiring extra negative row enumeration, and an explicit empty-state message carrying an echoed query suffix or contextual qualifier (e.g., "No results found for 'mscaaa'" or "No search results found for ...") satisfies a requested empty-state phrase such as "No results found" unless the request explicitly requires standalone exact-string equality. Keep explicit literal constraints (complete filenames including extensionless names, exact codes/answers, units/rounding) strict.
- For visual assertions such as assertWithAI, do not re-inspect screenshot pixels. The execution stage evaluates authored visual assertions through the active backend AI assertion tool. Verify that execution records contain the AI assertion result, verdict metadata, and screenshot artifact reference, that the main agent's structured output reports the corresponding result, and that no supplied evidence contradicts that result.
- Final status must be success only when verification_goal is satisfied; failed only when verification_goal is proven unmet; inconclusive when verification_goal is not proven either way.

Return only the configured structured final output. Do not perform external actions.
"""
