# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import io
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from fsq_agent.core import (
    ArtifactStore,
    CapabilityDefinitionFactory,
    CapabilityRegistry,
    HarnessInterface,
    StepRunner,
)
from fsq_agent.core.harness._ai_assertion_tool import AIAssertionBackendToolMixin
from fsq_agent.core.harness._driver_tools import _windows_driver_tool
from fsq_agent.core.harness._windows import WindowsHarness
from fsq_agent.drivers._color_sample import _sample_local_png_color
from fsq_agent.drivers._host_visual_inspection import _run_host_visual_inspection
from fsq_agent.models import (
    AIAssertionRequest,
    AIAssertionResult,
    AIVisualCandidate,
    AIVisualInspectionResult,
    AndroidVisualAssertionPolicy,
    ExecutableStep,
    HarnessContext,
    SampleColorParams,
    VisualImageBounds,
    WindowsAssertNotVisibleParams,
    WindowsAssertStateParams,
    WindowsAssertVisibleParams,
    WindowsAssertWithAIParams,
    WindowsClickOnParams,
    WindowsDoubleClickOnParams,
    WindowsDragToParams,
    WindowsHoverOnParams,
    WindowsInspectElementParams,
    WindowsInspectWithAIParams,
    WindowsKillAppParams,
    WindowsLaunchAppParams,
    WindowsPressKeyParams,
    WindowsRightClickOnParams,
    WindowsScrollOnParams,
    WindowsTypeTextParams,
    WindowsUiSnapshotParams,
)


