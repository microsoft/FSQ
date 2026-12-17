# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import pytest

from fsq_agent.control_plane import ControlPlaneServer, ControlPlaneServerOptions


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("GET", "workspaces"),
        ("GET", "workspaces/checkout"),
        ("GET", "workspaces/checkout/platforms/web"),
        ("GET", "workspaces/checkout/entries"),
        ("GET", "workspaces/checkout/file"),
        ("GET", "readiness"),
        ("GET", "targets"),
        ("GET", "cases"),
        ("POST", "workspaces"),
        ("POST", "workspaces/pick-parent-directory"),
        ("POST", "workspaces/checkout/platforms"),
        ("PUT", "workspaces/checkout/platforms/web"),
        ("POST", "readiness"),
        ("POST", "runs"),
        ("POST", "runs/{request_id}/save-yaml"),
    ],
)
def test_removed_routes_are_not_available_even_with_a_valid_task(tmp_path, method, suffix):
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path / "user", project_root=tmp_path))
    request_id = server.state.reserve(platform="web", target_id="chrome", mode="explore", source={"goal": "Go"})
    path = "/api/control-plane/" + suffix.format(request_id=request_id)
    status, payload, *_ = getattr(server, f"handle_{method.lower()}")(path, {})
    assert (status, payload["code"]) == (404, "not_found")
    assert server.state.bootstrap()["activeTask"]["requestId"] == request_id
    assert not (tmp_path / "user").exists()
