# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import ast
import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from fsq_agent.config import Settings
from fsq_agent.execution import DynamicExecutionRequest, DynamicExecutionService, load_run_metadata
from fsq_agent.models import DynamicAgentOutcome, ExecutableStep, ReportArtifact, RunEvent, RunnerEvent, RunnerStepResult, StepPhaseReport, Task, ToolExecutionError, VerificationResult


def _settings(root: Path) -> Settings:
    settings = Settings()
    settings.workspace.root_dir = root
    settings.output.runs_dir = root / ".fsq" / "runs" / "web"
    settings.harness.platform = "web"
    settings.agent_runtime.user_config_root = root / "user"
    return settings


class _SearchAgent:
    """Controlled Core journal facts using the Web driver's actual snapshot shape."""

    def __init__(self, variant="aria", status="success", errors=()):
        self.variant = variant
        self.status = status
        self.errors = errors

    async def run_in_context(self, task, context, event_sink=None, *, evidence_sink, **kwargs):
        from fsq_agent.core.evidence import ArtifactStore
        from fsq_agent.models import StepPhaseReport, StepResult

        variant = self.variant
        step = evidence_sink.allocate_step_identity(ExecutableStep(step_id="browser-fact", action_name="arbitrary_capability", kind="observation", params={}))
        if variant == "plan":
            evidence_sink.record_planned_step(step)
            evidence_sink.write_manifest()
        elif variant != "model_only":
            evidence_sink.record_event(
                RunnerEvent(
                    run_id=context.run_id,
                    event_type="step_start",
                    step_id=step.step_id,
                    step_execution_id=step.step_execution_id,
                    source_step_id=step.source_step_id,
                    invocation_path=step.invocation_path,
                )
            )
            if variant != "no_activity":
                evidence_sink.record_event(
                    RunnerEvent(
                        run_id=context.run_id,
                        event_type="action_result",
                        step_id=step.step_id,
                        step_execution_id=step.step_execution_id,
                        source_step_id=step.source_step_id,
                        invocation_path=step.invocation_path,
                        phase="invoke",
                        payload={"status": "passed"},
                    )
                )
            payload = {
                "url": "https://github.com/FSQ-lab/FSQ",
                "snapshot_type": "aria",
                "snapshot": '- link "Official website":\n  - /url: https://fsq.test',
                "coverage": {"status": "complete", "scope": "observed_aria_snapshot"},
                "truncated": False,
            }
            if variant == "text":
                payload = {
                    "url": "https://fsq.test",
                    "snapshot_type": "text",
                    "title": "FSQ",
                    "text": "FSQ website discovered via repository link",
                    "coverage": {"status": "partial", "scope": "visible_body_text"},
                    "truncated": False,
                }
            elif variant == "blank":
                payload["url"] = "about:blank"
            elif variant == "empty":
                payload["snapshot"] = " "
            elif variant == "wrong_shape":
                payload = {"url": "https://fsq.test", "content": "invented fixture shape"}
            ref = ArtifactStore(evidence_sink.output_dir).write_json(kind="ui_snapshot", step_id=step.step_id, phase="finalize", name="after-action", payload=payload)
            path = evidence_sink.output_dir / ref.path
            if variant == "missing":
                path.unlink()
            elif variant == "corrupt":
                path.write_text("{}")
            elif variant == "malformed":
                ref = ArtifactStore(evidence_sink.output_dir).write_bytes(kind="ui_snapshot", step_id=step.step_id, phase="finalize", name="invalid-json", data=b"{")
            elif variant == "outside":
                ref = ref.model_copy(update={"path": Path("../outside.json")})
            elif variant == "symlink":
                original = path.read_bytes()
                outside = evidence_sink.output_dir.parent / "outside.json"
                outside.write_bytes(original)
                path.unlink()
                path.symlink_to(outside)
            elif variant == "no_digest":
                ref = ref.model_copy(update={"sha256": None})
            elif variant == "wrong_size":
                ref = ref.model_copy(update={"size_bytes": 1})
            if variant == "unassociated":
                detached_ref = ref.model_copy(update={"step_id": None, "step_execution_id": None})
                evidence_sink.record_event(RunnerEvent(run_id=context.run_id, event_type="artifact_captured", payload={"artifact": detached_ref.model_dump(mode="json")}))
            evidence_sink.record_step_result(
                RunnerStepResult(
                    step_id=step.step_id,
                    step_execution_id=step.step_execution_id,
                    source_step_id=step.source_step_id,
                    invocation_path=step.invocation_path,
                    status="passed",
                    action_status="passed" if variant != "no_activity" else None,
                    action_name="arbitrary_capability",
                    kind="observation",
                    phase_reports=[] if variant == "unassociated" else [StepPhaseReport(step_id=step.step_id, phase="finalize", status="passed", artifact_refs=[ref])],
                )
            )
        return DynamicAgentOutcome(
            task=task,
            steps=[StepResult(step_id=1, actual_outcome="Claimed search", status="success")],
            verification=VerificationResult(status=self.status, summary="Model claims the official site was found."),
            errors=list(self.errors),
        )


@pytest.mark.parametrize(
    "variant",
    ["model_only", "plan", "blank", "empty", "wrong_shape", "missing", "corrupt", "malformed", "outside", "symlink", "no_digest", "wrong_size", "unassociated", "no_activity", "aria", "text"],
)
async def test_url_free_search_requires_current_run_browser_facts_before_every_consumer(tmp_path, variant):
    settings = _settings(tmp_path)
    coordinated = []
    result = await DynamicExecutionService(agent=_SearchAgent(variant)).execute(
        DynamicExecutionRequest(task=Task(description="Find FSQ official site https://not-evidence.test"), settings=settings, requires_web_search_evidence=True, report_coordinator=coordinated.append)
    )
    expected = "success" if variant in {"aria", "text"} else "inconclusive"
    task_result = result.task_result
    directory = settings.output.runs_dir / task_result.report.run_id
    frozen = json.loads((directory / "execution-result.json").read_text())
    for actual in [task_result, *coordinated]:
        assert actual.status == expected
        assert actual.verification.status == expected
    assert frozen["outcome"] == frozen["verification"]["status"] == expected
    assert load_run_metadata(directory).status == expected
    assert task_result.report.path.read_text() == task_result.verification.summary
    if expected == "inconclusive":
        assert "web_search_evidence_missing" in task_result.verification.diagnostics
        assert "Model claims" not in task_result.verification.summary


@pytest.mark.parametrize("status", ["failed", "inconclusive"])
@pytest.mark.parametrize("variant", ["model_only", "aria"])
async def test_search_evidence_gate_preserves_nonpositive_verdicts(tmp_path, status, variant):
    result = await DynamicExecutionService(agent=_SearchAgent(variant, status=status)).execute(
        DynamicExecutionRequest(task=Task(description="Search FSQ"), settings=_settings(tmp_path), requires_web_search_evidence=True)
    )
    assert result.task_result.status == status
    assert result.task_result.verification.status == status


async def test_search_gate_preserves_fatal_error_precedence(tmp_path):
    result = await DynamicExecutionService(agent=_SearchAgent("model_only", errors=[{"message": "Fatal fixture"}])).execute(
        DynamicExecutionRequest(task=Task(description="Search FSQ"), settings=_settings(tmp_path), requires_web_search_evidence=True)
    )
    assert result.task_result.status == "error"


