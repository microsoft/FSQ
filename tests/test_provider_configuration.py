# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from fsq_agent.agent_engine import ModelRequest, ModelResult
from fsq_agent.application import (
    ApplicationError,
    ApplicationErrorCategory,
    ApplicationErrorCode,
    list_saved_github_copilot_models,
)
from fsq_agent.config import (
    Settings,
    activate_github_copilot_provider,
    load_settings,
    load_user_provider_config,
    save_azure_openai_provider,
)
from fsq_agent.models import AgentRuntimeSettings, ConfigurationError
from fsq_agent.providers import (
    GitHubDeviceCode,
    activate_github_copilot_authorization,
    build_model_provider_session,
    complete_github_copilot_device_flow,
    request_github_copilot_device_code,
    test_model_provider_connection,
)
from fsq_agent.providers import _github_copilot as copilot


def _settings_path(tmp_path: Path) -> Path:
    path = tmp_path / "platform.yaml"
    path.write_text(
        f"""
workspace:
  root_dir: {tmp_path.as_posix()}/workspace
""",
        encoding="utf-8",
    )
    return path


def test_azure_client_uses_saved_private_key_instead_of_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_root = tmp_path / "user"
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "environment-key")
    save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="saved-model",
        api_key="saved-key",
        user_config_root=user_root,
    )
    settings = load_settings(_settings_path(tmp_path), user_config_root=user_root)

    session = build_model_provider_session(settings)

    assert session.client_config.api_key == "saved-key"
    assert session.model == "saved-model"


