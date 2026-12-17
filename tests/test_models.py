# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from fsq_agent import models
from fsq_agent.agent_engine._schema import ensure_strict_json_schema
from fsq_agent.models import (
    AgentFinalOutput,
    AgentRuntimeSettings,
    AgentTaskInput,
    AndroidHarnessSettings,
    AndroidSwipeParams,
    ExecutionStep,
    GoalPrePlan,
    HarnessSettings,
    LocalToolOutputSettings,
    MacOSClickOnParams,
    MacOSKillAppParams,
    MacOSLaunchAppParams,
    MacOSPressKeyParams,
    PageKnowledgeIndex,
    PageKnowledgePage,
    SkillConfig,
    Task,
    WaitMsParams,
    WebWaitForParams,
    WindowsClickOnParams,
    WindowsLocator,
)


def test_task_defaults() -> None:
    task = Task(description="Do a thing")

    assert task.id == "task"
    assert task.name == "Task"
    assert task.acceptance_criteria == []
    assert task.planning_reference_kind is None
    assert task.planning_reference_text is None
    assert task.key_actions == []
    assert task.verification_goal is None
    assert task.timeout_seconds == 300
    assert task.max_retries == 3
    assert task.knowledge_refs == []


def test_execution_step_requires_positive_id() -> None:
    step = ExecutionStep(
        step_id=1,
        action="write",
        tool="file.write",
        tool_input={"path": "out.txt", "content": "ok"},
        expected_outcome="file written",
    )

    assert step.step_id == 1


def test_agent_final_output_defaults_schema_version() -> None:
    output = AgentFinalOutput(status="success", summary="Done")

    assert output.schema_version == "task_run_v1"
    assert output.pre_plan == []


def test_agent_task_input_wraps_task_contract() -> None:
    task = Task(
        id="task-1",
        description="Do a thing",
        key_actions=["Key action 1: tap button"],
        verification_goal="Verify that doing the thing is complete.",
    )
    task_input = AgentTaskInput(
        task=task,
        acceptance_criteria=task.acceptance_criteria,
        key_actions=task.key_actions,
        verification_goal=task.verification_goal,
        acceptance_policy="Use provided criteria.",
    )

    assert task_input.schema_version == "task_input_v1"
    assert task_input.output_contract == "task_run_v1"
    assert task_input.task.id == "task-1"
    assert task_input.key_actions == ["Key action 1: tap button"]
    assert task_input.verification_goal == "Verify that doing the thing is complete."


def test_agent_runtime_settings_defaults_to_safe_offline_mode() -> None:
    settings = AgentRuntimeSettings()

    assert settings.provider is None
    assert settings.model == ""
    assert settings.base_url == ""
    assert settings.api_key == ""
    assert settings.tracing_enabled is True
    assert settings.verification_enabled is True
    assert not hasattr(settings.prompt, "custom_instructions")
    assert not hasattr(settings.prompt, "custom_instructions_path")
    assert settings.prompt.agent_template_path is None
    assert settings.prompt.task_template_path is None
    assert settings.prompt.variables == {}
    assert settings.local_tool_output.always_write_artifact is True
    assert settings.local_tool_output.recent_inline_output_count == 30
    assert settings.local_tool_output.full_output_max_chars == 60000
    assert settings.local_tool_output.total_inline_output_max_chars == 180000


def test_harness_settings_default_to_android_appium_connect_agent() -> None:
    settings = HarnessSettings()

    assert settings.platform == "android"
    assert settings.android.backend == "appium_connect_agent"
    assert settings.android.app_id is None
    assert settings.android.serial is None


def test_skill_config_defaults_to_markdown() -> None:
    skill = SkillConfig(name="browser-testing", path="browser-testing.md")

    assert skill.kind == "markdown"
    assert skill.required is False


def test_models_public_surface_does_not_export_removed_tool_execution_settings() -> None:
    assert "ShellSettings" not in models.__all__
    assert "CLIToolConfig" not in models.__all__
    assert "DeprecatedToolSettings" not in models.__all__
    assert "VerificationCriterion" not in models.__all__
    assert "VerificationMode" not in models.__all__
    assert "VerificationSettings" not in models.__all__
    assert not hasattr(models, "ShellSettings")
    assert not hasattr(models, "CLIToolConfig")
    assert not hasattr(models, "DeprecatedToolSettings")
    assert not hasattr(models, "VerificationCriterion")
    assert not hasattr(models, "VerificationMode")
    assert not hasattr(models, "VerificationSettings")


