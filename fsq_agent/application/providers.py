# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from collections.abc import Callable, Mapping
from math import isfinite
from pathlib import Path
from time import monotonic
from typing import Literal, cast

from fsq_agent.application.contracts import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode, ProviderConfigurationResult, ProviderStatusResult
from fsq_agent.config import (
    Settings,
    load_user_provider_config,
    refresh_provider_settings,
)
from fsq_agent.models import ConfigurationError
from fsq_agent.providers import (
    DeepSeekModel,
    GitHubCopilotModel,
    GitHubDeviceCode,
    GoogleGeminiModel,
    KimiModel,
    OpenAIModel,
    complete_github_copilot_device_flow,
    get_provider,
    request_github_copilot_device_code,
)

_OPENAI_FAILURES = {
    "invalid_candidate": ("OpenAI model or API key is invalid.", "Complete the model and API key fields and retry."),
    "model_not_offered": ("The selected OpenAI model is not available.", "Reload models for this API key and select an offered model."),
    "authentication": ("OpenAI rejected the API key.", "Check the candidate API key and retry."),
    "access_denied": ("OpenAI model access was denied.", "Check the key's project permissions and model access."),
    "rate_limited": ("OpenAI model discovery was rate limited.", "Check quota or wait before retrying model discovery."),
    "timeout": ("OpenAI model discovery timed out.", "Check network access and retry loading or saving the model."),
    "network": ("OpenAI model discovery is unavailable.", "Check network access and retry."),
    "malformed_response": ("OpenAI returned an invalid model response.", "Retry model discovery later."),
    "storage": ("OpenAI configuration could not be stored.", "Check local configuration permissions and retry."),
    "internal": ("OpenAI configuration could not be completed.", "Reload the current configuration before retrying."),
}
_KIMI_FAILURES = {
    "invalid_candidate": ("Kimi region, model, or API key is invalid.", "Complete the region, model, and API key fields and retry."),
    "model_not_offered": ("The selected Kimi model is not available.", "Reload models for this region and API key, then select an offered model."),
    "no_eligible_models": ("No eligible Kimi models are available.", "Check model access for the selected region or use another Provider."),
    "authentication": ("Kimi rejected the API key for the selected region.", "Check that the candidate API key belongs to the selected Kimi region."),
    "access_denied": ("Kimi model access was denied.", "Check the key's permissions and model access."),
    "rate_limited": ("Kimi model discovery was rate limited.", "Check quota or wait before retrying model discovery."),
    "timeout": ("Kimi model discovery timed out.", "Check network access and retry loading or saving the model."),
    "network": ("Kimi model discovery is unavailable.", "Check network access and retry."),
    "malformed_response": ("Kimi returned an invalid model response.", "Retry model discovery later."),
    "storage": ("Kimi configuration could not be stored.", "Check local configuration permissions and retry."),
    "internal": ("Kimi configuration could not be completed.", "Reload the current configuration before retrying."),
}


def _openai_error(reason: object) -> ApplicationError:
    reason = reason if isinstance(reason, str) and reason in _OPENAI_FAILURES else "internal"
    if reason in {"invalid_candidate", "model_not_offered", "storage"}:
        code, category = ApplicationErrorCode.CONFIGURATION_INVALID, ApplicationErrorCategory.CONFIGURATION
    elif reason == "internal":
        code, category = ApplicationErrorCode.INTERNAL_ERROR, ApplicationErrorCategory.INTERNAL
    else:
        code, category = ApplicationErrorCode.PROVIDER_UNAVAILABLE, ApplicationErrorCategory.UNAVAILABLE
    message, action = _OPENAI_FAILURES[reason]
    return ApplicationError(code=code, category=category, message=message, action=action, details={"provider": "openai", "reason": reason})


def list_openai_models(*, api_key: str) -> tuple[OpenAIModel, ...]:
    try:
        return cast("tuple[OpenAIModel, ...]", get_provider("openai").discover_models(api_key=api_key))
    except ConfigurationError as error:
        raise _openai_error(error.context.get("reason") if error.context.get("provider") == "openai" else None) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _openai_error("internal") from None


