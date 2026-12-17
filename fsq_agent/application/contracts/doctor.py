# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DetailStatus = Literal["ready", "unavailable", "error", "not_applicable", "pending"]
SummaryStatus = Literal["ready", "partial", "unavailable", "pending"]
SandboxBackend = Literal["wsb"]
SANDBOX_BACKEND_PLATFORMS: dict[SandboxBackend, Literal["windows"]] = {"wsb": "windows"}


class PlatformDiagnosticContext(BaseModel):
    """Explicit unresolved dependencies for shared, target-independent diagnosis."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    platform: Literal["android", "web", "windows", "macos", "ios"]
    application_pending: bool = False
    require_explicit_selection: bool = False
    sandbox: SandboxBackend | None = None
    target_id: str | None = Field(
        default=None,
        strict=True,
        min_length=1,
        max_length=256,
        pattern=r"^[A-Za-z0-9_.:@-]+$",
        description="Requested Android or iOS selection scope, not proof of device availability.",
    )

    @model_validator(mode="after")
    def _mobile_scope_only(self):
        if self.target_id is not None and self.platform not in {"android", "ios"}:
            raise ValueError("target_id is supported only for Android and iOS.")
        if self.sandbox is not None:
            expected_platform = SANDBOX_BACKEND_PLATFORMS[self.sandbox]
            if self.platform != expected_platform:
                raise ValueError(f"--sandbox {self.sandbox} is supported only with --platform {expected_platform}.")
        return self


class DoctorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sandbox: SandboxBackend | None = None
    platform: Literal["android", "web", "windows", "macos", "ios"] | None = None
    user_config_root: Path | None = None


class DoctorStatusDetail(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    status: DetailStatus
    code: str | None = None
    message: str | None = None
    action: str | None = None


class DoctorPrerequisite(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    identifier: str
    code: str | None = None
    status: DetailStatus
    message: str
    action: str | None = None
    commands: tuple[Annotated[str, Field(min_length=1, max_length=2000)], ...] = Field(default=(), max_length=5)


class DoctorChecks(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    configuration: DoctorStatusDetail
    runtime: DoctorStatusDetail
    target_configuration: DoctorStatusDetail
    target_availability: DoctorStatusDetail
    strict_core: DoctorStatusDetail
    provider: DoctorStatusDetail
    suggestion_analyzer: DoctorStatusDetail
    dynamic_agent: DoctorStatusDetail


class DoctorCommands(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    case_test: DoctorStatusDetail
    case_test_suggest: DoctorStatusDetail
    case_create: DoctorStatusDetail


class DoctorPlatformResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    platform: Literal["android", "web", "windows", "macos", "ios"]
    target_id: str | None = None
    status: SummaryStatus
    prerequisites: tuple[DoctorPrerequisite, ...] = ()
    checks: DoctorChecks
    commands: DoctorCommands
    identification: DoctorStatusDetail | None = Field(default=None, exclude_if=lambda value: value is None)
    preparation: DoctorStatusDetail | None = Field(default=None, exclude_if=lambda value: value is None)
    checked_at: str | None = Field(default=None, exclude_if=lambda value: value is None)


class DoctorResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    status: SummaryStatus
    platforms: tuple[DoctorPlatformResult, ...]
    actions: tuple[str, ...]
    warnings: tuple[str, ...] = ()