async def test_search_requirement_rejects_nonweb_before_allocation(tmp_path):
    from fsq_agent.models import ConfigurationError

    settings = _settings(tmp_path)
    settings.harness.platform = "android"
    with pytest.raises(ConfigurationError):
        await DynamicExecutionService(agent=_SearchAgent()).execute(DynamicExecutionRequest(task=Task(description="Search FSQ"), settings=settings, requires_web_search_evidence=True))
    assert not settings.output.runs_dir.exists()


async def test_default_dynamic_keeps_legitimate_zero_activity_success(tmp_path):
    result = await DynamicExecutionService(agent=_SearchAgent("model_only")).execute(DynamicExecutionRequest(task=Task(description="No browser work required"), settings=_settings(tmp_path)))
    assert result.task_result.status == "success"


async def test_real_core_runner_observation_associations_qualify_without_named_command_rules(tmp_path):
    from fsq_agent.core import StepRunner
    from fsq_agent.core.evidence import ArtifactStore
    from fsq_agent.models import HarnessActionResult, HarnessArtifactRef, HarnessContext

    class Agent:
        async def run_in_context(self, task, context, event_sink=None, *, evidence_sink, **kwargs):
            store = ArtifactStore(evidence_sink.output_dir)

            class Harness:
                def get_context(self):
                    return HarnessContext(platform="web")

                def before_action(self, step, context):
                    pass

                def after_action(self, step, context, result):
                    pass

                def invoke_action(self, step, context):
                    ref = store.write_json(
                        kind="ui_snapshot",
                        step_id=step.step_id,
                        phase="invoke",
                        name="observed-page",
                        payload={"url": "https://github.com/FSQ-lab/FSQ", "snapshot_type": "aria", "snapshot": '- link "Official website"'},
                    )
                    artifact = HarnessArtifactRef.model_validate(ref.model_dump(exclude={"step_id", "step_execution_id", "phase"}))
                    return HarnessActionResult(status="passed", action_name=step.action_name, artifact_refs=[artifact])

                def classify_error(self, error, phase, step):
                    return "harness_error"

            result = StepRunner(Harness(), evidence_sink=evidence_sink).run_step(context.run_id, ExecutableStep(step_id="page", action_name="neutral_browser_fact", kind="observation", params={}))
            assert result.status == "passed"
            return DynamicAgentOutcome(task=task, steps=[], verification=VerificationResult(status="success", summary="Observed source satisfies the goal."))

    result = await DynamicExecutionService(agent=Agent()).execute(
        DynamicExecutionRequest(task=Task(description="Find FSQ official site"), settings=_settings(tmp_path), requires_web_search_evidence=True)
    )
    assert result.task_result.status == "success"


@pytest.mark.parametrize(
    ("required", "model_status", "status", "verification_status", "action_status"),
    [
        (False, "success", "error", "success", "passed"),
        (True, "success", "error", "inconclusive", "passed"),
        (True, "failed", "failed", "failed", "passed"),
        (True, "inconclusive", "inconclusive", "inconclusive", "passed"),
        (True, "success", "cancelled", "inconclusive", "cancelled"),
        (True, "success", "inconclusive", "inconclusive", "incomplete"),
    ],
)
async def test_real_core_capture_failure_retains_precedence_through_terminal(tmp_path, monkeypatch, required, model_status, status, verification_status, action_status):
    from dataclasses import replace

    from fsq_agent._capability_bootstrap import build_capability_registry
    from fsq_agent.adapters.control_plane._execution import PreparedRun, _run_explore
    from fsq_agent.adapters.control_plane._state import ControlPlaneState
    from fsq_agent.application import QuickTestPrepareResult
    from fsq_agent.core import StepRunner
    from fsq_agent.models import HarnessActionResult, HarnessContext, WebTarget

    class Harness:
        def get_context(self):
            return HarnessContext(platform="web")

        def before_action(self, step, context):
            pass

        def invoke_action(self, step, context):
            return HarnessActionResult(status=action_status, action_name=step.action_name)

        def after_action(self, step, context, result):
            pass

        def capture_artifact(self, **kwargs):
            raise RuntimeError("Required browser observation capture failed.")

        def classify_error(self, error, phase, step):
            return "observation_error"

    class Agent:
        async def run_in_context(self, task, context, event_sink=None, *, evidence_sink, **kwargs):
            runner = StepRunner(Harness(), capability_registry=build_capability_registry(platform="web"), evidence_sink=evidence_sink)
            result = runner.run_step(context.run_id, ExecutableStep(step_id="navigate", kind="action", action_name="navigate_to", params={"url": "https://example.test"}))
            assert result.action_status == action_status
            if action_status == "passed":
                assert result.failure_category == "artifact_error"
            else:
                assert result.status == action_status
            assert result.evidence_errors
            return DynamicAgentOutcome(task=task, steps=[], verification=VerificationResult(status=model_status, summary="Model verification fixture"))

    settings = _settings(tmp_path)
    state = ControlPlaneState()
    request_id = state.reserve(platform="web", target_id="chrome", mode="explore", source={"goal": "Search FSQ"})
    resolved = QuickTestPrepareResult(
        platform="web", target_id="chrome", target=WebTarget(browser_executable_path="chrome"), application="Chrome", settings=settings, requires_web_search_evidence=required
    )
    prepared = PreparedRun(request_id, resolved, goal="Search FSQ")
    ready = SimpleNamespace(commands=SimpleNamespace(case_create=SimpleNamespace(status="ready")))
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.diagnose_platform_settings", lambda _settings: ready)
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.validate_runtime_settings", lambda _settings: None)
    returned = []
    coordinated = []
    execute = DynamicExecutionService.execute

    async def observed_execute(self, request):
        result = await execute(self, replace(request, report_coordinator=coordinated.append))
        returned.append(result.task_result)
        return result

    monkeypatch.setattr(DynamicExecutionService, "execute", observed_execute)
    monkeypatch.setattr("fsq_agent.adapters.control_plane._execution.FsqAgent.from_settings", lambda *args: Agent())
    await _run_explore(prepared, state)
    snapshot = state.snapshot(request_id)
    assert snapshot["status"] == status
    assert snapshot["result"]["status"] == status
    assert len(returned) == len(coordinated) == 1
    for result in [*returned, *coordinated]:
        assert result.status == status
        assert result.verification.status == verification_status
    result = returned[0]
    directory = settings.output.runs_dir / result.report.run_id
    frozen = json.loads((directory / "execution-result.json").read_text())
    assert frozen["outcome"] == load_run_metadata(directory).status == status
    assert frozen["verification"]["status"] == verification_status
    assert result.report.path.read_text() == result.verification.summary
    assert snapshot["summary"] == (frozen["summary"] if status in {"error", "cancelled"} else result.verification.summary)
    if required and model_status == "success":
        assert "web_search_evidence_missing" in result.verification.diagnostics
        assert "Model verification fixture" not in snapshot["summary"]


@pytest.fixture(autouse=True)
def _reporter(monkeypatch):
    def generate(reporter, run_id, task, results, verification):
        directory = reporter.runs_dir / run_id
        path = directory / "report.md"
        path.write_text(verification.summary, encoding="utf-8")
        path.with_suffix(".json").write_text("{}", encoding="utf-8")
        return ReportArtifact(run_id=run_id, path=path)

    monkeypatch.setattr("fsq_agent.execution.dynamic.ReportGenerator.generate", generate)


