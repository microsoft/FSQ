# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from fsq_agent._capability_bootstrap import build_capability_registry
from fsq_agent.adapters.cli import _main as cli_main
from fsq_agent.application import format_case
from fsq_agent.application._quick_test_execution import execute_prepared_quick_test
from fsq_agent.application.contracts.cases import CaseFormatRequest
from fsq_agent.application.contracts.quick_test import (
    QuickTestPrepareResult,
    QuickTestReplayRequest,
    QuickTestReplayResult,
    QuickTestRunResult,
    QuickTestVerifyOnSaveResult,
)
from fsq_agent.case_dsl import (
    FsqCaseLoader,
    extract_inherited_lifecycle_header,
    format_inherited_lifecycle_comment,
)
from fsq_agent.config import Settings, load_project_config
from fsq_agent.execution import (
    EXPLORE_PRE_START_LIFECYCLE_CONTEXT,
    DynamicExecutionRequest,
    DynamicExecutionService,
    merge_platform_case_lifecycle,
    publish_recorded_case,
    run_strict_lifecycle_case,
)
from fsq_agent.models import (
    CaseLifecycleSettings,
    ConfigurationError,
    DynamicAgentOutcome,
    ExecutableStep,
    FsqCaseHook,
    FsqCaseHookAction,
    HarnessActionResult,
    HarnessArtifactRef,
    HarnessContext,
    RunnerEvent,
    RunnerStepResult,
    StepPhaseReport,
    Task,
    ToolExecutionError,
    VerificationResult,
    WebTarget,
)

if TYPE_CHECKING:
    from fsq_agent.core import EvidenceRecorder


class _RecordingFakeHarness:
    """Minimal cross-platform fake Harness that records isolation, profile dir, and executed steps."""

    def __init__(self, *, log: list[str], fail_reason: str | None = None) -> None:
        self.log = log
        self.fail_reason = fail_reason
        self.isolation: str | None = None
        self.profile_dir: Path | None = None
        self.profile_dir_history: list[Path | None] = []
        self.closed = False

    def configure_case_isolation(self, isolation: str) -> None:
        self.isolation = isolation

    def configure_case_profile_dir(self, profile_dir: Path | None) -> None:
        self.profile_dir = profile_dir
        self.profile_dir_history.append(profile_dir)

    def get_context(self) -> HarnessContext:
        return HarnessContext(platform="web", session_id="test-web", metadata={"browser_open": True})

    def action_space(self) -> dict[str, object]:
        return {}

    def before_action(self, _step: Any, _context: Any) -> None:
        return None

    def after_action(self, _step: Any, _context: Any, _action_result: Any) -> None:
        return None

    def capture_artifact(self, kind: str, reason: str, context: Any, step_id: str, phase: str) -> HarnessArtifactRef:
        _ = context
        return HarnessArtifactRef(
            artifact_id=f"{step_id}-{phase}-{kind}",
            kind=kind,
            path=Path(f"artifacts/raw/{step_id}-{phase}-{reason}.{kind}"),
        )

    def classify_error(self, _error: BaseException, _phase: str, _step: object) -> str:
        return "unknown"

    def invoke_action(self, step: Any, _context: Any) -> HarnessActionResult:
        params = getattr(step, "params", {}) or {}
        reason = str(params.get("reason", ""))
        self.log.append(f"cap:{step.action_name}:{reason}")
        if self.fail_reason and reason == self.fail_reason:
            return HarnessActionResult(
                status="failed",
                action_name=step.action_name,
                failure_category="assertion_error",
                error_message=f"Forced failure: {reason}",
            )
        return HarnessActionResult(
            status="passed",
            action_name=step.action_name,
            output={"ok": True},
        )

    def close(self) -> None:
        self.closed = True


def _write_hook_case(path: Path, *, name: str, reason: str, platform: str = "web") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"schemaVersion: fsq.ai-test/v1\nname: {name}\nplatform: {platform}\n---\n- waitMs:\n    duration_ms: 10\n    reason: {reason}\n",
        encoding="utf-8",
    )
    return path


def _write_project_fsq_yaml(project_root: Path, *, platform: str = "web", isolation: str = "clean", start_hook: str | None = None, complete_hook: str | None = None) -> Path:
    project_root.mkdir(parents=True, exist_ok=True)
    lines = [f"{platform}:", f"  isolation: {isolation}"]
    if start_hook or complete_hook:
        lines.append("  caseLifecycle:")
        if start_hook:
            lines.append("    onCaseStart:")
            lines.append(f"      - runCase: '{start_hook}'")
        if complete_hook:
            lines.append("    onCaseComplete:")
            lines.append(f"      - runCase: '{complete_hook}'")
    fsq_yaml = project_root / "fsq.yaml"
    fsq_yaml.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return fsq_yaml


