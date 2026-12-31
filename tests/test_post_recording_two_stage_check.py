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
from fsq_agent.adapters.cli._windows_sandbox import SandboxCommandSpec, SandboxExecutionOutcome
from fsq_agent.agent_engine import ImageContent, Message, ModelRequest, ModelResult, TextContent
from fsq_agent.ai_services import CaseRepairAnalyzer, CaseRepairProposal
from fsq_agent.ai_services._case_repair import _RepairOutput
from fsq_agent.application import (
    CaseFormatRequest,
    QuickTestDiagnosis,
    QuickTestPrepareResult,
    QuickTestReplayRequest,
    QuickTestReplayResult,
    QuickTestRunResult,
    QuickTestStaticCheckResult,
    QuickTestVerifyOnSaveResult,
    execute_prepared_quick_test,
    format_case,
    run_recorded_case_static_check,
)
from fsq_agent.case_dsl import (
    REPAIR_ASSERTION_WEAKENED_ERROR_CODE,
    FsqCaseLoader,
    check_case_hygiene,
    run_case_static_check,
    validate_repair_assertion_guardrail,
)
from fsq_agent.config import Settings
from fsq_agent.models import (
    ConfigurationError,
    DynamicAgentOutcome,
    ExecutableStep,
    RunnerEvent,
    RunnerStepResult,
    StepPhaseReport,
    Task,
    VerificationResult,
    WebTarget,
)

if TYPE_CHECKING:
    from fsq_agent.core.evidence import EvidenceRecorder

WINDOWS_HEADER = "schemaVersion: fsq.ai-test/v1\nname: Demo Case\nplatform: windows\n"
WEB_HEADER = "schemaVersion: fsq.ai-test/v1\nname: Web Demo\nplatform: web\n"


def _make_recording_agent(steps: list[tuple[str, str, str, dict[str, Any]]], *, skipped_sensitive: bool = False) -> Any:
    """Build a deterministic fake Explore agent that emits the given replayable steps."""

    class _FakeExploreAgent:
        async def run_in_context(
            self,
            task: Task,
            context: Any,
            event_sink=None,
            *,
            evidence_sink: EvidenceRecorder,
            cancellation_check=None,
        ) -> DynamicAgentOutcome:
            for idx, (action_name, kind, alias, params) in enumerate(steps, start=1):
                step = evidence_sink.allocate_step_identity(ExecutableStep(step_id=f"step-{idx}", action_name=action_name, kind=kind, params=params))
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
                meta: dict[str, Any] = {
                    "replay": {"kind": "fsq_command", "alias": alias},
                    "safe_replay_params": params,
                }
                if skipped_sensitive and idx == len(steps):
                    meta = {"replay_unavailable_reason": "sensitive_parameters_redacted"}
                evidence_sink.record_step_result(
                    RunnerStepResult(
                        step_id=step.step_id,
                        source_step_id=step.source_step_id,
                        step_execution_id=step.step_execution_id,
                        invocation_path=step.invocation_path,
                        action_name=action_name,
                        kind=kind,
                        status="passed",
                        phase_reports=[StepPhaseReport(step_id=step.step_id, phase="invoke", status="passed", metadata=meta)],
                    )
                )
            return DynamicAgentOutcome(
                task=task,
                steps=[],
                verification=VerificationResult(status="success", summary="Recorded cleanly."),
                duration_ms=25,
            )

    return _FakeExploreAgent()


def _make_web_prepared(
    tmp_path: Path,
    *,
    static_check: bool = True,
    verify_on_save: bool = False,
    auto_repair: bool = False,
    save_case: str | bool = "demo/case-1",
) -> tuple[QuickTestPrepareResult, Path]:
    project_root = tmp_path / "proj"
    project_root.mkdir(parents=True, exist_ok=True)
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
        save_case=save_case,
        static_check=static_check,
        verify_on_save=verify_on_save or auto_repair,
        auto_repair=auto_repair,
    )
    return prepared, project_root


def _patch_execution_prereqs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "fsq_agent.application._quick_test_execution.diagnose_platform_settings",
        lambda _s: SimpleNamespace(commands=SimpleNamespace(case_create=SimpleNamespace(status="ready"))),
    )
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.validate_runtime_settings", lambda _s: None)


# ---------------------------------------------------------------------------
# 1. Stage A: Unified Static Check (6 Errors + 7 Warnings, parity & flags)
# ---------------------------------------------------------------------------


