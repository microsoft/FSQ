# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
from pathlib import Path

import pytest
import yaml

from fsq_agent.config._settings import Settings
from fsq_agent.execution import RecordingService
from fsq_agent.models import AndroidHarnessSettings, ConfigurationError, HarnessSettings, OutputSettings, ReportArtifact, RunEvent, RunnerEvent, Task, TaskResult, VerificationResult


def _write_event(path: Path, event: RunEvent) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(event.model_dump_json() + "\n")


@pytest.mark.parametrize("defect", [None, "digest", "command", "header", "manifest", "link", "unsanitized"])
def test_recovered_publication_binds_saved_bytes_to_original_run(tmp_path, defect):
    import hashlib

    from fsq_agent.execution import RunLifecycleService, RunSource, allocate_run, publish_recorded_case
    from fsq_agent.models import EvidenceBundle, RunnerStepResult

    root = tmp_path / "quick-test"
    run = allocate_run(workspace=root, workspace_name="quick-test", platform="windows", source_id="fixture", mode="explore", source=RunSource(kind="goal", goal_summary="Verify the fixture"))
    run_dir = root / ".fsq/runs/windows" / run.run_id
    candidate = run_dir / "recorded.fsq.yaml"
    common_header = b"schemaVersion: fsq.ai-test/v1\nname: original\nplatform: windows\n"
    commands = b"---\n- waitMs:\n    duration_ms: 1\n"
    original = common_header + b"appId: 'C:\\fsq_app\\fixture.exe'\n" + commands
    candidate.write_bytes(original)
    mapping = [{"command_index": 0, "source_step_id": "source-step", "step_execution_id": "execution-step", "invocation_path": ["root", "0"]}]
    recording = run_dir / "recording.json"
    recording.write_text(
        json.dumps(
            {
                "status": "recorded",
                "validation_status": "failed" if defect == "manifest" else "passed",
                "draft": False,
                "source_run_id": run.run_id,
                "source_status": "success",
                "command_mapping": mapping,
            }
        ),
        encoding="utf-8",
    )
    lifecycle = RunLifecycleService()
    step = RunnerStepResult(
        step_id="execution-step", source_step_id="other-step" if defect == "link" else "source-step", step_execution_id="execution-step", invocation_path=("root", "0"), status="passed"
    )
    frozen = lifecycle.freeze(
        run_dir,
        run,
        bundle=EvidenceBundle(bundle_id="fixture", run_id=run.run_id, completeness="complete", steps=[step]),
        verification=VerificationResult(status="success", summary="Passed"),
    )
    lifecycle.finalize(run_dir, run, execution_result=frozen)
    output = tmp_path / "project" / "fsq-tests" / "windows"
    source_digest = hashlib.sha256(original).hexdigest()
    sanitized = common_header + commands
    if defect == "command":
        sanitized = sanitized.replace(b"duration_ms: 1", b"duration_ms: 2")
    elif defect == "header":
        sanitized = sanitized.replace(b"name: original", b"name: changed")
    elif defect == "unsanitized":
        sanitized = original
    kwargs = {
        "platform": "windows",
        "case_name": "published",
        "candidate_path": candidate,
        "destination_directory": output,
        "publication_bytes": sanitized,
        "expected_candidate_sha256": ("0" * 64 if defect == "digest" else source_digest),
    }
    if defect is not None:
        with pytest.raises(ConfigurationError):
            publish_recorded_case(**kwargs)
        assert not output.exists()
        assert not (run_dir / "saved-cases").exists()
    else:
        path, outcome = publish_recorded_case(**kwargs)
        assert outcome == "created"
        content = path.read_bytes()
        assert b"fsq_app" not in content
        relation = json.loads((run_dir / "lineage.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        assert relation["candidate_digest"] == source_digest
        assert relation["case_digest"] == hashlib.sha256(content).hexdigest()
        assert relation["command_mapping"] == mapping
        assert (run_dir / relation["saved_snapshot_path"]).read_bytes() == content
    assert candidate.read_bytes() == original


def test_renamed_save_retains_both_digests_outside_candidate_yaml(tmp_path):
    import hashlib

    from fsq_agent.application import CaseSaveRequest, save_recorded_case

    run = tmp_path / "origin"
    run.mkdir()
    candidate = run / "recorded.fsq.yaml"
    candidate.write_text("schemaVersion: fsq.ai-test/v1\nname: original\nplatform: web\n---\n- waitMs:\n    duration_ms: 1\n")
    mapping = [{"command_index": 0, "source_step_id": "original-step", "step_execution_id": "executed-step", "invocation_path": ["agent", "1"]}]
    recording = run / "recording.json"
    recording.write_text(json.dumps({"source_run_id": "origin", "command_mapping": mapping, "draft": False}))
    before = candidate.read_bytes(), recording.read_bytes()
    request = CaseSaveRequest(candidate_path=candidate, destination_directory=tmp_path / "cases", platform="web", case_name="renamed")
    saved = save_recorded_case(request)
    assert saved.outcome == "created"
    relation = json.loads((run / "lineage.jsonl").read_text().splitlines()[-1])
    assert relation["candidate_digest"] == hashlib.sha256(before[0]).hexdigest()
    assert relation["case_digest"] == hashlib.sha256(saved.path.read_bytes()).hexdigest()
    assert relation["candidate_digest"] != relation["case_digest"]
    assert (run / relation["saved_snapshot_path"]).read_bytes() == saved.path.read_bytes()
    assert relation["command_mapping"] == mapping
    assert (candidate.read_bytes(), recording.read_bytes()) == before
    assert save_recorded_case(request).outcome == "unchanged"
    assert len((run / "lineage.jsonl").read_text().splitlines()) == 2


def _record_with_service(**kwargs):
    return RecordingService().record(**kwargs)


async def test_explore_renamed_save_and_real_strict_lifecycle_keep_execution_lineage(tmp_path):
    from fsq_agent._capability_bootstrap import build_capability_registry
    from fsq_agent.application import CaseSaveRequest, save_recorded_case
    from fsq_agent.case_dsl import FsqCaseLoader
    from fsq_agent.core import ArtifactStore, EvidenceRecorder, HarnessFactory, StepRunner
    from fsq_agent.execution import DynamicExecutionRequest, DynamicExecutionService
    from fsq_agent.execution.lifecycle import run_strict_lifecycle_case
    from fsq_agent.models import DynamicAgentOutcome, ExecutableStep, PostActionDelaySettings, RunReportExportOptions
    from fsq_agent.report import RunReportService

    settings = Settings(harness=HarnessSettings(platform="web"))
    settings.workspace.root_dir = tmp_path
    settings.output.runs_dir = tmp_path / ".fsq/runs/web"
    settings.cases.dir = tmp_path / "cases/web"
    registry = build_capability_registry(platform="web")

    def harness(run_dir):
        return HarnessFactory().create_harness(platform="web", harness_settings=settings.harness, artifact_store=ArtifactStore(run_dir))

    class Agent:
        async def run_in_context(self, task, context, event_sink=None, *, evidence_sink, cancellation_check=None):
            gateway = harness(context.run_dir)
            try:
                runner = StepRunner(gateway, capability_registry=registry, evidence_sink=evidence_sink, post_action_delay_seconds=PostActionDelaySettings(platform=0, common=0))
                observed = runner.run_step(context.run_id, ExecutableStep(step_id="wait", kind="action", action_name="waitMs", params={"duration_ms": 1}))
                assert observed.status == "passed"
                return DynamicAgentOutcome(task=task, steps=[], verification=VerificationResult(status="success", summary="Wait completed."))
            finally:
                gateway.close()

    explored = await DynamicExecutionService(agent=Agent()).execute(
        DynamicExecutionRequest(task=Task(description="Wait", planning_reference_kind="goal", planning_reference_text="Wait"), settings=settings, record=True)
    )
    assert explored.recording.status == "recorded"
    candidate = explored.recording.recorded_case_path
    before = candidate.read_bytes()
    saved = save_recorded_case(CaseSaveRequest(candidate_path=candidate, destination_directory=settings.cases.dir, platform="web", case_name="renamed-wait"))
    strict_dir = settings.output.runs_dir / "strict-renamed"
    gateway = harness(strict_dir)
    try:
        run_strict_lifecycle_case(
            case_path=saved.path,
            case=FsqCaseLoader().load_case(saved.path),
            settings=settings,
            harness=gateway,
            output_dir=strict_dir,
            run_id=strict_dir.name,
            registry=registry,
            registry_snapshot=registry.snapshot(),
            resolve_steps=lambda steps, _: steps,
            post_action_delay_seconds=PostActionDelaySettings(platform=0, common=0),
        )
    finally:
        gateway.close()
    service = RunReportService()
    origin = service.project(candidate.parent, normalized_evidence=EvidenceRecorder.recover_bundle(candidate.parent))
    combined = service.project(strict_dir, normalized_evidence=EvidenceRecorder.recover_bundle(strict_dir), baseline=origin, related_runs=[origin])
    assert combined.comparison["baseline_current"]["steps"][0]["status"] == "matched"
    assert combined.lineage["related_runs"][0]["run"]["run_id"] == candidate.parent.name
    assert service.export(combined, RunReportExportOptions(format="json", destination=tmp_path / "lineage.json")).path.is_file()
    assert candidate.read_bytes() == before


def _recordable_web_run(
    tmp_path: Path,
    *,
    planning_reference_kind: str = "goal",
    status: str = "success",
    replay_alias: str = "clickOn",
) -> tuple[Path, Task, TaskResult, Settings]:
    run_id = "goal-recording-run"
    run_dir = tmp_path / "runs" / run_id
    run_dir.mkdir(parents=True)
    task = Task(
        id="task-1",
        name="Search",
        description="Search the web",
        planning_reference_kind=planning_reference_kind,
        planning_reference_text="Search the web",
    )
    result = TaskResult(
        task_id=task.id,
        status=status,
        steps=[],
        verification=VerificationResult(status=status, summary=status),
        report=ReportArtifact(run_id=run_id, path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    settings = Settings(output=output_settings, harness=HarnessSettings(platform="web"))
    settings.cases.dir = tmp_path / "workspace" / "cases" / "web"
    events_path = run_dir / "events.jsonl"
    _write_event(
        events_path,
        RunEvent(
            run_id=run_id,
            task_id=task.id,
            type="tool_call_started",
            title="Tool call started",
            tool_name="click_on",
            tool_call_id="call-1",
            tool_arguments={"locator": {"role": "button", "name": "Search"}},
            payload={"tool_origin": "platform", "capability_name": "click_on", "replay": {"kind": "fsq_command", "alias": replay_alias}},
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id=run_id,
            task_id=task.id,
            type="tool_call_completed",
            title="Tool call completed",
            tool_name="click_on",
            tool_call_id="call-1",
            payload={
                "tool_origin": "platform",
                "capability_name": "click_on",
                "replay": {"kind": "fsq_command", "alias": replay_alias},
                "status": "passed",
            },
        ),
    )
    return run_dir, task, result, settings


def test_record_dynamic_run_writes_strict_yaml_with_runtime_secret_and_wait(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "recorded-run"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    task = Task(id="task-1", name="Login", description="Log in")
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id="recorded-run", path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    android_settings = AndroidHarnessSettings()
    android_settings.app_id = "com.example"
    settings = Settings(output=output_settings, harness=HarnessSettings(android=android_settings))

    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-run",
            task_id="task-1",
            type="tool_call_completed",
            title="Tool call completed",
            tool_name="wait_ms",
            payload={"tool_origin": "common", "replay": {"kind": "fsq_command", "alias": "waitMs"}, "duration_ms": 1, "reason": "settle"},
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-run",
            task_id="task-1",
            type="tool_call_started",
            title="Tool call started",
            tool_name="input_text",
            tool_call_id="call-1",
            tool_arguments={"text": "TEST_ACCOUNT_PASSWORD", "textType": "runtimeSecret", "target": "Password field"},
            payload={"tool_origin": "platform", "capability_name": "input_text", "replay": {"kind": "fsq_command", "alias": "inputText"}},
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-run",
            task_id="task-1",
            type="tool_call_completed",
            title="Tool call completed",
            tool_name="input_text",
            tool_call_id="call-1",
            payload={"tool_origin": "platform", "capability_name": "input_text", "replay": {"kind": "fsq_command", "alias": "inputText"}, "status": "passed"},
        ),
    )

    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings)

    assert recording.status == "recorded"
    assert recording.validation_status == "passed"
    docs = list(yaml.safe_load_all((run_dir / "recorded.fsq.yaml").read_text(encoding="utf-8")))
    assert json.loads((run_dir / "recording.json").read_text())["required_runtime_secret_names"] == ["TEST_ACCOUNT_PASSWORD"]
    assert docs[1] == [
        {"waitMs": {"duration_ms": 1, "reason": "settle"}},
        {"inputText": {"text": "TEST_ACCOUNT_PASSWORD", "textType": "runtimeSecret", "target": "Password field"}},
    ]
    manifest = json.loads((run_dir / "recording.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "recorded"
    assert manifest["command_count"] == 2


def test_record_dynamic_web_run_validates_against_web_registry(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "recorded-web-run"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    task = Task(id="task-1", name="Search", description="Search the web")
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id="recorded-web-run", path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    settings = Settings(output=output_settings, harness=HarnessSettings(platform="web"))

    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-web-run",
            task_id="task-1",
            type="tool_call_started",
            title="Tool call started",
            tool_name="click_on",
            tool_call_id="call-1",
            tool_arguments={"locator": {"role": "button", "name": "Search"}},
            payload={"tool_origin": "platform", "capability_name": "click_on", "replay": {"kind": "fsq_command", "alias": "clickOn"}},
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-web-run",
            task_id="task-1",
            type="tool_call_completed",
            title="Tool call completed",
            tool_name="click_on",
            tool_call_id="call-1",
            payload={"tool_origin": "platform", "capability_name": "click_on", "replay": {"kind": "fsq_command", "alias": "clickOn"}, "status": "passed"},
        ),
    )

    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings)

    assert recording.status == "recorded"
    assert recording.validation_status == "passed"
    docs = list(yaml.safe_load_all((run_dir / "recorded.fsq.yaml").read_text(encoding="utf-8")))
    assert docs[0]["platform"] == "web"
    assert "appId" not in docs[0]
    assert docs[1] == [{"clickOn": {"locator": {"role": "button", "name": "Search"}}}]


def test_record_dynamic_run_does_not_infer_replay_from_fsq_action_name(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "recorded-missing-replay-run"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    task = Task(id="task-1", name="Tap", description="Tap a target")
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id="recorded-missing-replay-run", path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    android_settings = AndroidHarnessSettings()
    android_settings.app_id = "com.example"
    settings = Settings(output=output_settings, harness=HarnessSettings(android=android_settings))

    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-missing-replay-run",
            task_id="task-1",
            type="tool_call_started",
            title="Tool call started",
            tool_name="tap_on",
            tool_call_id="call-1",
            tool_arguments={"target": "Login"},
            payload={"tool_origin": "platform", "capability_name": "tap_on", "fsq_action_name": "tapOn"},
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-missing-replay-run",
            task_id="task-1",
            type="tool_call_completed",
            title="Tool call completed",
            tool_name="tap_on",
            tool_call_id="call-1",
            payload={"tool_origin": "platform", "capability_name": "tap_on", "fsq_action_name": "tapOn", "status": "passed"},
        ),
    )

    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings)

    assert recording.status == "failed"
    assert not (run_dir / "recorded.fsq.yaml").exists()
    assert recording.skipped_tool_calls == ({"tool_name": "tap_on", "reason": "platform tool did not include fsq_command replay metadata"},)