def _valid_png_bytes(width: int = 80, height: int = 60, color: str = "teal") -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", (width, height), color) as image:
        image.putpixel((width // 2, height // 2), (255, 255, 255))
        image.save(buf, format="PNG")
    return buf.getvalue()


class FakeWindowsDriver(AIAssertionBackendToolMixin):
    backend = "fake-pywinauto"

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def context(self) -> dict[str, object]:
        self.calls.append(("context", None))
        return {
            "session_id": "pywinauto:uia",
            "current_url": None,
            "screen_size": (1920, 1080),
            "metadata": {"backend_kind": "uia", "app_path_configured": True},
        }

    def _record(self, method_name: str, params: object) -> dict[str, object]:
        if hasattr(params, "model_dump"):
            recorded = params.model_dump(mode="json", exclude_none=True)
        else:
            recorded = params
        self.calls.append((method_name, recorded))
        return {method_name: True}

    @_windows_driver_tool(
        "launchApp",
        description="Launch the configured Windows desktop application.",
    )
    def launch_app(self, params: WindowsLaunchAppParams) -> dict[str, object]:
        return self._record("launch_app", params)

    @_windows_driver_tool("killApp", description="Stop the launched Windows desktop application.")
    def kill_app(self, params: WindowsKillAppParams) -> dict[str, object]:
        return self._record("kill_app", params)

    @_windows_driver_tool("clickOn", description="Click a Windows control resolved from the UI snapshot.")
    def click_on(self, params: WindowsClickOnParams) -> dict[str, object]:
        return self._record("click_on", params)

    @_windows_driver_tool("doubleClickOn", description="Double-click a Windows control.")
    def double_click_on(self, params: WindowsDoubleClickOnParams) -> dict[str, object]:
        return self._record("double_click_on", params)

    @_windows_driver_tool("rightClickOn", description="Right-click a Windows control.")
    def right_click_on(self, params: WindowsRightClickOnParams) -> dict[str, object]:
        return self._record("right_click_on", params)

    @_windows_driver_tool("typeText", description="Type text into a Windows control.")
    def type_text(self, params: WindowsTypeTextParams) -> dict[str, object]:
        return self._record("type_text", params)

    @_windows_driver_tool("pressKey", description="Send a keyboard key sequence to the active Windows window.")
    def press_key(self, params: WindowsPressKeyParams) -> dict[str, object]:
        return self._record("press_key", params)

    @_windows_driver_tool("hoverOn", description="Move the mouse over a Windows control.")
    def hover_on(self, params: WindowsHoverOnParams) -> dict[str, object]:
        return self._record("hover_on", params)

    @_windows_driver_tool("scrollOn", description="Scroll over a Windows control.")
    def scroll_on(self, params: WindowsScrollOnParams) -> dict[str, object]:
        return self._record("scroll_on", params)

    @_windows_driver_tool("dragTo", description="Drag between Windows controls or points.")
    def drag_to(self, params: WindowsDragToParams) -> dict[str, object]:
        return self._record("drag_to", params)

    @_windows_driver_tool("assertVisible", description="Assert that a Windows control is visible.")
    def assert_visible(self, params: WindowsAssertVisibleParams) -> dict[str, object]:
        return self._record("assert_visible", params)

    @_windows_driver_tool("assertNotVisible", description="Assert that a Windows control is absent or not visible.")
    def assert_not_visible(self, params: WindowsAssertNotVisibleParams) -> dict[str, object]:
        return self._record("assert_not_visible", params)

    @_windows_driver_tool("assertState", description="Assert deterministic text and/or boolean state on one uniquely located Windows control.")
    def assert_state(self, params: WindowsAssertStateParams) -> dict[str, object]:
        return self._record("assert_state", params)

    @_windows_driver_tool("inspectElement", description="Inspect one uniquely resolved Windows control via locator.")
    def inspect_element(self, params: WindowsInspectElementParams) -> dict[str, object]:
        return self._record("inspect_element", params)

    @_windows_driver_tool("assertWithAI", description="Evaluate an explicit Windows visual assertion with AI.")
    def assert_with_ai(self, params: WindowsAssertWithAIParams) -> dict[str, object]:
        return self._run_ai_assertion_tool(params)

    @_windows_driver_tool("inspectWithAI", description="Read pixel-only Windows visual content without performing an action.")
    def inspect_with_ai(self, params: WindowsInspectWithAIParams) -> dict[str, object]:
        return _run_host_visual_inspection(self, params, platform="windows")

    @_windows_driver_tool("sampleColor", description="Measure exact local RGB from a current Windows frame point or region.")
    def sample_color(self, params: SampleColorParams) -> dict[str, object]:
        self.calls.append(("sample_color", params.model_dump(mode="json", exclude_none=True)))
        return {"status": "passed", "output": _sample_local_png_color(_valid_png_bytes(), params, window_rect=(100, 200, 180, 260), pointer_size=(1920, 1080))}

    @_windows_driver_tool("uiSnapshot", description="Return the current Windows window control tree snapshot.")
    def ui_snapshot(self, params: WindowsUiSnapshotParams) -> dict[str, object]:
        if hasattr(params, "model_dump"):
            recorded = params.model_dump(mode="json", exclude_none=True)
        else:
            recorded = params
        self.calls.append(("ui_snapshot", recorded))
        return {"format": "xml", "xml": '<Window title="Notepad" />'}

    def screenshot(self, params: object | None = None) -> bytes:
        self.calls.append(("screenshot", None))
        return _valid_png_bytes()


def _step(action_name: str, params: dict[str, Any] | None = None) -> ExecutableStep:
    return ExecutableStep(step_id="step-1", kind="action", action_name=action_name, params=params or {})


def test_windows_harness_dispatches_fsq_action_names_to_driver() -> None:
    driver = FakeWindowsDriver()
    harness = WindowsHarness(driver=driver)

    context = harness.get_context()

    cases = [
        ("launchApp", {}, "launch_app"),
        ("clickOn", {"target": "Open the File menu", "locator": {"title": "File"}}, "click_on"),
        ("doubleClickOn", {"target": "Open the document", "locator": {"title": "Document", "control_type": "Edit"}}, "double_click_on"),
        ("rightClickOn", {"target": "Open the File context menu", "locator": {"title": "File"}}, "right_click_on"),
        ("typeText", {"target": "Enter document text", "locator": {"title": "Document"}, "text": "hello", "textType": "literal"}, "type_text"),
        ("pressKey", {"key": "^s"}, "press_key"),
        ("hoverOn", {"target": "Hover Save", "locator": {"title": "Save"}}, "hover_on"),
        ("scrollOn", {"target": "Scroll results", "locator": {"automation_id": "Results"}, "wheel_dist": -5}, "scroll_on"),
        (
            "dragTo",
            {
                "target": "Move item",
                "source": {"locator": {"title": "Item"}},
                "destination": {"offset": {"x": 20, "y": 0}},
                "mouse_button": "left",
            },
            "drag_to",
        ),
        ("assertVisible", {"target": "Verify Save is visible", "locator": {"title": "Save"}}, "assert_visible"),
        ("assertNotVisible", {"target": "Verify deleted item is absent", "locator": {"title": "Google", "parent_title": "Favorites bar"}}, "assert_not_visible"),
        ("assertState", {"target": "Verify option is selected", "locator": {"title": "Open the new tab page", "control_type": "RadioButton"}, "selected": True}, "assert_state"),
        ("inspectElement", {"target": "Read control attributes", "locator": {"title": "Save"}, "attributes": ["title", "enabled"]}, "inspect_element"),
        ("uiSnapshot", {}, "ui_snapshot"),
        ("killApp", {}, "kill_app"),
    ]

    for action_name, params, _method_name in cases:
        result = harness.invoke_action(_step(action_name, params), context)
        assert result.status == "passed"
        assert result.action_name == action_name

    assert isinstance(harness, HarnessInterface)
    assert context == HarnessContext(
        platform="windows",
        session_id="pywinauto:uia",
        current_url=None,
        screen_size=(1920, 1080),
        metadata={"backend_kind": "uia", "app_path_configured": True},
    )
    assert driver.calls == [("context", None)] + [(method_name, params) for _action_name, params, method_name in cases]


def test_windows_harness_action_space_returns_catalog_backed_schemas() -> None:
    harness = WindowsHarness(driver=FakeWindowsDriver())

    schemas = {schema.name: schema for schema in harness.action_space()}

    assert "click_on" in schemas
    assert "ui_snapshot" in schemas
    assert "assert_not_visible" in schemas
    assert "inspect_with_ai" in schemas
    assert "sample_color" in schemas
    assert "assert_with_ai" in schemas
    assert set(schemas["launch_app"].params_json_schema["properties"]) == {"extra_args"}
    assert schemas["click_on"].driver_method == "click_on"
    assert schemas["click_on"].fsq_action_name == "clickOn"
    assert schemas["click_on"].platform == "windows"
    assert schemas["click_on"].metadata["driver_class"] == "FakeWindowsDriver"
    assert schemas["click_on"].metadata["backend"] == "fake-pywinauto"
    assert schemas["click_on"].metadata["replay"] == {"kind": "fsq_command", "alias": "clickOn"}
    assert "locator" in schemas["click_on"].params_json_schema["properties"]
    assert "anchor" in schemas["click_on"].params_json_schema["properties"]
    assert "point" in schemas["click_on"].params_json_schema["properties"]
    assert "required" not in schemas["click_on"].params_json_schema
    assert "target" in schemas["click_on"].params_json_schema["properties"]
    assert "locator" in schemas["type_text"].params_json_schema["required"]
    assert "point" not in schemas["type_text"].params_json_schema["properties"]
    assert "non-empty locator (optionally paired with normalized relative anchor" in schemas["click_on"].params_json_schema["description"]
    assert "descriptive" in schemas["click_on"].params_json_schema["properties"]["target"]["description"]
    assert schemas["sample_color"].fsq_action_name == "sampleColor"
    assert schemas["drag_to"].fsq_action_name == "dragTo"
    assert schemas["ui_snapshot"].driver_method == "ui_snapshot"
    assert schemas["ui_snapshot"].fsq_action_name == "uiSnapshot"
    assert "assert_state" in schemas
    assert schemas["assert_state"].driver_method == "assert_state"
    assert schemas["assert_state"].fsq_action_name == "assertState"
    assert schemas["assert_state"].metadata["step_kind"] == "assertion"
    assert "inspect_element" in schemas
    assert schemas["inspect_element"].driver_method == "inspect_element"
    assert schemas["inspect_element"].fsq_action_name == "inspectElement"
    assert schemas["inspect_element"].metadata["step_kind"] == "observation"


@pytest.mark.parametrize("private_param", ["app_path", "wait_for"])
def test_windows_harness_rejects_internal_launch_params(private_param: str) -> None:
    driver = FakeWindowsDriver()
    harness = WindowsHarness(driver=driver)

    result = harness.invoke_action(_step("launchApp", {private_param: "not-exposed"}), harness.get_context())

    assert result.status == "failed"
    assert result.failure_category == "configuration_error"
    assert result.error_message is not None
    assert f"{private_param}: Extra inputs are not permitted" in result.error_message
    assert driver.calls == [("context", None)]


def test_windows_harness_validation_failure_does_not_call_driver_method() -> None:
    driver = FakeWindowsDriver()
    harness = WindowsHarness(driver=driver)

    result = harness.invoke_action(
        _step("clickOn", {"target": "Click Login", "locator": {"unknown": "Login"}}),
        harness.get_context(),
    )

    assert result.status == "failed"
    assert result.failure_category == "configuration_error"
    assert result.error_message == "Invalid Windows parameters for clickOn. locator.unknown: Extra inputs are not permitted"
    assert result.metadata["validation_errors"]
    assert driver.calls == [("context", None)]


def test_windows_harness_reports_invalid_locator_type() -> None:
    driver = FakeWindowsDriver()
    harness = WindowsHarness(driver=driver)

    result = harness.invoke_action(_step("clickOn", {"target": "Click Login", "locator": "Login"}), harness.get_context())

    assert result.status == "failed"
    assert result.failure_category == "configuration_error"
    assert result.error_message is not None
    assert "locator:" in result.error_message
    assert "valid dictionary or instance of WindowsLocator" in result.error_message
    assert result.metadata["validation_errors"][0]["loc"] == ("locator",)
    assert driver.calls == [("context", None)]


def test_windows_harness_reports_none_locator() -> None:
    driver = FakeWindowsDriver()
    harness = WindowsHarness(driver=driver)

    result = harness.invoke_action(_step("clickOn", {"target": "Click Login", "locator": None}), harness.get_context())

    assert result.status == "failed"
    assert result.failure_category == "configuration_error"
    assert result.error_message is not None
    assert "requires exactly one of locator or point" in result.error_message
    assert result.metadata["validation_errors"][0]["loc"] == ()
    assert driver.calls == [("context", None)]

    type_none = harness.invoke_action(_step("typeText", {"target": "Type Login", "locator": None, "text": "alice"}), harness.get_context())
    assert type_none.status == "failed"
    assert type_none.failure_category == "configuration_error"
    assert "locator:" in (type_none.error_message or "")
    assert type_none.metadata["validation_errors"][0]["loc"] == ("locator",)


def test_windows_harness_allows_missing_target() -> None:
    driver = FakeWindowsDriver()
    harness = WindowsHarness(driver=driver)

    result = harness.invoke_action(_step("clickOn", {"locator": {"title": "Login"}}), harness.get_context())

    assert result.status == "passed"
    assert result.failure_category is None
    assert driver.calls == [("context", None), ("click_on", {"locator": {"title": "Login"}})]


def test_windows_mouse_parameter_models_validate_modes_and_distances() -> None:
    params = WindowsDragToParams.model_validate(
        {
            "target": "Move item",
            "source": {"point": {"x": 10, "y": 20}},
            "destination": {"locator": {"automation_id": "DropTarget"}},
        }
    )

    assert params.mouse_button == "left"
    assert params.source.point is not None
    assert params.destination.locator is not None

    with pytest.raises(ValueError, match="exactly one"):
        WindowsDragToParams.model_validate(
            {
                "target": "Move item",
                "source": {"point": {"x": 1, "y": 2}, "locator": {"title": "Item"}},
                "destination": {"point": {"x": 3, "y": 4}},
            }
        )
    with pytest.raises(ValueError, match="greater than or equal to 0"):
        WindowsDragToParams.model_validate(
            {
                "target": "Move item",
                "source": {"point": {"x": -1, "y": 2}},
                "destination": {"point": {"x": 3, "y": 4}},
            }
        )
    with pytest.raises(ValueError, match="non-zero offset"):
        WindowsDragToParams.model_validate(
            {
                "target": "Move item",
                "source": {"point": {"x": 1, "y": 2}},
                "destination": {"offset": {"x": 0, "y": 0}},
            }
        )
    with pytest.raises(ValueError, match="non-zero wheel_dist"):
        WindowsScrollOnParams.model_validate({"target": "Scroll results", "locator": {"title": "Results"}, "wheel_dist": 0})


def test_windows_harness_captures_screenshot_and_ui_snapshot_with_artifact_store(tmp_path) -> None:
    driver = FakeWindowsDriver()
    harness = WindowsHarness(driver=driver, artifact_store=ArtifactStore(run_dir=tmp_path))
    context = harness.get_context()

    screenshot_ref = harness.capture_artifact(
        kind="screenshot",
        reason="after click",
        context=context,
        step_id="step-1",
        phase="invoke",
    )
    snapshot_ref = harness.capture_artifact(
        kind="ui_snapshot",
        reason="after click",
        context=context,
        step_id="step-1",
        phase="finalize",
    )

    assert (tmp_path / screenshot_ref.path).read_bytes() == _valid_png_bytes()
    assert "Notepad" in (tmp_path / snapshot_ref.path).read_text(encoding="utf-8")
    assert driver.calls == [("context", None), ("screenshot", None), ("ui_snapshot", {})]


@pytest.mark.parametrize("phase", ["prepare", "finalize"])
def test_windows_harness_uses_empty_artifacts_when_evidence_window_capture_fails(tmp_path, phase) -> None:
    class UnavailableWindowDriver(FakeWindowsDriver):
        def screenshot(self, params: object | None = None) -> bytes:
            raise RuntimeError("window is unavailable")

        def ui_snapshot(self, params: WindowsUiSnapshotParams) -> dict[str, object]:
            raise RuntimeError("window is unavailable")

    harness = WindowsHarness(
        driver=UnavailableWindowDriver(),
        artifact_store=ArtifactStore(run_dir=tmp_path),
    )
    context = harness.get_context()

    for kind in ("screenshot", "ui_snapshot"):
        with pytest.raises(RuntimeError, match="window is unavailable"):
            harness.capture_artifact(kind=kind, reason="capture", context=context, step_id="step-1", phase=phase)
    assert not list(tmp_path.rglob("*.png"))


def test_windows_harness_does_not_hide_invoke_capture_failures(tmp_path) -> None:
    class UnavailableWindowDriver(FakeWindowsDriver):
        def screenshot(self, params: object | None = None) -> bytes:
            raise RuntimeError("window is unavailable")

    harness = WindowsHarness(
        driver=UnavailableWindowDriver(),
        artifact_store=ArtifactStore(run_dir=tmp_path),
    )

    with pytest.raises(RuntimeError, match="window is unavailable"):
        harness.capture_artifact(
            kind="screenshot",
            reason="ai-assertion",
            context=harness.get_context(),
            step_id="step-1",
            phase="invoke",
        )


@pytest.mark.parametrize(
    ("action_name", "params"),
    [("launchApp", {}), ("killApp", {})],
)
def test_windows_runner_lifecycle_captures_before_and_after_when_window_capture_fails(
    tmp_path,
    action_name,
    params,
) -> None:
    class UnavailableWindowDriver(FakeWindowsDriver):
        def screenshot(self, params: object | None = None) -> bytes:
            raise RuntimeError("window is unavailable")

        def ui_snapshot(self, params: WindowsUiSnapshotParams) -> dict[str, object]:
            raise RuntimeError("window is unavailable")

    definitions = CapabilityDefinitionFactory().platform_definitions(
        platform="windows",
        backend="pywinauto",
        include_ai_assertion=False,
    )
    harness = WindowsHarness(
        driver=UnavailableWindowDriver(),
        artifact_store=ArtifactStore(run_dir=tmp_path),
    )
    runner = StepRunner(
        harness=harness,
        capability_registry=CapabilityRegistry.from_definitions(definitions),
    )

    result = runner.run_step(
        run_id="run-1",
        step=_step(action_name, params),
    )

    assert result.status == "failed"
    assert result.failure_category == "artifact_error"
    assert result.action_status == "passed"
    assert len(result.evidence_errors) == 1
    assert all(ref.availability == "failed" for phase in result.phase_reports for ref in phase.artifact_refs)


def test_windows_harness_assert_with_ai_uses_injected_evaluator_and_single_frame_prepare_reuse(tmp_path) -> None:
    from fsq_agent._capability_bootstrap import build_capability_registry
    from fsq_agent.core import EvidenceRecorder

    class FakeEvaluator:
        def __init__(self) -> None:
            self.requests: list[AIAssertionRequest] = []

        def evaluate(self, request: AIAssertionRequest, *, cancellation_check=None) -> AIAssertionResult:
            self.requests.append(request)
            return AIAssertionResult(
                status="passed",
                outcome="passed",
                passed=True,
                explanation="The expected window chart is visible.",
                provider="fake",
                model="fake-model",
                capture=request.capture,
                artifact_refs=[request.screenshot_artifact_ref] if request.screenshot_artifact_ref else [],
            )

    driver = FakeWindowsDriver()
    evaluator = FakeEvaluator()
    harness = WindowsHarness(
        driver=driver,
        artifact_store=ArtifactStore(run_dir=tmp_path),
        ai_assertion_evaluator=evaluator,
        visual_assertion_policy_resolver=lambda _ctx, _seq: AndroidVisualAssertionPolicy(
            allow_provider_upload=True,
            provider_available=True,
            frame_sensitivity="non_sensitive",
        ),
    )

    recorder = EvidenceRecorder(run_id="run-win", output_dir=tmp_path)
    runner = StepRunner(harness=harness, capability_registry=build_capability_registry(platform="windows"), evidence_sink=recorder)
    step_result = runner.run_step(
        run_id="run-win",
        step=ExecutableStep(
            step_id="step-win-visual",
            kind="assertion",
            action_name="assertWithAI",
            params={
                "assertion": "The preview chart is visible.",
                "surface": "custom_canvas",
                "region": {"kind": "image_rect", "rect": {"left": 4, "top": 4, "right": 60, "bottom": 45}},
            },
        ),
    )

    assert step_result.status == "passed"
    assert len(evaluator.requests) == 1
    assert evaluator.requests[0].platform == "windows"
    assert evaluator.requests[0].prompt == "The preview chart is visible."
    screenshot_calls = [call for call in driver.calls if call[0] == "screenshot"]
    assert len(screenshot_calls) == 1
    prepare_refs = step_result.phase_reports[0].artifact_refs
    assert len(prepare_refs) == 1
    assert evaluator.requests[0].screenshot_artifact_ref.artifact_id == prepare_refs[0].artifact_id


def test_windows_harness_assert_with_ai_without_evaluator_or_privacy_blocked_returns_incomplete(tmp_path) -> None:
    driver = FakeWindowsDriver()
    harness = WindowsHarness(driver=driver, artifact_store=ArtifactStore(run_dir=tmp_path / "offline"))

    result = harness.invoke_action(
        _step("assertWithAI", {"assertion": "Chart visible", "surface": "custom_canvas", "full_screen_reason": "Canvas fills window"}),
        harness.get_context(),
    )

    assert result.status == "incomplete"
    assert result.failure_category is None
    assert result.output["outcome"] == "inconclusive"
    assert result.output["error_code"] == "provider_unavailable"
    assert [c for c in driver.calls if c[0] == "screenshot"] == []


def test_windows_harness_inspect_with_ai_extract_locate_and_privacy(tmp_path) -> None:
    class InspectEvaluator:
        def __init__(self) -> None:
            self.inspect_requests = []

        def evaluate(self, request, *, cancellation_check=None):
            raise AssertionError("inspect_with_ai must not call evaluate")

        def inspect(self, request, *, cancellation_check=None) -> AIVisualInspectionResult:
            self.inspect_requests.append(request)
            return AIVisualInspectionResult(summary="Preview pane shows 98% pass rate", candidates=())

    driver = FakeWindowsDriver()
    evaluator = InspectEvaluator()
    harness = WindowsHarness(
        driver=driver,
        artifact_store=ArtifactStore(run_dir=tmp_path / "extract"),
        ai_assertion_evaluator=evaluator,
        visual_assertion_policy_resolver=lambda _ctx, _seq: AndroidVisualAssertionPolicy(
            allow_provider_upload=True,
            provider_available=True,
            frame_sensitivity="non_sensitive",
        ),
    )
    extract_res = harness.invoke_action(_step("inspectWithAI", {"prompt": "Read chart metric", "mode": "extract"}), harness.get_context())
    assert extract_res.status == "passed"
    assert extract_res.output["summary"] == "Preview pane shows 98% pass rate"
    assert len(extract_res.artifact_refs) == 1
    assert (tmp_path / "extract" / extract_res.artifact_refs[0].path).is_file()
    assert len(evaluator.inspect_requests) == 1
    assert evaluator.inspect_requests[0].platform == "windows"

    locate_unmapped = harness.invoke_action(_step("inspectWithAI", {"prompt": "Find chart legend", "mode": "locate"}), harness.get_context())
    assert locate_unmapped.status == "failed"
    assert locate_unmapped.output["reason"] == "pointer_mapping_unavailable"
    assert len(evaluator.inspect_requests) == 1

    class MappedInspectEvaluator:
        def __init__(self) -> None:
            self.requests = []

        def evaluate(self, request, *, cancellation_check=None):
            raise AssertionError("inspect_with_ai must not call evaluate")

        def inspect(self, request, *, cancellation_check=None) -> AIVisualInspectionResult:
            self.requests.append(request)
            return AIVisualInspectionResult(
                summary="Located custom chart bar",
                candidates=(
                    AIVisualCandidate(
                        label="Q4 Bar",
                        image_bounds=VisualImageBounds(x=10, y=20, width=16, height=12),
                        confidence=0.92,
                    ),
                ),
            )

    class MappedWindowsDriver(FakeWindowsDriver):
        def __init__(self, rect: tuple[int, int, int, int], screen: tuple[int, int]) -> None:
            super().__init__()
            self._rect = rect
            self._screen = screen

        def capture_visual_frame_with_mapping(self):
            self.calls.append(("capture_visual_frame_with_mapping", None))
            return _valid_png_bytes(width=80, height=60), self._rect, self._screen

    mapped_eval = MappedInspectEvaluator()
    mapped_driver = MappedWindowsDriver((300, 150, 380, 210), (1920, 1080))
    mapped_harness = WindowsHarness(
        driver=mapped_driver,
        artifact_store=ArtifactStore(run_dir=tmp_path / "locate_ok"),
        ai_assertion_evaluator=mapped_eval,
        visual_assertion_policy_resolver=lambda _ctx, _seq: AndroidVisualAssertionPolicy(
            allow_provider_upload=True,
            provider_available=True,
            frame_sensitivity="non_sensitive",
        ),
    )
    locate_ok = mapped_harness.invoke_action(_step("inspectWithAI", {"prompt": "Find Q4 bar", "mode": "locate"}), mapped_harness.get_context())
    assert locate_ok.status == "passed"
    assert locate_ok.output["pointer_size"] == {"width": 1920, "height": 1080}
    assert locate_ok.output["candidates"] == [
        {
            "label": "Q4 Bar",
            "image_bounds": {"x": 10, "y": 20, "width": 16, "height": 12},
            "pointer_bounds": {"x": 310, "y": 170, "width": 16, "height": 12},
            "pointer_center": {"x": 318, "y": 176},
            "confidence": 0.92,
        }
    ]

    # Non-1:1 DPI scaling mismatch fails closed before provider upload.
    scaled_driver = MappedWindowsDriver((300, 150, 420, 240), (1920, 1080))
    scaled_harness = WindowsHarness(
        driver=scaled_driver,
        artifact_store=ArtifactStore(run_dir=tmp_path / "locate_scaled"),
        ai_assertion_evaluator=mapped_eval,
        visual_assertion_policy_resolver=lambda _ctx, _seq: AndroidVisualAssertionPolicy(
            allow_provider_upload=True,
            provider_available=True,
            frame_sensitivity="non_sensitive",
        ),
    )
    locate_scaled = scaled_harness.invoke_action(_step("inspectWithAI", {"prompt": "Find Q4 bar", "mode": "locate"}), scaled_harness.get_context())
    assert locate_scaled.status == "failed"
    assert locate_scaled.output["reason"] == "pointer_mapping_unavailable"
    assert len(mapped_eval.requests) == 1

    # Local sampleColor succeeds offline without evaluator or upload policy.
    sample_res = WindowsHarness(driver=FakeWindowsDriver(), artifact_store=ArtifactStore(run_dir=tmp_path / "sample"))
    color_res = sample_res.invoke_action(
        _step("sampleColor", {"point": {"x": 140, "y": 230}, "coordinate_space": "pointer"}),
        sample_res.get_context(),
    )
    assert color_res.status == "passed"
    assert color_res.output["hex"] == "#FFFFFF"
    assert color_res.output["image_point"] == (40, 30)
    assert color_res.output["pointer_point"] == (140, 230)
    blocked_driver = FakeWindowsDriver()
    blocked_harness = WindowsHarness(
        driver=blocked_driver,
        artifact_store=ArtifactStore(run_dir=tmp_path / "privacy"),
        ai_assertion_evaluator=evaluator,
    )
    privacy_res = blocked_harness.invoke_action(_step("inspectWithAI", {"prompt": "Read chart metric"}), blocked_harness.get_context())
    assert privacy_res.status == "failed"
    assert privacy_res.output["reason"] == "privacy_blocked"
    assert privacy_res.artifact_refs == []
    assert [c for c in blocked_driver.calls if c[0] == "screenshot"] == []


def test_windows_harness_rejects_unknown_action() -> None:
    harness = WindowsHarness(driver=FakeWindowsDriver())

    result = harness.invoke_action(_step("unsupportedAction", {}), harness.get_context())

    assert result.status == "failed"
    assert result.failure_category == "configuration_error"
    assert "Unsupported Windows action" in (result.error_message or "")


def test_windows_harness_classifies_main_window_timeout() -> None:
    harness = WindowsHarness(driver=FakeWindowsDriver())

    category = harness.classify_error(TimeoutError("main window timeout"), "invoke", _step("launchApp"))

    assert category == "timeout_error"


def _make_fake_windows_desktop():
    import re

    class FakeRect:
        def width(self) -> int:
            return 1280

        def height(self) -> int:
            return 920

    class FakeWindowEntry:
        def __init__(
            self,
            desktop: "FakeDesktop",
            *,
            handle: int,
            process_id: int,
            title: str,
            visible: bool = True,
            control_type: str = "Window",
        ) -> None:
            self.desktop = desktop
            self.handle = handle
            self.process_id = process_id
            self.rich_text = title
            self.name = title
            self.visible = visible
            self.control_type = control_type
            self.waited: list[str] = []
            self.typed_keys: list[str] = []
            self.closed = False
            self.close_error: Exception | None = None

        def wait(self, state: str, timeout: float | None = None) -> "FakeWindowEntry":
            if self.closed or not self.visible or self.handle not in self.desktop.windows:
                raise LookupError(f"window {self.handle} is not available")
            self.waited.append(state)
            return self

        def type_keys(self, key: str, **kwargs: object) -> None:
            self.desktop.events.append(("type_keys", self.handle, self.process_id, key))
            self.typed_keys.append(key)

        def close(self) -> None:
            if self.close_error is not None:
                raise self.close_error
            self.closed = True
            self.visible = False
            self.desktop.windows.pop(self.handle, None)
            self.desktop.events.append(("close_window", self.handle, self.process_id))

        def rectangle(self) -> FakeRect:
            return FakeRect()

    class FakeDesktop:
        def __init__(self) -> None:
            self.processes: dict[int, dict[str, Any]] = {}
            self.windows: dict[int, FakeWindowEntry] = {}
            self.active_handle: int | None = None
            self.events: list[tuple[Any, ...]] = []
            self._next_pid = 1000
            self._next_handle = 10000
            self.on_start = None
            self.kill_error: Exception | None = None

        def add_process(self, exe_path: str, *, pid: int | None = None, accessible: bool = True, alive: bool = True) -> int:
            proc_id = pid if pid is not None else self._next_pid
            self._next_pid = max(self._next_pid, proc_id + 1)
            self.processes[proc_id] = {"path": exe_path, "accessible": accessible, "alive": alive}
            return proc_id

        def list_pids(self) -> list[int]:
            return [pid for pid, info in self.processes.items() if info["alive"]]

        def add_window(
            self,
            process_id: int,
            title: str,
            *,
            handle: int | None = None,
            visible: bool = True,
            active: bool = False,
            control_type: str = "Window",
        ) -> FakeWindowEntry:
            hwnd = handle if handle is not None else self._next_handle
            self._next_handle = max(self._next_handle, hwnd + 1)
            entry = FakeWindowEntry(self, handle=hwnd, process_id=process_id, title=title, visible=visible, control_type=control_type)
            self.windows[hwnd] = entry
            if active:
                self.active_handle = hwnd
            return entry

        def find_top_windows(self, **kwargs: object) -> list[FakeWindowEntry]:
            self.events.append(("find_top_windows", dict(kwargs)))
            title_re = kwargs.get("title_re")
            visible_only = kwargs.get("visible_only", True)
            process = kwargs.get("process")
            handle = kwargs.get("handle")
            control_type = kwargs.get("control_type")
            results = [w for w in self.windows.values() if not w.closed]
            if handle is not None:
                results = [w for w in results if w.handle == handle]
            if process is not None:
                results = [w for w in results if w.process_id == process]
            if control_type is not None:
                results = [w for w in results if w.control_type == control_type]
            if visible_only:
                results = [w for w in results if w.visible]
            if isinstance(title_re, str):
                pattern = re.compile(title_re)
                results = [w for w in results if pattern.match(w.rich_text)]
            return results

        def process_executable(self, pid: int) -> str | None:
            info = self.processes.get(pid)
            if info is None or not info["alive"]:
                raise LookupError(f"process {pid} not found")
            if not info["accessible"]:
                raise PermissionError(f"access denied for pid {pid}")
            return info["path"]

        def make_app_cls(self):
            desktop = self

            class FakeApplication:
                def __init__(self, backend: str = "uia") -> None:
                    self.backend = backend
                    self.process: int | None = None
                    self.started_cmd: str | None = None

                def start(self, cmd: str) -> "FakeApplication":
                    self.started_cmd = cmd
                    desktop.events.append(("start", cmd))
                    if desktop.on_start is not None:
                        self.process = desktop.on_start(desktop, cmd)
                    else:
                        pid = desktop.add_process(cmd.split(maxsplit=1)[0].strip('"'))
                        desktop.add_window(pid, "Launched Window", active=True)
                        self.process = pid
                    return self

                def connect(self, **kwargs: object) -> "FakeApplication":
                    desktop.events.append(("connect", dict(kwargs)))
                    if kwargs.get("active_only"):
                        if desktop.active_handle is None or desktop.active_handle not in desktop.windows:
                            raise LookupError("no active window")
                        self.process = desktop.windows[desktop.active_handle].process_id
                        return self
                    if "handle" in kwargs:
                        hwnd = int(kwargs["handle"])  # type: ignore[arg-type]
                        if hwnd not in desktop.windows:
                            raise LookupError(f"invalid handle {hwnd}")
                        self.process = desktop.windows[hwnd].process_id
                        return self
                    if "process" in kwargs:
                        pid = int(kwargs["process"])  # type: ignore[arg-type]
                        info = desktop.processes.get(pid)
                        if info is None or not info["alive"]:
                            raise LookupError(f"pid {pid} not running")
                        self.process = pid
                        return self
                    if "title_re" in kwargs:
                        matches = desktop.find_top_windows(title_re=kwargs["title_re"])
                        if not matches:
                            raise LookupError("window not found")
                        if len(matches) > 1:
                            raise RuntimeError(f"ambiguous title_re matches: {len(matches)}")
                        self.process = matches[0].process_id
                        return self
                    raise RuntimeError(f"unsupported connect kwargs: {kwargs}")

                def window(self, **kwargs: object) -> FakeWindowEntry:
                    query = dict(kwargs)
                    if "handle" not in query:
                        query["process"] = self.process
                    matches = desktop.find_top_windows(**query)
                    if len(matches) != 1:
                        raise LookupError(f"expected 1 window for {kwargs}, got {len(matches)}")
                    return matches[0]

                def top_window(self) -> FakeWindowEntry:
                    matches = desktop.find_top_windows(process=self.process)
                    if not matches:
                        raise LookupError(f"no windows for pid {self.process}")
                    return matches[0]

                def kill(self) -> bool:
                    if desktop.kill_error is not None:
                        raise desktop.kill_error
                    if self.process is not None and self.process in desktop.processes:
                        desktop.processes[self.process]["alive"] = False
                        for hwnd in [h for h, w in desktop.windows.items() if w.process_id == self.process]:
                            desktop.windows.pop(hwnd, None)
                    desktop.events.append(("kill_process", self.process))
                    return True

            return FakeApplication

    return FakeDesktop()


def test_pywinauto_driver_launch_app_uses_launch_args_and_window_title_re(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    desktop = _make_fake_windows_desktop()
    beta_exe = r"C:\Program Files (x86)\Microsoft\Edge Beta\Application\msedge.exe"
    stable_exe = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    stable_pid = desktop.add_process(stable_exe, pid=1100)
    desktop.add_window(stable_pid, "Docs - Microsoft Edge", active=True)

    def on_start(d, cmd: str) -> int:
        pid = d.add_process(beta_exe, pid=2200)
        d.add_window(pid, "Helper Frame", active=False)
        d.add_window(pid, "New Tab - Microsoft Edge Beta", active=True)
        return pid

    desktop.on_start = on_start
    driver = PywinautoWindowsDriver(
        app_path=beta_exe,
        window_title_re=".*Microsoft.*Edge Beta",
        launch_args=["--no-first-run", "--window-size=1280,920"],
    )
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    try:
        result = driver.launch_app(WindowsLaunchAppParams(extra_args=["--incognito"]))
        assert result["status"] == "passed"
        start_events = [event for event in desktop.events if event[0] == "start"]
        assert start_events == [("start", f'"{beta_exe}" --no-first-run --window-size=1280,920 --incognito')]
        driver.press_key(WindowsPressKeyParams(key="^l"))
        typed = [event for event in desktop.events if event[0] == "type_keys"]
        assert len(typed) == 1
        assert typed[0][2] == 2200
    finally:
        driver.close()

    killed = [event for event in desktop.events if event[0] == "kill_process"]
    assert killed == [("kill_process", 2200)]
    assert desktop.processes[stable_pid]["alive"] is True


def test_pywinauto_driver_main_window_timeout_includes_resolution_context(monkeypatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.drivers.windows import _pywinauto

    class FailingApp:
        def connect(self, **kwargs: object) -> object:
            raise LookupError("window not found")

    driver = _pywinauto.PywinautoWindowsDriver(window_title_re=".*Edge Beta")
    monkeypatch.setattr(driver, "_application_cls", lambda: lambda backend: FailingApp())
    monotonic_values = iter([100.0, 191.0])
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: next(monotonic_values, 191.0)))

    with pytest.raises(
        TimeoutError,
        match=r"Timed out after 90\.0 seconds resolving Windows main window.*title_re='\.\*Edge Beta'.*wait_for='exists visible'",
    ) as error:
        driver._resolve_main_window(wait=True)  # type: ignore[attr-defined]

    assert isinstance(error.value.__cause__, LookupError)
    assert "window not found" in str(error.value)


def test_pywinauto_driver_main_window_immediate_failure_includes_resolution_context(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    class FailingApp:
        def connect(self, **kwargs: object) -> object:
            raise LookupError("window not found")

    driver = PywinautoWindowsDriver(window_title_re=".*Edge Beta")
    monkeypatch.setattr(driver, "_application_cls", lambda: lambda backend: FailingApp())

    with pytest.raises(
        RuntimeError,
        match=r"Failed to resolve Windows main window.*title_re='\.\*Edge Beta'.*wait_for='exists visible'",
    ) as error:
        driver._resolve_main_window()  # type: ignore[attr-defined]

    assert isinstance(error.value.__cause__, LookupError)


def test_pywinauto_driver_main_window_failure_preserves_lookup_error_when_findwindows_unavailable(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver
    from fsq_agent.models import ConfigurationError

    class FailingApp:
        def connect(self, **kwargs: object) -> object:
            raise LookupError("window not found")

    def _missing_pywinauto(**kwargs: object) -> list[object]:
        raise ConfigurationError("pywinauto is required for PywinautoWindowsDriver.")

    driver = PywinautoWindowsDriver(window_title_re=".*Edge Beta")
    monkeypatch.setattr(driver, "_application_cls", lambda: lambda backend: FailingApp())
    monkeypatch.setattr(driver, "_list_top_windows", _missing_pywinauto)

    with pytest.raises(
        RuntimeError,
        match=r"Failed to resolve Windows main window.*title_re='\.\*Edge Beta'.*wait_for='exists visible'",
    ) as error:
        driver._resolve_main_window()  # type: ignore[attr-defined]

    assert isinstance(error.value.__cause__, LookupError)


def test_pywinauto_driver_issue_27_never_attaches_to_or_kills_edge_stable_without_title_re(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    desktop = _make_fake_windows_desktop()
    stable_exe = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    canary_exe = r"C:\Users\Example\AppData\Local\Microsoft\Edge SxS\Application\msedge.exe"
    stable_pid = desktop.add_process(stable_exe, pid=101)
    stable_win = desktop.add_window(stable_pid, "FSQ Control Plane - Microsoft Edge", handle=501, active=True)

    def on_start(d, _cmd: str) -> int:
        canary_pid = d.add_process(canary_exe, pid=202)
        # Simulate Edge Stable retaining OS active focus while Canary opens its window!
        d.add_window(canary_pid, "New tab - Microsoft Edge Canary", handle=602, active=False)
        d.active_handle = stable_win.handle
        return canary_pid

    desktop.on_start = on_start
    driver = PywinautoWindowsDriver(app_path=canary_exe)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    try:
        # 1. Before launch_app, context() and _require_window() must NOT attach to Edge Stable.
        pre_ctx = driver.context()
        assert pre_ctx["screen_size"] is None
        with pytest.raises(RuntimeError, match="Failed to resolve Windows main window"):
            driver._require_window()  # type: ignore[attr-defined]

        # 2. Launch Canary while Edge Stable still owns foreground focus.
        launched = driver.launch_app(WindowsLaunchAppParams())
        assert launched["status"] == "passed"

        # 3. Focus stays on Edge Stable; press_key must still target Canary (handle 602, pid 202).
        desktop.active_handle = stable_win.handle
        pressed = driver.press_key(WindowsPressKeyParams(key="^l"))
        assert pressed["status"] == "passed"
        assert [e for e in desktop.events if e[0] == "type_keys"] == [("type_keys", 602, 202, "^l")]
        assert not any(e[0] == "connect" and e[1].get("active_only") for e in desktop.events)
    finally:
        driver.close()

    # 4. Cleanup kills owned Canary process (202), never Edge Stable (101).
    assert desktop.processes[stable_pid]["alive"] is True
    assert desktop.processes[202]["alive"] is False
    assert [e for e in desktop.events if e[0] == "kill_process"] == [("kill_process", 202)]


def test_pywinauto_driver_handles_multi_pid_resident_handoff_and_closes_only_new_window(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    desktop = _make_fake_windows_desktop()
    canary_exe = r"C:\Users\Example\AppData\Local\Microsoft\Edge SxS\Application\msedge.exe"
    # Resident Canary browser PID with an existing user window + 3 windowless child PIDs (GPU/renderer/utility)
    browser_pid = desktop.add_process(canary_exe, pid=300)
    existing_user_win = desktop.add_window(browser_pid, "Work Mail - Microsoft Edge Canary", handle=700, active=True)
    for child_pid in (301, 302, 303):
        desktop.add_process(canary_exe, pid=child_pid)
    # Elevated unrelated process throwing PermissionError on module inspection
    elevated_pid = desktop.add_process(r"C:\Windows\System32\Taskmgr.exe", pid=999, accessible=False)
    desktop.add_window(elevated_pid, "Task Manager", handle=990, active=False)

    def on_start(d, _cmd: str) -> int:
        # Launcher stub process exits immediately after handing off a new window to resident browser_pid
        stub_pid = d.add_process(canary_exe.lower().replace("\\", "/"), pid=350, alive=False)
        d.add_window(browser_pid, "New tab - Microsoft Edge Canary", handle=701, active=True)
        return stub_pid

    desktop.on_start = on_start
    driver = PywinautoWindowsDriver(app_path=canary_exe)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    try:
        result = driver.launch_app(WindowsLaunchAppParams())
        assert result["status"] == "passed"
        driver.press_key(WindowsPressKeyParams(key="{F5}"))
        assert [e for e in desktop.events if e[0] == "type_keys"] == [("type_keys", 701, 300, "{F5}")]
    finally:
        driver.close()

    # Resident browser process and pre-existing user window (700) MUST remain open; only new window (701) closes!
    assert desktop.processes[browser_pid]["alive"] is True
    assert existing_user_win.closed is False
    assert 700 in desktop.windows
    assert 701 not in desktop.windows
    assert [e for e in desktop.events if e[0] == "close_window"] == [("close_window", 701, 300)]
    assert [e for e in desktop.events if e[0] == "kill_process"] == []


@pytest.mark.parametrize(
    ("backend", "reported_handle", "reported_pid", "native_pid", "binds", "queries_native_pid"),
    [
        pytest.param("uia", 701, 0, 300, True, True, id="zero-uia-pid"),
        pytest.param("uia", 701, -1, 300, True, True, id="negative-uia-pid"),
        pytest.param("uia", 701, None, 300, True, True, id="missing-uia-pid"),
        pytest.param("uia", 701, "300", 300, True, True, id="string-uia-pid"),
        pytest.param("uia", 701, True, 300, True, True, id="boolean-uia-pid"),
        pytest.param("uia", None, 0, 300, False, False, id="missing-hwnd"),
        pytest.param("uia", "701", 0, 300, False, False, id="string-hwnd"),
        pytest.param("uia", 0, 0, 300, False, False, id="zero-hwnd"),
        pytest.param("uia", -1, 0, 300, False, False, id="negative-hwnd"),
        pytest.param("uia", True, 0, 300, False, False, id="boolean-hwnd"),
        pytest.param("uia", 701, 0, None, False, True, id="missing-native-pid"),
        pytest.param("uia", 701, 0, 0, False, True, id="zero-native-pid"),
        pytest.param("uia", 701, 0, -1, False, True, id="negative-native-pid"),
        pytest.param("uia", 701, 0, "300", False, True, id="string-native-pid"),
        pytest.param("uia", 701, 0, 400, False, True, id="different-executable"),
        pytest.param("uia", 701, 0, 500, False, True, id="unverified-executable"),
        pytest.param("uia", 701, 300, 400, True, False, id="valid-uia-pid"),
        pytest.param("win32", 701, 0, 300, False, False, id="no-fallback-for-win32-backend"),
    ],
)
def test_pywinauto_driver_launch_candidate_native_pid_fallback(monkeypatch, backend, reported_handle, reported_pid, native_pid, binds, queries_native_pid) -> None:
    from fsq_agent.drivers.windows import _pywinauto

    desktop = _make_fake_windows_desktop()
    edge_exe = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    resident_pid = desktop.add_process(edge_exe, pid=300)
    desktop.add_process(r"C:\Apps\Other\other.exe", pid=400)
    desktop.add_process(edge_exe, pid=500, accessible=False)
    existing = desktop.add_window(resident_pid, "Work Mail - Microsoft Edge", handle=700, active=True)
    hwnd = 701

    def on_start(d, _cmd: str) -> int:
        d.add_window(resident_pid, "Blank tab", handle=702)
        d.add_window(resident_pid, "New tab - Microsoft Edge", handle=hwnd, active=True)
        launch_started["done"] = True
        return d.add_process(edge_exe, pid=350, alive=False)

    def list_top_windows(**query: object) -> list:
        candidates = desktop.find_top_windows(**query)
        if query.get("handle") is not None:
            return candidates
        pid_attr = {} if reported_pid is None else {"process_id": reported_pid}
        return [SimpleNamespace(handle=reported_handle if w.handle == hwnd else w.handle, visible=w.visible, **pid_attr) for w in candidates]

    def lookup_native_pid(handle: int) -> object:
        if launch_started["done"]:
            post_launch_native_queries.append(handle)
        else:
            pre_launch_native_queries.append(handle)
        return {existing.handle: resident_pid, hwnd: native_pid}.get(handle)

    launch_started = {"done": False}
    pre_launch_native_queries: list[int] = []
    post_launch_native_queries: list[int] = []
    desktop.on_start = on_start
    driver = _pywinauto.PywinautoWindowsDriver(app_path=edge_exe, backend_kind=backend, window_title_re="New tab - Microsoft Edge")
    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", list_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(driver, "_window_process_id", lookup_native_pid)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle in desktop.windows)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: desktop.active_handle)

    try:
        if binds:
            assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
            assert [event for event in desktop.events if event[0] == "connect"] == [("connect", {"handle": hwnd})]
        else:
            with pytest.raises(TimeoutError, match="No visible top-level window matched"):
                driver.launch_app(WindowsLaunchAppParams())
            assert not any(event[0] == "connect" for event in desktop.events)
        expected_pre = [existing.handle] if backend == "uia" and (not isinstance(reported_pid, int) or isinstance(reported_pid, bool) or reported_pid <= 0) else []
        assert pre_launch_native_queries == expected_pre
        assert post_launch_native_queries == ([hwnd] if queries_native_pid else [])
    finally:
        driver.close()

    assert desktop.processes[resident_pid]["alive"] is True
    assert existing.closed is False
    assert (hwnd in desktop.windows) is not binds


def test_pywinauto_driver_native_pid_fallback_does_not_authorize_keyboard_input_without_foreground(monkeypatch) -> None:
    from fsq_agent.drivers.windows import _pywinauto

    desktop = _make_fake_windows_desktop()
    edge_exe = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    resident_pid = desktop.add_process(edge_exe, pid=300)
    unrelated_pid = desktop.add_process(r"C:\Apps\Other\other.exe", pid=400)
    unrelated = desktop.add_window(unrelated_pid, "Other App", handle=800, active=True)
    hwnd = 701

    def on_start(d, _cmd: str) -> int:
        d.add_window(resident_pid, "New tab - Microsoft Edge", handle=hwnd, active=True)
        return d.add_process(edge_exe, pid=350, alive=False)

    def list_top_windows(**query: object) -> list:
        candidates = desktop.find_top_windows(**query)
        if query.get("handle") is not None:
            return candidates
        return [SimpleNamespace(handle=hwnd, visible=w.visible, process_id=0) if w.handle == hwnd else w for w in candidates]

    def lookup_native_pid(handle: int) -> int:
        desktop.events.append(("native_pid", handle))
        return desktop.windows[handle].process_id

    desktop.on_start = on_start
    driver = _pywinauto.PywinautoWindowsDriver(app_path=edge_exe, window_title_re="New tab - Microsoft Edge")
    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", list_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(driver, "_window_process_id", lookup_native_pid)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle in desktop.windows)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: desktop.active_handle)

    try:
        assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert [event for event in desktop.events if event[0] in {"native_pid", "connect"}] == [
            ("native_pid", hwnd),
            ("connect", {"handle": hwnd}),
        ]
        target = desktop.windows[hwnd]
        monkeypatch.setattr(target, "set_focus", lambda: desktop.events.append(("set_focus", hwnd)), raising=False)
        desktop.active_handle = unrelated.handle

        with pytest.raises(RuntimeError, match="Could not verify the Windows target or an owned popup as the foreground window"):
            driver.press_key(WindowsPressKeyParams(key="{F5}"))

        assert desktop.active_handle == unrelated.handle
        assert [event for event in desktop.events if event[0] in {"set_focus", "type_keys"}] == [("set_focus", hwnd)]
    finally:
        driver.close()


def test_pywinauto_driver_title_re_is_scoped_to_configured_executable_and_rebinds_after_splash(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    desktop = _make_fake_windows_desktop()
    stable_exe = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    canary_exe = r"C:\Users\Example\AppData\Local\Microsoft\Edge SxS\Application\msedge.exe"
    # Canary already open with overlapping '.*Edge' title
    canary_pid = desktop.add_process(canary_exe, pid=401)
    desktop.add_window(canary_pid, "Preview - Microsoft Edge Canary", handle=801, active=True)

    def on_start(d, _cmd: str) -> int:
        pid = d.add_process(stable_exe, pid=402)
        d.add_window(pid, "Splash - Microsoft Edge", handle=802, active=False)
        return pid

    desktop.on_start = on_start
    # Broad '.*Edge' matches both Canary and Stable titles, as in applications.windows.yaml
    driver = PywinautoWindowsDriver(app_path=stable_exe, window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    try:
        assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        driver.press_key(WindowsPressKeyParams(key="a"))
        # Splash window closes and main window opens under the same owned process
        desktop.windows[802].close()
        desktop.add_window(402, "Home - Microsoft Edge", handle=803, active=False)
        driver.press_key(WindowsPressKeyParams(key="b"))
        assert [e for e in desktop.events if e[0] == "type_keys"] == [
            ("type_keys", 802, 402, "a"),
            ("type_keys", 803, 402, "b"),
        ]
    finally:
        driver.close()

    assert desktop.processes[canary_pid]["alive"] is True
    assert desktop.processes[402]["alive"] is False


def test_pywinauto_driver_supports_application_frame_host_uwp_handoff_when_title_re_configured(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    desktop = _make_fake_windows_desktop()
    calc_exe = r"C:\Windows\System32\calc.exe"
    frame_host_exe = r"C:\Windows\System32\ApplicationFrameHost.exe"
    host_pid = desktop.add_process(frame_host_exe, pid=500)
    settings_win = desktop.add_window(host_pid, "Settings", handle=901, active=True)

    def on_start(d, _cmd: str) -> int:
        stub_pid = d.add_process(calc_exe, pid=501, alive=False)
        d.add_window(host_pid, "Calculator", handle=902, active=True)
        return stub_pid

    desktop.on_start = on_start
    driver = PywinautoWindowsDriver(app_path=calc_exe, window_title_re=r".*(?:Calculator|计算器).*")
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    try:
        assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        driver.press_key(WindowsPressKeyParams(key="1"))
        assert [e for e in desktop.events if e[0] == "type_keys"] == [("type_keys", 902, 500, "1")]
    finally:
        driver.close()

    # Shared ApplicationFrameHost.exe must NEVER be killed; only Calculator frame window (902) closes!
    assert desktop.processes[host_pid]["alive"] is True
    assert settings_win.closed is False
    assert 902 not in desktop.windows
    assert [e for e in desktop.events if e[0] == "kill_process"] == []


def test_pywinauto_driver_close_without_launch_performs_no_process_termination(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    desktop = _make_fake_windows_desktop()
    pid = desktop.add_process(r"C:\Windows\System32\notepad.exe", pid=600)
    desktop.add_window(pid, "Untitled - Notepad", handle=950, active=True)
    driver = PywinautoWindowsDriver(app_path=r"C:\Windows\System32\notepad.exe")
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    assert driver.context()["screen_size"] is None
    driver.close()

    assert desktop.processes[pid]["alive"] is True
    assert desktop.events == []


def test_pywinauto_driver_win32_backend_omits_uia_control_type_and_preserves_windows_app_path(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    desktop = _make_fake_windows_desktop()
    notepad_exe = r"C:\Windows\System32\notepad.exe"
    driver = PywinautoWindowsDriver(app_path=notepad_exe, backend_kind="win32")
    assert driver.app_path == notepad_exe

    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    try:
        result = driver.launch_app(WindowsLaunchAppParams())
        assert result["status"] == "passed"
        assert result["output"]["app_path"] == notepad_exe
        queries = [kwargs for kind, kwargs in desktop.events if kind == "find_top_windows"]
        assert queries
        assert all("control_type" not in kwargs for kwargs in queries)
    finally:
        driver.close()


def test_pywinauto_driver_windowless_resident_process_handoff_closes_new_window_without_killing_process(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    desktop = _make_fake_windows_desktop()
    canary_exe = r"C:\Users\Tester\AppData\Local\Microsoft\Edge SxS\Application\msedge.exe"
    resident_pid = desktop.add_process(canary_exe, pid=700)

    def on_start(d, cmd: str) -> int:
        launcher_pid = d.add_process(canary_exe, pid=701, alive=False)
        d.add_window(resident_pid, "New tab - Microsoft Edge Canary", handle=1701, active=True)
        return launcher_pid

    desktop.on_start = on_start
    driver = PywinautoWindowsDriver(app_path=canary_exe)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
    driver.close()

    assert desktop.processes[resident_pid]["alive"] is True
    assert 1701 not in desktop.windows
    assert [e for e in desktop.events if e[0] == "kill_process"] == []
    assert [e for e in desktop.events if e[0] == "close_window"] == [("close_window", 1701, resident_pid)]


def test_pywinauto_driver_minimized_pre_existing_window_is_treated_as_borrowed_on_restore(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    desktop = _make_fake_windows_desktop()
    edge_exe = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    resident_pid = desktop.add_process(edge_exe, pid=710)
    minimized_win = desktop.add_window(resident_pid, "Existing Tab - Microsoft Edge", handle=1710, visible=False)

    def on_start(d, cmd: str) -> int:
        launcher_pid = d.add_process(edge_exe, pid=711, alive=False)
        minimized_win.visible = True
        d.active_handle = minimized_win.handle
        return launcher_pid

    desktop.on_start = on_start
    driver = PywinautoWindowsDriver(app_path=edge_exe)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
    driver.close()

    assert desktop.processes[resident_pid]["alive"] is True
    assert minimized_win.closed is False
    assert [e for e in desktop.events if e[0] in ("kill_process", "close_window")] == []


def test_pywinauto_driver_async_handoff_waits_for_new_window_without_hijacking_visible_fsq_ui_edge(monkeypatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.drivers.windows import _pywinauto

    desktop = _make_fake_windows_desktop()
    edge_exe = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    resident_pid = desktop.add_process(edge_exe, pid=300)
    fsq_ui_win = desktop.add_window(
        resident_pid,
        "FSQ Control Plane and 1 more page - Work - Microsoft Edge",
        handle=700,
        visible=True,
        active=True,
    )
    poll_calls = {"count": 0}
    launched_state: dict[str, int] = {}

    def on_start(d, _cmd: str) -> int:
        # Launcher stub starts and is still handing off over IPC during initial polls; new window is not created yet.
        stub_pid = d.add_process(edge_exe, pid=350, alive=True)
        launched_state["stub_pid"] = stub_pid
        return stub_pid

    def list_top_windows(**query: object) -> list:
        if query.get("handle") is None and driver._launched:
            poll_calls["count"] += 1
            if poll_calls["count"] == 3:
                desktop.processes[launched_state["stub_pid"]]["alive"] = False
                desktop.add_window(resident_pid, "New tab - Microsoft Edge", handle=701, visible=True, active=True)
        return desktop.find_top_windows(**query)

    now = {"t": 100.0}

    def fake_sleep(seconds: float) -> None:
        now["t"] += seconds

    desktop.on_start = on_start
    driver = _pywinauto.PywinautoWindowsDriver(app_path=edge_exe, window_title_re=".*Edge")
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now["t"], sleep=fake_sleep))
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", list_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    try:
        result = driver.launch_app(WindowsLaunchAppParams())
        assert result["status"] == "passed"
        assert poll_calls["count"] == 3
        assert driver._bound_handle == 701
        driver.press_key(WindowsPressKeyParams(key="^l"))
        assert [e for e in desktop.events if e[0] == "type_keys"] == [("type_keys", 701, resident_pid, "^l")]
        assert fsq_ui_win.typed_keys == []
    finally:
        driver.close()

    assert fsq_ui_win.closed is False
    assert 700 in desktop.windows
    assert 701 not in desktop.windows


def test_pywinauto_driver_never_falls_back_to_already_visible_pre_launch_window_on_timeout(monkeypatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.drivers.windows import _pywinauto

    desktop = _make_fake_windows_desktop()
    edge_exe = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    resident_pid = desktop.add_process(edge_exe, pid=300)
    fsq_ui_win = desktop.add_window(
        resident_pid,
        "FSQ Control Plane - Microsoft Edge",
        handle=700,
        visible=True,
        active=True,
    )

    def on_start(d, _cmd: str) -> int:
        # Launcher exits without opening any new window while FSQ UI window was already visible pre-launch.
        return d.add_process(edge_exe, pid=350, alive=False)

    now = {"t": 100.0}

    def fake_sleep(seconds: float) -> None:
        now["t"] += seconds

    desktop.on_start = on_start
    driver = _pywinauto.PywinautoWindowsDriver(app_path=edge_exe, window_title_re=".*Edge")
    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now["t"], sleep=fake_sleep))
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    try:
        with pytest.raises(TimeoutError, match=r"Timed out after 2\.0 seconds resolving Windows main window"):
            driver.launch_app(WindowsLaunchAppParams())
        assert driver._bound_handle is None
        assert not any(e[0] == "connect" and e[1].get("handle") == 700 for e in desktop.events)
    finally:
        driver.close()

    assert fsq_ui_win.closed is False
    assert desktop.processes[resident_pid]["alive"] is True


@pytest.mark.parametrize(
    ("config_args", "extra_args", "expected_handle"),
    [
        (['--user-data-dir="C:\\Temp\\fsq-iso"', "--new-window"], None, 801),
        ([], ["--USER-DATA-DIR=C:\\Temp\\fsq-iso"], None),
        (["--New-Window"], None, None),
        (["--new-window"], None, 703),
        ([], ["--user-data-dir", "C:\\Temp\\fsq-iso"], None),
    ],
)
def test_pywinauto_driver_issue_86_isolated_or_new_window_flags_forbid_pre_existing_window_and_resident_pid(
    monkeypatch,
    config_args: list[str],
    extra_args: list[str] | None,
    expected_handle: int | None,
) -> None:
    from types import SimpleNamespace

    from fsq_agent.drivers.windows import _pywinauto

    desktop = _make_fake_windows_desktop()
    edge_exe = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    resident_pid = desktop.add_process(edge_exe, pid=300)
    # Minimized pre-existing window that even becomes visible mid-launch must STILL be rejected under isolated/new-window flags.
    minimized_existing = desktop.add_window(resident_pid, "Daily Profile - Microsoft Edge", handle=700, visible=False)
    polls = {"count": 0}
    isolated_state: dict[str, int] = {}
    has_user_data_dir = any("user-data-dir" in arg.lower() for arg in [*config_args, *(extra_args or [])])

    def on_start(d, _cmd: str) -> int:
        minimized_existing.visible = True
        # Even if resident_pid opens an unrelated new tab/window (handle 702) when --user-data-dir is requested, it must be rejected.
        if has_user_data_dir:
            d.add_window(resident_pid, "Resident Window - Microsoft Edge", handle=702, visible=True)
        elif expected_handle == 703:
            # Without --user-data-dir, --new-window allows a newly created post-launch handle in the resident process after handoff exit.
            d.add_window(resident_pid, "New Window - Microsoft Edge", handle=703, visible=True, active=True)
        launcher_alive = expected_handle == 801
        iso_pid = d.add_process(edge_exe, pid=450, alive=launcher_alive)
        isolated_state["pid"] = iso_pid
        return iso_pid

    def list_top_windows(**query: object) -> list:
        if query.get("handle") is None and driver._launched:
            polls["count"] += 1
            if expected_handle == 801 and polls["count"] == 3:
                desktop.add_window(isolated_state["pid"], "New tab - Microsoft Edge", handle=801, visible=True, active=True)
        return desktop.find_top_windows(**query)

    now = {"t": 200.0}

    def fake_sleep(seconds: float) -> None:
        now["t"] += seconds

    desktop.on_start = on_start
    driver = _pywinauto.PywinautoWindowsDriver(app_path=edge_exe, launch_args=config_args)
    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 1.5)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now["t"], sleep=fake_sleep))
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", list_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    try:
        if expected_handle is not None:
            res = driver.launch_app(WindowsLaunchAppParams(extra_args=extra_args))
            assert res["status"] == "passed"
            assert driver._bound_handle == expected_handle
        else:
            with pytest.raises(TimeoutError, match=r"Timed out after 1\.5 seconds resolving Windows main window"):
                driver.launch_app(WindowsLaunchAppParams(extra_args=extra_args))
            assert driver._bound_handle is None
            assert not any(e[0] == "connect" and e[1].get("handle") in {700, 702} for e in desktop.events)
    finally:
        driver.close()

    assert minimized_existing.closed is False
    assert desktop.processes[resident_pid]["alive"] is True


def test_pywinauto_driver_pre_launch_snapshot_uses_win32_pid_fallback_when_uia_pid_is_zero(monkeypatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.drivers.windows import _pywinauto

    desktop = _make_fake_windows_desktop()
    edge_exe = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    resident_pid = desktop.add_process(edge_exe, pid=300)
    existing = desktop.add_window(resident_pid, "Existing - Microsoft Edge", handle=700, visible=True, active=True)

    def on_start(d, _cmd: str) -> int:
        stub_pid = d.add_process(edge_exe, pid=350, alive=False)
        d.add_window(resident_pid, "New tab - Microsoft Edge", handle=701, visible=True, active=True)
        return stub_pid

    def list_top_windows(**query: object) -> list:
        raw = desktop.find_top_windows(**query)
        if query.get("handle") is not None:
            return raw
        return [SimpleNamespace(handle=w.handle, visible=w.visible, process_id=0) for w in raw]

    desktop.on_start = on_start
    driver = _pywinauto.PywinautoWindowsDriver(app_path=edge_exe)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", list_top_windows)
    # Simulate EnumProcesses unavailable so pre-launch matching_pids relies strictly on window enumeration + Win32 PID fallback.
    monkeypatch.setattr(driver, "_list_process_ids", list)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(driver, "_window_process_id", lambda hwnd: desktop.windows[hwnd].process_id if hwnd in desktop.windows else None)

    assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
    assert driver._bound_handle == 701
    assert driver._owns_process is False
    driver.close()

    assert desktop.processes[resident_pid]["alive"] is True
    assert existing.closed is False
    assert 701 not in desktop.windows


def test_pywinauto_driver_standalone_ui_snapshot_succeeds_without_configured_secrets() -> None:
    from fsq_agent.drivers.windows._pywinauto import PywinautoWindowsDriver
    from fsq_agent.models import WindowsUiSnapshotParams

    class FakeRect:
        left = 0
        top = 0
        right = 400
        bottom = 300

    class FakeElementInfo:
        control_type = "Window"
        name = "Demo Window"
        automation_id = "Main"
        class_name = "DemoWnd"
        runtime_id = (1, 2)
        rectangle = FakeRect()
        visible = True
        enabled = True

    class FakeWindow:
        element_info = FakeElementInfo()

        def window_text(self) -> str:
            return "Demo Window"

        def children(self) -> list:
            return []

    driver = PywinautoWindowsDriver()
    driver._resolve_main_window = lambda **_kwargs: FakeWindow()  # type: ignore[method-assign]
    try:
        snap = driver.ui_snapshot(WindowsUiSnapshotParams())
        assert snap["format"] == "xml"
        assert "Demo Window" in str(snap["xml"])
    finally:
        driver.close()


def test_pywinauto_driver_rebind_preserves_initial_binding_mode_and_restored_handle(monkeypatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.drivers.windows import _pywinauto

    # Case A: Post-launch splash closes after launcher exits -> must NOT fall back to a restored pre-launch handle.
    desktop = _make_fake_windows_desktop()
    app_exe = r"C:\Apps\Demo\demo.exe"
    resident_pid = desktop.add_process(app_exe, pid=300)
    restored_pre = desktop.add_window(resident_pid, "Restored Old", handle=700, visible=False)
    splash_state: dict[str, Any] = {}

    def on_start_splash(d, _cmd: str) -> int:
        restored_pre.visible = True
        splash_state["win"] = d.add_window(resident_pid, "Splash", handle=701, visible=True, active=True)
        return d.add_process(app_exe, pid=350, alive=False)

    now = {"t": 50.0}
    desktop.on_start = on_start_splash
    driver = _pywinauto.PywinautoWindowsDriver(app_path=app_exe)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now["t"], sleep=lambda s: now.__setitem__("t", now["t"] + s)))
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    try:
        assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert driver._bound_handle == 701
        splash_state["win"].closed = True
        desktop.windows.pop(701, None)
        now["t"] += 5.0
        with pytest.raises(RuntimeError, match="No visible top-level window matched"):
            driver._require_window()
    finally:
        driver.close()

    # Case B: Borrowed session rebinds only its originally borrowed handle, never another pre-existing handle.
    desktop2 = _make_fake_windows_desktop()
    res_pid2 = desktop2.add_process(app_exe, pid=400)
    borrowed_first = desktop2.add_window(res_pid2, "First Restored", handle=800, visible=False)
    other_pre = desktop2.add_window(res_pid2, "Other Restored", handle=801, visible=False)

    def on_start_borrow(d, _cmd: str) -> int:
        borrowed_first.visible = True
        other_pre.visible = True
        d.active_handle = borrowed_first.handle
        return d.add_process(app_exe, pid=450, alive=False)

    now2 = {"t": 100.0}
    desktop2.on_start = on_start_borrow
    driver2 = _pywinauto.PywinautoWindowsDriver(app_path=app_exe)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now2["t"], sleep=lambda s: now2.__setitem__("t", now2["t"] + s)))
    monkeypatch.setattr(driver2, "_application_cls", desktop2.make_app_cls)
    monkeypatch.setattr(driver2, "_list_top_windows", desktop2.find_top_windows)
    monkeypatch.setattr(driver2, "_list_process_ids", desktop2.list_pids)
    monkeypatch.setattr(driver2, "_process_executable_path", desktop2.process_executable)
    try:
        assert driver2.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert driver2._bound_handle == 800
        borrowed_first.closed = True
        desktop2.windows.pop(800, None)
        with pytest.raises(RuntimeError, match="No visible top-level window matched"):
            driver2._require_window()
        # Once a verified post-launch window opens, re-resolution switches to it cleanly and closes only that new handle.
        new_post = desktop2.add_window(res_pid2, "Replacement Post-Launch", handle=802, visible=True, active=True)
        rebound = driver2._require_window()
        assert rebound.handle == new_post.handle
        assert driver2._bound_handle == 802
    finally:
        driver2.close()
    assert other_pre.closed is False
    assert 802 not in desktop2.windows


def test_pywinauto_driver_pending_disabled_post_launch_window_blocks_borrowing_and_enforces_handoff_grace(monkeypatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.drivers.windows import _pywinauto

    desktop = _make_fake_windows_desktop()
    edge_exe = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    resident_pid = desktop.add_process(edge_exe, pid=300)
    restored_old = desktop.add_window(resident_pid, "Restored Old - Microsoft Edge", handle=700, visible=False)
    new_win_holder: dict[str, object] = {"ready": False}

    def on_start(d, _cmd: str) -> int:
        restored_old.visible = True
        d.add_window(resident_pid, "Initializing New - Microsoft Edge", handle=701, visible=True, active=True)
        return d.add_process(edge_exe, pid=350, alive=False)

    now = {"t": 10.0}

    def fake_sleep(seconds: float) -> None:
        now["t"] += seconds
        if now["t"] >= 12.4:
            new_win_holder["ready"] = True

    desktop.on_start = on_start
    driver = _pywinauto.PywinautoWindowsDriver(app_path=edge_exe)
    orig_try_connect = driver._try_connect_window_handle

    def gated_try_connect(app_cls, handle: int, *, wait_for: str):
        if handle == 701 and not new_win_holder["ready"]:
            return None
        return orig_try_connect(app_cls, handle, wait_for=wait_for)

    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now["t"], sleep=fake_sleep))
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(driver, "_try_connect_window_handle", gated_try_connect)

    try:
        assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert driver._bound_handle == 701
    finally:
        driver.close()

    # Case B: Hidden newly created post-launch HWND (visible=False initially) also blocks borrowing restored pre-launch handle.
    desktop_hidden = _make_fake_windows_desktop()
    res_hidden = desktop_hidden.add_process(edge_exe, pid=310)
    restored_hidden_case = desktop_hidden.add_window(res_hidden, "Restored Old - Microsoft Edge", handle=710, visible=False)
    hidden_new_holder: dict[str, Any] = {}

    def on_start_hidden(d, _cmd: str) -> int:
        restored_hidden_case.visible = True
        hidden_new_holder["win"] = d.add_window(res_hidden, "Hidden Initializing - Microsoft Edge", handle=711, visible=False)
        return d.add_process(edge_exe, pid=360, alive=False)

    now_hidden = {"t": 20.0}

    def sleep_hidden(seconds: float) -> None:
        now_hidden["t"] += seconds
        if now_hidden["t"] >= 22.4:
            hidden_new_holder["win"].visible = True
            desktop_hidden.active_handle = 711

    desktop_hidden.on_start = on_start_hidden
    driver_hidden = _pywinauto.PywinautoWindowsDriver(app_path=edge_exe)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now_hidden["t"], sleep=sleep_hidden))
    monkeypatch.setattr(driver_hidden, "_application_cls", desktop_hidden.make_app_cls)
    monkeypatch.setattr(driver_hidden, "_list_top_windows", desktop_hidden.find_top_windows)
    monkeypatch.setattr(driver_hidden, "_list_process_ids", desktop_hidden.list_pids)
    monkeypatch.setattr(driver_hidden, "_process_executable_path", desktop_hidden.process_executable)
    monkeypatch.setattr(driver_hidden, "_is_win32_window", lambda handle: handle in desktop_hidden.windows)
    monkeypatch.setattr(driver_hidden, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver_hidden, "_is_win32_window_visible", lambda handle: bool(desktop_hidden.windows[handle].visible))
    monkeypatch.setattr(driver_hidden, "_foreground_window_handle", lambda: desktop_hidden.active_handle)
    try:
        assert driver_hidden.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert driver_hidden._bound_handle == 711
    finally:
        driver_hidden.close()

    # Case C: Failed process enumeration + pywinauto is_process_running() returning False on OpenProcess PermissionError must NOT authorize borrowing.
    desktop_alive = _make_fake_windows_desktop()
    res_alive = desktop_alive.add_process(edge_exe, pid=500)
    restored_alive = desktop_alive.add_window(res_alive, "Restored Old - Microsoft Edge", handle=900, visible=False)

    def on_start_alive(d, _cmd: str) -> int:
        restored_alive.visible = True
        return d.add_process(edge_exe, pid=550, alive=True, accessible=False)

    base_app_cls = desktop_alive.make_app_cls()

    class AccessDeniedApp(base_app_cls):  # type: ignore[valid-type, misc]
        def is_process_running(self) -> bool:
            # Mirrors pywinauto returning False when OpenProcess raises AccessDenied.
            return False

    now_alive = {"t": 50.0}
    desktop_alive.on_start = on_start_alive
    driver_alive = _pywinauto.PywinautoWindowsDriver(app_path=edge_exe)
    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now_alive["t"], sleep=lambda s: now_alive.__setitem__("t", now_alive["t"] + s)))
    monkeypatch.setattr(driver_alive, "_application_cls", lambda: AccessDeniedApp)
    monkeypatch.setattr(driver_alive, "_list_top_windows", desktop_alive.find_top_windows)
    monkeypatch.setattr(driver_alive, "_list_process_ids", list)
    monkeypatch.setattr(driver_alive, "_query_win32_process_exited", lambda _pid: None)
    monkeypatch.setattr(driver_alive, "_process_executable_path", desktop_alive.process_executable)
    try:
        with pytest.raises(TimeoutError):
            driver_alive.launch_app(WindowsLaunchAppParams())
        assert driver_alive._bound_handle is None
    finally:
        driver_alive.close()


def test_pywinauto_driver_isolated_profile_rejects_host_frame_backed_by_resident_pid(monkeypatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.drivers.windows import _pywinauto

    desktop = _make_fake_windows_desktop()
    app_exe = r"C:\Apps\HostedBrowser\browser.exe"
    helper_exe = r"C:\Apps\HostedBrowser\helper.exe"
    host_exe = r"C:\Windows\System32\ApplicationFrameHost.exe"
    resident_pid = desktop.add_process(app_exe, pid=300)
    host_pid = desktop.add_process(host_exe, pid=600)
    post_launch_helper_Holder: dict[str, int] = {}

    def on_start(d, _cmd: str) -> int:
        # Frame 950 has resident_pid (whose path becomes unreadable post-launch) AND an unrelated new helper child PID:
        # neither matched_new_pid nor title_fallback may admit it!
        desktop.processes[resident_pid]["accessible"] = False
        post_launch_helper_Holder["pid"] = d.add_process(helper_exe, pid=610, alive=True)
        d.add_window(host_pid, "Hosted Browser", handle=950, visible=True, active=True)
        return d.add_process(app_exe, pid=450, alive=True)

    now = {"t": 10.0}
    desktop.on_start = on_start
    driver = _pywinauto.PywinautoWindowsDriver(
        app_path=app_exe,
        window_title_re=".*Hosted Browser.*",
        launch_args=["--user-data-dir=C:\\Temp\\iso"],
    )
    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now["t"], sleep=lambda s: now.__setitem__("t", now["t"] + s)))
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(
        driver,
        "_host_frame_core_window_pids",
        lambda hwnd: [resident_pid, post_launch_helper_Holder["pid"]] if hwnd == 950 else [],
    )
    try:
        with pytest.raises(TimeoutError):
            driver.launch_app(WindowsLaunchAppParams())
        assert driver._bound_handle is None
    finally:
        driver.close()

    # Inverse transition: pre-launch resident PID path unreadable during snapshot (only in _pre_existing_all_pids),
    # then readable during launch — must STILL be rejected for both direct and host-frame windows under --user-data-dir.
    desktop_inv = _make_fake_windows_desktop()
    inv_res_pid = desktop_inv.add_process(app_exe, pid=305, accessible=False)
    inv_host_pid = desktop_inv.add_process(host_exe, pid=605)

    def on_start_inv(d, _cmd: str) -> int:
        desktop_inv.processes[inv_res_pid]["accessible"] = True
        d.add_window(inv_res_pid, "Hosted Browser Direct", handle=951, visible=True, active=True)
        d.add_window(inv_host_pid, "Hosted Browser Frame", handle=952, visible=True, active=True)
        return d.add_process(app_exe, pid=455, alive=True)

    now_inv = {"t": 20.0}
    desktop_inv.on_start = on_start_inv
    driver_inv = _pywinauto.PywinautoWindowsDriver(
        app_path=app_exe,
        window_title_re=".*Hosted Browser.*",
        launch_args=["--user-data-dir=C:\\Temp\\iso"],
    )
    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now_inv["t"], sleep=lambda s: now_inv.__setitem__("t", now_inv["t"] + s)))
    monkeypatch.setattr(driver_inv, "_application_cls", desktop_inv.make_app_cls)
    monkeypatch.setattr(driver_inv, "_list_top_windows", desktop_inv.find_top_windows)
    monkeypatch.setattr(driver_inv, "_list_process_ids", desktop_inv.list_pids)
    monkeypatch.setattr(driver_inv, "_process_executable_path", desktop_inv.process_executable)
    monkeypatch.setattr(driver_inv, "_host_frame_core_window_pids", lambda hwnd: [inv_res_pid] if hwnd == 952 else [])
    try:
        with pytest.raises(TimeoutError):
            driver_inv.launch_app(WindowsLaunchAppParams())
        assert driver_inv._bound_handle is None
    finally:
        driver_inv.close()