def configure_openai(*, model: str, api_key: str, user_config_root: str | Path | None = None) -> ProviderConfigurationResult:
    try:
        saved = get_provider("openai").configure(model=model, api_key=api_key, user_config_root=user_config_root)
    except ConfigurationError as error:
        raise _openai_error(error.context.get("reason") if error.context.get("provider") == "openai" else None) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _openai_error("internal") from None
    return ProviderConfigurationResult(provider="openai", auth_mode="api_key", model=saved.provider.model if saved.provider is not None else model.strip())


def _deepseek_error(reason: object) -> ApplicationError:
    error = _openai_error(reason)
    return ApplicationError(
        code=error.code,
        category=error.category,
        message=error.message.replace("OpenAI", "DeepSeek"),
        action=(error.action or "").replace("OpenAI", "DeepSeek"),
        details={"provider": "deepseek", "reason": error.details["reason"]},
    )


def list_deepseek_models(*, api_key: str) -> tuple[DeepSeekModel, ...]:
    try:
        return cast("tuple[DeepSeekModel, ...]", get_provider("deepseek").discover_models(api_key=api_key))
    except ConfigurationError as error:
        raise _deepseek_error(error.context.get("reason") if error.context.get("provider") == "deepseek" else None) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _deepseek_error("internal") from None


def configure_deepseek(*, model: str, api_key: str, user_config_root: str | Path | None = None) -> ProviderConfigurationResult:
    try:
        saved = get_provider("deepseek").configure(model=model, api_key=api_key, user_config_root=user_config_root)
    except ConfigurationError as error:
        raise _deepseek_error(error.context.get("reason") if error.context.get("provider") == "deepseek" else None) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _deepseek_error("internal") from None
    return ProviderConfigurationResult(provider="deepseek", auth_mode="api_key", model=saved.provider.model if saved.provider is not None else model.strip())


_AZURE_API_KEY_FAILURES = {
    "invalid_candidate": (
        "Azure OpenAI base URL, model, or API key is invalid.",
        "Check the Azure OpenAI base URL (/openai/v1/), deployment name, and API key, then retry.",
    ),
    "endpoint_not_found": (
        "The configured Azure OpenAI endpoint could not be found.",
        "Verify the Azure OpenAI resource base URL and retry.",
    ),
    "storage": (
        "Azure OpenAI configuration could not be stored.",
        "Check local configuration permissions and retry.",
    ),
    "authentication": (
        "Azure OpenAI rejected the API key.",
        "Check the candidate API key and retry.",
    ),
    "access_denied": (
        "Azure OpenAI access was denied for this API key.",
        "Check the key's permissions on this Azure OpenAI resource and retry.",
    ),
    "rate_limited": (
        "Azure OpenAI verification was rate limited.",
        "Wait and retry configuring Azure OpenAI.",
    ),
    "timeout": (
        "Azure OpenAI verification timed out.",
        "Check network access and retry.",
    ),
    "network": (
        "Azure OpenAI verification is unavailable.",
        "Check network access and retry.",
    ),
    "malformed_response": (
        "Azure OpenAI returned an invalid response during verification.",
        "Verify the endpoint URL and retry later.",
    ),
    "internal": (
        "Azure OpenAI configuration could not be completed.",
        "Reload the current configuration before retrying.",
    ),
}

_AZURE_CREDENTIAL_FAILURES = {
    "invalid_candidate": (
        "Azure OpenAI base URL, model, or authentication options are invalid.",
        "Check the Azure OpenAI base URL (/openai/v1/) and deployment name, and omit --api-key when using --credential.",
    ),
    "endpoint_not_found": (
        "The configured Azure OpenAI endpoint could not be found.",
        "Verify the Azure OpenAI resource base URL and retry.",
    ),
    "storage": (
        "Azure OpenAI configuration could not be stored.",
        "Check local configuration permissions and retry.",
    ),
    "authentication": (
        "Azure credential authentication failed for Azure OpenAI.",
        "Run 'az login' (or configure DefaultAzureCredential for this environment) and retry.",
    ),
    "access_denied": (
        "The active Azure credential does not have access to this Azure OpenAI resource.",
        "Ensure the signed-in Azure identity has the Cognitive Services OpenAI User role on this resource, then retry.",
    ),
    "rate_limited": (
        "Azure OpenAI credential verification was rate limited.",
        "Wait and retry configuring Azure OpenAI.",
    ),
    "timeout": (
        "Azure OpenAI credential verification timed out.",
        "Check network access and retry.",
    ),
    "network": (
        "Azure OpenAI credential verification is unavailable.",
        "Check network access and retry.",
    ),
    "malformed_response": (
        "Azure OpenAI returned an invalid response during credential verification.",
        "Verify the endpoint URL and retry later.",
    ),
    "dependency_unavailable": (
        "Azure Identity support (azure-identity) is unavailable in this environment.",
        "Reinstall fsq-agent with its dependencies or configure Azure OpenAI with an API key.",
    ),
    "internal": (
        "Azure OpenAI configuration could not be completed.",
        "Reload the current configuration before retrying.",
    ),
}