@pytest.mark.parametrize(
    ("platform", "action", "action_alias", "params", "observation", "observation_alias", "observation_params"),
    [
        ("android", "tap_on", "tapOn", {"target": "Login"}, "ui_snapshot", "uiTree", {}),
        ("web", "start_browser", "startBrowser", {}, "inspect_with_ai", "inspectWithAI", {"prompt": "Read chart"}),
        ("windows", "launch_app", "launchApp", {}, "inspect_with_ai", "inspectWithAI", {"prompt": "Read chart"}),
    ],
)
def test_record_dynamic_run_skips_observation_capabilities(tmp_path: Path, platform, action, action_alias, params, observation, observation_alias, observation_params) -> None:
    run_dir = tmp_path / "runs" / "recorded-observation-run"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    task = Task(id="task-1", name="Tap and observe", description="Tap then inspect UI tree")
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id="recorded-observation-run", path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    android_settings = AndroidHarnessSettings()
    android_settings.app_id = "com.example"
    settings = Settings(output=output_settings, harness=HarnessSettings(platform=platform, android=android_settings))

    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-observation-run",
            task_id="task-1",
            type="tool_call_started",
            title="Tool call started",
            tool_name=action,
            tool_call_id="call-1",
            tool_arguments=params,
            payload={
                "tool_origin": "platform",
                "capability_name": action,
                "step_kind": "action",
                "replay": {"kind": "fsq_command", "alias": action_alias},
            },
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-observation-run",
            task_id="task-1",
            type="tool_call_completed",
            title="Tool call completed",
            tool_name=action,
            tool_call_id="call-1",
            payload={
                "tool_origin": "platform",
                "capability_name": action,
                "step_kind": "action",
                "replay": {"kind": "fsq_command", "alias": action_alias},
                "status": "passed",
            },
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-observation-run",
            task_id="task-1",
            type="tool_call_started",
            title="Tool call started",
            tool_name=observation,
            tool_call_id="call-2",
            tool_arguments=observation_params,
            payload={
                "tool_origin": "platform",
                "capability_name": observation,
                "step_kind": "observation",
                "replay": {"kind": "fsq_command", "alias": observation_alias},
            },
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-observation-run",
            task_id="task-1",
            type="tool_call_completed",
            title="Tool call completed",
            tool_name=observation,
            tool_call_id="call-2",
            payload={
                "tool_origin": "platform",
                "capability_name": observation,
                "step_kind": "observation",
                "replay": {"kind": "fsq_command", "alias": observation_alias},
                "status": "passed",
            },
        ),
    )

    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings)

    assert recording.status == "recorded"
    docs = list(yaml.safe_load_all((run_dir / "recorded.fsq.yaml").read_text(encoding="utf-8")))
    assert list(recording.warnings) == []
    assert docs[1] == [{action_alias: params}]
    assert recording.skipped_tool_calls == ({"tool_name": observation, "reason": "observation tool is not recorded"},)
    manifest = json.loads((run_dir / "recording.json").read_text(encoding="utf-8"))
    assert manifest["warnings"] == []
    assert manifest["skipped_tool_calls"] == [{"tool_name": observation, "reason": "observation tool is not recorded"}]


