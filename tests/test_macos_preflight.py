# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import time

import pytest

from fsq_agent.application import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode, DoctorPlatformResult, DoctorPrerequisite, DoctorStatusDetail, QuickTestContextResult
from fsq_agent.control_plane import ControlPlaneServer, ControlPlaneServerOptions


def diagnosis(*, ready=True, provider=True):
    ok = DoctorStatusDetail(status="ready", message="Ready.")
    bad = DoctorStatusDetail(status="unavailable", message="Appium is offline.", action="Start Appium, then recheck.")
    return DoctorPlatformResult(
        platform="macos",
        status="ready" if ready and provider else "unavailable",
        checks={
            name: ok if name != "provider" or provider else bad
            for name in (
                "configuration",
                "runtime",
                "target_configuration",
                "target_availability",
                "strict_core",
                "provider",
                "suggestion_analyzer",
                "dynamic_agent",
            )
        },
        commands={"case_test": ok if ready else bad, "case_test_suggest": ok if ready and provider else bad, "case_create": ok if ready and provider else bad},
        prerequisites=[DoctorPrerequisite(identifier="appium_connect_runtime", status="ready" if ready else "unavailable", message="Managed runtime status.", commands=[])],
    )


@pytest.mark.parametrize("provider_ready", [False, True])
def test_macos_context_preserves_strict_readiness_when_provider_is_unavailable(tmp_path, monkeypatch, provider_ready):
    user_root = tmp_path / "user"
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=user_root))

    def context(request):
        assert request.platform == "macos"
        assert request.user_config_root == user_root
        return QuickTestContextResult(platform="macos", target_id=None, can_start=provider_ready, choices=(), checks=(), diagnosis=diagnosis(provider=provider_ready))

    monkeypatch.setattr("fsq_agent.adapters.control_plane._quick_test.get_quick_test_context", context)
    status, payload, _ = server.handle_get("/api/control-plane/quick-test/context", {"platform": ["macos"]})
    assert status == 200
    assert payload["canStart"] is provider_ready
    shared = payload["diagnostics"]
    assert shared["commands"]["caseTest"]["status"] == "ready"
    assert shared["commands"]["caseCreate"]["status"] == ("ready" if provider_ready else "unavailable")
    assert shared["prerequisites"][0]["identifier"] == "appium_connect_runtime"
    assert {"workspace", "workspaceName"}.isdisjoint(shared)
    assert not user_root.exists()


def test_macos_start_failure_does_not_execute_or_leave_busy(monkeypatch, tmp_path):
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user"))

    def blocked(request, **_kwargs):
        assert request.platform == "macos"
        assert request.target_id is None
        raise ApplicationError(
            code=ApplicationErrorCode.QUICK_TEST_PREREQUISITES,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message="Appium is offline.",
            action="Start Appium, then recheck.",
            details={"prerequisites": [{"identifier": "appium_connect_runtime", "status": "unavailable"}]},
        )

    monkeypatch.setattr("fsq_agent.adapters.control_plane._quick_test.prepare_quick_test", blocked)
    monkeypatch.setattr("fsq_agent.adapters.control_plane._quick_test.start_execution", lambda *_args, **_kwargs: pytest.fail("execution must not begin"))
    status, accepted = server.handle_post("/api/control-plane/quick-test/runs", {"platform": "macos", "goal": "Open Edge"})
    assert status == 202
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        terminal = server.state.snapshot(accepted["requestId"])
        if terminal["terminal"]:
            break
        time.sleep(0.01)
    else:
        pytest.fail("Preparation never reached a terminal state.")
    assert terminal["status"] == "error"
    assert terminal["error"]["code"] == "quick_test.prerequisites"
    assert terminal["error"]["details"]["prerequisites"][0]["identifier"] == "appium_connect_runtime"
    assert terminal["runId"] is None
    assert not server.state.bootstrap()["busy"]
    assert not any(tmp_path.iterdir())