def test_hygiene_new_rules_positive_and_negative_samples(tmp_path: Path) -> None:
    # Positive samples: dynamic_numeric_automation_id (automation_id & parent_automation_id) + long_fixed_wait (> 3000)
    yaml_pos = (
        WINDOWS_HEADER
        + "---\n"
        + "- clickOn: {locator: {title: 'Item', automation_id: 'view_27'}}\n"
        + "- clickOn: {locator: {title: 'Child', parent_automation_id: 'item_12'}}\n"
        + "- waitMs: {duration_ms: 3500, reason: 'slow load'}\n"
    )
    case_pos = FsqCaseLoader().load_text(yaml_pos, tmp_path / "pos.fsq.yaml")
    warnings_pos = check_case_hygiene(case_pos)
    codes_pos = [w.split(":", 1)[0] for w in warnings_pos]
    assert codes_pos == [
        "case.hygiene.dynamic_numeric_automation_id",
        "case.hygiene.dynamic_numeric_automation_id",
        "case.hygiene.long_fixed_wait",
    ]

    # Negative samples: semantic IDs (no _\d+$), boundary waitMs == 3000, pure action Case with 0 assertions
    yaml_neg = (
        WINDOWS_HEADER
        + "---\n"
        + "- clickOn: {locator: {title: 'Submit', automation_id: 'submit_button', parent_automation_id: 'main_v2_panel'}}\n"
        + "- clickOn: {locator: {title: 'Tab1', automation_id: 'tab1'}}\n"
        + "- waitMs: {duration_ms: 3000, reason: 'boundary wait'}\n"
    )
    case_neg = FsqCaseLoader().load_text(yaml_neg, tmp_path / "neg.fsq.yaml")
    assert check_case_hygiene(case_neg) == []


def test_pure_action_case_without_assertions_passes_static_check_and_format(tmp_path: Path) -> None:
    case_path = tmp_path / "hook-action.fsq.yaml"
    case_path.write_text(
        WEB_HEADER + "---\n- waitMs:\n    duration_ms: 200\n    reason: setup hook\n",
        encoding="utf-8",
    )
    fmt = format_case(CaseFormatRequest(case_path=case_path, current_directory=tmp_path, mode="check"))
    assert fmt.valid is True
    assert fmt.diagnostics == []
    assert fmt.warnings == []

    static = run_recorded_case_static_check(case_path, include_warnings=True, project_root=tmp_path)
    assert static.passed is True
    assert static.errors == []
    assert static.warnings == []