def test_record_dynamic_android_tap_at_rejects_absolute_coordinates_without_publishing(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "recorded-tap-at-run"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    task = Task(id="task-1", name="Tap coordinate", description="Tap a coordinate", planning_reference_kind="goal", planning_reference_text="Tap a coordinate")
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id="recorded-tap-at-run", path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    android_settings = AndroidHarnessSettings()
    android_settings.app_id = "com.example"
    settings = Settings(output=output_settings, harness=HarnessSettings(android=android_settings))

    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-tap-at-run",
            task_id="task-1",
            type="tool_call_started",
            title="Tool call started",
            tool_name="tap_at",
            tool_call_id="call-1",
            tool_arguments={"point": {"x": 100, "y": 200}},
            payload={"tool_origin": "platform", "capability_name": "tap_at", "replay": {"kind": "fsq_command", "alias": "tapAt"}},
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-tap-at-run",
            task_id="task-1",
            type="tool_call_completed",
            title="Tool call completed",
            tool_name="tap_at",
            tool_call_id="call-1",
            payload={
                "tool_origin": "platform",
                "capability_name": "tap_at",
                "replay": {"kind": "fsq_command", "alias": "tapAt"},
                "status": "passed",
                "safe_replay_params": {
                    "point": {"x": 100, "y": 200},
                    "reference_screen_size": {"width": 1080, "height": 2400},
                },
            },
        ),
    )

    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings, publication_directory=tmp_path / "cases")

    assert recording.status == "failed"
    assert recording.validation_status == "failed"
    assert recording.recorded_case_path is None
    assert recording.published_case_path is None
    assert recording.publication_outcome == "failed"
    assert not (run_dir / "recorded.fsq.yaml").exists()
    assert not (tmp_path / "cases").exists()
    assert "recording.absolute_coordinates_unsupported" in recording.warnings
    assert result.status == "success"


def test_record_dynamic_android_point_swipe_rejects_absolute_coordinates_without_publishing(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "recorded-swipe-run"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    task = Task(id="task-1", name="Swipe coordinate", description="Swipe by coordinates", planning_reference_kind="goal", planning_reference_text="Swipe by coordinates")
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id="recorded-swipe-run", path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    android_settings = AndroidHarnessSettings()
    android_settings.app_id = "com.example"
    settings = Settings(output=output_settings, harness=HarnessSettings(android=android_settings))

    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-swipe-run",
            task_id="task-1",
            type="tool_call_started",
            title="Tool call started",
            tool_name="swipe",
            tool_call_id="call-1",
            tool_arguments={"start": {"x": 800, "y": 1900}, "end": {"x": 200, "y": 1900}, "duration": 1000},
            payload={"tool_origin": "platform", "capability_name": "swipe", "replay": {"kind": "fsq_command", "alias": "swipe"}},
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id="recorded-swipe-run",
            task_id="task-1",
            type="tool_call_completed",
            title="Tool call completed",
            tool_name="swipe",
            tool_call_id="call-1",
            payload={
                "tool_origin": "platform",
                "capability_name": "swipe",
                "replay": {"kind": "fsq_command", "alias": "swipe"},
                "status": "passed",
                "safe_replay_params": {
                    "start": {"x": 800, "y": 1900},
                    "end": {"x": 200, "y": 1900},
                    "duration": 1000,
                    "reference_screen_size": {"width": 1080, "height": 2400},
                },
            },
        ),
    )

    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings, publication_directory=tmp_path / "cases")

    assert recording.status == "failed"
    assert recording.recorded_case_path is None
    assert recording.published_case_path is None
    assert not (run_dir / "recorded.fsq.yaml").exists()
    assert "recording.absolute_coordinates_unsupported" in recording.warnings
    manifest = json.loads((run_dir / "recording.json").read_text(encoding="utf-8"))
    assert manifest["coordinate_violations"]


@pytest.mark.parametrize(
    ("platform", "alias", "params"),
    [
        ("windows", "clickOn", {"target": "Settings", "point": {"x": 1383, "y": 773}, "button": "left", "double": False}),
        ("windows", "dragTo", {"source": {"point": {"x": 10, "y": 20}}, "destination": {"locator": {"title": "Drop"}}}),
        ("windows", "dragTo", {"source": {"locator": {"title": "Item"}}, "destination": {"point": {"x": 300, "y": 400}}}),
        ("macos", "clickOn", {"locator": {"title": "Settings", "point": {"x": 42, "y": 88}}}),
        ("macos", "typeText", {"text": "hello", "point": {"x": 50, "y": 60}}),
        ("ios", "tapAt", {"point": {"x": 120, "y": 240}}),
        ("ios", "swipe", {"start": {"x": 100, "y": 500}, "end": {"x": 100, "y": 100}}),
        ("web", "assertWithAI", {"prompt": "Check badge", "region": {"kind": "image_rect", "rect": {"left": 10, "top": 20, "right": 110, "bottom": 120}}}),
    ],
)
def test_record_dynamic_rejects_absolute_coordinates_across_all_platforms(tmp_path: Path, platform: str, alias: str, params: dict) -> None:
    run_dir = tmp_path / "runs" / f"coord-{platform}-{alias}"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    task = Task(id="task-1", name="Coord goal", description="Coord goal", planning_reference_kind="goal", planning_reference_text="Coord goal")
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id=run_dir.name, path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    settings = Settings(output=output_settings, harness=HarnessSettings(platform=platform))

    _write_event(
        events_path,
        RunEvent(
            run_id=run_dir.name,
            task_id="task-1",
            type="tool_call_started",
            title="Tool call started",
            tool_name=alias,
            tool_call_id="call-1",
            tool_arguments=params,
            payload={"tool_origin": "platform", "capability_name": alias, "replay": {"kind": "fsq_command", "alias": alias}},
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id=run_dir.name,
            task_id="task-1",
            type="tool_call_completed",
            title="Tool call completed",
            tool_name=alias,
            tool_call_id="call-1",
            payload={
                "tool_origin": "platform",
                "capability_name": alias,
                "replay": {"kind": "fsq_command", "alias": alias},
                "status": "passed",
                "safe_replay_params": params,
            },
        ),
    )

    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings, publication_directory=tmp_path / "cases")
    assert recording.status == "failed"
    assert recording.recorded_case_path is None
    assert recording.published_case_path is None
    assert not (run_dir / "recorded.fsq.yaml").exists()
    assert "recording.absolute_coordinates_unsupported" in recording.warnings