class _Agent:
    def __init__(self, settings: Settings, *, status: str = "success", error: BaseException | None = None, wrong_id: bool = False) -> None:
        self.settings = settings
        self.status = status
        self.error = error
        self.wrong_id = wrong_id
        self.run_ids: list[str] = []

    async def run_in_context(self, task: Task, context, event_sink=None, *, evidence_sink, cancellation_check=None) -> DynamicAgentOutcome:
        run_id = context.run_id
        self.run_ids.append(run_id)
        directory = self.settings.output.runs_dir / run_id
        assert load_run_metadata(directory).status == "running"
        if self.error is not None:
            raise self.error
        step = evidence_sink.allocate_step_identity(ExecutableStep(step_id="observed", action_name="observe", kind="observation", params={}))
        evidence_sink.record_event(
            RunnerEvent(
                run_id=run_id, event_type="step_start", step_id=step.step_id, source_step_id=step.source_step_id, step_execution_id=step.step_execution_id, invocation_path=step.invocation_path
            )
        )
        evidence_sink.record_step_result(
            RunnerStepResult(step_id=step.step_id, source_step_id=step.source_step_id, step_execution_id=step.step_execution_id, invocation_path=step.invocation_path, status="passed")
        )
        return DynamicAgentOutcome(
            task=task.model_copy(update={"id": "wrong-task"}) if self.wrong_id else task,
            steps=[],
            verification=VerificationResult(status=self.status, summary="Execution evidence reviewed."),
        )


@pytest.mark.parametrize("status", ["success", "failed", "inconclusive"])
async def test_execution_allocates_one_identity_and_finalizes_after_agent(tmp_path: Path, status: str) -> None:
    settings = _settings(tmp_path)
    agent = _Agent(settings, status=status)
    request = DynamicExecutionRequest(task=Task(id="task", description="Task"), settings=settings)

    result = await DynamicExecutionService(agent=agent).execute(request)

    assert agent.run_ids == [result.task_result.report.run_id]
    assert re.fullmatch(r"task-\d{8}T\d{6}Z-[0-9a-f]{6}", agent.run_ids[0])
    metadata = load_run_metadata(settings.output.runs_dir / agent.run_ids[0])
    assert metadata.status == status
    assert metadata.result.summary == "Execution evidence reviewed."
    assert metadata.artifacts.report_markdown == "report.md"
    assert len(list(settings.output.runs_dir.glob("*/run.json"))) == 1


@pytest.mark.parametrize("fatal", [False, True])
async def test_public_agent_signature_cannot_publish_a_provisional_completion(tmp_path: Path, fatal: bool) -> None:
    settings = _settings(tmp_path)
    observed = []

    class PublicAgent(_Agent):
        async def run_in_context(self, task, context, event_sink=None, *, evidence_sink, cancellation_check=None):
            assert event_sink is not None
            event_sink(RunEvent(run_id=context.run_id, task_id=task.id, type="run_completed", title="Unfrozen", message="Provisional success", payload={"status": "success"}))
            assert observed == []
            assert not (context.run_dir / "execution-result.json").exists()
            outcome = await super().run_in_context(task, context, event_sink, evidence_sink=evidence_sink, cancellation_check=cancellation_check)
            return outcome.model_copy(update={"errors": [{"category": "agent_runtime_error", "message": "Fatal run error"}]}) if fatal else outcome

    def observe(event: RunEvent) -> None:
        run_dir = settings.output.runs_dir / event.run_id
        frozen = json.loads((run_dir / "execution-result.json").read_text(encoding="utf-8"))
        assert event.payload["status"] == frozen["outcome"] == ("error" if fatal else "success")
        assert event.message == frozen["summary"]
        observed.append(event)

    result = await DynamicExecutionService(agent=PublicAgent(settings)).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings, event_sink=observe))
    assert len(observed) == 1
    assert observed[0].type == "run_completed"
    assert "Provisional success" not in observed[0].message
    if fatal:
        assert observed[0].payload["verification_status"] == "success"
        assert observed[0].message == "Execution failed before it could be completed."
    timeline_path = settings.output.runs_dir / result.task_result.report.run_id / "events.jsonl"
    assert [json.loads(line) for line in timeline_path.read_text(encoding="utf-8").splitlines()] == [observed[0].model_dump(mode="json")]


async def test_execution_repeated_tasks_allocate_distinct_runs(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    agent = _Agent(settings)
    service = DynamicExecutionService(agent=agent)
    request = DynamicExecutionRequest(task=Task(id="same-task", description="Task"), settings=settings)
    first = await service.execute(request)
    second = await service.execute(request)
    assert first.task_result.report.run_id != second.task_result.report.run_id
    assert len(list(settings.output.runs_dir.glob("*/run.json"))) == 2


def test_run_context_action_before_capture_defaults_disabled_and_immutable(tmp_path) -> None:
    from pydantic import ValidationError

    from fsq_agent.models import RunExecutionContext

    context = RunExecutionContext(run_id="allocated", platform="web", run_dir=tmp_path)

    assert context.capture_action_before is False
    with pytest.raises(ValidationError, match="frozen"):
        context.capture_action_before = True


@pytest.mark.parametrize("record", [False, True])
async def test_dynamic_shares_default_disabled_action_before_capture_policy_and_finalizes_manifest(tmp_path, monkeypatch, record) -> None:
    from pydantic import ValidationError

    from fsq_agent.execution.runs import RunLifecycleService

    settings = _settings(tmp_path)
    allocated = []
    received = []
    recordings = []
    original_context = RunLifecycleService.context

    def allocate_context(run_dir, metadata):
        context = original_context(run_dir, metadata)
        allocated.append(context)
        return context

    class ContextAgent(_Agent):
        async def run_in_context(self, task, context, *args, **kwargs):
            received.append(context)
            with pytest.raises(ValidationError, match="frozen"):
                context.capture_action_before = True
            return await super().run_in_context(task, context, *args, **kwargs)

    def make_recording(**kwargs):
        recordings.append(kwargs["result"])
        return SimpleNamespace(status="recorded", publication_status="not_requested", publication_errors=[], published_case_path=None)

    monkeypatch.setattr(RunLifecycleService, "context", staticmethod(allocate_context))
    result = await DynamicExecutionService(agent=ContextAgent(settings), recording_service=SimpleNamespace(record=make_recording)).execute(
        DynamicExecutionRequest(task=Task(description="Observe one allocated Run"), settings=settings, record=record)
    )

    assert len(allocated) == len(received) == 1
    assert allocated[0].capture_action_before is False
    assert received[0].capture_action_before is False
    assert received[0] == allocated[0]
    assert received[0].run_dir is allocated[0].run_dir
    assert received[0].provenance is allocated[0].provenance
    assert received[0].run_id == result.task_result.report.run_id
    run_dir = settings.output.runs_dir / result.task_result.report.run_id
    assert received[0].run_dir == run_dir
    assert (run_dir / "evidence-manifest.json").is_file()
    assert load_run_metadata(run_dir).artifacts.evidence_manifest == "evidence-manifest.json"
    assert len(recordings) == int(record)
    assert len(list(settings.output.runs_dir.glob("*/run.json"))) == 1


@pytest.mark.parametrize("callback_fails", [False, True])
@pytest.mark.parametrize("status", ["success", "failed"])
async def test_report_callback_cannot_mutate_authoritative_result(tmp_path: Path, callback_fails: bool, status: str) -> None:
    settings = _settings(tmp_path)
    recorded = []

    def mutate(result):
        result.status = "success" if status == "failed" else "failed"
        result.verification.summary = "mutated"
        result.verification.status = "success" if status == "failed" else "failed"
        result.steps.append(object())
        result.report.path = tmp_path / "wrong-report.md"
        if callback_fails:
            raise RuntimeError("callback failure")

    def record(**kwargs):
        recorded.append(kwargs["result"].model_copy(deep=True))
        return SimpleNamespace(status="recorded", publication_status="not_requested", publication_errors=[], published_case_path=None)

    result = await DynamicExecutionService(agent=_Agent(settings, status=status), recording_service=SimpleNamespace(record=record)).execute(
        DynamicExecutionRequest(task=Task(id="task", description="Task"), settings=settings, record=True, report_coordinator=mutate)
    )
    for actual in [result.task_result, *recorded]:
        assert actual.status == status
        assert actual.verification.status == status
        assert actual.verification.summary == "Execution evidence reviewed."
        assert actual.steps == []
        assert actual.report.path.name == "report.md"
    assert len(recorded) == 1
    directory = settings.output.runs_dir / result.task_result.report.run_id
    assert load_run_metadata(directory).status == status


@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize("requires_web_search_evidence", [False, True])
async def test_execution_finalizes_agent_error_or_cancellation_and_preserves_exception(tmp_path: Path, cancelled: bool, requires_web_search_evidence: bool) -> None:
    settings = _settings(tmp_path)
    error = asyncio.CancelledError() if cancelled else RuntimeError("primary failure")
    agent = _Agent(settings, error=error)
    with pytest.raises(asyncio.CancelledError if cancelled else ToolExecutionError) as failure:
        await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings, requires_web_search_evidence=requires_web_search_evidence))
    assert (failure.value if cancelled else failure.value.__cause__) is error
    assert load_run_metadata(settings.output.runs_dir / agent.run_ids[0]).status == ("cancelled" if cancelled else "error")