def test_pywinauto_driver_multi_candidate_nonblocking_probe_and_direct_priority(monkeypatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.drivers.windows import _pywinauto

    app_exe = r"C:\Apps\Demo\demo.exe"

    # 1. A ready candidate behind 4 unready candidates is reached on the very first pass without blocking.
    desktop_ready = _make_fake_windows_desktop()
    now_ready = {"t": 200.0}
    probed_handles: list[int] = []

    def on_start_ready(d, _cmd: str) -> int:
        pid = d.add_process(app_exe, pid=360, alive=True)
        for idx in range(5):
            d.add_window(pid, f"Direct Candidate {idx}", handle=920 + idx, visible=True, active=(idx == 4))
        return pid

    desktop_ready.on_start = on_start_ready
    driver_ready = _pywinauto.PywinautoWindowsDriver(app_path=app_exe)
    orig_ready_connect = driver_ready._try_connect_window_handle

    def unready_prefix_connect(app_cls, handle: int, *, wait_for: str):
        probed_handles.append(handle)
        if handle < 924:
            return None
        return orig_ready_connect(app_cls, handle, wait_for=wait_for)

    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 4.0)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now_ready["t"], sleep=lambda s: now_ready.__setitem__("t", round(now_ready["t"] + s, 6))))
    monkeypatch.setattr(driver_ready, "_application_cls", desktop_ready.make_app_cls)
    monkeypatch.setattr(driver_ready, "_list_top_windows", desktop_ready.find_top_windows)
    monkeypatch.setattr(driver_ready, "_list_process_ids", desktop_ready.list_pids)
    monkeypatch.setattr(driver_ready, "_process_executable_path", desktop_ready.process_executable)
    monkeypatch.setattr(driver_ready, "_try_connect_window_handle", unready_prefix_connect)
    try:
        assert driver_ready.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert driver_ready._bound_handle == 924
        assert probed_handles == [920, 921, 922, 923, 924]
        assert now_ready["t"] == 200.0
    finally:
        driver_ready.close()

    # 2. Direct window appearing during host_frame probe still takes priority over host_frame fallback.
    desktop_prio = _make_fake_windows_desktop()
    host_exe = r"C:\Windows\System32\ApplicationFrameHost.exe"
    prio_host_pid = desktop_prio.add_process(host_exe, pid=630)
    now_prio = {"t": 300.0}
    prio_state: dict[str, Any] = {"pid": 0, "hidden_direct": None}

    def on_start_prio(d, _cmd: str) -> int:
        pid = d.add_process(app_exe, pid=370, alive=True)
        prio_state["pid"] = pid
        prio_state["hidden_direct"] = d.add_window(pid, "Direct Main", handle=940, visible=False, active=False)
        d.add_window(prio_host_pid, "Fallback Hosted Window", handle=949, visible=True, active=True)
        return pid

    desktop_prio.on_start = on_start_prio
    driver_prio = _pywinauto.PywinautoWindowsDriver(app_path=app_exe)
    orig_prio_connect = driver_prio._try_connect_window_handle

    def prio_connect(app_cls, handle: int, *, wait_for: str):
        if handle == 949:
            prio_state["hidden_direct"].visible = True
            desktop_prio.active_handle = 940
        return orig_prio_connect(app_cls, handle, wait_for=wait_for)

    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 3.0)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now_prio["t"], sleep=lambda s: now_prio.__setitem__("t", round(now_prio["t"] + s, 6))))
    monkeypatch.setattr(driver_prio, "_application_cls", desktop_prio.make_app_cls)
    monkeypatch.setattr(driver_prio, "_list_top_windows", desktop_prio.find_top_windows)
    monkeypatch.setattr(driver_prio, "_list_process_ids", desktop_prio.list_pids)
    monkeypatch.setattr(driver_prio, "_process_executable_path", desktop_prio.process_executable)
    monkeypatch.setattr(driver_prio, "_host_frame_core_window_pids", lambda hwnd: [370] if hwnd == 949 else [])
    monkeypatch.setattr(driver_prio, "_try_connect_window_handle", prio_connect)
    try:
        assert driver_prio.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert driver_prio._bound_handle == 940
        assert driver_prio._owns_process is True
    finally:
        driver_prio.close()