def test_stage_a_unified_parity_between_case_format_and_case_create(tmp_path: Path) -> None:
    # 1. All 7 hygiene warnings match identically between format_case and run_recorded_case_static_check
    all_warnings_path = tmp_path / "all-warnings.fsq.yaml"
    all_warnings_path.write_text(
        WINDOWS_HEADER
        + "---\n"
        + "- launchApp: {extra_args: ['--user-data-dir=C:\\\\Users\\\\Public\\\\edge-20261209']}\n"
        + "- clickOn: {target: 'Close accidental popup', locator: {title: 'Close', automation_id: 'view_27'}}\n"
        + "- clickOn: {target: 'Toggle', locator: {title: 'Toggle'}, anchor: {x: 0.95, y: 0.5}}\n"
        + "- waitMs: {duration_ms: 4500}\n"
        + "- scrollOn: {locator: {title: 'Pane'}, wheel_dist: -3}\n"
        + "- scrollOn: {locator: {title: 'Pane'}, wheel_dist: -3}\n"
        + "- scrollOn: {locator: {title: 'Pane'}, wheel_dist: -3}\n"
        + "- killApp: {}\n"
        + "- launchApp: {}\n",
        encoding="utf-8",
    )
    fmt = format_case(CaseFormatRequest(case_path=all_warnings_path, current_directory=tmp_path, mode="check"))
    rec = run_recorded_case_static_check(all_warnings_path, include_warnings=True, project_root=tmp_path)
    assert fmt.valid is True
    assert rec.passed is True
    assert fmt.warnings == rec.warnings
    codes = {w.split(":", 1)[0] for w in rec.warnings}
    assert codes == {
        "case.hygiene.multiple_launches",
        "case.hygiene.timestamped_arg",
        "case.hygiene.recovery_target_hint",
        "case.hygiene.dynamic_numeric_automation_id",
        "case.hygiene.precision_anchor",
        "case.hygiene.long_fixed_wait",
        "case.hygiene.excessive_scrolls",
    }

    # 2. Hard errors rejected identically by both engines:
    # (a) YAML/Schema error
    bad_schema = tmp_path / "bad-schema.fsq.yaml"
    bad_schema.write_text("schemaVersion: fsq.ai-test/v99\nname: Bad\nplatform: web\n---\n[]\n", encoding="utf-8")
    assert format_case(CaseFormatRequest(case_path=bad_schema, current_directory=tmp_path, mode="check")).valid is False
    assert run_recorded_case_static_check(bad_schema, include_warnings=False).passed is False

    # (b) Command parameter error
    bad_param = tmp_path / "bad-param.fsq.yaml"
    bad_param.write_text(WEB_HEADER + "---\n- waitMs:\n    duration_ms: -5\n", encoding="utf-8")
    assert format_case(CaseFormatRequest(case_path=bad_param, current_directory=tmp_path, mode="check")).valid is False
    assert run_recorded_case_static_check(bad_param, include_warnings=False).passed is False

    # (c) Hook path escape error
    bad_hook = tmp_path / "bad-hook.fsq.yaml"
    bad_hook.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: Escape\nplatform: web\nonCaseStart:\n  - runCase: '@hooks/../../etc/passwd'\n---\n[]\n",
        encoding="utf-8",
    )
    assert format_case(CaseFormatRequest(case_path=bad_hook, current_directory=tmp_path, mode="check")).valid is False
    assert run_recorded_case_static_check(bad_hook, include_warnings=False, project_root=tmp_path).passed is False

    # (d) Absolute pixel coordinate error
    bad_coord = tmp_path / "bad-coord.fsq.yaml"
    bad_coord.write_text(
        WINDOWS_HEADER
        + "---\n- assertWithAI:\n    assertion: Chart is visible\n    surface: custom_canvas\n    region:\n      kind: image_rect\n      rect: {left: 0, top: 0, right: 100, bottom: 100}\n",
        encoding="utf-8",
    )
    fmt_coord = format_case(CaseFormatRequest(case_path=bad_coord, current_directory=tmp_path, mode="check"))
    rec_coord = run_recorded_case_static_check(bad_coord, include_warnings=False, project_root=tmp_path)
    assert fmt_coord.valid is False
    assert fmt_coord.diagnostics[0].code == "recording.absolute_coordinates_unsupported"
    assert rec_coord.passed is False
    assert any("recording.absolute_coordinates_unsupported" in e for e in rec_coord.errors)

    # (e) sensitive_parameters_redacted error
    clean_case = tmp_path / "clean.fsq.yaml"
    clean_case.write_text(WEB_HEADER + "---\n- waitMs:\n    duration_ms: 50\n", encoding="utf-8")
    redacted_res = run_case_static_check(
        text=clean_case.read_text(encoding="utf-8"),
        path=clean_case,
        registry_snapshot_factory=lambda p: build_capability_registry(platform=p).snapshot(),
        include_warnings=False,
        recording_skipped_calls=[{"step_id": "s1", "reason": "sensitive_parameters_redacted"}],
    )
    assert redacted_res.valid is False
    assert redacted_res.errors[0].code == "case.sensitive_parameters_redacted"


def test_no_static_check_skips_warnings_but_never_bypasses_hard_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_execution_prereqs(monkeypatch)
    # 1. With static_check=False, long_fixed_wait warning is skipped and Case still saves.
    prepared, _ = _make_web_prepared(tmp_path / "warn", static_check=False, verify_on_save=False)
    agent = _make_recording_agent([("wait_ms", "action", "waitMs", {"duration_ms": 4000, "reason": "wait"})])
    res_no_check = asyncio.run(execute_prepared_quick_test(prepared, "Long wait test", agent_factory=lambda _s: agent))
    assert res_no_check.status == "success"
    assert res_no_check.save_case_outcome == "created"
    assert res_no_check.static_check is not None
    assert res_no_check.static_check.enabled is False
    assert res_no_check.static_check.passed is True
    assert res_no_check.static_check.warnings == []

    # 2. With static_check=True (default), long_fixed_wait warning IS surfaced in static_check.warnings.
    prepared_on, _ = _make_web_prepared(tmp_path / "warn_on", static_check=True, verify_on_save=False)
    res_with_check = asyncio.run(execute_prepared_quick_test(prepared_on, "Long wait test", agent_factory=lambda _s: agent))
    assert res_with_check.static_check is not None
    assert res_with_check.static_check.enabled is True
    assert any("case.hygiene.long_fixed_wait" in w for w in res_with_check.static_check.warnings)


