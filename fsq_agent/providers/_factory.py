# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from fsq_agent.config import Settings
from fsq_agent.providers._base import ProviderReadiness, get_provider
from fsq_agent.providers._session import ModelProviderSession


class ModelProviderFactory:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build_session(self, *, allow_refresh: bool = True) -> ModelProviderSession:
        provider = get_provider(self.settings.agent_runtime.provider)
        return ModelProviderSession(provider.prepare_client_config(self.settings, allow_refresh=allow_refresh))

    def refresh_session(self) -> ModelProviderSession:
        return self.build_session(allow_refresh=True)


def build_model_provider_session(settings: Settings, *, allow_refresh: bool = True) -> ModelProviderSession:
    return ModelProviderFactory(settings).build_session(allow_refresh=allow_refresh)


def prepare_model_provider_session(settings: Settings) -> ModelProviderSession:
    return ModelProviderFactory(settings).build_session(allow_refresh=True)


def refresh_model_provider_session(settings: Settings) -> ModelProviderSession:
    return ModelProviderFactory(settings).refresh_session()


def check_provider_readiness(settings: Settings) -> ProviderReadiness:
    provider_name = settings.agent_runtime.provider
    if provider_name is None:
        return ProviderReadiness(
            ready=False,
            code="provider_not_configured",
            message="No model Provider is configured.",
            action="Run fsq providers configure or add a Provider in Control Plane Settings.",
        )
    try:
        provider = get_provider(provider_name)
    except Exception:  # noqa: BLE001 - local readiness always returns a safe classified result.
        return ProviderReadiness(
            ready=False,
            code="provider_invalid_configuration",
            message="Model provider is unsupported.",
            action="Configure a supported Provider in Control Plane Settings or via 'fsq providers configure'.",
        )
    return provider.check_local_status(settings)