async def test_execution_error_freezes_steps_recovered_from_deep_evidence_journal(tmp_path: Path) -> None:
    from fsq_agent.core import StepRunner
    from fsq_agent.models import HarnessActionResult, HarnessContext

    settings = _settings(tmp_path)

    class Harness:
        def get_context(self):
            return HarnessContext(platform="web")

        def before_action(self, step, context):
            pass

        def invoke_action(self, step, context):
            output = {"attributes": {"value": "A"}}
            for _ in range(10):
                output = {"children": [output]}
            return HarnessActionResult(status="passed", action_name=step.action_name, output={"snapshot": output})

        def after_action(self, step, context, result):
            pass

        def classify_error(self, error, phase, step):
            return "harness_error"

    class FailingAfterEvidenceAgent(_Agent):
        async def run_in_context(self, task, context, event_sink=None, *, evidence_sink, **kwargs):
            self.run_ids.append(context.run_id)
            StepRunner(Harness(), evidence_sink=evidence_sink).run_step(
                context.run_id,
                ExecutableStep(step_id="deep-observation", kind="observation", action_name="ui_snapshot", params={}),
            )
            raise RuntimeError("failure after durable evidence")

    agent = FailingAfterEvidenceAgent(settings)

    with pytest.raises(ToolExecutionError):
        await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings))

    run_dir = settings.output.runs_dir / agent.run_ids[0]
    frozen = json.loads((run_dir / "execution-result.json").read_text())
    assert frozen["counts"]["total"] == 1
    assert frozen["counts"]["passed"] == 1


@pytest.mark.parametrize("before_allocation", [False, True])
async def test_execution_callback_cancellation_has_owned_lifecycle(tmp_path: Path, before_allocation: bool) -> None:
    settings = _settings(tmp_path)
    agent = _Agent(settings)
    calls = []

    def check_cancelled() -> None:
        calls.append(True)
        if before_allocation or len(calls) == 2:
            raise RuntimeError("transport cancellation")

    with pytest.raises(RuntimeError, match="transport cancellation"):
        await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings, cancellation_check=check_cancelled))
    if before_allocation:
        assert not agent.run_ids
        assert not settings.output.runs_dir.exists()
    else:
        assert load_run_metadata(settings.output.runs_dir / agent.run_ids[0]).status == "cancelled"


async def test_execution_rejects_mismatched_task_identity(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    agent = _Agent(settings, wrong_id=True)
    with pytest.raises(ToolExecutionError) as failure:
        await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings))
    assert isinstance(failure.value.__cause__, ValueError)
    assert load_run_metadata(settings.output.runs_dir / agent.run_ids[0]).status == "error"


@pytest.mark.parametrize("event_type", ["action_result", "step_error", "phase_finish"])
@pytest.mark.parametrize("cancelled", [False, True])
async def test_journal_phase_failure_keeps_primary_cancellation_and_run_identity(tmp_path, monkeypatch, caplog, event_type, cancelled):
    from fsq_agent.core import EvidenceRecorder, StepRunner
    from fsq_agent.models import HarnessActionResult, HarnessContext

    settings = _settings(tmp_path)
    primary = asyncio.CancelledError("primary cancellation")
    disk_error = OSError("private journal error")
    invoked, cleanup = [], []
    original_record = EvidenceRecorder.record_event

    def record(recorder, event):
        if event.event_type == event_type and event.phase == "invoke":
            raise disk_error
        return original_record(recorder, event)

    monkeypatch.setattr(EvidenceRecorder, "record_event", record)

    class Harness:
        def get_context(self):
            return HarnessContext(platform="web")

        def before_action(self, step, context):
            pass

        def invoke_action(self, step, context):
            invoked.append(step.step_id)
            if cancelled:
                raise primary
            return HarnessActionResult(action_name=step.action_name, status="failed" if event_type == "step_error" else "passed")

        def classify_error(self, *args):
            return "cancelled" if cancelled else "action_error"

    class Agent(_Agent):
        async def run_in_context(self, task, context, event_sink=None, *, evidence_sink, **kwargs):
            self.run_ids.append(context.run_id)
            runner = StepRunner(Harness(), evidence_sink=evidence_sink)
            try:
                runner.run_step(context.run_id, ExecutableStep(step_id="one", kind="action", action_name="test", params={}))
            finally:
                cleanup.append(True)
                with pytest.raises(OSError, match="evidence is unavailable"):
                    runner.run_step(context.run_id, ExecutableStep(step_id="two", kind="action", action_name="test", params={}))

    agent = Agent(settings)
    with pytest.raises(asyncio.CancelledError if cancelled else ToolExecutionError) as raised:
        await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=Task(description="Test"), settings=settings))
    assert (raised.value if cancelled else raised.value.__cause__) is (primary if cancelled else disk_error)
    if cancelled:
        assert raised.value.run_id == agent.run_ids[0]
        assert raised.value.platform == "web"
        assert "Interrupted phase persistence failed (OSError)" in caplog.text
    assert len(invoked) == 1
    assert cleanup == [True]
    assert "private journal error" not in caplog.text
    assert load_run_metadata(settings.output.runs_dir / agent.run_ids[0]).status == ("cancelled" if cancelled else "error")


async def test_execution_initial_metadata_failure_prevents_agent_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    agent = _Agent(settings)

    def fail_allocation(**kwargs):
        raise OSError("initial metadata failure")

    monkeypatch.setattr("fsq_agent.execution.dynamic.allocate_run", fail_allocation)
    with pytest.raises(OSError, match="initial metadata failure"):
        await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings))
    assert agent.run_ids == []


async def test_execution_failure_finalization_does_not_mask_original_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.execution import dynamic

    settings = _settings(tmp_path)
    primary = RuntimeError("original agent failure")
    agent = _Agent(settings, error=primary)

    def fail_terminal(*args, **kwargs):
        raise OSError("secondary metadata failure")

    monkeypatch.setattr(dynamic.RunLifecycleService, "finalize", fail_terminal)
    with pytest.raises(ToolExecutionError) as failure:
        await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings))
    assert failure.value.__cause__ is primary