def test_pywinauto_driver_win32_backend_binds_newly_launched_minimized_window_and_restores(monkeypatch) -> None:
    from fsq_agent.drivers.windows import _pywinauto

    desktop = _make_fake_windows_desktop()
    app_exe = r"C:\Apps\Demo\win32_min.exe"
    iconic_state = {"iconic": True}

    def on_start(d, _cmd: str) -> int:
        pid = d.add_process(app_exe, pid=380, alive=True)
        d.add_window(pid, "Minimized Win32 Launch", handle=980, visible=True, active=True)
        return pid

    def restore_win(hwnd: int, *, activate: bool = True) -> None:
        assert hwnd == 980
        iconic_state["iconic"] = False
        desktop.active_handle = 980

    desktop.on_start = on_start
    driver = _pywinauto.PywinautoWindowsDriver(app_path=app_exe, backend_kind="win32")
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == 980)
    monkeypatch.setattr(driver, "_is_win32_window_visible", lambda handle: handle == 980)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda handle: handle == 980 and iconic_state["iconic"])
    monkeypatch.setattr(driver, "_restore_window", restore_win)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: desktop.active_handle)
    try:
        assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert driver._bound_handle == 980
        assert iconic_state["iconic"] is False
    finally:
        driver.close()


def test_pywinauto_driver_try_connect_window_handle_nonblocking_and_preserves_window_specification(monkeypatch) -> None:
    import time as real_time
    from concurrent.futures import ThreadPoolExecutor

    pywinauto_app = pytest.importorskip("pywinauto.application")
    pywinauto_fw = pytest.importorskip("pywinauto.findwindows")

    class _FakeElemInfo:
        def __init__(self, handle: int) -> None:
            self.handle = handle
            self.process_id = 4242

    class _FakeWrapper:
        def __init__(self, handle: int, *, visible: bool = True, enabled: bool = True) -> None:
            self.element_info = _FakeElemInfo(handle)
            self._visible = visible
            self._enabled = enabled

        def is_visible(self) -> bool:
            return self._visible

        def is_enabled(self) -> bool:
            return self._enabled

    def fake_find_element(**kwargs: Any):
        target_handle = kwargs.get("handle")
        if target_handle == 7777:
            raise pywinauto_fw.ElementNotFoundError({"handle": 7777})
        if target_handle == 8888:
            real_time.sleep(0.35)
            raise pywinauto_fw.ElementNotFoundError({"handle": 8888})
        return _FakeElemInfo(int(target_handle or 9999))

    class _NativeSpecApp:
        def __init__(self, backend: str = "uia") -> None:
            self.backend_name = backend
            self.process = 4242

        def connect(self, **_kwargs: Any) -> "_NativeSpecApp":
            return self

        def window(self, **kwargs: Any):
            spec = pywinauto_app.WindowSpecification({"handle": kwargs["handle"], "backend": self.backend_name})
            monkeypatch.setattr(spec.backend, "generic_wrapper_class", lambda elem: _FakeWrapper(elem.handle))
            return spec

    monkeypatch.setattr(pywinauto_fw, "find_element", fake_find_element)

    from fsq_agent.drivers.windows._pywinauto import PywinautoWindowsDriver

    driver_fast = PywinautoWindowsDriver(app_path=r"C:\Apps\Demo\demo.exe")
    driver_slow = PywinautoWindowsDriver(app_path=r"C:\Apps\Demo\demo.exe")
    try:
        # 1. Concurrent lock-free execution: slow probe on driver_slow (0.35s) must NOT block non-blocking probe on driver_fast.
        with ThreadPoolExecutor(max_workers=2) as pool:
            slow_future = pool.submit(
                driver_slow._try_connect_window_handle,
                _NativeSpecApp,
                8888,
                wait_for="exists visible enabled",
            )
            real_time.sleep(0.03)
            started = real_time.monotonic()
            fast_result = driver_fast._try_connect_window_handle(
                _NativeSpecApp,
                7777,
                wait_for="exists visible enabled",
            )
            fast_elapsed = real_time.monotonic() - started
            assert fast_result is None
            assert fast_elapsed < 0.15
            assert slow_future.result() is None

        # 2. Successful bind returns a WindowSpecification (preserving .child_window(...) for locator lookup).
        ok = driver_fast._try_connect_window_handle(
            _NativeSpecApp,
            9999,
            wait_for="exists visible enabled",
        )
        assert ok is not None
        _conn, bound_spec = ok
        assert isinstance(bound_spec, pywinauto_app.WindowSpecification)
        child_spec = driver_fast._child_window(window=bound_spec, auto_id="SearchBox", control_type="Edit")
        assert isinstance(child_spec, pywinauto_app.WindowSpecification)

        # 3. Title-re WindowSpecification on a hidden/minimized window does NOT fall into pywinauto's 5s wrapper_object() wait.
        hidden_calls: list[dict[str, Any]] = []

        def hidden_title_find_element(**kwargs: Any):
            hidden_calls.append(dict(kwargs))
            if kwargs.get("visible_only", True):
                raise pywinauto_fw.ElementNotFoundError(kwargs)
            return _FakeElemInfo(5555)

        monkeypatch.setattr(pywinauto_fw, "find_element", hidden_title_find_element)
        title_spec = pywinauto_app.WindowSpecification({"title_re": ".*Hidden.*", "backend": "uia"})
        monkeypatch.setattr(title_spec.backend, "generic_wrapper_class", lambda elem: _FakeWrapper(elem.handle, visible=False, enabled=True))
        started_hidden = real_time.monotonic()
        with pytest.raises(pywinauto_fw.ElementNotFoundError):
            driver_fast._check_window_ready(title_spec, "exists visible")
        assert real_time.monotonic() - started_hidden < 0.2
        assert len(hidden_calls) == 1

        # Non-visible wait_for ("exists enabled") sets visible_only=False and succeeds without blocking.
        driver_fast._check_window_ready(title_spec, "exists enabled")
        assert hidden_calls[-1]["visible_only"] is False

        # 4. _extract_window_handle on a WindowSpecification must never trigger pywinauto's 5s __getattribute__ lookup.
        handle_spec = pywinauto_app.WindowSpecification({"handle": 99999999, "backend": "win32"})
        started_extract = real_time.monotonic()
        assert driver_fast._extract_window_handle(handle_spec) == 99999999
        assert real_time.monotonic() - started_extract < 0.2

        started_missing = real_time.monotonic()
        assert driver_fast._extract_window_handle(title_spec) is None
        assert real_time.monotonic() - started_missing < 0.2
    finally:
        driver_fast.close()
        driver_slow.close()


