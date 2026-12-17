# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from fsq_agent.ai_services import QuickTestIntent
from fsq_agent.application import ApplicationError, ApplicationErrorCode, QuickTestPrepareRequest, create_case
from fsq_agent.application import _quick_test as preparation_module
from fsq_agent.application import _quick_test_execution as execution_module
from fsq_agent.application.contracts.doctor import DoctorChecks, DoctorCommands, DoctorPlatformResult, DoctorStatusDetail
from fsq_agent.config import Settings
from fsq_agent.core import ArtifactStore, HarnessFactory, StepRunner
from fsq_agent.models import DynamicAgentOutcome, ExecutableStep, PostActionDelaySettings, RunEvent, VerificationResult


@pytest.fixture
def explicit_web(tmp_path, monkeypatch):
    browser = tmp_path / "Google Chrome" / "chrome"
    browser.parent.mkdir()
    browser.touch()
    browser.chmod(0o755)
    settings = Settings(harness={"platform": "web"})
    runtime = preparation_module.PlatformRuntimeService
    monkeypatch.setattr(runtime, "discover_web_executables", lambda _self, channel: [browser] if channel == "chrome" else [])
    monkeypatch.setattr(runtime, "web_executable_matches_channel", lambda _self, channel, path: (channel, path) == ("chrome", browser))
    monkeypatch.setattr(runtime, "check_target_availability", lambda *_: (True, "ready", ""))
    monkeypatch.setattr(preparation_module, "load_platform_settings", lambda *a, **k: settings)
    monkeypatch.setattr(preparation_module, "validate_runtime_settings", lambda *_: None)
    monkeypatch.setattr(preparation_module, "build_quick_test_intent_analyzer", lambda _: SimpleNamespace(analyze=lambda **k: QuickTestIntent(True, "sufficient")))
    ready = DoctorStatusDetail(status="ready")
    diagnosis = DoctorPlatformResult(
        platform="web",
        preparation=ready,
        status="ready",
        checks=DoctorChecks(**dict.fromkeys(DoctorChecks.model_fields, ready)),
        commands=DoctorCommands(**dict.fromkeys(DoctorCommands.model_fields, ready)),
    )
    monkeypatch.setattr(preparation_module, "diagnose_platform_settings", lambda *a, **k: diagnosis)
    monkeypatch.setattr(execution_module, "validate_runtime_settings", lambda *_: None)
    monkeypatch.setattr(execution_module, "diagnose_platform_settings", lambda _: SimpleNamespace(commands=SimpleNamespace(case_create=SimpleNamespace(status="ready"))))
    return QuickTestPrepareRequest(
        project_directory=tmp_path,
        user_config_root=tmp_path / "user",
        platform="web",
        target_id="chrome",
        url="https://example.test/",
        goal="  Verify   product search  ",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("save", [None, False])
async def test_create_case_records_once_and_only_publishes_when_requested(explicit_web, tmp_path, monkeypatch, save):
    from fsq_agent._capability_bootstrap import build_capability_registry

    runs = []
    events = []
    monkeypatch.setattr(
        execution_module,
        "build_quick_test_case_naming_analyzer",
        lambda _: SimpleNamespace(
            suggest=lambda **kwargs: SimpleNamespace(module="shop", slug="verify-product-search"),
        ),
    )

    class Agent:
        async def run_in_context(self, task, context, event_sink=None, *, evidence_sink, cancellation_check=None):
            runs.append((context.run_id, task))
            await event_sink(RunEvent(run_id=context.run_id, task_id=task.id, type="planning_started", title="Planning", sequence=1))
            harness = HarnessFactory().create_harness(platform="web", harness_settings=self.settings.harness, artifact_store=ArtifactStore(context.run_dir))
            try:
                runner = StepRunner(
                    harness, capability_registry=build_capability_registry(platform="web"), evidence_sink=evidence_sink, post_action_delay_seconds=PostActionDelaySettings(platform=0, common=0)
                )
                assert runner.run_step(context.run_id, ExecutableStep(step_id="wait", kind="action", action_name="waitMs", params={"duration_ms": 1})).status == "passed"
                return DynamicAgentOutcome(task=task, steps=[], verification=VerificationResult(status="success", summary="Search works."))
            finally:
                harness.close()

    def factory(settings):
        agent = Agent()
        agent.settings = settings
        return agent

    result = await create_case(explicit_web.model_copy(update={"save_case": save}), agent_factory=factory, event_sink=events.append)
    [(run_id, task)] = runs
    assert task.id == "verify-product-search"
    assert task.planning_reference_kind == "goal"
    assert task.planning_reference_text == "Verify   product search"
    assert result.run_id == run_id
    assert result.status == "success"
    assert result.summary == "Search works."
    assert result.execution_result_path.is_file()
    assert any(event.get("type") == "planning_started" and event.get("run_id") == run_id for event in events)
    assert result.candidate_case_path.is_file()
    assert result.candidate_case_path.parent == result.execution_result_path.parent
    frozen = json.loads(result.execution_result_path.read_text(encoding="utf-8"))
    assert frozen["outcome"] == "success"
    destination = tmp_path / "fsq-tests/web/shop/verify-product-search.fsq.yaml"
    if save is False:
        assert result.saved_case_path is None
        assert not destination.exists()
    else:
        assert result.save_case_outcome == "created"
        assert result.saved_case_path == destination
        assert destination.is_file()
    assert not (tmp_path / ".fsq").exists()


def test_create_request_rejects_blank_goal(tmp_path):
    with pytest.raises(ValidationError, match="current goal"):
        QuickTestPrepareRequest(project_directory=tmp_path, platform="web", goal="   ")


@pytest.mark.asyncio
async def test_create_case_settings_failure_cannot_create_agent(explicit_web, monkeypatch):
    def fail_settings(*args, **kwargs):
        raise OSError("private platform details")

    monkeypatch.setattr(preparation_module, "load_platform_settings", fail_settings)
    with pytest.raises(ApplicationError) as error:
        await create_case(explicit_web, agent_factory=lambda _: pytest.fail("must reject before agent construction"))
    assert error.value.code == ApplicationErrorCode.QUICK_TEST_PREREQUISITES
    assert "private platform details" not in str(error.value.to_record())
    assert not (explicit_web.user_config_root / "quick-test").exists()