def test_record_dynamic_windows_locator_and_assertions_still_publish(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "win-locator-ok"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    task = Task(id="task-1", name="Edge about", description="Open Edge about", planning_reference_kind="goal", planning_reference_text="Open Edge about")
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id=run_dir.name, path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    settings = Settings(output=output_settings, harness=HarnessSettings(platform="windows"))
    literal_locator = {"title": "Progress [1] - 25%", "control_type": "MenuItem"}
    regex_locator = {"title_re": r" Progress \[(?P<job>\d+)\] - \d+% ", "control_type": "MenuItem"}
    order_params = {"elements": [{"locator": literal_locator}, {"locator": regex_locator}], "direction": "horizontal", "expected_order": [1, 0], "tolerance": 2}
    events = [
        ("call-1", "click_on", "clickOn", {"locator": literal_locator}),
        ("call-2", "click_on", "clickOn", {"locator": regex_locator}),
        (
            "call-3",
            "assert_with_ai",
            "assertWithAI",
            {"assertion": "Verify About Microsoft Edge version is visible", "surface": "appearance", "full_screen_reason": "Verify whole-window About section"},
        ),
        ("call-4", "assert_elements_order", "assertElementsOrder", order_params),
    ]
    for call_id, tool_name, alias, params in events:
        _write_event(
            events_path,
            RunEvent(
                run_id=run_dir.name,
                task_id="task-1",
                type="tool_call_started",
                title="Tool call started",
                tool_name=tool_name,
                tool_call_id=call_id,
                tool_arguments=params,
                payload={"tool_origin": "platform", "capability_name": tool_name, "replay": {"kind": "fsq_command", "alias": alias}},
            ),
        )
        _write_event(
            events_path,
            RunEvent(
                run_id=run_dir.name,
                task_id="task-1",
                type="tool_call_completed",
                title="Tool call completed",
                tool_name=tool_name,
                tool_call_id=call_id,
                payload={
                    "tool_origin": "platform",
                    "capability_name": tool_name,
                    "replay": {"kind": "fsq_command", "alias": alias},
                    "status": "passed",
                    "safe_replay_params": params,
                },
            ),
        )
    pub_dir = tmp_path / "published"
    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings, publication_directory=pub_dir, windows_preset_id="edge")
    assert recording.status == "recorded"
    assert recording.published_case_path is not None
    assert recording.published_case_path.is_file()
    metadata, commands = yaml.safe_load_all(recording.published_case_path.read_text(encoding="utf-8"))
    assert metadata["schemaVersion"] == "fsq.ai-test/v1"
    assert commands[:2] == [{"clickOn": {"locator": literal_locator}}, {"clickOn": {"locator": regex_locator}}]
    assert commands[-1] == {"assertElementsOrder": {**order_params, "require_all": True}}


def test_record_dynamic_windows_locator_with_anchor_publishes_cleanly(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "win-anchor-ok"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    task = Task(id="task-1", name="Anchored actions", description="Click and drag anchored areas", planning_reference_kind="goal", planning_reference_text="Anchored actions")
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id=run_dir.name, path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    settings = Settings(output=output_settings, harness=HarnessSettings(platform="windows"))
    events = [
        ("call-1", "right_click_on", "rightClickOn", {"locator": {"automation_id": "ItemsView", "control_type": "List"}, "anchor": {"x": 0.85, "y": 0.9}}),
        ("call-2", "click_on", "clickOn", {"locator": {"title": "Canvas", "control_type": "Pane"}, "anchor": {"x": 0.25, "y": 0.5}}),
        (
            "call-3",
            "drag_to",
            "dragTo",
            {
                "target": "Drag across canvas",
                "source": {"locator": {"title": "Canvas", "control_type": "Pane"}, "anchor": {"x": 0.1, "y": 0.2}},
                "destination": {"locator": {"title": "Canvas", "control_type": "Pane"}, "anchor": {"x": 0.9, "y": 0.8}},
            },
        ),
    ]
    for call_id, tool_name, alias, params in events:
        _write_event(
            events_path,
            RunEvent(
                run_id=run_dir.name,
                task_id="task-1",
                type="tool_call_started",
                title="Tool call started",
                tool_name=tool_name,
                tool_call_id=call_id,
                tool_arguments=params,
                payload={"tool_origin": "platform", "capability_name": tool_name, "replay": {"kind": "fsq_command", "alias": alias}},
            ),
        )
        _write_event(
            events_path,
            RunEvent(
                run_id=run_dir.name,
                task_id="task-1",
                type="tool_call_completed",
                title="Tool call completed",
                tool_name=tool_name,
                tool_call_id=call_id,
                payload={
                    "tool_origin": "platform",
                    "capability_name": tool_name,
                    "replay": {"kind": "fsq_command", "alias": alias},
                    "status": "passed",
                    "safe_replay_params": params,
                },
            ),
        )
    pub_dir = tmp_path / "published"
    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings, publication_directory=pub_dir, windows_preset_id="edge")
    assert recording.status == "recorded"
    assert recording.warnings == ()
    assert recording.published_case_path is not None
    assert recording.published_case_path.is_file()
    metadata, commands = yaml.safe_load_all(recording.published_case_path.read_text(encoding="utf-8"))
    assert metadata["schemaVersion"] == "fsq.ai-test/v1"
    assert commands == [
        {"rightClickOn": {"locator": {"automation_id": "ItemsView", "control_type": "List"}, "anchor": {"x": 0.85, "y": 0.9}}},
        {"clickOn": {"locator": {"title": "Canvas", "control_type": "Pane"}, "anchor": {"x": 0.25, "y": 0.5}}},
        {
            "dragTo": {
                "target": "Drag across canvas",
                "source": {"locator": {"title": "Canvas", "control_type": "Pane"}, "anchor": {"x": 0.1, "y": 0.2}},
                "destination": {"locator": {"title": "Canvas", "control_type": "Pane"}, "anchor": {"x": 0.9, "y": 0.8}},
                "mouse_button": "left",
            }
        },
    ]


def test_record_and_replay_web_locator_with_anchor_passes_through_cleanly(tmp_path: Path) -> None:
    from fsq_agent._capability_bootstrap import build_capability_registry
    from fsq_agent.case_dsl import FsqCaseLoader, FsqExecutableStepAdapter

    run_dir = tmp_path / "runs" / "web-anchor-ok"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    task = Task(id="task-1", name="Web anchored actions", description="Click and hover anchored canvas areas", planning_reference_kind="goal", planning_reference_text="Web anchored actions")
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id=run_dir.name, path=run_dir / "report.md"),
    )
    output_settings = OutputSettings()
    output_settings.runs_dir = tmp_path / "runs"
    settings = Settings(output=output_settings, harness=HarnessSettings(platform="web"))
    events = [
        ("call-1", "click_on", "clickOn", {"locator": {"role": "region", "name": "Canvas"}, "anchor": {"x": 0.25, "y": 0.75}}),
        ("call-2", "hover_on", "hoverOn", {"locator": {"role": "region", "name": "Canvas"}, "anchor": {"x": 0.8, "y": 0.2}}),
    ]
    for call_id, tool_name, alias, params in events:
        _write_event(
            events_path,
            RunEvent(
                run_id=run_dir.name,
                task_id="task-1",
                type="tool_call_started",
                title="Tool call started",
                tool_name=tool_name,
                tool_call_id=call_id,
                tool_arguments=params,
                payload={"tool_origin": "platform", "capability_name": tool_name, "replay": {"kind": "fsq_command", "alias": alias}},
            ),
        )
        _write_event(
            events_path,
            RunEvent(
                run_id=run_dir.name,
                task_id="task-1",
                type="tool_call_completed",
                title="Tool call completed",
                tool_name=tool_name,
                tool_call_id=call_id,
                payload={
                    "tool_origin": "platform",
                    "capability_name": tool_name,
                    "replay": {"kind": "fsq_command", "alias": alias},
                    "status": "passed",
                    "safe_replay_params": params,
                },
            ),
        )
    pub_dir = tmp_path / "published"
    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings, publication_directory=pub_dir)
    assert recording.status == "recorded"
    assert recording.warnings == ()
    assert recording.published_case_path is not None
    assert recording.published_case_path.is_file()
    metadata, commands = yaml.safe_load_all(recording.published_case_path.read_text(encoding="utf-8"))
    assert metadata["schemaVersion"] == "fsq.ai-test/v1"
    assert metadata["platform"] == "web"
    assert commands == [
        {"clickOn": {"locator": {"role": "region", "name": "Canvas"}, "anchor": {"x": 0.25, "y": 0.75}}},
        {"hoverOn": {"locator": {"role": "region", "name": "Canvas"}, "anchor": {"x": 0.8, "y": 0.2}}},
    ]

    case = FsqCaseLoader().load_case(recording.published_case_path)
    steps = FsqExecutableStepAdapter(registry_snapshot=build_capability_registry(platform="web").snapshot()).to_executable_steps(case)
    assert [step.action_name for step in steps] == ["click_on", "hover_on"]
    assert steps[0].params == {"locator": {"role": "region", "name": "Canvas"}, "anchor": {"x": 0.25, "y": 0.75}}
    assert steps[1].params == {"locator": {"role": "region", "name": "Canvas"}, "anchor": {"x": 0.8, "y": 0.2}}