# ---------------------------------------------------------------------------
# 2. Stage B: Verify-Before-Publish (Non-sandbox + WSB host) — Zero Repo Pollution
# ---------------------------------------------------------------------------


def test_non_sandbox_verify_on_save_failure_creates_zero_files_in_target_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_execution_prereqs(monkeypatch)
    prepared, project_root = _make_web_prepared(tmp_path, verify_on_save=True, auto_repair=False)
    agent = _make_recording_agent([("wait_ms", "action", "waitMs", {"duration_ms": 20, "reason": "step"})])

    replayed_paths: list[Path] = []

    def fake_replay(req: QuickTestReplayRequest, **_kwargs: Any) -> QuickTestReplayResult:
        replayed_paths.append(req.case_path)
        # Target repo must still have ZERO files while cold replay runs!
        assert not (project_root / "fsq-tests").exists()
        return QuickTestReplayResult(
            run_id="cold-fail-1",
            platform="web",
            case_id="case-1",
            case_path=req.case_path,
            status="failed",
            summary="Element not found on cold replay.",
            duration_ms=50,
            resolved_target={"platform": "web"},
        )

    monkeypatch.setattr("fsq_agent.application._quick_test_replay.replay_quick_test", fake_replay)

    res = asyncio.run(execute_prepared_quick_test(prepared, "Check home", agent_factory=lambda _s: agent))
    assert len(replayed_paths) == 1
    assert replayed_paths[0] == res.candidate_case_path
    assert res.candidate_case_path is not None
    assert res.candidate_case_path.is_file()
    assert res.saved_case_path is None
    assert res.save_case_outcome == "skipped"
    # Zero files created in target repository!
    assert not (project_root / "fsq-tests").exists()
    assert res.verify_on_save is not None
    assert res.verify_on_save.status == "failed"


def test_wsb_host_verify_before_publish_zero_repo_files_on_fail_and_atomic_create_on_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project_root = tmp_path / "proj"
    project_root.mkdir()
    (project_root / "fsq.yaml").write_text("windows:\n  app: edge\n  sandbox: wsb\n", encoding="utf-8")

    from tests.test_windows_sandbox_cli import _make_recovered_wsb_candidate

    candidate = _make_recovered_wsb_candidate(tmp_path, name="WSB Verify")
    candidate_path = candidate.path

    replay_mode = {"status": "failed"}

    def fake_wsb(spec: SandboxCommandSpec, *, event_callback=None, timeout_seconds: float = 1800.0) -> SandboxExecutionOutcome:
        if spec.kind == "case_create":
            return SandboxExecutionOutcome(
                exit_code=0,
                terminal_record={
                    "type": "result",
                    "status": "success",
                    "result": {
                        "status": "success",
                        "run_id": "run-wsb-1",
                        "summary": "Recorded",
                        "candidate_case_path": str(candidate_path),
                        "recording_draft": False,
                        "warnings": [],
                    },
                },
                stderr_text="",
                recovered_candidate=candidate,
            )
        # During WSB case_test replay, target repo must NOT have any file yet!
        assert not (project_root / "fsq-tests").exists()
        assert spec.case_path == candidate_path
        st = replay_mode["status"]
        return SandboxExecutionOutcome(
            exit_code=0 if st == "success" else 1,
            terminal_record={
                "type": "result",
                "status": st,
                "result": {
                    "suite_id": "s1",
                    "status": st,
                    "total": 1,
                    "passed": 1 if st == "success" else 0,
                    "cases": [{"run_id": "r-verify", "platform": "windows", "case_id": "c1", "case_path": str(spec.case_path), "status": st, "summary": st, "duration_ms": 10, "warnings": []}],
                    "warnings": [],
                },
            },
            stderr_text="",
        )

    monkeypatch.setattr("fsq_agent.application._quick_test_execution.resolve_run_store_root", lambda _root=None: tmp_path)
    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", fake_wsb)
    monkeypatch.chdir(project_root)

    # Fail path: 0 files created in target repo, exit 1
    fail_res = CliRunner().invoke(
        cli_main.main,
        ["--output", "json", "--non-interactive", "case", "create", "--platform", "windows", "--goal", "Verify WSB", "--save", "smoke/wsb-1", "--verify-on-save"],
    )
    assert fail_res.exit_code == 1
    assert not (project_root / "fsq-tests").exists()
    fail_payload = json.loads(fail_res.output)
    assert fail_payload["result"]["saved_case_path"] is None
    assert fail_payload["result"]["verify_on_save"]["status"] == "failed"

    # Pass path: atomically created AFTER replay passes, exit 0
    replay_mode["status"] = "success"
    pass_res = CliRunner().invoke(
        cli_main.main,
        ["--output", "json", "--non-interactive", "case", "create", "--platform", "windows", "--goal", "Verify WSB", "--save", "smoke/wsb-1", "--verify-on-save"],
    )
    assert pass_res.exit_code == 0, pass_res.output
    pass_payload = json.loads(pass_res.output)
    saved = Path(pass_payload["result"]["saved_case_path"])
    assert saved.is_file()
    assert pass_payload["result"]["verify_on_save"]["status"] == "success"


