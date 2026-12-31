# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path, PureWindowsPath
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fsq_agent.application.contracts.doctor import SANDBOX_BACKEND_PLATFORMS, DoctorPlatformResult, SandboxBackend
from fsq_agent.config import Settings
from fsq_agent.models import (
    AndroidDevice,
    AndroidTarget,
    ExternalPopupSettings,
    FsqIsolationMode,
    IOSDevice,
    IOSTarget,
    MacOSTarget,
    VerificationResult,
    WebTarget,
    WindowsTarget,
    validate_runtime_secret_name,
)


def _validate_secret_env_names(value: list[str]) -> list[str]:
    return list(dict.fromkeys(validate_runtime_secret_name(item) for item in value))


class _QuickTestBaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    platform: Literal["android", "web", "windows", "macos", "ios"]
    target_id: str | None = Field(default=None, strict=True, min_length=1, max_length=256)
    user_config_root: Path | None = None

    @model_validator(mode="after")
    def applicable_selection(self):
        if self.target_id is not None:
            if self.platform == "android":
                AndroidDevice(serial=self.target_id, state="device")
            elif self.platform == "ios":
                IOSDevice(udid=self.target_id, name="iOS selection", kind="simulator", state="unknown")
            elif self.platform == "web":
                if self.target_id not in get_args(WebTarget.model_fields["browser_channel"].annotation):
                    raise ValueError("Unsupported browser channel.")
            else:
                raise ValueError("A device/channel selection is not supported on desktop platforms.")
        return self


class QuickTestContextRequest(_QuickTestBaseRequest):
    sandbox: SandboxBackend | None = None

    @model_validator(mode="after")
    def validate_sandbox_platform(self):
        if self.sandbox is not None:
            expected_platform = SANDBOX_BACKEND_PLATFORMS[self.sandbox]
            if self.platform != expected_platform:
                raise ValueError(f"--sandbox {self.sandbox} is supported only with --platform {expected_platform}.")
        return self


class QuickTestPrepareRequest(_QuickTestBaseRequest):
    goal: str = Field(strict=True, min_length=1, max_length=16000)
    app: str | None = Field(default=None, strict=True, min_length=1, max_length=2048)
    url: str | None = Field(default=None, strict=True, min_length=1)
    launch_args: list[str] = Field(default_factory=list, max_length=64)
    window_title_re: str | None = Field(default=None, strict=True, min_length=1, max_length=512)
    external_popups: ExternalPopupSettings | None = None
    secret_env: list[str] = Field(default_factory=list, max_length=64)
    project_directory: Path | None = None
    save_case: str | bool | None = None
    allow_shell_hooks: bool | None = None
    static_check: bool = True
    verify_on_save: bool = False
    auto_repair: bool = False

    @model_validator(mode="after")
    def auto_repair_implies_verify_on_save(self):
        if self.auto_repair and not self.verify_on_save:
            object.__setattr__(self, "verify_on_save", True)
        return self

    @field_validator("secret_env")
    @classmethod
    def validate_secret_env(cls, value: list[str]) -> list[str]:
        return _validate_secret_env_names(value)

    @field_validator("goal")
    @classmethod
    def nonblank_goal(cls, value):
        if not value.strip() or any(ord(char) < 32 and char not in "\r\n\t" for char in value):
            raise ValueError("A current goal is required.")
        return value.strip()

    @field_validator("app", "window_title_re")
    @classmethod
    def nonblank_app(cls, value):
        if value is None:
            return None
        stripped = value.strip()
        if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
            raise ValueError("Explicit target option value must be non-blank without control characters.")
        return stripped

    @field_validator("launch_args")
    @classmethod
    def validate_launch_args(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str) or any(ord(char) < 32 or ord(char) == 127 for char in item):
                raise ValueError("launch_args entries must be strings without control characters.")
            cleaned.append(item)
        return cleaned

    @field_validator("save_case")
    @classmethod
    def validate_save_case(cls, value):
        if value is None or isinstance(value, bool):
            return value
        if not isinstance(value, str):
            raise TypeError("save_case must be a boolean, path string, or None.")
        stripped = value.strip()
        if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
            raise ValueError("save_case must be non-blank without control characters.")
        return stripped

    @model_validator(mode="after")
    def validate_platform_options(self):
        if self.url is not None and self.platform != "web":
            raise ValueError("An explicit starting URL is supported only for Web.")
        if self.app is not None and self.platform == "web":
            raise ValueError("An explicit --app target is not supported for Web; use --url instead.")
        return self


class QuickTestCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    status: Literal["ready", "unavailable", "error", "pending", "not_applicable"]
    message: str
    action: str = ""


class QuickTestChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    label: str
    selectable: bool
    status: Literal["ready", "unavailable", "error"]
    kind: Literal["simulator", "device"] | None = Field(default=None, exclude_if=lambda value: value is None)
    state: Literal["booted", "shutdown", "connected", "unavailable", "unknown"] | None = Field(default=None, exclude_if=lambda value: value is None)


class QuickTestContextResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    platform: Literal["android", "web", "windows", "macos", "ios"]
    target_id: str | None
    can_start: bool
    choices: tuple[QuickTestChoice, ...]
    checks: tuple[QuickTestCheck, ...]
    diagnosis: DoctorPlatformResult | None = None


class QuickTestPrepareResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    platform: Literal["android", "web", "windows", "macos", "ios"]
    target_id: str
    target: AndroidTarget | WebTarget | WindowsTarget | MacOSTarget | IOSTarget
    application: str
    settings: Settings = Field(exclude=True, repr=False)
    requires_web_search_evidence: bool = False
    installation_unverified: bool = Field(default=False, exclude=True)
    windows_preset_id: str | None = None
    project_root: Path | None = None
    save_case: str | bool | None = None
    platform_isolation: FsqIsolationMode | None = None
    allow_shell_hooks: bool | None = None
    inherited_lifecycle_comment: str | None = None
    static_check: bool = True
    verify_on_save: bool = False
    auto_repair: bool = False
    request_app: str | None = Field(default=None, exclude=True)
    request_url: str | None = Field(default=None, exclude=True)
    request_launch_args: list[str] = Field(default_factory=list, exclude=True)
    request_window_title_re: str | None = Field(default=None, exclude=True)
    request_external_popups: ExternalPopupSettings | None = Field(default=None, exclude=True)
    request_secret_env: list[str] = Field(default_factory=list, exclude=True)
    user_config_root: Path | None = Field(default=None, exclude=True)


class QuickTestStaticCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    enabled: bool = True
    passed: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class QuickTestVerifyOnSaveResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    status: Literal["success", "failed", "inconclusive", "cancelled", "error", "skipped"]
    summary: str
    run_id: str | None = None
    case_path: Path | None = None
    duration_ms: int | None = None
    report_path: Path | None = None
    execution_result_path: Path | None = None
    evidence_manifest_path: Path | None = None
    repaired: bool = False
    repair_summary: list[str] = Field(default_factory=list)
    repair_error_code: str | None = None
    diagnosis: "QuickTestDiagnosis | None" = None
    warnings: list[str] = Field(default_factory=list)


class QuickTestRunResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    platform: Literal["android", "web", "windows", "macos", "ios"]
    target_id: str
    target: AndroidTarget | WebTarget | WindowsTarget | MacOSTarget | IOSTarget
    application: str
    run_id: str | None = None
    status: Literal["success", "failed", "inconclusive", "cancelled", "error"]
    summary: str
    verification: VerificationResult | None = None
    duration_ms: int | None = None
    report_path: Path | None = None
    execution_result_path: Path | None = None
    evidence_manifest_path: Path | None = None
    candidate_case_path: Path | None = None
    case_name: str | None = None
    recording_draft: bool | None = None
    saved_case_path: Path | None = None
    save_case_outcome: Literal["created", "unchanged", "conflict", "skipped", "naming_failed", "failed"] | None = None
    static_check: QuickTestStaticCheckResult | None = None
    verify_on_save: QuickTestVerifyOnSaveResult | None = None
    diagnosis: "QuickTestDiagnosis | None" = None
    warnings: list[str] = Field(default_factory=list)


class QuickTestReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    case_path: Path
    current_directory: Path
    app: str | None = Field(default=None, strict=True, min_length=1, max_length=2048)
    device: str | None = Field(default=None, strict=True, min_length=1, max_length=256)
    url: str | None = Field(default=None, strict=True, min_length=1)
    launch_args: list[str] = Field(default_factory=list, max_length=64)
    window_title_re: str | None = Field(default=None, strict=True, min_length=1, max_length=512)
    external_popups: ExternalPopupSettings | None = None
    secret_env: list[str] = Field(default_factory=list, max_length=64)
    user_config_root: Path | None = None
    suggest: bool = False
    allow_shell_hooks: bool | None = None

    @field_validator("secret_env")
    @classmethod
    def validate_secret_env(cls, value: list[str]) -> list[str]:
        return _validate_secret_env_names(value)

    @field_validator("app", "device", "window_title_re")
    @classmethod
    def nonblank_safe_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
            raise ValueError("Option value must be non-blank without control characters.")
        return stripped

    @field_validator("launch_args")
    @classmethod
    def safe_launch_args(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str) or any(ord(char) < 32 or ord(char) == 127 for char in item):
                raise ValueError("launch_args entries must be strings without control characters.")
            cleaned.append(item)
        return cleaned


class QuickTestReplayResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    run_id: str | None = None
    platform: Literal["android", "web", "windows", "macos", "ios"]
    case_id: str
    case_path: Path
    status: Literal["success", "failed", "inconclusive", "cancelled", "error", "skipped"]
    summary: str
    duration_ms: int | None = None
    report_path: Path | None = None
    execution_result_path: Path | None = None
    evidence_manifest_path: Path | None = None
    suggestion_path: Path | None = None
    candidate_case_path: Path | None = None
    resolved_target: dict[str, object] = Field(default_factory=dict)
    diagnosis: "QuickTestDiagnosis | None" = None
    warnings: list[str] = Field(default_factory=list)


class QuickTestSuiteReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    case_paths: list[Path] = Field(min_length=1, max_length=500)
    current_directory: Path
    platform: Literal["android", "web", "windows", "macos", "ios"] | None = None
    tags: list[str] = Field(default_factory=list, max_length=64)
    filter_pattern: str | None = Field(default=None, strict=True, min_length=1, max_length=256)
    fail_fast: bool = False
    app: str | None = Field(default=None, strict=True, min_length=1, max_length=2048)
    device: str | None = Field(default=None, strict=True, min_length=1, max_length=256)
    url: str | None = Field(default=None, strict=True, min_length=1)
    launch_args: list[str] = Field(default_factory=list, max_length=64)
    window_title_re: str | None = Field(default=None, strict=True, min_length=1, max_length=512)
    external_popups: ExternalPopupSettings | None = None
    secret_env: list[str] = Field(default_factory=list, max_length=64)
    junit_xml_path: Path | None = None
    markdown_summary_path: Path | None = None
    user_config_root: Path | None = None
    suggest: bool = False
    allow_shell_hooks: bool | None = None

    @field_validator("secret_env")
    @classmethod
    def validate_secret_env(cls, value: list[str]) -> list[str]:
        return _validate_secret_env_names(value)

    @field_validator("app", "device", "window_title_re", "filter_pattern")
    @classmethod
    def nonblank_safe_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
            raise ValueError("Option value must be non-blank without control characters.")
        return stripped

    @field_validator("tags")
    @classmethod
    def safe_tags(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise TypeError("Tag values must be strings.")
            stripped = item.strip()
            if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
                raise ValueError("Tag values must be non-blank without control characters.")
            cleaned.append(stripped)
        return cleaned

    @field_validator("launch_args")
    @classmethod
    def safe_launch_args(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str) or any(ord(char) < 32 or ord(char) == 127 for char in item):
                raise ValueError("launch_args entries must be strings without control characters.")
            cleaned.append(item)
        return cleaned


class QuickTestSuiteReplayResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    suite_id: str
    platform: Literal["android", "web", "windows", "macos", "ios"]
    status: Literal["success", "failed", "inconclusive", "cancelled", "error"]
    total: int
    passed: int
    failed: int
    inconclusive: int
    error: int
    skipped: int
    duration_ms: int
    suite_result_path: Path | None = None
    junit_xml_path: Path | None = None
    markdown_summary_path: Path | None = None
    cases: list[QuickTestReplayResult] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


QuickTestPlatform = Literal["android", "web", "windows", "macos", "ios"]
QuickTestDiagnosisStage = Literal["preparation", "sandbox_setup", "execution", "verification", "save_case"]


class QuickTestTargetSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    app_id: str | None = Field(default=None, strict=True, min_length=1, max_length=2048)
    app_path: str | None = Field(default=None, strict=True, min_length=1, max_length=2048)
    device_id: str | None = Field(default=None, strict=True, min_length=1, max_length=256)
    url: str | None = Field(default=None, strict=True, min_length=1, max_length=4096)
    launch_args: list[str] = Field(default_factory=list, max_length=64)
    window_title_re: str | None = Field(default=None, strict=True, min_length=1, max_length=512)
    external_popups: ExternalPopupSettings | None = None

    @field_validator("app_id", "app_path", "device_id", "window_title_re")
    @classmethod
    def _nonblank_safe_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
            raise ValueError("Target field must be non-blank without control characters.")
        return stripped

    @field_validator("launch_args")
    @classmethod
    def _safe_launch_args(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str) or any(ord(char) < 32 or ord(char) == 127 for char in item):
                raise ValueError("launch_args entries must be strings without control characters.")
            cleaned.append(item)
        return cleaned

    @model_validator(mode="after")
    def _check_app_exclusivity(self) -> "QuickTestTargetSpec":
        if self.app_id is not None and self.app_path is not None:
            raise ValueError("target.app_id and target.app_path are mutually exclusive.")
        return self


class QuickTestSandboxMount(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    host: Path
    guest: str = Field(default=r"C:\fsq_app", strict=True, min_length=1, max_length=512)
    readonly: bool = True

    @field_validator("guest")
    @classmethod
    def _validate_guest_path(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
            raise ValueError("Sandbox mount guest path must be non-blank without control characters.")
        if any(char in stripped for char in ('"', "<", ">", "|", "*", "?", "\n", "\r")):
            raise ValueError("Sandbox mount guest path contains forbidden characters.")
        win_path = PureWindowsPath(stripped)
        if not win_path.drive or not win_path.is_absolute():
            raise ValueError("Sandbox mount guest path must be an absolute Windows path (for example C:\\fsq_app).")
        if ".." in win_path.parts:
            raise ValueError("Sandbox mount guest path must not contain '..' segments.")
        return stripped


class QuickTestSandboxSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    backend: SandboxBackend = "wsb"
    mounts: list[QuickTestSandboxMount] = Field(default_factory=list, max_length=32)
    setup: list[str] = Field(default_factory=list, max_length=32)
    setup_timeout_seconds: int = Field(default=120, ge=1, le=1800)

    @field_validator("setup")
    @classmethod
    def _validate_setup_commands(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise TypeError("Sandbox setup entries must be strings.")
            stripped = item.strip()
            if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
                raise ValueError("Sandbox setup commands must be non-blank without control characters.")
            cleaned.append(stripped)
        return cleaned


class QuickTestSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    platform: QuickTestPlatform | None = None
    goal: str | None = Field(default=None, strict=True, min_length=1, max_length=16000)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=64)
    target: QuickTestTargetSpec | None = None
    sandbox: QuickTestSandboxSpec | None = None
    secret_env: list[str] = Field(default_factory=list, max_length=64)
    save_case: str | bool | None = None

    @field_validator("secret_env")
    @classmethod
    def _validate_secret_env(cls, value: list[str]) -> list[str]:
        return _validate_secret_env_names(value)

    @field_validator("goal")
    @classmethod
    def _nonblank_goal(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("Goal must be non-blank.")
        return stripped

    @field_validator("acceptance_criteria")
    @classmethod
    def _safe_acceptance_criteria(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("acceptance_criteria entries must be non-blank strings.")
            cleaned.append(item.strip())
        return cleaned

    @field_validator("save_case")
    @classmethod
    def _validate_save_case(cls, value: str | bool | None) -> str | bool | None:
        if value is None or isinstance(value, bool):
            return value
        stripped = value.strip()
        if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
            raise ValueError("save_case must be a non-blank path or module/slug without control characters.")
        return stripped


class QuickTestDiagnosis(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    stage: QuickTestDiagnosisStage
    failure_category: str = Field(strict=True, min_length=1, max_length=128)
    failed_step: int | None = Field(default=None, strict=True, ge=1)
    summary: str = Field(strict=True, min_length=1, max_length=2048)
    key_screenshots: list[str] = Field(default_factory=list, max_length=16)
    runtime_errors: list[dict[str, Any]] = Field(default_factory=list, max_length=32)
    repro_case_path: str | None = None
    report_path: str | None = None


QuickTestVerifyOnSaveResult.model_rebuild()
QuickTestRunResult.model_rebuild()
QuickTestReplayResult.model_rebuild()
QuickTestSuiteReplayResult.model_rebuild()