def test_pywinauto_driver_cleanup_surfaces_disposal_failure_and_keeps_executor_clean(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    desktop = _make_fake_windows_desktop()
    notepad_exe = r"C:\Windows\System32\notepad.exe"
    driver = PywinautoWindowsDriver(app_path=notepad_exe)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.list_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)

    assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
    desktop.kill_error = RuntimeError("TerminateProcess access denied")

    with pytest.raises(RuntimeError, match="TerminateProcess access denied"):
        driver.close()

    assert driver._executor is None


def test_normalize_windows_executable_path_expands_percent_vars_and_normalizes_separators(monkeypatch) -> None:
    from fsq_agent.drivers.windows._pywinauto import _normalize_windows_executable_path

    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\Tester\AppData\Local")
    normalized = _normalize_windows_executable_path('"%LOCALAPPDATA%/Microsoft/Edge SxS/Application\\MSEDGE.EXE"')
    assert normalized == r"c:\users\tester\appdata\local\microsoft\edge sxs\application\msedge.exe"


def test_pywinauto_driver_resolves_window_on_every_use() -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    windows = iter([object(), object()])
    driver = PywinautoWindowsDriver()
    driver._resolve_main_window = lambda **kwargs: next(windows)  # type: ignore[method-assign]

    first = driver._require_window()  # type: ignore[attr-defined]
    second = driver._require_window()  # type: ignore[attr-defined]

    assert first is not second
    assert not hasattr(driver, "_window")


