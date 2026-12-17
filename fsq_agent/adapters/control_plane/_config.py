# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from fsq_agent.application import (
    ApplicationError,
    configure_azure_openai,
    configure_deepseek,
    configure_google_gemini,
    configure_kimi,
    configure_openai,
    configure_saved_github_copilot_model,
    list_deepseek_models,
    list_google_gemini_models,
    list_kimi_models,
    list_openai_models,
    list_saved_github_copilot_models,
    provider_status,
)
from fsq_agent.config import load_user_provider_config
from fsq_agent.models import ConfigurationError, ProviderAuthMode, ProviderType
from fsq_agent.providers import test_model_provider_connection

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class ConfigAPIError(Exception):
    status: int
    code: str
    message: str
    action: str


class _ProviderConfigViewBase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    type: ProviderType
    auth_mode: ProviderAuthMode = Field(serialization_alias="authMode")
    model_name: str = Field(serialization_alias="modelName")


class _SimpleApiKeyConfigView(_ProviderConfigViewBase):
    type: Literal["openai", "deepseek", "google_gemini"]
    auth_mode: Literal["api_key"] = Field(default="api_key", serialization_alias="authMode")
    api_key: str = Field(serialization_alias="apiKey")


class _KimiConfigView(_ProviderConfigViewBase):
    type: Literal["kimi"] = "kimi"
    auth_mode: Literal["api_key"] = Field(default="api_key", serialization_alias="authMode")
    region: Literal["cn", "global"]
    api_key: str = Field(serialization_alias="apiKey")


class _AzureOpenAIConfigView(_ProviderConfigViewBase):
    type: Literal["azure_openai"] = "azure_openai"
    auth_mode: Literal["api_key", "credential"] = Field(serialization_alias="authMode")
    base_url: str = Field(serialization_alias="baseUrl")
    api_key: str = Field(serialization_alias="apiKey")


class _GitHubCopilotConfigView(_ProviderConfigViewBase):
    type: Literal["github_copilot"] = "github_copilot"
    auth_mode: Literal["device_flow", "gh_cli"] = Field(serialization_alias="authMode")


class _ConfigResponseView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    provider: _SimpleApiKeyConfigView | _KimiConfigView | _AzureOpenAIConfigView | _GitHubCopilotConfigView | None = None


class _ConfigStatusView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    status: Literal["ready", "unavailable"]
    configured: bool
    provider: ProviderType | None
    auth_mode: ProviderAuthMode | None = Field(serialization_alias="authMode")
    model_name: str | None = Field(serialization_alias="modelName")
    message: str
    action: str | None = None

    def to_payload(self) -> dict[str, Any]:
        payload = self.model_dump(mode="json", by_alias=True)
        if self.action is None:
            payload.pop("action", None)
        return payload


def require_config_access(bind_host: str, peer_host: str | None) -> None:
    if not _host_resolves_exclusively_to_loopback(bind_host):
        raise ConfigAPIError(403, "config_unavailable", "Provider configuration is available only on a loopback server.", "Restart Control Plane with a loopback bind host.")
    if not _is_loopback_address(peer_host):
        raise ConfigAPIError(403, "config_unavailable", "Provider configuration is available only to loopback clients.", "Open Control Plane from this computer.")


def require_same_origin_write(origin: str | None, host: str | None) -> None:
    if not origin:
        return
    parsed = urlsplit(origin)
    if parsed.scheme != "http" or not host or parsed.netloc.casefold() != host.casefold():
        raise ConfigAPIError(403, "cross_origin_forbidden", "Cross-origin Provider configuration writes are forbidden.", "Use the local Control Plane page to change Provider configuration.")


def get_config(user_config_root: Path | None) -> dict[str, Any]:
    config = load_user_provider_config(user_config_root)
    provider = config.provider
    if provider is None:
        return _ConfigResponseView(configured=False, provider=None).model_dump(mode="json", by_alias=True)
    view: _SimpleApiKeyConfigView | _KimiConfigView | _AzureOpenAIConfigView | _GitHubCopilotConfigView
    if provider.type in {"openai", "deepseek", "google_gemini"}:
        view = _SimpleApiKeyConfigView(type=provider.type, auth_mode="api_key", model_name=provider.model, api_key=config.api_key)
    elif provider.type == "kimi":
        view = _KimiConfigView(auth_mode="api_key", region=provider.region, model_name=provider.model, api_key=config.api_key)
    elif provider.type == "azure_openai":
        view = _AzureOpenAIConfigView(
            auth_mode=provider.auth_mode,
            model_name=provider.model,
            base_url=provider.base_url,
            api_key=config.api_key,
        )
    else:
        view = _GitHubCopilotConfigView(
            auth_mode=provider.auth_mode,
            model_name=provider.model,
        )
    return _ConfigResponseView(configured=True, provider=view).model_dump(mode="json", by_alias=True)