def _azure_error(reason: object, *, auth_mode: Literal["api_key", "credential"]) -> ApplicationError:
    table = _AZURE_CREDENTIAL_FAILURES if auth_mode == "credential" else _AZURE_API_KEY_FAILURES
    normalized = reason if isinstance(reason, str) and reason in table else "internal"
    if normalized in {"invalid_candidate", "endpoint_not_found", "storage"}:
        code, category = ApplicationErrorCode.CONFIGURATION_INVALID, ApplicationErrorCategory.CONFIGURATION
    elif normalized == "internal":
        code, category = ApplicationErrorCode.INTERNAL_ERROR, ApplicationErrorCategory.INTERNAL
    else:
        code, category = ApplicationErrorCode.PROVIDER_UNAVAILABLE, ApplicationErrorCategory.UNAVAILABLE
    message, action = table[normalized]
    return ApplicationError(
        code=code,
        category=category,
        message=message,
        action=action,
        details={"provider": "azure_openai", "auth_mode": auth_mode, "reason": normalized},
    )


def configure_azure_openai(
    *,
    base_url: str,
    model: str,
    api_key: str | None = None,
    auth_mode: Literal["api_key", "credential"] = "api_key",
    user_config_root: str | Path | None = None,
) -> ProviderConfigurationResult:
    if auth_mode not in {"api_key", "credential"}:
        raise _provider_error("Azure OpenAI authentication mode is invalid.", "Use api_key or credential mode and retry.", configuration=True)
    try:
        saved = get_provider("azure_openai").configure(
            base_url=base_url,
            model=model,
            api_key=api_key,
            auth_mode=auth_mode,
            user_config_root=user_config_root,
        )
    except ConfigurationError as error:
        reason = error.context.get("reason") if error.context.get("provider") == "azure_openai" else None
        raise _azure_error(reason, auth_mode=auth_mode) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _azure_error("internal", auth_mode=auth_mode) from None
    return ProviderConfigurationResult(
        provider="azure_openai",
        auth_mode=auth_mode,
        model=saved.provider.model if saved.provider is not None else model.strip(),
    )


def _gemini_error(reason: object) -> ApplicationError:
    error = _openai_error(reason)
    return ApplicationError(
        code=error.code,
        category=error.category,
        message=error.message.replace("OpenAI", "Google Gemini"),
        action=(error.action or "").replace("OpenAI", "Google Gemini"),
        details={"provider": "google_gemini", "reason": error.details["reason"]},
    )


def list_google_gemini_models(*, api_key: str) -> tuple[GoogleGeminiModel, ...]:
    try:
        return cast("tuple[GoogleGeminiModel, ...]", get_provider("google_gemini").discover_models(api_key=api_key))
    except ConfigurationError as error:
        raise _gemini_error(error.context.get("reason") if error.context.get("provider") == "google_gemini" else None) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _gemini_error("internal") from None


def configure_google_gemini(*, model: str, api_key: str, user_config_root: str | Path | None = None) -> ProviderConfigurationResult:
    try:
        saved = get_provider("google_gemini").configure(model=model, api_key=api_key, user_config_root=user_config_root)
    except ConfigurationError as error:
        raise _gemini_error(error.context.get("reason") if error.context.get("provider") == "google_gemini" else None) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _gemini_error("internal") from None
    return ProviderConfigurationResult(provider="google_gemini", auth_mode="api_key", model=saved.provider.model if saved.provider is not None else model.strip())