def test_pywinauto_driver_context_tolerates_window_closed_after_resolution() -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    class ClosedWindow:
        def rectangle(self) -> object:
            raise RuntimeError("window is closed")

    driver = PywinautoWindowsDriver()
    driver._resolve_main_window = lambda **kwargs: ClosedWindow()  # type: ignore[method-assign]

    context = driver.context()

    assert context["screen_size"] is None


def test_pywinauto_driver_title_never_retries_as_regex(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    clicked = []

    def child_window(**query):
        return SimpleNamespace(
            exists=lambda: query.get("title") == "Progress.*" or "title_re" in query,
            wrapper_object=lambda: SimpleNamespace(click_input=lambda **_: clicked.append(True)),
        )

    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_require_window", lambda: SimpleNamespace(child_window=child_window))
    try:
        assert driver.click_on(WindowsClickOnParams(locator={"title": "Progress.*"}))["status"] == "passed"
        with pytest.raises(LookupError, match="Windows control was not found"):
            driver.click_on(WindowsClickOnParams(locator={"title": "Prog.*"}))
        assert clicked == [True]
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("pattern", "index", "clicked_title"),
    [
        (r"9%$", None, "Job progress 39%"),
        (r"progress \d+%", 1, "Job progress 27%"),
        (r"progress \d+%", 2, "Job progress 39%"),
        (r"progress \d+%", None, None),
        (r"progress \d+%", 3, None),
        (r"19%$", None, None),
        (r"^progress \d+%$", None, None),
    ],
    ids=["substring", "first-visible", "second-visible", "ambiguous", "out-of-range", "hidden-only", "anchored-no-match"],
)
def test_windows_title_re_yaml_reaches_driver_through_step_runner(monkeypatch, tmp_path, pattern, index, clicked_title) -> None:
    from fsq_agent._capability_bootstrap import build_capability_registry
    from fsq_agent.case_dsl import FsqCaseLoader, FsqExecutableStepAdapter
    from fsq_agent.drivers.windows._pywinauto import PywinautoWindowsDriver
    from fsq_agent.models import PostActionDelaySettings

    clicked = []

    def control(title, *, visible=True):
        return SimpleNamespace(window_text=lambda: title, is_visible=lambda: visible, click_input=lambda **_: clicked.append(title))

    hidden = control("Job progress 19%", visible=False)
    root = SimpleNamespace(descendants=lambda: [hidden, control("Job progress 27%"), control("Job progress 39%")])
    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_require_window", lambda: SimpleNamespace(wrapper_object=lambda: root))
    monkeypatch.setattr(driver, "screenshot", _valid_png_bytes)
    registry = build_capability_registry(platform="windows")
    source = f"schemaVersion: fsq.ai-test/v1\nname: progress\nplatform: windows\n---\n- clickOn:\n    locator:\n      title_re: '{pattern}'\n"
    if index is not None:
        source += f"      index: {index}\n"
    case = FsqCaseLoader().load_text(source, tmp_path / "progress.fsq.yaml")
    (step,) = FsqExecutableStepAdapter(registry.snapshot()).to_executable_steps(case)
    harness = WindowsHarness(driver=driver, artifact_store=ArtifactStore(run_dir=tmp_path / "run"))
    try:
        runner = StepRunner(harness, capability_registry=registry, post_action_delay_seconds=PostActionDelaySettings(platform=0))
        result = runner.run_step("progress-run", step)
        if clicked_title is None:
            assert result.status == "failed"
            assert result.failure_category == "target_resolution_error"
            assert clicked == []
        else:
            assert result.status == "passed", result
            assert clicked == [clicked_title]
            replay = runner.last_capability_execution_result
            assert replay is not None
            assert replay.safe_replay_params["locator"]["title_re"] == pattern
    finally:
        harness.close()


@pytest.mark.parametrize(
    ("overrides", "third_title", "category", "actual_order"),
    [
        ({"direction": "horizontal"}, None, None, [0, 1]),
        ({}, None, "assertion_error", [1, 0]),
        ({"expected_order": [1, 0]}, None, None, [1, 0]),
        ({"tolerance": 20}, None, None, [1, 0]),
        ({"tolerance": 19}, None, "assertion_error", [1, 0]),
        ({"direction": "horizontal"}, "Missing", "target_resolution_error", [0, 1]),
        ({"direction": "horizontal", "require_all": False}, "Missing", None, [0, 1]),
        ({"direction": "horizontal", "require_all": False}, "Apple", "target_resolution_error", [0]),
        ({"direction": "horizontal", "require_all": False}, "same-control", "target_resolution_error", [0, 1]),
        ({"direction": "horizontal", "require_all": False}, "unknown-identity", "target_resolution_error", [0, 1]),
        ({"direction": "horizontal"}, "unknown-identity", None, [0, 1]),
        ({"direction": "horizontal", "require_all": False}, "repeated-reference", "assertion_error", [0, 2, 1]),
        ({"direction": "horizontal"}, "indexed-child", None, [0, 1]),
        ({"direction": "horizontal"}, "ambiguous-parent", "target_resolution_error", []),
        ({"direction": "horizontal"}, "Invalid", "target_resolution_error", [0, 1]),
    ],
)
def test_windows_elements_order_uses_live_scoped_bounds(monkeypatch, overrides, third_title, category, actual_order) -> None:
    from fsq_agent.drivers.windows import _pywinauto
    from fsq_agent.drivers.windows._pywinauto import PywinautoWindowsDriver

    monkeypatch.setattr(_pywinauto, "_ASSERT_ELEMENTS_ORDER_WAIT_SECONDS", 0.0)

    def control(title, x, y, *, visible=True, width=10, runtime_id=(1, 1)):
        return SimpleNamespace(
            element_info=SimpleNamespace(runtime_id=runtime_id),
            window_text=lambda: title,
            is_visible=lambda: visible,
            rectangle=lambda: SimpleNamespace(left=x, top=y, right=x + width, bottom=y + 10),
        )

    children = [
        control("Apple - current title", 40, 0),
        control("BBC Home", 200, 0, visible=False),
        control("BBC Home", 0, 20, runtime_id=(1, 2)),
        control("Invalid", 100, 0, width=0),
    ]

    def descendants(title=None):
        # Native UIA name filtering would not match the titles read from these controls.
        return children if title is None else []

    pane = SimpleNamespace(is_visible=lambda: True, window_text=lambda: "Tabs", descendants=descendants)
    panes = [pane]
    if third_title == "ambiguous-parent":
        panes.append(SimpleNamespace(is_visible=lambda: True, window_text=lambda: "Tabs"))
    root = SimpleNamespace(descendants=lambda title=None: panes if title is None else [])
    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_require_window", lambda: root)
    harness = WindowsHarness(driver=driver)
    elements = [{"locator": {"title": "BBC Home", "parent_title": "Tabs"}}, {"locator": {"title_re": "^Apple", "parent_title": "Tabs"}}]
    if third_title == "Apple":
        children.append(control("Apple - duplicate", 80, 0))
    elif third_title == "same-control":
        children.append(control("BBC alternate title", 0, 20, runtime_id=(1, 2)))
        elements[1] = {"locator": {"title": "BBC alternate title", "parent_title": "Tabs"}}
    elif third_title == "unknown-identity":
        children[0].element_info.runtime_id = 0
    elif third_title == "repeated-reference":
        elements.append(elements[0])
    elif third_title in {"indexed-child", "ambiguous-parent"}:
        children.insert(0, control("Apple - hidden", -80, 0, visible=False))
        children.append(control("Apple - duplicate", -20, 0))
        elements[1]["locator"]["index"] = 1
    elif third_title is not None:
        elements.append({"locator": {"title": third_title, "parent_title": "Tabs"}})
    step = ExecutableStep(step_id="order", kind="assertion", action_name="assertElementsOrder", params={"elements": elements, **overrides})
    try:
        result = harness.invoke_action(step, HarnessContext(platform="windows"))
    finally:
        harness.close()
    assert result.status == ("passed" if category is None else "failed")
    assert result.failure_category == category
    assert result.output["actual_order"] == actual_order


def test_pywinauto_driver_control_returns_wrapper_for_exact_match() -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    wrapper = object()

    class ExactControl:
        def exists(self) -> bool:
            return True

        def wrapper_object(self) -> object:
            return wrapper

    class FakeWindow:
        def child_window(self, **kwargs: object) -> ExactControl:
            return ExactControl()

    driver = PywinautoWindowsDriver()
    driver._resolve_main_window = lambda **kwargs: FakeWindow()  # type: ignore[method-assign]

    control = driver._control_from_kwargs({"automation_id": "15"})  # type: ignore[attr-defined]

    assert control is wrapper


def test_pywinauto_driver_control_raises_without_title_match(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver
    from fsq_agent.drivers.windows import _pywinauto

    class MissingControl:
        def exists(self) -> bool:
            return False

    class FakeWindow:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        def child_window(self, **kwargs: object) -> MissingControl:
            self.calls.append(kwargs)
            return MissingControl()

    now = 0.0

    def _sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    window = FakeWindow()
    driver = PywinautoWindowsDriver()
    driver._resolve_main_window = lambda **kwargs: window  # type: ignore[method-assign]
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))

    with pytest.raises(
        LookupError,
        match=r'Windows control was not found\. query_dict=\{"auto_id": "15", "found_index": 0\}',
    ):
        driver._control_from_kwargs({"automation_id": "15"})  # type: ignore[attr-defined]

    assert window.calls
    assert all(call == {"auto_id": "15", "found_index": 0} for call in window.calls)


def test_pywinauto_driver_hover_and_scroll_use_control_center(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    class Rectangle:
        def mid_point(self) -> tuple[int, int]:
            return (120, 80)

    class Wrapper:
        def rectangle(self) -> Rectangle:
            return Rectangle()

    class FakeMouse:
        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        def move(self, *, coords: tuple[int, int]) -> None:
            self.calls.append(("move", coords))

        def scroll(self, *, coords: tuple[int, int], wheel_dist: int) -> None:
            self.calls.append(("scroll", {"coords": coords, "wheel_dist": wheel_dist}))

    mouse = FakeMouse()
    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_control", lambda params: Wrapper())
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)

    hover_result = driver.hover_on(WindowsHoverOnParams(target="Hover Save", locator={"title": "Save"}))
    scroll_result = driver.scroll_on(WindowsScrollOnParams(target="Scroll results", locator={"title": "Results"}, wheel_dist=-5))

    assert hover_result["status"] == "passed"
    assert scroll_result["status"] == "passed"
    assert mouse.calls == [
        ("move", (120, 80)),
        ("scroll", {"coords": (120, 80), "wheel_dist": -5}),
    ]


def test_pywinauto_driver_mouse_target_does_not_participate_in_lookup(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    class Rectangle:
        def mid_point(self) -> tuple[int, int]:
            return (10, 20)

    class Wrapper:
        def rectangle(self) -> Rectangle:
            return Rectangle()

    class FakeMouse:
        def move(self, *, coords: tuple[int, int]) -> None:
            pass

        def scroll(self, *, coords: tuple[int, int], wheel_dist: int) -> None:
            pass

    queries: list[dict[str, object]] = []
    driver = PywinautoWindowsDriver()

    def resolve(locator: dict[str, object]) -> Wrapper:
        queries.append(locator)
        return Wrapper()

    monkeypatch.setattr(driver, "_control_from_kwargs", resolve)
    monkeypatch.setattr(driver, "_mouse_module", FakeMouse)

    driver.hover_on(WindowsHoverOnParams(target="Do not search this text", locator={"automation_id": "Save"}))
    driver.scroll_on(WindowsScrollOnParams(target="Also not a query", locator={"control_type": "List"}, wheel_dist=-1))

    assert queries == [{"automation_id": "Save"}, {"control_type": "List"}]


def test_pywinauto_driver_drag_to_offset_moves_and_releases(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    class FakeMouse:
        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        def press(self, *, coords: tuple[int, int], button: str) -> None:
            self.calls.append(("press", {"coords": coords, "button": button}))

        def move(self, *, coords: tuple[int, int]) -> None:
            self.calls.append(("move", coords))

        def release(self, *, coords: tuple[int, int], button: str) -> None:
            self.calls.append(("release", {"coords": coords, "button": button}))

    mouse = FakeMouse()
    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)

    result = driver.drag_to(
        WindowsDragToParams(
            target="Move item",
            source={"point": {"x": 10, "y": 20}},
            destination={"offset": {"x": 30, "y": 0}},
            mouse_button="right",
        )
    )

    assert result["status"] == "passed"
    assert mouse.calls[0] == ("press", {"coords": (10, 20), "button": "right"})
    assert mouse.calls[-1] == ("release", {"coords": (40, 20), "button": "right"})
    assert ("move", (40, 20)) in mouse.calls


@pytest.mark.parametrize(
    ("source", "destination", "expected_start", "expected_end"),
    [
        ({"locator": {"automation_id": "Source"}}, {"locator": {"automation_id": "Target"}}, (10, 20), (70, 80)),
        ({"locator": {"automation_id": "Source"}}, {"point": {"x": 50, "y": 60}}, (10, 20), (50, 60)),
        ({"point": {"x": 30, "y": 40}}, {"locator": {"automation_id": "Target"}}, (30, 40), (70, 80)),
        ({"point": {"x": 30, "y": 40}}, {"point": {"x": 50, "y": 60}}, (30, 40), (50, 60)),
    ],
)
def test_pywinauto_driver_drag_supports_locator_and_point_endpoints(
    source: dict[str, object],
    destination: dict[str, object],
    expected_start: tuple[int, int],
    expected_end: tuple[int, int],
    monkeypatch,
) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    class Rectangle:
        def __init__(self, point: tuple[int, int]) -> None:
            self.point = point

        def mid_point(self) -> tuple[int, int]:
            return self.point

    class Wrapper:
        def __init__(self, point: tuple[int, int]) -> None:
            self.point = point

        def rectangle(self) -> Rectangle:
            return Rectangle(self.point)

    class FakeMouse:
        def __init__(self) -> None:
            self.press_point: tuple[int, int] | None = None
            self.release_point: tuple[int, int] | None = None

        def press(self, *, coords: tuple[int, int], button: str) -> None:
            self.press_point = coords

        def move(self, *, coords: tuple[int, int]) -> None:
            pass

        def release(self, *, coords: tuple[int, int], button: str) -> None:
            self.release_point = coords

    wrappers = {"Source": Wrapper((10, 20)), "Target": Wrapper((70, 80))}
    mouse = FakeMouse()
    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_control_from_kwargs", lambda locator: wrappers[locator["automation_id"]])
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)

    result = driver.drag_to(WindowsDragToParams(target="Move item", source=source, destination=destination))

    assert result["status"] == "passed"
    assert mouse.press_point == expected_start
    assert mouse.release_point == expected_end