@pytest.mark.parametrize("failure_kind", ["none", "error", "cancelled"])
async def test_failed_heartbeat_preserves_local_primary_failure(tmp_path: Path, monkeypatch, caplog, failure_kind: str) -> None:
    settings = _settings(tmp_path)
    primary = asyncio.CancelledError("cancelled") if failure_kind == "cancelled" else RuntimeError("primary") if failure_kind == "error" else None
    heartbeat_finished = asyncio.Event()
    secondary = OSError("private heartbeat failure")

    async def heartbeat(run_dir):
        heartbeat_finished.set()
        raise secondary

    class WaitingAgent(_Agent):
        async def run_in_context(self, *args, **kwargs):
            await heartbeat_finished.wait()
            return await super().run_in_context(*args, **kwargs)

    monkeypatch.setattr(DynamicExecutionService, "_heartbeat", staticmethod(heartbeat))
    agent = WaitingAgent(settings, error=primary)
    try:
        raise ValueError("unrelated caller exception")  # noqa: TRY301 - reproduce an ambient handled exception.
    except ValueError:
        with pytest.raises(asyncio.CancelledError if failure_kind == "cancelled" else ToolExecutionError) as raised:
            await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings))
    assert (raised.value if failure_kind == "cancelled" else raised.value.__cause__) is (primary or secondary)
    if primary is not None:
        assert "Run heartbeat cleanup failed (OSError)" in caplog.text
        assert "private heartbeat failure" not in caplog.text


async def test_execution_terminal_metadata_failure_preserves_report_and_reports_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.execution import dynamic

    settings = _settings(tmp_path)
    agent = _Agent(settings)

    def fail_success(*args, **kwargs):
        raise OSError("terminal metadata failure")

    monkeypatch.setattr(dynamic.RunLifecycleService, "finalize", fail_success)
    with pytest.raises(ToolExecutionError) as failure:
        await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings))
    assert isinstance(failure.value.__cause__, OSError)
    directory = settings.output.runs_dir / agent.run_ids[0]
    assert (directory / "report.md").read_text(encoding="utf-8") == "Execution evidence reviewed."
    assert (directory / "execution-result.json").is_file()
    assert load_run_metadata(directory).status == "running"


def test_agent_has_no_execution_import_even_inside_functions() -> None:
    package = Path(__file__).parents[1] / "fsq_agent" / "agent"
    imports = []
    for path in package.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("fsq_agent.execution"):
                imports.append(f"{path.name}:{node.lineno}")
            if isinstance(node, ast.Import) and any(alias.name.startswith("fsq_agent.execution") for alias in node.names):
                imports.append(f"{path.name}:{node.lineno}")
    assert imports == []


async def test_dynamic_metadata_redacts_configured_values_before_truncation_and_slugging(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    private_value = "Private_Value_2026"
    settings.runtime_secrets.set_values({"TEST_ACCOUNT_PASSWORD": private_value})

    class SensitiveSummaryAgent(_Agent):
        async def run_in_context(self, task, context, event_sink=None, **kwargs):
            result = await super().run_in_context(task, context, event_sink, **kwargs)
            result.verification.summary = f"Observed {private_value} during the task."
            return result

    agent = SensitiveSummaryAgent(settings)
    source_id = "login-with-private-value-2026"
    task = Task(id=source_id, name="x" * 192 + private_value, description="Task")
    result = await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=task, settings=settings))
    directory = settings.output.runs_dir / result.task_result.report.run_id
    serialized = (directory / "run.json").read_text(encoding="utf-8")
    metadata = load_run_metadata(directory)
    assert private_value not in serialized
    assert "Private_" not in metadata.source.goal_summary
    assert "private-value-2026" not in directory.name
    assert metadata.source.goal_summary == "x" * 192 + "***"
    assert metadata.result.summary == "Observed *** during the task."
    assert task.id == source_id


@pytest.mark.parametrize("path_style", ["native", "posix", "escaped", "case_variant"])
async def test_dynamic_metadata_removes_absolute_workspace_paths(tmp_path: Path, path_style: str) -> None:
    workspace = tmp_path / "workspace folder"
    settings = _settings(workspace)
    root_text = str(workspace.resolve())
    if path_style == "posix":
        root_text = workspace.resolve().as_posix()
    elif path_style == "escaped":
        root_text = root_text.replace("\\", "\\\\")
    elif path_style == "case_variant" and workspace.drive:
        root_text = root_text.upper()

    class PathSummaryAgent(_Agent):
        async def run_in_context(self, task, context, event_sink=None, **kwargs):
            result = await super().run_in_context(task, context, event_sink, **kwargs)
            result.verification.summary = f"Read {root_text}/cases/input.yaml."
            return result

    agent = PathSummaryAgent(settings)
    task = Task(id="workspace-task", name=f"Inspect {root_text}", description="Task")
    result = await DynamicExecutionService(agent=agent).execute(DynamicExecutionRequest(task=task, settings=settings))
    metadata = load_run_metadata(settings.output.runs_dir / result.task_result.report.run_id)
    assert metadata.source.goal_summary == "Inspect <workspace>"
    assert metadata.result.summary == "Read <workspace>/cases/input.yaml."
    assert result.task_result.verification.summary == f"Read {root_text}/cases/input.yaml."


@pytest.mark.parametrize(("report_format", "filename"), [("markdown", "report.md"), ("json", "report-fallback.json"), ("html", "report.html")])
async def test_dynamic_report_index_respects_declared_format(tmp_path: Path, monkeypatch, report_format: str, filename: str) -> None:
    settings = _settings(tmp_path)

    def generate(reporter, run_id, task, results, verification):
        report = settings.output.runs_dir / run_id / filename
        report.write_text("report content", encoding="utf-8")
        if report_format == "markdown":
            report.with_suffix(".json").write_text("{}", encoding="utf-8")
        return ReportArtifact(run_id=run_id, path=report, format=report_format)

    monkeypatch.setattr("fsq_agent.execution.dynamic.ReportGenerator.generate", generate)
    result = await DynamicExecutionService(agent=_Agent(settings)).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings))
    index = load_run_metadata(settings.output.runs_dir / result.task_result.report.run_id).artifacts
    assert index.report_markdown == (filename if report_format == "markdown" else None)
    assert index.html_report == (filename if report_format == "html" else None)
    assert index.report == ("report.json" if report_format == "markdown" else filename if report_format == "json" else "execution-result.json")


@pytest.mark.parametrize("status", ["success", "failed", "inconclusive"])
@pytest.mark.parametrize("summary_length", [2000, 2001, 5000])
async def test_dynamic_metadata_bounds_summary_without_changing_business_result(tmp_path: Path, status: str, summary_length: int) -> None:
    settings = _settings(tmp_path)
    summary = "v" * summary_length

    class LongSummaryAgent(_Agent):
        async def run_in_context(self, task, context, event_sink=None, **kwargs):
            result = await super().run_in_context(task, context, event_sink, **kwargs)
            result.verification.summary = summary
            return result

    result = await DynamicExecutionService(agent=LongSummaryAgent(settings, status=status)).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings))
    metadata = load_run_metadata(settings.output.runs_dir / result.task_result.report.run_id)
    assert metadata.status == status
    assert metadata.result.summary == summary[:2000]
    assert result.task_result.verification.summary == summary
    assert result.task_result.report.path.read_text(encoding="utf-8") == summary