# ---------------------------------------------------------------------------
# 3. Deterministic Assertion-Weakening Guardrail (`repair.assertion_weakened`)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case_name,repaired_commands_yaml",
    [
        (
            "delete_assert_visible",
            (
                "- waitMs:\n    duration_ms: 100\n"
                "- assertWithAI:\n"
                "    assertion: Dashboard chart shows positive trend\n"
                "    surface: custom_canvas\n"
                "    full_screen_reason: Full dashboard canvas check\n"
            ),
        ),
        (
            "downgrade_assert_with_ai_to_assert_visible",
            ("- assertVisible:\n    locator:\n      role: button\n      name: Submit\n- assertVisible:\n    locator:\n      role: main\n      name: Dashboard\n"),
        ),
        (
            "modify_assert_with_ai_prompt_text",
            (
                "- assertVisible:\n    locator:\n      role: button\n      name: Submit\n"
                "- assertWithAI:\n"
                "    assertion: Page looks okay\n"
                "    surface: custom_canvas\n"
                "    full_screen_reason: Full dashboard canvas check\n"
            ),
        ),
    ],
)
def test_assertion_guardrail_rejects_weakening_and_blocks_second_replay_and_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_name: str,
    repaired_commands_yaml: str,
) -> None:
    _patch_execution_prereqs(monkeypatch)
    prepared, project_root = _make_web_prepared(tmp_path / case_name, verify_on_save=True, auto_repair=True)

    agent = _make_recording_agent(
        [
            ("click_element", "action", "clickOn", {"locator": {"role": "button", "name": "Play"}}),
            ("assert_visible", "assertion", "assertVisible", {"locator": {"role": "button", "name": "Submit"}}),
            (
                "assert_with_ai",
                "assertion",
                "assertWithAI",
                {
                    "assertion": "Dashboard chart shows positive trend",
                    "surface": "custom_canvas",
                    "full_screen_reason": "Full dashboard canvas check",
                },
            ),
        ]
    )

    replay_calls: list[Path] = []

    def fake_replay(req: QuickTestReplayRequest, **_kwargs: Any) -> QuickTestReplayResult:
        replay_calls.append(req.case_path)
        return QuickTestReplayResult(
            run_id="cold-fail-1",
            platform="web",
            case_id="case-1",
            case_path=req.case_path,
            status="failed",
            summary="Step 1 failed.",
            duration_ms=40,
            resolved_target={"platform": "web"},
            diagnosis=QuickTestDiagnosis(stage="execution", failure_category="action_error", failed_step=1, summary="Step 1 failed."),
        )

    class _BadRepairAnalyzer:
        def repair(self, **_kwargs: Any) -> CaseRepairProposal:
            return CaseRepairProposal(
                summary="Weakened assertion",
                changes=("Attempted repair",),
                repaired_case_yaml=WEB_HEADER + "---\n" + repaired_commands_yaml,
            )

    monkeypatch.setattr("fsq_agent.application._quick_test_replay.replay_quick_test", fake_replay)
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.build_case_repair_analyzer", lambda _s: _BadRepairAnalyzer())

    res = asyncio.run(execute_prepared_quick_test(prepared, "Verify dashboard", agent_factory=lambda _s: agent))

    # Must hard-reject with repair.assertion_weakened, NEVER trigger 2nd replay, NEVER write to target repo!
    assert len(replay_calls) == 1
    assert res.saved_case_path is None
    assert res.save_case_outcome == "skipped"
    assert not (project_root / "fsq-tests").exists()
    assert res.verify_on_save is not None
    assert res.verify_on_save.status == "failed"
    assert res.verify_on_save.repaired is False
    assert res.verify_on_save.repair_error_code == REPAIR_ASSERTION_WEAKENED_ERROR_CODE
    assert REPAIR_ASSERTION_WEAKENED_ERROR_CODE in res.verify_on_save.warnings


