# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from fsq_agent.config import (
    Settings,
    UserProviderConfig,
    save_azure_openai_provider,
    save_deepseek_provider,
    save_google_gemini_provider,
    save_kimi_provider,
    save_openai_provider,
    update_github_copilot_model,
    validate_provider_settings,
)
from fsq_agent.models import PROVIDER_SPECS, ConfigurationError, ProviderSpec, ProviderType
from fsq_agent.providers import _azure_openai, _deepseek, _github_copilot, _google_gemini, _kimi, _openai

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from fsq_agent.providers._client_config import ProviderClientConfig
    from fsq_agent.providers._connection_test import ProviderConnectionTestResult
    from fsq_agent.providers._github_copilot import GitHubCopilotAuthorization


@dataclass(frozen=True)
class ProviderReadiness:
    ready: bool
    code: str
    message: str
    action: str


class BaseProvider(ABC):
    spec: ClassVar[ProviderSpec]

    @abstractmethod
    def prepare_client_config(self, settings: Settings, *, allow_refresh: bool = True) -> ProviderClientConfig:
        """Build client configuration for this Provider, optionally allowing silent refresh."""

    def _validate_local_credentials(self, settings: Settings) -> None:
        _ = settings

    def check_local_status(self, settings: Settings) -> ProviderReadiness:
        """Validate local configuration and required credential fields with zero network I/O."""
        try:
            validate_provider_settings(settings)
            self._validate_local_credentials(settings)
        except ConfigurationError as exc:
            message = str(exc).splitlines()[0] if str(exc) else "Model Provider configuration is incomplete."
            return ProviderReadiness(
                ready=False,
                code="provider_invalid_configuration",
                message=message,
                action="Reconfigure Provider in Control Plane Settings or via 'fsq providers configure'.",
            )
        except Exception:  # noqa: BLE001 - local status always returns a safe classified result.
            return ProviderReadiness(
                ready=False,
                code="provider_invalid_configuration",
                message="Model Provider configuration is invalid.",
                action="Reconfigure Provider in Control Plane Settings or via 'fsq providers configure'.",
            )
        return ProviderReadiness(
            ready=True,
            code="provider_configured",
            message="Model Provider is configured.",
            action="",
        )

    def discover_models(self, **kwargs: Any) -> tuple[Any, ...]:
        _ = kwargs
        raise ConfigurationError(
            f"Provider '{self.spec.provider}' does not support model discovery.",
            context={"provider": self.spec.provider, "reason": "invalid_candidate"},
        )

    def list_saved_models(self, *, user_config_root: str | Path | None = None) -> tuple[Any, ...]:
        _ = user_config_root
        raise ConfigurationError(
            f"Provider '{self.spec.provider}' does not support saved-session model discovery.",
            context={"provider": self.spec.provider, "reason": "invalid_candidate"},
        )

    def verify_candidate(self, **kwargs: Any) -> None:
        _ = kwargs

    @abstractmethod
    def configure(self, **kwargs: Any) -> UserProviderConfig:
        """Verify candidate configuration without inference and persist atomically."""

    def update_model(self, *, model: str, user_config_root: str | Path | None = None) -> UserProviderConfig:
        _ = (model, user_config_root)
        raise ConfigurationError(
            f"Provider '{self.spec.provider}' requires full configuration updates.",
            context={"provider": self.spec.provider, "reason": "invalid_candidate"},
        )

    def test_connection(self, user_config_root: str | Path | None = None) -> ProviderConnectionTestResult:
        from fsq_agent.providers._connection_test import test_model_provider_connection

        return test_model_provider_connection(user_config_root=user_config_root)


class ApiKeyProvider(BaseProvider):
    @abstractmethod
    def _build_client(self, settings: Settings) -> ProviderClientConfig: ...

    @abstractmethod
    def _list_models(self, *, api_key: str, region: Literal["cn", "global"] | None = None) -> tuple[Any, ...]: ...

    @abstractmethod
    def _save(
        self,
        *,
        model: str,
        api_key: str,
        region: Literal["cn", "global"] | None = None,
        user_config_root: str | Path | None = None,
    ) -> UserProviderConfig: ...

    def prepare_client_config(self, settings: Settings, *, allow_refresh: bool = True) -> ProviderClientConfig:
        _ = allow_refresh
        return self._build_client(settings)

    def discover_models(self, *, api_key: str, region: Literal["cn", "global"] | None = None) -> tuple[Any, ...]:
        return self._list_models(api_key=api_key, region=region)

    def verify_candidate(
        self,
        *,
        model: str,
        api_key: str,
        region: Literal["cn", "global"] | None = None,
    ) -> None:
        if not isinstance(model, str) or not model.strip():
            context: dict[str, object] = {"provider": self.spec.provider, "reason": "invalid_candidate"}
            if region is not None:
                context["region"] = region
            raise ConfigurationError(f"{self.spec.provider} model name is invalid.", context=context)
        if self.spec.requires_region and (not isinstance(region, str) or region not in {"cn", "global"}):
            raise ConfigurationError(
                f"{self.spec.provider} region is invalid.",
                context={"provider": self.spec.provider, "reason": "invalid_candidate"},
            )
        normalized_model = model.strip()
        models = self.discover_models(api_key=api_key, region=region)
        if not models and self.spec.requires_region:
            context = {"provider": self.spec.provider, "reason": "no_eligible_models"}
            if region is not None:
                context["region"] = region
            raise ConfigurationError("No eligible models are available.", context=context)
        if normalized_model not in {item.id for item in models}:
            context = {"provider": self.spec.provider, "reason": "model_not_offered"}
            if region is not None:
                context["region"] = region
            raise ConfigurationError("The selected model is not available.", context=context)

    def configure(
        self,
        *,
        model: str,
        api_key: str,
        region: Literal["cn", "global"] | None = None,
        user_config_root: str | Path | None = None,
    ) -> UserProviderConfig:
        self.verify_candidate(model=model, api_key=api_key, region=region)
        return self._save(model=model.strip(), api_key=api_key, region=region, user_config_root=user_config_root)