@pytest.mark.parametrize(
    ("platform", "canonical", "alias", "relative", "absolute"),
    [
        ("android", "double_tap_on", "doubleTapOn", {"locator": {"accessibilityId": "Photo"}, "anchor": {"x": 0.25, "y": 0.75}}, {"point": {"x": 8, "y": 9}}),
        ("ios", "double_tap_on", "doubleTapOn", {"locator": {"accessibility_id": "Photo"}, "anchor": {"x": 0.25, "y": 0.75}}, {"point": {"x": 8, "y": 9}}),
        (
            "macos",
            "drag_to",
            "dragTo",
            {"source": {"target": "Photo", "anchor": {"x": 0.25, "y": 0.75}}, "destination": {"offset": {"x": 12, "y": -3}}},
            {"source": {"locator": {"point": {"x": 8, "y": 9}}}, "destination": {"offset": {"x": 12, "y": -3}}},
        ),
    ],
)
@pytest.mark.parametrize("use_point", [False, True])
def test_record_and_strict_replay_appium_relative_pointer_actions(tmp_path, monkeypatch, platform, canonical, alias, relative, absolute, use_point):
    from io import BytesIO
    from types import SimpleNamespace

    from PIL import Image

    from fsq_agent._capability_bootstrap import build_capability_registry
    from fsq_agent.case_dsl import FsqCaseLoader, FsqExecutableStepAdapter
    from fsq_agent.core import ArtifactStore, EvidenceRecorder, StepRunner
    from fsq_agent.core.harness._android import AndroidHarness
    from fsq_agent.core.harness._appium_connect_android_driver import AppiumConnectAndroidDriver
    from fsq_agent.core.harness._appium_connect_ios_driver import AppiumConnectIOSDriver
    from fsq_agent.core.harness._appium_connect_macos_driver import AppiumConnectMacOSDriver
    from fsq_agent.core.harness._ios import IOSHarness
    from fsq_agent.core.harness._macos import MacOSHarness
    from fsq_agent.models import ExecutableStep, HarnessContext

    run_dir = tmp_path / "recorded"
    run_dir.mkdir()
    task = Task(id="pointer", description="Use the photo", planning_reference_kind="goal", planning_reference_text="Use the photo")
    result = TaskResult(
        task_id=task.id, status="success", steps=[], verification=VerificationResult(status="success", summary="ok"), report=ReportArtifact(run_id=run_dir.name, path=run_dir / "report.md")
    )
    if use_point and platform != "macos":
        canonical, alias = "tap_at", "tapAt"
    params = absolute if use_point else relative
    settings = Settings(harness=HarnessSettings(platform=platform))

    calls = []
    bounds = SimpleNamespace(x=10, y=20, width=20, height=20)
    element = SimpleNamespace(
        inspect=lambda **_: SimpleNamespace(attributes=[SimpleNamespace(state="value", value=bounds)]), double_click=lambda *, x_ratio, y_ratio, **_: calls.append((x_ratio, y_ratio))
    )
    with BytesIO() as png, Image.new("RGB", (2, 2)) as image:
        image.save(png, format="PNG")
        screenshot = png.getvalue()
    device = SimpleNamespace(
        display_size=lambda **_: SimpleNamespace(width=100, height=100),
        swipe_between=lambda *points, **_: calls.append(points),
        tap_at=lambda *points, **_: calls.append(points),
        take_screenshot=lambda **_: screenshot,
    )
    session = SimpleNamespace(element=lambda *args, **_: element, device=device, session_info=lambda: SimpleNamespace(state="active", appium_session_id="fixture"))
    harness_type, driver_type = {
        "android": (AndroidHarness, AppiumConnectAndroidDriver),
        "ios": (IOSHarness, AppiumConnectIOSDriver),
        "macos": (MacOSHarness, AppiumConnectMacOSDriver),
    }[platform]
    driver_kwargs = {"app_id": "com.example.photo"} if platform == "android" else {}
    harness = harness_type(driver_type(session=session, **driver_kwargs), artifact_store=ArtifactStore(run_dir))
    context = HarnessContext(platform=platform, session_id="fixture", screen_size=(100, 100))
    monkeypatch.setattr(harness, "get_context", lambda: context)
    registry = build_capability_registry(platform=platform)
    recorder = EvidenceRecorder(run_id=run_dir.name, output_dir=run_dir)
    try:
        runner = StepRunner(harness, capability_registry=registry, evidence_sink=recorder)
        explored = runner.run_step(run_dir.name, ExecutableStep(step_id="explore-pointer", action_name=canonical, kind="action", params=params))
        assert explored.status == "passed", explored.error_message
        recorder.write_manifest()
        recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings, publication_directory=tmp_path / "published")
        if use_point:
            assert "recording.absolute_coordinates_unsupported" in recording.warnings
            assert recording.recorded_case_path is None
            assert recording.published_case_path is None
            return

        path = recording.published_case_path
        assert recording.status == "recorded", recording
        assert path is not None
        header, commands = yaml.safe_load_all(path.read_text(encoding="utf-8"))
        assert header["platform"] == platform
        assert commands == [{alias: relative}]
        (step,) = FsqExecutableStepAdapter(registry_snapshot=registry.snapshot()).to_executable_steps(FsqCaseLoader().load_case(path))
        assert (step.action_name, step.params) == (canonical, relative)
        harness.artifact_store = ArtifactStore(tmp_path / "replayed")
        replayed = StepRunner(harness, capability_registry=registry).run_step("replayed", step)
        assert replayed.status == "passed", replayed.error_message
    finally:
        harness.close()
    expected = (15, 35, 27, 32) if platform == "macos" else (0.25, 0.75)
    assert calls == [expected, expected]


def test_publish_recorded_case_rejects_candidate_containing_absolute_point(tmp_path: Path) -> None:
    from fsq_agent.execution import publish_recorded_case
    from fsq_agent.models import ConfigurationError

    candidate = tmp_path / "recorded.fsq.yaml"
    candidate.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: bad-point\ndescription: bad\nplatform: windows\n---\n- clickOn:\n    target: Settings\n    point:\n      x: 1383\n      y: 773\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigurationError) as exc:
        publish_recorded_case(candidate_path=candidate, destination_directory=tmp_path / "out", platform="windows", case_name="edge-about")
    assert (exc.value.context or {}).get("code") == "recording.absolute_coordinates_unsupported"


def test_record_dynamic_goal_publishes_validated_case_to_platform_cases_dir(tmp_path: Path) -> None:
    run_dir, task, result, settings = _recordable_web_run(tmp_path)

    recording = _record_with_service(
        run_dir=run_dir,
        task=task,
        result=result,
        settings=settings,
        publication_directory=settings.cases.dir,
    )

    expected_path = settings.cases.dir / "case-5c6a5d06b26b468e9b799c1cfb18d9a54c183fcb368408f798977784af48a8d0.fsq.yaml"
    assert recording.status == "recorded"
    assert recording.validation_status == "passed"
    assert recording.published_case_path == expected_path
    assert expected_path.read_bytes() == (run_dir / "recorded.fsq.yaml").read_bytes()
    docs = list(yaml.safe_load_all(expected_path.read_text(encoding="utf-8")))
    assert docs[0]["name"] == recording.case_name
    assert docs[0]["description"] == "Search the web"
    manifest = json.loads((run_dir / "recording.json").read_text(encoding="utf-8"))
    assert manifest["published_case_path"] == str(expected_path)
    assert manifest["warnings"] == []


def test_record_dynamic_goal_keeps_validated_case_run_local_when_publication_is_disabled(tmp_path: Path) -> None:
    run_dir, task, result, settings = _recordable_web_run(tmp_path)

    recording = _record_with_service(
        run_dir=run_dir,
        task=task,
        result=result,
        settings=settings,
        publication_directory=None,
    )

    assert recording.status == "recorded"
    assert recording.validation_status == "passed"
    assert recording.recorded_case_path == run_dir / "recorded.fsq.yaml"
    assert recording.published_case_path is None
    assert recording.recorded_case_path.is_file()
    assert not settings.cases.dir.exists()
    manifest = json.loads((run_dir / "recording.json").read_text(encoding="utf-8"))
    assert manifest["published_case_path"] is None