def _kimi_error(reason: object, *, region: object = None) -> ApplicationError:
    normalized_reason = reason if isinstance(reason, str) and reason in _KIMI_FAILURES else "internal"
    if normalized_reason in {"invalid_candidate", "model_not_offered", "no_eligible_models", "storage"}:
        code, category = ApplicationErrorCode.CONFIGURATION_INVALID, ApplicationErrorCategory.CONFIGURATION
    elif normalized_reason == "internal":
        code, category = ApplicationErrorCode.INTERNAL_ERROR, ApplicationErrorCategory.INTERNAL
    else:
        code, category = ApplicationErrorCode.PROVIDER_UNAVAILABLE, ApplicationErrorCategory.UNAVAILABLE
    message, action = _KIMI_FAILURES[normalized_reason]
    details = {"provider": "kimi", "reason": normalized_reason}
    if isinstance(region, str) and region in {"cn", "global"}:
        details["region"] = region
    return ApplicationError(code=code, category=category, message=message, action=action, details=details)


def list_kimi_models(*, region: str, api_key: str) -> tuple[KimiModel, ...]:
    if not isinstance(region, str) or region not in {"cn", "global"}:
        raise _kimi_error("invalid_candidate", region=region)
    normalized_region = cast("Literal['cn', 'global']", region)
    try:
        return cast("tuple[KimiModel, ...]", get_provider("kimi").discover_models(region=normalized_region, api_key=api_key))
    except ConfigurationError as error:
        if error.context.get("provider") == "kimi":
            raise _kimi_error(error.context.get("reason"), region=error.context.get("region", region)) from None
        raise _kimi_error("internal", region=region) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _kimi_error("internal", region=region) from None


def configure_kimi(*, region: str, model: str, api_key: str, user_config_root: str | Path | None = None) -> ProviderConfigurationResult:
    if not isinstance(region, str) or region not in {"cn", "global"} or not isinstance(model, str) or not model.strip():
        raise _kimi_error("invalid_candidate", region=region)
    normalized_region = cast("Literal['cn', 'global']", region)
    try:
        saved = get_provider("kimi").configure(region=normalized_region, model=model, api_key=api_key, user_config_root=user_config_root)
    except ConfigurationError as error:
        if error.context.get("provider") == "kimi":
            raise _kimi_error(error.context.get("reason"), region=region) from None
        raise _kimi_error("internal", region=region) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _kimi_error("internal", region=region) from None
    return ProviderConfigurationResult(provider="kimi", auth_mode="api_key", region=normalized_region, model=saved.provider.model if saved.provider is not None else model.strip())


_GITHUB_AUTH_STAGES = {"device_code", "oauth_poll", "copilot_plan", "copilot_token", "model_discovery", "model_selection", "activation"}
_GITHUB_AUTH_OAUTH_CODES = {
    "authorization_pending",
    "slow_down",
    "expired_token",
    "access_denied",
    "unsupported_grant_type",
    "incorrect_client_credentials",
    "incorrect_device_code",
    "device_flow_disabled",
    "unknown_oauth_error",
}
_GITHUB_AUTH_CODES = _GITHUB_AUTH_OAUTH_CODES | {
    "http_error",
    "timeout",
    "network_error",
    "malformed_response",
    "local_expiry",
    "cancelled",
    "unknown_plan",
    "internal_error",
    "storage",
    "model_not_offered",
    "selection_failed",
    "activation_failed",
}


