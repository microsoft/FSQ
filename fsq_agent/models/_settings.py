# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from fsq_agent.models._core import AndroidVisualAssertionPolicy
from fsq_agent.models._skills import SkillConfig

ProviderType = Literal["openai", "azure_openai", "deepseek", "google_gemini", "github_copilot", "kimi"]
ProviderAuthMode = Literal["api_key", "credential", "device_flow", "gh_cli"]
_VALID_PROVIDER_AUTH_MODES = frozenset({"api_key", "credential", "device_flow", "gh_cli"})


@dataclass(frozen=True)
class ProviderSpec:
    provider: ProviderType
    auth_modes: tuple[ProviderAuthMode, ...]
    supports_model_discovery: bool
    requires_base_url: bool = False
    requires_region: bool = False
    ui_configurable_auth_modes: tuple[ProviderAuthMode, ...] = ()


PROVIDER_SPECS: Mapping[ProviderType, ProviderSpec] = MappingProxyType(
    {
        "openai": ProviderSpec(
            provider="openai",
            auth_modes=("api_key",),
            supports_model_discovery=True,
            ui_configurable_auth_modes=("api_key",),
        ),
        "azure_openai": ProviderSpec(
            provider="azure_openai",
            auth_modes=("api_key", "credential"),
            supports_model_discovery=False,
            requires_base_url=True,
            ui_configurable_auth_modes=("api_key",),
        ),
        "deepseek": ProviderSpec(
            provider="deepseek",
            auth_modes=("api_key",),
            supports_model_discovery=True,
            ui_configurable_auth_modes=("api_key",),
        ),
        "google_gemini": ProviderSpec(
            provider="google_gemini",
            auth_modes=("api_key",),
            supports_model_discovery=True,
            ui_configurable_auth_modes=("api_key",),
        ),
        "kimi": ProviderSpec(
            provider="kimi",
            auth_modes=("api_key",),
            supports_model_discovery=True,
            requires_region=True,
            ui_configurable_auth_modes=("api_key",),
        ),
        "github_copilot": ProviderSpec(
            provider="github_copilot",
            auth_modes=("device_flow", "gh_cli"),
            supports_model_discovery=True,
            ui_configurable_auth_modes=("device_flow",),
        ),
    }
)


def resolve_provider_auth_mode(
    provider: str,
    auth_mode: str | None,
    *,
    require_explicit_for: Collection[str] = (),
) -> ProviderAuthMode:
    spec = PROVIDER_SPECS.get(provider)  # type: ignore[arg-type]
    if spec is None:
        raise ValueError(f"Unsupported model provider: {provider}")
    if auth_mode is None:
        if provider in require_explicit_for:
            allowed = " or ".join(spec.auth_modes)
            raise ValueError(f"Provider {provider} requires explicit auth_mode ({allowed})")
        return spec.auth_modes[0]
    if auth_mode not in spec.auth_modes:
        allowed = ", ".join(spec.auth_modes)
        raise ValueError(f"Invalid auth_mode {auth_mode!r} for provider {provider}; allowed: {allowed}")
    return auth_mode  # type: ignore[return-value]


_IOS_BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,254}$")
_IOS_WDA_XML_ATTRIBUTES = frozenset(
    {
        "type",
        "value",
        "name",
        "label",
        "enabled",
        "visible",
        "accessible",
        "nativeAccessibilityElement",
        "focused",
        "x",
        "y",
        "width",
        "height",
        "index",
        "hittable",
        "placeholderValue",
        "traits",
        "nativeFrame",
        "minValue",
        "maxValue",
        "customActions",
    }
)


class AgentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "fsq-agent"
    step_timeout_seconds: int = Field(default=60, ge=1)


class LocalToolOutputSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_enabled: bool = True
    always_write_artifact: bool = True
    artifact_subdir: str = "artifacts/tools"
    recent_inline_output_count: int = Field(default=30, ge=0)
    full_output_max_chars: int = Field(default=60000, ge=1)
    total_inline_output_max_chars: int = Field(default=180000, ge=1)
    historical_output_mode: Literal["artifact_reference"] = "artifact_reference"
    historical_preview_chars: int = Field(default=1000, ge=0)
    model_response_max_chars: int = Field(default=4000, ge=500)

    @field_validator("artifact_subdir")
    @classmethod
    def validate_artifact_subdir(cls, value: str) -> str:
        path = Path(value)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("artifact_subdir must be a relative path inside the run directory")
        return value


RUNTIME_SECRET_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_RUNTIME_SECRET_NAME_LENGTH = 128


def validate_runtime_secret_name(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Runtime secret name must be a string.")  # noqa: TRY004 -- normalize boundary validation to ValueError.
    stripped = value.strip()
    if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
        raise ValueError("Runtime secret name must be non-blank without control characters.")
    if "=" in stripped:
        raise ValueError("Runtime secret entries must specify only the environment variable name, not a KEY=VALUE pair.")
    if len(stripped) > _MAX_RUNTIME_SECRET_NAME_LENGTH or not RUNTIME_SECRET_NAME_PATTERN.fullmatch(stripped):
        raise ValueError("Invalid runtime secret name; use at most 128 ASCII letters, digits, and underscores starting with a letter or underscore.")
    return stripped


class RuntimeSecretSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    allowed_env_names: list[str] = Field(default_factory=list)
    _values: dict[str, str] = PrivateAttr(default_factory=dict)

    @field_validator("allowed_env_names", mode="before")
    @classmethod
    def _validate_allowed_env_names(cls, value: object) -> list[str]:
        if not isinstance(value, (list, tuple)):
            raise ValueError("allowed_env_names must be a list of environment variable names.")  # noqa: TRY004 -- normalize boundary validation to ValueError.
        return list(dict.fromkeys(validate_runtime_secret_name(item) for item in value))

    @property
    def allowed_names(self) -> list[str]:
        return list(self.allowed_env_names)

    def populate_values(self, values: Mapping[str, str]) -> None:
        """Populate private values only for already-allowlisted names without overwriting allowed_env_names."""
        populated: dict[str, str] = {}
        for name in self.allowed_env_names:
            raw = values.get(name)
            if isinstance(raw, str) and raw != "":
                populated[name] = raw
        self._values = populated

    def set_values(self, values: dict[str, str]) -> None:
        self.allowed_env_names = list(dict.fromkeys(validate_runtime_secret_name(name) for name in values))
        self._values = {validate_runtime_secret_name(name): value for name, value in values.items()}

    def resolve(self, name: str) -> str:
        return self._values[name]

    def private_values(self) -> dict[str, str]:
        return dict(self._values)


class PrePlanKnowledgeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dir: Path | None = None


class KnowledgeSkillSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dir: Path = Path("skills")
    items: list[SkillConfig] = Field(default_factory=list)


class AgentKnowledgeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_dir: Path = Path("./knowledge")
    skills: KnowledgeSkillSettings = Field(default_factory=KnowledgeSkillSettings)
    pre_plan: PrePlanKnowledgeSettings = Field(default_factory=PrePlanKnowledgeSettings)


class AgentContextSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    knowledge: AgentKnowledgeSettings = Field(default_factory=AgentKnowledgeSettings)


class AndroidHarnessSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["appium_connect_agent"] = "appium_connect_agent"
    uiautomator2_wait_for_idle_timeout_ms: int | None = Field(default=None, ge=0, le=9_007_199_254_740_991)
    new_command_timeout_seconds: float | None = Field(default=900.0, ge=0, allow_inf_nan=False)
    _app_id: str | None = PrivateAttr(default=None)
    _serial: str | None = PrivateAttr(default=None)
    _visual_assertion_policy: AndroidVisualAssertionPolicy = PrivateAttr(default_factory=AndroidVisualAssertionPolicy)

    @property
    def visual_assertion_policy(self) -> AndroidVisualAssertionPolicy:
        return self._visual_assertion_policy

    @visual_assertion_policy.setter
    def visual_assertion_policy(self, value: AndroidVisualAssertionPolicy) -> None:
        self._visual_assertion_policy = AndroidVisualAssertionPolicy.model_validate(value)

    @field_validator("uiautomator2_wait_for_idle_timeout_ms", mode="before")
    @classmethod
    def validate_initial_idle_timeout(cls, value: Any) -> int | None:
        if value is not None and type(value) is not int:
            raise ValueError("uiautomator2_wait_for_idle_timeout_ms must be a built-in integer or None")
        return value

    @field_validator("new_command_timeout_seconds", mode="before")
    @classmethod
    def validate_new_command_timeout(cls, value: Any) -> float | None:
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ValueError("new_command_timeout_seconds must be a finite nonnegative number or None")
        return value

    @property
    def app_id(self) -> str | None:
        return self._app_id

    @app_id.setter
    def app_id(self, value: str | None) -> None:
        self._app_id = value

    @property
    def serial(self) -> str | None:
        return self._serial

    @serial.setter
    def serial(self, value: str | None) -> None:
        self._serial = value


class WebHarnessSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["playwright"] = "playwright"
    channel: Literal["chromium", "chrome", "chrome-beta", "chrome-dev", "chrome-canary", "msedge", "msedge-beta", "msedge-dev", "msedge-canary"] = "chrome"
    headless: bool = True
    base_url: str | None = None
    viewport_width: int | None = Field(default=None, ge=1)
    viewport_height: int | None = Field(default=None, ge=1)
    attach: bool = False
    attach_endpoint: str = "http://127.0.0.1:9222"
    _browser_executable_path: Path | None = PrivateAttr(default=None)
    _visual_assertion_policy: AndroidVisualAssertionPolicy = PrivateAttr(default_factory=AndroidVisualAssertionPolicy)

    @property
    def browser_executable_path(self) -> Path | None:
        return self._browser_executable_path

    @browser_executable_path.setter
    def browser_executable_path(self, value: str | Path | None) -> None:
        self._browser_executable_path = Path(value) if value else None

    @property
    def visual_assertion_policy(self) -> AndroidVisualAssertionPolicy:
        return self._visual_assertion_policy

    @visual_assertion_policy.setter
    def visual_assertion_policy(self, value: AndroidVisualAssertionPolicy) -> None:
        self._visual_assertion_policy = AndroidVisualAssertionPolicy.model_validate(value)

    @field_validator("base_url")
    @classmethod
    def normalize_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("attach_endpoint")
    @classmethod
    def normalize_attach_endpoint(cls, value: str) -> str:
        normalized = value.strip()
        if normalized:
            return normalized
        raise ValueError("attach_endpoint must not be blank")

    @model_validator(mode="after")
    def _validate_viewport_pair(self) -> "WebHarnessSettings":
        if (self.viewport_width is None) == (self.viewport_height is None):
            return self
        raise ValueError("viewport_width and viewport_height must be configured together")


ExternalPopupPreset = Literal["system_auth", "file_dialog"]
ExternalPopupLifecycle = Literal["post_launch_only", "any"]


def _normalize_optional_popup_text(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped or any(ord(char) < 32 or ord(char) == 127 for char in stripped):
        raise ValueError(f"{field_name} must be non-blank without control characters.")
    return stripped


class ExternalPopupRule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=128)
    process_name: str | None = Field(default=None, min_length=1, max_length=256)
    class_name: str | None = Field(default=None, min_length=1, max_length=256)
    title_re: str | None = Field(default=None, min_length=1, max_length=512)
    lifecycle: ExternalPopupLifecycle = "post_launch_only"
    require_target_disabled: bool = False

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        normalized = _normalize_optional_popup_text(value, field_name="name")
        if normalized is None:
            raise ValueError("name must not be blank.")
        return normalized

    @field_validator("process_name", "class_name", "title_re")
    @classmethod
    def _validate_optional_fields(cls, value: str | None, info: Any) -> str | None:
        return _normalize_optional_popup_text(value, field_name=info.field_name)

    @field_validator("title_re")
    @classmethod
    def _validate_title_re(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"Invalid external popup title_re regular expression: {exc}") from exc
        return value

    @model_validator(mode="after")
    def _require_at_least_one_filter(self) -> "ExternalPopupRule":
        if self.process_name is None and self.class_name is None and self.title_re is None:
            raise ValueError("ExternalPopupRule requires at least one of process_name, class_name, or title_re.")
        return self


EXTERNAL_POPUP_PRESET_RULES: Mapping[ExternalPopupPreset, tuple[ExternalPopupRule, ...]] = MappingProxyType(
    {
        "system_auth": (
            ExternalPopupRule(
                name="wam_appframe_host",
                process_name="ApplicationFrameHost.exe",
                class_name="ApplicationFrameWindow",
                lifecycle="post_launch_only",
                require_target_disabled=True,
            ),
            ExternalPopupRule(
                name="wam_explorer_frame",
                process_name="explorer.exe",
                class_name="ApplicationFrameWindow",
                lifecycle="post_launch_only",
                require_target_disabled=True,
            ),
            ExternalPopupRule(
                name="credential_ui_broker",
                process_name="CredentialUIBroker.exe",
                class_name="Credential Dialog Xaml Host",
                lifecycle="post_launch_only",
                require_target_disabled=False,
            ),
        ),
        "file_dialog": (
            ExternalPopupRule(
                name="win32_file_dialog",
                class_name="#32770",
                lifecycle="post_launch_only",
                require_target_disabled=True,
            ),
        ),
    }
)


class ExternalPopupSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    presets: list[ExternalPopupPreset] = Field(default_factory=lambda: ["system_auth"])
    custom_rules: list[ExternalPopupRule] = Field(default_factory=list, max_length=32)

    @field_validator("presets")
    @classmethod
    def _deduplicate_presets(cls, value: list[ExternalPopupPreset]) -> list[ExternalPopupPreset]:
        return list(dict.fromkeys(value))

    def resolved_rules(self) -> tuple[ExternalPopupRule, ...]:
        rules: list[ExternalPopupRule] = []
        for preset in self.presets:
            rules.extend(EXTERNAL_POPUP_PRESET_RULES[preset])
        rules.extend(self.custom_rules)
        return tuple(rules)


class WindowsHarnessSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["pywinauto"] = "pywinauto"
    backend_kind: Literal["uia", "win32"] = "uia"
    launch_args: list[str] = Field(default_factory=list)
    app_path: Path | None = None
    window_title_re: str | None = None
    external_popups: ExternalPopupSettings = Field(default_factory=ExternalPopupSettings)

    _visual_assertion_policy: AndroidVisualAssertionPolicy = PrivateAttr(default_factory=AndroidVisualAssertionPolicy)

    @property
    def visual_assertion_policy(self) -> AndroidVisualAssertionPolicy:
        return self._visual_assertion_policy

    @visual_assertion_policy.setter
    def visual_assertion_policy(self, value: AndroidVisualAssertionPolicy) -> None:
        self._visual_assertion_policy = AndroidVisualAssertionPolicy.model_validate(value)

    @field_validator("window_title_re")
    @classmethod
    def _normalize_window_title_re(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class MacOSHarnessSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["appium_connect_agent"] = "appium_connect_agent"
    page_source_max_depth: int = Field(default=12, ge=1)
    action_timeout_seconds: int = Field(default=10, ge=1)
    new_command_timeout_seconds: float | None = Field(default=900.0, ge=0, le=86_400, allow_inf_nan=False)
    skip_app_kill: bool = Field(default=True, strict=True)
    _bundle_id: str | None = PrivateAttr(default=None)
    _app_path: Path | None = PrivateAttr(default=None)
    _visual_assertion_policy: AndroidVisualAssertionPolicy = PrivateAttr(default_factory=AndroidVisualAssertionPolicy)

    @property
    def visual_assertion_policy(self) -> AndroidVisualAssertionPolicy:
        return self._visual_assertion_policy

    @visual_assertion_policy.setter
    def visual_assertion_policy(self, value: AndroidVisualAssertionPolicy) -> None:
        self._visual_assertion_policy = AndroidVisualAssertionPolicy.model_validate(value)

    @field_validator("new_command_timeout_seconds", mode="before")
    @classmethod
    def validate_new_command_timeout(cls, value: Any) -> float | None:
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ValueError("new_command_timeout_seconds must be a finite nonnegative number or None")
        return value

    @property
    def bundle_id(self) -> str | None:
        return self._bundle_id

    @bundle_id.setter
    def bundle_id(self, value: str | None) -> None:
        if isinstance(value, str) and value.strip():
            stripped = value.strip()
            self._bundle_id = "auto" if stripped.casefold() == "auto" else stripped
        else:
            self._bundle_id = None

    @property
    def app_path(self) -> Path | None:
        return self._app_path

    @app_path.setter
    def app_path(self, value: str | Path | None) -> None:
        self._app_path = Path(value) if value else None


class IOSHarnessSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["appium_connect_agent"] = "appium_connect_agent"
    page_source_max_depth: int = Field(default=12, ge=1)
    action_timeout_seconds: int = Field(default=15, ge=1)
    new_command_timeout_seconds: float | None = Field(default=900.0, ge=0, le=86400.0, allow_inf_nan=False)
    wda_launch_timeout_ms: int | None = Field(default=None, ge=1000, le=600000)
    xcuitest_wait_for_idle_timeout_seconds: float | None = Field(default=2.0, ge=0.0, le=600.0, allow_inf_nan=False)
    xcuitest_snapshot_max_depth: int | None = Field(default=None, ge=1, le=500)
    xcuitest_accessibility_deadline_seconds: float | None = Field(default=None, ge=0.0, le=600.0, allow_inf_nan=False)
    xcuitest_animation_cool_off_timeout_seconds: float | None = Field(default=1.0, ge=0.0, le=600.0, allow_inf_nan=False)
    xcuitest_page_source_excluded_attributes: tuple[str, ...] | None = Field(default=None)
    _bundle_id: str | None = PrivateAttr(default=None)
    _app_path: Path | None = PrivateAttr(default=None)
    _xcode_org_id: str | None = PrivateAttr(default=None)
    _xcode_signing_id: str | None = PrivateAttr(default=None)
    _updated_wda_bundle_id: str | None = PrivateAttr(default=None)
    _udid: str | None = PrivateAttr(default=None)
    _visual_assertion_policy: AndroidVisualAssertionPolicy = PrivateAttr(default_factory=AndroidVisualAssertionPolicy)

    @field_validator("wda_launch_timeout_ms", "xcuitest_snapshot_max_depth", mode="before")
    @classmethod
    def validate_strict_optional_int(cls, value: Any) -> int | None:
        if value is not None and type(value) is not int:
            raise ValueError("Setting must be a built-in integer or None")
        return value

    @field_validator(
        "new_command_timeout_seconds",
        "xcuitest_wait_for_idle_timeout_seconds",
        "xcuitest_accessibility_deadline_seconds",
        "xcuitest_animation_cool_off_timeout_seconds",
        mode="before",
    )
    @classmethod
    def validate_finite_nonnegative_seconds(cls, value: Any) -> float | None:
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ValueError("Timeout policy must be a finite nonnegative number or None")
        return value

    @field_validator("xcuitest_page_source_excluded_attributes", mode="before")
    @classmethod
    def validate_page_source_excluded_attributes(cls, value: object) -> tuple[str, ...] | list[str] | None:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)) or not value:
            raise ValueError("Page source exclusions must be a non-empty list or tuple of WDA XML attribute names")
        if any(not isinstance(attribute, str) or attribute not in _IOS_WDA_XML_ATTRIBUTES for attribute in value):
            raise ValueError("Page source exclusions must contain only known WDA XML attribute names")
        if len(set(value)) != len(value):
            raise ValueError("Page source exclusions must not contain duplicate attribute names")
        return value

    @property
    def visual_assertion_policy(self) -> AndroidVisualAssertionPolicy:
        return self._visual_assertion_policy

    @visual_assertion_policy.setter
    def visual_assertion_policy(self, value: AndroidVisualAssertionPolicy) -> None:
        self._visual_assertion_policy = AndroidVisualAssertionPolicy.model_validate(value)

    @property
    def bundle_id(self) -> str | None:
        return self._bundle_id

    @bundle_id.setter
    def bundle_id(self, value: str | None) -> None:
        self._bundle_id = value.strip() if isinstance(value, str) and value.strip() else None

    @property
    def app_path(self) -> Path | None:
        return self._app_path

    @app_path.setter
    def app_path(self, value: str | Path | None) -> None:
        self._app_path = Path(value) if value else None

    @property
    def xcode_org_id(self) -> str | None:
        return self._xcode_org_id

    @xcode_org_id.setter
    def xcode_org_id(self, value: str | None) -> None:
        self._xcode_org_id = value.strip() if isinstance(value, str) and value.strip() else None

    @property
    def xcode_signing_id(self) -> str | None:
        return self._xcode_signing_id

    @xcode_signing_id.setter
    def xcode_signing_id(self, value: str | None) -> None:
        self._xcode_signing_id = value.strip() if isinstance(value, str) and value.strip() else None

    @property
    def updated_wda_bundle_id(self) -> str | None:
        return self._updated_wda_bundle_id

    @updated_wda_bundle_id.setter
    def updated_wda_bundle_id(self, value: str | None) -> None:
        self._updated_wda_bundle_id = value.strip() if isinstance(value, str) and value.strip() else None

    @property
    def udid(self) -> str | None:
        return self._udid

    @udid.setter
    def udid(self, value: str | None) -> None:
        self._udid = value.strip() if isinstance(value, str) and value.strip() else None


class HarnessSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: Literal["android", "web", "windows", "macos", "ios"] = "android"
    android: AndroidHarnessSettings = Field(default_factory=AndroidHarnessSettings)
    web: WebHarnessSettings = Field(default_factory=WebHarnessSettings)
    windows: WindowsHarnessSettings = Field(default_factory=WindowsHarnessSettings)
    macos: MacOSHarnessSettings = Field(default_factory=MacOSHarnessSettings)
    ios: IOSHarnessSettings = Field(default_factory=IOSHarnessSettings)


class PostActionDelaySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: float = Field(default=1.0, ge=0)
    common: float = Field(default=0.0, ge=0)


class ExecutionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    post_action_delay_seconds: PostActionDelaySettings = Field(default_factory=PostActionDelaySettings)


class AgentPromptConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_template_path: Path | None = None
    task_template_path: Path | None = None
    variables: dict[str, Any] = Field(default_factory=dict)


class AgentRuntimeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: ProviderType | None = None
    max_turns: int = Field(default=50, ge=1)
    reasoning_effort: Literal["low", "mid", "high"] = "mid"
    tracing_enabled: bool = True
    verification_enabled: bool = True
    prompt: AgentPromptConfig = Field(default_factory=AgentPromptConfig)
    _base_url: str = PrivateAttr(default="")
    _model: str = PrivateAttr(default="")
    _api_key: str = PrivateAttr(default="")
    _provider_region: Literal["cn", "global"] | None = PrivateAttr(default=None)
    _auth_mode: ProviderAuthMode | None = PrivateAttr(default=None)
    _github_token: dict[str, Any] | None = PrivateAttr(default=None)
    _provider_token: dict[str, Any] | None = PrivateAttr(default=None)
    _user_config_root: Path | None = PrivateAttr(default=None)
    _local_tool_output: LocalToolOutputSettings = PrivateAttr(default_factory=LocalToolOutputSettings)

    @property
    def base_url(self) -> str:
        return self._base_url

    @base_url.setter
    def base_url(self, value: str) -> None:
        self._base_url = value

    @property
    def api_key(self) -> str:
        return self._api_key

    @api_key.setter
    def api_key(self, value: str) -> None:
        self._api_key = value

    @property
    def provider_region(self) -> Literal["cn", "global"] | None:
        return self._provider_region

    @provider_region.setter
    def provider_region(self, value: Literal["cn", "global"] | None) -> None:
        self._provider_region = value

    @property
    def auth_mode(self) -> ProviderAuthMode | None:
        return self._auth_mode

    @auth_mode.setter
    def auth_mode(self, value: ProviderAuthMode | None) -> None:
        if value is not None and value not in _VALID_PROVIDER_AUTH_MODES:
            raise ValueError(f"Unsupported provider auth_mode: {value!r}")
        self._auth_mode = value

    @property
    def model(self) -> str:
        return self._model

    @model.setter
    def model(self, value: str) -> None:
        self._model = value

    @property
    def github_token(self) -> dict[str, Any] | None:
        return dict(self._github_token) if self._github_token is not None else None

    @github_token.setter
    def github_token(self, value: dict[str, Any] | None) -> None:
        self._github_token = dict(value) if value is not None else None

    @property
    def provider_token(self) -> dict[str, Any] | None:
        return dict(self._provider_token) if self._provider_token is not None else None

    @provider_token.setter
    def provider_token(self, value: dict[str, Any] | None) -> None:
        self._provider_token = dict(value) if value is not None else None

    @property
    def user_config_root(self) -> Path | None:
        return self._user_config_root

    @user_config_root.setter
    def user_config_root(self, value: Path | None) -> None:
        self._user_config_root = value

    @property
    def local_tool_output(self) -> LocalToolOutputSettings:
        return self._local_tool_output

    @local_tool_output.setter
    def local_tool_output(self, value: LocalToolOutputSettings | dict[str, Any]) -> None:
        self._local_tool_output = LocalToolOutputSettings.model_validate(value)


class WorkspaceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_dir: Path | None = None


class AndroidTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app_id: str = Field(min_length=1)

    @field_validator("app_id")
    @classmethod
    def normalize_app_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("app_id cannot be blank")
        return normalized


class WebTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    browser_channel: Literal["chromium", "chrome", "chrome-beta", "chrome-dev", "chrome-canary", "msedge", "msedge-beta", "msedge-dev", "msedge-canary"] = "chrome"
    browser_executable_path: Path


class WindowsTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app_path: Path
    window_title_re: str | None = None
    launch_args: str = ""

    @field_validator("window_title_re")
    @classmethod
    def normalize_window_title_re(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class MacOSTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bundle_id: str | None = None
    app_path: Path | None = None

    @field_validator("bundle_id")
    @classmethod
    def normalize_bundle_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        return "auto" if normalized.casefold() == "auto" else normalized

    @model_validator(mode="after")
    def validate_identity(self) -> "MacOSTarget":
        if self.bundle_id is None and self.app_path is None:
            raise ValueError("macOS target requires bundle_id or app_path")
        return self


class IOSTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bundle_id: str | None = None
    app_path: Path | None = None

    @field_validator("bundle_id")
    @classmethod
    def normalize_bundle_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if not normalized.isascii() or _IOS_BUNDLE_ID_RE.fullmatch(normalized) is None:
            raise ValueError("invalid iOS bundle identifier")
        return normalized

    @model_validator(mode="after")
    def validate_identity(self) -> "IOSTarget":
        if self.bundle_id is None and self.app_path is None:
            raise ValueError("iOS target requires bundle_id or app_path")
        return self


class CaseSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dir: Path = Path("./cases")


class OutputSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_dir: Path = Path("output")
    _runs_dir: Path = PrivateAttr(default=Path("runs"))

    @property
    def runs_dir(self) -> Path:
        return self._runs_dir

    @runs_dir.setter
    def runs_dir(self, value: str | Path) -> None:
        self._runs_dir = Path(value)