def test_record_dynamic_goal_preserves_conflicting_case_with_valid_draft(tmp_path: Path) -> None:
    run_dir, task, result, settings = _recordable_web_run(tmp_path, status="failed")
    settings.cases.dir.mkdir(parents=True)
    published = settings.cases.dir / "stable.fsq.yaml"
    published.write_text("existing")
    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings, allow_failure=True, case_name="stable", publication_directory=settings.cases.dir)
    assert recording.status == "recorded"
    assert recording.draft is True
    assert recording.publication_outcome == "conflict"
    assert recording.published_case_path is None
    assert published.read_text() == "existing"
    assert recording.recorded_case_path.is_file()


@pytest.mark.parametrize("planning_reference_text", [None, "   "])
def test_record_dynamic_goal_falls_back_to_task_name_when_reference_is_blank(
    tmp_path: Path,
    planning_reference_text: str | None,
) -> None:
    run_dir, task, result, settings = _recordable_web_run(tmp_path)
    task = task.model_copy(update={"name": "Fallback goal", "planning_reference_text": planning_reference_text})

    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings)

    assert recording.status == "recorded"
    docs = list(yaml.safe_load_all((run_dir / "recorded.fsq.yaml").read_text(encoding="utf-8")))
    assert docs[0]["name"] == recording.case_name
    assert docs[0]["description"] == "Fallback goal"


def test_record_dynamic_goal_normalizes_nonblank_reference(tmp_path: Path) -> None:
    run_dir, task, result, settings = _recordable_web_run(tmp_path)
    task = task.model_copy(update={"planning_reference_text": "  Search   the\nweb  "})

    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings)

    assert recording.status == "recorded"
    docs = list(yaml.safe_load_all((run_dir / "recorded.fsq.yaml").read_text(encoding="utf-8")))
    assert docs[0]["description"] == "Search the web"


def test_record_dynamic_raw_case_does_not_publish(tmp_path: Path) -> None:
    run_dir, task, result, settings = _recordable_web_run(tmp_path, planning_reference_kind="raw_case")

    recording = _record_with_service(
        run_dir=run_dir,
        task=task,
        result=result,
        settings=settings,
        publication_directory=settings.cases.dir,
    )

    assert recording.status == "recorded"
    assert recording.published_case_path is None
    assert not settings.cases.dir.exists()
    docs = list(yaml.safe_load_all((run_dir / "recorded.fsq.yaml").read_text(encoding="utf-8")))
    assert docs[0]["name"] == recording.case_name
    assert docs[0]["description"] == task.description
    manifest = json.loads((run_dir / "recording.json").read_text(encoding="utf-8"))
    assert manifest["published_case_path"] is None


def test_record_dynamic_goal_does_not_publish_when_generated_case_validation_fails(tmp_path: Path, monkeypatch) -> None:
    run_dir, task, result, settings = _recordable_web_run(tmp_path)

    def fail_validation(*_args, **_kwargs):
        raise ConfigurationError("invalid generated case")

    monkeypatch.setattr("fsq_agent.execution.recording.FsqCaseSerializer.serialize", fail_validation)

    recording = _record_with_service(
        run_dir=run_dir,
        task=task,
        result=result,
        settings=settings,
        publication_directory=settings.cases.dir,
    )

    assert recording.status == "failed"
    assert recording.validation_status == "failed"
    assert recording.published_case_path is None
    assert not settings.cases.dir.exists()