def get_config_status(user_config_root: Path | None) -> dict[str, Any]:
    status = provider_status(user_config_root=user_config_root)
    return _ConfigStatusView(
        status=status.status,
        configured=status.configured,
        provider=status.provider,
        auth_mode=status.auth_mode,
        model_name=status.model,
        message=status.message,
        action=status.action,
    ).to_payload()


def list_saved_github_config_models(body: dict[str, Any], user_config_root: Path | None) -> dict[str, Any]:
    _require_exact_fields(body, set())
    models = list_saved_github_copilot_models(user_config_root=user_config_root)
    configured = load_user_provider_config(user_config_root)
    return {
        "modelName": configured.provider.model if configured.provider is not None else None,
        "models": [{"id": model.id, "name": model.name} for model in models],
    }


def save_github_config_model(body: dict[str, Any], user_config_root: Path | None) -> dict[str, Any]:
    _require_exact_fields(body, {"modelName"})
    if not isinstance(body["modelName"], str) or not body["modelName"].strip():
        raise ConfigAPIError(400, "invalid_provider_config", "GitHub Copilot model must be a non-empty string.", "Select an offered model and retry.")
    configure_saved_github_copilot_model(model=body["modelName"], user_config_root=user_config_root)
    return get_config(user_config_root)


def list_openai_config_models(body: dict[str, Any]) -> dict[str, Any]:
    _require_openai_fields(body, {"apiKey"})
    models = list_openai_models(api_key=body["apiKey"])
    return {"models": [{"id": model.id, "name": model.name} for model in models]}


def save_openai_config(body: dict[str, Any], user_config_root: Path | None) -> dict[str, Any]:
    _require_openai_fields(body, {"modelName", "apiKey"})
    configure_openai(model=body["modelName"], api_key=body["apiKey"], user_config_root=user_config_root)
    return get_config(user_config_root)


def list_deepseek_config_models(body: dict[str, Any]) -> dict[str, Any]:
    _require_openai_fields(body, {"apiKey"}, provider_name="DeepSeek")
    models = list_deepseek_models(api_key=body["apiKey"])
    return {"models": [{"id": model.id, "name": model.name} for model in models]}


def save_deepseek_config(body: dict[str, Any], user_config_root: Path | None) -> dict[str, Any]:
    _require_openai_fields(body, {"modelName", "apiKey"}, provider_name="DeepSeek")
    configure_deepseek(model=body["modelName"], api_key=body["apiKey"], user_config_root=user_config_root)
    return get_config(user_config_root)


def list_google_gemini_config_models(body: dict[str, Any]) -> dict[str, Any]:
    _require_openai_fields(body, {"apiKey"}, provider_name="Google Gemini")
    models = list_google_gemini_models(api_key=body["apiKey"])
    return {"models": [{"id": model.id, "name": model.name} for model in models]}


def save_google_gemini_config(body: dict[str, Any], user_config_root: Path | None) -> dict[str, Any]:
    _require_openai_fields(body, {"modelName", "apiKey"}, provider_name="Google Gemini")
    configure_google_gemini(model=body["modelName"], api_key=body["apiKey"], user_config_root=user_config_root)
    return get_config(user_config_root)


def list_kimi_config_models(body: dict[str, Any]) -> dict[str, Any]:
    _require_exact_fields(body, {"region", "apiKey"})
    region = body["region"]
    if not isinstance(region, str) or region not in {"cn", "global"} or not isinstance(body["apiKey"], str) or not body["apiKey"].strip():
        raise ConfigAPIError(400, "invalid_provider_config", "Kimi region and API key are invalid.", "Select a Kimi region and complete the API key.")
    models = list_kimi_models(region=region, api_key=body["apiKey"])
    return {"models": [{"id": model.id, "name": model.name} for model in models]}


def save_kimi_config(body: dict[str, Any], user_config_root: Path | None) -> dict[str, Any]:
    _require_exact_fields(body, {"region", "modelName", "apiKey"})
    region = body["region"]
    if not isinstance(region, str) or region not in {"cn", "global"} or not all(isinstance(body[name], str) and body[name].strip() for name in ("modelName", "apiKey")):
        raise ConfigAPIError(400, "invalid_provider_config", "Kimi region, model, and API key are invalid.", "Complete every Kimi field and retry.")
    configure_kimi(region=region, model=body["modelName"], api_key=body["apiKey"], user_config_root=user_config_root)
    return get_config(user_config_root)


def _require_openai_fields(body: dict[str, Any], fields: set[str], *, provider_name: str = "OpenAI") -> None:
    _require_exact_fields(body, fields)
    if not all(isinstance(body[name], str) and body[name].strip() for name in fields):
        raise ConfigAPIError(400, "invalid_provider_config", f"{provider_name} configuration fields must be non-empty strings.", f"Complete the required {provider_name} fields and retry.")