@pytest.mark.parametrize(
    ("locator", "message"),
    [
        ({"title_re": "["}, "valid Python regular expression"),
        ({"title_re": "a{99999999999}"}, "valid Python regular expression"),
        ({"title_re": ""}, "nonblank"),
        ({"title_re": " \t\n"}, "nonblank"),
        ({"title": " \t", "automation_id": "row"}, "nonblank"),
        ({"title": "Progress", "title_re": "Progress"}, "mutually exclusive"),
        ({"title": "Open", "parent_title_re": "["}, "valid Python regular expression"),
        ({"title": "Open", "parent_title_re": "a{99999999999}"}, "valid Python regular expression"),
        ({"title": "Open", "parent_title_re": ""}, "nonblank"),
        ({"title": "Open", "parent_title_re": " \t\n"}, "nonblank"),
        ({"title": "Open", "parent_title": " \t"}, "nonblank"),
        ({"title": "Open", "parent_title": "History", "parent_title_re": "History"}, "mutually exclusive"),
    ],
)
def test_windows_locator_rejects_invalid_title_criteria(locator, message):
    with pytest.raises(ValidationError, match=message):
        WindowsLocator.model_validate(locator)


def test_windows_title_re_is_a_standalone_locator_and_preserves_pattern() -> None:
    pattern = r" (?P<percent>\d+)% "
    params = WindowsClickOnParams.model_validate({"locator": {"title_re": pattern}})
    assert params.locator is not None
    assert params.locator.has_value()
    assert params.model_dump(mode="json", exclude_none=True) == {"locator": {"title_re": pattern}}


def test_windows_parent_title_re_preserves_pattern_and_requires_target_lookup_field() -> None:
    pattern = r" bing\.com .* 7:33 PM "
    parent_only = WindowsLocator.model_validate({"parent_title_re": pattern})
    assert not parent_only.has_value()
    with pytest.raises(ValidationError, match="requires non-empty locator"):
        WindowsClickOnParams.model_validate({"locator": {"parent_title_re": pattern}})

    params = WindowsClickOnParams.model_validate({"locator": {"control_type": "Button", "parent_title_re": pattern}})
    assert params.locator is not None
    assert params.locator.parent_title_re == pattern
    assert params.model_dump(mode="json", exclude_none=True) == {"locator": {"control_type": "Button", "parent_title_re": pattern}}


@pytest.mark.parametrize(
    "overrides",
    [
        {"elements": [{"locator": {"title": "First"}}]},
        {"elements": [{"locator": {"title": "First"}}, {"locator": {}}]},
        {"elements": [{"locator": {"title": "First"}}, {"point": {"x": 1, "y": 2}}]},
        {"expected_order": [0]},
        {"expected_order": [1, 1]},
        {"expected_order": [0, 2]},
        {"direction": "diagonal"},
        {"tolerance": -1},
        {"tolerance": float("inf")},
    ],
)
def test_windows_elements_order_rejects_invalid_assertions(overrides) -> None:
    params = {"elements": [{"locator": {"title": "First"}}, {"locator": {"title": "Second"}}], **overrides}
    with pytest.raises(ValidationError):
        models.WindowsAssertElementsOrderParams.model_validate(params)


def test_capability_parameter_schemas_include_llm_facing_guidance() -> None:
    wait_schema = WaitMsParams.model_json_schema()
    android_swipe_schema = AndroidSwipeParams.model_json_schema()
    web_wait_schema = WebWaitForParams.model_json_schema()
    windows_click_schema = WindowsClickOnParams.model_json_schema()
    macos_click_schema = MacOSClickOnParams.model_json_schema()
    macos_launch_schema = MacOSLaunchAppParams.model_json_schema()
    macos_kill_schema = MacOSKillAppParams.model_json_schema()
    macos_press_key_schema = MacOSPressKeyParams.model_json_schema()

    assert "Wait without touching platform state" in wait_schema["description"]
    assert "milliseconds" in wait_schema["properties"]["duration_ms"]["description"]

    assert "exactly one" in android_swipe_schema["description"]
    assert "reference_screen_size" not in android_swipe_schema["properties"]

    assert "exactly one locator or url" in web_wait_schema["description"]
    assert "condition timeout" in web_wait_schema["properties"]["timeout_ms"]["description"]

    assert "non-empty locator" in windows_click_schema["description"]
    assert "descriptive" in windows_click_schema["properties"]["target"]["description"]
    assert "Windows control locator" in windows_click_schema["properties"]["locator"]["description"]
    title_re_description = windows_click_schema["$defs"]["WindowsLocator"]["properties"]["title_re"]["description"]
    parent_title_re_description = windows_click_schema["$defs"]["WindowsLocator"]["properties"]["parent_title_re"]["description"]
    assert "minimal invariant identifying features" in title_re_description
    assert "Omit transient suffixes or decorative labels entirely" in title_re_description
    assert "avoid anchoring the end with '$' when trailing text may vary" in title_re_description
    assert "?zx=" in title_re_description
    assert "Mutually exclusive with parent_title" in parent_title_re_description
    assert "re.search" in parent_title_re_description

    windows_assert_state_schema = models.WindowsAssertStateParams.model_json_schema()
    text_props = windows_assert_state_schema["$defs"]["WindowsTextAssertion"]["properties"]
    assert "URL" in text_props["contains"]["description"]
    assert "exact" in text_props["equals"]["description"].lower()
    assert "target, non-empty locator, or point" in macos_click_schema["description"]
    assert "macOS screen point" in macos_click_schema["properties"]["point"]["description"]

    assert MacOSLaunchAppParams().new_session is False
    assert macos_launch_schema["properties"]["new_session"]["default"] is False
    assert "existing Mac2 session" in macos_launch_schema["properties"]["new_session"]["description"]
    assert "session creation" in macos_launch_schema["properties"]["arguments"]["description"]
    assert "configured bundle id" in macos_launch_schema["properties"]["bundle_id"]["description"]
    assert "environment" not in macos_launch_schema["properties"]
    assert "retain" in macos_kill_schema["properties"]["close_session"]["description"]
    assert "Enter" in macos_press_key_schema["properties"]["key"]["description"]
    assert "COMMAND" in macos_press_key_schema["properties"]["modifiers"]["description"]
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        MacOSLaunchAppParams(environment={"APP_MODE": "test"})