def test_replay_inherits_platform_case_lifecycle_in_strict_order_without_duplication(tmp_path: Path) -> None:
    project_root = tmp_path / "proj"
    hooks_dir = project_root / "fsq-tests" / "hooks" / "web"
    _write_hook_case(hooks_dir / "platform-start.fsq.yaml", name="platform-start", reason="platform_start")
    _write_hook_case(hooks_dir / "case-start.fsq.yaml", name="case-start", reason="case_start")
    _write_hook_case(hooks_dir / "case-complete.fsq.yaml", name="case-complete", reason="case_complete")
    _write_hook_case(hooks_dir / "platform-complete.fsq.yaml", name="platform-complete", reason="platform_complete")
    _write_project_fsq_yaml(
        project_root,
        platform="web",
        isolation="clean",
        start_hook="@hooks/web/platform-start.fsq.yaml",
        complete_hook="@hooks/web/platform-complete.fsq.yaml",
    )

    case_path = project_root / "fsq-tests" / "web" / "demo.fsq.yaml"
    case_path.parent.mkdir(parents=True, exist_ok=True)
    case_path.write_text(
        "schemaVersion: fsq.ai-test/v1\n"
        "name: demo\n"
        "platform: web\n"
        "onCaseStart:\n"
        "  - runCase: '@hooks/web/case-start.fsq.yaml'\n"
        "onCaseComplete:\n"
        "  - runCase: '@hooks/web/case-complete.fsq.yaml'\n"
        "---\n"
        "- waitMs:\n"
        "    duration_ms: 10\n"
        "    reason: main_body\n",
        encoding="utf-8",
    )

    project_cfg = load_project_config(project_root)
    assert project_cfg is not None
    platform_cfg = project_cfg.platform_config("web")
    assert platform_cfg is not None
    assert platform_cfg.case_lifecycle is not None

    settings = Settings()
    settings.harness.platform = "web"
    settings.cases.dir = case_path.parent
    settings.workspace.root_dir = tmp_path / "store"
    settings.output.runs_dir = tmp_path / "store" / ".fsq" / "runs" / "web"
    # Merge twice to confirm deduplication prevents double execution.
    settings.case_lifecycle = merge_platform_case_lifecycle(settings.case_lifecycle, platform_cfg.case_lifecycle)  # type: ignore[assignment]
    settings.case_lifecycle = merge_platform_case_lifecycle(settings.case_lifecycle, platform_cfg.case_lifecycle)  # type: ignore[assignment]
    assert len(settings.case_lifecycle.on_case_start) == 1
    assert len(settings.case_lifecycle.on_case_complete) == 1

    log: list[str] = []
    harness = _RecordingFakeHarness(log=log)
    registry = build_capability_registry(platform="web")
    loaded_case = FsqCaseLoader().load_case(case_path)
    out_dir = settings.output.runs_dir / "run-order-1"
    out_dir.mkdir(parents=True, exist_ok=True)

    run_strict_lifecycle_case(
        case_path=case_path,
        case=loaded_case,
        settings=settings,
        harness=harness,  # type: ignore[arg-type]
        output_dir=out_dir,
        run_id="run-order-1",
        registry=registry,
        registry_snapshot=registry.snapshot(),
        resolve_steps=lambda steps, _c: list(steps),
        project_root=project_root,
        platform_isolation=platform_cfg.isolation,
    )

    assert log == [
        "cap:wait_ms:platform_start",
        "cap:wait_ms:case_start",
        "cap:wait_ms:main_body",
        "cap:wait_ms:case_complete",
        "cap:wait_ms:platform_complete",
    ]