@pytest.mark.parametrize("sensitive_kind", ["secret", "workspace"])
async def test_dynamic_summary_redacts_before_metadata_length_limit(tmp_path: Path, sensitive_kind: str) -> None:
    settings = _settings(tmp_path)
    private_value = "private-value-across-metadata-boundary"
    settings.runtime_secrets.set_values({"TEST_ACCOUNT_PASSWORD": private_value})
    sensitive_value = private_value if sensitive_kind == "secret" else str(tmp_path)
    replacement = "***" if sensitive_kind == "secret" else "<workspace>"
    summary = "v" * 1990 + sensitive_value + " result" * 100

    class BoundarySummaryAgent(_Agent):
        async def run_in_context(self, task, context, event_sink=None, **kwargs):
            result = await super().run_in_context(task, context, event_sink, **kwargs)
            result.verification.summary = summary
            return result

    result = await DynamicExecutionService(agent=BoundarySummaryAgent(settings)).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings))
    metadata = load_run_metadata(settings.output.runs_dir / result.task_result.report.run_id)
    assert metadata.status == "success"
    assert metadata.result.summary == ("v" * 1990 + replacement + " result" * 100)[:2000]
    assert result.task_result.verification.summary == summary


async def test_dynamic_run_ignores_registry_and_persists_unified_namespace(tmp_path: Path) -> None:
    settings = _settings(tmp_path / "different-directory-name")
    selected_root = tmp_path / "selected-config"
    settings.agent_runtime.user_config_root = selected_root
    selected_root.mkdir()
    document = selected_root / "config.yaml"
    legacy = b"version: 2\nprovider: null\nworkspaces: malformed\n"
    document.write_bytes(legacy)
    result = await DynamicExecutionService(agent=_Agent(settings)).execute(DynamicExecutionRequest(task=Task(description="Task"), settings=settings))
    metadata = load_run_metadata(settings.output.runs_dir / result.task_result.report.run_id)
    assert metadata.workspace == {"name": "quick-test"}
    assert document.read_bytes() == legacy


@pytest.mark.parametrize("claim", ["success", "failed"])
@pytest.mark.parametrize("independent", [None, "failed", "cancelled", "error", "evidence"])
async def test_incomplete_assertion_reconciles_every_dynamic_consumer(tmp_path, claim, independent):
    class Agent:
        async def run_in_context(self, task, context, event_sink=None, *, evidence_sink, **kwargs):
            visual = evidence_sink.allocate_step_identity(ExecutableStep(step_id="visual", action_name="assert_with_ai", kind="assertion"))
            evidence_sink.record_event(
                RunnerEvent(event_type="step_start", run_id=context.run_id, **visual.model_dump(include={"step_id", "source_step_id", "step_execution_id", "invocation_path", "attempt_index"}))
            )
            evidence_sink.record_step_result(
                RunnerStepResult(
                    step_id=visual.step_id,
                    source_step_id=visual.source_step_id,
                    step_execution_id=visual.step_execution_id,
                    invocation_path=visual.invocation_path,
                    action_name=visual.action_name,
                    kind="assertion",
                    status="incomplete",
                    action_status="incomplete",
                    metadata={"optional": True},
                    phase_reports=[
                        StepPhaseReport(
                            step_id=visual.step_id,
                            phase="invoke",
                            status="incomplete",
                            metadata={"harness_metadata": {"ai_assertion": {"outcome": "inconclusive", "passed": False, "error_code": "provider_unavailable"}}},
                        )
                    ],
                )
            )
            if independent in {"failed", "cancelled"}:
                step = evidence_sink.allocate_step_identity(ExecutableStep(step_id="independent", action_name="independent", kind="action"))
                evidence_sink.record_event(
                    RunnerEvent(event_type="step_start", run_id=context.run_id, **step.model_dump(include={"step_id", "source_step_id", "step_execution_id", "invocation_path", "attempt_index"}))
                )
                evidence_sink.record_step_result(
                    RunnerStepResult(
                        step_id=step.step_id,
                        source_step_id=step.source_step_id,
                        step_execution_id=step.step_execution_id,
                        invocation_path=step.invocation_path,
                        action_name=step.action_name,
                        status=independent,
                        failure_category="assertion_error" if independent == "failed" else None,
                    )
                )
            if independent == "evidence":
                step = evidence_sink.allocate_step_identity(ExecutableStep(step_id="capture", action_name="capture", kind="observation"))
                evidence_sink.record_event(
                    RunnerEvent(event_type="step_start", run_id=context.run_id, **step.model_dump(include={"step_id", "source_step_id", "step_execution_id", "invocation_path", "attempt_index"}))
                )
                evidence_sink.record_step_result(
                    RunnerStepResult(
                        step_id=step.step_id,
                        source_step_id=step.source_step_id,
                        step_execution_id=step.step_execution_id,
                        invocation_path=step.invocation_path,
                        action_name=step.action_name,
                        status="passed",
                        evidence_errors=[{"reason": "required_capture_missing"}],
                    )
                )
            return DynamicAgentOutcome(
                task=task, steps=[], verification=VerificationResult(status=claim, summary="Model claim"), errors=[{"message": "Independent infrastructure failure"}] if independent == "error" else []
            )

    settings = _settings(tmp_path)
    coordinated = []
    settings.harness.platform = "android"
    settings.output.runs_dir = tmp_path / ".fsq" / "runs" / "android"
    result = (
        await DynamicExecutionService(agent=Agent()).execute(DynamicExecutionRequest(task=Task(description="Check visual property"), settings=settings, report_coordinator=coordinated.append))
    ).task_result
    frozen = json.loads((settings.output.runs_dir / result.report.run_id / "execution-result.json").read_text())
    expected = "error" if independent == "evidence" else independent or "inconclusive"
    assert result.status == frozen["outcome"] == expected
    assert result.verification.status == frozen["verification"]["status"] == ("failed" if independent == "failed" else "inconclusive")
    assert coordinated[0].verification == result.verification
    assert "provider_unavailable" in " ".join(result.verification.diagnostics)
    assert "Model claim" not in result.verification.summary