def test_pywinauto_driver_drag_releases_mouse_after_move_failure(monkeypatch) -> None:
    from fsq_agent.core.harness._pywinauto_driver import PywinautoWindowsDriver

    class FailingMouse:
        def __init__(self) -> None:
            self.releases: list[tuple[tuple[int, int], str]] = []

        def press(self, *, coords: tuple[int, int], button: str) -> None:
            pass

        def move(self, *, coords: tuple[int, int]) -> None:
            raise RuntimeError("move failed")

        def release(self, *, coords: tuple[int, int], button: str) -> None:
            self.releases.append((coords, button))
            raise RuntimeError("release failed")

    mouse = FailingMouse()
    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)

    with pytest.raises(RuntimeError, match="move failed"):
        driver.drag_to(
            WindowsDragToParams(
                target="Move item",
                source={"point": {"x": 10, "y": 20}},
                destination={"point": {"x": 40, "y": 20}},
            )
        )

    assert mouse.releases == [((40, 20), "left")]


def test_pywinauto_driver_ui_snapshot_compacts_deep_tree_withholds_passwords_and_sanitizes_xml(monkeypatch) -> None:
    from types import SimpleNamespace
    from xml.etree import ElementTree

    from fsq_agent.drivers.windows._pywinauto import PywinautoWindowsDriver
    from fsq_agent.models import RuntimeSecretSettings

    class FakeRect:
        def __init__(self, left: int, top: int, right: int, bottom: int) -> None:
            self.left = left
            self.top = top
            self.right = right
            self.bottom = bottom

    class FakeElement:
        def __init__(
            self,
            *,
            control_type: str | None = None,
            title: str = "",
            automation_id: str | None = None,
            class_name: str | None = None,
            value: str | None = None,
            rect: tuple[int, int, int, int] = (0, 0, 100, 40),
            visible: bool = True,
            enabled: bool = True,
            selected: bool = False,
            toggle_state: int | None = None,
            focused: bool = False,
            is_password: bool = False,
            runtime_id: tuple[int, ...] | None = None,
            children: list["FakeElement"] | None = None,
        ) -> None:
            self.element_info = SimpleNamespace(
                control_type=control_type,
                automation_id=automation_id,
                class_name=class_name,
                runtime_id=runtime_id,
                is_password=is_password,
            )
            self._title = title
            self._value = value
            self._rect = FakeRect(*rect)
            self._visible = visible
            self._enabled = enabled
            self._selected = selected
            self._toggle_state = toggle_state
            self._focused = focused
            self._children = children or []

        def window_text(self) -> str:
            return self._title

        def get_value(self) -> str | None:
            return self._value

        def rectangle(self) -> FakeRect:
            return self._rect

        def is_visible(self) -> bool:
            return self._visible

        def is_enabled(self) -> bool:
            return self._enabled

        def is_selected(self) -> bool:
            return self._selected

        def get_toggle_state(self) -> int | None:
            return self._toggle_state

        def has_keyboard_focus(self) -> bool:
            return self._focused

        def children(self) -> list["FakeElement"]:
            return list(self._children)

    long_title = "Save \x00Document " + ("X" * 180)
    deep_button = FakeElement(
        control_type="Button",
        title=long_title,
        automation_id="btnSave",
        class_name="WinButton",
        rect=(10, 20, 110, 50),
        enabled=False,
        focused=True,
        runtime_id=(1, 2),
    )
    # Nest inside 30 unnamed Pane/Group wrappers (exceeding old depth=20 ceiling)
    nested: FakeElement = deep_button
    for idx in range(30):
        nested = FakeElement(
            control_type="Pane" if idx % 2 == 0 else "Group",
            rect=(0, 0, 800, 600),
            runtime_id=(100 + idx,),
            children=[nested],
        )
    password_edit = FakeElement(
        control_type="Edit",
        title="PASSWORD_PLAINTEXT_CANARY",
        automation_id="pwdInput",
        class_name="Edit",
        value="PASSWORD_PLAINTEXT_CANARY",
        is_password=True,
        rect=(10, 60, 210, 90),
        runtime_id=(2,),
    )
    password_box = FakeElement(
        control_type="PasswordBox",
        title="BOX_PASSWORD_CANARY",
        automation_id="pwdBox",
        value="BOX_PASSWORD_CANARY",
        rect=(10, 100, 210, 130),
        runtime_id=(3,),
    )
    checked_box = FakeElement(
        control_type="CheckBox",
        title="Remember me",
        automation_id="chkRemember",
        toggle_state=1,
        rect=(10, 140, 150, 165),
        runtime_id=(4,),
    )
    dead_zero_leaf = FakeElement(
        control_type="Pane",
        rect=(0, 0, 0, 0),
        runtime_id=(5,),
    )
    hidden_leaf = FakeElement(
        control_type="Button",
        title="HiddenButton",
        visible=False,
        rect=(10, 170, 90, 200),
        runtime_id=(6,),
    )
    private_value = "SecretTest&<Text>"
    weird_tag_leaf = FakeElement(
        control_type="123 Invalid Tag!",
        title="https://example.com/?page=1&sig=signed-value&keep=yes",
        automation_id="custom1",
        value=f"Localized message {private_value}",
        rect=(10, 210, 120, 240),
        runtime_id=(7,),
    )
    window = FakeElement(
        control_type="Window",
        title="Main\x07App",
        class_name="MainWindowClass",
        rect=(0, 0, 1024, 768),
        runtime_id=(1,),
        children=[nested, password_edit, password_box, checked_box, dead_zero_leaf, hidden_leaf, weird_tag_leaf],
    )

    driver = PywinautoWindowsDriver()
    try:
        monkeypatch.setattr(driver, "_require_window", lambda: window)
        secrets = RuntimeSecretSettings()
        secrets.set_values({"DESKTOP_SNAPSHOT_SECRET": private_value})
        WindowsHarness(driver=driver, runtime_secret_settings=secrets)
        snap = driver.ui_snapshot(WindowsUiSnapshotParams())
    finally:
        driver.close()

    assert snap["format"] == "xml"
    assert "root" not in snap
    assert "snapshot_type" not in snap
    assert "PASSWORD_PLAINTEXT_CANARY" not in snap["xml"]
    assert "BOX_PASSWORD_CANARY" not in snap["xml"]
    assert snap["node_count"] == 38
    assert snap["compaction"]["offscreen_nodes_omitted"] == 2
    assert snap["compaction"]["layout_nodes_removed"] == 30
    assert snap["compaction"]["clipped_attributes"] == 1
    assert snap["compaction"]["text_attribute_limit"] == 160
    assert snap["coverage"]["status"] == "partial"
    assert snap["coverage"]["reason"] == "semantic_compaction"

    parsed = ElementTree.fromstring(snap["xml"])  # noqa: S314
    assert parsed.tag == "Window"
    assert parsed.attrib["title"] == "MainApp"
    assert parsed.attrib["bounds"] == "[0,0][1024,768]"
    assert "enabled" not in parsed.attrib
    assert "visible" not in parsed.attrib

    by_auto_id = {child.attrib.get("automation_id"): child for child in parsed}
    btn = by_auto_id["btnSave"]
    assert btn.tag == "Button"
    assert btn.attrib["title"] == ("Save Document " + ("X" * 180))[:160]
    assert btn.attrib["enabled"] == "false"
    assert btn.attrib["focused"] == "true"
    assert btn.attrib["bounds"] == "[10,20][110,50]"

    pwd1 = by_auto_id["pwdInput"]
    assert "value" not in pwd1.attrib
    assert "title" not in pwd1.attrib
    assert "is_password" not in pwd1.attrib

    pwd2 = by_auto_id["pwdBox"]
    assert pwd2.tag == "PasswordBox"
    assert "value" not in pwd2.attrib
    assert "title" not in pwd2.attrib

    chk = by_auto_id["chkRemember"]
    assert chk.attrib["checked"] == "true"
    assert "selected" not in chk.attrib

    weird = by_auto_id["custom1"]
    assert weird.attrib["control_type"] == "123 Invalid Tag!"
    assert private_value not in weird.attrib["value"]
    assert "Localized message" in weird.attrib["value"]
    assert "signed-value" not in weird.attrib["title"]
    assert "keep=yes" in weird.attrib["title"]


@pytest.mark.parametrize("kind", ["screenshot", "ui_snapshot"])
def test_windows_harness_records_not_applicable_when_app_not_launched_or_killed(tmp_path, kind: str) -> None:
    class UnlaunchedDriver(FakeWindowsDriver):
        def __init__(self) -> None:
            super().__init__()
            self.app_path = "C:/Windows/System32/notepad.exe"
            self._launched = False

        def screenshot(self, params=None) -> bytes:
            raise AssertionError("screenshot() must not run before launch or after kill")

        def ui_snapshot(self, params: WindowsUiSnapshotParams) -> dict[str, object]:
            raise AssertionError("ui_snapshot() must not run before launch or after kill")

    driver = UnlaunchedDriver()
    store = ArtifactStore(run_dir=tmp_path)
    harness = WindowsHarness(driver=driver, artifact_store=store)
    context = HarnessContext(
        platform="windows",
        session_id="pywinauto:uia",
        metadata={"app_path_configured": True, "window_title_re_configured": False},
    )

    ref = harness.capture_artifact(kind=kind, reason="before launchApp", context=context, step_id="step-1", phase="prepare")
    assert ref.availability == "not_applicable"
    assert ref.unavailable_reason == "windows_app_not_launched"
    assert ref.metadata["requested_artifact_kind"] == kind

    # Once launched, an active capture exception must still propagate so StepRunner records availability="failed".
    driver._launched = True
    with pytest.raises(AssertionError):
        harness.capture_artifact(kind=kind, reason="active window", context=context, step_id="step-2", phase="finalize")

    # After killApp / rollback resets _launched = False, capture returns to objective not_applicable.
    driver._launched = False
    after_kill_ref = harness.capture_artifact(kind=kind, reason="after killApp", context=context, step_id="step-3", phase="finalize")
    assert after_kill_ref.availability == "not_applicable"
    assert after_kill_ref.unavailable_reason == "windows_app_not_launched"


def test_windows_assert_not_visible_params_rejects_index_and_empty_locator() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="index is invalid for assert_not_visible"):
        WindowsAssertNotVisibleParams(locator={"title": "Google", "index": 1})
    with pytest.raises(ValidationError, match="index is invalid for assert_not_visible"):
        WindowsAssertNotVisibleParams(locator={"title_re": "Progress", "index": 1})

    with pytest.raises(ValidationError, match="requires non-empty locator"):
        WindowsAssertNotVisibleParams(locator={"parent_title": "Favorites bar"})

    valid = WindowsAssertNotVisibleParams(
        target="Google favorite absent",
        locator={"title": "Google", "control_type": "ListItem", "parent_title": "Favorites bar", "parent_control_type": "ToolBar"},
    )
    assert valid.locator.parent_title == "Favorites bar"
    assert valid.locator.index is None


@pytest.mark.parametrize("title_locator", [{"title": "Google"}, {"title_re": "oogl"}], ids=["literal", "regex-search"])
def test_pywinauto_driver_assert_not_visible_and_parent_scope_semantics(monkeypatch, title_locator) -> None:
    from fsq_agent.drivers.windows._pywinauto import PywinautoWindowsDriver

    supported_descendant_kwargs = frozenset({"title", "control_type", "class_name"})

    class FakeNode:
        def __init__(
            self,
            *,
            title: str = "",
            control_type: str = "",
            automation_id: str = "",
            class_name: str = "",
            visible: bool = True,
            children: list["FakeNode"] | None = None,
        ) -> None:
            self.title = title
            self.control_type = control_type
            self.class_name = class_name
            self.element_info = SimpleNamespace(
                automation_id=automation_id,
                control_type=control_type,
                class_name=class_name,
            )
            self._visible = visible
            self._children = list(children or [])

        def window_text(self) -> str:
            return self.title

        def is_visible(self) -> bool:
            return self._visible

        def descendants(self, **kwargs: Any) -> list["FakeNode"]:
            # Mirror pywinauto UIA build_condition: reject unsupported kwargs such as auto_id.
            unexpected = set(kwargs) - supported_descendant_kwargs
            if unexpected:
                raise TypeError(f"descendants() got unexpected keyword arguments: {sorted(unexpected)}")
            results: list[FakeNode] = []

            def walk(node: FakeNode) -> None:
                for child in node._children:
                    if (
                        ("title" not in kwargs or child.title == kwargs["title"])
                        and ("control_type" not in kwargs or child.control_type == kwargs["control_type"])
                        and ("class_name" not in kwargs or child.class_name == kwargs["class_name"])
                    ):
                        results.append(child)
                    walk(child)

            walk(self)
            return results

    class FakeWindowSpec:
        def __init__(self, wrapped: FakeNode) -> None:
            self._wrapped = wrapped

        def wrapper_object(self) -> FakeNode:
            return self._wrapped

    tab_google = FakeNode(title="Google", control_type="TabItem", automation_id="tab_google", visible=True)
    hidden_bookmark = FakeNode(
        title="Google",
        control_type="ListItem",
        automation_id="view_1044",
        class_name="BookmarkButton",
        visible=False,
    )
    favorites_bar = FakeNode(
        title="Favorites bar",
        control_type="ToolBar",
        automation_id="view_1041",
        visible=True,
        children=[hidden_bookmark],
    )
    hidden_toolbar = FakeNode(
        title="Hidden bar",
        control_type="ToolBar",
        automation_id="view_9999",
        visible=False,
        children=[FakeNode(title="Google", control_type="ListItem", automation_id="view_1044", visible=True)],
    )
    root = FakeNode(
        title="Google - Microsoft Edge",
        control_type="Window",
        children=[tab_google, favorites_bar, hidden_toolbar],
    )

    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_require_window", lambda: FakeWindowSpec(root))

    # 1. Absent/invisible inside Favorites bar (matched via parent_automation_id + automation_id) passes
    # even though a visible Google tab exists elsewhere in the window.
    scoped_pass = driver.assert_not_visible(
        WindowsAssertNotVisibleParams(
            locator={
                **title_locator,
                "control_type": "ListItem",
                "automation_id": "view_1044",
                "parent_title": "Favorites bar",
                "parent_control_type": "ToolBar",
                "parent_automation_id": "view_1041",
            }
        )
    )
    assert scoped_pass["status"] == "passed"

    # 2. Absent parent scope passes immediately.
    absent_locator = {**title_locator, "parent_title": "Nonexistent bar", "parent_control_type": "ToolBar"}
    absent_parent = driver.assert_not_visible(WindowsAssertNotVisibleParams(locator=absent_locator))
    assert absent_parent["status"] == "passed"

    # 3. Invisible-only parent scope passes immediately (no matching visible parent scope).
    invisible_parent = driver.assert_not_visible(WindowsAssertNotVisibleParams(locator={**title_locator, "parent_automation_id": "view_9999", "parent_control_type": "ToolBar"}))
    assert invisible_parent["status"] == "passed"

    # 4. Visible match inside resolved scope fails with assertion_error and accurate match counts.
    visible_bookmark = FakeNode(
        title="Google",
        control_type="ListItem",
        automation_id="view_1044",
        class_name="BookmarkButton",
        visible=True,
    )
    other_bookmark = FakeNode(
        title="Google",
        control_type="ListItem",
        automation_id="view_other",
        class_name="BookmarkButton",
        visible=True,
    )
    favorites_bar._children.extend([visible_bookmark, other_bookmark])
    scoped_fail = driver.assert_not_visible(
        WindowsAssertNotVisibleParams(
            locator={
                **title_locator,
                "control_type": "ListItem",
                "automation_id": "view_1044",
                "parent_automation_id": "view_1041",
            }
        )
    )
    assert scoped_fail["status"] == "failed"
    assert scoped_fail["failure_category"] == "assertion_error"
    assert scoped_fail["metadata"]["match_count"] == 2
    assert scoped_fail["metadata"]["visible_match_count"] == 1
    if "title_re" in title_locator:
        positive = WindowsAssertVisibleParams(locator={**title_locator, "parent_automation_id": "view_1041", "automation_id": "view_1044", "control_type": "ListItem", "class_name": "BookmarkButton"})
        assert driver.assert_visible(positive)["status"] == "passed"
        with pytest.raises(LookupError):
            driver.assert_visible(WindowsAssertVisibleParams(locator=absent_locator))

    # 5. Multiple visible parent scopes fail with target_resolution_error (ambiguity).
    duplicate_bar = FakeNode(title="Favorites bar", control_type="ToolBar", automation_id="view_1041", visible=True)
    root._children.append(duplicate_bar)
    ambiguous_locator = {**title_locator, "parent_title": "Favorites bar", "parent_control_type": "ToolBar"}
    ambiguous_parent = driver.assert_not_visible(WindowsAssertNotVisibleParams(locator=ambiguous_locator))
    assert ambiguous_parent["status"] == "failed"
    assert ambiguous_parent["failure_category"] == "target_resolution_error"
    assert ambiguous_parent["metadata"]["visible_parent_match_count"] == 2
    if "title_re" in title_locator:
        with pytest.raises(LookupError):
            driver.assert_visible(WindowsAssertVisibleParams(locator=ambiguous_locator))
        assert driver.assert_not_visible(WindowsAssertNotVisibleParams(locator={"title_re": "^Missing$"}))["status"] == "passed"

    # 6. Backend lookup failure inside descendants() propagates as an error, never treated as absence.
    class BrokenLookupNode(FakeNode):
        def descendants(self, **kwargs: Any) -> list[FakeNode]:
            raise RuntimeError("UIA COM call failed.")

    monkeypatch.setattr(driver, "_require_window", lambda: BrokenLookupNode(title="Edge", control_type="Window"))
    with pytest.raises(RuntimeError, match="UIA COM call failed"):
        driver.assert_not_visible(WindowsAssertNotVisibleParams(locator=title_locator))

    # 7. Window resolution failure propagates as an error, never treated as absence.
    def _missing_window() -> Any:
        raise RuntimeError("No active Windows target window.")

    monkeypatch.setattr(driver, "_require_window", _missing_window)
    with pytest.raises(RuntimeError, match="No active Windows target window"):
        driver.assert_not_visible(WindowsAssertNotVisibleParams(locator=title_locator))