def test_record_runs_on_case_start_hands_hot_harness_and_excludes_hooks_from_body(tmp_path: Path) -> None:
    project_root = tmp_path / "proj"
    hooks_dir = project_root / "fsq-tests" / "hooks" / "web"
    _write_hook_case(hooks_dir / "dismiss-fre.fsq.yaml", name="dismiss-fre", reason="hook_start_action")
    _write_hook_case(hooks_dir / "cleanup.fsq.yaml", name="cleanup", reason="hook_complete_action")
    _write_project_fsq_yaml(
        project_root,
        platform="web",
        isolation="clean",
        start_hook="@hooks/web/dismiss-fre.fsq.yaml",
        complete_hook="@hooks/web/cleanup.fsq.yaml",
    )

    project_cfg = load_project_config(project_root)
    assert project_cfg is not None
    platform_cfg = project_cfg.platform_config("web")
    assert platform_cfg is not None
    assert platform_cfg.case_lifecycle is not None

    settings = Settings()
    settings.harness.platform = "web"
    settings.cases.dir = project_root / "fsq-tests" / "web"
    settings.workspace.root_dir = tmp_path / "store"
    settings.output.runs_dir = tmp_path / "store" / ".fsq" / "runs" / "web"
    settings.case_lifecycle = merge_platform_case_lifecycle(settings.case_lifecycle, platform_cfg.case_lifecycle)  # type: ignore[assignment]

    log: list[str] = []
    shared_harness = _RecordingFakeHarness(log=log)
    observed: dict[str, Any] = {}

    class _FakeExploreAgent:
        async def run_in_context(self, task: Task, context: Any, event_sink=None, *, evidence_sink: EvidenceRecorder, cancellation_check=None) -> DynamicAgentOutcome:
            observed["isolation"] = context.isolation
            observed["profile_dir"] = context.case_profile_dir
            observed["profile_exists_during_agent"] = context.case_profile_dir is not None and context.case_profile_dir.is_dir()
            observed["shared_harness_same"] = context.shared_harness is shared_harness
            observed["pre_start_context"] = context.pre_start_lifecycle_context
            observed["log_before_agent"] = list(log)
            log.append("agent:business_step")
            step = evidence_sink.allocate_step_identity(ExecutableStep(step_id="agent-step-1", action_name="wait_ms", kind="action", params={"duration_ms": 25, "reason": "business_step"}))
            evidence_sink.record_event(
                RunnerEvent(
                    run_id=context.run_id,
                    event_type="step_start",
                    step_id=step.step_id,
                    source_step_id=step.source_step_id,
                    step_execution_id=step.step_execution_id,
                    invocation_path=step.invocation_path,
                )
            )
            evidence_sink.record_step_result(
                RunnerStepResult(
                    step_id=step.step_id,
                    source_step_id=step.source_step_id,
                    step_execution_id=step.step_execution_id,
                    invocation_path=step.invocation_path,
                    action_name="wait_ms",
                    kind="action",
                    status="passed",
                    phase_reports=[
                        StepPhaseReport(
                            step_id=step.step_id,
                            phase="invoke",
                            status="passed",
                            metadata={
                                "replay": {"kind": "fsq_command", "alias": "waitMs"},
                                "safe_replay_params": {"duration_ms": 25, "reason": "business_step"},
                            },
                        )
                    ],
                )
            )
            return DynamicAgentOutcome(
                task=task,
                steps=[],
                verification=VerificationResult(status="success", summary="Goal verified."),
                duration_ms=50,
            )

    task = Task(id="explore-demo", name="Check settings page", description="Check settings page", planning_reference_kind="goal", planning_reference_text="Check settings page")
    result = asyncio.run(
        DynamicExecutionService(agent=_FakeExploreAgent()).execute(
            DynamicExecutionRequest(
                task=task,
                settings=settings,
                record=True,
                allow_recording_failure=True,
                platform_isolation="clean",
                project_root=project_root,
                harness_factory=lambda _run_id: shared_harness,  # type: ignore[arg-type]
            )
        )
    )

    assert result.task_result.status == "success"
    assert observed["isolation"] == "clean"
    assert observed["profile_exists_during_agent"] is True
    assert observed["shared_harness_same"] is True
    assert observed["pre_start_context"] == EXPLORE_PRE_START_LIFECYCLE_CONTEXT
    assert observed["log_before_agent"] == ["cap:wait_ms:hook_start_action"]
    assert log == ["cap:wait_ms:hook_start_action", "agent:business_step", "cap:wait_ms:hook_complete_action"]
    assert shared_harness.closed is True
    assert observed["profile_dir"] is not None
    assert not observed["profile_dir"].exists()

    # Recorded candidate must contain ONLY the business step, NEVER hook steps or copied platform hooks!
    assert result.recording is not None
    assert result.recording.recorded_case_path is not None
    recorded_case = FsqCaseLoader().load_case(result.recording.recorded_case_path)
    assert recorded_case.config.on_case_start == []
    assert recorded_case.config.on_case_complete == []
    assert recorded_case.commands == [{"waitMs": {"duration_ms": 25, "reason": "business_step"}}]


def test_record_skips_agent_when_on_case_start_fails_and_still_runs_on_case_complete(tmp_path: Path) -> None:
    project_root = tmp_path / "proj"
    hooks_dir = project_root / "fsq-tests" / "hooks" / "web"
    _write_hook_case(hooks_dir / "bad-start.fsq.yaml", name="bad-start", reason="boom")
    _write_hook_case(hooks_dir / "cleanup.fsq.yaml", name="cleanup", reason="after_fail_cleanup")
    _write_project_fsq_yaml(
        project_root,
        platform="web",
        isolation="clean",
        start_hook="@hooks/web/bad-start.fsq.yaml",
        complete_hook="@hooks/web/cleanup.fsq.yaml",
    )
    project_cfg = load_project_config(project_root)
    assert project_cfg is not None
    platform_cfg = project_cfg.platform_config("web")
    assert platform_cfg is not None

    settings = Settings()
    settings.harness.platform = "web"
    settings.cases.dir = project_root / "fsq-tests" / "web"
    settings.workspace.root_dir = tmp_path / "store"
    settings.output.runs_dir = tmp_path / "store" / ".fsq" / "runs" / "web"
    settings.case_lifecycle = merge_platform_case_lifecycle(settings.case_lifecycle, platform_cfg.case_lifecycle)  # type: ignore[assignment]

    log: list[str] = []
    shared_harness = _RecordingFakeHarness(log=log, fail_reason="boom")
    agent_called = False

    class _NeverCalledAgent:
        async def run_in_context(self, *args, **kwargs):  # pragma: no cover - must not run
            nonlocal agent_called
            agent_called = True
            raise AssertionError("Agent must not run when onCaseStart fails")

    task = Task(id="explore-fail", name="Should not run", description="Should not run", planning_reference_kind="goal", planning_reference_text="Should not run")
    result = asyncio.run(
        DynamicExecutionService(agent=_NeverCalledAgent()).execute(
            DynamicExecutionRequest(
                task=task,
                settings=settings,
                record=True,
                allow_recording_failure=True,
                platform_isolation="clean",
                project_root=project_root,
                harness_factory=lambda _run_id: shared_harness,  # type: ignore[arg-type]
            )
        )
    )

    assert agent_called is False
    assert result.task_result.status == "failed"
    assert log == ["cap:wait_ms:boom", "cap:wait_ms:after_fail_cleanup"]
    assert shared_harness.closed is True