def _initial_github_error(message: str, action: str, exc: Exception, *, stage: str, started: float, error_code: str = "internal_error") -> ApplicationError:
    diagnostic: dict[str, object] = {}
    context = exc.context if isinstance(exc, ConfigurationError) else {}
    candidate = context.get("diagnostic") if context.get("provider") == "github_copilot" else None
    if isinstance(candidate, Mapping):
        for key, value in candidate.items():
            valid = False
            if key == "stage":
                valid = isinstance(value, str) and value in _GITHUB_AUTH_STAGES
            elif key in {"error_code", "last_oauth_error"}:
                valid = isinstance(value, str) and value in (_GITHUB_AUTH_CODES if key == "error_code" else _GITHUB_AUTH_OAUTH_CODES)
            elif key in {"http_status", "last_http_status"}:
                valid = type(value) is int and 100 <= value <= 599
            elif key == "poll_attempts":
                valid = type(value) is int and value >= 0
            elif key in {"elapsed_seconds", "remaining_seconds", "expires_at", "poll_interval_seconds"} and type(value) in (int, float):
                try:
                    valid = isfinite(value) and (value > 0 if key in {"expires_at", "poll_interval_seconds"} else value >= 0)
                except OverflowError:
                    valid = False
            if valid:
                diagnostic[key] = value
    if stage in {"model_selection", "activation"}:
        diagnostic["stage"], diagnostic["error_code"] = stage, error_code
    diagnostic.setdefault("stage", stage)
    diagnostic.setdefault("error_code", error_code)
    diagnostic.setdefault("elapsed_seconds", max(0.0, monotonic() - started))
    return ApplicationError(
        code=ApplicationErrorCode.PROVIDER_UNAVAILABLE,
        category=ApplicationErrorCategory.UNAVAILABLE,
        message=message,
        action=action,
        details={"provider": "github_copilot", "diagnostic": diagnostic},
    )


def request_github_device_code() -> GitHubDeviceCode:
    started = monotonic()
    try:
        return request_github_copilot_device_code()
    except Exception as exc:  # noqa: BLE001 - initial authorization exposes only validated Application diagnostics.
        raise _initial_github_error("GitHub Copilot sign-in could not be started.", "Check network access and retry.", exc, stage="device_code", started=started) from None


def complete_github_configuration(
    device_code: GitHubDeviceCode, *, model: str | None, select_model: Callable[[tuple[GitHubCopilotModel, ...]], str], cancel_requested: Callable[[], bool], user_config_root: str | Path | None = None
) -> ProviderConfigurationResult:
    started = monotonic()
    stage = "oauth_poll"
    error_code = "internal_error"
    try:
        authorization = complete_github_copilot_device_flow(device_code, cancel_requested=cancel_requested)
        copilot_provider = get_provider("github_copilot")
        stage = "model_discovery"
        models = cast("tuple[GitHubCopilotModel, ...]", copilot_provider.discover_models(authorization=authorization))
        stage, error_code = "model_selection", "model_not_offered"
        if not models:
            _validate_selected_model("", models)
        error_code = "selection_failed"
        selected = model.strip() if model else select_model(models).strip()
        error_code = "model_not_offered"
        _validate_selected_model(selected, models)
        stage, error_code = "activation", "activation_failed"
        saved = copilot_provider.configure(
            auth_mode="device_flow",
            authorization=authorization,
            model=selected,
            user_config_root=user_config_root,
        )
    except Exception as exc:  # noqa: BLE001 - callback and storage failures must not expose raw exceptions.
        raise _initial_github_error("GitHub Copilot configuration failed.", "Retry sign-in and select an available model.", exc, stage=stage, started=started, error_code=error_code) from None
    return ProviderConfigurationResult(provider="github_copilot", auth_mode="device_flow", model=saved.provider.model if saved.provider is not None else selected)


_GITHUB_FAILURES = {
    "authentication": ("GitHub Copilot sign-in is required.", "Sign in again from Control Plane Settings."),
    "access_denied": ("GitHub Copilot model access was denied.", "Check the account or organization Copilot permissions, then retry."),
    "rate_limited": ("GitHub Copilot model discovery was rate limited.", "Wait and retry loading models."),
    "timeout": ("GitHub Copilot model discovery timed out.", "Check network access and retry."),
    "network": ("GitHub Copilot model discovery is temporarily unavailable.", "Check network access and retry."),
    "malformed_response": ("GitHub Copilot returned an invalid model response.", "Retry model discovery later."),
    "model_not_offered": ("The selected GitHub Copilot model is not available.", "Reload models and select an offered model."),
    "storage": ("GitHub Copilot model configuration could not be stored.", "Check local configuration permissions and retry."),
    "internal": ("GitHub Copilot model configuration could not be completed.", "Reload the current configuration before retrying."),
}