def test_assertion_guardrail_direct_unit_checks_assert_text_expected_field_lock(tmp_path: Path) -> None:
    snapshot = build_capability_registry(platform="web").snapshot()
    orig = FsqCaseLoader().load_text(
        WEB_HEADER + "---\n- assertText:\n    text:\n      contains: Welcome\n",
        tmp_path / "orig.fsq.yaml",
    )
    weakened = FsqCaseLoader().load_text(
        WEB_HEADER + "---\n- assertText:\n    text:\n      contains: W\n",
        tmp_path / "weak.fsq.yaml",
    )
    with pytest.raises(ConfigurationError) as exc_info:
        validate_repair_assertion_guardrail(orig, weakened, snapshot)
    assert exc_info.value.context["code"] == REPAIR_ASSERTION_WEAKENED_ERROR_CODE


# ---------------------------------------------------------------------------
# 4. Valid Single-Round Auto-Repair Success Path + Human 1-Line Tip
# ---------------------------------------------------------------------------


def test_valid_single_round_auto_repair_triggers_exactly_one_second_replay_and_publishes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_execution_prereqs(monkeypatch)
    prepared, project_root = _make_web_prepared(tmp_path, verify_on_save=False, auto_repair=True)
    assert prepared.verify_on_save is True  # --auto-repair implies --verify-on-save

    agent = _make_recording_agent(
        [
            ("click_element", "action", "clickOn", {"locator": {"role": "button", "name": "Play"}}),
            ("click_element", "action", "clickOn", {"locator": {"role": "button", "name": "Play"}}),
            ("assert_visible", "assertion", "assertVisible", {"locator": {"role": "button", "name": "Submit"}}),
        ]
    )

    repaired_yaml = (
        WEB_HEADER
        + "---\n"
        + "- waitMs:\n"
        + "    duration_ms: 500\n"
        + "    reason: Wait for player ready\n"
        + "- clickOn:\n"
        + "    locator:\n"
        + "      role: button\n"
        + "      name: Play\n"
        + "- assertVisible:\n"
        + "    locator:\n"
        + "      role: button\n"
        + "      name: Submit\n"
    )

    replay_calls: list[Path] = []

    def fake_replay(req: QuickTestReplayRequest, **_kwargs: Any) -> QuickTestReplayResult:
        replay_calls.append(req.case_path)
        # Before the 2nd replay succeeds, target repo still has 0 files!
        assert not (project_root / "fsq-tests").exists()
        if len(replay_calls) == 1:
            return QuickTestReplayResult(
                run_id="cold-fail-1",
                platform="web",
                case_id="case-1",
                case_path=req.case_path,
                status="failed",
                summary="Duplicate Play click failed.",
                duration_ms=30,
                resolved_target={"platform": "web"},
                diagnosis=QuickTestDiagnosis(stage="execution", failure_category="action_error", failed_step=2, summary="Duplicate Play click failed."),
            )
        return QuickTestReplayResult(
            run_id="cold-pass-2",
            platform="web",
            case_id="case-1",
            case_path=req.case_path,
            status="success",
            summary="Cold strict replay passed after repair.",
            duration_ms=45,
            resolved_target={"platform": "web"},
        )

    repair_calls = 0

    class _ValidRepairAnalyzer:
        def repair(self, **_kwargs: Any) -> CaseRepairProposal:
            nonlocal repair_calls
            repair_calls += 1
            return CaseRepairProposal(
                summary="Removed duplicate Play click and added readiness wait.",
                changes=("Removed redundant clickOn(Play)", "Added 500ms waitMs"),
                repaired_case_yaml=repaired_yaml,
            )

    monkeypatch.setattr("fsq_agent.application._quick_test_replay.replay_quick_test", fake_replay)
    monkeypatch.setattr("fsq_agent.application._quick_test_execution.build_case_repair_analyzer", lambda _s: _ValidRepairAnalyzer())

    res = asyncio.run(execute_prepared_quick_test(prepared, "Play and submit", agent_factory=lambda _s: agent))

    assert repair_calls == 1
    assert len(replay_calls) == 2
    assert replay_calls[0].name == "recorded.fsq.yaml"
    assert replay_calls[1].name == "repaired.fsq.yaml"
    assert res.saved_case_path is not None
    assert res.saved_case_path.is_file()
    assert res.save_case_outcome == "created"
    assert res.verify_on_save is not None
    assert res.verify_on_save.status == "success"
    assert res.verify_on_save.run_id == "cold-pass-2"
    assert res.verify_on_save.repaired is True
    assert any("0 assertions modified or removed" in item for item in res.verify_on_save.repair_summary)