@pytest.mark.parametrize("claim", ["success", "failed"])
async def test_real_android_unavailable_assertion_sequences_to_effective_dynamic_result(tmp_path, claim):
    from io import BytesIO

    from PIL import Image

    from fsq_agent._capability_bootstrap import build_capability_registry
    from fsq_agent.core import StepRunner, StepSequenceRunner
    from fsq_agent.core.evidence import ArtifactStore
    from fsq_agent.drivers.android._appium_connect import AppiumConnectAndroidDriver
    from fsq_agent.harnesses._android import AndroidHarness

    png = BytesIO()
    Image.new("RGB", (2, 2), "blue").save(png, format="PNG")
    screenshot_steps = []

    class OfflineDriver(AppiumConnectAndroidDriver):
        def context(self):
            return {"session_id": "fixture"}

        def _tap_on_impl(self, params=None):
            return {"status": "passed"}

        def ui_snapshot(self, params=None):
            return {"xml": "<hierarchy/>", "coverage": {"status": "complete"}}

        def screenshot(self, params=None):
            assert active_capture_step == "teardown", "Unavailable visual assertion must not capture pixels"
            screenshot_steps.append(active_capture_step)
            return png.getvalue()

    active_capture_step = None

    class ObservedHarness(AndroidHarness):
        def capture_artifact(self, kind, reason, context, step_id, phase):
            nonlocal active_capture_step
            previous = active_capture_step
            active_capture_step = step_id
            try:
                return super().capture_artifact(kind, reason, context, step_id, phase)
            finally:
                active_capture_step = previous

    class Agent:
        async def run_in_context(self, task, context, event_sink=None, *, evidence_sink, **kwargs):
            harness = ObservedHarness(driver=OfflineDriver(app_id="com.example"), artifact_store=ArtifactStore(evidence_sink.output_dir))
            registry = build_capability_registry(platform="android")
            runner = StepRunner(harness, capability_registry=registry, evidence_sink=evidence_sink)
            try:
                StepSequenceRunner(runner, evidence_sink).run_steps(
                    context.run_id,
                    [
                        ExecutableStep(
                            step_id="visual",
                            action_name="assert_with_ai",
                            kind="assertion",
                            params={"assertion": "The logo is blue", "surface": "appearance", "full_screen_reason": "Logo fills the screen"},
                            metadata={"optional": True},
                        ),
                        ExecutableStep(step_id="blocked", action_name="wait_ms", kind="action", params={"duration_ms": 1}),
                    ],
                    teardown_steps=[ExecutableStep(step_id="teardown", action_name="tap_on", kind="teardown", params={"target": "OK"})],
                )
                evidence_sink.write_manifest()
            finally:
                harness.close()
            return DynamicAgentOutcome(task=task, steps=[], verification=VerificationResult(status=claim, summary="Model claim"))

    settings = _settings(tmp_path)
    settings.harness.platform = "android"
    settings.output.runs_dir = tmp_path / ".fsq" / "runs" / "android"
    result = (await DynamicExecutionService(agent=Agent()).execute(DynamicExecutionRequest(task=Task(description="Check logo"), settings=settings))).task_result
    frozen = json.loads((settings.output.runs_dir / result.report.run_id / "execution-result.json").read_text())
    assert result.status == result.verification.status == frozen["outcome"] == frozen["verification"]["status"] == "inconclusive"
    assert frozen["counts"]["incomplete"] == 1
    assert frozen["counts"]["skipped"] == 1
    assert frozen["counts"]["passed"] == 1
    assert frozen["counts"]["failed"] == 0
    visual = next(step for step in frozen["steps"] if step["action_name"] == "assert_with_ai")
    blocked = next(step for step in frozen["steps"] if step["source_step_id"] == "blocked")
    assert blocked["blocked_by_step"] == visual["step_execution_id"]
    assert visual["status"] == "incomplete"
    assert visual["failure_category"] is None
    assert screenshot_steps
    assert set(screenshot_steps) == {"teardown"}
    assert not visual["evidence_errors"]
    assert "provider_unavailable" in " ".join(result.verification.diagnostics)
    assert result.report.path.read_text() == result.verification.summary


