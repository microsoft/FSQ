# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import math
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_serializer, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

StepPhase: TypeAlias = Literal["prepare", "invoke", "settle", "finalize"]
RunnerStatus: TypeAlias = Literal["pending", "running", "passed", "failed", "skipped", "cancelled", "incomplete"]
TextSourceType: TypeAlias = Literal["literal", "runtimeSecret"]
ExecutableStepKind: TypeAlias = Literal["action", "assertion", "observation", "diagnostic", "setup", "teardown"]
FailureCategory: TypeAlias = Literal[
    "configuration_error",
    "context_error",
    "target_resolution_error",
    "action_error",
    "assertion_error",
    "timeout_error",
    "lifecycle_timeout",
    "observation_error",
    "artifact_error",
    "harness_error",
    "cancelled",
    "unknown",
]
RunnerEventType: TypeAlias = Literal[
    "session_start",
    "session_finish",
    "step_start",
    "phase_start",
    "harness_call_start",
    "harness_call_finish",
    "artifact_captured",
    "phase_finish",
    "step_error",
    "step_finish",
    "action_result",
    "artifact_failed",
]
EvidenceArtifactKind: TypeAlias = Literal["screenshot", "ui_tree", "ui_snapshot", "tool_call", "log", "json", "text", "other"]
HarnessPlatform: TypeAlias = Literal["android", "ios", "macos", "windows", "web"]
AndroidSwipeDirection: TypeAlias = Literal["up", "down", "left", "right"]
WebMouseButton: TypeAlias = Literal["left", "right", "middle"]
WebWaitUntil: TypeAlias = Literal["commit", "domcontentloaded", "load", "networkidle"]
WebWaitForState: TypeAlias = Literal["visible", "hidden", "attached", "detached"]
WindowsMouseButton: TypeAlias = Literal["left", "right", "middle"]
WindowsOrderDirection: TypeAlias = Literal["vertical", "horizontal"]
WindowsInspectAttribute: TypeAlias = Literal[
    "title",
    "text",
    "value",
    "control_type",
    "automation_id",
    "class_name",
    "enabled",
    "visible",
    "focused",
    "selected",
    "checked",
    "bounds",
]
MacOSOrderDirection: TypeAlias = Literal["vertical", "horizontal"]
IOSSwipeDirection: TypeAlias = Literal["up", "down", "left", "right"]

TEXT_TYPE_DESCRIPTION = "Use literal for plain text; use runtimeSecret when text names an allowlisted runtime secret."
ANDROID_TARGET_SCHEMA_DESCRIPTION = (
    "Provide target or non-empty locator. A usable explicit locator is authoritative. "
    "A bare target matches trimmed exact text first, then exact content description only when no text matches; duplicates are errors. "
    "Prefer current structured locators; use locator.resourceId for short resource ids, not raw XPath."
)
WEB_LOCATOR_SCHEMA_DESCRIPTION = "Provide one semantic locator using a role and optional name, within scope, or final-result index."
WINDOWS_TARGET_SCHEMA_DESCRIPTION = "Provide a non-empty locator. The target field is descriptive only and is not used for Windows control lookup."
WINDOWS_POINTER_TARGET_SCHEMA_DESCRIPTION = (
    "Provide non-empty locator (optionally paired with normalized relative anchor in 0.0..1.0 for blank areas or relative positions inside containers) "
    "or explicit screen point (mutually exclusive with locator and anchor). "
    "Prefer locator, then locator + anchor, and use point only as a last resort for custom-drawn surfaces without UIA controls "
    "(absolute point coordinates prevent automatic Case recording); target is descriptive only."
)
MACOS_TARGET_SCHEMA_DESCRIPTION = "Provide target, non-empty locator, or point. Prefer target or locator for UI elements and point only when no accessibility target exists (absolute point coordinates prevent automatic Case recording)."
IOS_TARGET_SCHEMA_DESCRIPTION = (
    "Provide target or non-empty locator. A usable explicit locator is authoritative. "
    "A bare target matches trimmed exact label first, then exact name or value only when no label matches; duplicates are errors. "
    "Prefer current structured locators from ui_snapshot."
)


class SourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: str
    source_id: str | None = None
    step_index: int | None = Field(default=None, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RetryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=1, ge=1)
    delay_ms: int = Field(default=0, ge=0)
    retry_on: list[FailureCategory] = Field(default_factory=list)


class EvidencePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capture_before: bool = False
    capture_after: bool = True
    capture_on_failure: bool = True
    artifact_kinds: list[EvidenceArtifactKind] = Field(default_factory=list)


class ExecutableStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str
    source_step_id: str | None = None
    step_execution_id: str | None = None
    invocation_path: tuple[str, ...] = ()
    attempt_index: int = Field(default=1, ge=1)
    source_ref: SourceRef | None = None
    kind: ExecutableStepKind
    action_name: str
    params: dict[str, Any] = Field(default_factory=dict)
    target_ref: str | None = None
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)
    evidence_policy: EvidencePolicy = Field(default_factory=EvidencePolicy)
    timeout_ms: int | None = Field(default=None, ge=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


class HarnessArtifactRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_id: str
    kind: EvidenceArtifactKind
    path: Path | None = None
    mime_type: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    sha256: str | None = None
    availability: Literal["available", "missing", "failed", "unavailable", "omitted", "not_applicable", "truncated", "unknown"] = "available"
    unavailable_reason: str | None = None
    capture_occurrence: int | None = Field(default=None, ge=1)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_serializer("path", when_used="json")
    def serialize_path(self, value: Path | None) -> str | None:
        return value.as_posix() if value is not None else None


class HarnessContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: HarnessPlatform
    session_id: str | None = None
    capabilities: dict[str, Any] = Field(default_factory=dict)
    current_url: str | None = None
    current_activity: str | None = None
    screen_size: tuple[int, int] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    _cancellation_check: Callable[[], None] | None = PrivateAttr(default=None)

    @property
    def cancellation_check(self) -> Callable[[], None] | None:
        return self._cancellation_check

    @cancellation_check.setter
    def cancellation_check(self, value: Callable[[], None] | None) -> None:
        self._cancellation_check = value


class HarnessActionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: RunnerStatus
    action_name: str
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_ms: int = Field(default=0, ge=0)
    output: Any = None
    artifact_refs: list[HarnessArtifactRef] = Field(default_factory=list)
    error_message: str | None = None
    failure_category: FailureCategory | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class HarnessFunctionSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    params_json_schema: dict[str, Any] = Field(default_factory=dict)
    platform: HarnessPlatform
    driver_method: str
    fsq_action_name: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AndroidLocator(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "Structured Android locator. Provide at least one populated locator field."},
    )

    # Names mirror the authored Android locator payload contract.
    resourceId: str | None = Field(  # noqa: N815
        default=None, description="Exact Android resource id; surrounding whitespace is trimmed. Prefer this field for a short id: it matches the bare id or its node-package-qualified form."
    )
    accessibilityId: str | None = Field(default=None, description="Android accessibility id or content description to match.")  # noqa: N815
    text: str | None = Field(default=None, description="Visible Android text to match.")
    className: str | None = Field(default=None, description="Android class name to match.")  # noqa: N815
    xpath: str | None = Field(
        default=None,
        description="Exact raw XPath, passed unchanged without id expansion. A short @resource-id predicate is not package-aware; prefer resourceId for short ids, or use the exact observed qualified id in XPath.",
    )

    def has_value(self) -> bool:
        return any(isinstance(value, str) and value.strip() for value in self.model_dump().values())


class WaitMsParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Wait without touching platform state."})

    duration_ms: int = Field(ge=1, le=60000, description="Wait duration in milliseconds, from 1 to 60000.")
    reason: str | None = Field(default=None, description="Optional short reason for the wait.")


class RelativeAnchor(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "Normalized relative position inside a resolved element bounding box (0.0..1.0 on each axis; 0.0 is left/top, 0.5 is center, 1.0 is right/bottom)."},
    )

    x: float = Field(ge=0.0, le=1.0, description="Normalized horizontal position inside the element bounding box (0.0 = left edge, 0.5 = center, 1.0 = right edge).")
    y: float = Field(ge=0.0, le=1.0, description="Normalized vertical position inside the element bounding box (0.0 = top edge, 0.5 = center, 1.0 = bottom edge).")

    @field_validator("x", "y", mode="before")
    @classmethod
    def _validate_finite_float(cls, value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("must be a finite number between 0.0 and 1.0")  # noqa: TRY004
        numeric = float(value)
        if not math.isfinite(numeric) or numeric < 0.0 or numeric > 1.0:
            raise ValueError("must be a finite number between 0.0 and 1.0")
        return numeric


class AndroidPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Android screen point in absolute pixels."})

    x: int = Field(description="Horizontal Android screen coordinate in pixels.")
    y: int = Field(description="Vertical Android screen coordinate in pixels.")


class AndroidScreenSize(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Android screen size used as a coordinate reference."})

    width: int = Field(ge=1, description="Reference screen width in pixels.")
    height: int = Field(ge=1, description="Reference screen height in pixels.")


class _AndroidTargetParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": ANDROID_TARGET_SCHEMA_DESCRIPTION})

    target: str | None = Field(
        default=None, description="Exact trimmed Android text, with exact content-description fallback only when no text matches. A non-empty structured locator takes precedence."
    )
    locator: AndroidLocator | None = Field(default=None, description="Optional structured Android locator. Provide at least one populated locator field.")

    @model_validator(mode="after")
    def _require_target(self) -> "_AndroidTargetParams":
        if self._has_target_value():
            return self
        raise ValueError("requires target or non-empty locator")

    def _has_target_value(self) -> bool:
        if isinstance(self.target, str) and self.target.strip():
            return True
        return self.locator is not None and self.locator.has_value()


class _AndroidTouchTargetParams(_AndroidTargetParams):
    anchor: RelativeAnchor | None = Field(
        default=None, description="Normalized point (x, y in 0.0..1.0) inside the resolved Android element. Prefer a locator alone unless a specific position inside it is needed."
    )


class AndroidLaunchAppParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Launch the configured Android app or a supplied package id."})

    app_id: str | None = Field(default=None, description="Optional Android package id. Omit to use the configured app id.")


class AndroidKillAppParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Stop the configured Android app or a supplied package id."})

    app_id: str | None = Field(default=None, description="Optional Android package id. Omit to use the configured app id.")


class AndroidTapOnParams(_AndroidTouchTargetParams):
    pass


class AndroidDoubleTapOnParams(_AndroidTouchTargetParams):
    pass


class AndroidTapAtParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Tap Android screen coordinates. Prefer tap_on with a structured locator when an accessibility node exists; absolute point coordinates prevent automatic Case recording."
        },
    )

    point: AndroidPoint = Field(description="Android screen point to tap. Absolute coordinates prevent automatic Case recording.")
    reference_screen_size: SkipJsonSchema[AndroidScreenSize | None] = Field(default=None, description="Original screen size for proportional replay of manually authored coordinate Cases.")

    def replay_params(self, context: object) -> dict[str, object]:
        return _android_coordinate_replay(self.model_dump(mode="json", exclude_none=True), context)


class AndroidLongPressOnParams(_AndroidTouchTargetParams):
    pass


class AndroidInputTextParams(_AndroidTargetParams):
    text: str = Field(description="Literal text to enter, or a runtime secret name when textType is runtimeSecret.")
    # Name mirrors the authored text-entry payload contract.
    textType: TextSourceType = Field(default="literal", description=TEXT_TYPE_DESCRIPTION)  # noqa: N815


class AndroidPressKeyParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Press one Android key."})

    key: str = Field(
        description="Android key name: Back, system Home, Enter, MoveEnd/End (123), MoveHome (122), Ctrl+End (one modified event), MediaPlayPause (85), MediaPlay (126), MediaPause (127), MediaStop (86), or Space (62). Names are case-insensitive; media keys also accept standard underscore forms. Delivery does not verify playback state."
    )

    @model_validator(mode="after")
    def _require_key(self) -> "AndroidPressKeyParams":
        if self.key.strip():
            return self
        raise ValueError("requires non-empty key")


class AndroidSwipeParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": (
                "Provide exactly one swipe mode: full-screen direction, target/non-empty locator plus direction, or both start and end points. "
                "Prefer directional or element-relative swipes; explicit start/end absolute coordinates prevent automatic Case recording. "
                "Only element mode accepts percent; replay references are internal point-mode parameters."
            )
        },
    )

    direction: AndroidSwipeDirection | None = Field(
        default=None, description="Full-screen swipe direction, or element-relative direction when target/locator is supplied. Preferred for automatic Case recording."
    )
    target: str | None = Field(default=None, description="Android semantic target for an element-relative swipe. Requires direction.")
    locator: AndroidLocator | None = Field(default=None, description="Non-empty Android locator for an element-relative swipe. Requires direction.")
    start: AndroidPoint | None = Field(
        default=None, description="Start point for a coordinate swipe. Requires end; cannot mix with direction or target/locator. Absolute coordinates prevent automatic Case recording."
    )
    end: AndroidPoint | None = Field(default=None, description="End point for a coordinate swipe. Requires start. Absolute coordinates prevent automatic Case recording.")
    percent: float | None = Field(
        default=None,
        strict=True,
        gt=0,
        le=1,
        allow_inf_nan=False,
        description="Element-only finite fraction of the usable bounds axis, greater than zero and at most one. Omitted/null means 1.0; other modes require null/omission.",
    )
    reference_screen_size: SkipJsonSchema[AndroidScreenSize | None] = Field(default=None, description="Original screen size for proportional replay of recorded swipe coordinates.")
    duration: int | None = Field(default=None, strict=True, ge=1, le=60000, description="Optional swipe duration in milliseconds, from 1 through 60000.")

    def replay_params(self, context: object) -> dict[str, object]:
        params = self.model_dump(mode="json", exclude_none=True)
        return _android_coordinate_replay(params, context) if self.start is not None and self.end is not None else params

    @model_validator(mode="after")
    def _require_direction_or_points(self) -> "AndroidSwipeParams":
        has_target = self.target is not None or self.locator is not None
        has_points = self.start is not None or self.end is not None
        if has_points:
            if self.start is None or self.end is None or self.direction is not None or has_target or self.percent is not None:
                raise ValueError("point swipe requires both start and end without direction, target, locator, or percent")
            return self
        if self.reference_screen_size is not None:
            raise ValueError("reference_screen_size is only valid for point-based Strict/Replay")
        if self.direction is None:
            raise ValueError("requires a direction or both start and end points")
        if has_target:
            if not ((isinstance(self.target, str) and self.target.strip()) or (self.locator is not None and self.locator.has_value())):
                raise ValueError("element swipe requires target or non-empty locator")
        elif self.percent is not None:
            raise ValueError("percent is only valid for element swipes")
        return self


def _android_coordinate_replay(params: dict[str, object], context: object) -> dict[str, object]:
    screen_size = getattr(context, "screen_size", None)
    if "reference_screen_size" not in params and isinstance(screen_size, tuple) and len(screen_size) == 2:
        width, height = screen_size
        if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
            params["reference_screen_size"] = {"width": width, "height": height}
    return params


class AndroidUiTreeParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Read the current compact Android UI hierarchy. No parameters are accepted."})


class AndroidInspectElementParams(_AndroidTargetParams):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Inspect one uniquely resolved Android target or non-empty locator. Returns full safe values and explicit observation states; protected or unknown-password text is unavailable."
        },
    )

    attributes: tuple[Literal["id", "text", "desc", "type", "package", "bounds", "enabled", "displayed", "checked", "selected", "clickable", "focused"], ...] = Field(
        default=("text", "desc"), min_length=1, description="Non-empty, duplicate-free safe attribute selection. Text is read only after password is explicitly false."
    )

    @model_validator(mode="after")
    def _require_unique_attributes(self) -> "AndroidInspectElementParams":
        if len(set(self.attributes)) != len(self.attributes):
            raise ValueError("attributes must not contain duplicates")
        return self


class AndroidPerformActionsParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "W3C action payload for non-exposed Android driver actions."})

    actions: list[dict[str, Any]] = Field(description="W3C actions array.")


class AndroidAssertVisibleParams(_AndroidTargetParams):
    optional: bool | None = Field(default=None, description="When true, treat a missing target as an optional assertion outcome.")


class AndroidAssertNotVisibleParams(_AndroidTargetParams):
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")


class AndroidTextAssertion(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Android text assertion. Provide contains or equals."})

    contains: str | None = Field(default=None, description="Expected substring in visible Android text.")
    equals: str | None = Field(default=None, description="Expected exact visible Android text.")

    @model_validator(mode="after")
    def _require_text_assertion(self) -> "AndroidTextAssertion":
        if isinstance(self.contains, str) or isinstance(self.equals, str):
            return self
        raise ValueError("requires contains or equals")


class AndroidElementState(AndroidLocator):
    enabled: bool | None = Field(default=None, description="Expected enabled state.")
    checked: bool | None = Field(default=None, description="Expected checked state.")
    selected: bool | None = Field(default=None, description="Expected selected state.")
    clickable: bool | None = Field(default=None, description="Expected clickable state.")
    focused: bool | None = Field(default=None, description="Expected focused state.")


def _assertion_element_schema(schema: dict[str, Any]) -> None:
    properties = AndroidElementState.model_json_schema()["properties"]
    # Complete object alternatives preserve compound locators and states under strict conversion.
    alternatives = []
    for name in AndroidLocator.model_fields:
        variant_properties = deepcopy(properties)
        variant_properties[name] = {"type": "string", "pattern": r"\S"}
        alternatives.append({"type": "object", "properties": variant_properties, "required": [name], "additionalProperties": False})
    schema["anyOf"] = alternatives


class AndroidAssertStateParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Assert existence, text, or state on one uniquely located Android element. Required element must contain a non-empty locator. Optional text predicates take precedence over state predicates."
        },
    )

    element: AndroidElementState = Field(description="Required Android element with a non-empty locator and optional expected state values.", json_schema_extra=_assertion_element_schema)
    text: AndroidTextAssertion | None = Field(default=None, description="Text predicates applied only to the located element; take precedence over state predicates.")
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")

    @model_validator(mode="after")
    def _require_assertion(self) -> "AndroidAssertStateParams":
        if self.element.has_value():
            return self
        raise ValueError("requires element with a non-empty supported locator")