@pytest.mark.parametrize("stage", ["find", "entry", "automation-id", "name", "visibility", "text-support", "text-pattern", "text-read", "visible-name", "visible-text"])
def test_windows_title_re_absence_distinguishes_uia_read_failures(monkeypatch, stage):
    from fsq_agent.drivers.windows._pywinauto import PywinautoWindowsDriver

    def read(operation, value):
        if stage == operation:
            raise RuntimeError(f"Native UIA failure: {operation}")
        return value

    supports_text = stage.startswith("text-") or stage == "visible-text"

    class NativeControl:
        CurrentClassName = "Label"

        @property
        def CurrentName(self):
            return read("name", "Job" if supports_text else "Job progress 30%")

        @property
        def CurrentAutomationId(self):
            return read("automation-id", "progress-label")

        @property
        def CurrentIsOffscreen(self):
            return read("visibility", False)

        def GetCurrentPropertyValue(self, identifier):
            return read("text-support", supports_text)

        def GetCurrentPattern(self, identifier):
            native_text = SimpleNamespace(DocumentRange=SimpleNamespace(GetText=lambda _: read("text-read", "Job progress 30%")))
            return read("text-pattern", SimpleNamespace(QueryInterface=lambda _: native_text))

    native_array = SimpleNamespace(Length=1, GetElement=lambda _: read("entry", NativeControl()))
    native_window = SimpleNamespace(FindAll=lambda *_: read("find", native_array))
    uia = SimpleNamespace(
        tree_scope={"descendants": 4},
        build_condition=lambda **kwargs: kwargs,
        UIA_dll=SimpleNamespace(UIA_IsTextPatternAvailablePropertyId=30040, UIA_TextPatternId=10014),
        ui_automation_client=SimpleNamespace(IUIAutomationTextPattern=object()),
    )
    monkeypatch.setitem(sys.modules, "pywinauto.uia_defines", SimpleNamespace(IUIA=lambda: uia))

    # The pywinauto wrapper's fallback values cannot establish absence.
    backend = SimpleNamespace(
        element_info_class=lambda element: SimpleNamespace(element=element, automation_id="progress-label"),
        generic_wrapper_class=lambda info: SimpleNamespace(element_info=info, window_text=lambda: "", is_visible=lambda: False),
    )
    root = SimpleNamespace(element_info=SimpleNamespace(element=native_window), backend=backend, descendants=lambda **_: [])
    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_require_window", lambda: root)
    locator = {"title_re": r"progress \d+%$", "automation_id": "progress-label"}
    if stage == "find":
        locator["parent_title"] = "Panel"
    params = WindowsAssertNotVisibleParams(locator=locator)
    try:
        if stage.startswith("visible-"):
            result = driver.assert_not_visible(params)
            assert result["failure_category"] == "assertion_error"
            assert result["metadata"]["visible_match_count"] == 1
        else:
            with pytest.raises(RuntimeError, match=f"Native UIA failure: {stage}"):
                driver.assert_not_visible(params)
    finally:
        driver.close()


@pytest.mark.parametrize(
    "stage",
    [
        "enumeration",
        "class-name",
        "class-unreadable",
        "title-length",
        "title-text",
        "parent-title",
        "invalid-window",
        "empty-tree",
        "empty-title",
        "empty-title-match",
        "visible-match",
        "grow-once",
        "grow-from-empty",
        "grow-ansi",
        "grow-prefix",
        "grow-always",
        "grow-always-positive",
    ],
)
def test_windows_title_re_absence_distinguishes_win32_read_failures(monkeypatch, stage):
    from ctypes import create_unicode_buffer, memmove, sizeof

    from fsq_agent.drivers.windows._pywinauto import PywinautoWindowsDriver

    root_handle, child_handle = 100, 101
    title = "" if stage.startswith("empty-title") or stage == "grow-from-empty" else "Job progress 30%"
    grown = False
    text_reads = 0
    title_length_message, title_text_message = 14, 13

    def enumerate_children(hwnd, callback, context):
        if stage == "enumeration":
            raise RuntimeError("Win32 enumeration failed")
        if stage != "empty-tree":
            callback(child_handle, context)

    def get_class_name(hwnd):
        if stage == "class-name":
            raise RuntimeError("Win32 class-name failed")
        if stage == "class-unreadable":
            return None
        return "Label"

    def send_message_timeout(hwnd, message, wparam, lparam, flags, timeout):
        nonlocal title, grown, text_reads
        if message == title_length_message:
            if stage in {"title-length", "parent-title"}:
                raise RuntimeError(f"Win32 {stage} failed")
            return (1, len(title))
        if stage == "title-text":
            raise RuntimeError("Win32 title-text failed")
        if stage.startswith("grow-always"):
            text_reads += 1
            if text_reads > 5:
                pytest.fail("Win32 title reads did not stop after repeated truncation")
            title += "x" * wparam
        elif stage.startswith("grow-") and not grown:
            title = "Job progress 30%" + "x" * 64 + " complete"
            grown = True
        capacity = wparam // 2 if stage == "grow-ansi" else wparam
        copied = title[: capacity - 1]
        text = create_unicode_buffer(copied)
        memmove(lparam, text, sizeof(text))
        return (1, len(copied))

    monkeypatch.setitem(
        sys.modules,
        "win32gui",
        SimpleNamespace(
            EnumChildWindows=enumerate_children,
            GetClassName=get_class_name,
            IsWindow=lambda hwnd: hwnd == root_handle or stage != "invalid-window",
            IsWindowVisible=lambda hwnd: stage != "invalid-window",
            SendMessageTimeout=send_message_timeout,
        ),
    )
    monkeypatch.setitem(sys.modules, "win32con", SimpleNamespace(WM_GETTEXTLENGTH=title_length_message, WM_GETTEXT=title_text_message, SMTO_ABORTIFHUNG=2))

    def wrap(info):
        return SimpleNamespace(backend=backend, element_info=info, window_text=lambda: "", is_visible=lambda: False, descendants=lambda **_: [])

    backend = SimpleNamespace(name="win32", element_info_class=lambda handle: SimpleNamespace(handle=handle, control_type="Label"), generic_wrapper_class=wrap)
    driver = PywinautoWindowsDriver(backend_kind="win32")
    monkeypatch.setattr(driver, "_require_window", lambda: wrap(backend.element_info_class(root_handle)))
    locator = {"title_re": "^$" if stage == "empty-title-match" else r"progress \d+%$", "class_name": "Label"}
    if stage in {"grow-once", "grow-from-empty", "grow-ansi"}:
        locator["title_re"] = r"progress \d+%x+ complete$"
    if stage == "parent-title":
        locator["parent_title"] = "Panel"
    params = WindowsAssertNotVisibleParams(locator=locator)
    try:
        if stage in {"visible-match", "empty-title-match", "grow-once", "grow-from-empty", "grow-ansi"}:
            result = driver.assert_not_visible(params)
            assert result["failure_category"] == "assertion_error"
            assert result["metadata"]["visible_match_count"] == 1
        elif stage in {"empty-tree", "empty-title", "grow-prefix"}:
            assert driver.assert_not_visible(params)["status"] == "passed"
        elif stage.startswith("grow-always"):
            if stage == "grow-always-positive":
                with pytest.raises(RuntimeError, match="Could not read the complete Win32 control title"):
                    driver.assert_visible(WindowsAssertVisibleParams(locator=locator))
            else:
                with pytest.raises(RuntimeError, match="Could not read the complete Win32 control title"):
                    driver.assert_not_visible(params)
        else:
            messages = {"class-unreadable": "Could not read the Win32 control class name", "invalid-window": "Win32 control disappeared"}
            message = messages.get(stage, f"Win32 {stage} failed")
            with pytest.raises(RuntimeError, match=message):
                driver.assert_not_visible(params)
    finally:
        driver.close()


@pytest.mark.parametrize("property_name", ["control_type", "automation_id"])
@pytest.mark.parametrize("stage", ["delivery-error", "buffer-read-error", "empty", "match"])
def test_windows_title_re_absence_distinguishes_win32_structure_read_failures(monkeypatch, property_name, stage):
    import ctypes

    from fsq_agent.drivers.windows import _pywinauto

    message = {"control_type": 0xC001, "automation_id": 0xC002}[property_name]
    expected = {"control_type": "Demo.Label", "automation_id": "progress_label"}[property_name]
    last_error = 5

    def set_last_error(code):
        nonlocal last_error
        last_error = code

    def send_message(hwnd, msg, length, address):
        if hwnd != 101 or msg != message:
            return 0
        if stage == "delivery-error":
            set_last_error(5)
            return 0
        return int(stage != "empty")

    def read_property(buffer):
        if stage == "buffer-read-error":
            raise OSError("Win32 property buffer read failed")
        buffer.value = f"{expected}, Demo, PublicKeyToken=null" if property_name == "control_type" else expected

    def send_message_timeout(hwnd, msg, length, address, flags, timeout):
        title = "Job progress 30%"
        if msg == 13:
            text = ctypes.create_unicode_buffer(title)
            ctypes.memmove(address, text, ctypes.sizeof(text))
        return (1, len(title))

    monkeypatch.setattr(ctypes, "set_last_error", set_last_error, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: last_error, raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda code: OSError(code, "Win32 property delivery failed"), raising=False)
    monkeypatch.setattr(_pywinauto, "_get_send_message_api", lambda: send_message)
    monkeypatch.setitem(
        sys.modules,
        "pywinauto.remote_memory_block",
        SimpleNamespace(RemoteMemoryBlock=lambda info, size: SimpleNamespace(mem_address=1, Read=read_property, CleanUp=lambda: None)),
    )
    monkeypatch.setitem(
        sys.modules,
        "win32gui",
        SimpleNamespace(
            EnumChildWindows=lambda hwnd, callback, context: callback(101, context),
            GetClassName=lambda hwnd: "Label",
            IsWindow=lambda hwnd: True,
            IsWindowVisible=lambda hwnd: True,
            SendMessageTimeout=send_message_timeout,
        ),
    )
    monkeypatch.setitem(sys.modules, "win32con", SimpleNamespace(WM_GETTEXTLENGTH=14, WM_GETTEXT=13, SMTO_ABORTIFHUNG=2))

    def wrap(info):
        return SimpleNamespace(backend=backend, element_info=info)

    def element_info(handle):
        return SimpleNamespace(handle=handle, wm_get_ctrl_type=0xC001, wm_get_ctrl_name=0xC002, control_type="", automation_id="")

    backend = SimpleNamespace(name="win32", element_info_class=element_info, generic_wrapper_class=wrap)
    driver = _pywinauto.PywinautoWindowsDriver(backend_kind="win32")
    monkeypatch.setattr(driver, "_require_window", lambda: wrap(element_info(100)))
    params = WindowsAssertNotVisibleParams(locator={"title_re": r"progress \d+%$", property_name: expected})
    try:
        if stage == "delivery-error":
            with pytest.raises(OSError, match="Win32 property delivery failed") as exc_info:
                driver.assert_not_visible(params)
            assert exc_info.value.errno == 5
        elif stage == "buffer-read-error":
            with pytest.raises(OSError, match="Win32 property buffer read failed"):
                driver.assert_not_visible(params)
        elif stage == "empty":
            assert driver.assert_not_visible(params)["status"] == "passed"
        else:
            assert driver.assert_not_visible(params)["failure_category"] == "assertion_error"
    finally:
        driver.close()


def test_windows_harness_capture_artifact_records_not_applicable_when_target_window_closed(tmp_path) -> None:
    from fsq_agent.core.evidence import ArtifactStore
    from fsq_agent.models import HarnessContext

    class _ClosedWindowDriver:
        backend = "pywinauto:uia"
        app_path = r"C:\Apps\msedge.exe"
        _launched = True

        def screenshot(self) -> bytes:
            raise RuntimeError("Failed to resolve Windows main window (no visible window)")

        def ui_snapshot(self, params) -> dict[str, object]:
            raise RuntimeError("Failed to resolve Windows main window (no visible window)")

        def has_active_target_window(self) -> bool:
            return False

    store = ArtifactStore(run_dir=tmp_path)
    harness = WindowsHarness(driver=_ClosedWindowDriver(), artifact_store=store)
    ctx = HarnessContext(platform="windows", metadata={"app_launched": True, "app_path_configured": True})

    shot_ref = harness.capture_artifact("screenshot", "after", ctx, "step-close", "settle")
    assert shot_ref.availability == "not_applicable"
    assert shot_ref.unavailable_reason == "windows_target_window_closed"
    assert shot_ref.metadata.get("requested_artifact_kind") == "screenshot"

    snap_ref = harness.capture_artifact("ui_snapshot", "after", ctx, "step-close", "settle")
    assert snap_ref.availability == "not_applicable"
    assert snap_ref.unavailable_reason == "windows_target_window_closed"
    assert snap_ref.metadata.get("requested_artifact_kind") == "ui_snapshot"


def test_windows_harness_capture_artifact_still_raises_when_target_window_is_active(tmp_path) -> None:
    from fsq_agent.core.evidence import ArtifactStore
    from fsq_agent.models import HarnessContext

    class _ActiveWindowBrokenRenderDriver:
        backend = "pywinauto:uia"
        app_path = r"C:\Apps\msedge.exe"
        _launched = True

        def screenshot(self) -> bytes:
            raise RuntimeError("PrintWindow failed for active bound window")

        def has_active_target_window(self) -> bool:
            return True

    store = ArtifactStore(run_dir=tmp_path)
    harness = WindowsHarness(driver=_ActiveWindowBrokenRenderDriver(), artifact_store=store)
    ctx = HarnessContext(platform="windows", metadata={"app_launched": True, "app_path_configured": True})

    with pytest.raises(RuntimeError, match="PrintWindow failed for active bound window"):
        harness.capture_artifact("screenshot", "after", ctx, "step-render-fail", "settle")


def test_pywinauto_driver_assert_elements_order_retries_transient_com_error(monkeypatch) -> None:
    from fsq_agent.drivers.windows import _pywinauto
    from fsq_agent.models import WindowsAssertElementsOrderParams

    class COMError(Exception):
        __module__ = "_ctypes"

        def __init__(self, hresult: int, text: str = "UIA element not available") -> None:
            super().__init__(text)
            self.hresult = hresult

    driver = _pywinauto.PywinautoWindowsDriver(app_path=r"C:\Apps\demo.exe")
    monkeypatch.setattr(driver, "_require_window", object)
    sleeps: list[float] = []
    monkeypatch.setattr(_pywinauto.time, "sleep", sleeps.append)

    calls = 0

    def fake_visible_control(_window: object, locator: dict[str, object], *, exact_control_titles: bool = False) -> object:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise COMError(-2147220991)
        return locator["title"]

    monkeypatch.setattr(driver, "_visible_control_from_locator", fake_visible_control)
    monkeypatch.setattr(
        driver,
        "_element_rectangle",
        lambda ctrl: {"left": 10, "top": 10, "right": 50, "bottom": 30} if ctrl == "First" else {"left": 60, "top": 10, "right": 100, "bottom": 30},
    )
    monkeypatch.setattr(driver, "_element_runtime_id", lambda ctrl: (1,) if ctrl == "First" else (2,))

    params = WindowsAssertElementsOrderParams(
        direction="horizontal",
        elements=[
            {"locator": {"title": "First"}},
            {"locator": {"title": "Second"}},
        ],
    )

    result = driver._assert_elements_order(params)
    assert result["status"] == "passed"
    assert calls == 3
    assert len(sleeps) == 1

    # Genuine LookupError with require_all=False must remain single-snapshot (no retry/sleep).
    sleeps.clear()
    lookup_calls = 0

    def missing_control(_window: object, _locator: dict[str, object], *, exact_control_titles: bool = False) -> object:
        nonlocal lookup_calls
        lookup_calls += 1
        raise LookupError("not found")

    monkeypatch.setattr(driver, "_visible_control_from_locator", missing_control)
    optional_params = WindowsAssertElementsOrderParams(
        direction="horizontal",
        require_all=False,
        elements=params.elements,
    )
    missing_result = driver._assert_elements_order(optional_params)
    assert missing_result["status"] == "failed"
    assert missing_result["failure_category"] == "target_resolution_error"
    assert missing_result["output"]["missing_indexes"] == [0, 1]
    assert lookup_calls == 2
    assert sleeps == []


def test_pywinauto_driver_launch_app_settles_fresh_chromium_browser_only(monkeypatch) -> None:
    from fsq_agent.drivers.windows import _pywinauto

    sleeps: list[float] = []
    monkeypatch.setattr(_pywinauto.time, "sleep", sleeps.append)

    driver = _pywinauto.PywinautoWindowsDriver(app_path=r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
    driver._owns_process = True
    driver._bound_handle = 12345
    monkeypatch.setattr(driver, "_is_win32_window_visible", lambda hwnd: hwnd == 12345)

    driver._settle_browser_after_launch(r"c:\program files\microsoft\edge\application\msedge.exe")
    assert sleeps == [_pywinauto._BROWSER_POST_LAUNCH_SETTLE_SECONDS]

    sleeps.clear()
    driver._settle_browser_after_launch(r"c:\program files\google\chrome\application\chrome.exe")
    assert sleeps == [_pywinauto._BROWSER_POST_LAUNCH_SETTLE_SECONDS]

    # Non-browser executable does not settle.
    sleeps.clear()
    driver._settle_browser_after_launch(r"c:\windows\system32\notepad.exe")
    assert sleeps == []

    # Borrowed browser session (_owns_process=False) does not settle.
    sleeps.clear()
    driver._owns_process = False
    driver._settle_browser_after_launch(r"c:\program files\microsoft\edge\application\msedge.exe")
    assert sleeps == []