class _OpenAIProvider(ApiKeyProvider):
    spec: ClassVar[ProviderSpec] = PROVIDER_SPECS["openai"]

    def _build_client(self, settings: Settings) -> ProviderClientConfig:
        return _openai.build_openai_client_config(settings)

    def _list_models(self, *, api_key: str, region: Literal["cn", "global"] | None = None) -> tuple[Any, ...]:
        _ = region
        return _openai.list_openai_models(api_key=api_key)

    def _save(
        self,
        *,
        model: str,
        api_key: str,
        region: Literal["cn", "global"] | None = None,
        user_config_root: str | Path | None = None,
    ) -> UserProviderConfig:
        _ = region
        return save_openai_provider(model=model, api_key=api_key, user_config_root=user_config_root)


class _DeepSeekProvider(ApiKeyProvider):
    spec: ClassVar[ProviderSpec] = PROVIDER_SPECS["deepseek"]

    def _build_client(self, settings: Settings) -> ProviderClientConfig:
        return _deepseek.build_deepseek_client_config(settings)

    def _list_models(self, *, api_key: str, region: Literal["cn", "global"] | None = None) -> tuple[Any, ...]:
        _ = region
        return _deepseek.list_deepseek_models(api_key=api_key)

    def _save(
        self,
        *,
        model: str,
        api_key: str,
        region: Literal["cn", "global"] | None = None,
        user_config_root: str | Path | None = None,
    ) -> UserProviderConfig:
        _ = region
        return save_deepseek_provider(model=model, api_key=api_key, user_config_root=user_config_root)


class _GoogleGeminiProvider(ApiKeyProvider):
    spec: ClassVar[ProviderSpec] = PROVIDER_SPECS["google_gemini"]

    def _build_client(self, settings: Settings) -> ProviderClientConfig:
        return _google_gemini.build_google_gemini_client_config(settings)

    def _list_models(self, *, api_key: str, region: Literal["cn", "global"] | None = None) -> tuple[Any, ...]:
        _ = region
        return _google_gemini.list_google_gemini_models(api_key=api_key)

    def _save(
        self,
        *,
        model: str,
        api_key: str,
        region: Literal["cn", "global"] | None = None,
        user_config_root: str | Path | None = None,
    ) -> UserProviderConfig:
        _ = region
        return save_google_gemini_provider(model=model, api_key=api_key, user_config_root=user_config_root)


class _KimiProvider(ApiKeyProvider):
    spec: ClassVar[ProviderSpec] = PROVIDER_SPECS["kimi"]

    def _build_client(self, settings: Settings) -> ProviderClientConfig:
        return _kimi.build_kimi_client_config(settings)

    def _list_models(self, *, api_key: str, region: Literal["cn", "global"] | None = None) -> tuple[Any, ...]:
        if region not in {"cn", "global"}:
            raise ConfigurationError("Kimi region is invalid.", context={"provider": "kimi", "reason": "invalid_candidate"})
        return _kimi.list_kimi_models(region=region, api_key=api_key)

    def _save(
        self,
        *,
        model: str,
        api_key: str,
        region: Literal["cn", "global"] | None = None,
        user_config_root: str | Path | None = None,
    ) -> UserProviderConfig:
        if region not in {"cn", "global"}:
            raise ConfigurationError("Kimi region is invalid.", context={"provider": "kimi", "reason": "invalid_candidate"})
        return save_kimi_provider(region=region, model=model, api_key=api_key, user_config_root=user_config_root)