def test_saved_case_writes_inherited_header_comment_without_duplicating_hooks_and_passes_format_check(tmp_path: Path) -> None:
    candidate_dir = tmp_path / "run"
    candidate_dir.mkdir(parents=True, exist_ok=True)
    candidate_path = candidate_dir / "recorded.fsq.yaml"
    candidate_path.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: temp-name\nplatform: windows\n---\n- waitMs:\n    duration_ms: 100\n    reason: verify\n",
        encoding="utf-8",
    )

    lifecycle = CaseLifecycleSettings(
        on_case_start=[FsqCaseHook(actions=[FsqCaseHookAction(action_name="runCase", value="@hooks/windows/dismiss-fre.fsq.yaml")])],
        on_case_complete=[FsqCaseHook(actions=[FsqCaseHookAction(action_name="runCase", value="@hooks/windows/cleanup.fsq.yaml")])],
    )
    comment = format_inherited_lifecycle_comment("windows", lifecycle)
    assert comment == "# Inherited from fsq.yaml (windows): onCaseStart=[@hooks/windows/dismiss-fre.fsq.yaml]; onCaseComplete=[@hooks/windows/cleanup.fsq.yaml]"

    dest_dir = tmp_path / "proj" / "fsq-tests" / "windows" / "settings"
    published, outcome = publish_recorded_case(
        candidate_path=candidate_path,
        destination_directory=dest_dir,
        platform="windows",
        case_name="verify-theme",
        header_comment=comment,
    )
    assert outcome == "created"
    assert published is not None
    raw_text = published.read_text(encoding="utf-8")
    assert raw_text.splitlines()[0] == comment
    assert extract_inherited_lifecycle_header(raw_text) == comment

    # Loader parses cleanly and does NOT contain copied platform hooks in YAML fields!
    loaded = FsqCaseLoader().load_case(published)
    assert loaded.config.name == "verify-theme"
    assert loaded.config.on_case_start == []
    assert loaded.config.on_case_complete == []

    # fsq case format --check must report 100% canonical!
    fmt_check = format_case(CaseFormatRequest(current_directory=tmp_path, case_path=published, mode="check"))
    assert fmt_check.valid is True
    assert fmt_check.formatted is True
    assert fmt_check.needs_formatting is False

    # Non-canonical YAML with inherited header: --write normalizes body AND preserves header comment!
    published.write_text(f"{comment}\nname: verify-theme\nplatform: windows\nschemaVersion: fsq.ai-test/v1\n---\n- waitMs:\n    duration_ms: 100\n    reason: verify\n", encoding="utf-8")
    fmt_write = format_case(CaseFormatRequest(current_directory=tmp_path, case_path=published, mode="write"))
    assert fmt_write.valid is True
    assert fmt_write.changed is True
    assert published.read_text(encoding="utf-8").splitlines()[0] == comment
    assert format_case(CaseFormatRequest(current_directory=tmp_path, case_path=published, mode="check")).needs_formatting is False


def test_human_mode_prints_one_line_lifecycle_notice_and_json_mode_stays_pure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_project_fsq_yaml(
        tmp_path,
        platform="web",
        isolation="clean",
        start_hook="@hooks/web/dismiss-fre.fsq.yaml",
    )
    monkeypatch.chdir(tmp_path)

    async def fake_run_quick_test(request, *, agent_factory, event_sink=None, check_cancelled=None):
        return QuickTestRunResult(
            platform="web",
            target_id="chrome",
            target=WebTarget(browser_channel="chrome", browser_executable_path=Path("/usr/bin/chrome")),
            application="https://example.com",
            run_id="run-notice-1",
            status="success",
            summary="Done",
        )

    monkeypatch.setattr(cli_main, "run_quick_test", fake_run_quick_test)
    runner = CliRunner()

    human_res = runner.invoke(
        cli_main.main,
        ["case", "create", "--platform", "web", "--goal", "Verify home page", "--save=false"],
    )
    assert human_res.exit_code == 0
    first_line = human_res.output.splitlines()[0]
    assert "Lifecycle: isolation=clean" in first_line
    assert "Inherited from fsq.yaml (web): onCaseStart=[@hooks/web/dismiss-fre.fsq.yaml]" in first_line

    json_res = runner.invoke(
        cli_main.main,
        ["--output", "json", "case", "create", "--platform", "web", "--goal", "Verify home page", "--save=false"],
    )
    assert json_res.exit_code == 0
    parsed = json.loads(json_res.output)
    assert parsed["operation"] == "case.create"
    assert parsed["status"] == "success"
    assert "Lifecycle: isolation=" not in json_res.output