def _github_error(reason: object) -> ApplicationError:
    normalized = reason if isinstance(reason, str) and reason in _GITHUB_FAILURES else "internal"
    message, action = _GITHUB_FAILURES[normalized]
    if normalized in {"model_not_offered", "storage"}:
        code, category = ApplicationErrorCode.CONFIGURATION_INVALID, ApplicationErrorCategory.CONFIGURATION
    elif normalized == "internal":
        code, category = ApplicationErrorCode.INTERNAL_ERROR, ApplicationErrorCategory.INTERNAL
    else:
        code, category = ApplicationErrorCode.PROVIDER_UNAVAILABLE, ApplicationErrorCategory.UNAVAILABLE
    return ApplicationError(
        code=code,
        category=category,
        message=message,
        action=action,
        details={"provider": "github_copilot", "reason": normalized},
    )


_GITHUB_GH_FAILURES = {
    "gh_unavailable": (
        "GitHub CLI (`gh`) is not available on this host.",
        "Install GitHub CLI (`gh`) and run 'gh auth login --web --git-protocol https', or run 'fsq providers configure github_copilot' for Device Flow.",
    ),
    "authentication": (
        "GitHub CLI is not authenticated with a usable github.com OAuth token.",
        "Run 'gh auth login --web --git-protocol https' and retry, or run 'fsq providers configure github_copilot' for Device Flow.",
    ),
    "access_denied": (
        "The active GitHub CLI account does not have GitHub Copilot access.",
        "Confirm Copilot access for the active gh account or switch accounts via 'gh auth switch'.",
    ),
    "no_eligible_models": (
        "No eligible GitHub Copilot GPT models are available for the active GitHub CLI account.",
        "Confirm Copilot GPT-5+ model access for the active gh account or use another Provider.",
    ),
    "model_not_offered": (
        "The selected GitHub Copilot model is not available.",
        "Select an eligible GitHub Copilot GPT model ID or omit --model.",
    ),
    "invalid_candidate": (
        "GitHub Copilot model name is invalid.",
        "Provide a non-empty model ID or omit --model.",
    ),
    "rate_limited": (
        "GitHub Copilot model discovery was rate limited.",
        "Wait and retry configuring GitHub Copilot.",
    ),
    "timeout": (
        "GitHub CLI or GitHub Copilot verification timed out.",
        "Check 'gh auth status' and network access, then retry.",
    ),
    "network": (
        "GitHub Copilot verification is temporarily unavailable.",
        "Check network access and retry.",
    ),
    "malformed_response": (
        "GitHub Copilot returned an invalid response.",
        "Retry configuring GitHub Copilot later.",
    ),
    "storage": (
        "GitHub Copilot configuration could not be stored.",
        "Check local configuration permissions and retry.",
    ),
    "internal": (
        "GitHub Copilot configuration could not be completed.",
        "Reload the current configuration before retrying.",
    ),
}


def _github_gh_error(reason: object) -> ApplicationError:
    normalized = reason if isinstance(reason, str) and reason in _GITHUB_GH_FAILURES else "internal"
    message, action = _GITHUB_GH_FAILURES[normalized]
    if normalized in {"invalid_candidate", "model_not_offered", "storage"}:
        code, category = ApplicationErrorCode.CONFIGURATION_INVALID, ApplicationErrorCategory.CONFIGURATION
    elif normalized == "internal":
        code, category = ApplicationErrorCode.INTERNAL_ERROR, ApplicationErrorCategory.INTERNAL
    else:
        code, category = ApplicationErrorCode.PROVIDER_UNAVAILABLE, ApplicationErrorCategory.UNAVAILABLE
    return ApplicationError(
        code=code,
        category=category,
        message=message,
        action=action,
        details={"provider": "github_copilot", "auth_source": "gh_cli", "reason": normalized},
    )


def configure_github_copilot_from_gh(
    *,
    model: str | None = None,
    user_config_root: str | Path | None = None,
) -> ProviderConfigurationResult:
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise _github_gh_error("invalid_candidate")
    try:
        saved = get_provider("github_copilot").configure(auth_mode="gh_cli", model=model, user_config_root=user_config_root)
    except ConfigurationError as error:
        reason = error.context.get("reason") if error.context.get("provider") == "github_copilot" else None
        raise _github_gh_error(reason) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _github_gh_error("internal") from None
    selected_model = saved.provider.model if saved.provider is not None else (model.strip() if isinstance(model, str) else "")
    return ProviderConfigurationResult(provider="github_copilot", auth_mode="gh_cli", model=selected_model)