def save_azure_config(body: dict[str, Any], user_config_root: Path | None) -> dict[str, Any]:
    _require_exact_fields(body, {"baseUrl", "modelName", "apiKey"})
    values = {name: body[name] for name in ("baseUrl", "modelName", "apiKey")}
    if not all(isinstance(value, str) and value.strip() for value in values.values()):
        raise ConfigAPIError(400, "invalid_provider_config", "baseUrl, modelName, and apiKey must be non-empty strings.", "Complete every Azure Provider field and retry.")
    configure_azure_openai(
        base_url=values["baseUrl"],
        model=values["modelName"],
        api_key=values["apiKey"],
        auth_mode="api_key",
        user_config_root=user_config_root,
    )
    return get_config(user_config_root)


def test_saved_connection(body: dict[str, Any], user_config_root: Path | None) -> dict[str, Any]:
    _require_exact_fields(body, set())
    result = test_model_provider_connection(user_config_root=user_config_root)
    return {
        "success": True,
        "provider": result.provider,
        "modelName": result.model,
        "durationMs": round(result.duration_seconds * 1000),
    }


def map_config_exception(exc: BaseException) -> ConfigAPIError:
    if isinstance(exc, ConfigAPIError):
        return exc
    if isinstance(exc, ApplicationError) and exc.details.get("provider") in {"openai", "azure_openai", "deepseek", "google_gemini", "kimi", "github_copilot"}:
        provider = exc.details["provider"]
        name = {
            "openai": "OpenAI",
            "azure_openai": "Azure OpenAI",
            "deepseek": "DeepSeek",
            "google_gemini": "Google Gemini",
            "kimi": "Kimi",
            "github_copilot": "GitHub Copilot",
        }[provider]
        mappings = {
            "invalid_candidate": (400, "invalid_provider_config"),
            "model_not_offered": (400, "provider_model_not_offered"),
            "no_eligible_models": (400, "provider_no_eligible_models"),
            "endpoint_not_found": (404, "provider_endpoint_not_found"),
            "authentication": (401, "provider_sign_in_required" if provider == "github_copilot" else "provider_authorization_failed"),
            "access_denied": (403, "provider_access_denied"),
            "rate_limited": (429, "provider_rate_limited"),
            "timeout": (504, "provider_timeout"),
            "network": (503, "provider_unavailable"),
            "dependency_unavailable": (503, "provider_unavailable"),
            "malformed_response": (502, "provider_response_invalid"),
            "storage": (503, "provider_storage_unavailable"),
        }
        reason = exc.details.get("reason")
        if isinstance(reason, str) and reason in mappings:
            status, code = mappings[reason]
            return ConfigAPIError(status, code, exc.message, exc.action or f"Retry the {name} operation.")
        return ConfigAPIError(500, "config_internal_error", f"{name} configuration could not be completed.", "Reload the current configuration before retrying.")
    if isinstance(exc, ConfigurationError):
        message = str(exc).splitlines()[0]
        lowered = message.casefold()
        if "not configured" in lowered or "authentication is not configured" in lowered:
            return ConfigAPIError(409, "provider_unconfigured", message, "Save a Provider configuration and retry.")
        if "rate limit" in lowered:
            return ConfigAPIError(429, "provider_rate_limited", message, "Wait and retry the connection test.")
        if "timed out" in lowered:
            return ConfigAPIError(504, "provider_timeout", message, "Check network access and retry.")
        if "authentication failed" in lowered:
            return ConfigAPIError(401, "provider_authorization_failed", message, "Check the saved Provider credentials.")
        if "not found" in lowered:
            return ConfigAPIError(404, "provider_model_unavailable", message, "Check the saved model or deployment name.")
        return ConfigAPIError(400, "provider_configuration_failed", message, "Correct the Provider configuration and retry.")
    if isinstance(exc, OSError):
        return ConfigAPIError(503, "provider_storage_unavailable", "Unable to access local Provider configuration.", "Check local file permissions and retry.")
    return ConfigAPIError(500, "config_internal_error", "An unexpected Provider configuration error occurred.", "Retry or inspect the local server logs.")


def _require_exact_fields(body: dict[str, Any], expected: set[str]) -> None:
    if set(body) != expected:
        names = ", ".join(sorted(expected)) or "no fields"
        raise ConfigAPIError(400, "invalid_request", f"Request body must contain exactly {names}.", "Correct the request body and retry.")


def _host_resolves_exclusively_to_loopback(host: str) -> bool:
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except socket.gaierror:
        return False
    return bool(addresses) and all(_is_loopback_address(address) for address in addresses)


def _is_loopback_address(value: str | None) -> bool:
    if not value:
        return False
    try:
        return ipaddress.ip_address(value.split("%", 1)[0]).is_loopback
    except ValueError:
        return False