@pytest.mark.parametrize("replay_status,expected_exit", [("success", 0), ("failed", 1)])
def test_verify_on_save_triggers_cold_replay_and_reports_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replay_status: str,
    expected_exit: int,
) -> None:
    saved_path = tmp_path / "fsq-tests" / "web" / "demo" / "check.fsq.yaml"
    saved_path.parent.mkdir(parents=True, exist_ok=True)
    saved_path.write_text("schemaVersion: fsq.ai-test/v1\nname: check\nplatform: web\n---\n- waitMs:\n    duration_ms: 10\n", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    captured_requests: list[Any] = []

    async def fake_run_quick_test(request, *, agent_factory, event_sink=None, check_cancelled=None):
        captured_requests.append(request)
        return QuickTestRunResult(
            platform="web",
            target_id="chrome",
            target=WebTarget(browser_channel="chrome", browser_executable_path=Path("/usr/bin/chrome")),
            application="https://example.com",
            run_id="run-create-1",
            status="success",
            summary="Created case",
            saved_case_path=saved_path,
            save_case_outcome="created",
            verify_on_save=QuickTestVerifyOnSaveResult(
                status=replay_status,  # type: ignore[arg-type]
                summary="Cold replay passed." if replay_status == "success" else "Cold replay failed.",
                run_id="run-replay-1",
                case_path=saved_path,
            ),
        )

    monkeypatch.setattr(cli_main, "run_quick_test", fake_run_quick_test)
    runner = CliRunner()
    res = runner.invoke(
        cli_main.main,
        ["--output", "json", "case", "create", "--platform", "web", "--goal", "Verify home page", "--save", "demo/check", "--verify-on-save"],
    )
    assert res.exit_code == expected_exit
    assert len(captured_requests) == 1
    assert captured_requests[0].verify_on_save is True
    payload = json.loads(res.output)
    assert payload["status"] == replay_status
    assert payload["result"]["verify_on_save"]["status"] == replay_status
    assert payload["result"]["verify_on_save"]["run_id"] == "run-replay-1"


def test_execute_prepared_quick_test_verify_on_save_invokes_replay_quick_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project_root = tmp_path / "proj"
    _write_project_fsq_yaml(
        project_root,
        platform="web",
        isolation="clean",
        start_hook="@hooks/web/dismiss-fre.fsq.yaml",
    )
    settings = Settings()
    settings.harness.platform = "web"
    settings.workspace.root_dir = tmp_path / "store"
    settings.output.runs_dir = tmp_path / "store" / ".fsq" / "runs" / "web"
    settings.cases.dir = project_root / "fsq-tests" / "web"

    prepared = QuickTestPrepareResult(
        platform="web",
        target_id="chrome",
        target=WebTarget(browser_channel="chrome", browser_executable_path=Path("/usr/bin/chrome")),
        application="https://example.com",
        settings=settings,
        project_root=project_root,
        save_case="demo/verify-case",
        platform_isolation="clean",
        inherited_lifecycle_comment="# Inherited from fsq.yaml (web): onCaseStart=[@hooks/web/dismiss-fre.fsq.yaml]",
        verify_on_save=True,
    )

    monkeypatch.setattr(
        "fsq_agent.application._quick_test_execution.diagnose_platform_settings",
        lambda _s: SimpleNamespace(commands=SimpleNamespace(case_create=SimpleNamespace(status="ready"))),
    )
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.validate_runtime_settings", lambda _s: None)

    replayed_requests: list[QuickTestReplayRequest] = []

    def fake_replay_quick_test(req: QuickTestReplayRequest, **_kwargs: Any) -> QuickTestReplayResult:
        replayed_requests.append(req)
        return QuickTestReplayResult(
            run_id="cold-replay-1",
            platform="web",
            case_id="verify-case",
            case_path=req.case_path,
            status="success",
            summary="Cold strict replay passed.",
            duration_ms=42,
            resolved_target={"platform": "web", "channel": "chrome"},
        )

    monkeypatch.setattr("fsq_agent.application._quick_test_replay.replay_quick_test", fake_replay_quick_test)

    class _RecordingAgent:
        async def run_in_context(self, task: Task, context: Any, event_sink=None, *, evidence_sink: EvidenceRecorder, cancellation_check=None) -> DynamicAgentOutcome:
            step = evidence_sink.allocate_step_identity(ExecutableStep(step_id="step-1", action_name="wait_ms", kind="action", params={"duration_ms": 15, "reason": "check"}))
            evidence_sink.record_event(
                RunnerEvent(
                    run_id=context.run_id,
                    event_type="step_start",
                    step_id=step.step_id,
                    source_step_id=step.source_step_id,
                    step_execution_id=step.step_execution_id,
                    invocation_path=step.invocation_path,
                )
            )
            evidence_sink.record_step_result(
                RunnerStepResult(
                    step_id=step.step_id,
                    source_step_id=step.source_step_id,
                    step_execution_id=step.step_execution_id,
                    invocation_path=step.invocation_path,
                    action_name="wait_ms",
                    kind="action",
                    status="passed",
                    phase_reports=[
                        StepPhaseReport(
                            step_id=step.step_id,
                            phase="invoke",
                            status="passed",
                            metadata={
                                "replay": {"kind": "fsq_command", "alias": "waitMs"},
                                "safe_replay_params": {"duration_ms": 15, "reason": "check"},
                            },
                        )
                    ],
                )
            )
            return DynamicAgentOutcome(
                task=task,
                steps=[],
                verification=VerificationResult(status="success", summary="Recorded cleanly."),
                duration_ms=20,
            )

    run_result = asyncio.run(
        execute_prepared_quick_test(
            prepared,
            "Verify demo page",
            agent_factory=lambda _s: _RecordingAgent(),
        )
    )

    assert run_result.status == "success"
    assert run_result.save_case_outcome == "created"
    assert run_result.saved_case_path is not None
    assert run_result.saved_case_path.is_file()
    saved_text = run_result.saved_case_path.read_text(encoding="utf-8")
    assert saved_text.startswith("# Inherited from fsq.yaml (web): onCaseStart=[@hooks/web/dismiss-fre.fsq.yaml]\n")
    assert len(replayed_requests) == 1
    # Verify-Before-Publish: cold strict replay runs on the Run-local candidate BEFORE publishing to target repo.
    assert replayed_requests[0].case_path == run_result.candidate_case_path
    assert run_result.verify_on_save is not None
    assert run_result.verify_on_save.status == "success"
    assert run_result.verify_on_save.run_id == "cold-replay-1"


def test_record_blocks_run_shell_hook_without_allow_shell_hooks(tmp_path: Path) -> None:
    settings = Settings()
    settings.harness.platform = "web"
    settings.workspace.root_dir = tmp_path / "store"
    settings.output.runs_dir = tmp_path / "store" / ".fsq" / "runs" / "web"
    settings.case_lifecycle = CaseLifecycleSettings(on_case_start=[FsqCaseHook(actions=[FsqCaseHookAction(action_name="runShell", value="echo hi")])])

    class _NeverCalledAgent:
        async def run_in_context(self, *args: Any, **kwargs: Any) -> DynamicAgentOutcome:  # pragma: no cover
            raise AssertionError("Agent must not run when runShell is not authorized")

    task = Task(id="explore-shell-gate", name="Shell gate", description="Shell gate", planning_reference_kind="goal", planning_reference_text="Shell gate")
    with pytest.raises(ToolExecutionError) as exc_info:
        asyncio.run(
            DynamicExecutionService(agent=_NeverCalledAgent()).execute(
                DynamicExecutionRequest(
                    task=task,
                    settings=settings,
                    allow_shell_hooks=False,
                    project_root=tmp_path,
                )
            )
        )
    cause = exc_info.value.__cause__ or exc_info.value
    assert isinstance(cause, ConfigurationError)
    assert "allow-shell-hooks" in str(cause).lower() or "runshell" in str(cause).lower()


def test_execute_prepared_quick_test_verify_on_save_skipped_when_save_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings()
    settings.harness.platform = "web"
    settings.workspace.root_dir = tmp_path / "store"
    settings.output.runs_dir = tmp_path / "store" / ".fsq" / "runs" / "web"

    prepared = QuickTestPrepareResult(
        platform="web",
        target_id="chrome",
        target=WebTarget(browser_channel="chrome", browser_executable_path=Path("/usr/bin/chrome")),
        application="https://example.com",
        settings=settings,
        project_root=tmp_path,
        save_case=None,
        verify_on_save=True,
    )

    monkeypatch.setattr(
        "fsq_agent.application._quick_test_execution.diagnose_platform_settings",
        lambda _s: SimpleNamespace(commands=SimpleNamespace(case_create=SimpleNamespace(status="ready"))),
    )
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.validate_runtime_settings", lambda _s: None)

    class _PassingAgent:
        async def run_in_context(self, task: Task, context: Any, event_sink=None, *, evidence_sink: EvidenceRecorder, cancellation_check=None) -> DynamicAgentOutcome:
            return DynamicAgentOutcome(
                task=task,
                steps=[],
                verification=VerificationResult(status="success", summary="Passed."),
                duration_ms=10,
            )

    run_result = asyncio.run(
        execute_prepared_quick_test(
            prepared,
            "Verify demo page",
            agent_factory=lambda _s: _PassingAgent(),
        )
    )
    assert run_result.status == "success"
    assert run_result.verify_on_save is not None
    assert run_result.verify_on_save.status == "skipped"


def test_explore_shared_harness_wires_visual_evaluator_and_records_assert_with_ai(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import yaml

    from fsq_agent.adapters.coding_agent._harness_tools import HarnessToolAdapter
    from fsq_agent.core import HarnessFactory
    from fsq_agent.execution import dynamic as dynamic_module
    from fsq_agent.models import (
        AIAssertionResult,
        AndroidVisualAssertionPolicy,
        AssertionBudget,
        ExecutableStep,
        HarnessContext,
        RunnerEvent,
        RunnerStepResult,
        StepPhaseReport,
    )

    hook_dir = tmp_path / "fsq-tests" / "hooks" / "windows"
    hook_dir.mkdir(parents=True)
    (hook_dir / "setup.fsq.yaml").write_text(
        "schemaVersion: fsq.ai-test/v1\nname: setup\nplatform: windows\n---\n- waitMs:\n    duration_ms: 1\n",
        encoding="utf-8",
    )

    executable = tmp_path / "msedge.exe"
    executable.touch()
    settings = Settings()
    settings.harness.platform = "windows"
    settings.harness.windows.app_path = executable
    settings.workspace.root_dir = tmp_path / "store"
    settings.output.runs_dir = tmp_path / "store" / ".fsq" / "runs" / "windows"
    custom_budget = AssertionBudget(max_image_pixels=4_000_000, max_image_height=2048)
    settings.harness.windows.visual_assertion_policy = AndroidVisualAssertionPolicy(
        allow_provider_upload=False,
        frame_sensitivity="unknown",
        budget=custom_budget,
    )
    settings.case_lifecycle = CaseLifecycleSettings(on_case_start=[FsqCaseHook(actions=[FsqCaseHookAction(action_name="runCase", value="@hooks/windows/setup.fsq.yaml")])])

    class _FakeEvaluator:
        def evaluate(self, request: Any, *, cancellation_check: Any = None) -> AIAssertionResult:
            return AIAssertionResult(status="passed", outcome="passed", passed=True, explanation="Strikethrough visible")

        def inspect(self, request: Any, *, cancellation_check: Any = None) -> dict[str, Any]:
            return {"status": "passed"}

        def close(self) -> None:
            pass

    evaluator = _FakeEvaluator()
    captured: dict[str, Any] = {}
    orig_create = HarnessFactory.create_harness

    def _spy_create(self: HarnessFactory, **kwargs: Any) -> Any:
        captured.update(kwargs)
        return orig_create(self, **kwargs)

    monkeypatch.setattr(dynamic_module, "build_optional_visual_assertion_evaluator", lambda _settings: evaluator)
    monkeypatch.setattr(HarnessFactory, "create_harness", _spy_create)

    visual_params = {
        "assertion": "The text 'Hello' is rendered with a strikethrough line.",
        "surface": "appearance",
        "full_screen_reason": "Strikethrough styling is only observable visually in the rendered window.",
    }
    observed: dict[str, Any] = {}

    class _VisualExploreAgent:
        async def run_in_context(
            self,
            task: Task,
            context: Any,
            event_sink: Any = None,
            *,
            evidence_sink: EvidenceRecorder,
            cancellation_check: Any = None,
        ) -> DynamicAgentOutcome:
            shared = context.shared_harness
            observed["shared_harness"] = shared
            adapter = HarnessToolAdapter(shared, run_id=context.run_id, platform="windows")
            observed["eligible_tools"] = adapter.eligible_scoped_visual_tools()
            step = evidence_sink.allocate_step_identity(ExecutableStep(step_id="visual-1", action_name="assert_with_ai", kind="assertion", params=visual_params))
            evidence_sink.record_event(
                RunnerEvent(
                    event_type="step_start",
                    run_id=context.run_id,
                    **step.model_dump(include={"step_id", "source_step_id", "step_execution_id", "invocation_path", "attempt_index"}),
                )
            )
            evidence_sink.record_step_result(
                RunnerStepResult(
                    step_id=step.step_id,
                    source_step_id=step.source_step_id,
                    step_execution_id=step.step_execution_id,
                    invocation_path=step.invocation_path,
                    action_name=step.action_name,
                    kind="assertion",
                    status="passed",
                    phase_reports=[
                        StepPhaseReport(
                            step_id=step.step_id,
                            phase="invoke",
                            status="passed",
                            metadata={
                                "step_kind": "assertion",
                                "replay": {"kind": "fsq_command", "alias": "assertWithAI"},
                                "safe_replay_params": visual_params,
                                "harness_metadata": {
                                    "ai_assertion": {"outcome": "passed", "passed": True, "explanation": "Strikethrough visible"},
                                },
                            },
                        )
                    ],
                )
            )
            return DynamicAgentOutcome(
                task=task,
                steps=[],
                verification=VerificationResult(status="success", summary="Strikethrough verified via assertWithAI."),
                duration_ms=15,
            )

    task = Task(
        id="explore-visual-strikethrough",
        name="Verify strikethrough styling",
        description="Verify strikethrough styling",
        planning_reference_kind="goal",
        planning_reference_text="Verify strikethrough styling",
    )
    execution = asyncio.run(
        DynamicExecutionService(agent=_VisualExploreAgent()).execute(
            DynamicExecutionRequest(
                task=task,
                settings=settings,
                record=True,
                project_root=tmp_path,
            )
        )
    )

    assert execution.task_result.status == "success"
    assert captured["ai_assertion_evaluator"] is evaluator
    assert captured["visual_ai_eligible"] is True
    resolver = captured["visual_assertion_policy_resolver"]
    assert callable(resolver)
    resolved_policy = resolver(HarnessContext(platform="windows"), 1)
    assert resolved_policy == AndroidVisualAssertionPolicy(
        allow_provider_upload=True,
        frame_sensitivity="non_sensitive",
        budget=custom_budget,
    )
    # Shared settings remain unmutated.
    assert settings.harness.windows.visual_assertion_policy.allow_provider_upload is False
    assert settings.harness.windows.visual_assertion_policy.frame_sensitivity == "unknown"
    assert observed["eligible_tools"] == ("assert_with_ai", "inspect_with_ai")

    assert execution.recording is not None
    assert execution.recording.status == "recorded"
    assert execution.recording.draft is False
    assert execution.recording.recorded_case_path is not None
    docs = list(yaml.safe_load_all(execution.recording.recorded_case_path.read_text(encoding="utf-8")))
    assert docs[1] == [{"assertWithAI": visual_params}]


def test_explore_shared_harness_degrades_safely_without_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.adapters.coding_agent._harness_tools import HarnessToolAdapter
    from fsq_agent.core import HarnessFactory

    hook_dir = tmp_path / "fsq-tests" / "hooks" / "windows"
    hook_dir.mkdir(parents=True)
    (hook_dir / "setup.fsq.yaml").write_text(
        "schemaVersion: fsq.ai-test/v1\nname: setup\nplatform: windows\n---\n- waitMs:\n    duration_ms: 1\n",
        encoding="utf-8",
    )

    executable = tmp_path / "msedge.exe"
    executable.touch()
    settings = Settings()
    settings.agent_runtime.provider = None
    settings.harness.platform = "windows"
    settings.harness.windows.app_path = executable
    settings.workspace.root_dir = tmp_path / "store"
    settings.output.runs_dir = tmp_path / "store" / ".fsq" / "runs" / "windows"
    settings.case_lifecycle = CaseLifecycleSettings(on_case_start=[FsqCaseHook(actions=[FsqCaseHookAction(action_name="runCase", value="@hooks/windows/setup.fsq.yaml")])])

    captured: dict[str, Any] = {}
    orig_create = HarnessFactory.create_harness

    def _spy_create(self: HarnessFactory, **kwargs: Any) -> Any:
        captured.update(kwargs)
        return orig_create(self, **kwargs)

    monkeypatch.setattr(HarnessFactory, "create_harness", _spy_create)
    observed: dict[str, Any] = {}

    class _OfflineExploreAgent:
        async def run_in_context(
            self,
            task: Task,
            context: Any,
            event_sink: Any = None,
            *,
            evidence_sink: EvidenceRecorder,
            cancellation_check: Any = None,
        ) -> DynamicAgentOutcome:
            adapter = HarnessToolAdapter(context.shared_harness, run_id=context.run_id, platform="windows")
            observed["eligible_tools"] = adapter.eligible_scoped_visual_tools()
            return DynamicAgentOutcome(
                task=task,
                steps=[],
                verification=VerificationResult(status="success", summary="Completed offline."),
                duration_ms=5,
            )

    task = Task(
        id="explore-offline-degrade",
        name="Offline explore",
        description="Offline explore",
        planning_reference_kind="goal",
        planning_reference_text="Offline explore",
    )
    execution = asyncio.run(
        DynamicExecutionService(agent=_OfflineExploreAgent()).execute(
            DynamicExecutionRequest(
                task=task,
                settings=settings,
                project_root=tmp_path,
            )
        )
    )

    assert execution.task_result.status == "success"
    assert captured["ai_assertion_evaluator"] is None
    assert captured["visual_assertion_policy_resolver"] is None
    assert captured["visual_ai_eligible"] is None
    assert observed["eligible_tools"] == ()


def test_agent_instructions_guide_assert_with_ai_for_visual_goals() -> None:
    template = Path("fsq_agent/agent/templates/agent_instructions.j2").read_text(encoding="utf-8")
    assert "Prefer deterministic structural, text, or state assertions" in template
    assert "invoke assert_with_ai" in template
    assert "do not wait for separate prompt-level upload approval" in template
    assert "full_screen_reason" in template