def test_github_client_uses_saved_custom_model_and_user_provider_token(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    activate_github_copilot_provider(
        model="custom-copilot-model",
        github_token={"access_token": "github-token"},
        provider_token={"token": "provider-token", "expires_at": time.time() + 3600, "plan": "business"},
        user_config_root=user_root,
    )
    settings = load_settings(_settings_path(tmp_path), user_config_root=user_root)

    session = build_model_provider_session(settings)

    assert session.model == "custom-copilot-model"
    assert session.client_config.api_key == "provider-token"
    assert session.client_config.base_url == "https://api.business.githubcopilot.com"


def test_runtime_missing_github_credentials_never_starts_device_flow(tmp_path: Path) -> None:
    settings = Settings(agent_runtime=AgentRuntimeSettings(provider="github_copilot"))
    settings.agent_runtime.model = "copilot-model"
    settings.agent_runtime.user_config_root = tmp_path

    with (
        patch.object(copilot, "request_github_copilot_device_code") as request_device_code,
        pytest.raises(ConfigurationError, match="Control Plane Config"),
    ):
        build_model_provider_session(settings)

    request_device_code.assert_not_called()


def test_application_preserves_saved_github_access_denied_without_sign_in_guidance(tmp_path: Path) -> None:
    denied = ConfigurationError(
        "denied",
        context={"provider": "github_copilot", "reason": "access_denied"},
    )

    with (
        patch(
            "fsq_agent.providers._github_copilot.list_saved_github_copilot_models",
            side_effect=denied,
        ),
        pytest.raises(ApplicationError) as captured,
    ):
        list_saved_github_copilot_models(user_config_root=tmp_path)

    error = captured.value
    assert error.code == ApplicationErrorCode.PROVIDER_UNAVAILABLE
    assert error.category == ApplicationErrorCategory.UNAVAILABLE
    assert error.details == {"provider": "github_copilot", "reason": "access_denied"}
    assert "access was denied" in error.message
    assert "permission" in (error.action or "").casefold()
    assert "sign in" not in f"{error.message} {error.action}".casefold()


def test_request_github_device_code_returns_observable_values_without_printing() -> None:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json.return_value = {
        "device_code": "device-secret",
        "user_code": "ABCD-EFGH",
        "verification_uri": "https://github.com/login/device",
        "interval": 7,
        "expires_in": 600,
    }

    with patch.object(copilot.httpx, "post", return_value=response) as post, patch("builtins.print") as print_mock:
        device_code = request_github_copilot_device_code()

    assert device_code.user_code == "ABCD-EFGH"
    assert device_code.verification_uri == "https://github.com/login/device"
    assert device_code.poll_interval_seconds == 7
    assert device_code.expires_at > time.time()
    assert post.call_args.kwargs["data"]["scope"] == copilot.GITHUB_OAUTH_SCOPE
    print_mock.assert_not_called()


def test_cancelled_github_device_flow_preserves_active_provider(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="azure-model",
        api_key="azure-key",
        user_config_root=user_root,
    )
    device_code = GitHubDeviceCode(
        device_code="device-secret",
        user_code="ABCD-EFGH",
        verification_uri="https://github.com/login/device",
        expires_at=time.time() + 600,
        poll_interval_seconds=1,
    )

    with pytest.raises(ConfigurationError, match="cancelled"):
        complete_github_copilot_device_flow(
            device_code,
            cancel_requested=lambda: True,
        )

    assert load_user_provider_config(user_root).provider.type == "azure_openai"  # type: ignore[union-attr]


def test_github_device_flow_cancelled_during_poll_response_does_not_commit(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="azure-model",
        api_key="azure-key",
        user_config_root=user_root,
    )
    device_code = GitHubDeviceCode(
        device_code="device-secret",
        user_code="ABCD-EFGH",
        verification_uri="https://github.com/login/device",
        expires_at=time.time() + 600,
        poll_interval_seconds=1,
    )
    cancelled = False
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json.return_value = {"access_token": "github-token"}

    def poll(*args, **kwargs):
        nonlocal cancelled
        cancelled = True
        return response

    with patch.object(copilot.time, "sleep"), patch.object(copilot.httpx, "post", side_effect=poll), pytest.raises(ConfigurationError, match="cancelled"):
        complete_github_copilot_device_flow(
            device_code,
            cancel_requested=lambda: cancelled,
        )

    assert load_user_provider_config(user_root).provider.type == "azure_openai"  # type: ignore[union-attr]


def test_completed_github_device_flow_requires_explicit_activation_to_commit(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    device_code = GitHubDeviceCode(
        device_code="device-secret",
        user_code="ABCD-EFGH",
        verification_uri="https://github.com/login/device",
        expires_at=time.time() + 600,
        poll_interval_seconds=1,
    )
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json.return_value = {"access_token": "github-token"}

    with (
        patch.object(copilot.time, "sleep"),
        patch.object(copilot.httpx, "post", return_value=response),
        patch.object(copilot, "_get_copilot_plan", return_value="enterprise"),
        patch.object(
            copilot,
            "_get_copilot_token",
            return_value=copilot.CopilotToken(token="provider-token", expires_at=time.time() + 3600),  # noqa: S106 - synthetic test credential.
        ),
    ):
        authorization = complete_github_copilot_device_flow(
            device_code,
            cancel_requested=lambda: False,
        )
    assert load_user_provider_config(user_root).provider is None

    saved = activate_github_copilot_authorization(
        authorization,
        model="copilot-model",
        user_config_root=user_root,
    )

    assert saved.provider is not None
    assert saved.provider.type == "github_copilot"
    assert saved.provider.model == "copilot-model"
    assert saved.github_token == {"access_token": "github-token"}
    assert saved.provider_token is not None
    assert saved.provider_token["token"] == "provider-token"  # noqa: S105 - synthetic test credential.
    assert saved.provider_token["plan"] == "enterprise"


def test_connection_test_uses_saved_provider_and_always_closes_session(tmp_path: Path) -> None:
    from fsq_agent.config import Settings

    user_root = tmp_path / "user"
    save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="saved-model",
        api_key="saved-key",
        user_config_root=user_root,
    )
    session = MagicMock()
    session.provider = "azure_openai"
    session.model = "saved-model"
    session.complete_sync.return_value = ModelResult(text="FSQ_OK")

    settings = Settings()
    settings.agent_runtime.reasoning_effort = "high"
    with (
        patch("fsq_agent.providers._connection_test.build_model_provider_session", return_value=session),
        patch("fsq_agent.providers._connection_test.Settings", return_value=settings),
    ):
        result = test_model_provider_connection(user_config_root=user_root)

    assert result.provider == "azure_openai"
    assert result.model == "saved-model"
    assert result.duration_seconds >= 0
    session.complete_sync.assert_called_once_with(ModelRequest(input="Reply with FSQ_OK.", reasoning_effort="low"))
    session.close_sync.assert_called_once_with()


def test_initial_copilot_application_filters_untrusted_diagnostics(monkeypatch):
    from fsq_agent.application import providers

    diagnostic = {
        "stage": "oauth_poll",
        "error_code": "timeout",
        "http_status": 503,
        "poll_attempts": 2,
        "elapsed_seconds": 1.5,
        "remaining_seconds": 42.0,
        "expires_at": 1700000600.0,
        "poll_interval_seconds": 5,
        "last_http_status": True,
        "last_oauth_error": "CANARY_ERROR",
        "body": "CANARY_BODY",
    }
    failure = ConfigurationError("CANARY_EXCEPTION", context={"provider": "github_copilot", "diagnostic": diagnostic, "token": "CANARY_TOKEN"})
    with patch.object(providers, "request_github_copilot_device_code", side_effect=failure), pytest.raises(ApplicationError) as caught:
        providers.request_github_device_code()
    result = caught.value.details["diagnostic"]
    assert result == {key: value for key, value in diagnostic.items() if key not in {"last_http_status", "last_oauth_error", "body"}}
    assert caught.value.details["provider"] == "github_copilot"
    assert caught.value.__suppress_context__ is True
    assert "CANARY" not in str(caught.value)


@pytest.mark.parametrize("value", [True, -1, float("nan"), float("inf"), 10**400, "CANARY_NUMBER"])
def test_initial_copilot_application_omits_invalid_diagnostic_numbers(value):
    from fsq_agent.application import providers

    failure = ConfigurationError(
        "CANARY_EXCEPTION", context={"provider": "github_copilot", "diagnostic": {"stage": "CANARY_STAGE", "error_code": "CANARY_CODE", "elapsed_seconds": value, "poll_attempts": True}}
    )
    with patch.object(providers, "request_github_copilot_device_code", side_effect=failure), pytest.raises(ApplicationError) as caught:
        providers.request_github_device_code()
    diagnostic = caught.value.details["diagnostic"]
    assert diagnostic["stage"] == "device_code"
    assert diagnostic["error_code"] == "internal_error"
    assert "poll_attempts" not in diagnostic
    assert type(diagnostic["elapsed_seconds"]) is float
    assert diagnostic["elapsed_seconds"] >= 0
    assert "CANARY" not in str(caught.value)


@pytest.mark.parametrize("stage", ["model_discovery", "model_selection", "activation"])
def test_initial_copilot_configuration_failure_preserves_stage_and_saved_state(tmp_path, stage):
    from fsq_agent.application import providers

    save_azure_openai_provider(base_url="https://example.openai.azure.com", model="old-model", api_key="old-secret", user_config_root=tmp_path)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    failure = OSError("CANARY_STORAGE_OR_CALLBACK")
    with (
        patch.object(providers, "complete_github_copilot_device_flow", return_value=object()),
        patch.object(
            copilot,
            "list_github_copilot_models",
            return_value=() if stage == "model_selection" else (copilot.GitHubCopilotModel("gpt-5", "GPT-5"),),
            side_effect=failure if stage == "model_discovery" else None,
        ),
        patch.object(copilot, "activate_github_copilot_authorization", side_effect=failure) as activate,
    ):
        select = MagicMock(return_value="gpt-5")
        with pytest.raises(ApplicationError) as caught:
            providers.complete_github_configuration(object(), model=None, select_model=select, cancel_requested=lambda: False, user_config_root=tmp_path)
    assert caught.value.details["diagnostic"]["stage"] == stage
    if stage == "model_selection":
        assert caught.value.details["diagnostic"]["error_code"] == "model_not_offered"
        select.assert_not_called()
    if stage != "activation":
        activate.assert_not_called()
    assert "CANARY" not in str(caught.value)
    assert caught.value.__suppress_context__ is True
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("lifetime", [0, -5, True, None, "3600", float("nan"), float("inf"), 10**400, "absent"])
def test_initial_oauth_lifetime_cannot_be_promoted_to_undated_credentials(tmp_path, monkeypatch, lifetime):
    import json

    import httpx

    from fsq_agent.application import providers

    save_azure_openai_provider(base_url="https://example.openai.azure.com", model="old-model", api_key="old-secret", user_config_root=tmp_path)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    requests = []

    def handle(request):
        requests.append(request)
        if str(request.url) == copilot.ACCESS_TOKEN_URL:
            data = {"access_token": "OAUTH_TEST_CREDENTIAL"}
            if lifetime != "absent":
                data["expires_in"] = lifetime
            return httpx.Response(200, content=json.dumps(data).encode())
        if str(request.url) == copilot.COPILOT_USER_URL:
            return httpx.Response(200, json={"copilot_plan": "individual"})
        if str(request.url) == copilot.COPILOT_TOKEN_URL:
            return httpx.Response(200, json={"token": "PROVIDER_TEST_CREDENTIAL", "expires_at": time.time() + 3600})
        return httpx.Response(200, json={"data": [{"id": "gpt-5", "name": "GPT-5"}]})

    device = GitHubDeviceCode("device", "USER", "https://github.com/login/device", time.time() + 600, 1)
    monkeypatch.setattr(copilot.time, "sleep", lambda _: None)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(copilot.httpx, "post", client.post)
        monkeypatch.setattr(copilot.httpx, "get", client.get)
        if lifetime == "absent":
            providers.complete_github_configuration(device, model="gpt-5", select_model=lambda _: "gpt-5", cancel_requested=lambda: False, user_config_root=tmp_path)
        else:
            with pytest.raises(ApplicationError) as caught:
                providers.complete_github_configuration(device, model="gpt-5", select_model=lambda _: "gpt-5", cancel_requested=lambda: False, user_config_root=tmp_path)
            assert caught.value.details["diagnostic"]["error_code"] == "malformed_response"
    saved = load_user_provider_config(tmp_path)
    if lifetime == "absent":
        assert saved.provider.type == "github_copilot"
        assert "expires_at" not in saved.github_token
        assert copilot._load_github_token(saved.github_token) == "OAUTH_TEST_CREDENTIAL"
    else:
        assert saved.provider.type == "azure_openai"
        assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before
        assert len(requests) == 1


def test_unknown_plan_retains_safe_code_through_provider_and_application(monkeypatch):
    import httpx

    from fsq_agent.application import providers

    def handle(request):
        return httpx.Response(200, json={"access_token": "OAUTH_TEST_CREDENTIAL"} if request.method == "POST" else {"copilot_plan": "UNSUPPORTED_PRIVATE_PLAN"})

    device = GitHubDeviceCode("device", "USER", "https://github.com/login/device", time.time() + 600, 1)
    monkeypatch.setattr(copilot.time, "sleep", lambda _: None)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(copilot.httpx, "post", client.post)
        monkeypatch.setattr(copilot.httpx, "get", client.get)
        with pytest.raises(ConfigurationError) as provider_error:
            complete_github_copilot_device_flow(device, cancel_requested=lambda: False)
        with pytest.raises(ApplicationError) as application_error:
            providers.complete_github_configuration(device, model="gpt-5", select_model=lambda _: "gpt-5", cancel_requested=lambda: False)
    assert provider_error.value.context["reason"] == "malformed_response"
    for error, diagnostic in ((provider_error.value, provider_error.value.context["diagnostic"]), (application_error.value, application_error.value.details["diagnostic"])):
        assert diagnostic["stage"] == "copilot_plan"
        assert diagnostic["error_code"] == "unknown_plan"
        assert "UNSUPPORTED_PRIVATE_PLAN" not in str(error)


class _FakeAzureAccessToken:
    def __init__(self, token: str) -> None:
        self.token = token


class _FakeCredentialUnavailableError(Exception):
    pass


class _FakeClientAuthenticationError(Exception):
    pass


def test_verify_azure_openai_credential_success_and_error_classification(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from fsq_agent.providers import _azure_openai as azure_mod
    from fsq_agent.providers import verify_azure_openai_credential

    scopes_seen: list[str] = []
    closed_count = 0
    requests_seen: list[httpx.Request] = []
    next_response: list[httpx.Response | Exception] = [httpx.Response(200, json={"data": []})]
    next_token_result: list[object] = [_FakeAzureAccessToken("ENTRA_SECRET_CANARY")]

    class FakeCred:
        def get_token(self, scope: str):
            scopes_seen.append(scope)
            item = next_token_result[0]
            if isinstance(item, Exception):
                raise item
            return item

        def close(self) -> None:
            nonlocal closed_count
            closed_count += 1

    monkeypatch.setattr(azure_mod, "_import_azure_identity", lambda: (FakeCred, _FakeCredentialUnavailableError, _FakeClientAuthenticationError))

    def handle(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        outcome = next_response[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    real_client = httpx.Client

    def make_client(**kwargs):
        assert kwargs["follow_redirects"] is False
        return real_client(transport=httpx.MockTransport(handle), follow_redirects=False)

    monkeypatch.setattr(azure_mod.httpx, "Client", make_client)

    verify_azure_openai_credential(base_url="https://demo.openai.azure.com/openai/v1/")
    assert scopes_seen == [azure_mod.AZURE_COGNITIVE_SERVICES_SCOPE]
    assert closed_count == 1
    assert len(requests_seen) == 1
    assert str(requests_seen[0].url) == "https://demo.openai.azure.com/openai/v1/models"
    assert requests_seen[0].headers["authorization"] == "Bearer ENTRA_SECRET_CANARY"

    cases = [
        (_FakeCredentialUnavailableError("raw secret detail"), None, "authentication"),
        (_FakeClientAuthenticationError("raw auth detail"), None, "authentication"),
        (_FakeAzureAccessToken("   "), None, "authentication"),
        (_FakeAzureAccessToken("ENTRA_SECRET_CANARY"), httpx.Response(401, text="RAW_401_BODY"), "authentication"),
        (_FakeAzureAccessToken("ENTRA_SECRET_CANARY"), httpx.Response(403, text="RAW_403_BODY"), "access_denied"),
        (_FakeAzureAccessToken("ENTRA_SECRET_CANARY"), httpx.Response(404, text="RAW_404_BODY"), "endpoint_not_found"),
        (_FakeAzureAccessToken("ENTRA_SECRET_CANARY"), httpx.Response(429, text="RAW_429_BODY"), "rate_limited"),
        (_FakeAzureAccessToken("ENTRA_SECRET_CANARY"), httpx.Response(503, text="RAW_503_BODY"), "network"),
        (_FakeAzureAccessToken("ENTRA_SECRET_CANARY"), httpx.Response(302, headers={"location": "https://evil.example"}), "malformed_response"),
        (_FakeAzureAccessToken("ENTRA_SECRET_CANARY"), httpx.Response(200, json={"not_data": []}), "malformed_response"),
        (_FakeAzureAccessToken("ENTRA_SECRET_CANARY"), httpx.Response(200, content=b"x" * (1024 * 1024 + 1)), "malformed_response"),
        (_FakeAzureAccessToken("ENTRA_SECRET_CANARY"), httpx.ReadTimeout("raw timeout"), "timeout"),
    ]
    for token_outcome, http_outcome, expected_reason in cases:
        before_closed = closed_count
        next_token_result[0] = token_outcome
        if http_outcome is not None:
            next_response[0] = http_outcome
        with pytest.raises(ConfigurationError) as caught:
            verify_azure_openai_credential(base_url="https://demo.openai.azure.com/openai/v1/")
        assert caught.value.context == {"provider": "azure_openai", "auth_mode": "credential", "reason": expected_reason}
        assert "ENTRA_SECRET_CANARY" not in str(caught.value)
        assert "RAW_" not in str(caught.value)
        assert closed_count == before_closed + 1

    with pytest.raises(ConfigurationError) as bad_url:
        verify_azure_openai_credential(base_url="https://demo.openai.azure.com/wrong")
    assert bad_url.value.context["reason"] == "invalid_candidate"

    import sys

    monkeypatch.undo()
    monkeypatch.setitem(sys.modules, "azure.identity", None)
    with pytest.raises(ConfigurationError) as dep_err:
        verify_azure_openai_credential(base_url="https://demo.openai.azure.com/openai/v1/")
    assert dep_err.value.context == {"provider": "azure_openai", "auth_mode": "credential", "reason": "dependency_unavailable"}


async def test_azure_credential_session_lifecycle_readiness_and_connection_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.agent_engine import EngineError
    from fsq_agent.providers import _azure_openai as azure_mod
    from fsq_agent.providers import check_provider_readiness

    closed = 0
    tokens = iter([_FakeAzureAccessToken("tok-init"), _FakeAzureAccessToken("tok-req"), _FakeClientAuthenticationError("expired")])

    class FakeCred:
        def get_token(self, scope: str):
            assert scope == azure_mod.AZURE_COGNITIVE_SERVICES_SCOPE
            item = next(tokens)
            if isinstance(item, Exception):
                raise item
            return item

        def close(self) -> None:
            nonlocal closed
            closed += 1

    monkeypatch.setattr(azure_mod, "_import_azure_identity", lambda: (FakeCred, _FakeCredentialUnavailableError, _FakeClientAuthenticationError))
    user_root = tmp_path / "user"
    save_azure_openai_provider(base_url="https://demo.openai.azure.com", model="cred-deploy", auth_mode="credential", user_config_root=user_root)
    settings = load_settings(_settings_path(tmp_path), user_config_root=user_root)

    session = build_model_provider_session(settings)
    assert session.client_config.metadata == {"endpoint_family": "azure_openai", "auth_mode": "credential"}
    assert session.client_config.model_name_is_deployment is True
    assert callable(session.client_config.api_key)
    assert await session.client_config.api_key() == "tok-req"
    with pytest.raises(EngineError) as auth_err:
        await session.client_config.api_key()
    assert auth_err.value.category == "authentication"
    await session.close()
    assert closed == 1

    # Pure local check_provider_readiness performs zero credential or network calls.
    monkeypatch.setattr(azure_mod, "_import_azure_identity", lambda: pytest.fail("local readiness must not acquire Azure credentials"))
    ok_readiness = check_provider_readiness(settings)
    assert ok_readiness.ready is True
    assert ok_readiness.message == "Model Provider is configured."

    invalid_settings = settings.model_copy(deep=True)
    invalid_settings.agent_runtime.base_url = "https://invalid-endpoint"
    bad_readiness = check_provider_readiness(invalid_settings)
    assert bad_readiness.ready is False

    # Verify Azure api_key candidate verification uses Authorization: Bearer and classifies HTTP failures.
    import httpx

    real_client_cls = httpx.Client
    captured_headers: list[str] = []

    def make_client(*_args, **_kwargs):
        def handler(request: httpx.Request) -> httpx.Response:
            captured_headers.append(request.headers["Authorization"])
            if request.headers["Authorization"] == "Bearer valid-key":
                return httpx.Response(200, json={"data": []})
            if request.headers["Authorization"] == "Bearer missing-endpoint":
                return httpx.Response(404)
            return httpx.Response(401)

        return real_client_cls(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(azure_mod.httpx, "Client", make_client)
    azure_mod.verify_azure_openai_candidate(base_url="https://demo.openai.azure.com/openai/v1/", auth_mode="api_key", api_key="valid-key")
    assert captured_headers[-1] == "Bearer valid-key"
    with pytest.raises(ConfigurationError) as auth_401:
        azure_mod.verify_azure_openai_candidate(base_url="https://demo.openai.azure.com/openai/v1/", auth_mode="api_key", api_key="bad-key")
    assert auth_401.value.context == {"provider": "azure_openai", "auth_mode": "api_key", "reason": "authentication"}
    with pytest.raises(ConfigurationError) as err_404:
        azure_mod.verify_azure_openai_candidate(base_url="https://demo.openai.azure.com/openai/v1/", auth_mode="api_key", api_key="missing-endpoint")
    assert err_404.value.context == {"provider": "azure_openai", "auth_mode": "api_key", "reason": "endpoint_not_found"}

    with (
        patch("fsq_agent.providers._connection_test.build_model_provider_session") as build_mock,
    ):
        fake_session = MagicMock()
        fake_session.provider = "azure_openai"
        fake_session.model = "cred-deploy"
        fake_session.complete_sync.return_value = ModelResult(text="FSQ_OK")
        build_mock.return_value = fake_session
        result = test_model_provider_connection(user_config_root=user_root)
        assert result.provider == "azure_openai"
        assert result.model == "cred-deploy"
        fake_session.close_sync.assert_called_once()


def test_azure_credential_session_reusable_after_per_call_close_sync_and_maps_connection_auth_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fsq_agent.agent_engine import EngineError
    from fsq_agent.providers import _azure_openai as azure_mod
    from fsq_agent.providers import _session as session_mod

    created_creds: list[object] = []
    closed_creds: list[object] = []

    class FakeCred:
        def __init__(self) -> None:
            self.index = len(created_creds) + 1
            created_creds.append(self)

        def get_token(self, scope: str):
            assert scope == azure_mod.AZURE_COGNITIVE_SERVICES_SCOPE
            return _FakeAzureAccessToken(f"tok-{self.index}")

        def close(self) -> None:
            closed_creds.append(self)

    seen_tokens: list[str] = []

    class FakeModelProvider:
        def __init__(self, *, api_key, **_kwargs) -> None:
            self._api_key = api_key

        def get_model(self, _model_name: str):
            return self

        async def complete(self, _request: ModelRequest) -> ModelResult:
            seen_tokens.append(await self._api_key())
            return ModelResult(text="FSQ_OK")

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(azure_mod, "_import_azure_identity", lambda: (FakeCred, _FakeCredentialUnavailableError, _FakeClientAuthenticationError))
    monkeypatch.setattr(session_mod, "create_model_provider", FakeModelProvider)

    user_root = tmp_path / "user"
    save_azure_openai_provider(base_url="https://demo.openai.azure.com", model="cred-deploy", auth_mode="credential", user_config_root=user_root)
    settings = load_settings(_settings_path(tmp_path), user_config_root=user_root)

    session = build_model_provider_session(settings)
    assert len(created_creds) == 1

    # Cycle 1: complete_sync + close_sync (plus idempotent double close_sync)
    assert session.complete_sync(ModelRequest(input="step-1")).text == "FSQ_OK"
    session.close_sync()
    session.close_sync()
    assert len(closed_creds) == 1

    # Cycle 2: reusing the same session constructs a fresh credential and closes it cleanly
    assert session.complete_sync(ModelRequest(input="step-2")).text == "FSQ_OK"
    session.close_sync()
    session.close_sync()
    assert len(created_creds) == 2
    assert len(closed_creds) == 2
    assert seen_tokens == ["tok-1", "tok-2"]

    # F3: test_model_provider_connection maps EngineError("authentication", status_code=None)
    # to the canonical authentication failure message (which Control Plane maps to HTTP 401).
    class AuthFailModelProvider:
        def __init__(self, **_kwargs) -> None:
            pass

        def get_model(self, _model_name: str):
            return self

        async def complete(self, _request: ModelRequest) -> ModelResult:
            raise EngineError("authentication", "Azure credential authentication failed for Azure OpenAI.")

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(session_mod, "create_model_provider", AuthFailModelProvider)
    with pytest.raises(ConfigurationError, match="Provider authentication failed\\. Check the saved credentials\\."):
        test_model_provider_connection(user_config_root=user_root)


def test_get_provider_azure_and_api_key_configure_validate_and_normalize_before_verification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.providers import ApiKeyProvider, BaseProvider, OpenAIModel, get_provider

    azure = get_provider("azure_openai")
    openai_provider = get_provider("openai")
    assert isinstance(azure, BaseProvider)
    assert isinstance(openai_provider, ApiKeyProvider)

    verified_urls: list[str] = []
    monkeypatch.setattr(
        "fsq_agent.providers._azure_openai.verify_azure_openai_candidate",
        lambda *, base_url, **_kwargs: verified_urls.append(base_url),
    )

    with pytest.raises(ConfigurationError) as blank_model:
        azure.configure(base_url="https://demo.openai.azure.com", model="   ", api_key="secret", auth_mode="api_key", user_config_root=tmp_path)
    assert blank_model.value.context == {"provider": "azure_openai", "auth_mode": "api_key", "reason": "invalid_candidate"}

    with pytest.raises(ConfigurationError) as placeholder_key:
        azure.configure(base_url="https://demo.openai.azure.com", model="gpt-5.4", api_key="replace-with-key", auth_mode="api_key", user_config_root=tmp_path)
    assert placeholder_key.value.context == {"provider": "azure_openai", "auth_mode": "api_key", "reason": "invalid_candidate"}
    assert verified_urls == []

    saved_azure = azure.configure(
        base_url="https://demo.openai.azure.com/openai/responses?api-version=2025-01-01",
        model=" gpt-5.4 ",
        api_key=" live-secret ",
        auth_mode="api_key",
        user_config_root=tmp_path,
    )
    assert verified_urls == ["https://demo.openai.azure.com/openai/v1/"]
    assert saved_azure.provider is not None
    assert saved_azure.provider.base_url == "https://demo.openai.azure.com/openai/v1/"
    assert saved_azure.provider.model == "gpt-5.4"

    monkeypatch.setattr(
        "fsq_agent.providers._openai.list_openai_models",
        lambda *, api_key: (OpenAIModel(id="gpt-5", name="gpt-5"),),
    )
    saved_openai = openai_provider.configure(model=" gpt-5 ", api_key="openai-secret", user_config_root=tmp_path)
    assert saved_openai.provider is not None
    assert saved_openai.provider.type == "openai"
    assert saved_openai.provider.model == "gpt-5"