def test_coordinate_and_visual_region_schemas_steer_toward_recordable_alternatives() -> None:
    windows_drag_schema = models.WindowsDragToParams.model_json_schema()
    assert "automatic Case recording" in windows_drag_schema["description"]
    assert "destination.offset" in windows_drag_schema["description"]
    dest_schema = windows_drag_schema["$defs"]["WindowsMouseDestination"]
    assert "Prefer locator or relative offset" in dest_schema["description"]
    assert "automatic Case recording" in dest_schema["properties"]["point"]["description"]
    assert "reordering tabs" in dest_schema["properties"]["offset"]["description"]

    macos_drag_schema = models.MacOSDragToParams.model_json_schema()
    assert "automatic Case recording" in macos_drag_schema["description"]

    for swipe_model in (AndroidSwipeParams, models.IOSSwipeParams):
        swipe_schema = swipe_model.model_json_schema()
        assert "Prefer directional or element-relative swipes" in swipe_schema["description"]
        assert "automatic Case recording" in swipe_schema["properties"]["start"]["description"]
        assert "automatic Case recording" in swipe_schema["properties"]["end"]["description"]

    for tap_at_model in (models.AndroidTapAtParams, models.IOSTapAtParams):
        tap_schema = tap_at_model.model_json_schema()
        assert "Prefer tap_on" in tap_schema["description"]
        assert "automatic Case recording" in tap_schema["properties"]["point"]["description"]

    for assert_ai_model in (
        models.AndroidAssertWithAIParams,
        models.WebAssertWithAIParams,
        models.WindowsAssertWithAIParams,
        models.MacOSAssertWithAIParams,
        models.IOSAssertWithAIParams,
    ):
        assert_schema = assert_ai_model.model_json_schema()
        assert "full_screen_reason" in assert_schema["description"]
        assert "automatic Case recording" in assert_schema["description"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"text": {"equals": "Ready"}},
        {"element": None},
        {"element": {}},
        {"element": {"enabled": False}},
        {"element": {"resourceId": " \t", "checked": True}},
        {"element": {"xpath": " "}, "text": {"contains": "Ready"}},
    ],
)
def test_android_assert_requires_a_real_element_locator(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        models.AndroidAssertStateParams.model_validate(payload)


def test_android_assert_schema_requires_nonnullable_element_and_preserves_false_states() -> None:
    schema = models.AndroidAssertStateParams.model_json_schema()
    assert "element" in schema["required"]
    assert schema["properties"]["element"]["$ref"].endswith("/AndroidElementState")
    params = models.AndroidAssertStateParams(element={"resourceId": "control", "enabled": False})
    assert params.model_dump(mode="json", exclude_none=True) == {"element": {"resourceId": "control", "enabled": False}}


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize(
    ("element", "accepted"),
    [
        ({}, False),
        ({"enabled": False}, False),
        ({"resourceId": None, "accessibilityId": None, "text": None, "className": None, "xpath": None}, False),
        *[({name: ""}, False) for name in ("resourceId", "accessibilityId", "text", "className", "xpath")],
        *[({name: " \t\n", "checked": False}, False) for name in ("resourceId", "accessibilityId", "text", "className", "xpath")],
        ({"resourceId": "control", "enabled": False}, True),
        ({"accessibilityId": "Control", "checked": False}, True),
        ({"text": "Ready", "selected": False}, True),
        ({"className": "android.widget.TextView", "clickable": False}, True),
        ({"xpath": "//*[@text='Ready']", "focused": False}, True),
        ({"resourceId": "control", "text": "Ready", "enabled": False}, True),
        ({"resourceId": "  ", "accessibilityId": "Control", "checked": False}, True),
    ],
)
def test_android_assert_schema_requires_a_nonblank_locator_after_strict_projection(element: dict[str, object], accepted: bool, strict: bool) -> None:
    schema = models.AndroidAssertStateParams.model_json_schema()
    payload = models.AndroidAssertStateParams(element={"resourceId": "control"}).model_dump(mode="json") if strict else {}
    element_payload = models.AndroidElementState().model_dump(mode="json") if strict else {}
    element_payload.update(element)
    payload["element"] = element_payload
    if strict:
        schema = ensure_strict_json_schema(schema)
    assert Draft202012Validator(schema).is_valid(payload) is accepted


def test_android_replay_references_are_hidden_but_validated_and_serialized() -> None:
    context = models.HarnessContext(platform="android", screen_size=(1080, 2400))
    for model, payload in (
        (models.AndroidTapAtParams, {"point": {"x": 1, "y": 2}}),
        (AndroidSwipeParams, {"start": {"x": 1, "y": 2}, "end": {"x": 3, "y": 4}}),
    ):
        assert "reference_screen_size" not in model.model_json_schema()["properties"]
        params = model.model_validate({**payload, "reference_screen_size": {"width": 540, "height": 1200}})
        assert params.model_dump(mode="json")["reference_screen_size"] == {"width": 540, "height": 1200}
        assert params.replay_params(context)["reference_screen_size"] == {"width": 540, "height": 1200}
        assert model.model_validate(payload).replay_params(context)["reference_screen_size"] == {"width": 1080, "height": 2400}
        with pytest.raises(ValidationError):
            model.model_validate({**payload, "reference_screen_size": {"width": 0, "height": 1200}})


@pytest.mark.parametrize("percent", [None, 1, 0.5, 0.0001])
def test_android_element_swipe_accepts_fraction_without_replay_reference(percent: float | None) -> None:
    params = AndroidSwipeParams(locator={"resourceId": "list"}, direction="up", percent=percent)
    assert params.percent == percent
    assert "reference_screen_size" not in params.replay_params(models.HarnessContext(platform="android", screen_size=(1080, 2400)))
    assert AndroidSwipeParams(target="List", direction="down").percent is None
    assert AndroidSwipeParams(direction="left", percent=None).direction == "left"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"start": {"x": 1, "y": 2}},
        {"direction": "up", "start": {"x": 1, "y": 2}, "end": {"x": 3, "y": 4}},
        {"target": "List"},
        {"locator": {}, "direction": "up"},
        {"target": "List", "start": {"x": 1, "y": 2}, "end": {"x": 3, "y": 4}},
        {"direction": "up", "percent": 0.5},
        {"direction": "up", "reference_screen_size": {"width": 10, "height": 20}},
        {"target": "List", "direction": "up", "reference_screen_size": {"width": 10, "height": 20}},
        *({"target": "List", "direction": "up", "percent": value} for value in [True, False, 0, -0.5, 1.01, float("nan"), float("inf"), "0.5"]),
        *({"direction": "up", "duration": value} for value in [True, 0, 60001, 1.5]),
    ],
)
def test_android_swipe_rejects_conflicts_invalid_fractions_and_durations(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        AndroidSwipeParams.model_validate(payload)


def test_android_inspect_attributes_are_safe_explicit_and_duplicate_free() -> None:
    model = models.AndroidInspectElementParams
    assert model(target="Path").attributes == ("text", "desc")
    allowed = ("id", "text", "desc", "type", "package", "bounds", "enabled", "displayed", "checked", "selected", "clickable", "focused")
    assert model(locator={"resourceId": "path"}, attributes=allowed).attributes == allowed
    for attributes in ([], ["text", "text"], ["password"], ["value"], ["arbitrary"]):
        with pytest.raises(ValidationError):
            model(target="Path", attributes=attributes)
    with pytest.raises(ValidationError):
        model(locator={}, attributes=["text"])


def test_web_parameter_models_enforce_semantic_replay_contract() -> None:
    locator_schema = models.WebLocator.model_json_schema()
    scope_schema = models.WebLocatorScope.model_json_schema()
    click_schema = models.WebClickOnParams.model_json_schema()
    select_schema = models.WebSelectOptionParams.model_json_schema()

    assert set(locator_schema["properties"]) == {"role", "name", "within", "index"}
    assert locator_schema["required"] == ["role"]
    assert set(scope_schema["properties"]) == {"role", "name"}
    assert scope_schema["required"] == ["role"]
    assert "locator" in click_schema["required"]
    assert "target" not in click_schema["properties"]
    assert set(select_schema["properties"]) == {"locator", "labels"}

    locator = models.WebLocator(role="button", name="Edit", within={"role": "row", "name": "Alice"}, index=0)
    assert locator.model_dump(mode="json", exclude_none=True) == {
        "role": "button",
        "name": "Edit",
        "within": {"role": "row", "name": "Alice"},
        "index": 0,
    }

    for invalid_locator in ({"role": ""}, {"role": "button", "ref": "e1"}, {"role": "button", "within": {"role": "row", "index": 0}}):
        with pytest.raises(ValueError, match=r"non-empty role|Extra inputs are not permitted"):
            models.WebLocator.model_validate(invalid_locator)

    with pytest.raises(ValueError, match="unique"):
        models.WebSelectOptionParams(locator={"role": "combobox"}, labels=["Newest", "Newest"])
    with pytest.raises(ValueError, match="exactly one locator or url"):
        models.WebWaitForParams(locator={"role": "main"}, url="**/search**")
    with pytest.raises(ValueError, match="index"):
        models.WebWaitForParams(locator={"role": "status", "index": 0}, state="hidden")
    with pytest.raises(ValueError, match="index"):
        models.WebAssertNotVisibleParams(locator={"role": "status", "index": 0})
    with pytest.raises(ValueError, match="exactly one"):
        models.WebTextAssertion(contains="done", equals="done")
    with pytest.raises(ValueError, match="exactly one"):
        models.WebTextAssertion()


def test_local_tool_output_rejects_artifact_subdir_escape() -> None:
    with pytest.raises(ValueError, match="artifact_subdir"):
        LocalToolOutputSettings(artifact_subdir="../outside")


@pytest.mark.parametrize("field", ["full_output_max_chars", "total_inline_output_max_chars"])
def test_local_tool_output_rejects_nonpositive_character_budgets(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        LocalToolOutputSettings(**{field: 0})


def test_local_tool_output_allows_no_recent_inline_outputs() -> None:
    settings = LocalToolOutputSettings(recent_inline_output_count=0)

    assert settings.recent_inline_output_count == 0


def test_page_knowledge_page_uses_semantic_identifiers_and_reference_locators() -> None:
    page = PageKnowledgePage.model_validate(
        {
            "page_id": "edge_android_new_tab_page",
            "name": "New Tab Page",
            "identifiers": [{"name": "Account menu visible", "description": "Account entry is visible."}],
            "images": [{"path": "../assets/pages/ntp.png", "description": "Typical NTP."}],
            "elements": [
                {
                    "name": "Browser menu",
                    "role": "button",
                    "reference_locators": [
                        {
                            "strategy": "id",
                            "selector": "com.microsoft.emmx:id/overflow_button_bottom",
                            "confidence": "high",
                            "notes": "Observed in bottom toolbar mode.",
                        }
                    ],
                    "operations": [
                        {
                            "operation": "tap",
                            "result": {
                                "type": "navigate",
                                "to_page_id": "edge_android_overflow_menu",
                                "description": "Opens the overflow menu.",
                            },
                        }
                    ],
                }
            ],
        }
    )

    assert page.schema_version == "page_knowledge_page_v1"
    assert page.identifiers[0].model_dump() == {"name": "Account menu visible", "description": "Account entry is visible."}
    assert page.elements[0].reference_locators[0].confidence == "high"
    assert page.elements[0].operations[0].result.to_page_id == "edge_android_overflow_menu"


def test_page_knowledge_index_and_goal_pre_plan_defaults() -> None:
    index = PageKnowledgeIndex(
        product="Microsoft Edge",
        platform="Android",
        pages=[
            {
                "page_id": "edge_android_new_tab_page",
                "file": "pages/edge_android_new_tab_page.md",
                "name": "New Tab Page",
                "intents": ["new tab", "search"],
            }
        ],
    )
    plan = GoalPrePlan(
        goal="Open downloads",
        key_actions=[{"step_id": 1, "action": "Open browser menu", "source_page_ids": ["edge_android_new_tab_page"]}],
        verification_goal="Verify that Downloads can be opened from the browser menu.",
    )

    assert index.schema_version == "page_knowledge_index_v1"
    assert index.pages[0].page_id == "edge_android_new_tab_page"
    assert plan.schema_version == "goal_pre_plan_v1"
    assert plan.key_actions[0].step_id == 1
    assert plan.verification_goal == "Verify that Downloads can be opened from the browser menu."


class _IdleInt(int):
    pass


@pytest.mark.parametrize("value", [None, 0, 1000, 9_007_199_254_740_991])
def test_android_initial_idle_policy_preserves_exact_values(value: int | None) -> None:
    settings = AndroidHarnessSettings(uiautomator2_wait_for_idle_timeout_ms=value)
    assert settings.uiautomator2_wait_for_idle_timeout_ms == value
    assert type(settings.uiautomator2_wait_for_idle_timeout_ms) is type(value)


@pytest.mark.parametrize("value", [True, False, _IdleInt(1000), 0.0, 1000.0, "1000", "", -1, 9_007_199_254_740_992, 2**63 - 1])
def test_android_initial_idle_policy_rejects_coercion_and_inexact_values(value: object) -> None:
    with pytest.raises(ValidationError) as failed:
        AndroidHarnessSettings.model_validate({"uiautomator2_wait_for_idle_timeout_ms": value})
    assert failed.value.errors()[0]["loc"] == ("uiautomator2_wait_for_idle_timeout_ms",)


def test_android_command_idle_timeout_defaults_independently_of_ui_idle_policy() -> None:
    settings = AndroidHarnessSettings()
    assert settings.new_command_timeout_seconds == 900.0
    assert settings.uiautomator2_wait_for_idle_timeout_ms is None


@pytest.mark.parametrize("value", [None, 0, 0.125, 60, 1200.5, 1e100])
def test_android_command_idle_timeout_preserves_sdk_supported_values(value: float | None) -> None:
    settings = AndroidHarnessSettings(new_command_timeout_seconds=value)
    assert settings.new_command_timeout_seconds == value
    assert settings.model_dump()["new_command_timeout_seconds"] == value


@pytest.mark.parametrize("value", [True, False, "900", "", -1, -0.5, float("nan"), float("inf"), float("-inf"), {}])
def test_android_command_idle_timeout_rejects_invalid_sdk_values(value: object) -> None:
    with pytest.raises(ValidationError) as failed:
        AndroidHarnessSettings.model_validate({"new_command_timeout_seconds": value})
    assert failed.value.errors()[0]["loc"] == ("new_command_timeout_seconds",)


@pytest.mark.parametrize("duration", [1, 60000])
def test_android_swipe_duration_boundaries_and_nullable_point_fraction(duration: int) -> None:
    params = AndroidSwipeParams(start={"x": 1, "y": 2}, end={"x": 3, "y": 4}, percent=None, duration=duration)
    assert params.duration == duration
    assert params.percent is None


@pytest.mark.parametrize("x, y", [(0, 0), (0.0, 0.0), (0.5, 0.5), (1, 1), (1.0, 1.0), (0.25, 0.875)])
def test_windows_anchor_accepts_valid_normalized_bounds(x: float, y: float) -> None:
    anchor = models.WindowsAnchor(x=x, y=y)
    assert anchor.x == float(x)
    assert anchor.y == float(y)


@pytest.mark.parametrize(
    "payload",
    [
        {"x": True, "y": 0.5},
        {"x": 0.5, "y": False},
        {"x": "0.5", "y": 0.5},
        {"x": float("nan"), "y": 0.5},
        {"x": float("inf"), "y": 0.5},
        {"x": float("-inf"), "y": 0.5},
        {"x": -0.01, "y": 0.5},
        {"x": 1.01, "y": 0.5},
        {"x": 0.5, "y": -0.001},
        {"x": 0.5, "y": 1.001},
        {"x": 0.5, "y": 0.5, "extra": 1},
    ],
)
def test_windows_anchor_rejects_invalid_values(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        models.WindowsAnchor.model_validate(payload)


@pytest.mark.parametrize(
    "model_cls, extra",
    [
        (WindowsClickOnParams, {}),
        (models.WindowsDoubleClickOnParams, {}),
        (models.WindowsRightClickOnParams, {}),
        (models.WindowsHoverOnParams, {}),
        (models.WindowsScrollOnParams, {"wheel_dist": -3}),
    ],
)
def test_windows_pointer_models_anchor_validation(model_cls: type[object], extra: dict[str, object]) -> None:
    valid = model_cls.model_validate({"locator": {"automation_id": "Canvas"}, "anchor": {"x": 0.25, "y": 0.75}, **extra})
    assert valid.anchor == models.WindowsAnchor(x=0.25, y=0.75)

    # anchor requires locator
    with pytest.raises(ValidationError):
        model_cls.model_validate({"anchor": {"x": 0.5, "y": 0.5}, **extra})

    # anchor is mutually exclusive with point
    with pytest.raises(ValidationError):
        model_cls.model_validate({"point": {"x": 100, "y": 200}, "anchor": {"x": 0.5, "y": 0.5}, **extra})

    # locator + point + anchor is rejected
    with pytest.raises(ValidationError):
        model_cls.model_validate({"locator": {"title": "Box"}, "point": {"x": 100, "y": 200}, "anchor": {"x": 0.5, "y": 0.5}, **extra})


def test_windows_drag_source_and_destination_anchor_validation() -> None:
    params = models.WindowsDragToParams.model_validate(
        {
            "target": "Drag between anchored containers",
            "source": {"locator": {"automation_id": "ListA"}, "anchor": {"x": 0.1, "y": 0.2}},
            "destination": {"locator": {"automation_id": "ListB"}, "anchor": {"x": 0.9, "y": 0.8}},
        }
    )
    assert params.source.anchor == models.WindowsAnchor(x=0.1, y=0.2)
    assert params.destination.anchor == models.WindowsAnchor(x=0.9, y=0.8)

    # source.anchor alone or with point rejected
    with pytest.raises(ValidationError):
        models.WindowsMouseSource.model_validate({"anchor": {"x": 0.5, "y": 0.5}})
    with pytest.raises(ValidationError):
        models.WindowsMouseSource.model_validate({"point": {"x": 10, "y": 20}, "anchor": {"x": 0.5, "y": 0.5}})

    # destination.anchor alone, with point, or with offset rejected
    with pytest.raises(ValidationError):
        models.WindowsMouseDestination.model_validate({"anchor": {"x": 0.5, "y": 0.5}})
    with pytest.raises(ValidationError):
        models.WindowsMouseDestination.model_validate({"point": {"x": 10, "y": 20}, "anchor": {"x": 0.5, "y": 0.5}})
    with pytest.raises(ValidationError):
        models.WindowsMouseDestination.model_validate({"offset": {"x": 20, "y": 0}, "anchor": {"x": 0.5, "y": 0.5}})

    # Schema descriptions steer toward locator + anchor over point
    click_schema = WindowsClickOnParams.model_json_schema()
    assert "anchor" in click_schema["properties"]
    assert "automatic Case recording" in click_schema["properties"]["point"]["description"]
    drag_schema = models.WindowsDragToParams.model_json_schema()
    assert "anchor" in drag_schema["$defs"]["WindowsMouseSource"]["properties"]
    assert "anchor" in drag_schema["$defs"]["WindowsMouseDestination"]["properties"]


def test_relative_anchor_shared_and_windows_alias_and_web_params() -> None:
    assert models.WindowsAnchor is models.RelativeAnchor
    anchor = models.RelativeAnchor(x=0.25, y=0.75)
    assert anchor == models.WindowsAnchor(x=0.25, y=0.75)

    for bad_payload in (
        {"x": True, "y": 0.5},
        {"x": 0.5, "y": False},
        {"x": "0.5", "y": 0.5},
        {"x": float("nan"), "y": 0.5},
        {"x": float("inf"), "y": 0.5},
        {"x": float("-inf"), "y": 0.5},
        {"x": -0.001, "y": 0.5},
        {"x": 1.001, "y": 0.5},
        {"x": 0.5, "y": 0.5, "extra": 1},
    ):
        with pytest.raises(ValidationError):
            models.RelativeAnchor.model_validate(bad_payload)

    click_default = models.WebClickOnParams.model_validate({"locator": {"role": "region", "name": "Canvas"}})
    assert click_default.anchor is None
    click_anchored = models.WebClickOnParams.model_validate({"locator": {"role": "region", "name": "Canvas"}, "anchor": {"x": 0.25, "y": 0.75}})
    assert click_anchored.anchor == models.RelativeAnchor(x=0.25, y=0.75)
    assert click_anchored.model_dump(mode="json", exclude_none=True) == {
        "locator": {"role": "region", "name": "Canvas"},
        "anchor": {"x": 0.25, "y": 0.75},
    }

    hover_default = models.WebHoverOnParams.model_validate({"locator": {"role": "region", "name": "Canvas"}})
    assert hover_default.anchor is None
    hover_anchored = models.WebHoverOnParams.model_validate({"locator": {"role": "region", "name": "Canvas"}, "anchor": {"x": 0.0, "y": 1.0}})
    assert hover_anchored.anchor == models.RelativeAnchor(x=0.0, y=1.0)
    assert hover_anchored.model_dump(mode="json", exclude_none=True) == {
        "locator": {"role": "region", "name": "Canvas"},
        "anchor": {"x": 0.0, "y": 1.0},
    }

    assert "anchor" in models.WebClickOnParams.model_json_schema()["properties"]
    assert "anchor" in models.WebHoverOnParams.model_json_schema()["properties"]


@pytest.mark.parametrize(
    "model", [models.AndroidTapOnParams, models.AndroidDoubleTapOnParams, models.AndroidLongPressOnParams, models.IOSTapOnParams, models.IOSDoubleTapOnParams, models.IOSLongPressOnParams]
)
def test_mobile_anchor_requires_element_and_two_strict_ratios(model) -> None:
    assert model.model_validate({"target": "Canvas", "anchor": {"x": 0, "y": 1}}).anchor == models.RelativeAnchor(x=0, y=1)
    assert model.model_validate({"target": "Canvas", "anchor": None}).anchor is None
    for payload in ({"anchor": {"x": 0, "y": 1}}, {"target": "Canvas", "anchor": {"x": 0}}, {"target": "Canvas", "anchor": {"x": True, "y": 0.5}}, {"target": "Canvas", "point": {"x": 1, "y": 2}}):
        with pytest.raises(ValidationError):
            model.model_validate(payload)


@pytest.mark.parametrize("model", [models.AndroidTapAtParams, models.IOSTapAtParams])
def test_mobile_tap_at_rejects_anchor(model) -> None:
    with pytest.raises(ValidationError):
        model.model_validate({"point": {"x": 1, "y": 2}, "anchor": {"x": 0, "y": 1}})


@pytest.mark.parametrize(
    ("model", "extra"),
    [
        (models.MacOSClickOnParams, {}),
        (models.MacOSDoubleClickOnParams, {}),
        (models.MacOSRightClickOnParams, {}),
        (models.MacOSHoverOnParams, {}),
        (models.MacOSScrollOnParams, {"delta_y": 120}),
        (models.MacOSDragEndpoint, {}),
        (models.MacOSDragDestination, {}),
    ],
)
def test_macos_anchor_accepts_only_element_targets(model, extra) -> None:
    anchor = {"x": 1.0, "y": 0.0}
    for element in ({"target": "Canvas"}, {"locator": {"role": "AXGroup"}}):
        assert model.model_validate({**extra, **element, "anchor": anchor}).anchor == models.RelativeAnchor(**anchor)
    point = {"x": 10, "y": 20}
    for invalid in ({}, {"locator": {}}, {"target": "Canvas", "point": point}, {"locator": {"point": point}}):
        with pytest.raises(ValidationError):
            model.model_validate({**extra, **invalid, "anchor": anchor})


def test_macos_drag_offset_is_a_distinct_nonzero_destination_mode() -> None:
    params = models.MacOSDragToParams.model_validate({"source": {"locator": {"point": {"x": -2, "y": 3}}}, "destination": {"offset": {"x": -5}}})
    assert params.destination.offset == models.MacOSOffset(x=-5, y=0)
    for invalid in (
        {},
        {"offset": {}},
        {"offset": {"y": 0}},
        {"offset": {"x": True}},
        {"offset": {"x": 1}, "point": {"x": 3, "y": 4}},
        {"offset": {"x": 1}, "locator": {}},
        {"offset": {"x": 1}, "target": "Canvas"},
        {"offset": {"x": 1}, "anchor": {"x": 0.5, "y": 0.5}},
    ):
        with pytest.raises(ValidationError):
            models.MacOSDragToParams.model_validate({"source": {"target": "Canvas"}, "destination": invalid})


def test_assertion_budget_default_timeout_is_60_seconds() -> None:
    assert models.AssertionBudget().timeout_seconds == 60.0
    assert models.AIVisualInspectionRequest.model_fields["timeout_seconds"].default == 60.0


def test_provider_specs_and_runtime_auth_mode_contract() -> None:
    assert set(models.PROVIDER_SPECS) == {"openai", "azure_openai", "deepseek", "google_gemini", "kimi", "github_copilot"}
    assert models.PROVIDER_SPECS["azure_openai"].supports_model_discovery is False
    assert models.PROVIDER_SPECS["azure_openai"].auth_modes == ("api_key", "credential")
    assert models.PROVIDER_SPECS["github_copilot"].supports_model_discovery is True
    assert models.PROVIDER_SPECS["github_copilot"].auth_modes == ("device_flow", "gh_cli")
    assert models.resolve_provider_auth_mode("openai", None) == "api_key"
    assert models.resolve_provider_auth_mode("github_copilot", "gh_cli") == "gh_cli"
    with pytest.raises(ValueError, match="explicit auth_mode"):
        models.resolve_provider_auth_mode("github_copilot", None, require_explicit_for=("azure_openai", "github_copilot"))
    with pytest.raises(ValueError, match="Invalid auth_mode"):
        models.resolve_provider_auth_mode("openai", "gh_cli")

    runtime = AgentRuntimeSettings()
    assert runtime.auth_mode is None
    assert not hasattr(runtime, "azure_auth_mode")
    runtime.auth_mode = "gh_cli"
    assert runtime.auth_mode == "gh_cli"
    with pytest.raises(ValueError, match="auth_mode"):
        runtime.auth_mode = "invalid_mode"  # type: ignore[assignment]