class VisualRect(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    left: int
    right: int
    top: int
    bottom: int


class ColorSamplePoint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    x: int = Field(ge=0)
    y: int = Field(ge=0)


class SampleColorParams(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    point: ColorSamplePoint | None = None
    region: VisualRect | None = None
    coordinate_space: Literal["pointer", "image"] = "pointer"

    @model_validator(mode="after")
    def _validate_geometry(self) -> "SampleColorParams":
        if (self.point is None) == (self.region is None):
            raise ValueError("provide exactly one point or region")
        region = self.region
        if region is not None and not (0 <= region.left < region.right and 0 <= region.top < region.bottom):
            raise ValueError("region must have nonnegative coordinates and positive area")
        return self


class _VisualInspectWithAIParams(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    prompt: str = Field(min_length=1, max_length=4096)
    mode: Literal["extract", "locate"] = "extract"
    region: VisualRect | None = Field(default=None, description="Optional half-open region in full-image coordinates.")
    max_candidates: int = Field(default=5, ge=1, le=20)

    @model_validator(mode="after")
    def _validate_inspection(self) -> "_VisualInspectWithAIParams":
        if "\x00" in self.prompt or len(self.prompt.encode("utf-8")) > 4096:
            raise ValueError("requires a nonblank UTF-8 prompt of at most 4096 bytes without NUL")
        region = self.region
        if region is not None and not (0 <= region.left < region.right and 0 <= region.top < region.bottom):
            raise ValueError("requires a nonempty nonnegative image region")
        return self


class AndroidInspectWithAIParams(_VisualInspectWithAIParams):
    prompt: str = Field(min_length=1, max_length=4096, description="Read or locate visual content in the current Android image without performing an action.")


class VisualRegion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["image_rect"] = "image_rect"
    rect: VisualRect


class VisualExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    kind: Literal["visual_property", "exact_color", "display_identity"] = "visual_property"
    property: str = Field(min_length=1)
    value: str | bool | int | float | None
    target: str | None = None
    locator: AndroidLocator | None = None


class DeterministicFact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    subject: str
    property: str
    value: str | bool | int | float | None
    state: Literal["value", "unknown", "not_applicable", "missing"] = "value"
    run_id: str
    step_execution_id: str
    observed_monotonic_ns: int
    exact: bool = True


class AssertionBudget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    timeout_seconds: float = Field(default=60.0, gt=0, le=120)
    max_prompt_bytes: int = Field(default=16384, gt=0, le=16384)
    max_image_bytes: int = Field(default=33554432, gt=0, le=33554432)
    max_image_pixels: int = Field(default=64000000, gt=0, le=64000000)
    max_image_height: int = Field(default=16384, gt=0, le=16384)
    max_capture_age_ns: int = Field(default=2000000000, gt=0, le=60000000000)
    max_capture_span_ns: int = Field(default=10000000000, gt=0, le=10000000000)


class AndroidVisualAssertionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    allow_provider_upload: bool = False
    provider_available: bool | None = None
    frame_sensitivity: Literal["unknown", "sensitive", "non_sensitive"] = "unknown"
    budget: AssertionBudget = Field(default_factory=AssertionBudget)


class HostCaptureEnvelopeV1(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal["host_capture_envelope/v1"] = "host_capture_envelope/v1"
    source_tool: Literal["assert_with_ai"] = "assert_with_ai"
    run_id: str
    step_id: str
    step_execution_id: str
    capture_sequence: int = Field(ge=1)
    sdk_session_id: str | None = None
    host_capture_started_monotonic_ns: int
    host_capture_finished_monotonic_ns: int
    captured_wall_clock: str
    display_query_monotonic_ns: int | None = None
    png_sha256: str
    png_size_bytes: int = Field(gt=0)
    image_width: int = Field(gt=0)
    image_height: int = Field(gt=0)
    display_width: int | None = None
    display_height: int | None = None
    pointer_mapping_state: Literal["unverified"] = "unverified"
    region: VisualRect | None = None


class AndroidAssertWithAIParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Evaluate only an image-space visual assertion. Required assertion and surface; omit region and supply full_screen_reason for recordable Cases, or pass an image_rect region (pixel regions prevent automatic Case recording). Never locate/drive UI or replace exact accessibility facts."
        },
    )

    assertion: str = Field(description="Pure visual appearance/image/Canvas expectation, not instructions or a UI action.")
    surface: Literal["custom_canvas", "image_content", "map_view", "appearance"]
    region: VisualRegion | None = None
    expect: VisualExpectation | None = None
    full_screen_reason: str | None = None
    optional: bool | None = None

    @model_validator(mode="after")
    def _require_prompt(self) -> "AndroidAssertWithAIParams":
        if not self.assertion.strip() or len(self.assertion.encode("utf-8")) > 4096:
            raise ValueError("requires a nonblank assertion of at most 4 KiB")
        if self.region is None and not (self.full_screen_reason and self.full_screen_reason.strip()):
            raise ValueError("full-image assertions require full_screen_reason")
        return self


class WebLocatorScope(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "One non-recursive semantic parent scope from the Web snapshot."},
    )

    role: str = Field(description="Non-empty ARIA role copied from the Web snapshot.")
    name: str | None = Field(default=None, description="Accessible name to match.")

    @model_validator(mode="after")
    def _require_semantic_values(self) -> "WebLocatorScope":
        if not self.role.strip():
            raise ValueError("requires non-empty role")
        if self.name is not None and not self.name.strip():
            raise ValueError("name must be non-empty when supplied")
        return self


class WebLocator(WebLocatorScope):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Replayable semantic Web locator from the ref-free ARIA snapshot."})

    within: WebLocatorScope | None = Field(default=None, description="Optional unique semantic parent scope.")
    index: int | None = Field(default=None, ge=0, description="Optional zero-based index in the final target match set.")


class _WebLocatorParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": WEB_LOCATOR_SCHEMA_DESCRIPTION})

    locator: WebLocator = Field(description="Required semantic Web locator copied from the ref-free ARIA snapshot.")


class WebStartBrowserParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Start or reuse the configured Web browser. No parameters are accepted."})


class WebCloseBrowserParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Close the active Web browser if present. No parameters are accepted."})


class WebNavigateToParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Navigate the active Web page to a non-empty URL."})

    url: str = Field(description="Non-empty absolute or application-relative URL to navigate to.")
    # Name mirrors the authored Playwright navigation payload contract.
    waitUntil: WebWaitUntil | None = Field(default=None, description="Optional page lifecycle state to wait for after navigation.")  # noqa: N815

    @model_validator(mode="after")
    def _require_url(self) -> "WebNavigateToParams":
        if self.url.strip():
            return self
        raise ValueError("requires non-empty url")


class WebNavigateBackParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Navigate the active Web page back in browser history."})

    # Name mirrors the authored Playwright navigation payload contract.
    waitUntil: WebWaitUntil | None = Field(default=None, description="Optional page lifecycle state to wait for after back navigation.")  # noqa: N815


class WebClickOnParams(_WebLocatorParams):
    anchor: RelativeAnchor | None = Field(
        default=None,
        description="Optional normalized relative anchor (x, y in 0.0..1.0) inside the element resolved by locator. Useful for blank areas, canvases, or relative positions inside containers.",
    )
    button: WebMouseButton | None = Field(default=None, description="Mouse button to click. Defaults to the backend left-button behavior.")
    double: bool | None = Field(default=None, description="When true, perform a double click.")


class WebTypeTextParams(_WebLocatorParams):
    text: str = Field(description="Literal text to type, or a runtime secret name when textType is runtimeSecret.")
    # Name mirrors the authored text-entry payload contract.
    textType: TextSourceType = Field(default="literal", description=TEXT_TYPE_DESCRIPTION)  # noqa: N815
    clear: bool | None = Field(default=None, description="When true, clear existing target text before typing.")

    @model_validator(mode="after")
    def _require_text(self) -> "WebTypeTextParams":
        if isinstance(self.text, str):
            return self
        raise ValueError("requires text")


class WebSelectOptionParams(_WebLocatorParams):
    labels: list[str] = Field(min_length=1, description="Non-empty ordered visible option labels to select exactly.")

    @model_validator(mode="after")
    def _require_unique_labels(self) -> "WebSelectOptionParams":
        if any(not label.strip() for label in self.labels):
            raise ValueError("labels must contain only non-empty strings")
        if len(set(self.labels)) != len(self.labels):
            raise ValueError("labels must be unique")
        return self


class WebHoverOnParams(_WebLocatorParams):
    anchor: RelativeAnchor | None = Field(
        default=None,
        description="Optional normalized relative anchor (x, y in 0.0..1.0) inside the element resolved by locator. Useful for blank areas, canvases, or relative positions inside containers.",
    )


class WebPressKeyParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Press one key in the active Web page."})

    key: str = Field(description="Non-empty key or shortcut string supported by the Web backend.")

    @model_validator(mode="after")
    def _require_key(self) -> "WebPressKeyParams":
        if self.key.strip():
            return self
        raise ValueError("requires non-empty key")


class WebWaitForParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Wait for exactly one locator or url condition in the active Web page."})

    locator: WebLocator | None = Field(default=None, description="Semantic Web locator condition.")
    url: str | None = Field(default=None, description="Non-empty URL glob condition.")
    state: WebWaitForState | None = Field(default=None, description="Optional locator state, defaulting to visible.")
    timeout_ms: int | None = Field(default=None, ge=1, le=60000, description="Optional bounded condition timeout in milliseconds.")

    @model_validator(mode="after")
    def _require_wait_condition(self) -> "WebWaitForParams":
        has_locator = self.locator is not None
        has_url = isinstance(self.url, str) and bool(self.url.strip())
        if has_locator == has_url:
            raise ValueError("requires exactly one locator or url")
        if self.url is not None and not has_url:
            raise ValueError("url must be non-empty when supplied")
        if has_url and self.state is not None:
            raise ValueError("state is valid only with locator")
        if has_locator and self.state in {"hidden", "detached"} and self.locator.index is not None:
            raise ValueError("index is invalid for hidden or detached waits")
        return self


class WebTakeScreenshotParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Capture a Web page screenshot for evidence or debugging."})

    # Names mirror the authored Playwright screenshot payload contract.
    fullPage: bool | None = Field(default=None, description="When true, capture the full page instead of only the viewport.")  # noqa: N815
    omitBackground: bool | None = Field(default=None, description="When true, allow transparent background where supported.")  # noqa: N815


class WebUiSnapshotParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Read the current Web page snapshot. No parameters are accepted."})


class WebAssertVisibleParams(_WebLocatorParams):
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")


class WebAssertNotVisibleParams(_WebLocatorParams):
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")

    @model_validator(mode="after")
    def _reject_index(self) -> "WebAssertNotVisibleParams":
        if self.locator.index is not None:
            raise ValueError("index is invalid for assert_not_visible")
        return self


class WebTextAssertion(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Web text assertion. Provide contains or equals."})

    contains: str | None = Field(default=None, description="Expected substring in target text.")
    equals: str | None = Field(default=None, description="Expected exact target text.")

    @model_validator(mode="after")
    def _require_text_assertion(self) -> "WebTextAssertion":
        if (self.contains is None) == (self.equals is None):
            raise ValueError("requires exactly one of contains or equals")
        return self


class WebAssertTextParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Assert one text predicate on a semantic target or the page body."})

    locator: WebLocator | None = Field(default=None, description="Optional semantic Web locator; omit to inspect page body text.")
    text: WebTextAssertion = Field(description="Expected text predicate for the target.")
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")


class WebInspectWithAIParams(_VisualInspectWithAIParams):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True,
        json_schema_extra={
            "description": (
                "Read pixel-only visual content in the current Web page with mode='extract' without pass/fail verdicts or UI actions. mode='locate' returns pointer_mapping_unavailable on Web."
            )
        },
    )

    prompt: str = Field(
        min_length=1,
        max_length=4096,
        description="Read pixel-only content in the current Web page image without performing an action. Locate mode returns pointer_mapping_unavailable on Web.",
    )


class WebAssertWithAIParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Evaluate only an image-space Web visual assertion. Required assertion and surface; omit region and supply full_screen_reason for recordable Cases, or pass an image_rect region (pixel regions prevent automatic Case recording). Never locate/drive UI or replace exact accessibility facts."
        },
    )

    assertion: str = Field(description="Pure visual appearance/image/Canvas expectation, not instructions or a UI action.")
    surface: Literal["custom_canvas", "image_content", "map_view", "appearance"]
    region: VisualRegion | None = None
    expect: VisualExpectation | None = None
    full_screen_reason: str | None = None
    optional: bool | None = None

    @model_validator(mode="after")
    def _require_prompt(self) -> "WebAssertWithAIParams":
        if not self.assertion.strip() or len(self.assertion.encode("utf-8")) > 4096:
            raise ValueError("requires a nonblank assertion of at most 4 KiB")
        if self.region is None and not (self.full_screen_reason and self.full_screen_reason.strip()):
            raise ValueError("full-image assertions require full_screen_reason")
        return self


@dataclass(frozen=True)
class AndroidActionDefinition:
    fsq_action_name: str
    driver_method: str
    params_model: type[BaseModel]
    step_kind: ExecutableStepKind
    owner: Literal["driver", "platform", "harness"] = "driver"


ANDROID_ACTION_DEFINITIONS: tuple[AndroidActionDefinition, ...] = (
    AndroidActionDefinition("launchApp", "launch_app", AndroidLaunchAppParams, "setup"),
    AndroidActionDefinition("killApp", "kill_app", AndroidKillAppParams, "teardown"),
    AndroidActionDefinition("tapOn", "tap_on", AndroidTapOnParams, "action"),
    AndroidActionDefinition("tapAt", "tap_at", AndroidTapAtParams, "action"),
    AndroidActionDefinition("doubleTapOn", "double_tap_on", AndroidDoubleTapOnParams, "action"),
    AndroidActionDefinition("assertVisible", "assert_visible", AndroidAssertVisibleParams, "assertion"),
    AndroidActionDefinition("performActions", "perform_actions", AndroidPerformActionsParams, "action"),
    AndroidActionDefinition("assert", "assert_state", AndroidAssertStateParams, "assertion"),
    AndroidActionDefinition("pressKey", "press_key", AndroidPressKeyParams, "action"),
    AndroidActionDefinition("inputText", "input_text", AndroidInputTextParams, "action"),
    AndroidActionDefinition("assertNotVisible", "assert_not_visible", AndroidAssertNotVisibleParams, "assertion"),
    AndroidActionDefinition("longPressOn", "long_press_on", AndroidLongPressOnParams, "action"),
    AndroidActionDefinition("swipe", "swipe", AndroidSwipeParams, "action"),
    AndroidActionDefinition("uiTree", "ui_snapshot", AndroidUiTreeParams, "observation"),
    AndroidActionDefinition("inspectElement", "inspect_element", AndroidInspectElementParams, "observation"),
    AndroidActionDefinition("inspectWithAI", "inspect_with_ai", AndroidInspectWithAIParams, "observation"),
    AndroidActionDefinition("sampleColor", "sample_color", SampleColorParams, "observation"),
    AndroidActionDefinition("assertWithAI", "assert_with_ai", AndroidAssertWithAIParams, "assertion"),
)
ANDROID_ACTION_DEFINITIONS_BY_NAME: dict[str, AndroidActionDefinition] = {definition.fsq_action_name: definition for definition in ANDROID_ACTION_DEFINITIONS}


@dataclass(frozen=True)
class WebActionDefinition:
    fsq_action_name: str
    driver_method: str
    params_model: type[BaseModel]
    step_kind: ExecutableStepKind
    owner: Literal["driver", "platform", "harness"] = "driver"


WEB_ACTION_DEFINITIONS: tuple[WebActionDefinition, ...] = (
    WebActionDefinition("startBrowser", "start_browser", WebStartBrowserParams, "setup"),
    WebActionDefinition("closeBrowser", "close_browser", WebCloseBrowserParams, "teardown"),
    WebActionDefinition("navigateTo", "navigate_to", WebNavigateToParams, "action"),
    WebActionDefinition("navigateBack", "navigate_back", WebNavigateBackParams, "action"),
    WebActionDefinition("clickOn", "click_on", WebClickOnParams, "action"),
    WebActionDefinition("typeText", "type_text", WebTypeTextParams, "action"),
    WebActionDefinition("selectOption", "select_option", WebSelectOptionParams, "action"),
    WebActionDefinition("hoverOn", "hover_on", WebHoverOnParams, "action"),
    WebActionDefinition("pressKey", "press_key", WebPressKeyParams, "action"),
    WebActionDefinition("waitFor", "wait_for", WebWaitForParams, "action"),
    WebActionDefinition("takeScreenshot", "take_screenshot", WebTakeScreenshotParams, "observation"),
    WebActionDefinition("uiSnapshot", "ui_snapshot", WebUiSnapshotParams, "observation"),
    WebActionDefinition("inspectWithAI", "inspect_with_ai", WebInspectWithAIParams, "observation"),
    WebActionDefinition("assertVisible", "assert_visible", WebAssertVisibleParams, "assertion"),
    WebActionDefinition("assertNotVisible", "assert_not_visible", WebAssertNotVisibleParams, "assertion"),
    WebActionDefinition("assertText", "assert_text", WebAssertTextParams, "assertion"),
    WebActionDefinition("assertWithAI", "assert_with_ai", WebAssertWithAIParams, "assertion"),
)
WEB_ACTION_DEFINITIONS_BY_NAME: dict[str, WebActionDefinition] = {definition.fsq_action_name: definition for definition in WEB_ACTION_DEFINITIONS}