async def test_dynamic_execution_emits_terminal_run_completed_aligned_with_frozen_outcome(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fsq_agent.agent._core as agent_core
    from fsq_agent.agent import FsqAgent, Verifier
    from fsq_agent.observation import ExecutionLogger

    class _NoopSession:
        def close_sync(self) -> None:
            return None

    monkeypatch.setattr(agent_core, "refresh_model_provider_session", lambda _settings: _NoopSession())

    class _Knowledge:
        def load_for_task(self, _task):
            from fsq_agent.models import KnowledgeBundle

            return KnowledgeBundle(items={})

    class _Skills:
        def load(self, _cfg):
            return []

    class _Runtime:
        async def run_pre_plan(self, *_args, **_kwargs):
            from fsq_agent.models import GoalPrePlan

            return GoalPrePlan(key_actions=["Check visual"], verification_goal="Visual checked.")

        async def run_task(self, _task, _knowledge, _skills, _run_id, _emit, *, context=None, evidence_sink=None, **_kwargs):
            assert evidence_sink is not None
            step = evidence_sink.allocate_step_identity(ExecutableStep(step_id="visual", action_name="assert_with_ai", kind="assertion"))
            evidence_sink.record_event(
                RunnerEvent(event_type="step_start", run_id=_run_id, **step.model_dump(include={"step_id", "source_step_id", "step_execution_id", "invocation_path", "attempt_index"}))
            )
            evidence_sink.record_step_result(
                RunnerStepResult(
                    step_id=step.step_id,
                    step_execution_id=step.step_execution_id,
                    source_step_id=step.source_step_id,
                    invocation_path=step.invocation_path,
                    action_name=step.action_name,
                    kind="assertion",
                    status="incomplete",
                    action_status="incomplete",
                    phase_reports=[
                        StepPhaseReport(
                            step_id=step.step_id,
                            phase="invoke",
                            status="incomplete",
                            metadata={
                                "harness_metadata": {"ai_assertion": {"outcome": "inconclusive", "passed": False, "error_code": "provider_unavailable", "reason": "Visual evaluator unavailable"}}
                            },
                        )
                    ],
                )
            )
            return []

        async def run_verification(self, *_args, **_kwargs):
            from fsq_agent.models import StepResult

            return [
                StepResult(
                    step_id=1,
                    status="success",
                    actual_outcome='{"status":"success","summary":"Model prematurely claimed success","pre_plan":[],"plan_updates":[],"satisfied_criteria":["Visual checked."],"unmet_criteria":[],"evidence":[],"errors":[]}',
                    tool_name="agent_runtime.verifier",
                )
            ]

    settings = _settings(tmp_path)
    settings.agent_runtime.verification_enabled = True
    event_logger = ExecutionLogger(settings.output.runs_dir)
    fsq_agent = FsqAgent(settings, Verifier(), None, _Knowledge(), _Skills(), _Runtime(), event_logger)
    emitted_events = []

    result = (
        await DynamicExecutionService(agent=fsq_agent).execute(
            DynamicExecutionRequest(
                task=Task(description="Check visual", key_actions=["Check"], verification_goal="Visual checked."),
                settings=settings,
                event_sink=emitted_events.append,
            )
        )
    ).task_result

    run_dir = settings.output.runs_dir / result.report.run_id
    frozen = json.loads((run_dir / "execution-result.json").read_text(encoding="utf-8"))
    persisted_events = [json.loads(line) for line in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    completed_events = [event for event in emitted_events if event.type == "run_completed"]
    persisted_completed = [event for event in persisted_events if event["type"] == "run_completed"]

    assert frozen["outcome"] == "inconclusive"
    assert result.status == "inconclusive"
    assert len(completed_events) == 1
    assert len(persisted_completed) == 1
    assert completed_events[0].payload["status"] == "inconclusive"
    assert persisted_completed[0]["payload"]["status"] == "inconclusive"
    assert completed_events[0].message == frozen["summary"]
    assert "Visual assertion remains unverified" in completed_events[0].message


async def test_dynamic_execution_emits_terminal_run_completed_error_when_freeze_detects_evidence_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fsq_agent.agent._core as agent_core
    from fsq_agent.agent import FsqAgent, Verifier
    from fsq_agent.models import EvidenceArtifactRef, StepPhaseReport
    from fsq_agent.observation import ExecutionLogger

    class _NoopSession:
        def close_sync(self) -> None:
            return None

    monkeypatch.setattr(agent_core, "refresh_model_provider_session", lambda _settings: _NoopSession())

    class _Knowledge:
        def load_for_task(self, _task):
            from fsq_agent.models import KnowledgeBundle

            return KnowledgeBundle(items={})

    class _Skills:
        def load(self, _cfg):
            return []

    class _Runtime:
        async def run_pre_plan(self, *_args, **_kwargs):
            from fsq_agent.models import GoalPrePlan

            return GoalPrePlan(key_actions=["Verify page"], verification_goal="Page verified.")

        async def run_task(self, _task, _knowledge, _skills, _run_id, _emit, *, context=None, evidence_sink=None, **_kwargs):
            assert evidence_sink is not None
            step = evidence_sink.allocate_step_identity(ExecutableStep(step_id="final-check", action_name="assert_visible", kind="assertion"))
            evidence_sink.record_event(
                RunnerEvent(event_type="step_start", run_id=_run_id, **step.model_dump(include={"step_id", "source_step_id", "step_execution_id", "invocation_path", "attempt_index"}))
            )
            failed_ref = EvidenceArtifactRef(
                artifact_id="art-fail",
                kind="json",
                path=Path("artifacts/data/0001-failed.json"),
                availability="failed",
                unavailable_reason="screenshot failed",
                step_id=step.step_id,
                phase="finalize",
                metadata={"requested_kind": "screenshot"},
            )
            evidence_sink.record_step_result(
                RunnerStepResult(
                    step_id=step.step_id,
                    step_execution_id=step.step_execution_id,
                    source_step_id=step.source_step_id,
                    invocation_path=step.invocation_path,
                    action_name=step.action_name,
                    status="passed",
                    phase_reports=[
                        StepPhaseReport(step_id=step.step_id, phase="prepare", status="passed"),
                        StepPhaseReport(step_id=step.step_id, phase="invoke", status="passed"),
                        StepPhaseReport(step_id=step.step_id, phase="finalize", status="passed", artifact_refs=[failed_ref]),
                    ],
                    evidence_refs=[failed_ref.artifact_id],
                    evidence_errors=[{"phase": "finalize", "kind": "screenshot", "message": "screenshot failed"}],
                    metadata={"evidence_policy": {"capture_before": False, "capture_after": True, "artifact_kinds": ["screenshot"]}},
                )
            )
            return []

        async def run_verification(self, *_args, **_kwargs):
            from fsq_agent.models import StepResult

            return [
                StepResult(
                    step_id=1,
                    status="success",
                    actual_outcome='{"status":"success","summary":"Verifier claimed success","pre_plan":[],"plan_updates":[],"satisfied_criteria":["Page verified."],"unmet_criteria":[],"evidence":[],"errors":[]}',
                    tool_name="agent_runtime.verifier",
                )
            ]

    settings = _settings(tmp_path)
    settings.agent_runtime.verification_enabled = True
    event_logger = ExecutionLogger(settings.output.runs_dir)
    fsq_agent = FsqAgent(settings, Verifier(), None, _Knowledge(), _Skills(), _Runtime(), event_logger)
    emitted_events = []

    result = (
        await DynamicExecutionService(agent=fsq_agent).execute(
            DynamicExecutionRequest(
                task=Task(description="Verify page", key_actions=["Verify"], verification_goal="Page verified."),
                settings=settings,
                event_sink=emitted_events.append,
            )
        )
    ).task_result

    run_dir = settings.output.runs_dir / result.report.run_id
    frozen = json.loads((run_dir / "execution-result.json").read_text(encoding="utf-8"))
    completed_events = [event for event in emitted_events if event.type == "run_completed"]

    assert frozen["outcome"] == "error"
    assert result.status == "error"
    assert len(completed_events) == 1
    assert completed_events[0].payload["status"] == "error"
    assert completed_events[0].payload["verification_status"] == "success"
    assert completed_events[0].message == frozen["summary"]
    assert "required evidence" in completed_events[0].message
    assert "Verifier claimed success" not in completed_events[0].message
    assert completed_events[0].payload["exit_code"] == 5
    assert completed_events[0].payload["exit_reason"] == "internal_error"

    persisted_events = [json.loads(line) for line in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    persisted_completed = [event for event in persisted_events if event["type"] == "run_completed"]
    assert len(persisted_completed) == 1
    assert persisted_completed[0]["payload"]["exit_code"] == 5
    assert persisted_completed[0]["payload"]["exit_reason"] == "internal_error"


def test_terminal_exit_mapping_and_runs_logs_preserve_primary_failure_and_exit_cause(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from click.testing import CliRunner

    from fsq_agent.adapters.cli import main
    from fsq_agent.application import ReadRunLogsRequest, read_run_logs
    from fsq_agent.execution.dynamic import _terminal_exit_mapping

    assert _terminal_exit_mapping("failed") == (1, "case_failed")
    assert _terminal_exit_mapping("inconclusive") == (1, "inconclusive")
    assert _terminal_exit_mapping("error") == (5, "internal_error")
    assert _terminal_exit_mapping("cancelled") == (130, "interrupted")

    user_root = tmp_path / "user_cfg"
    run_dir = user_root / "quick-test" / ".fsq" / "runs" / "windows" / "run-fail-1"
    run_dir.mkdir(parents=True)
    (run_dir / "events.jsonl").write_text(
        json.dumps(
            {
                "run_id": "run-fail-1",
                "task_id": "task-1",
                "type": "run_completed",
                "title": "Execution completed",
                "message": "Step click_login failed.",
                "sequence": 1,
                "payload": {
                    "status": "failed",
                    "exit_code": 1,
                    "exit_reason": "case_failed",
                    "primary_failure": {"step_id": "step-001", "category": "action_error", "message": "Button not found"},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    logs = read_run_logs(ReadRunLogsRequest(run_id="run-fail-1", platform="windows", user_config_root=user_root))
    assert len(logs.events) == 1
    evt = logs.events[0]
    assert evt.exit_code == 1
    assert evt.exit_reason == "case_failed"
    assert evt.primary_failure == {"step_id": "step-001", "category": "action_error", "message": "Button not found"}

    monkeypatch.setattr("fsq_agent.adapters.cli._main.read_run_logs", lambda _req: logs)
    human_res = CliRunner().invoke(main, ["runs", "logs", "run-fail-1", "--platform", "windows"])
    assert human_res.exit_code == 0, human_res.output
    assert "exit=1(case_failed)" in human_res.output
    assert "failure=step-001/action_error" in human_res.output


async def test_execute_prepared_quick_test_start_failure_includes_stage_and_exception_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.application._quick_test_execution import execute_prepared_quick_test
    from fsq_agent.application.contracts import ApplicationError, QuickTestPrepareResult
    from fsq_agent.models import WebTarget

    settings = Settings(harness={"platform": "web"})
    settings.workspace.root_dir = tmp_path
    settings.output.runs_dir = tmp_path / ".fsq" / "runs" / "web"
    prepared = QuickTestPrepareResult(
        platform="web",
        target_id="chrome",
        target=WebTarget(browser_executable_path="chrome"),
        application="Chrome",
        settings=settings,
    )
    ready_cmd = type("Cmd", (), {"status": "ready"})()
    ready_diag = type("Diag", (), {"commands": type("Cmds", (), {"case_create": ready_cmd})()})()
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.diagnose_platform_settings", lambda _s: ready_diag)
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.validate_runtime_settings", lambda _s: None)

    def broken_agent_factory(_settings):
        raise RuntimeError("secret start detail")

    with pytest.raises(ApplicationError) as exc_info:
        await execute_prepared_quick_test(prepared, "Verify page", agent_factory=broken_agent_factory)
    assert exc_info.value.details == {"stage": "execution_start", "exception_type": "RuntimeError"}
    assert "secret start detail" not in exc_info.value.message