def test_record_dynamic_goal_publication_failure_preserves_recording_and_existing_case(tmp_path: Path, monkeypatch) -> None:
    run_dir, task, result, settings = _recordable_web_run(tmp_path)
    published_path = settings.cases.dir / "case-5c6a5d06b26b468e9b799c1cfb18d9a54c183fcb368408f798977784af48a8d0.fsq.yaml"
    published_path.parent.mkdir(parents=True)
    published_path = published_path.with_name("unrelated.fsq.yaml")
    published_path.write_text("existing", encoding="utf-8")

    import os

    original_replace = os.replace

    def fail_replace(_source: Path, _destination: Path) -> None:
        if Path(_destination).parent == settings.cases.dir:
            raise OSError("replace failed")
        original_replace(_source, _destination)

    monkeypatch.setattr("fsq_agent.execution.recording.os.link", fail_replace)

    recording = _record_with_service(
        run_dir=run_dir,
        task=task,
        result=result,
        settings=settings,
        publication_directory=settings.cases.dir,
    )

    assert recording.status == "recorded"
    assert recording.validation_status == "passed"
    assert recording.published_case_path is None
    assert published_path.read_text(encoding="utf-8") == "existing"
    assert list(settings.cases.dir.iterdir()) == [published_path]
    assert any("publication" in warning.lower() for warning in recording.warnings)
    assert recording.publication_status == "failed"
    assert recording.publication_errors
    manifest = json.loads((run_dir / "recording.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "recorded"
    assert manifest["validation_status"] == "passed"
    assert manifest["published_case_path"] is None
    assert manifest["warnings"] == list(recording.warnings)


def test_same_actions_across_runs_have_identical_case_bytes(tmp_path: Path) -> None:
    first_dir, task, result, settings = _recordable_web_run(tmp_path)
    first = _record_with_service(run_dir=first_dir, task=task, result=result, settings=settings)
    second_dir = first_dir.with_name("different-run")
    second_dir.mkdir()
    (second_dir / "events.jsonl").write_bytes((first_dir / "events.jsonl").read_bytes().replace(b"goal-recording-run", b"different-run"))
    second_result = result.model_copy(update={"report": result.report.model_copy(update={"run_id": "different-run"})})
    second = _record_with_service(run_dir=second_dir, task=task.model_copy(update={"id": "other-task"}), result=second_result, settings=settings)
    assert first.recorded_case_path.read_bytes() == second.recorded_case_path.read_bytes()
    assert first.case_name == second.case_name
    assert "source_run_id" not in first.recorded_case_path.read_text()
    assert json.loads(second.recording_path.read_text())["source_run_id"] == "different-run"


def test_publication_rejection_preserves_candidate_and_metadata(tmp_path: Path) -> None:
    run_dir, task, result, settings = _recordable_web_run(tmp_path)
    settings.cases.dir.mkdir(parents=True)
    outside = tmp_path / "outside.fsq.yaml"
    outside.write_text("untouched")
    (settings.cases.dir / "stable.fsq.yaml").symlink_to(outside)
    recording = _record_with_service(run_dir=run_dir, task=task, result=result, settings=settings, case_name="stable", publication_directory=settings.cases.dir)
    assert recording.status == "recorded"
    assert recording.recorded_case_path.is_file()
    assert recording.publication_outcome == "failed"
    assert json.loads(recording.recording_path.read_text())["publication_outcome"] == "failed"
    assert outside.read_text() == "untouched"


@pytest.mark.parametrize("durable", [False, True])
def test_draft_retains_unresolved_visual_obligation_without_runtime_capture_args(tmp_path, durable):
    from fsq_agent.core import EvidenceRecorder
    from fsq_agent.models import ExecutableStep, RunnerStepResult, StepPhaseReport

    run = tmp_path / "runs" / "unverified"
    run.mkdir(parents=True)
    params = {"assertion": "The logo is blue", "surface": "appearance", "full_screen_reason": "The logo fills the screen"}
    assertion = {"outcome": "inconclusive", "passed": False, "error_code": "provider_unavailable", "capture": {"pointer_mapping_state": "unverified"}}
    replay = {"kind": "fsq_command", "alias": "assertWithAI"}
    if durable:
        recorder = EvidenceRecorder(run_id="unverified", output_dir=run)
        step = recorder.allocate_step_identity(ExecutableStep(step_id="visual", action_name="assert_with_ai", kind="assertion", params=params))
        recorder.record_event(
            RunnerEvent(event_type="step_start", run_id="unverified", **step.model_dump(include={"step_id", "source_step_id", "step_execution_id", "invocation_path", "attempt_index"}))
        )
        recorder.record_step_result(
            RunnerStepResult(
                step_id=step.step_id,
                source_step_id=step.source_step_id,
                step_execution_id=step.step_execution_id,
                invocation_path=step.invocation_path,
                action_name=step.action_name,
                kind="assertion",
                status="incomplete",
                phase_reports=[
                    StepPhaseReport(
                        step_id=step.step_id,
                        phase="invoke",
                        status="incomplete",
                        metadata={"step_kind": "assertion", "replay": replay, "safe_replay_params": params, "harness_metadata": {"ai_assertion": assertion}},
                    )
                ],
            )
        )
        recorder.write_manifest()
    else:
        _write_event(
            run / "events.jsonl",
            RunEvent(
                run_id="unverified",
                task_id="task",
                type="tool_call_started",
                title="Visual assertion",
                tool_name="assert_with_ai",
                tool_call_id="visual",
                tool_arguments=params,
                payload={"tool_origin": "platform", "step_kind": "assertion", "replay": replay},
            ),
        )
        _write_event(
            run / "events.jsonl",
            RunEvent(
                run_id="unverified",
                task_id="task",
                type="tool_call_completed",
                title="Unverified",
                tool_name="assert_with_ai",
                tool_call_id="visual",
                payload={
                    "tool_origin": "platform",
                    "step_kind": "assertion",
                    "status": "incomplete",
                    "replay": replay,
                    "safe_replay_params": params,
                    "result": {"metadata": {"harness_metadata": {"ai_assertion": assertion}}},
                },
            ),
        )
    result = TaskResult(
        task_id="task",
        status="inconclusive",
        steps=[],
        verification=VerificationResult(status="inconclusive", summary="Unverified"),
        report=ReportArtifact(run_id="unverified", path=run / "report.md"),
    )
    settings = Settings()
    settings.harness.platform = "android"
    recording = RecordingService().record(run_dir=run, task=Task(id="task", description="Check logo"), result=result, settings=settings, allow_failure=True, publication_directory=None)
    assert recording.status == "recorded"
    assert recording.draft is True
    assert list(yaml.safe_load_all(recording.recorded_case_path.read_text()))[1] == [{"assertWithAI": params}]
    metadata = json.loads((run / "recording.json").read_text())
    assert "unverified" in " ".join(metadata["warnings"]).lower()
    assert metadata["unverified_assertions"][0]["disposition"] == "unverified"
    assert metadata["unverified_assertions"][0]["ai_assertion"] == assertion


def test_record_dynamic_windows_sanitizes_volatile_browser_locators(tmp_path: Path) -> None:
    import re

    run_dir = tmp_path / "runs" / "win-sanitize-locators"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"

    recorded_steps = [
        (
            "click_on",
            "clickOn",
            {
                "locator": {
                    "control_type": "Edit",
                    "automation_id": "view_1017",
                    "title": "https://www.bing.com/search?q=fsq&zx=1797135579014",
                }
            },
        ),
        (
            "click_on",
            "clickOn",
            {
                "locator": {
                    "control_type": "Edit",
                    "automation_id": "custom_url_edit",
                    "title": "http://localhost:8080/app?token=abc",
                }
            },
        ),
        (
            "click_on",
            "clickOn",
            {
                "locator": {
                    "control_type": "Edit",
                    "automation_id": "view_1017",
                    "title": "Address and search bar",
                }
            },
        ),
        (
            "click_on",
            "clickOn",
            {
                "locator": {
                    "control_type": "TabItem",
                    "title_re": "^New tab - Memory usage: 142 MB.*",
                }
            },
        ),
        (
            "click_on",
            "clickOn",
            {
                "locator": {
                    "control_type": "TabItem",
                    "title": "New tab (1) - Memory usage: 98 MB",
                }
            },
        ),
        (
            "assert_elements_order",
            "assertElementsOrder",
            {
                "direction": "horizontal",
                "elements": [
                    {"locator": {"control_type": "TabItem", "title_re": "^Tab A - Memory usage.*"}},
                    {"locator": {"control_type": "Button", "title": "New tab"}},
                ],
            },
        ),
    ]
    for idx, (tool_name, alias, params) in enumerate(recorded_steps):
        _write_event(
            events_path,
            RunEvent(
                run_id="win-sanitize-locators",
                task_id="task-1",
                type="tool_call_started",
                title=f"Start {idx}",
                tool_name=tool_name,
                tool_call_id=f"call-{idx}",
                tool_arguments=params,
                payload={
                    "tool_origin": "platform",
                    "capability_name": tool_name,
                    "replay": {"kind": "fsq_command", "alias": alias},
                },
            ),
        )
        _write_event(
            events_path,
            RunEvent(
                run_id="win-sanitize-locators",
                task_id="task-1",
                type="tool_call_completed",
                title=f"Step {idx}",
                tool_name=tool_name,
                tool_call_id=f"call-{idx}",
                payload={
                    "tool_origin": "platform",
                    "capability_name": tool_name,
                    "step_kind": "assertion" if tool_name.startswith("assert_") else "action",
                    "status": "passed",
                    "replay": {"kind": "fsq_command", "alias": alias},
                    "safe_replay_params": params,
                    "result": {"status": "passed"},
                },
            ),
        )

    settings = Settings()
    settings.harness.platform = "windows"
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id="win-sanitize-locators", path=run_dir / "report.md"),
    )
    recording = _record_with_service(
        run_dir=run_dir,
        task=Task(id="task-1", description="Sanitize browser locators"),
        result=result,
        settings=settings,
        publication_directory=None,
    )
    assert recording.status == "recorded"
    assert recording.recorded_case_path is not None
    commands = list(yaml.safe_load_all(recording.recorded_case_path.read_text(encoding="utf-8")))[1]

    # 1. Edit view_1017 with https URL strips volatile title.
    assert commands[0] == {"clickOn": {"locator": {"control_type": "Edit", "automation_id": "view_1017"}}}
    # 2. Any Edit with automation_id and http URL strips volatile title.
    assert commands[1] == {"clickOn": {"locator": {"control_type": "Edit", "automation_id": "custom_url_edit"}}}
    # 3. Edit with non-URL title is preserved.
    assert commands[2] == {"clickOn": {"locator": {"control_type": "Edit", "automation_id": "view_1017", "title": "Address and search bar"}}}
    # 4. TabItem title_re strips ' - Memory usage...' tail.
    assert commands[3] == {"clickOn": {"locator": {"control_type": "TabItem", "title_re": "^New tab"}}}
    # 5. TabItem literal title containing ' - Memory usage' converts to escaped prefix title_re.
    tab_locator = commands[4]["clickOn"]["locator"]
    assert "title" not in tab_locator
    assert re.search(tab_locator["title_re"], "New tab (1) - Memory usage: 210 MB")
    assert re.search(tab_locator["title_re"], "New tab (1)")
    assert not re.search(tab_locator["title_re"], "Other tab")
    # 6. Nested elements[*].locator sanitized; unrelated Button locator untouched.
    order_elements = commands[5]["assertElementsOrder"]["elements"]
    assert order_elements[0]["locator"] == {"control_type": "TabItem", "title_re": "^Tab A"}
    assert order_elements[1]["locator"] == {"control_type": "Button", "title": "New tab"}


