# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_serializer, model_validator

from fsq_agent.models import ProviderAuthMode, ProviderType, resolve_provider_auth_mode

_EXPLICIT_AUTH_MODE_PROVIDERS = ("azure_openai", "github_copilot")


class ProviderConfigurationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    status: str = "success"
    provider: ProviderType
    model: str
    region: str | None = None
    auth_mode: ProviderAuthMode | None = None
    configured: bool = True

    @model_validator(mode="after")
    def _validate_provider_fields(self):
        if self.provider == "kimi":
            if self.region not in {"cn", "global"}:
                raise ValueError("Kimi Provider results require region cn or global")
        elif self.region is not None:
            raise ValueError("Only Kimi Provider results may include a region")
        resolved_auth_mode = resolve_provider_auth_mode(
            self.provider,
            self.auth_mode,
            require_explicit_for=_EXPLICIT_AUTH_MODE_PROVIDERS,
        )
        object.__setattr__(self, "auth_mode", resolved_auth_mode)
        return self

    @model_serializer
    def _serialize(self) -> dict[str, object]:
        result: dict[str, object] = {
            "status": self.status,
            "provider": self.provider,
            "model": self.model,
            "auth_mode": self.auth_mode,
            "configured": self.configured,
        }
        if self.region is not None:
            result["region"] = self.region
        return result


class ProviderStatusResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    status: Literal["ready", "unavailable"]
    configured: bool
    provider: ProviderType | None = None
    model: str | None = None
    region: str | None = None
    auth_mode: ProviderAuthMode | None = None
    message: str
    action: str | None = None

    @model_validator(mode="after")
    def _validate_provider_fields(self):
        if not self.configured:
            if self.status != "unavailable":
                raise ValueError("Unconfigured Provider status must be unavailable")
            if self.provider is not None or self.model is not None or self.region is not None or self.auth_mode is not None:
                raise ValueError("Unconfigured Provider status must not include provider, model, region, or auth_mode")
            return self
        if self.provider is None:
            raise ValueError("Configured Provider status requires provider")
        if self.provider == "kimi":
            if self.region not in {"cn", "global"}:
                raise ValueError("Kimi Provider status requires region cn or global")
        elif self.region is not None:
            raise ValueError("Only Kimi Provider status may include a region")
        resolved_auth_mode = resolve_provider_auth_mode(
            self.provider,
            self.auth_mode,
            require_explicit_for=_EXPLICIT_AUTH_MODE_PROVIDERS,
        )
        object.__setattr__(self, "auth_mode", resolved_auth_mode)
        return self

    @model_serializer
    def _serialize(self) -> dict[str, object]:
        result: dict[str, object] = {
            "status": self.status,
            "configured": self.configured,
            "provider": self.provider,
            "model": self.model,
            "auth_mode": self.auth_mode,
            "message": self.message,
            "action": self.action,
        }
        if self.region is not None:
            result["region"] = self.region
        return result


__all__ = ["ProviderConfigurationResult", "ProviderStatusResult"]