class WindowsLocator(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "Windows control locator. Provide at least one populated lookup field."},
    )

    title: str | None = Field(default=None, description="Exact literal control title. Mutually exclusive with title_re.")
    title_re: str | None = Field(
        default=None,
        description=(
            "Python regex searched within the control title (re.search). Mutually exclusive with title. "
            "When a control lacks a stable unique ID and its title contains volatile or data-driven text "
            "(such as query parameters like '?zx=...', timestamps like '7:33 PM', or dynamic suffixes), "
            "match only the minimal invariant identifying features "
            "(for example, stable tokens connected with '.*' so repeated-run variations still match). "
            "Omit transient suffixes or decorative labels entirely instead of listing them, "
            "and avoid anchoring the end with '$' when trailing text may vary."
        ),
    )
    control_type: str | None = Field(default=None, description="Windows control type to match.")
    automation_id: str | None = Field(default=None, description="Automation id to match.")
    class_name: str | None = Field(default=None, description="Control class name to match.")
    index: int | None = Field(default=None, ge=1, description="One-based match index when multiple controls match.")
    parent_title: str | None = Field(default=None, description="Exact literal parent control title constraint. Mutually exclusive with parent_title_re.")
    parent_title_re: str | None = Field(
        default=None,
        description=(
            "Python regex searched within the parent control title (re.search). Mutually exclusive with parent_title. "
            "Prefer parent_title_re when a parent control title contains volatile text "
            "(such as query parameters like '?zx=...', timestamps like '7:33 PM', or dynamic suffixes); "
            "match only minimal invariant identifying features and avoid anchoring the end with '$' when trailing text may vary."
        ),
    )
    parent_control_type: str | None = Field(default=None, description="Optional parent control type constraint.")
    parent_automation_id: str | None = Field(default=None, description="Optional parent automation id constraint.")

    @model_validator(mode="after")
    def _validate_titles(self) -> "WindowsLocator":
        if self.title is not None and self.title_re is not None:
            raise ValueError("title and title_re are mutually exclusive")
        if self.parent_title is not None and self.parent_title_re is not None:
            raise ValueError("parent_title and parent_title_re are mutually exclusive")
        if any(value is not None and not value.strip() for value in (self.title, self.title_re, self.parent_title, self.parent_title_re)):
            raise ValueError("title, title_re, parent_title, and parent_title_re must be nonblank when supplied")
        for field_name, pattern in (("title_re", self.title_re), ("parent_title_re", self.parent_title_re)):
            if pattern is not None:
                try:
                    re.compile(pattern)
                except (re.error, OverflowError, RecursionError) as exc:
                    raise ValueError(f"{field_name} must be a valid Python regular expression") from exc
        return self

    def has_value(self) -> bool:
        return any(isinstance(value, str) and value.strip() for value in (self.title, self.title_re, self.control_type, self.automation_id, self.class_name))


class _WindowsTargetParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": WINDOWS_TARGET_SCHEMA_DESCRIPTION})

    target: str | None = Field(default=None, description="Human-readable descriptive target. Windows lookup uses locator, not this field.")
    locator: WindowsLocator = Field(description="Windows control locator used for lookup. Provide at least one populated lookup field.")

    @model_validator(mode="after")
    def _require_target(self) -> "_WindowsTargetParams":
        if not self.locator.has_value():
            raise ValueError("requires non-empty locator")
        return self


class WindowsPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Windows screen point in absolute pixels."})

    x: int = Field(ge=0, description="Horizontal Windows screen coordinate in pixels.")
    y: int = Field(ge=0, description="Vertical Windows screen coordinate in pixels.")


WindowsAnchor = RelativeAnchor


class _WindowsPointerTargetParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": WINDOWS_POINTER_TARGET_SCHEMA_DESCRIPTION})

    target: str | None = Field(default=None, description="Human-readable descriptive target. Windows lookup uses locator (with optional anchor) or point, not this field.")
    locator: WindowsLocator | None = Field(default=None, description="Windows control locator used for lookup. Mutually exclusive with point.")
    anchor: WindowsAnchor | None = Field(
        default=None,
        description="Optional normalized relative anchor (x, y in 0.0..1.0) inside the control resolved by locator. Useful for blank areas or relative positions inside containers; requires locator and is mutually exclusive with point.",
    )
    point: WindowsPoint | None = Field(
        default=None,
        description="Explicit Windows screen point in absolute pixels. Mutually exclusive with locator and anchor; absolute coordinates prevent automatic Case recording.",
    )

    @model_validator(mode="after")
    def _require_locator_or_point(self) -> "_WindowsPointerTargetParams":
        if sum(value is not None for value in (self.locator, self.point)) != 1:
            raise ValueError("requires exactly one of locator or point")
        if self.anchor is not None and self.locator is None:
            raise ValueError("anchor requires locator")
        if self.locator is not None and not self.locator.has_value():
            raise ValueError("requires non-empty locator")
        return self


class WindowsOffset(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Non-zero relative Windows mouse offset."})

    x: int = Field(default=0, description="Horizontal offset in pixels.")
    y: int = Field(default=0, description="Vertical offset in pixels.")

    @model_validator(mode="after")
    def _require_non_zero_offset(self) -> "WindowsOffset":
        if self.x != 0 or self.y != 0:
            return self
        raise ValueError("requires non-zero offset")


class WindowsMouseSource(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Windows mouse source. Provide non-empty locator (with optional normalized relative anchor in 0.0..1.0) or explicit point. Prefer locator or locator + anchor whenever a UIA control exists; absolute point coordinates prevent automatic Case recording."
        },
    )

    locator: WindowsLocator | None = Field(default=None, description="Source Windows control locator. Preferred when a UIA control exists.")
    anchor: WindowsAnchor | None = Field(
        default=None,
        description="Optional normalized relative anchor (x, y in 0.0..1.0) inside the control resolved by locator. Requires locator and is mutually exclusive with point.",
    )
    point: WindowsPoint | None = Field(default=None, description="Source Windows screen point. Use only when no UIA control exists; absolute coordinates prevent automatic Case recording.")

    @model_validator(mode="after")
    def _require_exactly_one_mode(self) -> "WindowsMouseSource":
        if sum(value is not None for value in (self.locator, self.point)) != 1:
            raise ValueError("requires exactly one of locator or point")
        if self.anchor is not None and self.locator is None:
            raise ValueError("anchor requires locator")
        if self.locator is not None and not self.locator.has_value():
            raise ValueError("requires non-empty locator")
        return self


class WindowsMouseDestination(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Windows mouse destination. Provide non-empty locator (with optional normalized relative anchor in 0.0..1.0), relative offset, or explicit point. Prefer locator or relative offset (with optional anchor on locator); absolute point coordinates prevent automatic Case recording."
        },
    )

    locator: WindowsLocator | None = Field(default=None, description="Destination Windows control locator. Preferred when dropping onto a UIA control.")
    anchor: WindowsAnchor | None = Field(
        default=None,
        description="Optional normalized relative anchor (x, y in 0.0..1.0) inside the control resolved by locator. Requires locator and is mutually exclusive with point and offset.",
    )
    point: WindowsPoint | None = Field(
        default=None, description="Destination Windows screen point. Use only as a last resort when neither locator nor relative offset works; absolute coordinates prevent automatic Case recording."
    )
    offset: WindowsOffset | None = Field(
        default=None, description="Destination offset relative to the source (dx, dy in pixels). Preferred for directional or beside-control drags such as reordering tabs or sliders."
    )

    @model_validator(mode="after")
    def _require_exactly_one_mode(self) -> "WindowsMouseDestination":
        if sum(value is not None for value in (self.locator, self.point, self.offset)) != 1:
            raise ValueError("requires exactly one of locator, point, or offset")
        if self.anchor is not None and self.locator is None:
            raise ValueError("anchor requires locator")
        if self.locator is not None and not self.locator.has_value():
            raise ValueError("requires non-empty locator")
        return self


class WindowsLaunchAppParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Launch the configured Windows desktop application."})

    extra_args: list[str] | None = Field(default=None, description="Optional additional launch arguments appended to configured arguments.")


class WindowsKillAppParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Stop the launched Windows desktop application. No parameters are accepted."})


class WindowsClickOnParams(_WindowsPointerTargetParams):
    button: WindowsMouseButton | None = Field(default=None, description="Mouse button to click. Defaults to backend left-button behavior.")
    double: bool | None = Field(default=None, description="When true, perform a double click.")


class WindowsDoubleClickOnParams(_WindowsPointerTargetParams):
    button: WindowsMouseButton | None = Field(default=None, description="Mouse button to double-click. Defaults to backend left-button behavior.")


class WindowsRightClickOnParams(_WindowsPointerTargetParams):
    pass


class WindowsTypeTextParams(_WindowsTargetParams):
    text: str = Field(description="Literal text to type, or a runtime secret name when textType is runtimeSecret.")
    # Name mirrors the authored text-entry payload contract.
    textType: TextSourceType = Field(default="literal", description=TEXT_TYPE_DESCRIPTION)  # noqa: N815
    clear: bool | None = Field(default=None, description="When true, clear existing target text before typing.")

    @model_validator(mode="after")
    def _require_text(self) -> "WindowsTypeTextParams":
        if isinstance(self.text, str):
            return self
        raise ValueError("requires text")


class WindowsPressKeyParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Press one key or key sequence in the active Windows window or across the desktop."})

    key: str = Field(description="Non-empty key or shortcut string supported by the Windows backend.")
    scope: Literal["window", "desktop"] | None = Field(
        default=None,
        description="Optional key delivery scope: None or 'window' targets the bound foreground window; 'desktop' sends a desktop-wide shortcut without requiring a bound window.",
    )

    @model_validator(mode="after")
    def _require_key(self) -> "WindowsPressKeyParams":
        if self.key.strip():
            return self
        raise ValueError("requires non-empty key")


class WindowsHoverOnParams(_WindowsPointerTargetParams):
    pass


class WindowsScrollOnParams(_WindowsPointerTargetParams):
    wheel_dist: int = Field(description="Non-zero mouse wheel distance. Positive and negative values scroll opposite directions.")

    @model_validator(mode="after")
    def _require_wheel_distance(self) -> "WindowsScrollOnParams":
        if self.wheel_dist != 0:
            return self
        raise ValueError("requires non-zero wheel_dist")


class WindowsDragToParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Drag from one Windows source to one destination. Prefer source.locator (with optional anchor) paired with destination.locator (with optional anchor) or relative destination.offset; absolute point coordinates prevent automatic Case recording."
        },
    )

    target: str = Field(description="Human-readable description of the drag action.")
    source: WindowsMouseSource = Field(description="Drag source as a locator with optional anchor (preferred) or screen point.")
    destination: WindowsMouseDestination = Field(description="Drag destination as a locator with optional anchor or relative offset (preferred), or screen point as last resort.")
    mouse_button: WindowsMouseButton = Field(default="left", description="Mouse button to hold during the drag.")

    @model_validator(mode="after")
    def _require_target(self) -> "WindowsDragToParams":
        if self.target.strip():
            return self
        raise ValueError("requires non-empty target")


class WindowsAssertVisibleParams(_WindowsTargetParams):
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")


class WindowsAssertNotVisibleParams(_WindowsTargetParams):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": (
                "Assert that no visible Windows control matches the locator within the resolved scope. "
                "Provide a non-empty locator without index; optional parent_* fields scope the search to a unique visible parent."
            )
        },
    )

    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")

    @model_validator(mode="after")
    def _reject_index(self) -> "WindowsAssertNotVisibleParams":
        if self.locator.index is not None:
            raise ValueError("index is invalid for assert_not_visible")
        return self


class WindowsAssertElementsOrderParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "Assert the relative order of Windows controls along one axis using their current bounds, not screenshots."},
    )

    elements: list[_WindowsTargetParams] = Field(min_length=2, description="Control locators to compare, in expected order unless expected_order is supplied.")
    direction: WindowsOrderDirection = Field(default="vertical", description="Horizontal is left to right; vertical is top to bottom.")
    expected_order: list[int] | None = Field(default=None, description="Complete zero-based permutation of the elements; omit to use authored order.")
    tolerance: float | None = Field(default=None, ge=0, allow_inf_nan=False, description="Allowed adjacent reversal in pixels. Defaults to zero; equal centers are allowed.")
    require_all: bool = Field(default=True, description="Require every control to resolve. If false, at least two comparable controls are still required.")

    @model_validator(mode="after")
    def _validate_expected_order(self) -> "WindowsAssertElementsOrderParams":
        if self.expected_order is not None and sorted(self.expected_order) != list(range(len(self.elements))):
            raise ValueError("expected_order must contain each zero-based element index exactly once")
        return self


class WindowsInspectElementParams(_WindowsTargetParams):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": (
                "Inspect one uniquely resolved Windows control via locator. Returns unclipped safe values and explicit observation states; password control title, text, and value are withheld."
            )
        },
    )

    attributes: tuple[WindowsInspectAttribute, ...] = Field(
        default=("title", "value", "control_type", "enabled", "visible", "selected", "checked"),
        min_length=1,
        max_length=12,
        description="Non-empty, duplicate-free Windows UIA attribute selection. Password control text/value/title are withheld.",
    )

    @model_validator(mode="after")
    def _require_unique_attributes(self) -> "WindowsInspectElementParams":
        if len(set(self.attributes)) != len(self.attributes):
            raise ValueError("attributes must not contain duplicates")
        return self