def test_sanitize_tab_item_title_re_preserves_valid_regex_and_validates_with_windows_locator(tmp_path: Path) -> None:
    from fsq_agent.execution.recording import _sanitize_locator_dict
    from fsq_agent.models import WindowsLocator

    cases: list[tuple[dict[str, object], dict[str, object]]] = [
        (
            {"title_re": "^Google(?: - Memory usage|$)", "control_type": "TabItem", "class_name": "EdgeTab"},
            {"title_re": "^Google(?: - Memory usage|$)", "control_type": "TabItem", "class_name": "EdgeTab"},
        ),
        (
            {"title_re": r"^Bing - Memory usage - 90\.1 MB$", "control_type": "TabItem"},
            {"title_re": "^Bing", "control_type": "TabItem"},
        ),
        (
            {"title_re": "^Edge - Memory usage.*$", "control_type": "TabItem"},
            {"title_re": "^Edge", "control_type": "TabItem"},
        ),
        (
            {"title_re": "^Google| - Memory usage", "control_type": "TabItem"},
            {"title_re": "^Google| - Memory usage", "control_type": "TabItem"},
        ),
        (
            {"title": "Google - Memory usage - 90.1 MB", "control_type": "TabItem"},
            {"title_re": "^Google", "control_type": "TabItem"},
        ),
        (
            {"title": "Google", "control_type": "TabItem"},
            {"title": "Google", "control_type": "TabItem"},
        ),
    ]
    for raw_locator, expected in cases:
        sanitized = _sanitize_locator_dict(raw_locator)
        assert sanitized == expected
        validated = WindowsLocator.model_validate(sanitized)
        assert validated.control_type == "TabItem"

    # End-to-end recording must succeed without ConfigurationError on grouped TabItem title_re.
    run_dir = tmp_path / "run-tabitem-regex"
    run_dir.mkdir(parents=True, exist_ok=True)
    events_path = run_dir / "events.jsonl"
    locator = {"title_re": "^Google(?: - Memory usage|$)", "control_type": "TabItem", "class_name": "EdgeTab"}
    _write_event(
        events_path,
        RunEvent(
            run_id="win-tabitem-regex",
            task_id="task-1",
            type="tool_call_started",
            title="Click Google tab",
            tool_name="click_on",
            tool_call_id="call-0",
            tool_arguments={"locator": locator},
            payload={"tool_origin": "platform", "capability_name": "click_on", "replay": {"kind": "fsq_command", "alias": "clickOn"}},
        ),
    )
    _write_event(
        events_path,
        RunEvent(
            run_id="win-tabitem-regex",
            task_id="task-1",
            type="tool_call_completed",
            title="Click Google tab",
            tool_name="click_on",
            tool_call_id="call-0",
            payload={
                "tool_origin": "platform",
                "capability_name": "click_on",
                "step_kind": "action",
                "status": "passed",
                "replay": {"kind": "fsq_command", "alias": "clickOn"},
                "safe_replay_params": {"locator": locator},
                "result": {"status": "passed"},
            },
        ),
    )
    settings = Settings()
    settings.harness.platform = "windows"
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id="win-tabitem-regex", path=run_dir / "report.md"),
    )
    recording = _record_with_service(
        run_dir=run_dir,
        task=Task(id="task-1", description="Click tab with grouped memory usage regex"),
        result=result,
        settings=settings,
        publication_directory=None,
    )
    assert recording.status == "recorded"
    assert recording.recorded_case_path is not None
    commands = list(yaml.safe_load_all(recording.recorded_case_path.read_text(encoding="utf-8")))[1]
    assert commands == [{"clickOn": {"locator": locator}}]


def test_prune_recorded_detours_conservative_rules_and_end_to_end_recording(tmp_path: Path) -> None:
    from fsq_agent.execution.recording import _prune_recorded_detours

    # Sole waitMs is preserved (never emptied).
    sole_wait, sole_notes = _prune_recorded_detours([{"waitMs": {"duration_ms": 250, "reason": "sole"}}])
    assert sole_wait == [{"waitMs": {"duration_ms": 250, "reason": "sole"}}]
    assert sole_notes == []

    # Consecutive waitMs collapse and cap at 5000ms, preserving first non-empty reason.
    capped, cap_notes = _prune_recorded_detours(
        [
            {"launchApp": {}},
            {"waitMs": {"duration_ms": 3000}},
            {"waitMs": {"duration_ms": 4000, "reason": "page load"}},
            {"assertVisible": {"locator": {"control_type": "Button", "title": "OK"}}},
        ]
    )
    assert capped == [
        {"launchApp": {}},
        {"waitMs": {"duration_ms": 5000, "reason": "page load"}},
        {"assertVisible": {"locator": {"control_type": "Button", "title": "OK"}}},
    ]
    assert len(cap_notes) == 1

    # End-to-end Windows recording exercises all 3 conservative rules while preserving legitimate ESC & assertions.
    run_dir = tmp_path / "runs" / "win-prune-detours"
    run_dir.mkdir(parents=True)
    events_path = run_dir / "events.jsonl"
    recorded_steps: list[tuple[str, str, dict[str, object]]] = [
        ("launch_app", "launchApp", {}),
        # Cancelled clickOn -> ESC -> re-click on same locator with anchor (drops first clickOn + ESC).
        ("click_on", "clickOn", {"target": "First try", "locator": {"control_type": "Button", "title": "Settings"}}),
        ("press_key", "pressKey", {"key": "{ESC}"}),
        ("click_on", "clickOn", {"target": "Retry", "locator": {"control_type": "Button", "title": "Settings"}, "anchor": {"x": 0.25, "y": 0.5}}),
        # Cancelled hoverOn -> ESC (drops both).
        ("hover_on", "hoverOn", {"locator": {"control_type": "TabItem", "title": "New tab"}}),
        ("press_key", "pressKey", {"key": "Escape"}),
        # Consecutive waitMs (merged into 900ms keeping first non-empty reason).
        ("wait_ms", "waitMs", {"duration_ms": 400, "reason": "settle menu"}),
        ("wait_ms", "waitMs", {"duration_ms": 500, "reason": "second wait"}),
        # Different-locator click -> ESC -> click is NOT pruned (legitimate dialog dismissal).
        ("click_on", "clickOn", {"locator": {"control_type": "Button", "title": "Open Dialog"}}),
        ("press_key", "pressKey", {"key": "{ESC}"}),
        ("click_on", "clickOn", {"locator": {"control_type": "Button", "title": "Continue"}}),
        # Assertion & typeText are never dropped; trailing waitMs is dropped.
        ("type_text", "typeText", {"locator": {"control_type": "Edit", "automation_id": "view_1017"}, "text": "hello"}),
        ("assert_visible", "assertVisible", {"locator": {"control_type": "Button", "title": "Continue"}}),
        ("wait_ms", "waitMs", {"duration_ms": 200, "reason": "trailing"}),
    ]
    for idx, (tool_name, alias, params) in enumerate(recorded_steps):
        if tool_name == "wait_ms":
            _write_event(
                events_path,
                RunEvent(
                    run_id="win-prune-detours",
                    task_id="task-1",
                    type="tool_call_completed",
                    title=f"Wait {idx}",
                    tool_name="wait_ms",
                    payload={"tool_origin": "common", "replay": {"kind": "fsq_command", "alias": "waitMs"}, **params},
                ),
            )
            continue
        _write_event(
            events_path,
            RunEvent(
                run_id="win-prune-detours",
                task_id="task-1",
                type="tool_call_started",
                title=f"Start {idx}",
                tool_name=tool_name,
                tool_call_id=f"call-{idx}",
                tool_arguments=params,
                payload={"tool_origin": "platform", "capability_name": tool_name, "replay": {"kind": "fsq_command", "alias": alias}},
            ),
        )
        _write_event(
            events_path,
            RunEvent(
                run_id="win-prune-detours",
                task_id="task-1",
                type="tool_call_completed",
                title=f"Step {idx}",
                tool_name=tool_name,
                tool_call_id=f"call-{idx}",
                payload={
                    "tool_origin": "platform",
                    "capability_name": tool_name,
                    "step_kind": "assertion" if tool_name.startswith("assert_") else "action",
                    "status": "passed",
                    "replay": {"kind": "fsq_command", "alias": alias},
                    "safe_replay_params": params,
                    "result": {"status": "passed"},
                },
            ),
        )

    settings = Settings()
    settings.harness.platform = "windows"
    result = TaskResult(
        task_id="task-1",
        status="success",
        steps=[],
        verification=VerificationResult(status="success", summary="ok"),
        report=ReportArtifact(run_id="win-prune-detours", path=run_dir / "report.md"),
    )
    recording = _record_with_service(
        run_dir=run_dir,
        task=Task(id="task-1", description="Prune conservative Explore detours"),
        result=result,
        settings=settings,
        publication_directory=None,
    )
    assert recording.status == "recorded"
    assert recording.validation_status == "passed"
    assert recording.recorded_case_path is not None
    commands = list(yaml.safe_load_all(recording.recorded_case_path.read_text(encoding="utf-8")))[1]
    assert commands == [
        {"launchApp": {}},
        {"clickOn": {"target": "Retry", "locator": {"control_type": "Button", "title": "Settings"}, "anchor": {"x": 0.25, "y": 0.5}}},
        {"waitMs": {"duration_ms": 900, "reason": "settle menu"}},
        {"clickOn": {"locator": {"control_type": "Button", "title": "Open Dialog"}}},
        {"pressKey": {"key": "{ESC}"}},
        {"clickOn": {"locator": {"control_type": "Button", "title": "Continue"}}},
        {"typeText": {"locator": {"control_type": "Edit", "automation_id": "view_1017"}, "text": "hello", "textType": "literal"}},
        {"assertVisible": {"locator": {"control_type": "Button", "title": "Continue"}}},
    ]
    assert len(recording.warnings) == 4
    manifest = json.loads((run_dir / "recording.json").read_text(encoding="utf-8"))
    assert manifest["warnings"] == list(recording.warnings)