class _AzureOpenAIProvider(BaseProvider):
    spec: ClassVar[ProviderSpec] = PROVIDER_SPECS["azure_openai"]

    def prepare_client_config(self, settings: Settings, *, allow_refresh: bool = True) -> ProviderClientConfig:
        _ = allow_refresh
        return _azure_openai.build_azure_openai_client_config(settings)

    def verify_candidate(
        self,
        *,
        base_url: str,
        auth_mode: Literal["api_key", "credential"] = "api_key",
        api_key: str | None = None,
    ) -> None:
        if auth_mode == "credential":
            _azure_openai.verify_azure_openai_credential(base_url=base_url)
            return
        _azure_openai.verify_azure_openai_candidate(base_url=base_url, auth_mode="api_key", api_key=api_key)

    def configure(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        auth_mode: Literal["api_key", "credential"] = "api_key",
        user_config_root: str | Path | None = None,
    ) -> UserProviderConfig:
        if auth_mode not in {"api_key", "credential"}:
            raise ConfigurationError(
                "Azure OpenAI authentication mode is invalid.",
                context={"provider": "azure_openai", "reason": "invalid_candidate"},
            )
        if not isinstance(model, str) or not model.strip():
            raise ConfigurationError(
                "Azure OpenAI model deployment name is required.",
                context={"provider": "azure_openai", "auth_mode": auth_mode, "reason": "invalid_candidate"},
            )
        normalized_url = _azure_openai.normalize_azure_openai_base_url(base_url, auth_mode=auth_mode)
        normalized_model = model.strip()
        if auth_mode == "credential":
            if api_key is not None and (not isinstance(api_key, str) or api_key.strip()):
                raise ConfigurationError(
                    "Azure OpenAI credential mode does not accept an API key.",
                    context={"provider": "azure_openai", "auth_mode": "credential", "reason": "invalid_candidate"},
                )
            self.verify_candidate(base_url=normalized_url, auth_mode="credential")
            return save_azure_openai_provider(
                base_url=normalized_url,
                model=normalized_model,
                auth_mode="credential",
                user_config_root=user_config_root,
            )
        if not isinstance(api_key, str) or not api_key.strip() or api_key.strip().lower().startswith("replace-with"):
            raise ConfigurationError(
                "Azure OpenAI API key is invalid.",
                context={"provider": "azure_openai", "auth_mode": "api_key", "reason": "invalid_candidate"},
            )
        normalized_key = api_key.strip()
        self.verify_candidate(base_url=normalized_url, auth_mode="api_key", api_key=normalized_key)
        return save_azure_openai_provider(
            base_url=normalized_url,
            model=normalized_model,
            api_key=normalized_key,
            auth_mode="api_key",
            user_config_root=user_config_root,
        )


class _GitHubCopilotProvider(BaseProvider):
    spec: ClassVar[ProviderSpec] = PROVIDER_SPECS["github_copilot"]

    def prepare_client_config(self, settings: Settings, *, allow_refresh: bool = True) -> ProviderClientConfig:
        return _github_copilot.build_github_copilot_client_config(settings, allow_refresh=allow_refresh)

    def _validate_local_credentials(self, settings: Settings) -> None:
        _github_copilot.validate_github_copilot_local_credentials(settings)

    def discover_models(self, *, authorization: GitHubCopilotAuthorization) -> tuple[Any, ...]:
        return _github_copilot.list_github_copilot_models(authorization)

    def list_saved_models(self, *, user_config_root: str | Path | None = None) -> tuple[Any, ...]:
        return _github_copilot.list_saved_github_copilot_models(user_config_root=user_config_root)

    def configure(
        self,
        *,
        auth_mode: Literal["device_flow", "gh_cli"] = "device_flow",
        model: str | None = None,
        authorization: GitHubCopilotAuthorization | None = None,
        user_config_root: str | Path | None = None,
    ) -> UserProviderConfig:
        if auth_mode == "gh_cli":
            return _github_copilot.activate_github_copilot_from_gh_cli(model=model, user_config_root=user_config_root)
        if authorization is None or not isinstance(model, str) or not model.strip():
            raise ConfigurationError(
                "GitHub Copilot device-flow activation requires authorization and model.",
                context={"provider": "github_copilot", "reason": "invalid_candidate"},
            )
        return _github_copilot.activate_github_copilot_authorization(authorization, model=model, user_config_root=user_config_root)

    def update_model(self, *, model: str, user_config_root: str | Path | None = None) -> UserProviderConfig:
        return update_github_copilot_model(model=model, user_config_root=user_config_root)


_PROVIDERS: Mapping[ProviderType, BaseProvider] = MappingProxyType(
    {
        "openai": _OpenAIProvider(),
        "azure_openai": _AzureOpenAIProvider(),
        "deepseek": _DeepSeekProvider(),
        "google_gemini": _GoogleGeminiProvider(),
        "kimi": _KimiProvider(),
        "github_copilot": _GitHubCopilotProvider(),
    }
)


def get_provider(provider_type: str | None) -> BaseProvider:
    if provider_type is None:
        raise ConfigurationError("Model Provider is not configured. Add a Provider in Control Plane Config.")
    provider = _PROVIDERS.get(provider_type)  # type: ignore[arg-type]
    if provider is None:
        raise ConfigurationError(
            "Model provider is unsupported.",
            context={"provider": provider_type, "supported": list(_PROVIDERS)},
        )
    return provider