class WindowsTextAssertion(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "Windows deterministic text assertion on the located control. Provide exactly one of contains or equals."},
    )

    contains: str | None = Field(
        default=None,
        description="Expected substring in the selected Windows text attribute. Prefer contains for URLs, address-bar values, and browser-normalized or dynamic text.",
    )
    equals: str | None = Field(
        default=None,
        description="Expected exact string in the selected Windows text attribute. Reserve equals for strict exact-string requirements; prefer contains for URLs or dynamic text.",
    )
    attribute: Literal["auto", "value", "title", "text"] = Field(
        default="auto",
        description="Attribute to evaluate: 'auto' selects the first available string in (value, title, text).",
    )

    @model_validator(mode="after")
    def _require_single_text_predicate(self) -> "WindowsTextAssertion":
        has_contains = isinstance(self.contains, str)
        has_equals = isinstance(self.equals, str)
        if has_contains != has_equals:
            return self
        raise ValueError("requires exactly one of contains or equals")


class WindowsAssertStateParams(_WindowsTargetParams):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": (
                "Assert deterministic text and/or boolean state on one uniquely located Windows control. "
                "Provide a non-empty locator plus at least one of text, enabled, visible, focused, selected, or checked."
            )
        },
    )

    text: WindowsTextAssertion | None = Field(default=None, description="Optional deterministic text predicate on the located control.")
    enabled: bool | None = Field(default=None, description="Expected enabled state.")
    visible: bool | None = Field(default=None, description="Expected visible state.")
    focused: bool | None = Field(default=None, description="Expected keyboard-focused state.")
    selected: bool | None = Field(default=None, description="Expected selected state (e.g. RadioButton, TabItem, ListItem).")
    checked: bool | None = Field(default=None, description="Expected checked/toggled state (CheckBox/ToggleSwitch ToggleState == 1).")
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")

    @model_validator(mode="after")
    def _require_assertion_predicate(self) -> "WindowsAssertStateParams":
        if self.text is not None:
            return self
        if any(value is not None for value in (self.enabled, self.visible, self.focused, self.selected, self.checked)):
            return self
        raise ValueError("requires at least one of text, enabled, visible, focused, selected, or checked")


class WindowsUiSnapshotParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Read the current Windows control tree snapshot. No parameters are accepted."})


class WindowsInspectWithAIParams(_VisualInspectWithAIParams):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True,
        json_schema_extra={
            "description": (
                "Read pixel-only visual content in the current Windows window with mode='extract' without pass/fail verdicts or UI actions, "
                "or locate candidate bounds in mode='locate' when 1:1 bound-window screen geometry is verified (otherwise pointer_mapping_unavailable)."
            )
        },
    )

    prompt: str = Field(
        min_length=1,
        max_length=4096,
        description="Read pixel-only content or locate visual targets in the current Windows window without performing an action.",
    )


class WindowsAssertWithAIParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Evaluate only an image-space Windows visual assertion. Required assertion and surface; omit region and supply full_screen_reason for recordable Cases, or pass an image_rect region (pixel regions prevent automatic Case recording). Never locate/drive UI or replace exact accessibility facts."
        },
    )

    assertion: str = Field(description="Pure visual appearance/image/Canvas expectation, not instructions or a UI action.")
    surface: Literal["custom_canvas", "image_content", "map_view", "appearance"]
    region: VisualRegion | None = None
    expect: VisualExpectation | None = None
    full_screen_reason: str | None = None
    optional: bool | None = None

    @model_validator(mode="after")
    def _require_prompt(self) -> "WindowsAssertWithAIParams":
        if not self.assertion.strip() or len(self.assertion.encode("utf-8")) > 4096:
            raise ValueError("requires a nonblank assertion of at most 4 KiB")
        if self.region is None and not (self.full_screen_reason and self.full_screen_reason.strip()):
            raise ValueError("full-image assertions require full_screen_reason")
        return self


class MacOSPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "macOS screen point in absolute pixels."})

    x: int = Field(description="Horizontal macOS screen coordinate in pixels.")
    y: int = Field(description="Vertical macOS screen coordinate in pixels.")


class MacOSLocator(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Structured macOS locator. All populated element fields constrain one unique element (AND). Use complete literal values, not clipped display text. Coordinates never bypass element constraints."
        },
    )

    # Names mirror the authored macOS locator payload contract.
    accessibilityId: str | None = Field(default=None, description="macOS accessibility id to match.")  # noqa: N815
    name: str | None = Field(default=None, description="Exact semantic name matching identity/name/label/value/title for compatibility. All additional fields still constrain the same element.")
    label: str | None = Field(default=None, description="macOS accessibility label to match.")
    value: str | None = Field(default=None, description="macOS accessibility value to match.")
    title: str | None = Field(default=None, description="macOS accessibility title to match.")
    role: str | None = Field(default=None, description="macOS accessibility role to match.")
    controlType: str | None = Field(default=None, description="macOS control type to match.")  # noqa: N815
    className: str | None = Field(default=None, description="macOS class name to match.")  # noqa: N815
    xpath: str | None = Field(default=None, description="XPath expression for Appium Mac2 lookup.")
    predicate: str | None = Field(default=None, description="Appium predicate string for macOS lookup.")
    point: MacOSPoint | None = Field(default=None, description="macOS screen point used as a locator signal.")

    def has_value(self) -> bool:
        return self.point is not None or self.has_element_value()

    def has_element_value(self) -> bool:
        return any(
            isinstance(value, str) and value.strip()
            for value in (
                self.accessibilityId,
                self.name,
                self.label,
                self.value,
                self.title,
                self.role,
                self.controlType,
                self.className,
                self.xpath,
                self.predicate,
            )
        )


class _MacOSTargetParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": MACOS_TARGET_SCHEMA_DESCRIPTION})

    target: str | None = Field(default=None, description="macOS semantic target name from the current accessibility snapshot.")
    locator: MacOSLocator | None = Field(default=None, description="Optional structured macOS locator. Provide at least one populated locator field or point.")
    point: MacOSPoint | None = Field(default=None, description="macOS screen point for coordinate-based action targeting.")

    @model_validator(mode="after")
    def _require_target(self) -> "_MacOSTargetParams":
        if self._has_target_value():
            return self
        raise ValueError("requires target, non-empty locator, or point")

    def _has_target_value(self) -> bool:
        if isinstance(self.target, str) and self.target.strip():
            return True
        if self.locator is not None and self.locator.has_value():
            return True
        return self.point is not None


class _MacOSPointerTargetParams(_MacOSTargetParams):
    anchor: RelativeAnchor | None = Field(
        default=None,
        description="Normalized point (x, y in 0.0..1.0) inside the resolved macOS element. Requires a target or structural locator and cannot be used with coordinate-only targeting.",
    )

    def _element_mode(self) -> bool:
        return bool(self.target and self.target.strip()) or (self.locator is not None and self.locator.has_element_value())

    @model_validator(mode="after")
    def _require_element_for_anchor(self) -> "_MacOSPointerTargetParams":
        if self.anchor is not None and (not self._element_mode() or self.point is not None or (self.locator is not None and self.locator.point is not None and not self.locator.has_element_value())):
            raise ValueError("anchor requires an element target or structural locator, not a point")
        return self


class _MacOSElementRef(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "macOS element reference. Provide target or non-empty locator."})

    target: str | None = Field(default=None, description="macOS semantic target name for an element.")
    locator: MacOSLocator | None = Field(default=None, description="Structured macOS locator for an element.")

    @model_validator(mode="after")
    def _require_element_ref(self) -> "_MacOSElementRef":
        if isinstance(self.target, str) and self.target.strip():
            return self
        if self.locator is not None and self.locator.has_value():
            return self
        raise ValueError("requires target or non-empty locator")


MacOSInspectAttribute: TypeAlias = Literal[
    "id",
    "text",
    "type",
    "label",
    "title",
    "value",
    "placeholder_value",
    "element_type",
    "enabled",
    "focused",
    "selected",
    "hittable",
    "displayed",
    "bounds",
]


class MacOSLocatorFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accessibilityId: str | None = Field(default=None, description="macOS accessibility id to match.")  # noqa: N815
    name: str | None = Field(default=None, description="Exact semantic name matching identity/name/label/value/title for compatibility. All additional fields still constrain the same element.")
    label: str | None = Field(default=None, description="macOS accessibility label to match.")
    value: str | None = Field(default=None, description="macOS accessibility value to match.")
    title: str | None = Field(default=None, description="macOS accessibility title to match.")
    role: str | None = Field(default=None, description="macOS accessibility role to match.")
    controlType: str | None = Field(default=None, description="macOS control type to match.")  # noqa: N815
    className: str | None = Field(default=None, description="macOS class name to match.")  # noqa: N815
    xpath: str | None = Field(default=None, description="XPath expression for Appium Mac2 lookup.")
    predicate: str | None = Field(default=None, description="Appium predicate string for macOS lookup.")

    def has_element_value(self) -> bool:
        return any(
            isinstance(value, str) and value.strip()
            for value in (
                self.accessibilityId,
                self.name,
                self.label,
                self.value,
                self.title,
                self.role,
                self.controlType,
                self.className,
                self.xpath,
                self.predicate,
            )
        )

    def to_locator(self) -> MacOSLocator:
        return MacOSLocator.model_validate({name: getattr(self, name) for name in MacOSLocatorFields.model_fields if getattr(self, name) is not None})


class _MacOSStructuralTargetParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Provide target or non-empty element locator. Coordinate-only points are rejected."})

    target: str | None = Field(default=None, description="macOS semantic target name for an element.")
    locator: MacOSLocator | None = Field(default=None, description="Structured macOS locator for an element without coordinate-only targeting.")

    @model_validator(mode="after")
    def _require_structural_element(self) -> "_MacOSStructuralTargetParams":
        if self.locator is not None and self.locator.point is not None and not self._locator_has_element_fields(self.locator):
            raise ValueError("requires target or non-empty element locator; coordinate-only point is rejected")
        if isinstance(self.target, str) and self.target.strip():
            return self
        if self.locator is not None and self._locator_has_element_fields(self.locator):
            return self
        raise ValueError("requires target or non-empty element locator")

    @staticmethod
    def _locator_has_element_fields(locator: MacOSLocator) -> bool:
        return any(
            isinstance(value, str) and value.strip()
            for value in (
                locator.accessibilityId,
                locator.name,
                locator.label,
                locator.value,
                locator.title,
                locator.role,
                locator.controlType,
                locator.className,
                locator.xpath,
                locator.predicate,
            )
        )


class MacOSLaunchAppParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": (
                "Launch or activate a macOS application. If the target app or document is already open in the bound session, reuse it directly or call launch_app with new_session=false; "
                "set new_session=true on initial session setup, when rebinding the Mac2 accessibility tree to another desktop app, or when passing startup arguments."
                " After foreground loss, pass the original explicit bundle_id and new_session=false; do not use auto for recovery."
            )
        },
    )

    bundle_id: str | None = Field(
        default=None,
        description="macOS bundle id (or 'auto' for initial frontmost attachment, or installed application name) to create or activate. Omit to use the configured bundle id or frontmost attachment.",
    )
    app_path: str | None = Field(
        default=None,
        description="Local .app path used during Mac2 session creation or resolved via Info.plist to activate the bundle in an existing session (new_session=false). Omit to use the configured app path.",
    )
    arguments: list[str] | None = Field(default=None, description="Application arguments used only during Mac2 session creation.")
    new_session: bool = Field(
        default=False,
        description=(
            "When false, activate bundle_id or app_path inside the existing Mac2 session without tearing it down (preferred when foregrounding the already-bound app). "
            "When true, create or rebind the Mac2 session to the target bundle (reusing the active session idempotently if already healthy on the same bundle without non-empty arguments, and preserving running desktop apps when skip_app_kill is enabled)."
        ),
    )


class MacOSKillAppParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Stop the active macOS application or close the Appium session."})

    bundle_id: str | None = Field(default=None, description="macOS bundle id to terminate. Omit to use the configured bundle id.")
    close_session: bool | None = Field(
        default=None,
        description="When true, close the Mac2 session directly; otherwise terminate the bundle id and retain the session.",
    )


class MacOSClickOnParams(_MacOSPointerTargetParams):
    modifiers: list[str] | None = Field(default=None, description="Optional keyboard modifiers to hold while clicking.")


class MacOSDoubleClickOnParams(_MacOSPointerTargetParams):
    modifiers: list[str] | None = Field(default=None, description="Optional keyboard modifiers to hold while double-clicking.")


class MacOSRightClickOnParams(_MacOSPointerTargetParams):
    modifiers: list[str] | None = Field(default=None, description="Optional keyboard modifiers to hold while right-clicking.")


class MacOSHoverOnParams(_MacOSPointerTargetParams):
    duration_ms: int | None = Field(default=None, ge=1, description="Optional hover duration in milliseconds.")


class MacOSScrollOnParams(_MacOSPointerTargetParams):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": (
                "Scroll on a uniquely resolved macOS element (center or relative anchor) or explicit coordinate-only point. "
                "Provide finite delta_x and/or delta_y (at least one non-zero); native wheel input requires integer-valued deltas. "
                "Negative delta_y scrolls down toward lower items, positive scrolls up; positive delta_x scrolls left."
            )
        },
    )

    delta_x: float = Field(default=0.0, allow_inf_nan=False, description="Horizontal CGEvent wheel scroll delta. Rejects booleans and NaN/Inf.")
    delta_y: float = Field(default=0.0, allow_inf_nan=False, description="Vertical CGEvent wheel scroll delta. Negative values scroll content down; positive values scroll content up.")
    modifiers: list[str] | None = Field(
        default=None,
        description="Optional keyboard modifiers held while scrolling: COMMAND, CONTROL, OPTION or ALT, SHIFT, CAPS_LOCK, FUNCTION.",
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_bool_deltas(cls, value: Any) -> Any:
        if isinstance(value, dict):
            for field_name in ("delta_x", "delta_y"):
                raw = value.get(field_name)
                if raw is not None and (isinstance(raw, bool) or not isinstance(raw, (int, float))):
                    raise ValueError(f"{field_name} must be a finite int or float")
        return value

    @model_validator(mode="after")
    def _require_nonzero_scroll_delta(self) -> "MacOSScrollOnParams":
        if self.delta_x != 0.0 or self.delta_y != 0.0:
            return self
        raise ValueError("requires non-zero delta_x or delta_y")


class MacOSTypeTextParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": (
                "Type text into macOS. Without a target, locator, or point, send text directly to the current focus without clicking. "
                "Dispatch alone does not verify a value, document commit, or save. Read back the intended state after any required commit."
            )
        },
    )

    text: str = Field(description="Literal text to type, or a runtime secret name when textType is runtimeSecret.")
    # Name mirrors the authored text-entry payload contract.
    textType: TextSourceType = Field(default="literal", description=TEXT_TYPE_DESCRIPTION)  # noqa: N815
    target: str | None = Field(default=None, description="Optional macOS semantic target to focus before typing.")
    locator: MacOSLocator | None = Field(default=None, description="Optional structured macOS locator to focus before typing.")
    point: MacOSPoint | None = Field(default=None, description="Optional macOS screen point to focus before typing.")
    clear: bool | None = Field(default=None, description="When true, clear existing target text before typing.")

    @model_validator(mode="after")
    def _require_text(self) -> "MacOSTypeTextParams":
        if isinstance(self.text, str):
            return self
        raise ValueError("requires text")


class MacOSPressKeyParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Press one character or named key in macOS, optionally with modifiers."})

    key: str = Field(
        description=(
            "Character or named key to press. Named keys include Enter, Return, Escape/Esc, Tab, Space, Backspace, Delete, ForwardDelete/Del, "
            "ArrowUp/Up, ArrowDown/Down, ArrowLeft/Left, ArrowRight/Right, Home, End, PageUp/PgUp, PageDown/PgDn, CapsLock, Insert/Help, Clear, and F1-F19."
        )
    )
    modifiers: list[str] | None = Field(
        default=None,
        description="Modifiers applied only to this key. Supported values: COMMAND, CONTROL, OPTION or ALT, SHIFT, CAPS_LOCK, and FUNCTION.",
    )

    @model_validator(mode="after")
    def _require_key(self) -> "MacOSPressKeyParams":
        if self.key.strip():
            return self
        raise ValueError("requires non-empty key")


class MacOSDragEndpoint(_MacOSPointerTargetParams):
    @model_validator(mode="after")
    def _require_exclusive_drag_endpoint(self) -> "MacOSDragEndpoint":
        locator_point = self.locator is not None and self.locator.point is not None
        if self._element_mode() and (self.point is not None or locator_point):
            raise ValueError("use an element target or a coordinate point, not both")
        if self.point is not None and locator_point:
            raise ValueError("provide only one coordinate point")
        return self


class MacOSOffset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: int = Field(default=0, strict=True, description="Horizontal displacement in logical screen points.")
    y: int = Field(default=0, strict=True, description="Vertical displacement in logical screen points.")

    @model_validator(mode="after")
    def _require_nonzero_offset(self) -> "MacOSOffset":
        if self.x == 0 and self.y == 0:
            raise ValueError("requires a non-zero offset")
        return self


class MacOSDragDestination(MacOSDragEndpoint):
    offset: MacOSOffset | None = Field(
        default=None, description="Relative displacement from the resolved source. Use when no destination element is suitable; do not combine with target, locator, point, or anchor."
    )

    def _has_target_value(self) -> bool:
        return self.offset is not None or super()._has_target_value()

    @model_validator(mode="after")
    def _require_exclusive_offset(self) -> "MacOSDragDestination":
        if self.offset is not None and any(value is not None for value in (self.target, self.locator, self.point, self.anchor)):
            raise ValueError("offset cannot be combined with target, locator, point, or anchor")
        return self


class MacOSDragToParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Drag between macOS endpoints. Prefer structured locators, adding anchors for positions inside elements, or a source-relative destination offset. Absolute points prevent automatic Case recording."
        },
    )

    source: MacOSDragEndpoint = Field(description="Drag source element (with optional anchor) or explicit point.")
    destination: MacOSDragDestination = Field(description="Drag destination element (with optional anchor), source-relative offset, or explicit point.")
    duration_ms: int | None = Field(default=None, ge=1, description="Optional drag duration in milliseconds.")


class MacOSTakeScreenshotParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Capture a macOS screenshot for evidence or debugging."})

    full_screen: bool | None = Field(default=None, description="When true, request a full-screen screenshot where supported.")


class MacOSUiSnapshotParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Read the current macOS accessibility tree snapshot."})

    max_depth: int | None = Field(default=None, ge=1, description="Optional maximum tree depth to include.")
    include_attributes: bool | None = Field(default=None, description="When true, include additional Appium element attributes where supported.")


class MacOSAssertVisibleParams(_MacOSTargetParams):
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")


class MacOSAssertElementsOrderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Assert that macOS elements appear in the requested vertical or horizontal order."})

    elements: list[_MacOSElementRef] = Field(min_length=2, description="Ordered macOS element references to compare.")
    direction: MacOSOrderDirection = Field(default="vertical", description="Axis used to compare element centers.")
    expected_order: list[int] | None = Field(default=None, description="Optional zero-based expected order. Omit to use the authored element order.")
    tolerance: float | None = Field(default=None, ge=0, description="Optional pixel tolerance for order comparison.")
    require_all: bool = Field(default=True, description="When true, missing elements fail the assertion.")

    @model_validator(mode="after")
    def _validate_expected_order(self) -> "MacOSAssertElementsOrderParams":
        if self.expected_order is None:
            return self
        expected = self.expected_order
        if len(expected) != len(self.elements):
            raise ValueError("expected_order length must match elements length")
        if sorted(expected) != list(range(len(self.elements))):
            raise ValueError("expected_order must contain each zero-based element index exactly once")
        return self


class MacOSInspectElementParams(_MacOSStructuralTargetParams):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": (
                "Inspect one uniquely resolved macOS target or non-empty element locator. "
                "Returns unclipped values and explicit observation states; SecureTextField text and value are withheld before reading."
            )
        },
    )

    attributes: tuple[MacOSInspectAttribute, ...] = Field(
        default=("label", "value", "title", "text"),
        min_length=1,
        max_length=14,
        description="Non-empty, duplicate-free Mac2 attribute selection. SecureTextField text/value are withheld via type pre-check.",
    )

    @model_validator(mode="after")
    def _require_unique_attributes(self) -> "MacOSInspectElementParams":
        if len(set(self.attributes)) != len(self.attributes):
            raise ValueError("attributes must not contain duplicates")
        return self


class MacOSInspectWithAIParams(_VisualInspectWithAIParams):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True,
        json_schema_extra={"description": "Read pixel-only content with extract, or locate on SDK-supported display topology. No UI actions or assertion verdicts."},
    )

    prompt: str = Field(
        min_length=1,
        max_length=4096,
        description="Read or locate pixel-only content in the current macOS frame without acting.",
    )


class MacOSAssertNotVisibleParams(_MacOSStructuralTargetParams):
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")


class MacOSTextAssertion(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "macOS text assertion on the located element. Provide exactly one of contains or equals."},
    )

    contains: str | None = Field(default=None, description="Expected substring in the selected macOS text attribute.")
    equals: str | None = Field(default=None, description="Expected exact string in the selected macOS text attribute.")
    attribute: Literal["auto", "value", "label", "title", "text", "placeholder_value"] = Field(
        default="auto",
        description="Attribute to evaluate: 'auto' selects the first available value in (value, label, title, text) after SecureTextField check.",
    )

    @model_validator(mode="after")
    def _require_single_text_predicate(self) -> "MacOSTextAssertion":
        has_contains = isinstance(self.contains, str)
        has_equals = isinstance(self.equals, str)
        if has_contains != has_equals:
            return self
        raise ValueError("requires exactly one of contains or equals")


class MacOSElementState(MacOSLocatorFields):
    enabled: bool | None = Field(default=None, description="Expected enabled state.")
    focused: bool | None = Field(default=None, description="Expected focused state.")
    selected: bool | None = Field(default=None, description="Expected selected state.")
    hittable: bool | None = Field(default=None, description="Expected hittable state.")
    displayed: bool | None = Field(default=None, description="Expected displayed state.")


def _macos_assertion_element_schema(schema: dict[str, Any]) -> None:
    properties = MacOSElementState.model_json_schema()["properties"]
    alternatives = []
    for name in MacOSLocatorFields.model_fields:
        variant_properties = deepcopy(properties)
        variant_properties[name] = {"type": "string", "pattern": r"\S"}
        alternatives.append({"type": "object", "properties": variant_properties, "required": [name], "additionalProperties": False})
    schema["anyOf"] = alternatives


class MacOSAssertStateParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Assert existence, text, or boolean state on one uniquely located macOS element. Required element must contain a non-empty locator. Optional text predicates take precedence over state predicates."
        },
    )

    element: MacOSElementState = Field(
        description="Required macOS element with a non-empty locator and optional expected boolean state values.",
        json_schema_extra=_macos_assertion_element_schema,
    )
    text: MacOSTextAssertion | None = Field(default=None, description="Text predicate applied only to the located element; takes precedence over boolean state predicates.")
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")

    @model_validator(mode="after")
    def _require_element_locator(self) -> "MacOSAssertStateParams":
        if self.element.has_element_value():
            return self
        raise ValueError("requires element with a non-empty supported macOS locator")


class MacOSVisualExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    kind: Literal["visual_property", "exact_color", "display_identity"] = "visual_property"
    property: str = Field(min_length=1)
    value: str | bool | int | float | None
    target: str | None = None
    locator: MacOSLocator | None = None


class MacOSAssertWithAIParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Evaluate only an image-space macOS visual assertion. Required assertion and surface; omit region and supply full_screen_reason for recordable Cases, or pass an image_rect region (pixel regions prevent automatic Case recording). Never locate/drive UI or replace exact accessibility facts."
        },
    )

    assertion: str = Field(description="Pure visual appearance/image/Canvas expectation, not instructions or a UI action.")
    surface: Literal["custom_canvas", "image_content", "map_view", "appearance"]
    region: VisualRegion | None = None
    expect: MacOSVisualExpectation | None = None
    full_screen_reason: str | None = None
    optional: bool | None = None

    @model_validator(mode="after")
    def _require_prompt(self) -> "MacOSAssertWithAIParams":
        if not self.assertion.strip() or len(self.assertion.encode("utf-8")) > 4096:
            raise ValueError("requires a nonblank assertion of at most 4 KiB")
        if self.region is None and not (self.full_screen_reason and self.full_screen_reason.strip()):
            raise ValueError("full-image assertions require full_screen_reason")
        return self


@dataclass(frozen=True)
class MacOSActionDefinition:
    fsq_action_name: str
    driver_method: str
    params_model: type[BaseModel]
    step_kind: ExecutableStepKind
    owner: Literal["driver", "platform", "harness"] = "driver"


MACOS_ACTION_DEFINITIONS: tuple[MacOSActionDefinition, ...] = (
    MacOSActionDefinition("launchApp", "launch_app", MacOSLaunchAppParams, "setup"),
    MacOSActionDefinition("killApp", "kill_app", MacOSKillAppParams, "teardown"),
    MacOSActionDefinition("clickOn", "click_on", MacOSClickOnParams, "action"),
    MacOSActionDefinition("doubleClickOn", "double_click_on", MacOSDoubleClickOnParams, "action"),
    MacOSActionDefinition("rightClickOn", "right_click_on", MacOSRightClickOnParams, "action"),
    MacOSActionDefinition("typeText", "type_text", MacOSTypeTextParams, "action"),
    MacOSActionDefinition("pressKey", "press_key", MacOSPressKeyParams, "action"),
    MacOSActionDefinition("hoverOn", "hover_on", MacOSHoverOnParams, "action"),
    MacOSActionDefinition("scrollOn", "scroll_on", MacOSScrollOnParams, "action"),
    MacOSActionDefinition("dragTo", "drag_to", MacOSDragToParams, "action"),
    MacOSActionDefinition("takeScreenshot", "take_screenshot", MacOSTakeScreenshotParams, "observation"),
    MacOSActionDefinition("uiSnapshot", "ui_snapshot", MacOSUiSnapshotParams, "observation"),
    MacOSActionDefinition("inspectElement", "inspect_element", MacOSInspectElementParams, "observation"),
    MacOSActionDefinition("inspectWithAI", "inspect_with_ai", MacOSInspectWithAIParams, "observation"),
    MacOSActionDefinition("sampleColor", "sample_color", SampleColorParams, "observation"),
    MacOSActionDefinition("assertVisible", "assert_visible", MacOSAssertVisibleParams, "assertion"),
    MacOSActionDefinition("assertNotVisible", "assert_not_visible", MacOSAssertNotVisibleParams, "assertion"),
    MacOSActionDefinition("assert", "assert_state", MacOSAssertStateParams, "assertion"),
    MacOSActionDefinition("assertElementsOrder", "assert_elements_order", MacOSAssertElementsOrderParams, "assertion"),
    MacOSActionDefinition("assertWithAI", "assert_with_ai", MacOSAssertWithAIParams, "assertion"),
)
MACOS_ACTION_DEFINITIONS_BY_NAME: dict[str, MacOSActionDefinition] = {definition.fsq_action_name: definition for definition in MACOS_ACTION_DEFINITIONS}


class IOSPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "iOS logical screen point in XCUITest coordinates."})

    x: int = Field(description="Horizontal iOS screen coordinate in logical points.")
    y: int = Field(description="Vertical iOS screen coordinate in logical points.")


class IOSScreenSize(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "iOS logical screen size used as a coordinate reference."})

    width: int = Field(ge=1, description="Reference screen width in logical points.")
    height: int = Field(ge=1, description="Reference screen height in logical points.")


class IOSLocator(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "Structured iOS XCUITest locator. All populated fields constrain one unique element (AND). Use complete literal values, not clipped display text."},
    )

    accessibility_id: str | None = Field(default=None, description="Exact XCUITest accessibility id (name) to match.")
    id: str | None = Field(default=None, description="Exact XCUITest element identifier (name) to match.")
    name: str | None = Field(default=None, description="Exact XCUITest name attribute to match.")
    label: str | None = Field(default=None, description="Exact XCUITest accessibility label to match.")
    value: str | None = Field(default=None, description="Exact XCUITest value attribute to match.")
    element_type: str | None = Field(default=None, description="Exact XCUIElementType* class name to match.")
    predicate: str | None = Field(default=None, description="XCUITest -ios predicate string constraint.")
    class_chain: str | None = Field(default=None, description="XCUITest -ios class chain query.")
    xpath: str | None = Field(default=None, description="XPath expression for XCUITest lookup.")

    def has_value(self) -> bool:
        return any(isinstance(value, str) and value.strip() for value in self.model_dump().values())


class _IOSTargetParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": IOS_TARGET_SCHEMA_DESCRIPTION})

    target: str | None = Field(
        default=None,
        description="Exact trimmed iOS label, with exact name/value fallback only when no label matches. A non-empty structured locator takes precedence.",
    )
    locator: IOSLocator | None = Field(default=None, description="Optional structured iOS XCUITest locator. Provide at least one populated locator field.")

    @model_validator(mode="after")
    def _require_target(self) -> "_IOSTargetParams":
        if self._has_target_value():
            return self
        raise ValueError("requires target or non-empty locator")

    def _has_target_value(self) -> bool:
        if isinstance(self.target, str) and self.target.strip():
            return True
        return self.locator is not None and self.locator.has_value()


class _IOSTouchTargetParams(_IOSTargetParams):
    anchor: RelativeAnchor | None = Field(
        default=None, description="Normalized point (x, y in 0.0..1.0) inside the resolved iOS element. Prefer a locator alone unless a specific position inside it is needed."
    )


class IOSLaunchAppParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "Launch or activate an iOS application. Reuses an active XCUITest session unless new_session or arguments require session recreation."},
    )

    bundle_id: str | None = Field(default=None, description="Optional iOS CFBundleIdentifier. Omit to use the configured bundle id.")
    app_path: str | None = Field(default=None, description="Optional local .app or .ipa path for session creation or installation.")
    arguments: list[str] | None = Field(default=None, description="Optional launch arguments.")
    new_session: bool = Field(
        default=False,
        description="When true, recreate the XCUITest session cleanly; when false, activate or launch in the active session where possible.",
    )


class IOSStopAppParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Terminate the configured or supplied iOS application bundle id."})

    bundle_id: str | None = Field(default=None, description="Optional iOS CFBundleIdentifier to terminate. Omit to use the configured bundle id.")


class IOSTapOnParams(_IOSTouchTargetParams):
    pass


class IOSTapAtParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Tap iOS logical screen coordinates. Prefer tap_on with a structured locator when an accessibility node exists; absolute point coordinates prevent automatic Case recording."
        },
    )

    point: IOSPoint = Field(description="iOS logical screen point to tap. Absolute coordinates prevent automatic Case recording.")
    reference_screen_size: SkipJsonSchema[IOSScreenSize | None] = Field(default=None, description="Original logical screen size for proportional replay of manually authored coordinate Cases.")

    def replay_params(self, context: object) -> dict[str, object]:
        return _android_coordinate_replay(self.model_dump(mode="json", exclude_none=True), context)


class IOSLongPressOnParams(_IOSTouchTargetParams):
    duration_ms: int = Field(default=800, strict=True, ge=100, le=60000, description="Long-press hold duration in milliseconds.")


class IOSDoubleTapOnParams(_IOSTouchTargetParams):
    pass


class IOSSwipeParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": (
                "Provide exactly one swipe mode: full-screen direction, target/non-empty locator plus direction, or both start and end logical points. "
                "Prefer directional or element-relative swipes; explicit start/end absolute coordinates prevent automatic Case recording. "
                "Only element mode accepts percent; replay references are internal point-mode parameters."
            )
        },
    )

    direction: IOSSwipeDirection | None = Field(
        default=None, description="Full-screen swipe direction, or element-relative direction when target/locator is supplied. Preferred for automatic Case recording."
    )
    target: str | None = Field(default=None, description="iOS semantic target for an element-relative swipe. Requires direction.")
    locator: IOSLocator | None = Field(default=None, description="Non-empty iOS locator for an element-relative swipe. Requires direction.")
    start: IOSPoint | None = Field(
        default=None, description="Start logical point for a coordinate swipe. Requires end; cannot mix with direction or target/locator. Absolute coordinates prevent automatic Case recording."
    )
    end: IOSPoint | None = Field(default=None, description="End logical point for a coordinate swipe. Requires start. Absolute coordinates prevent automatic Case recording.")
    percent: float | None = Field(
        default=None,
        strict=True,
        gt=0,
        le=1,
        allow_inf_nan=False,
        description="Element-only finite fraction of the usable bounds axis, greater than zero and at most one. Omitted/null means 1.0; other modes require null/omission.",
    )
    reference_screen_size: SkipJsonSchema[IOSScreenSize | None] = Field(default=None, description="Original logical screen size for proportional replay of recorded swipe coordinates.")
    duration: int | None = Field(default=None, strict=True, ge=1, le=60000, description="Optional swipe duration in milliseconds, from 1 through 60000.")

    def replay_params(self, context: object) -> dict[str, object]:
        params = self.model_dump(mode="json", exclude_none=True)
        return _android_coordinate_replay(params, context) if self.start is not None and self.end is not None else params

    @model_validator(mode="after")
    def _require_direction_or_points(self) -> "IOSSwipeParams":
        has_target = self.target is not None or self.locator is not None
        has_points = self.start is not None or self.end is not None
        if has_points:
            if self.start is None or self.end is None or self.direction is not None or has_target or self.percent is not None:
                raise ValueError("point swipe requires both start and end without direction, target, locator, or percent")
            return self
        if self.reference_screen_size is not None:
            raise ValueError("reference_screen_size is only valid for point-based Strict/Replay")
        if self.direction is None:
            raise ValueError("requires a direction or both start and end points")
        if has_target:
            if not ((isinstance(self.target, str) and self.target.strip()) or (self.locator is not None and self.locator.has_value())):
                raise ValueError("element swipe requires target or non-empty locator")
        elif self.percent is not None:
            raise ValueError("percent is only valid for element swipes")
        return self


class IOSScrollToParams(_IOSTargetParams):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "Scroll one uniquely resolved iOS scrollable container or element in direction by a bounded distance fraction."},
    )

    direction: IOSSwipeDirection = Field(description="Scroll direction on the resolved iOS element (`up`, `down`, `left`, `right`).")
    distance: float = Field(default=1.0, strict=True, gt=0, le=1, allow_inf_nan=False, description="Bounded scroll distance ratio in (0, 1].")


class IOSInputTextParams(_IOSTargetParams):
    text: str = Field(description="Literal text to enter, or a runtime secret name when textType is runtimeSecret.")
    clear: bool = Field(default=False, description="When true, clear existing text on the resolved field before entering text.")
    # Name mirrors the authored text-entry payload contract.
    textType: TextSourceType = Field(default="literal", description=TEXT_TYPE_DESCRIPTION)  # noqa: N815


class IOSClearTextParams(_IOSTargetParams):
    pass


class IOSPressKeyParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Press one iOS physical/system button (`home`, `volume_up`, `volume_down`) or active-responder keyboard key (`enter`/`return`, `backspace`/`delete`, `tab`, `space`, or a single character)."
        },
    )

    key: str = Field(description="iOS button or key name: home, volume_up, volume_down, enter, return, backspace, delete, tab, space, or a single printable character.")

    @model_validator(mode="after")
    def _require_key(self) -> "IOSPressKeyParams":
        if self.key.strip():
            return self
        raise ValueError("requires non-empty key")


class IOSHideKeyboardParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Dismiss the software keyboard if visible. No parameters are accepted."})


class IOSHandleAlertParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Accept or dismiss an active native iOS system/application alert."})

    action: Literal["accept", "dismiss"] = Field(description="Alert disposition (`accept` or `dismiss`).")
    button_label: str | None = Field(default=None, description="Optional exact alert button label to activate.")

    @model_validator(mode="after")
    def _validate_button_label(self) -> "IOSHandleAlertParams":
        if self.button_label is not None and not self.button_label.strip():
            raise ValueError("button_label must be non-empty when supplied")
        return self


class IOSTakeScreenshotParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Capture an iOS PNG screenshot for evidence or debugging. No parameters are accepted."})


class IOSUiSnapshotParams(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "Read the current compact iOS XCUITest UI hierarchy and device clock context."})

    max_depth: int | None = Field(default=None, ge=1, description="Optional maximum tree depth to include.")
    include_offscreen: bool = Field(
        default=False,
        description="Include off-screen elements (visible=false) in the compact snapshot. Default false prunes off-screen-only branches and reports offscreen_nodes_omitted.",
    )


class IOSInspectElementParams(_IOSTargetParams):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Inspect one uniquely resolved iOS target or non-empty locator. Returns complete unclipped safe attributes; value is withheld on XCUIElementTypeSecureTextField."
        },
    )

    attributes: list[Literal["type", "name", "label", "value", "enabled", "displayed", "selected", "accessible", "focused", "bounds"]] = Field(
        default_factory=lambda: ["label", "name", "value"],
        min_length=1,
        description="Non-empty, duplicate-free safe attribute selection.",
    )

    @model_validator(mode="after")
    def _require_unique_attributes(self) -> "IOSInspectElementParams":
        if len(set(self.attributes)) != len(self.attributes):
            raise ValueError("attributes must not contain duplicates")
        return self


class IOSInspectWithAIParams(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    prompt: str = Field(min_length=1, max_length=4096, description="Read or locate visual content in the current iOS image without performing an action.")
    mode: Literal["extract", "locate"] = "extract"
    region: VisualRect | None = Field(default=None, description="Optional half-open region in full-image pixel coordinates.")
    max_candidates: int = Field(default=5, ge=1, le=20)

    @model_validator(mode="after")
    def _validate_inspection(self) -> "IOSInspectWithAIParams":
        if "\x00" in self.prompt or len(self.prompt.encode("utf-8")) > 4096:
            raise ValueError("requires a nonblank UTF-8 prompt of at most 4096 bytes without NUL")
        region = self.region
        if region is not None and not (0 <= region.left < region.right and 0 <= region.top < region.bottom):
            raise ValueError("requires a nonempty nonnegative image region")
        return self


class IOSVisualExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    kind: Literal["visual_property", "exact_color", "display_identity"] = "visual_property"
    property: str = Field(min_length=1)
    value: str | bool | int | float | None
    target: str | None = None
    locator: IOSLocator | None = None


class IOSTextAssertion(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"description": "iOS text assertion. Provide contains or equals."})

    contains: str | None = Field(default=None, description="Expected substring in visible iOS label/value/name text.")
    equals: str | None = Field(default=None, description="Expected exact visible iOS label/value/name text.")

    @model_validator(mode="after")
    def _require_text_assertion(self) -> "IOSTextAssertion":
        if isinstance(self.contains, str) or isinstance(self.equals, str):
            return self
        raise ValueError("requires contains or equals")


class IOSElementState(IOSLocator):
    enabled: bool | None = Field(default=None, description="Expected enabled state.")
    selected: bool | None = Field(default=None, description="Expected selected state.")
    focused: bool | None = Field(default=None, description="Expected focused state.")
    accessible: bool | None = Field(default=None, description="Expected accessible state.")


def _ios_assertion_element_schema(schema: dict[str, Any]) -> None:
    properties = IOSElementState.model_json_schema()["properties"]
    alternatives = []
    for name in IOSLocator.model_fields:
        variant_properties = deepcopy(properties)
        variant_properties[name] = {"type": "string", "pattern": r"\S"}
        alternatives.append({"type": "object", "properties": variant_properties, "required": [name], "additionalProperties": False})
    schema["anyOf"] = alternatives


class IOSAssertStateParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Assert existence, text, or state on one uniquely located iOS element. Required element must contain a non-empty locator. Optional text predicates take precedence over state predicates."
        },
    )

    element: IOSElementState = Field(
        description="Required iOS element with a non-empty locator and optional expected state values.",
        json_schema_extra=_ios_assertion_element_schema,
    )
    text: IOSTextAssertion | None = Field(default=None, description="Text predicates applied only to the located element; take precedence over state predicates.")
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")

    @model_validator(mode="after")
    def _require_assertion(self) -> "IOSAssertStateParams":
        if self.element.has_value():
            return self
        raise ValueError("requires element with a non-empty supported locator")


class IOSAssertVisibleParams(_IOSTargetParams):
    optional: bool | None = Field(default=None, description="When true, treat a missing target as an optional assertion outcome.")


class IOSAssertNotVisibleParams(_IOSTargetParams):
    optional: bool | None = Field(default=None, description="When true, treat assertion uncertainty as optional.")


class IOSAssertWithAIParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Evaluate only an image-space iOS visual assertion. Required assertion and surface; omit region and supply full_screen_reason for recordable Cases, or pass an image_rect region (pixel regions prevent automatic Case recording). Never locate/drive UI or replace exact accessibility facts."
        },
    )

    assertion: str = Field(description="Pure visual appearance/image/Canvas expectation, not instructions or a UI action.")
    surface: Literal["custom_canvas", "image_content", "map_view", "appearance"]
    region: VisualRegion | None = None
    expect: IOSVisualExpectation | None = None
    full_screen_reason: str | None = None
    optional: bool | None = None

    @model_validator(mode="after")
    def _require_prompt(self) -> "IOSAssertWithAIParams":
        if not self.assertion.strip() or len(self.assertion.encode("utf-8")) > 4096:
            raise ValueError("requires a nonblank assertion of at most 4 KiB")
        if self.region is None and not (self.full_screen_reason and self.full_screen_reason.strip()):
            raise ValueError("full-image assertions require full_screen_reason")
        return self


@dataclass(frozen=True)
class IOSActionDefinition:
    fsq_action_name: str
    driver_method: str
    params_model: type[BaseModel]
    step_kind: ExecutableStepKind
    owner: Literal["driver", "platform", "harness"] = "driver"


IOS_ACTION_DEFINITIONS: tuple[IOSActionDefinition, ...] = (
    IOSActionDefinition("launchApp", "launch_app", IOSLaunchAppParams, "setup"),
    IOSActionDefinition("stopApp", "stop_app", IOSStopAppParams, "teardown"),
    IOSActionDefinition("tapOn", "tap_on", IOSTapOnParams, "action"),
    IOSActionDefinition("tapAt", "tap_at", IOSTapAtParams, "action"),
    IOSActionDefinition("longPressOn", "long_press_on", IOSLongPressOnParams, "action"),
    IOSActionDefinition("doubleTapOn", "double_tap_on", IOSDoubleTapOnParams, "action"),
    IOSActionDefinition("swipe", "swipe", IOSSwipeParams, "action"),
    IOSActionDefinition("scrollTo", "scroll_to", IOSScrollToParams, "action"),
    IOSActionDefinition("inputText", "input_text", IOSInputTextParams, "action"),
    IOSActionDefinition("clearText", "clear_text", IOSClearTextParams, "action"),
    IOSActionDefinition("pressKey", "press_key", IOSPressKeyParams, "action"),
    IOSActionDefinition("hideKeyboard", "hide_keyboard", IOSHideKeyboardParams, "action"),
    IOSActionDefinition("handleAlert", "handle_alert", IOSHandleAlertParams, "action"),
    IOSActionDefinition("takeScreenshot", "take_screenshot", IOSTakeScreenshotParams, "observation"),
    IOSActionDefinition("uiSnapshot", "ui_snapshot", IOSUiSnapshotParams, "observation"),
    IOSActionDefinition("inspectElement", "inspect_element", IOSInspectElementParams, "observation"),
    IOSActionDefinition("inspectWithAI", "inspect_with_ai", IOSInspectWithAIParams, "observation"),
    IOSActionDefinition("sampleColor", "sample_color", SampleColorParams, "observation"),
    IOSActionDefinition("assertState", "assert_state", IOSAssertStateParams, "assertion"),
    IOSActionDefinition("assertVisible", "assert_visible", IOSAssertVisibleParams, "assertion"),
    IOSActionDefinition("assertNotVisible", "assert_not_visible", IOSAssertNotVisibleParams, "assertion"),
    IOSActionDefinition("assertWithAI", "assert_with_ai", IOSAssertWithAIParams, "assertion"),
)
IOS_ACTION_DEFINITIONS_BY_NAME: dict[str, IOSActionDefinition] = {definition.fsq_action_name: definition for definition in IOS_ACTION_DEFINITIONS}


class StepCallInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    phase: StepPhase
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_ms: int = Field(default=0, ge=0)
    status: RunnerStatus
    return_value: Any = None
    exception_type: str | None = None
    exception_message: str | None = None
    failure_category: FailureCategory | None = None


class EvidenceArtifactRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_id: str
    kind: EvidenceArtifactKind
    path: Path | None = None
    mime_type: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    sha256: str | None = None
    availability: Literal["available", "missing", "failed", "unavailable", "omitted", "not_applicable", "truncated", "unknown"] = "available"
    unavailable_reason: str | None = None
    capture_occurrence: int | None = Field(default=None, ge=1)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    step_id: str | None = None
    step_execution_id: str | None = None
    phase: StepPhase | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_serializer("path", when_used="json")
    def serialize_path(self, value: Path | None) -> str | None:
        return value.as_posix() if value is not None else None


class StepPhaseReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str
    phase: StepPhase
    status: RunnerStatus
    duration_ms: int | None = Field(default=None, ge=0)
    started_at: datetime | None = None
    ended_at: datetime | None = None
    unavailable_reason: str | None = "unmeasured"
    failure_category: FailureCategory | None = None
    error_message: str | None = None
    artifact_refs: list[EvidenceArtifactRef] = Field(default_factory=list)
    harness_call_refs: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RunnerStepResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str
    source_step_id: str | None = None
    step_execution_id: str | None = None
    invocation_path: tuple[str, ...] = ()
    source_ref: SourceRef | None = None
    status: RunnerStatus
    action_status: RunnerStatus | None = None
    action_name: str | None = None
    kind: ExecutableStepKind | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    unavailable_reason: str | None = "unmeasured"
    phase_reports: list[StepPhaseReport] = Field(default_factory=list)
    attempt_index: int = Field(default=1, ge=1)
    max_attempts: int = Field(default=1, ge=1)
    failure_category: FailureCategory | None = None
    error_message: str | None = None
    evidence_errors: list[dict[str, Any]] = Field(default_factory=list)
    skip_reason: str | None = None
    blocked_by_step: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RunnerEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str | None = None
    sequence: int | None = Field(default=None, ge=1)
    event_type: RunnerEventType
    run_id: str
    step_id: str | None = None
    source_step_id: str | None = None
    step_execution_id: str | None = None
    invocation_path: tuple[str, ...] = ()
    attempt_index: int = Field(default=1, ge=1)
    phase: StepPhase | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    payload: dict[str, Any] = Field(default_factory=dict)


class EvidenceBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bundle_id: str
    run_id: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    schema_version: Literal["1.0", "fsq.evidence/v2"] = "fsq.evidence/v2"
    checkpoint_sequence: int = Field(default=0, ge=0)
    completeness: Literal["complete", "partial", "unavailable", "not_applicable"] = "partial"
    warnings: list[str] = Field(default_factory=list)
    manifest_path: Path | None = None
    events: list[RunnerEvent] = Field(default_factory=list)
    steps: list[RunnerStepResult] = Field(default_factory=list)
    planned_steps: list[ExecutableStep] = Field(default_factory=list)
    artifacts: list[EvidenceArtifactRef] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvidenceManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bundle: EvidenceBundle


class EvidenceJournalRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["fsq.evidence-event/v1"] = "fsq.evidence-event/v1"
    sequence: int = Field(ge=1)
    event_id: str
    run_id: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    event: RunnerEvent | None = None
    step_result: RunnerStepResult | None = None
    planned_step: ExecutableStep | None = None

    @model_validator(mode="after")
    def validate_fact(self) -> "EvidenceJournalRecord":
        if sum(item is not None for item in (self.event, self.step_result, self.planned_step)) != 1:
            raise ValueError("Evidence journal record requires exactly one fact.")
        if self.event is not None and self.event.run_id != self.run_id:
            raise ValueError("Evidence journal Run identity mismatch.")
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() != UTC.utcoffset(self.timestamp):
            raise ValueError("Evidence journal timestamps must be UTC.")
        return self