def test_cli_human_one_line_tip_and_pure_json_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved_path = tmp_path / "fsq-tests" / "web" / "demo" / "tip.fsq.yaml"
    saved_path.parent.mkdir(parents=True, exist_ok=True)
    saved_path.write_text(WEB_HEADER + "---\n- waitMs:\n    duration_ms: 10\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    async def fake_run_quick_test(request, *, agent_factory, event_sink=None, check_cancelled=None):
        return QuickTestRunResult(
            platform="web",
            target_id="chrome",
            target=WebTarget(browser_channel="chrome", browser_executable_path=Path("/usr/bin/chrome")),
            application="https://example.com",
            run_id="run-tip-1",
            status="success",
            summary="Saved cleanly",
            saved_case_path=saved_path,
            save_case_outcome="created",
        )

    monkeypatch.setattr(cli_main, "run_quick_test", fake_run_quick_test)
    runner = CliRunner()

    # Human mode without --verify-on-save -> emits exact 1-line tip
    human_res = runner.invoke(
        cli_main.main,
        ["case", "create", "--platform", "web", "--goal", "Check tip", "--save", "demo/tip"],
    )
    assert human_res.exit_code == 0, human_res.output
    assert "Tip: pass --verify-on-save --auto-repair to cold-replay and guard-repair before saving to your repo." in human_res.output

    # Human mode post-notes go to stderr so stdout never has trailing plain text after the JSON body
    assert "Tip: pass --verify-on-save" not in human_res.stdout
    assert human_res.stdout.rstrip().endswith("}")

    # JSON mode -> pure JSON, NO tip text
    json_res = runner.invoke(
        cli_main.main,
        ["--output", "json", "case", "create", "--platform", "web", "--goal", "Check tip", "--save", "demo/tip"],
    )
    assert json_res.exit_code == 0, json_res.output
    parsed = json.loads(json_res.stdout)
    assert parsed["type"] == "result"
    assert "Tip: pass --verify-on-save" not in json_res.output


def test_cli_json_and_jsonl_stdout_purity_on_auto_repair_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved_path = tmp_path / "fsq-tests" / "web" / "demo" / "repaired.fsq.yaml"
    saved_path.parent.mkdir(parents=True, exist_ok=True)
    saved_path.write_text(WEB_HEADER + "---\n- waitMs:\n    duration_ms: 100\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    async def fake_run_quick_test(request, *, agent_factory, event_sink=None, check_cancelled=None):
        return QuickTestRunResult(
            platform="web",
            target_id="chrome",
            target=WebTarget(browser_channel="chrome", browser_executable_path=Path("/usr/bin/chrome")),
            application="https://example.com",
            run_id="run-repair-json-1",
            status="success",
            summary="Saved after single-round guarded auto-repair",
            saved_case_path=saved_path,
            save_case_outcome="created",
            static_check=QuickTestStaticCheckResult(
                enabled=True,
                passed=True,
                errors=[],
                warnings=["case.hygiene.long_fixed_wait: step 1"],
            ),
            verify_on_save=QuickTestVerifyOnSaveResult(
                status="success",
                summary="Cold strict replay passed after repair.",
                run_id="run-verify-2",
                case_path=saved_path,
                repaired=True,
                repair_summary=["Removed redundant clickOn", "0 assertions modified or removed"],
            ),
        )

    monkeypatch.setattr(cli_main, "run_quick_test", fake_run_quick_test)
    runner = CliRunner()

    # --output json + --auto-repair: stdout must be 100% pure JSON
    json_res = runner.invoke(
        cli_main.main,
        ["--output", "json", "case", "create", "--platform", "web", "--goal", "Auto repair purity", "--save", "demo/repaired", "--auto-repair"],
    )
    assert json_res.exit_code == 0, json_res.output
    parsed = json.loads(json_res.stdout)
    assert parsed["type"] == "result"
    assert parsed["result"]["verify_on_save"]["repaired"] is True
    assert "Auto-repair succeeded" not in json_res.output
    assert "Static check warnings" not in json_res.output
    assert "Tip: pass --verify-on-save" not in json_res.output

    # --output jsonl + --auto-repair: every stdout line must be valid JSON
    jsonl_res = runner.invoke(
        cli_main.main,
        ["--output", "jsonl", "case", "create", "--platform", "web", "--goal", "Auto repair purity", "--save", "demo/repaired", "--auto-repair"],
    )
    assert jsonl_res.exit_code == 0, jsonl_res.output
    lines = [line for line in jsonl_res.stdout.splitlines() if line.strip()]
    assert len(lines) >= 1
    records = [json.loads(line) for line in lines]
    assert records[-1]["type"] == "result"
    assert records[-1]["result"]["verify_on_save"]["repaired"] is True
    assert "Auto-repair succeeded" not in jsonl_res.output


def test_case_repair_analyzer_multimodal_screenshot_uia_excerpt_and_graceful_fallback(tmp_path: Path) -> None:
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    shot_path = tmp_path / "failure.png"
    shot_path.write_bytes(png_bytes)
    missing_path = tmp_path / "does-not-exist.png"

    captured_requests: list[ModelRequest[Any]] = []

    class _FakeSession:
        def complete_sync(self, request: ModelRequest[Any]) -> ModelResult[Any]:
            captured_requests.append(request)
            return ModelResult(
                text="{}",
                parsed_output=_RepairOutput(
                    summary="Narrowed locator",
                    changes=["Added parent_title to clickOn"],
                    repaired_case_yaml=WINDOWS_HEADER + "---\n- waitMs:\n    duration_ms: 500\n",
                ),
            )

        def close_sync(self) -> None:
            return None

    # 1. With real PNG + missing path + UIA snapshot excerpt -> multimodal Message with TextContent + ImageContent
    analyzer = CaseRepairAnalyzer(_FakeSession())  # type: ignore[arg-type]
    proposal = analyzer.repair(
        goal="Click Save in Settings",
        candidate_case_yaml=WINDOWS_HEADER + "---\n- clickOn:\n    locator:\n      title: Save\n",
        failed_step=1,
        error_summary="Multiple controls matched title='Save'",
        screenshot_paths=[str(missing_path), str(shot_path)],
        uia_snapshot_excerpt='{"title": "Settings", "children": [{"title": "Save", "control_type": "Button"}]}',
    )
    assert proposal.repaired_case_yaml is not None
    assert len(captured_requests) == 1
    req_input = captured_requests[0].input
    assert isinstance(req_input, tuple)
    assert len(req_input) == 1
    assert isinstance(req_input[0], Message)
    parts = req_input[0].content
    assert len(parts) == 2
    assert isinstance(parts[0], TextContent)
    assert isinstance(parts[1], ImageContent)
    assert parts[1].mime_type == "image/png"
    assert parts[1].data == png_bytes
    # Prompt includes UIA excerpt, valid YAML object syntax examples, and locator-narrowing + assertion-locking rules
    assert "uia_snapshot_excerpt" in parts[0].text
    assert "waitMs:" in parts[0].text
    assert "duration_ms:" in parts[0].text
    assert "parent_title" in parts[0].text
    assert "NEVER emit bare scalar forms" in parts[0].text

    # 2. Missing screenshot only -> graceful text-only fallback
    analyzer.repair(
        goal="Click Save in Settings",
        candidate_case_yaml=WINDOWS_HEADER + "---\n- clickOn:\n    locator:\n      title: Save\n",
        failed_step=1,
        error_summary="Multiple controls matched title='Save'",
        screenshot_paths=[str(missing_path)],
        uia_snapshot_excerpt=None,
    )
    assert len(captured_requests) == 2
    assert isinstance(captured_requests[1].input, str)


def test_assertion_guardrail_allows_locator_narrowing_for_disambiguation(tmp_path: Path) -> None:
    snapshot = build_capability_registry(platform="windows").snapshot()
    orig = FsqCaseLoader().load_text(
        WINDOWS_HEADER + "---\n- assertVisible:\n    locator:\n      title: Save\n",
        tmp_path / "orig-win.fsq.yaml",
    )
    narrowed = FsqCaseLoader().load_text(
        WINDOWS_HEADER + "---\n- assertVisible:\n    locator:\n      title: Save\n      control_type: Button\n      parent_title: Settings\n      index: 0\n",
        tmp_path / "narrowed-win.fsq.yaml",
    )
    # Narrowing locator fields to resolve multi-match ambiguity must pass without error
    validate_repair_assertion_guardrail(orig, narrowed, snapshot)