def list_saved_github_copilot_models(
    *,
    user_config_root: str | Path | None = None,
) -> tuple[GitHubCopilotModel, ...]:
    try:
        return cast("tuple[GitHubCopilotModel, ...]", get_provider("github_copilot").list_saved_models(user_config_root=user_config_root))
    except ConfigurationError as error:
        if error.context.get("auth_source") == "gh_cli":
            reason = error.context.get("reason")
            if reason == "gh_unavailable":
                message, action = _GITHUB_GH_FAILURES["gh_unavailable"]
                raise ApplicationError(
                    code=ApplicationErrorCode.PROVIDER_UNAVAILABLE,
                    category=ApplicationErrorCategory.UNAVAILABLE,
                    message=message,
                    action=action,
                    details={"provider": "github_copilot", "auth_source": "gh_cli", "reason": "authentication"},
                ) from None
            raise _github_gh_error(reason) from None
        raise _github_error(error.context.get("reason")) from None
    except Exception as error:
        if isinstance(error, ApplicationError):
            raise
        raise _github_error("internal") from None


def configure_saved_github_copilot_model(
    *,
    model: str,
    user_config_root: str | Path | None = None,
) -> ProviderConfigurationResult:
    normalized = model.strip() if isinstance(model, str) else ""
    if not normalized:
        raise _github_error("model_not_offered")
    models = list_saved_github_copilot_models(user_config_root=user_config_root)
    if normalized not in {item.id for item in models}:
        raise _github_error("model_not_offered")
    try:
        saved = get_provider("github_copilot").update_model(model=normalized, user_config_root=user_config_root)
    except ConfigurationError as error:
        raise _github_error(error.context.get("reason")) from None
    auth_mode = saved.provider.auth_mode if saved.provider is not None else "device_flow"
    return ProviderConfigurationResult(provider="github_copilot", auth_mode=auth_mode, model=saved.provider.model if saved.provider is not None else normalized)


def provider_status(*, user_config_root: str | Path | None = None) -> ProviderStatusResult:
    try:
        configured = load_user_provider_config(user_config_root)
        if configured.provider is None:
            return ProviderStatusResult(
                status="unavailable",
                configured=False,
                message="No model Provider is configured.",
                action="Run fsq providers configure.",
            )
        settings = refresh_provider_settings(Settings(), user_config_root)
        provider_impl = get_provider(configured.provider.type)
        readiness = provider_impl.check_local_status(settings)
        return ProviderStatusResult(
            status="ready" if readiness.ready else "unavailable",
            configured=True,
            provider=configured.provider.type,
            model=settings.agent_runtime.model or configured.provider.model,
            region=getattr(configured.provider, "region", None),
            auth_mode=configured.provider.auth_mode,
            message=readiness.message,
            action=readiness.action or None,
        )
    except Exception as exc:
        raise _provider_error("Provider status could not be read.", "Repair the user Provider configuration and retry.", configuration=True) from exc


def _provider_error(message: str, action: str, *, configuration: bool = False) -> ApplicationError:
    return ApplicationError(
        code=ApplicationErrorCode.CONFIGURATION_INVALID if configuration else ApplicationErrorCode.PROVIDER_UNAVAILABLE,
        category=ApplicationErrorCategory.CONFIGURATION if configuration else ApplicationErrorCategory.UNAVAILABLE,
        message=message,
        action=action,
    )


def _validate_selected_model(selected: str, models: tuple[GitHubCopilotModel, ...]) -> None:
    if selected not in {item.id for item in models}:
        raise ValueError("selected model is not offered")


__all__ = [
    "complete_github_configuration",
    "configure_azure_openai",
    "configure_deepseek",
    "configure_github_copilot_from_gh",
    "configure_google_gemini",
    "configure_kimi",
    "configure_openai",
    "configure_saved_github_copilot_model",
    "list_deepseek_models",
    "list_google_gemini_models",
    "list_kimi_models",
    "list_openai_models",
    "list_saved_github_copilot_models",
    "provider_status",
    "request_github_device_code",
]
