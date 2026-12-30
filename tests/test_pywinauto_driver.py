# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import ctypes
import os
import sys
import warnings
from io import BytesIO
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageGrab

from fsq_agent.drivers.windows import _pywinauto
from fsq_agent.drivers.windows._pywinauto import PW_RENDERFULLCONTENT, PywinautoWindowsDriver
from fsq_agent.models import (
    ConfigurationError,
    SampleColorParams,
    WindowsAssertElementsOrderParams,
    WindowsAssertNotVisibleParams,
    WindowsAssertStateParams,
    WindowsAssertVisibleParams,
    WindowsClickOnParams,
    WindowsDoubleClickOnParams,
    WindowsDragToParams,
    WindowsHoverOnParams,
    WindowsInspectElementParams,
    WindowsLaunchAppParams,
    WindowsPressKeyParams,
    WindowsRightClickOnParams,
    WindowsScrollOnParams,
    WindowsTypeTextParams,
)


class _DynamicRect:
    def __init__(self, state: dict[str, bool]) -> None:
        self._state = state

    def mid_point(self) -> tuple[int, int]:
        if self._state["iconic"]:
            return (-32000, -32000)
        return (240, 180)


class _FakeControlWrapper:
    def __init__(self, events: list[str], state: dict[str, bool]) -> None:
        self._events = events
        self._state = state

    def click_input(self, **kwargs: object) -> None:
        button = kwargs.get("button", "left")
        self._events.append(f"click:{button}:iconic={self._state['iconic']}:focused={self._state['focused']}")

    def double_click_input(self, **kwargs: object) -> None:
        button = kwargs.get("button", "left")
        self._events.append(f"double_click:{button}:iconic={self._state['iconic']}:focused={self._state['focused']}")

    def set_focus(self) -> None:
        self._events.append(f"control_set_focus:iconic={self._state['iconic']}:focused={self._state['focused']}")

    def type_keys(self, text: str, **kwargs: object) -> None:
        assert kwargs["set_foreground"] is False
        self._events.append(f"type_keys:{text}:iconic={self._state['iconic']}:focused={self._state['focused']}")

    def rectangle(self) -> _DynamicRect:
        self._events.append(f"rect:iconic={self._state['iconic']}:focused={self._state['focused']}")
        return _DynamicRect(self._state)


class _FakeControlSpec:
    def __init__(self, wrapper: _FakeControlWrapper) -> None:
        self._wrapper = wrapper

    def exists(self) -> bool:
        return True

    def wrapper_object(self) -> _FakeControlWrapper:
        return self._wrapper


class _FakeInteractiveWindow:
    def __init__(self, handle: int, process_id: int, events: list[str], state: dict[str, bool]) -> None:
        self.handle = handle
        self.process_id = process_id
        self._events = events
        self._state = state
        self._wrapper = _FakeControlWrapper(events, state)

    def wait(self, wait_for: str, timeout: float | None = None) -> _FakeInteractiveWindow:
        return self

    def set_focus(self) -> None:
        self._state["focused"] = True
        self._events.append(f"set_focus:{self.handle}:iconic={self._state['iconic']}")

    def child_window(self, **kwargs: object) -> _FakeControlSpec:
        self._events.append(f"child_window:iconic={self._state['iconic']}:focused={self._state['focused']}")
        return _FakeControlSpec(self._wrapper)

    def type_keys(self, key: str, **kwargs: object) -> None:
        assert isinstance(kwargs["set_foreground"], bool)
        self._events.append(f"window_type_keys:{key}:iconic={self._state['iconic']}:focused={self._state['focused']}")


class _FakeMouse:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    def move(self, *, coords: tuple[int, int]) -> None:
        self._events.append(f"mouse_move:{coords}")

    def scroll(self, *, coords: tuple[int, int], wheel_dist: int) -> None:
        self._events.append(f"mouse_scroll:{coords}:{wheel_dist}")

    def press(self, *, coords: tuple[int, int], button: str) -> None:
        self._events.append(f"mouse_press:{coords}:{button}")

    def release(self, *, coords: tuple[int, int], button: str) -> None:
        self._events.append(f"mouse_release:{coords}:{button}")

    def click(self, *, coords: tuple[int, int], button: str = "left") -> None:
        self._events.append(f"mouse_click:{coords}:{button}")

    def double_click(self, *, coords: tuple[int, int], button: str = "left") -> None:
        self._events.append(f"mouse_double_click:{coords}:{button}")


def test_launch_app_restores_iconic_hwnd_and_sets_focus_after_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    state = {"iconic": True, "focused": False}
    hwnd = 4201
    pid = 9101
    exe_path = r"C:\Apps\Demo\demo.exe"
    window = _FakeInteractiveWindow(hwnd, pid, events, state)

    class _FakeApp:
        def __init__(self, backend: str = "uia") -> None:
            self.process = pid

        def start(self, cmd: str) -> _FakeApp:
            events.append("app_start")
            return self

        def connect(self, **kwargs: object) -> _FakeApp:
            return self

        def window(self, **kwargs: object) -> _FakeInteractiveWindow:
            return window

        def kill(self) -> None:
            events.append("app_kill")

    driver = PywinautoWindowsDriver(app_path=exe_path)
    monkeypatch.setattr(driver, "_application_cls", lambda: _FakeApp)
    monkeypatch.setattr(driver, "_snapshot_pre_launch_state", lambda _norm: (set(), set(), set(), set()))
    monkeypatch.setattr(driver, "_list_top_windows", lambda **kwargs: [window])
    monkeypatch.setattr(driver, "_process_executable_path", lambda _pid: exe_path)
    monkeypatch.setattr(driver, "_is_win32_window", lambda candidate: candidate == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda candidate: candidate == hwnd and state["iconic"])
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd if state["focused"] else 0)

    def _restore(candidate: int, *, activate: bool = True) -> None:
        assert candidate == hwnd
        assert activate is True
        state["iconic"] = False
        events.append(f"restore:{candidate}")

    monkeypatch.setattr(driver, "_restore_window", _restore)

    try:
        ctx_before = driver.context()
        assert ctx_before["metadata"]["app_launched"] is False
        result = driver.launch_app(WindowsLaunchAppParams())
        assert result["status"] == "passed"
        ctx_after = driver.context()
        assert ctx_after["metadata"]["app_launched"] is True
        assert events == [
            "app_start",
            f"restore:{hwnd}",
            f"set_focus:{hwnd}:iconic=False",
        ]
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("action_label", "invoke", "expected_tail"),
    [
        (
            "click_on",
            lambda d: d.click_on(WindowsClickOnParams(target="Click Save", locator={"title": "Save"})),
            ["child_window:iconic=False:focused=True", "rect:iconic=False:focused=True", "mouse_click:(240, 180):left"],
        ),
        (
            "double_click_on",
            lambda d: d.double_click_on(WindowsDoubleClickOnParams(target="Open item", locator={"title": "Item"})),
            ["child_window:iconic=False:focused=True", "rect:iconic=False:focused=True", "mouse_double_click:(240, 180):left"],
        ),
        (
            "right_click_on",
            lambda d: d.right_click_on(WindowsRightClickOnParams(target="Context menu", locator={"title": "Item"})),
            ["child_window:iconic=False:focused=True", "rect:iconic=False:focused=True", "mouse_move:(240, 180)", "mouse_click:(240, 180):right"],
        ),
        (
            "type_text",
            lambda d: d.type_text(WindowsTypeTextParams(target="Search box", locator={"automation_id": "Search"}, text="fsq", clear=True)),
            [
                "child_window:iconic=False:focused=True",
                "click:left:iconic=False:focused=True",
                "control_set_focus:iconic=False:focused=True",
                "type_keys:^a{BACKSPACE}:iconic=False:focused=True",
                "type_keys:fsq:iconic=False:focused=True",
            ],
        ),
        (
            "press_key",
            lambda d: d.press_key(WindowsPressKeyParams(key="{ENTER}")),
            ["window_type_keys:{ENTER}:iconic=False:focused=True"],
        ),
        (
            "hover_on",
            lambda d: d.hover_on(WindowsHoverOnParams(target="Hover menu", locator={"title": "Menu"})),
            [
                "child_window:iconic=False:focused=True",
                "rect:iconic=False:focused=True",
                "mouse_move:(240, 180)",
            ],
        ),
        (
            "scroll_on",
            lambda d: d.scroll_on(WindowsScrollOnParams(target="Scroll list", locator={"automation_id": "List"}, wheel_dist=-3)),
            [
                "child_window:iconic=False:focused=True",
                "rect:iconic=False:focused=True",
                "mouse_scroll:(240, 180):-3",
            ],
        ),
        (
            "drag_to",
            lambda d: d.drag_to(
                WindowsDragToParams(
                    target="Drag item",
                    source={"locator": {"automation_id": "Card"}},
                    destination={"offset": {"x": 15, "y": 0}},
                )
            ),
            [
                "child_window:iconic=False:focused=True",
                "rect:iconic=False:focused=True",
                "mouse_press:(240, 180):left",
                "mouse_move:(255, 180)",
                "mouse_release:(255, 180):left",
            ],
        ),
    ],
)
@pytest.mark.parametrize("focus_locked", [False, True])
def test_all_eight_interactions_restore_minimized_window_and_focus_before_resolving_or_acting(
    monkeypatch: pytest.MonkeyPatch,
    action_label: str,
    invoke: Any,
    expected_tail: list[str],
    focus_locked: bool,
) -> None:
    events: list[str] = []
    state = {"iconic": True, "focused": False}
    hwnd = 5500
    window = _FakeInteractiveWindow(hwnd, 7700, events, state)
    mouse = _FakeMouse(events)

    driver = PywinautoWindowsDriver(window_title_re=".*Demo")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)
    monkeypatch.setattr(driver, "_is_win32_window", lambda candidate: candidate == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda candidate: candidate == hwnd and state["iconic"])
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd if state["focused"] else 0)

    def _blocked_focus() -> None:
        events.append("focus_locked")
        raise RuntimeError("SetForegroundWindow blocked by foreground lock")

    if focus_locked:
        monkeypatch.setattr(window, "set_focus", _blocked_focus)

    def _restore(candidate: int, *, activate: bool = True) -> None:
        assert candidate == hwnd
        assert activate is True
        state["iconic"] = False
        events.append(f"restore:{candidate}")

    monkeypatch.setattr(driver, "_restore_window", _restore)

    try:
        if focus_locked:
            with pytest.raises(RuntimeError, match="foreground lock"):
                invoke(driver)
            assert events == [f"restore:{hwnd}", "focus_locked"]
            return
        result = invoke(driver)
        assert result["status"] == "passed", f"{action_label} failed"
        assert events == [
            f"restore:{hwnd}",
            f"set_focus:{hwnd}:iconic=False",
            *expected_tail,
        ]
    finally:
        driver.close()


@pytest.mark.parametrize("focus_locked", [False, True])
def test_ensure_window_foreground_preserves_non_native_wrapper_behavior_without_swallowing_focus_errors(monkeypatch: pytest.MonkeyPatch, focus_locked: bool) -> None:
    calls: list[str] = []

    class _WrapperWindow:
        handle = 999

        def is_minimized(self) -> bool:
            return True

        def restore(self) -> None:
            calls.append("wrapper_restore")

        def set_focus(self) -> None:
            calls.append("wrapper_set_focus")
            if focus_locked:
                raise RuntimeError("SetForegroundWindow blocked by foreground lock")

    driver = PywinautoWindowsDriver(window_title_re=".*Wrapper")
    monkeypatch.setattr(driver, "_is_win32_window", lambda _hwnd: False)

    window = _WrapperWindow()
    try:
        if focus_locked:
            with pytest.raises(RuntimeError, match="foreground lock"):
                driver._ensure_window_foreground(window)
        else:
            assert driver._ensure_window_foreground(window) == (window, None)
        assert calls == ["wrapper_restore", "wrapper_set_focus"]
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("owners", "foreground_pid", "allowed"),
    [
        ({7003: 7002, 7002: 7001}, 8800, True),
        ({7003: 0}, 8800, False),  # A same-PID sibling is not a popup of the bound HWND.
        ({7003: 7001}, 9900, False),  # Do not admit an owned window of another process.
        ({7003: 7002, 7002: 7003}, 8800, False),  # Inconsistent ownership cannot authorize input.
    ],
)
def test_press_key_requires_foreground_to_be_the_target_or_its_owned_popup_chain(monkeypatch: pytest.MonkeyPatch, owners: dict[int, int], foreground_pid: int, allowed: bool) -> None:
    hwnd, popup_hwnd = 7001, 7003
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: popup_hwnd)
    monkeypatch.setattr(driver, "_window_process_id", lambda handle: foreground_pid if handle == popup_hwnd else 8800)
    monkeypatch.setattr(driver, "_window_owner_handle", owners.__getitem__)

    try:
        if allowed:
            assert driver.press_key(WindowsPressKeyParams(key="{ENTER}"))["status"] == "passed"
            assert events == ["window_type_keys:{ENTER}:iconic=False:focused=False"]
        else:
            with pytest.raises(RuntimeError, match="foreground window"):
                driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
            assert events == [f"set_focus:{hwnd}:iconic=False"]
    finally:
        driver.close()


@pytest.mark.parametrize("focus_delay", [0.010, None], ids=["delayed-target", "permanent-same-pid-sibling"])
def test_press_key_waits_only_for_an_authorized_foreground_after_focus(monkeypatch: pytest.MonkeyPatch, focus_delay: float | None) -> None:
    hwnd, sibling = 7001, 7003
    events: list[str] = []
    now = 0.0
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd if focus_delay is not None and now >= focus_delay else sibling)
    monkeypatch.setattr(driver, "_window_process_id", lambda _handle: 8800)
    monkeypatch.setattr(driver, "_window_owner_handle", lambda _handle: 0)

    def _sleep(seconds: float) -> None:
        nonlocal now
        assert events == [f"set_focus:{hwnd}:iconic=False"]
        assert 0 < seconds <= 0.010
        now += seconds
        assert now <= 0.750

    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))
    try:
        if focus_delay is None:
            with pytest.raises(RuntimeError, match="foreground window"):
                driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
            assert now == pytest.approx(0.750)
            assert events == [f"set_focus:{hwnd}:iconic=False"]
        else:
            assert driver.press_key(WindowsPressKeyParams(key="{ENTER}"))["status"] == "passed"
            assert now == pytest.approx(focus_delay)
            assert events == [f"set_focus:{hwnd}:iconic=False", "window_type_keys:{ENTER}:iconic=False:focused=True"]
    finally:
        driver.close()


@pytest.mark.parametrize("observation_end", [0.750, 0.751], ids=["at-deadline", "past-deadline"])
def test_press_key_rejects_successful_foreground_observation_completed_at_or_after_deadline(monkeypatch: pytest.MonkeyPatch, observation_end: float) -> None:
    hwnd = 7001
    events: list[str] = []
    now = 0.0
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_window_process_id", lambda _handle: None)

    def _foreground() -> int:
        nonlocal now
        if now == 0.0:
            return 0
        now = observation_end
        return hwnd

    def _sleep(seconds: float) -> None:
        nonlocal now
        now += seconds
        assert 0 < now < 0.750

    monkeypatch.setattr(driver, "_foreground_window_handle", _foreground)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))
    try:
        with pytest.raises(RuntimeError, match="foreground window"):
            driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
        assert now == observation_end
        assert events == [f"set_focus:{hwnd}:iconic=False"]
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("owner_error", "at_dispatch"),
    [(1400, False), (0, False), (5, False), (1400, True), (0, True)],
    ids=["invalid-hwnd", "invalid-hwnd-without-error", "other-winerror", "dispatch-invalid-hwnd", "dispatch-invalid-hwnd-without-error"],
)
def test_press_key_retries_disappearing_popup_only_during_foreground_wait(monkeypatch: pytest.MonkeyPatch, owner_error: int, at_dispatch: bool) -> None:
    hwnd, popup = 7001, 7002
    events: list[str] = []
    sleeps: list[float] = []
    native_error = OSError("GetWindow failed")
    native_error.winerror = owner_error
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver._bound_handle = hwnd
    observations = iter([hwnd, popup, 0] if at_dispatch else [0, popup, 0, hwnd, hwnd])
    popup_pid_read = False
    popup_closed = False

    def _get_pid(handle: int) -> int:
        nonlocal popup_pid_read
        popup_pid_read |= handle == popup
        return 8800

    def _get_window(handle: int, command: int) -> int:
        nonlocal popup_closed
        assert popup_pid_read
        assert (handle, command) == (popup, 4)
        popup_closed = True
        return 0

    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd or (handle == popup and not popup_closed))
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))
    monkeypatch.setattr(driver, "_window_process_id", _get_pid)
    monkeypatch.setattr(_pywinauto, "_get_window_api", lambda: _get_window)
    monkeypatch.setattr(ctypes, "set_last_error", lambda _error: None, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: owner_error, raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda _error: native_error, raising=False)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))
    try:
        if at_dispatch or owner_error == 5:
            if owner_error:
                with pytest.raises(OSError, match="GetWindow failed") as exc_info:
                    driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
                assert exc_info.value is native_error
            else:
                with pytest.raises(RuntimeError, match="Window disappeared during Win32 popup ownership check"):
                    driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
            assert not sleeps
            assert events == ([] if at_dispatch else [f"set_focus:{hwnd}:iconic=False"])
        else:
            assert driver.press_key(WindowsPressKeyParams(key="{ENTER}"))["status"] == "passed"
            assert sleeps == [0.010]
            assert events == [f"set_focus:{hwnd}:iconic=False", "window_type_keys:{ENTER}:iconic=False:focused=True"]
    finally:
        driver.close()


@pytest.mark.parametrize("popup_at_dispatch", [False, True], ids=["unowned-sibling", "unstable-owned-popup"])
def test_press_key_checks_foreground_again_at_dispatch_without_waiting(monkeypatch: pytest.MonkeyPatch, popup_at_dispatch: bool) -> None:
    hwnd, popup, sibling = 7001, 7002, 7003
    events: list[str] = []
    observations = iter([hwnd, popup, sibling] if popup_at_dispatch else [hwnd, sibling])
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))
    monkeypatch.setattr(driver, "_window_process_id", lambda _handle: 8800)
    monkeypatch.setattr(driver, "_window_owner_handle", {popup: hwnd, sibling: 0}.__getitem__)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda _seconds: pytest.fail("dispatch must not wait")))

    try:
        with pytest.raises(RuntimeError, match="foreground window"):
            driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
        assert events == []
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("phase", "focus_available", "process_name", "window_class", "expected_process", "expected_class"),
    [
        ("activation_wait", True, "msedge.exe", "Chrome_WidgetWin_1", "msedge.exe", "Chrome_WidgetWin_1"),
        ("pre_dispatch", True, "My 应用.exe", "#32770", "My%20%E5%BA%94%E7%94%A8.exe", "#32770"),
        ("pre_dispatch", True, "My\u00a0App.exe", "#32770", "My%C2%A0App.exe", "#32770"),
        ("pre_dispatch", False, "classified.exe", "App_classified", "None", "None"),
        ("pre_dispatch", True, "explorer.exe", "unsafe\nfg_pid=123", "explorer.exe", "None"),
    ],
)
def test_press_key_foreground_failure_reports_safe_diagnostics(
    monkeypatch: pytest.MonkeyPatch, phase: str, focus_available: bool, process_name: str, window_class: str, expected_process: str, expected_class: str
) -> None:
    hwnd, competing_hwnd, owner_hwnd = 7001, 7003, 7004
    target_pid, competing_pid = 8800, 9900
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, target_pid, events, {"iconic": False, "focused": False})
    if not focus_available:
        monkeypatch.setattr(window, "set_focus", None)
    foreground = iter(([competing_hwnd, hwnd, competing_hwnd] if focus_available else [hwnd, competing_hwnd]) if phase == "pre_dispatch" else [])
    subsequent_hwnd = hwnd if phase == "pre_dispatch" else competing_hwnd
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver.configure_snapshot_redaction(("classified",))
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(foreground, subsequent_hwnd))
    monkeypatch.setattr(driver, "_window_process_id", {hwnd: target_pid, competing_hwnd: competing_pid}.__getitem__)
    monkeypatch.setattr(driver, "_process_executable_path", {competing_pid: f"C:\\Users\\private-profile\\{process_name}"}.__getitem__)
    monkeypatch.setattr(driver, "_window_class_name", {competing_hwnd: window_class}.__getitem__)
    monkeypatch.setattr(driver, "_window_owner_handle", {competing_hwnd: owner_hwnd}.__getitem__)
    sleeps: list[float] = []
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))

    try:
        with pytest.raises(RuntimeError, match="foreground window") as exc_info:
            driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
        prefix = f"Could not verify the Windows target or an owned popup as the foreground window (hwnd={hwnd}). "
        message = str(exc_info.value)
        assert message.startswith(prefix)
        assert dict(field.split("=", 1) for field in message[len(prefix) :].split()) == {
            "phase": phase,
            "target_pid": str(target_pid),
            "target_iconic": "False",
            "fg_hwnd": str(competing_hwnd),
            "fg_source": "gate",
            "fg_pid": str(competing_pid),
            "fg_process": expected_process,
            "fg_class": expected_class,
            "fg_owner_hwnd": str(owner_hwnd),
            "set_focus_error": "not_raised" if focus_available else "not_called",
        }
        assert "private-profile" not in message
        assert "classified" not in message
        assert "\n" not in message
        assert sum(sleeps) == pytest.approx(0.750 if phase == "activation_wait" else 0.0)
        assert events == ([f"set_focus:{hwnd}:iconic=False"] if focus_available else [])
    finally:
        driver.close()


@pytest.mark.parametrize("foreground_snapshot", [7003, 0, None], ids=["metadata-errors", "no-foreground", "foreground-probe-error"])
def test_press_key_foreground_diagnostic_probe_errors_preserve_runtime_error(monkeypatch: pytest.MonkeyPatch, foreground_snapshot: int | None) -> None:
    hwnd, competing_hwnd = 7001, 7003
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    iconic = iter([False, False, False, True, True])  # The target minimizes after activation, before the dispatch check samples HWND.
    foreground = iter([competing_hwnd, hwnd, foreground_snapshot])

    def _fail_probe(*_args: object) -> None:
        raise OSError(r"probe failed at C:\Users\private-profile")

    def _foreground() -> int:
        handle = next(foreground)
        if handle is None:
            raise OSError(r"GetForegroundWindow failed at C:\Users\private-profile")
        return handle

    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: next(iconic))
    monkeypatch.setattr(driver, "_foreground_window_handle", _foreground)
    monkeypatch.setattr(driver, "_window_process_id", {hwnd: 8800, competing_hwnd: 9900}.__getitem__)
    monkeypatch.setattr(driver, "_process_executable_path", _fail_probe)
    monkeypatch.setattr(driver, "_window_owner_handle", _fail_probe)
    monkeypatch.setattr(driver, "_window_class_name", _fail_probe)

    try:
        with pytest.raises(RuntimeError, match="foreground window") as exc_info:
            driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
        message = str(exc_info.value)
        assert message.startswith(f"Could not verify the Windows target or an owned popup as the foreground window (hwnd={hwnd}). phase=pre_dispatch ")
        assert "target_pid=8800" in message
        assert f"fg_hwnd={foreground_snapshot}" in message
        assert "fg_source=diagnostic" in message
        assert f"fg_pid={9900 if foreground_snapshot else None}" in message
        assert "fg_process=None fg_class=None fg_owner_hwnd=None" in message
        assert "private-profile" not in message
        assert events == [f"set_focus:{hwnd}:iconic=False"]
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("action_label", "invoke", "expected_events"),
    [
        (
            "click_on_locator",
            lambda d: d.click_on(WindowsClickOnParams(target="Install button", locator={"title": "Install"})),
            ["child_window:iconic=False:focused=False", "rect:iconic=False:focused=False", "mouse_click:(240, 180):left"],
        ),
        (
            "click_on_point",
            lambda d: d.click_on(WindowsClickOnParams(target="Install button", point={"x": 240, "y": 180})),
            ["mouse_click:(240, 180):left"],
        ),
        (
            "double_click_on",
            lambda d: d.double_click_on(WindowsDoubleClickOnParams(target="Install button", locator={"title": "Install"})),
            ["child_window:iconic=False:focused=False", "rect:iconic=False:focused=False", "mouse_double_click:(240, 180):left"],
        ),
        (
            "right_click_on",
            lambda d: d.right_click_on(WindowsRightClickOnParams(target="Install button", locator={"title": "Install"})),
            ["child_window:iconic=False:focused=False", "rect:iconic=False:focused=False", "mouse_move:(240, 180)", "mouse_click:(240, 180):right"],
        ),
        (
            "type_text",
            lambda d: d.type_text(WindowsTypeTextParams(target="Popup input", locator={"automation_id": "Name"}, text="fsq", clear=True)),
            [
                "child_window:iconic=False:focused=False",
                "click:left:iconic=False:focused=False",
                "control_set_focus:iconic=False:focused=False",
                "type_keys:^a{BACKSPACE}:iconic=False:focused=False",
                "type_keys:fsq:iconic=False:focused=False",
            ],
        ),
        (
            "press_key",
            lambda d: d.press_key(WindowsPressKeyParams(key="{ENTER}")),
            ["window_type_keys:{ENTER}:iconic=False:focused=False"],
        ),
        (
            "hover_on",
            lambda d: d.hover_on(WindowsHoverOnParams(target="Install button", locator={"title": "Install"})),
            ["child_window:iconic=False:focused=False", "rect:iconic=False:focused=False", "mouse_move:(238, 180)", "mouse_move:(240, 180)"],
        ),
        (
            "scroll_on",
            lambda d: d.scroll_on(WindowsScrollOnParams(target="Popup list", locator={"automation_id": "List"}, wheel_dist=-3)),
            ["child_window:iconic=False:focused=False", "rect:iconic=False:focused=False", "mouse_scroll:(240, 180):-3"],
        ),
        (
            "drag_to",
            lambda d: d.drag_to(
                WindowsDragToParams(
                    target="Drag item",
                    source={"locator": {"automation_id": "Card"}},
                    destination={"offset": {"x": 15, "y": 0}},
                )
            ),
            [
                "child_window:iconic=False:focused=False",
                "rect:iconic=False:focused=False",
                "mouse_press:(240, 180):left",
                "mouse_move:(255, 180)",
                "mouse_release:(255, 180):left",
            ],
        ),
    ],
)
def test_interactions_skip_main_window_set_focus_when_owned_popup_is_already_foreground(
    monkeypatch: pytest.MonkeyPatch,
    action_label: str,
    invoke: Any,
    expected_events: list[str],
) -> None:
    hwnd, popup_hwnd = 7001, 7002
    events: list[str] = []
    state = {"iconic": False, "focused": False}
    window = _FakeInteractiveWindow(hwnd, 8800, events, state)
    mouse = _FakeMouse(events)
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    driver._set_focus_error = "stale_error"
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda _handle: (0, 0, 800, 600))
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: popup_hwnd)
    monkeypatch.setattr(driver, "_window_process_id", lambda _handle: 8800)
    monkeypatch.setattr(driver, "_window_owner_handle", {popup_hwnd: hwnd}.__getitem__)

    try:
        result = invoke(driver)
        assert result["status"] == "passed", f"{action_label} failed"
        assert events == expected_events
        if action_label != "type_text":
            assert driver._set_focus_error == "not_called"
    finally:
        driver.close()


@pytest.mark.parametrize("owner_error", [1400, 0, 5], ids=["invalid-hwnd", "invalid-hwnd-without-error", "other-winerror"])
def test_ensure_window_foreground_falls_back_to_set_focus_when_popup_disappears_during_precheck(
    monkeypatch: pytest.MonkeyPatch,
    owner_error: int,
) -> None:
    hwnd, popup = 7001, 7002
    events: list[str] = []
    native_error = OSError("GetWindow failed")
    native_error.winerror = owner_error
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver._bound_handle = hwnd
    observations = iter([popup, 0, hwnd, hwnd])
    popup_closed = False

    def _get_window(handle: int, command: int) -> int:
        nonlocal popup_closed
        assert (handle, command) == (popup, 4)
        popup_closed = True
        return 0

    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd or (handle == popup and not popup_closed))
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))
    monkeypatch.setattr(driver, "_window_process_id", lambda _handle: 8800)
    monkeypatch.setattr(_pywinauto, "_get_window_api", lambda: _get_window)
    monkeypatch.setattr(ctypes, "set_last_error", lambda _error: None, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: owner_error, raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda _error: native_error, raising=False)

    try:
        if owner_error == 5:
            with pytest.raises(OSError, match="GetWindow failed") as exc_info:
                driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
            assert exc_info.value is native_error
            assert events == []
        else:
            assert driver.press_key(WindowsPressKeyParams(key="{ENTER}"))["status"] == "passed"
            assert events == [f"set_focus:{hwnd}:iconic=False", "window_type_keys:{ENTER}:iconic=False:focused=True"]
    finally:
        driver.close()


def test_press_key_pre_dispatch_failure_after_skipped_focus_reports_set_focus_not_called(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd, competing_hwnd = 7001, 7003
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    monkeypatch.setattr(window, "set_focus", None)
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver._bound_handle = hwnd
    driver._set_focus_error = "stale_error"
    observations = iter([hwnd, competing_hwnd])
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))
    monkeypatch.setattr(driver, "_window_process_id", {hwnd: 8800, competing_hwnd: 9900}.__getitem__)
    monkeypatch.setattr(driver, "_process_executable_path", {9900: r"C:\Windows\explorer.exe"}.__getitem__)
    monkeypatch.setattr(driver, "_window_class_name", {competing_hwnd: "Shell_TrayWnd"}.__getitem__)
    monkeypatch.setattr(driver, "_window_owner_handle", {competing_hwnd: 0}.__getitem__)

    try:
        with pytest.raises(RuntimeError, match=r"phase=pre_dispatch.*set_focus_error=not_called"):
            driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
        assert events == []
    finally:
        driver.close()


def test_pre_dispatch_recovers_once_when_unrelated_process_steals_focus_after_skipped_set_focus(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd, competing_hwnd = 7001, 7003
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver._bound_handle = hwnd
    # Initial precheck sees hwnd (skips set_focus); pre_dispatch sees external rgnupdt.exe;
    # single recovery calls set_focus() -> _wait_for_foreground sees hwnd -> final pre_dispatch sees hwnd.
    observations = iter([hwnd, competing_hwnd, competing_hwnd, hwnd, hwnd])
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))
    monkeypatch.setattr(driver, "_window_process_id", {hwnd: 8800, competing_hwnd: 9900}.__getitem__)
    monkeypatch.setattr(driver, "_process_executable_path", {9900: r"C:\Windows\System32\rgnupdt.exe"}.__getitem__)
    monkeypatch.setattr(driver, "_window_class_name", {competing_hwnd: "ConsoleWindowClass"}.__getitem__)
    monkeypatch.setattr(driver, "_window_owner_handle", {competing_hwnd: 0}.__getitem__)
    sleeps: list[float] = []
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))

    try:
        assert driver.press_key(WindowsPressKeyParams(key="{ENTER}"))["status"] == "passed"
        assert events == [f"set_focus:{hwnd}:iconic=False", "window_type_keys:{ENTER}:iconic=False:focused=True"]
    finally:
        driver.close()


def test_pre_dispatch_recovery_fails_when_unrelated_process_remains_foreground(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd, competing_hwnd = 7001, 7003
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver._bound_handle = hwnd
    # Initial precheck sees hwnd; pre_dispatch sees competing_hwnd; recovery sees competing_hwnd -> hwnd -> competing_hwnd.
    observations = iter([hwnd, competing_hwnd, competing_hwnd, hwnd, competing_hwnd])
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))
    monkeypatch.setattr(driver, "_window_process_id", {hwnd: 8800, competing_hwnd: 9900}.__getitem__)
    monkeypatch.setattr(driver, "_process_executable_path", {9900: r"C:\Windows\System32\rgnupdt.exe"}.__getitem__)
    monkeypatch.setattr(driver, "_window_class_name", {competing_hwnd: "ConsoleWindowClass"}.__getitem__)
    monkeypatch.setattr(driver, "_window_owner_handle", {competing_hwnd: 0}.__getitem__)
    sleeps: list[float] = []
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))

    try:
        with pytest.raises(RuntimeError, match=r"phase=pre_dispatch.*fg_process=rgnupdt\.exe.*set_focus_error=not_raised"):
            driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
        assert events == [f"set_focus:{hwnd}:iconic=False"]
    finally:
        driver.close()


def test_pre_dispatch_does_not_recover_more_than_once_per_action_even_if_recovery_short_circuits(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd, competing_hwnd = 7001, 7003
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver._bound_handle = hwnd
    ensure_calls = 0
    orig_ensure = driver._ensure_window_foreground

    def _counting_ensure(w: Any = None) -> tuple[Any, int | None]:
        nonlocal ensure_calls
        ensure_calls += 1
        return orig_ensure(w)

    # _type_text calls _ensure_window_foreground (sees hwnd, skips set_focus), then:
    # 1st _require_foreground: sees competing_hwnd -> enters single recovery -> _ensure_window_foreground
    #   sees hwnd (short-circuits, leaving _set_focus_error="not_called") -> final check sees hwnd.
    # 2nd _require_foreground (after click_input, before control.set_focus): sees competing_hwnd ->
    #   must NOT re-enter _ensure_window_foreground a second time for the same action.
    observations = iter([hwnd, competing_hwnd, hwnd, hwnd, competing_hwnd])

    class _Control:
        def click_input(self) -> None:
            events.append("control_click_input")

        def set_focus(self) -> None:
            events.append("control_set_focus")

        def type_keys(self, text: str, **_kwargs: Any) -> None:
            events.append(f"control_type_keys:{text}")

    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_ensure_window_foreground", _counting_ensure)
    monkeypatch.setattr(driver, "_control_with_retry_flag", lambda _params: (_Control(), False))
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))
    monkeypatch.setattr(driver, "_window_process_id", {hwnd: 8800, competing_hwnd: 9900}.__getitem__)
    monkeypatch.setattr(driver, "_process_executable_path", {9900: r"C:\Windows\System32\rgnupdt.exe"}.__getitem__)
    monkeypatch.setattr(driver, "_window_class_name", {competing_hwnd: "ConsoleWindowClass"}.__getitem__)
    monkeypatch.setattr(driver, "_window_owner_handle", {competing_hwnd: 0}.__getitem__)

    try:
        with pytest.raises(RuntimeError, match=r"phase=pre_dispatch.*fg_process=rgnupdt\.exe"):
            driver.type_text(WindowsTypeTextParams(locator={"title": "Address"}, text="abc"))
        # Initial entry + at most one recovery call; never a second recovery.
        assert ensure_calls == 2
        assert events == ["control_click_input"]
    finally:
        driver.close()


@pytest.mark.parametrize("case", ["already_focused", "minimized", "same_pid_unowned"])
def test_pre_dispatch_skips_recovery_for_disallowed_cases(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    hwnd, competing_hwnd = 7001, 7003
    target_pid = 8800
    competing_pid = target_pid if case == "same_pid_unowned" else 9900
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, target_pid, events, {"iconic": False, "focused": False})
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    driver._bound_handle = hwnd

    if case == "already_focused":
        # Initial activation sees competing_hwnd -> calls set_focus() -> sees hwnd; pre_dispatch sees competing_hwnd.
        observations = iter([competing_hwnd, hwnd, competing_hwnd])
        iconic_states = iter([False, False, False, False])
    elif case == "minimized":
        # Initial activation sees hwnd (not iconic); before pre_dispatch target becomes minimized.
        observations = iter([hwnd, competing_hwnd])
        iconic_states = iter([False, False, True, True, True])
    else:
        # Initial activation sees hwnd; pre_dispatch sees an unowned sibling window of the same PID.
        observations = iter([hwnd, competing_hwnd])
        iconic_states = iter([False, False, False, False])

    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: next(iconic_states, False))
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))
    monkeypatch.setattr(driver, "_window_process_id", {hwnd: target_pid, competing_hwnd: competing_pid}.__getitem__)
    monkeypatch.setattr(driver, "_process_executable_path", {competing_pid: r"C:\Windows\System32\rgnupdt.exe"}.__getitem__)
    monkeypatch.setattr(driver, "_window_class_name", {competing_hwnd: "ConsoleWindowClass"}.__getitem__)
    monkeypatch.setattr(driver, "_window_owner_handle", {competing_hwnd: 0}.__getitem__)
    sleeps: list[float] = []
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))

    try:
        with pytest.raises(RuntimeError, match=r"phase=pre_dispatch"):
            driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
        expected_events = [f"set_focus:{hwnd}:iconic=False"] if case == "already_focused" else []
        assert events == expected_events
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("phase", "warning_action", "deny_profiler_removal"),
    [
        ("activation_wait", "always", False),
        ("activation_wait", "ignore", False),
        ("activation_wait", "error", False),
        ("pre_dispatch", "always", False),
        ("activation_wait", "always", True),
        ("activation_wait", "error", True),
    ],
)
def test_foreground_diagnostic_observes_uia_warning_without_changing_warning_policy(monkeypatch: pytest.MonkeyPatch, phase: str, warning_action: str, deny_profiler_removal: bool) -> None:
    def _set_focus() -> None:
        warnings.warn("The window has not been focused due to COMError: private-uia-error", RuntimeWarning, stacklevel=1)

    # Model the pinned UIA wrapper's direct warning without initializing COM on the test thread.
    monkeypatch.setattr(_set_focus, "__module__", "pywinauto.controls.uiawrapper")

    if deny_profiler_removal:

        def _setprofile(callback: Any) -> None:
            if callback is None:
                raise PermissionError("Runtime audit hook denied profiler removal")
            sys.setprofile(callback)

        monkeypatch.setattr(_pywinauto, "sys", SimpleNamespace(getprofile=sys.getprofile, setprofile=_setprofile))

    hwnd = 7001
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})
    warning_target = window if phase == "activation_wait" else window._wrapper
    monkeypatch.setattr(warning_target, "set_focus", _set_focus)
    foreground = iter([hwnd, hwnd, hwnd] if phase == "pre_dispatch" else [])
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_window_process_id", lambda _handle: None)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(foreground, 0))
    sleeps: list[float] = []
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))

    def _invoke_action() -> None:
        if phase == "activation_wait":
            driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
        else:
            driver.type_text(WindowsTypeTextParams(target="Search", locator={"title": "Search"}, text="input", clear=False))

    try:
        with warnings.catch_warnings(record=True) as emitted:
            warnings.simplefilter(warning_action, RuntimeWarning)
            if warning_action == "error":
                with pytest.raises(RuntimeWarning, match="The window has not been focused"):
                    driver.press_key(WindowsPressKeyParams(key="{ENTER}"))
                assert not sleeps
            else:
                with pytest.raises(RuntimeError, match="foreground window") as exc_info:
                    _invoke_action()
                message = str(exc_info.value)
                assert f"phase={phase}" in message
                assert "set_focus_error=warning" in message
                assert "private-uia-error" not in message
                if phase == "pre_dispatch":
                    assert not sleeps
                    assert events == ["child_window:iconic=False:focused=False", "click:left:iconic=False:focused=False"]
        assert [item.category for item in emitted] == ([RuntimeWarning] if warning_action == "always" else [])
    finally:
        driver.close()


def test_scroll_does_not_dispatch_after_focus_changes_during_control_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd = 7001
    events: list[str] = []
    state = {"iconic": False, "focused": False}
    window = _FakeInteractiveWindow(hwnd, 8800, events, state)
    original_child_window = window.child_window

    def _child_window(**kwargs: object) -> _FakeControlSpec:
        control = original_child_window(**kwargs)
        state["focused"] = False
        return control

    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    monkeypatch.setattr(window, "child_window", _child_window)
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_mouse_module", lambda: _FakeMouse(events))
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd if state["focused"] else 7003)
    monkeypatch.setattr(driver, "_window_process_id", lambda _handle: 8800)
    monkeypatch.setattr(driver, "_window_owner_handle", lambda _handle: 0)

    try:
        with pytest.raises(RuntimeError, match="foreground window"):
            driver.scroll_on(WindowsScrollOnParams(target="List", locator={"title": "List"}, wheel_dist=1))
        assert events == [
            f"set_focus:{hwnd}:iconic=False",
            "child_window:iconic=False:focused=True",
            "rect:iconic=False:focused=False",
        ]
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("fg_hwnd", "is_iconic"),
    [
        (7001, False),  # The target itself is foreground.
        (7002, False),  # An owned popup is foreground.
        (7003, False),  # An unrelated same-process sibling is foreground.
        (9100, False),  # An unrelated process is foreground.
        (9100, True),  # The target is minimized and must be restored without activation.
    ],
)
def test_screenshot_uses_only_bound_hwnd_even_if_foreground_changes_during_capture(monkeypatch: pytest.MonkeyPatch, fg_hwnd: int, is_iconic: bool) -> None:
    target_hwnd = 7001
    target_pid = 8800
    events: list[str] = []
    iconic_state = {"iconic": is_iconic}
    foreground = [fg_hwnd]

    class _BoundWindow:
        handle = target_hwnd
        process_id = target_pid

        def capture_as_image(self) -> Image.Image:
            pytest.fail("A bound Win32 window must never be captured with a desktop grab.")

    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _BoundWindow())
    monkeypatch.setattr(driver, "_is_win32_window", lambda hwnd: hwnd == target_hwnd)
    monkeypatch.setattr(ImageGrab, "grab", lambda **kwargs: pytest.fail("The driver must not grab desktop pixels."))
    monkeypatch.setattr(driver, "_is_window_iconic", lambda hwnd: hwnd == target_hwnd and iconic_state["iconic"])

    def _restore_no_activate(hwnd: int, *, activate: bool = True) -> None:
        assert foreground[0] == fg_hwnd
        events.append(f"restore:{hwnd}:activate={activate}")
        iconic_state["iconic"] = False

    def _reminimize_no_activate(hwnd: int) -> None:
        assert foreground[0] == 9999
        events.append(f"minimize_no_activate:{hwnd}")
        iconic_state["iconic"] = True

    monkeypatch.setattr(driver, "_restore_window", _restore_no_activate)
    monkeypatch.setattr(driver, "_minimize_window_no_activate", _reminimize_no_activate)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: foreground[0])
    monkeypatch.setattr(driver, "_window_process_id", lambda hwnd: target_pid if hwnd in (7001, 7002, 7003) else 4444)

    def _fake_print_window(hwnd: int) -> Image.Image:
        assert hwnd == target_hwnd
        assert iconic_state["iconic"] is False
        foreground[0] = 9999
        events.append(f"print_window:{hwnd}")
        return Image.new("RGB", (80, 60), (220, 40, 30))

    monkeypatch.setattr(driver, "_capture_window_via_print_window", _fake_print_window)

    try:
        png_bytes = driver.screenshot()
        assert foreground == [9999]
        if is_iconic:
            assert events == [
                f"restore:{target_hwnd}:activate=False",
                f"print_window:{target_hwnd}",
                f"minimize_no_activate:{target_hwnd}",
            ]
            assert iconic_state["iconic"] is True
        else:
            assert events == [f"print_window:{target_hwnd}"]
        decoded = Image.open(BytesIO(png_bytes))
        assert decoded.format == "PNG"
        assert decoded.size == (80, 60)
        assert decoded.getpixel((5, 5)) == (220, 40, 30)
    finally:
        driver.close()


@pytest.mark.parametrize("is_iconic", [False, True])
def test_screenshot_raises_when_print_window_fails_without_a_desktop_fallback(
    monkeypatch: pytest.MonkeyPatch,
    is_iconic: bool,
) -> None:
    target_hwnd = 7001
    iconic = is_iconic

    class _BoundWindow:
        handle = target_hwnd
        process_id = 8800

        def capture_as_image(self) -> Image.Image:
            pytest.fail("The driver must not grab desktop pixels on PrintWindow failure.")

    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _BoundWindow())
    monkeypatch.setattr(driver, "_is_win32_window", lambda hwnd: hwnd == target_hwnd)
    monkeypatch.setattr(ImageGrab, "grab", lambda **kwargs: pytest.fail("The driver must not grab desktop pixels on PrintWindow failure."))
    monkeypatch.setattr(driver, "_window_process_id", lambda _hwnd: 8800)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _hwnd: iconic)

    def _restore(hwnd: int, *, activate: bool) -> None:
        nonlocal iconic
        assert hwnd == target_hwnd
        assert not activate
        iconic = False

    def _minimize(hwnd: int) -> None:
        nonlocal iconic
        assert hwnd == target_hwnd
        iconic = True

    def _fail_capture(hwnd: int) -> Image.Image:
        assert hwnd == target_hwnd
        assert not iconic
        raise RuntimeError(f"Win32 PrintWindow(PW_RENDERFULLCONTENT) failed for the bound window (hwnd={hwnd}).")

    monkeypatch.setattr(driver, "_restore_window", _restore)
    monkeypatch.setattr(driver, "_minimize_window_no_activate", _minimize)
    monkeypatch.setattr(driver, "_capture_window_via_print_window", _fail_capture)

    try:
        with pytest.raises(RuntimeError, match=r"PrintWindow\(PW_RENDERFULLCONTENT\) failed"):
            driver.screenshot()
        assert iconic == is_iconic
    finally:
        driver.close()


def test_screenshot_rejects_render_if_bound_handle_changes_ownership_during_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    class _BoundWindow:
        handle = 7001

    owner_pid = 8800

    def _capture(hwnd: int) -> Image.Image:
        nonlocal owner_pid
        assert hwnd == _BoundWindow.handle
        owner_pid = 8801
        return Image.new("RGB", (16, 16), (1, 2, 3))

    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _BoundWindow())
    monkeypatch.setattr(driver, "_is_win32_window", lambda hwnd: hwnd == _BoundWindow.handle)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _hwnd: False)
    monkeypatch.setattr(driver, "_window_process_id", lambda _hwnd: owner_pid)
    monkeypatch.setattr(driver, "_capture_window_via_print_window", _capture)
    try:
        with pytest.raises(RuntimeError, match="target disappeared or changed ownership"):
            driver.screenshot()
    finally:
        driver.close()


def test_screenshot_non_win32_fake_handle_preserves_wrapper_capture_and_missing_image_error() -> None:
    class _FakeHandleWindow:
        handle = 101  # Not a real Win32 HWND

        def __init__(self, image: Image.Image | None) -> None:
            self._image = image

        def capture_as_image(self) -> Image.Image | None:
            return self._image

    driver = PywinautoWindowsDriver(window_title_re=".*Fake")
    driver._resolve_main_window = lambda **kwargs: _FakeHandleWindow(Image.new("RGB", (16, 16), (1, 2, 3)))  # type: ignore[method-assign]
    try:
        png = driver.screenshot()
        assert Image.open(BytesIO(png)).size == (16, 16)

        driver._resolve_main_window = lambda **kwargs: _FakeHandleWindow(None)  # type: ignore[method-assign]
        with pytest.raises(ConfigurationError, match="Windows screenshot capture returned no image"):
            driver.screenshot()
    finally:
        driver.close()


def test_screenshot_composites_visible_owned_popups_in_bottom_to_top_z_order_via_print_window(monkeypatch: pytest.MonkeyPatch) -> None:
    target_hwnd = 7001
    bottom_popup = 7002
    top_popup = 7003
    target_pid = 8800

    class _BoundWindow:
        handle = target_hwnd
        process_id = target_pid

        def capture_as_image(self) -> Image.Image:
            pytest.fail("The driver must not grab desktop pixels when compositing owned popups.")

    captured_hwnds: list[int] = []

    def _capture(hwnd: int) -> Image.Image:
        captured_hwnds.append(hwnd)
        if hwnd == target_hwnd:
            return Image.new("RGB", (40, 40), (10, 20, 30))
        if hwnd == bottom_popup:
            return Image.new("RGB", (16, 16), (0, 200, 0))
        if hwnd == top_popup:
            return Image.new("RGB", (10, 10), (200, 0, 0))
        raise AssertionError(f"Unexpected hwnd captured: {hwnd}")

    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _BoundWindow())
    monkeypatch.setattr(driver, "_is_win32_window", lambda hwnd: hwnd in {target_hwnd, bottom_popup, top_popup})
    monkeypatch.setattr(ImageGrab, "grab", lambda **kwargs: pytest.fail("The driver must not grab desktop pixels."))
    monkeypatch.setattr(driver, "_window_process_id", lambda hwnd: target_pid if hwnd in {target_hwnd, bottom_popup, top_popup} else None)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _hwnd: False)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda hwnd: (100, 50, 140, 90) if hwnd == target_hwnd else None)
    monkeypatch.setattr(
        driver,
        "_enumerate_visible_owned_popups",
        lambda hwnd, pid, base_rect: [(bottom_popup, (105, 55, 121, 71)), (top_popup, (110, 60, 120, 70))],
    )
    monkeypatch.setattr(driver, "_capture_window_via_print_window", _capture)

    try:
        png_bytes = driver.screenshot()
        decoded = Image.open(BytesIO(png_bytes))
        assert captured_hwnds == [target_hwnd, bottom_popup, top_popup]
        assert decoded.size == (40, 40)
        assert decoded.getpixel((1, 1)) == (10, 20, 30)
        assert decoded.getpixel((6, 6)) == (0, 200, 0)
        assert decoded.getpixel((12, 12)) == (200, 0, 0)
    finally:
        driver.close()


def test_screenshot_skips_transient_or_failed_owned_popups_without_failing_base_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    target_hwnd = 7001
    failing_popup = 7002
    changed_pid_popup = 7003
    valid_popup = 7004
    target_pid = 8800

    class _BoundWindow:
        handle = target_hwnd
        process_id = target_pid

    def _capture(hwnd: int) -> Image.Image:
        if hwnd == target_hwnd:
            return Image.new("RGB", (30, 30), (10, 20, 30))
        if hwnd == failing_popup:
            raise RuntimeError("Popup disappeared before PrintWindow.")
        if hwnd == changed_pid_popup:
            return Image.new("RGB", (10, 10), (255, 255, 0))
        if hwnd == valid_popup:
            return Image.new("RGB", (8, 8), (0, 180, 255))
        raise AssertionError(f"Unexpected hwnd: {hwnd}")

    pid_calls: dict[int, int] = {changed_pid_popup: 0}

    def _pid(hwnd: int) -> int | None:
        if hwnd == changed_pid_popup:
            pid_calls[changed_pid_popup] += 1
            return 9999
        return target_pid if hwnd in {target_hwnd, failing_popup, valid_popup} else None

    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _BoundWindow())
    monkeypatch.setattr(driver, "_is_win32_window", lambda hwnd: hwnd == target_hwnd)
    monkeypatch.setattr(driver, "_window_process_id", _pid)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _hwnd: False)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda hwnd: (100, 50, 130, 80) if hwnd == target_hwnd else None)
    monkeypatch.setattr(
        driver,
        "_enumerate_visible_owned_popups",
        lambda hwnd, pid, base_rect: [
            (failing_popup, (102, 52, 112, 62)),
            (changed_pid_popup, (105, 55, 115, 65)),
            (valid_popup, (118, 68, 126, 76)),
        ],
    )
    monkeypatch.setattr(driver, "_capture_window_via_print_window", _capture)

    try:
        png_bytes = driver.screenshot()
        decoded = Image.open(BytesIO(png_bytes))
        assert decoded.getpixel((3, 3)) == (10, 20, 30)
        assert decoded.getpixel((6, 6)) == (10, 20, 30)
        assert decoded.getpixel((20, 20)) == (0, 180, 255)
    finally:
        driver.close()


def test_capture_visual_frame_with_mapping_also_composites_visible_owned_popups(monkeypatch: pytest.MonkeyPatch) -> None:
    target_hwnd = 7001
    popup_hwnd = 7002
    target_pid = 8800

    class _BoundWindow:
        handle = target_hwnd
        process_id = target_pid

    def _capture(hwnd: int) -> Image.Image:
        if hwnd == target_hwnd:
            return Image.new("RGB", (30, 30), (5, 10, 15))
        if hwnd == popup_hwnd:
            return Image.new("RGB", (10, 10), (100, 200, 50))
        raise AssertionError(f"Unexpected hwnd: {hwnd}")

    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _BoundWindow())
    monkeypatch.setattr(driver, "_is_win32_window", lambda hwnd: hwnd == target_hwnd)
    monkeypatch.setattr(driver, "_window_process_id", lambda hwnd: target_pid if hwnd in {target_hwnd, popup_hwnd} else None)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _hwnd: False)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda hwnd: (100, 50, 130, 80) if hwnd == target_hwnd else None)
    monkeypatch.setattr(driver, "_primary_screen_size", lambda _window: (1920, 1080))
    monkeypatch.setattr(
        driver,
        "_enumerate_visible_owned_popups",
        lambda hwnd, pid, base_rect: [(popup_hwnd, (108, 58, 118, 68))],
    )
    monkeypatch.setattr(driver, "_capture_window_via_print_window", _capture)

    try:
        png_bytes, active_rect, pointer_size = driver.capture_visual_frame_with_mapping()
        decoded = Image.open(BytesIO(png_bytes))
        assert active_rect == (100, 50, 130, 80)
        assert pointer_size == (1920, 1080)
        assert decoded.getpixel((2, 2)) == (5, 10, 15)
        assert decoded.getpixel((10, 10)) == (100, 200, 50)
    finally:
        driver.close()


@pytest.mark.skipif(os.name != "nt", reason="Live Win32 GDI PrintWindow smoke test requires Windows")
def test_live_win32_print_window_captures_background_hwnd_without_gdi_handle_leaks(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes
    import threading
    from ctypes import wintypes

    assert PW_RENDERFULLCONTENT == 0x00000002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    create_window_ex = user32.CreateWindowExW
    create_window_ex.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    create_window_ex.restype = wintypes.HWND

    destroy_window = user32.DestroyWindow
    destroy_window.argtypes = [wintypes.HWND]
    destroy_window.restype = wintypes.BOOL

    show_window = user32.ShowWindow
    show_window.argtypes = [wintypes.HWND, ctypes.c_int]
    show_window.restype = wintypes.BOOL

    update_window = user32.UpdateWindow
    update_window.argtypes = [wintypes.HWND]
    update_window.restype = wintypes.BOOL

    peek_message = user32.PeekMessageW
    peek_message.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
    peek_message.restype = wintypes.BOOL

    translate_message = user32.TranslateMessage
    translate_message.argtypes = [ctypes.POINTER(wintypes.MSG)]
    translate_message.restype = wintypes.BOOL

    dispatch_message = user32.DispatchMessageW
    dispatch_message.argtypes = [ctypes.POINTER(wintypes.MSG)]
    dispatch_message.restype = ctypes.c_ssize_t

    get_current_process = kernel32.GetCurrentProcess
    get_current_process.argtypes = []
    get_current_process.restype = wintypes.HANDLE

    get_gui_resources = user32.GetGuiResources
    get_gui_resources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    get_gui_resources.restype = wintypes.DWORD

    get_module_handle = kernel32.GetModuleHandleW
    get_module_handle.argtypes = [wintypes.LPCWSTR]
    get_module_handle.restype = wintypes.HMODULE

    ws_popup = 0x80000000
    ws_ex_toolwindow = 0x00000080
    ws_ex_noactivate = 0x08000000
    sw_shownoactivate = 4
    pm_remove = 0x0001
    gr_gdiobjects = 0

    ready = threading.Event()
    stop = threading.Event()
    created_hwnd: dict[str, int] = {}

    def _ui_window_thread() -> None:
        hinstance = get_module_handle(None)
        hwnd_val = create_window_ex(
            ws_ex_toolwindow | ws_ex_noactivate,
            "STATIC",
            "FSQPrintWindowSmoke",
            ws_popup,
            50,
            50,
            140,
            90,
            None,
            None,
            hinstance,
            None,
        )
        if hwnd_val:
            show_window(hwnd_val, sw_shownoactivate)
            update_window(hwnd_val)
            created_hwnd["hwnd"] = int(hwnd_val)
        ready.set()
        if not hwnd_val:
            return
        msg = wintypes.MSG()
        while not stop.is_set():
            while peek_message(ctypes.byref(msg), None, 0, 0, pm_remove):
                translate_message(ctypes.byref(msg))
                dispatch_message(ctypes.byref(msg))
            stop.wait(0.005)
        destroy_window(hwnd_val)

    ui_thread = threading.Thread(target=_ui_window_thread, daemon=True)
    ui_thread.start()
    assert ready.wait(5.0), "Timed out creating Win32 smoke test window"
    hwnd = created_hwnd.get("hwnd", 0)
    assert hwnd > 0, "CreateWindowExW failed to create test STATIC window"

    driver = PywinautoWindowsDriver(window_title_re="FSQPrintWindowSmoke")
    proc_handle = get_current_process()
    try:
        assert driver._is_win32_window(hwnd) is True

        # Warm up PIL imports before measuring steady-state GDI handle count across repeated captures.
        first_img = driver._capture_window_via_print_window(hwnd)
        assert first_img.mode == "RGB"
        assert first_img.size == (140, 90)

        gdi_before = int(get_gui_resources(proc_handle, gr_gdiobjects))
        for _ in range(5):
            captured = driver._capture_window_via_print_window(hwnd)
            assert captured.size == (140, 90)
        gdi_after = int(get_gui_resources(proc_handle, gr_gdiobjects))
        assert gdi_after <= gdi_before, f"GDI handle leak detected: before={gdi_before}, after={gdi_after}"

        # Also exercise full driver.screenshot() routing through PrintWindow on the worker executor.
        class _LiveBoundWindow:
            handle = hwnd

            def capture_as_image(self) -> Image.Image:
                raise AssertionError("Expected occluded path to use Win32 PrintWindow")

        monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _LiveBoundWindow())
        png_bytes = driver.screenshot()
        decoded = Image.open(BytesIO(png_bytes))
        assert decoded.format == "PNG"
        assert decoded.size == (140, 90)
    finally:
        driver.close()
        stop.set()
        ui_thread.join(timeout=5.0)


@pytest.mark.skipif(os.name != "nt", reason="Live UIA minimized window resolution test requires Windows")
def test_live_uia_minimized_window_resolves_for_lossless_screenshot_and_restores_before_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes
    import sys
    import threading
    import uuid
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32

    wndproc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    def_window_proc = user32.DefWindowProcW
    def_window_proc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    def_window_proc.restype = ctypes.c_ssize_t

    class _WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", wndproc_type),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    register_class = user32.RegisterClassW
    register_class.argtypes = [ctypes.POINTER(_WNDCLASSW)]
    register_class.restype = wintypes.ATOM

    unregister_class = user32.UnregisterClassW
    unregister_class.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    unregister_class.restype = wintypes.BOOL

    create_window_ex = user32.CreateWindowExW
    create_window_ex.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    create_window_ex.restype = wintypes.HWND

    destroy_window = user32.DestroyWindow
    destroy_window.argtypes = [wintypes.HWND]
    destroy_window.restype = wintypes.BOOL

    show_window = user32.ShowWindow
    show_window.argtypes = [wintypes.HWND, ctypes.c_int]
    show_window.restype = wintypes.BOOL

    update_window = user32.UpdateWindow
    update_window.argtypes = [wintypes.HWND]
    update_window.restype = wintypes.BOOL

    peek_message = user32.PeekMessageW
    peek_message.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
    peek_message.restype = wintypes.BOOL

    translate_message = user32.TranslateMessage
    translate_message.argtypes = [ctypes.POINTER(wintypes.MSG)]
    translate_message.restype = wintypes.BOOL

    dispatch_message = user32.DispatchMessageW
    dispatch_message.argtypes = [ctypes.POINTER(wintypes.MSG)]
    dispatch_message.restype = ctypes.c_ssize_t

    create_solid_brush = gdi32.CreateSolidBrush
    create_solid_brush.argtypes = [wintypes.COLORREF]
    create_solid_brush.restype = wintypes.HBRUSH

    delete_object = gdi32.DeleteObject
    delete_object.argtypes = [wintypes.HGDIOBJ]
    delete_object.restype = wintypes.BOOL

    get_module_handle = kernel32.GetModuleHandleW
    get_module_handle.argtypes = [wintypes.LPCWSTR]
    get_module_handle.restype = wintypes.HMODULE

    @wndproc_type
    def _wnd_proc(hwnd_arg: int, msg_arg: int, wparam_arg: int, lparam_arg: int) -> int:
        return int(def_window_proc(hwnd_arg, msg_arg, wparam_arg, lparam_arg))

    unique = uuid.uuid4().hex[:8]
    class_name = f"FSQUiaMinClass_{unique}"
    window_title = f"FSQUiaMinWindow_{unique}"
    ws_overlappedwindow = 0x00CF0000
    sw_shownoactivate = 4
    sw_minimize = 6
    pm_remove = 0x0001

    ready = threading.Event()
    stop = threading.Event()
    created: dict[str, int] = {}

    def _ui_thread_main() -> None:
        hinst = get_module_handle(None)
        brush = create_solid_brush(0x0022AA44)  # BGR -> RGB(68, 170, 34)
        wc = _WNDCLASSW()
        wc.lpfnWndProc = _wnd_proc
        wc.hInstance = hinst
        wc.hbrBackground = brush
        wc.lpszClassName = class_name
        register_class(ctypes.byref(wc))
        hwnd_val = create_window_ex(
            0,
            class_name,
            window_title,
            ws_overlappedwindow,
            120,
            120,
            260,
            180,
            None,
            None,
            hinst,
            None,
        )
        if hwnd_val:
            show_window(hwnd_val, sw_shownoactivate)
            update_window(hwnd_val)
            show_window(hwnd_val, sw_minimize)
            created["hwnd"] = int(hwnd_val)
        ready.set()
        if hwnd_val:
            msg = wintypes.MSG()
            while not stop.is_set():
                while peek_message(ctypes.byref(msg), None, 0, 0, pm_remove):
                    translate_message(ctypes.byref(msg))
                    dispatch_message(ctypes.byref(msg))
                stop.wait(0.005)
            destroy_window(hwnd_val)
        unregister_class(class_name, hinst)
        if brush:
            delete_object(brush)

    ui_thread = threading.Thread(target=_ui_thread_main, daemon=True)
    ui_thread.start()
    assert ready.wait(5.0), "Timed out creating minimized UIA test window"
    hwnd = created.get("hwnd", 0)
    assert hwnd > 0

    # Exercise BOTH real UIA resolution paths without monkeypatching _resolve_main_window:
    # 1. window_title_re-only driver: screenshot() resolves minimized UIA window, captures full client surface via PrintWindow,
    #    and leaves the window minimized (lossless observation).
    title_driver = PywinautoWindowsDriver(window_title_re=f"^{window_title}$", backend_kind="uia")
    # 2. app_path-launched driver: _select_target_window resolves minimized UIA window via PID/exe match and press_key restores it.
    app_driver = PywinautoWindowsDriver(app_path=sys.executable, window_title_re=f"^{window_title}$", backend_kind="uia")
    app_driver._launched = True
    app_driver._launched_pid = os.getpid()
    app_driver._owns_process = False
    app_driver._pre_existing_handles = set()
    app_driver._pre_existing_pids = {os.getpid()}

    try:
        assert title_driver._is_window_iconic(hwnd) is True

        png_bytes = title_driver.screenshot()
        decoded = Image.open(BytesIO(png_bytes))
        assert decoded.format == "PNG"
        assert decoded.width >= 200
        assert decoded.height >= 120
        # Window MUST remain minimized after read-only screenshot observation.
        assert title_driver._is_window_iconic(hwnd) is True

        # Keep live window resolution and restoration, but do not depend on whether Windows grants
        # this CI process the foreground or emit any host keyboard input.
        from pywinauto.base_wrapper import BaseWrapper
        from pywinauto.controls.uiawrapper import UIAWrapper

        foreground = 0

        def _set_focus(wrapper: UIAWrapper) -> None:
            nonlocal foreground
            assert wrapper.handle == hwnd
            assert not app_driver._is_window_iconic(hwnd)
            foreground = hwnd

        monkeypatch.setattr(UIAWrapper, "set_focus", _set_focus)
        monkeypatch.setattr(app_driver, "_foreground_window_handle", lambda: foreground)
        monkeypatch.setattr(BaseWrapper, "type_keys", lambda self, *a, **kw: self)
        press_res = app_driver.press_key(WindowsPressKeyParams(key="{VK_SHIFT}"))
        assert press_res["status"] == "passed"
        assert app_driver._bound_handle == hwnd
        # Interaction action MUST have restored the minimized window!
        assert app_driver._is_window_iconic(hwnd) is False
    finally:
        title_driver.close()
        app_driver.close()
        stop.set()
        ui_thread.join(timeout=5.0)


def test_pywinauto_driver_point_actions_enforce_bound_window_bounds_and_foreground(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    state = {"iconic": True, "focused": False}
    hwnd = 6100
    window = _FakeInteractiveWindow(hwnd, 8800, events, state)
    mouse = _FakeMouse(events)
    driver = PywinautoWindowsDriver(window_title_re=".*CanvasApp")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)
    monkeypatch.setattr(driver, "_is_win32_window", lambda candidate: candidate == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda candidate: candidate == hwnd and state["iconic"])
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd if state["focused"] else 0)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda candidate: (100, 200, 500, 600) if candidate == hwnd else None)

    def _restore(candidate: int, *, activate: bool = True) -> None:
        assert candidate == hwnd
        assert activate is True
        state["iconic"] = False
        events.append(f"restore:{candidate}")

    monkeypatch.setattr(driver, "_restore_window", _restore)
    try:
        assert driver.click_on(WindowsClickOnParams(point={"x": 250, "y": 350}))["status"] == "passed"
        assert driver.double_click_on(WindowsDoubleClickOnParams(point={"x": 260, "y": 360}))["status"] == "passed"
        assert driver.right_click_on(WindowsRightClickOnParams(point={"x": 270, "y": 370}))["status"] == "passed"
        assert driver.hover_on(WindowsHoverOnParams(point={"x": 280, "y": 380}))["status"] == "passed"
        assert driver.scroll_on(WindowsScrollOnParams(point={"x": 290, "y": 390}, wheel_dist=-2))["status"] == "passed"
        assert events == [
            f"restore:{hwnd}",
            f"set_focus:{hwnd}:iconic=False",
            "mouse_click:(250, 350):left",
            "mouse_double_click:(260, 360):left",
            "mouse_move:(270, 370)",
            "mouse_click:(270, 370):right",
            "mouse_move:(278, 380)",
            "mouse_move:(280, 380)",
            "mouse_scroll:(290, 390):-2",
        ]

        # Out-of-bounds screen point raises LookupError without dispatching host mouse input.
        events.clear()
        with pytest.raises(LookupError, match="outside the bound window bounds"):
            driver.click_on(WindowsClickOnParams(point={"x": 500, "y": 350}))
        assert events == []
    finally:
        driver.close()


def test_pywinauto_driver_sample_color_supports_image_and_verified_pointer_spaces(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd = 6200
    state = {"iconic": False, "focused": True}
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, 8900, events, state)
    driver = PywinautoWindowsDriver(window_title_re=".*ColorApp")
    driver._bound_handle = hwnd

    img = Image.new("RGB", (60, 40), (18, 52, 86))
    for px in range(20, 30):
        for py in range(10, 20):
            img.putpixel((px, py), (220, 60, 40))

    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_is_win32_window", lambda candidate: candidate == hwnd)
    monkeypatch.setattr(driver, "_window_process_id", lambda candidate: 8900 if candidate == hwnd else None)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda candidate: state["iconic"])
    monkeypatch.setattr(driver, "_win32_window_rect", lambda candidate: (100, 200, 160, 240))
    monkeypatch.setattr(driver, "_primary_screen_size", lambda _w=None: (1920, 1080))
    monkeypatch.setattr(driver, "_capture_window_via_print_window", lambda candidate: img.copy())

    try:
        ptr_res = driver.sample_color(SampleColorParams.model_validate({"region": {"left": 120, "top": 210, "right": 130, "bottom": 220}, "coordinate_space": "pointer"}))
        assert ptr_res["status"] == "passed"
        assert ptr_res["output"]["rgb"] == (220, 60, 40)
        assert ptr_res["output"]["hex"] == "#DC3C28"
        assert ptr_res["output"]["uniform"] is True
        assert ptr_res["output"]["image_bounds"] == {"x": 20, "y": 10, "width": 10, "height": 10}
        assert ptr_res["output"]["pointer_bounds"] == {"x": 120, "top": 210} or ptr_res["output"]["pointer_bounds"] == {
            "x": 120,
            "y": 210,
            "width": 10,
            "height": 10,
        }

        # Minimized window: image-space sampleColor succeeds, pointer-space sampleColor fails closed with pointer_mapping_unavailable.
        state["iconic"] = True
        monkeypatch.setattr(driver, "_restore_window", lambda candidate, *, activate=True: state.__setitem__("iconic", False))
        monkeypatch.setattr(driver, "_minimize_window_no_activate", lambda candidate: state.__setitem__("iconic", True))

        img_res = driver.sample_color(SampleColorParams.model_validate({"point": {"x": 25, "y": 15}, "coordinate_space": "image"}))
        assert img_res["status"] == "passed"
        assert img_res["output"]["hex"] == "#DC3C28"
        assert img_res["output"]["pointer_point"] is None
        assert state["iconic"] is True

        minimized_ptr_res = driver.sample_color(SampleColorParams.model_validate({"point": {"x": 125, "y": 215}, "coordinate_space": "pointer"}))
        assert minimized_ptr_res["status"] == "failed"
        assert minimized_ptr_res["failure_category"] == "observation_error"
        assert minimized_ptr_res["metadata"]["reason"] == "pointer_mapping_unavailable"
    finally:
        driver.close()


def _make_uwp_fake_desktop() -> Any:
    import re

    class _FakeWindow:
        def __init__(self, desktop: Any, handle: int, process_id: int, title: str, *, visible: bool = True) -> None:
            self._desktop = desktop
            self.handle = handle
            self.process_id = process_id
            self.title = title
            self.visible = visible
            self.closed = False

        def wait(self, wait_for: str, timeout: int = 0) -> _FakeWindow:
            if self.closed or self.handle not in self._desktop.windows:
                raise LookupError("window closed")
            if "visible" in wait_for and not self.visible:
                raise LookupError("window not visible")
            return self

        def set_focus(self) -> None:
            self._desktop.events.append(("set_focus", self.handle, self.process_id))

        def type_keys(self, key: str, **_kwargs: object) -> None:
            self._desktop.events.append(("type_keys", self.handle, self.process_id, key))

        def close(self) -> None:
            self.closed = True
            self._desktop.windows.pop(self.handle, None)
            self._desktop.events.append(("close_window", self.handle, self.process_id))

    class _FakeDesktop:
        def __init__(self) -> None:
            self.processes: dict[int, dict[str, Any]] = {}
            self.windows: dict[int, _FakeWindow] = {}
            self.events: list[tuple[Any, ...]] = []
            self.on_start: Any = None

        def add_process(self, exe_path: str, *, pid: int, alive: bool = True) -> int:
            self.processes[pid] = {"exe": exe_path, "alive": alive}
            return pid

        def add_window(self, pid: int, title: str, *, handle: int, visible: bool = True) -> _FakeWindow:
            win = _FakeWindow(self, handle, pid, title, visible=visible)
            self.windows[handle] = win
            return win

        def process_executable(self, pid: int) -> str | None:
            info = self.processes.get(pid)
            return None if info is None else str(info["exe"])

        def alive_pids(self) -> list[int]:
            return [pid for pid, info in self.processes.items() if info["alive"]]

        def find_top_windows(self, **kwargs: Any) -> list[_FakeWindow]:
            title_re = kwargs.get("title_re")
            handle = kwargs.get("handle")
            visible_only = kwargs.get("visible_only", True)
            matches: list[_FakeWindow] = []
            for win in list(self.windows.values()):
                if handle is not None and win.handle != handle:
                    continue
                if visible_only and not win.visible:
                    continue
                if title_re is not None and re.search(str(title_re), win.title) is None:
                    continue
                matches.append(win)
            return matches

        def make_app_cls(self) -> type[Any]:
            desktop = self

            class _FakeApp:
                def __init__(self, backend: str = "uia") -> None:
                    self.backend = backend
                    self.process: int | None = None

                def start(self, cmd: str) -> _FakeApp:
                    desktop.events.append(("start", cmd))
                    assert desktop.on_start is not None
                    self.process = desktop.on_start(desktop, cmd)
                    return self

                def connect(self, **kwargs: Any) -> _FakeApp:
                    if "handle" in kwargs:
                        win = desktop.windows.get(int(kwargs["handle"]))
                        if win is None:
                            raise LookupError("handle not found")
                        self.process = win.process_id
                        return self
                    raise RuntimeError(f"unsupported connect kwargs: {kwargs}")

                def window(self, **kwargs: Any) -> _FakeWindow:
                    win = desktop.windows.get(int(kwargs["handle"]))
                    if win is None:
                        raise LookupError("window not found")
                    return win

                def kill(self) -> bool:
                    if self.process is not None and self.process in desktop.processes:
                        desktop.processes[self.process]["alive"] = False
                    desktop.events.append(("kill_process", self.process))
                    return True

            return _FakeApp

    return _FakeDesktop()


def test_pywinauto_driver_binds_uwp_host_frame_without_title_re_via_new_core_window_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop = _make_uwp_fake_desktop()
    calc_exe = r"C:\Windows\System32\calc.exe"
    calc_app_exe = r"C:\Program Files\WindowsApps\Microsoft.WindowsCalculator\CalculatorApp.exe"
    settings_exe = r"C:\Windows\ImmersiveControlPanel\SystemSettings.exe"
    frame_host_exe = r"C:\Windows\System32\ApplicationFrameHost.exe"

    host_pid = desktop.add_process(frame_host_exe, pid=500)
    settings_pid = desktop.add_process(settings_exe, pid=510)
    settings_win = desktop.add_window(host_pid, "Settings", handle=901)
    core_window_pids: dict[int, list[int]] = {901: [settings_pid]}

    def on_start(d: Any, _cmd: str) -> int:
        stub_pid = d.add_process(calc_exe, pid=501, alive=False)
        calc_app_pid = d.add_process(calc_app_exe, pid=502, alive=True)
        d.add_window(host_pid, "计算器", handle=902)
        core_window_pids[902] = [calc_app_pid]
        return stub_pid

    desktop.on_start = on_start
    driver = PywinautoWindowsDriver(app_path=calc_exe, window_title_re=None)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.alive_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(driver, "_host_frame_core_window_pids", lambda hwnd: list(core_window_pids.get(hwnd, [])))

    try:
        assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert driver._bound_handle == 902
        assert driver._owns_process is False
        driver.press_key(WindowsPressKeyParams(key="1"))
        assert [e for e in desktop.events if e[0] == "type_keys"] == [("type_keys", 902, 500, "1")]
    finally:
        driver.close()

    assert desktop.processes[host_pid]["alive"] is True
    assert settings_win.closed is False
    assert 902 not in desktop.windows
    assert [e for e in desktop.events if e[0] == "kill_process"] == []


def test_pywinauto_driver_uwp_host_frame_prefers_target_exe_core_window_over_other_new_uwp(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop = _make_uwp_fake_desktop()
    uwp_target_exe = r"C:\Program Files\WindowsApps\Microsoft.WindowsNotepad\Notepad.exe"
    other_uwp_exe = r"C:\Program Files\WindowsApps\Microsoft.WindowsStore\WinStore.App.exe"
    frame_host_exe = r"C:\Windows\System32\ApplicationFrameHost.exe"

    host_pid = desktop.add_process(frame_host_exe, pid=500)
    resident_target_pid = desktop.add_process(uwp_target_exe, pid=520)
    desktop.add_window(host_pid, "Existing Notepad", handle=901)
    core_window_pids: dict[int, list[int]] = {901: [resident_target_pid]}

    def on_start(d: Any, _cmd: str) -> int:
        launcher_pid = d.add_process(uwp_target_exe, pid=521, alive=False)
        unrelated_pid = d.add_process(other_uwp_exe, pid=530, alive=True)
        # Unrelated new UWP window appears first in enumeration order; target-exe window appears second.
        d.add_window(host_pid, "Microsoft Store", handle=903)
        d.add_window(host_pid, "Untitled - Notepad", handle=902)
        core_window_pids[903] = [unrelated_pid]
        core_window_pids[902] = [resident_target_pid]
        return launcher_pid

    desktop.on_start = on_start
    driver = PywinautoWindowsDriver(app_path=uwp_target_exe, window_title_re=None)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.alive_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(driver, "_host_frame_core_window_pids", lambda hwnd: list(core_window_pids.get(hwnd, [])))

    try:
        assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert driver._bound_handle == 902
    finally:
        driver.close()

    assert 901 in desktop.windows
    assert 903 in desktop.windows
    assert 902 not in desktop.windows


@pytest.mark.parametrize(
    "scenario",
    ["no_core_window", "host_pid_only", "pre_existing_backing_pid", "ambiguous_new_backing_pids"],
)
def test_pywinauto_driver_rejects_unverified_or_ambiguous_uwp_host_frame_without_title_re(
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    desktop = _make_uwp_fake_desktop()
    calc_exe = r"C:\Windows\System32\calc.exe"
    settings_exe = r"C:\Windows\ImmersiveControlPanel\SystemSettings.exe"
    store_exe = r"C:\Program Files\WindowsApps\Microsoft.WindowsStore\WinStore.App.exe"
    calc_app_exe = r"C:\Program Files\WindowsApps\Microsoft.WindowsCalculator\CalculatorApp.exe"
    frame_host_exe = r"C:\Windows\System32\ApplicationFrameHost.exe"

    host_pid = desktop.add_process(frame_host_exe, pid=500)
    settings_pid = desktop.add_process(settings_exe, pid=510)
    desktop.add_window(host_pid, "Settings", handle=901)
    core_window_pids: dict[int, list[int]] = {901: [settings_pid]}

    driver = PywinautoWindowsDriver(app_path=calc_exe, window_title_re=None)
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.alive_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(driver, "_host_frame_core_window_pids", lambda hwnd: list(core_window_pids.get(hwnd, [])))

    driver._launched = True
    driver._launched_pid = 501
    driver._pre_existing_handles = {901}
    driver._pre_existing_pids = set()
    driver._pre_existing_all_pids = {host_pid, settings_pid}

    if scenario == "no_core_window":
        desktop.add_window(host_pid, "Mystery Host Window", handle=902)
        core_window_pids[902] = []
    elif scenario == "host_pid_only":
        desktop.add_window(host_pid, "Host Owned CoreWindow", handle=902)
        core_window_pids[902] = [host_pid]
    elif scenario == "pre_existing_backing_pid":
        desktop.add_window(host_pid, "Settings Subwindow", handle=902)
        core_window_pids[902] = [settings_pid]
    elif scenario == "ambiguous_new_backing_pids":
        calc_app_pid = desktop.add_process(calc_app_exe, pid=502, alive=True)
        store_pid = desktop.add_process(store_exe, pid=503, alive=True)
        desktop.add_window(host_pid, "Calculator", handle=902)
        desktop.add_window(host_pid, "Microsoft Store", handle=903)
        core_window_pids[902] = [calc_app_pid]
        core_window_pids[903] = [store_pid]

    try:
        with pytest.raises(LookupError, match="No visible top-level window matched"):
            driver._select_target_window(desktop.make_app_cls(), wait_for="exists visible")
    finally:
        driver.close()


def test_pywinauto_driver_uwp_host_frame_respects_explicit_window_title_re_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop = _make_uwp_fake_desktop()
    calc_exe = r"C:\Windows\System32\calc.exe"
    store_exe = r"C:\Program Files\WindowsApps\Microsoft.WindowsStore\WinStore.App.exe"
    frame_host_exe = r"C:\Windows\System32\ApplicationFrameHost.exe"

    host_pid = desktop.add_process(frame_host_exe, pid=500)
    store_pid = desktop.add_process(store_exe, pid=530, alive=True)
    desktop.add_window(host_pid, "Microsoft Store", handle=902)

    driver = PywinautoWindowsDriver(app_path=calc_exe, window_title_re=r".*(?:Calculator|计算器).*")
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(driver, "_host_frame_core_window_pids", lambda hwnd: [store_pid] if hwnd == 902 else [])

    driver._launched = True
    driver._launched_pid = 501
    driver._pre_existing_handles = set()
    driver._pre_existing_pids = set()
    driver._pre_existing_all_pids = {host_pid}

    try:
        with pytest.raises(LookupError, match="No visible top-level window matched"):
            driver._select_target_window(desktop.make_app_cls(), wait_for="exists visible")
    finally:
        driver.close()


def test_pywinauto_driver_uwp_host_frame_allows_title_fallback_when_explicit_title_re_set(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop = _make_uwp_fake_desktop()
    calc_exe = r"C:\Windows\System32\calc.exe"
    frame_host_exe = r"C:\Windows\System32\ApplicationFrameHost.exe"

    host_pid = desktop.add_process(frame_host_exe, pid=500)
    settings_win = desktop.add_window(host_pid, "Settings", handle=901)

    def on_start(d: Any, _cmd: str) -> int:
        stub_pid = d.add_process(calc_exe, pid=501, alive=False)
        d.add_window(host_pid, "Calculator", handle=902)
        return stub_pid

    desktop.on_start = on_start
    driver = PywinautoWindowsDriver(app_path=calc_exe, window_title_re=r".*(?:Calculator|计算器).*")
    monkeypatch.setattr(driver, "_application_cls", desktop.make_app_cls)
    monkeypatch.setattr(driver, "_list_top_windows", desktop.find_top_windows)
    monkeypatch.setattr(driver, "_list_process_ids", desktop.alive_pids)
    monkeypatch.setattr(driver, "_process_executable_path", desktop.process_executable)
    monkeypatch.setattr(driver, "_host_frame_core_window_pids", lambda _hwnd: [])

    try:
        assert driver.launch_app(WindowsLaunchAppParams())["status"] == "passed"
        assert driver._bound_handle == 902
        assert driver._owns_process is False
    finally:
        driver.close()

    assert desktop.processes[host_pid]["alive"] is True
    assert settings_win.closed is False
    assert 902 not in desktop.windows


def test_pywinauto_driver_anchored_pointer_and_drag_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    state = {"iconic": False, "focused": True}
    hwnd = 6300
    window = _FakeInteractiveWindow(hwnd, 9000, events, state)
    mouse = _FakeMouse(events)
    driver = PywinautoWindowsDriver(window_title_re=".*AnchorApp")
    driver._bound_handle = hwnd

    rects: dict[str, SimpleNamespace] = {
        "Panel": SimpleNamespace(left=100, top=200, right=200, bottom=300),
        "OnePx": SimpleNamespace(left=150, top=250, right=151, bottom=251),
        "OutOfBounds": SimpleNamespace(left=480, top=200, right=580, bottom=300),
        "ZeroArea": SimpleNamespace(left=120, top=220, right=120, bottom=260),
    }

    class _AnchoredControl:
        def __init__(self, key: str) -> None:
            self._key = key

        def rectangle(self) -> SimpleNamespace:
            return rects[self._key]

    def _resolve_control(kwargs: dict[str, Any]) -> _AnchoredControl:
        return _AnchoredControl(str(kwargs.get("title") or kwargs.get("automation_id")))

    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)
    monkeypatch.setattr(driver, "_is_win32_window", lambda candidate: candidate == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda candidate: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda candidate: (100, 200, 500, 600) if candidate == hwnd else None)
    monkeypatch.setattr(driver, "_control_from_kwargs", _resolve_control)

    try:
        # Anchored click, double-click, right-click, hover, scroll on 100x100 panel at (100, 200)-(200, 300)
        assert driver.click_on(WindowsClickOnParams(locator={"title": "Panel"}, anchor={"x": 0.0, "y": 0.0}))["status"] == "passed"
        assert driver.click_on(WindowsClickOnParams(locator={"title": "Panel"}, anchor={"x": 1.0, "y": 1.0}))["status"] == "passed"
        assert driver.double_click_on(WindowsDoubleClickOnParams(locator={"title": "Panel"}, anchor={"x": 0.25, "y": 0.75}))["status"] == "passed"
        assert driver.right_click_on(WindowsRightClickOnParams(locator={"title": "Panel"}, anchor={"x": 0.8, "y": 0.9}))["status"] == "passed"
        assert driver.hover_on(WindowsHoverOnParams(locator={"title": "Panel"}, anchor={"x": 0.5, "y": 0.5}))["status"] == "passed"
        assert driver.scroll_on(WindowsScrollOnParams(locator={"title": "Panel"}, anchor={"x": 0.3, "y": 0.4}, wheel_dist=-3))["status"] == "passed"
        # 1px control edge clamping at anchor 0.0 and 1.0
        assert driver.click_on(WindowsClickOnParams(locator={"title": "OnePx"}, anchor={"x": 0.0, "y": 0.0}))["status"] == "passed"
        assert driver.click_on(WindowsClickOnParams(locator={"title": "OnePx"}, anchor={"x": 1.0, "y": 1.0}))["status"] == "passed"

        assert events == [
            "mouse_click:(100, 200):left",
            "mouse_click:(199, 299):left",
            "mouse_double_click:(125, 275):left",
            "mouse_move:(180, 290)",
            "mouse_click:(180, 290):right",
            "mouse_move:(148, 250)",
            "mouse_move:(150, 250)",
            "mouse_scroll:(130, 240):-3",
            "mouse_click:(150, 250):left",
            "mouse_click:(150, 250):left",
        ]

        # Drag with anchored source and anchored destination
        events.clear()
        assert (
            driver.drag_to(
                WindowsDragToParams(
                    target="Anchored drag",
                    source={"locator": {"title": "Panel"}, "anchor": {"x": 0.1, "y": 0.2}},
                    destination={"locator": {"title": "Panel"}, "anchor": {"x": 0.9, "y": 0.8}},
                )
            )["status"]
            == "passed"
        )
        assert events[0] == "mouse_press:(110, 220):left"
        assert events[-1] == "mouse_release:(190, 280):left"

        # Bound-window guard rejects anchored point outside bound window without dispatching mouse input
        events.clear()
        with pytest.raises(LookupError, match="outside the bound window bounds"):
            driver.click_on(WindowsClickOnParams(locator={"title": "OutOfBounds"}, anchor={"x": 0.9, "y": 0.5}))
        assert events == []

        # Non-positive control rectangle raises LookupError cleanly
        with pytest.raises(LookupError, match="non-positive bounds"):
            driver.right_click_on(WindowsRightClickOnParams(locator={"title": "ZeroArea"}, anchor={"x": 0.5, "y": 0.5}))
        assert events == []
    finally:
        driver.close()


class _FakeCOMError(Exception):
    """Stand-in for comtypes.COMError with an hresult attribute."""

    __module__ = "comtypes"

    def __init__(self, hresult: int, text: str = "COM error") -> None:
        super().__init__(text)
        self.hresult = hresult


_FakeCOMError.__name__ = "COMError"


@pytest.mark.parametrize("locator", [{"title": "Settings"}, {"title_re": "^Settings$"}], ids=["exact-title", "title-re"])
def test_control_lookup_polls_within_monotonic_budget_until_found(monkeypatch: pytest.MonkeyPatch, locator: dict[str, Any]) -> None:
    now = 0.0
    sleeps: list[float] = []
    attempts = 0

    class _Control:
        def window_text(self) -> str:
            return "Settings"

        def is_visible(self) -> bool:
            return True

    control = _Control()

    class _Spec:
        def exists(self) -> bool:
            return attempts >= 3

        def wrapper_object(self) -> _Control:
            return control

    class _Window:
        def child_window(self, **kwargs: Any) -> _Spec:
            nonlocal attempts
            attempts += 1
            return _Spec()

        def descendants(self, **kwargs: Any) -> list[_Control]:
            nonlocal attempts
            attempts += 1
            return [control] if attempts >= 3 else []

    def _sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _Window())
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))

    try:
        resolved = driver._control_from_kwargs(locator)
        assert resolved is control
        assert attempts == 3
        assert sleeps == [pytest.approx(0.150), pytest.approx(0.150)]
    finally:
        driver.close()


def test_control_lookup_timeout_raises_last_lookup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    sleeps: list[float] = []
    attempts = 0

    class _MissingSpec:
        def exists(self) -> bool:
            return False

    class _Window:
        def child_window(self, **kwargs: Any) -> _MissingSpec:
            nonlocal attempts
            attempts += 1
            return _MissingSpec()

    def _sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _Window())
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))

    try:
        with pytest.raises(LookupError, match="query_dict=") as exc_info:
            driver._control_from_kwargs({"title": "Missing"})
        assert '"title": "Missing"' in str(exc_info.value)
        assert sum(sleeps) == pytest.approx(8.0)
        assert attempts >= 2
    finally:
        driver.close()


def test_assert_visible_polls_until_control_becomes_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    sleeps: list[float] = []
    checks = 0

    class _Control:
        def is_visible(self) -> bool:
            nonlocal checks
            checks += 1
            return checks >= 3

    control = _Control()

    class _Spec:
        def exists(self) -> bool:
            return True

        def wrapper_object(self) -> _Control:
            return control

    class _Window:
        def child_window(self, **kwargs: Any) -> _Spec:
            return _Spec()

    def _sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _Window())
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))

    try:
        result = driver.assert_visible(WindowsAssertVisibleParams(locator={"title": "Menu"}))
        assert result["status"] == "passed"
        assert checks == 3
        assert sleeps == [pytest.approx(0.150), pytest.approx(0.150)]
    finally:
        driver.close()


def test_assert_not_visible_and_assert_elements_order_do_not_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Window:
        def descendants(self, **kwargs: Any) -> list[Any]:
            return []

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _Window())
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda _s: pytest.fail("must not poll")))

    try:
        assert driver.assert_not_visible(WindowsAssertNotVisibleParams(locator={"title": "Toast"}))["status"] == "passed"
        order_result = driver.assert_elements_order(
            WindowsAssertElementsOrderParams(
                direction="horizontal",
                require_all=False,
                elements=[{"locator": {"title": "A"}}, {"locator": {"title": "B"}}],
            )
        )
        assert order_result["status"] == "failed"
        assert order_result["failure_category"] == "target_resolution_error"
    finally:
        driver.close()


def test_transient_uia_com_error_retries_in_readonly_geometry_and_never_retries_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd = 7001
    now = 0.0
    sleeps: list[float] = []
    rect_attempts = 0
    click_calls = 0

    class _FlakyRectControl:
        def rectangle(self) -> Any:
            nonlocal rect_attempts
            rect_attempts += 1
            if rect_attempts < 3:
                raise _FakeCOMError(-2147220991, "UIA_E_ELEMENTNOTAVAILABLE")
            return SimpleNamespace(left=200, top=150, right=280, bottom=210, mid_point=lambda: (240, 180))

    class _Spec:
        def exists(self) -> bool:
            return True

        def wrapper_object(self) -> _FlakyRectControl:
            return _FlakyRectControl()

    class _Window:
        handle = hwnd

        def child_window(self, **kwargs: Any) -> _Spec:
            return _Spec()

    class _Mouse:
        def click(self, *, coords: tuple[int, int], button: str = "left") -> None:
            nonlocal click_calls
            click_calls += 1
            if click_calls == 1 and button == "right":
                raise _FakeCOMError(-2147220991, "dispatch error must not retry")

    def _sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _Window())
    monkeypatch.setattr(driver, "_mouse_module", _Mouse)
    monkeypatch.setattr(driver, "_is_win32_window", lambda candidate: candidate == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _candidate: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda _candidate: (0, 0, 800, 600))
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))

    try:
        assert driver.click_on(WindowsClickOnParams(locator={"title": "Tab"}))["status"] == "passed"
        assert rect_attempts == 3
        assert click_calls == 1
        assert len(sleeps) == 2

        # Dispatch failure must never be retried even if it looks like a transient COMError.
        click_calls = 0
        with pytest.raises(_FakeCOMError, match="dispatch error must not retry"):
            driver.right_click_on(WindowsRightClickOnParams(locator={"title": "Tab"}))
        assert click_calls == 1
    finally:
        driver.close()


def test_non_transient_com_error_fails_immediately_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    class _Window:
        def child_window(self, **kwargs: Any) -> Any:
            nonlocal attempts
            attempts += 1
            raise _FakeCOMError(-2147024891, "E_ACCESSDENIED")

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _Window())
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda _s: pytest.fail("must not retry")))

    try:
        with pytest.raises(_FakeCOMError, match="E_ACCESSDENIED"):
            driver._control_from_kwargs({"title": "Settings"})
        assert attempts == 1
    finally:
        driver.close()


def test_is_transient_uia_com_error_recognizes_ctypes_comerror_module() -> None:
    class _CtypesCOMError(Exception):
        __module__ = "_ctypes"

        def __init__(self, hresult: int) -> None:
            super().__init__("transient")
            self.hresult = hresult

    _CtypesCOMError.__name__ = "COMError"

    assert _pywinauto._is_transient_uia_com_error(_CtypesCOMError(-2147220991)) is True
    assert _pywinauto._is_transient_uia_com_error(_CtypesCOMError(-2147024891)) is False


def test_is_target_foreground_accepts_owned_popup_handoff_back_to_target_hwnd(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd, popup_hwnd, other_hwnd = 7001, 7002, 7009
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _candidate: False)
    monkeypatch.setattr(driver, "_window_process_id", {hwnd: 8800, popup_hwnd: 8800, other_hwnd: 9900}.__getitem__)
    monkeypatch.setattr(driver, "_window_owner_handle", {popup_hwnd: hwnd, other_hwnd: 0}.__getitem__)

    try:
        # Popup owns foreground on first read, then closes and hands focus back to target hwnd on re-read.
        observations = iter([popup_hwnd, hwnd])
        monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))
        assert driver._is_target_foreground(hwnd) is True

        # Unrelated process taking foreground on re-read is still rejected.
        observations_other = iter([popup_hwnd, other_hwnd])
        monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations_other))
        assert driver._is_target_foreground(hwnd) is False
    finally:
        driver.close()


def test_is_target_foreground_handles_disappeared_popup_when_focus_returns_to_hwnd(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd, popup_hwnd = 7001, 7002
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _candidate: False)
    monkeypatch.setattr(driver, "_window_process_id", {hwnd: 8800, popup_hwnd: 8800}.__getitem__)

    def _disappeared(_candidate: int) -> int:
        err = OSError("Invalid window handle")
        err.winerror = 1400
        raise err

    monkeypatch.setattr(driver, "_window_owner_handle", _disappeared)
    observations = iter([popup_hwnd, hwnd])
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))

    try:
        assert driver._is_target_foreground(hwnd) is True
    finally:
        driver.close()


def test_anchored_pointer_action_retries_transient_com_error_and_caps_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd = 7001
    now = 0.0
    sleeps: list[float] = []
    rect_attempts = 0
    mouse_clicks: list[tuple[int, int]] = []

    class _FlakyAnchoredControl:
        def rectangle(self) -> Any:
            nonlocal rect_attempts
            rect_attempts += 1
            if rect_attempts < 3:
                raise _FakeCOMError(-2147220991, "UIA_E_ELEMENTNOTAVAILABLE")
            return SimpleNamespace(left=100, top=100, right=200, bottom=200)

    class _AlwaysFailingAnchoredControl:
        def rectangle(self) -> Any:
            nonlocal rect_attempts
            rect_attempts += 1
            raise _FakeCOMError(-2147220991, "UIA_E_ELEMENTNOTAVAILABLE")

    current_control: Any = _FlakyAnchoredControl()

    class _Spec:
        def exists(self) -> bool:
            return True

        def wrapper_object(self) -> Any:
            return current_control

    class _Window:
        handle = hwnd

        def child_window(self, **kwargs: Any) -> _Spec:
            return _Spec()

    class _Mouse:
        def click(self, *, coords: tuple[int, int], button: str = "left") -> None:
            mouse_clicks.append(coords)

    def _sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _Window())
    monkeypatch.setattr(driver, "_mouse_module", _Mouse)
    monkeypatch.setattr(driver, "_is_win32_window", lambda candidate: candidate == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _candidate: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda _candidate: (0, 0, 800, 600))
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))

    try:
        result = driver.click_on(WindowsClickOnParams(locator={"title": "Panel"}, anchor={"x": 0.5, "y": 0.5}))
        assert result["status"] == "passed"
        assert rect_attempts == 3
        assert mouse_clicks == [(150, 150)]
        assert len(sleeps) == 2

        # Persistent transient COMError stops at <= 3 attempts.
        rect_attempts = 0
        sleeps.clear()
        current_control = _AlwaysFailingAnchoredControl()
        with pytest.raises(_FakeCOMError, match="UIA_E_ELEMENTNOTAVAILABLE"):
            driver.click_on(WindowsClickOnParams(locator={"title": "Panel"}, anchor={"x": 0.5, "y": 0.5}))
        assert rect_attempts == 3
        assert len(sleeps) == 2
    finally:
        driver.close()


def test_unanchored_native_click_rejects_zero_area_control_rectangle(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd = 7001
    mouse_clicks: list[tuple[int, int]] = []

    class _ZeroAreaControl:
        def rectangle(self) -> Any:
            return SimpleNamespace(left=100, top=100, right=100, bottom=100, mid_point=lambda: (100, 100))

    class _Spec:
        def exists(self) -> bool:
            return True

        def wrapper_object(self) -> _ZeroAreaControl:
            return _ZeroAreaControl()

    class _Window:
        handle = hwnd

        def child_window(self, **kwargs: Any) -> _Spec:
            return _Spec()

    class _Mouse:
        def click(self, *, coords: tuple[int, int], button: str = "left") -> None:
            mouse_clicks.append(coords)

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _Window())
    monkeypatch.setattr(driver, "_mouse_module", _Mouse)
    monkeypatch.setattr(driver, "_is_win32_window", lambda candidate: candidate == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _candidate: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda _candidate: (0, 0, 800, 600))

    try:
        with pytest.raises(LookupError, match="non-positive bounds"):
            driver.click_on(WindowsClickOnParams(locator={"title": "Empty"}))
        assert mouse_clicks == []
    finally:
        driver.close()


def test_is_target_foreground_accepts_disappeared_popup_handoff_to_another_owned_popup(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd, popup_a, popup_b = 7001, 7002, 7003
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _candidate: False)
    monkeypatch.setattr(driver, "_window_process_id", {hwnd: 8800, popup_a: 8800, popup_b: 8800}.__getitem__)

    def _owner(candidate: int) -> int:
        if candidate == popup_a:
            err = OSError("Invalid window handle")
            err.winerror = 1400
            raise err
        if candidate == popup_b:
            return hwnd
        return 0

    monkeypatch.setattr(driver, "_window_owner_handle", _owner)
    observations = iter([popup_a, popup_b])
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: next(observations))

    try:
        assert driver._is_target_foreground(hwnd) is True
    finally:
        driver.close()


def test_assert_visible_timeout_returns_target_missing_when_control_stays_invisible(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    sleeps: list[float] = []

    class _InvisibleControl:
        def is_visible(self) -> bool:
            return False

    class _Spec:
        def exists(self) -> bool:
            return True

        def wrapper_object(self) -> _InvisibleControl:
            return _InvisibleControl()

    class _Window:
        def child_window(self, **kwargs: Any) -> _Spec:
            return _Spec()

    def _sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _Window())
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))

    try:
        result = driver.assert_visible(WindowsAssertVisibleParams(locator={"title": "Hidden"}))
        assert result["status"] == "failed"
        assert result["failure_category"] == "target_resolution_error"
        assert sum(sleeps) == pytest.approx(8.0)
    finally:
        driver.close()


def test_retried_locator_polling_reconfirms_focus_before_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd = 7001
    now = 0.0
    attempts = 0
    focus_checks = 0
    mouse_clicks: list[tuple[int, int]] = []

    class _Control:
        def rectangle(self) -> Any:
            return SimpleNamespace(left=100, top=100, right=200, bottom=200, mid_point=lambda: (150, 150))

    class _Spec:
        def exists(self) -> bool:
            return attempts >= 2

        def wrapper_object(self) -> _Control:
            return _Control()

    class _Window:
        handle = hwnd

        def child_window(self, **kwargs: Any) -> _Spec:
            nonlocal attempts
            attempts += 1
            return _Spec()

    class _Mouse:
        def click(self, *, coords: tuple[int, int], button: str = "left") -> None:
            mouse_clicks.append(coords)

    def _sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _Window())
    monkeypatch.setattr(driver, "_mouse_module", _Mouse)
    monkeypatch.setattr(driver, "_is_win32_window", lambda candidate: candidate == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _candidate: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda _candidate: (0, 0, 800, 600))
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))

    original_ensure = driver._ensure_window_foreground_if_configured

    def _counting_ensure() -> int | None:
        nonlocal focus_checks
        focus_checks += 1
        return original_ensure()

    monkeypatch.setattr(driver, "_ensure_window_foreground_if_configured", _counting_ensure)

    try:
        assert driver.click_on(WindowsClickOnParams(locator={"title": "Delayed"}))["status"] == "passed"
        assert attempts == 2
        assert focus_checks == 2
        assert mouse_clicks == [(150, 150)]
    finally:
        driver.close()


def _make_fake_uia_control(
    *,
    title: str = "Open the new tab page",
    texts: list[str] | None = None,
    value: str | None = None,
    control_type: str = "RadioButton",
    automation_id: str = "new-tab-radio",
    class_name: str = "RadioBtn",
    enabled: bool = True,
    visible: bool = True,
    focused: bool = False,
    selected: bool | None = True,
    toggle_state: int | None = None,
    is_password: bool = False,
    rect: tuple[int, int, int, int] = (10, 20, 210, 50),
) -> Any:
    class _Rect:
        def __init__(self, bounds: tuple[int, int, int, int]) -> None:
            self.left, self.top, self.right, self.bottom = bounds

    class _Control:
        def __init__(self) -> None:
            self.element_info = SimpleNamespace(
                control_type=control_type,
                automation_id=automation_id,
                class_name=class_name,
                is_password=is_password,
            )

        def window_text(self) -> str:
            return title

        def texts(self) -> list[str]:
            return list(texts) if texts is not None else [title]

        def get_value(self) -> str | None:
            return value

        def is_enabled(self) -> bool:
            return enabled

        def is_visible(self) -> bool:
            return visible

        def has_keyboard_focus(self) -> bool:
            return focused

        def is_selected(self) -> bool | None:
            return selected

        def get_toggle_state(self) -> int | None:
            return toggle_state

        def rectangle(self) -> _Rect:
            return _Rect(rect)

    return _Control()


def test_windows_inspect_element_reads_unclipped_attributes_and_withholds_password(monkeypatch: pytest.MonkeyPatch) -> None:
    long_value = "A" * 300
    regular = _make_fake_uia_control(
        title="Search",
        texts=["Search", "Subtitle"],
        value=long_value,
        control_type="Edit",
        automation_id="search-box",
        class_name="EditBox",
        enabled=True,
        visible=True,
        focused=True,
        selected=False,
        toggle_state=1,
        rect=(10, 20, 210, 60),
    )
    password = _make_fake_uia_control(
        title="top-secret-title",
        texts=["top-secret-text"],
        value="s3cr3t!",
        control_type="PasswordBox",
        automation_id="pwd-box",
        class_name="PasswordEdit",
        is_password=True,
    )

    driver = PywinautoWindowsDriver(window_title_re=".*App")
    monkeypatch.setattr(
        driver,
        "_poll_control_from_kwargs",
        lambda locator, *, deadline: (password if locator.get("automation_id") == "pwd-box" else regular, False),
    )
    try:
        res = driver.inspect_element(
            WindowsInspectElementParams(
                locator={"automation_id": "search-box"},
                attributes=(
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
                ),
            )
        )
        assert res["status"] == "passed"
        attrs = res["output"]["attributes"]
        assert attrs["title"] == {"state": "value", "value": "Search"}
        assert attrs["text"] == {"state": "value", "value": "Search\nSubtitle"}
        assert attrs["value"] == {"state": "value", "value": long_value}
        assert attrs["control_type"] == {"state": "value", "value": "Edit"}
        assert attrs["automation_id"] == {"state": "value", "value": "search-box"}
        assert attrs["class_name"] == {"state": "value", "value": "EditBox"}
        assert attrs["enabled"] == {"state": "value", "value": True}
        assert attrs["visible"] == {"state": "value", "value": True}
        assert attrs["focused"] == {"state": "value", "value": True}
        assert attrs["selected"] == {"state": "value", "value": False}
        assert attrs["checked"] == {"state": "value", "value": True}
        assert attrs["bounds"] == {"state": "value", "value": {"x": 10, "y": 20, "width": 200, "height": 40}}

        pwd_res = driver.inspect_element(
            WindowsInspectElementParams(
                locator={"automation_id": "pwd-box"},
                attributes=("title", "text", "value", "control_type", "enabled"),
            )
        )
        assert pwd_res["status"] == "passed"
        pwd_attrs = pwd_res["output"]["attributes"]
        assert pwd_attrs["title"] == {"state": "not_applicable", "value": None}
        assert pwd_attrs["text"] == {"state": "not_applicable", "value": None}
        assert pwd_attrs["value"] == {"state": "not_applicable", "value": None}
        assert pwd_attrs["control_type"] == {"state": "value", "value": "PasswordBox"}
        assert pwd_attrs["enabled"] == {"state": "value", "value": True}
    finally:
        driver.close()


def test_windows_assert_state_polls_until_satisfied_and_checks_text_and_booleans(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0
    reads = 0

    def _sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    def _poll(locator: dict[str, Any], *, deadline: float) -> tuple[Any, bool]:
        nonlocal reads
        reads += 1
        # First read has selected=False and toggle_state=0; second read satisfies both.
        return (
            _make_fake_uia_control(
                title="Open the new tab page",
                value="edge://newtab",
                selected=(reads >= 2),
                toggle_state=(1 if reads >= 2 else 0),
                enabled=True,
            ),
            False,
        )

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_poll_control_from_kwargs", _poll)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))
    try:
        result = driver.assert_state(
            WindowsAssertStateParams(
                locator={"title": "Open the new tab page", "control_type": "RadioButton"},
                text={"contains": "newtab", "attribute": "auto"},
                selected=True,
                checked=True,
                enabled=True,
            )
        )
        assert result["status"] == "passed"
        assert reads == 2
        assert result["output"]["selected"] is True
        assert result["output"]["checked"] is True
        assert result["output"]["text"]["attribute"] == "value"
    finally:
        driver.close()


def test_windows_assert_state_timeout_password_and_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0

    def _sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    pwd_ctrl = _make_fake_uia_control(title="secret", value="secret", control_type="PasswordBox", is_password=True, selected=False)
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_poll_control_from_kwargs", lambda locator, *, deadline: (pwd_ctrl, False))
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))
    try:
        failed = driver.assert_state(
            WindowsAssertStateParams(
                locator={"automation_id": "pwd"},
                text={"equals": "secret"},
            )
        )
        assert failed["status"] == "failed"
        assert failed["failure_category"] == "assertion_error"
        assert failed["output"]["state"] == "not_applicable"
        assert failed["output"]["actual"] is None

        now = 0.0
        opt = driver.assert_state(
            WindowsAssertStateParams(
                locator={"automation_id": "pwd"},
                selected=True,
                optional=True,
            )
        )
        assert opt["status"] == "passed"
        assert opt["output"]["optional"] is True
        assert opt["output"]["matched"] is False
        assert opt["output"]["field"] == "selected"
    finally:
        driver.close()


def test_windows_inspect_and_assert_state_model_validation() -> None:
    from pydantic import ValidationError

    from fsq_agent.models import WindowsTextAssertion

    with pytest.raises(ValidationError):
        WindowsInspectElementParams(locator={})
    with pytest.raises(ValidationError):
        WindowsInspectElementParams(locator={"title": "Save"}, attributes=())
    with pytest.raises(ValidationError):
        WindowsInspectElementParams(locator={"title": "Save"}, attributes=("title", "title"))
    with pytest.raises(ValidationError):
        WindowsInspectElementParams(locator={"title": "Save"}, attributes=("unknown_attr",))  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        WindowsInspectElementParams(locator={"title": "Save"}, extra_field=1)  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        WindowsTextAssertion()
    with pytest.raises(ValidationError):
        WindowsTextAssertion(contains="a", equals="a")
    with pytest.raises(ValidationError):
        WindowsTextAssertion(contains="a", attribute="unknown")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        WindowsAssertStateParams(locator={})
    with pytest.raises(ValidationError):
        WindowsAssertStateParams(locator={"title": "Save"})
    with pytest.raises(ValidationError):
        WindowsAssertStateParams(locator={"title": "Save"}, enabled=True, unexpected=1)  # type: ignore[call-arg]


def test_windows_inspect_element_handles_unavailable_visibility_toggle_and_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    class _BrokenControl:
        element_info = SimpleNamespace(control_type=None, automation_id=None, class_name=None, is_password=False)

        def is_enabled(self) -> int:
            return 1  # non-bool must be treated as unavailable

        def is_selected(self) -> str:
            return "true"

        def has_keyboard_focus(self) -> None:
            raise RuntimeError("non-transient getter failure")

        def get_toggle_state(self) -> bool:
            return True  # bool is a subclass of int, must not pass strict type(toggle) is int

        def rectangle(self) -> object:
            return SimpleNamespace(left="bad", top=0, right=10, bottom=10)

    indeterminate = _make_fake_uia_control(toggle_state=2)
    driver = PywinautoWindowsDriver(window_title_re=".*App")
    monkeypatch.setattr(
        driver,
        "_poll_control_from_kwargs",
        lambda locator, *, deadline: (indeterminate if locator.get("title") == "Indet" else _BrokenControl(), False),
    )
    try:
        broken_res = driver.inspect_element(
            WindowsInspectElementParams(
                locator={"title": "Broken"},
                attributes=("enabled", "visible", "focused", "selected", "checked", "bounds"),
            )
        )
        attrs = broken_res["output"]["attributes"]
        assert attrs["enabled"] == {"state": "unavailable", "value": None}
        assert attrs["visible"] == {"state": "unavailable", "value": None}
        assert attrs["focused"] == {"state": "unavailable", "value": None}
        assert attrs["selected"] == {"state": "unavailable", "value": None}
        assert attrs["checked"] == {"state": "unavailable", "value": None}
        assert attrs["bounds"] == {"state": "unavailable", "value": None}

        indet_res = driver.inspect_element(WindowsInspectElementParams(locator={"title": "Indet"}, attributes=("checked",)))
        assert indet_res["output"]["attributes"]["checked"] == {"state": "value", "value": False}
    finally:
        driver.close()


def test_windows_inspect_and_assert_state_retry_transient_com_and_text_auto_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeCOMError(Exception):
        hresult = 0x80040201

    _FakeCOMError.__name__ = "COMError"
    _FakeCOMError.__module__ = "comtypes"

    now = 0.0
    inspect_calls = 0
    assert_calls = 0

    def _sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    class _FlakyControl:
        def __init__(self, fail_once: bool) -> None:
            self.element_info = SimpleNamespace(control_type="Text", automation_id="lbl", class_name="Label", is_password=False)
            self._fail_once = fail_once

        def get_value(self) -> None:
            return None

        def window_text(self) -> str | None:
            if self._fail_once:
                raise _FakeCOMError("transient UIA")
            return None

        def texts(self) -> list[str]:
            return ["Fallback body text"]

        def is_enabled(self) -> bool:
            if self._fail_once:
                raise _FakeCOMError("transient UIA")
            return True

    def _poll_inspect(locator: dict[str, Any], *, deadline: float) -> tuple[Any, bool]:
        nonlocal inspect_calls
        inspect_calls += 1
        return _FlakyControl(fail_once=(inspect_calls == 1)), False

    def _poll_assert(locator: dict[str, Any], *, deadline: float) -> tuple[Any, bool]:
        nonlocal assert_calls
        assert_calls += 1
        return _FlakyControl(fail_once=(assert_calls == 1)), False

    driver = PywinautoWindowsDriver(window_title_re=".*App")
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now, sleep=_sleep))
    try:
        monkeypatch.setattr(driver, "_poll_control_from_kwargs", _poll_inspect)
        inspected = driver.inspect_element(WindowsInspectElementParams(locator={"automation_id": "lbl"}, attributes=("text", "enabled")))
        assert inspect_calls == 2
        assert inspected["output"]["attributes"]["text"] == {"state": "value", "value": "Fallback body text"}
        assert inspected["output"]["attributes"]["enabled"] == {"state": "value", "value": True}

        now = 0.0
        monkeypatch.setattr(driver, "_poll_control_from_kwargs", _poll_assert)
        asserted = driver.assert_state(
            WindowsAssertStateParams(
                locator={"automation_id": "lbl"},
                text={"contains": "Fallback", "attribute": "auto"},
                enabled=True,
            )
        )
        assert assert_calls == 2
        assert asserted["status"] == "passed"
        assert asserted["output"]["text"]["attribute"] == "text"

        # LookupError propagation vs optional=True on missing target
        def _missing(locator: dict[str, Any], *, deadline: float) -> tuple[Any, bool]:
            raise LookupError("missing control")

        monkeypatch.setattr(driver, "_poll_control_from_kwargs", _missing)
        with pytest.raises(LookupError, match="missing control"):
            driver.assert_state(WindowsAssertStateParams(locator={"title": "Missing"}, enabled=True))
        opt_missing = driver.assert_state(WindowsAssertStateParams(locator={"title": "Missing"}, enabled=True, optional=True))
        assert opt_missing["status"] == "passed"
        assert opt_missing["output"] == {"matched": False, "optional": True, "reason": "target_not_found"}
    finally:
        driver.close()


def test_cleanup_owned_target_tolerates_exited_process_and_resets_state(monkeypatch: pytest.MonkeyPatch) -> None:
    class _DeadApp:
        def kill(self) -> None:
            raise ProcessLookupError("process already exited")

    driver = PywinautoWindowsDriver(app_path=r"C:\Apps\msedge.exe", backend_kind="uia")
    driver._launched = True
    driver._owns_process = True
    driver._app = _DeadApp()
    driver._bound_handle = 12345
    driver._launched_pid = 9999
    driver._session_binding_mode = "post_launch"

    try:
        driver._cleanup_owned_target()
        assert driver._launched is False
        assert driver._app is None
        assert driver._bound_handle is None
        assert driver._launched_pid is None
        assert driver._owns_process is False
        assert driver._session_binding_mode is None
    finally:
        driver.close()


def test_has_active_target_window_reports_false_when_launched_app_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    driver = PywinautoWindowsDriver(app_path=r"C:\Apps\msedge.exe", backend_kind="uia")
    driver._launched = True
    monkeypatch.setattr(driver, "_resolve_main_window", lambda *, wait=False, wait_for="exists visible": (_ for _ in ()).throw(RuntimeError("No visible top-level window")))
    try:
        assert driver.has_active_target_window() is False
    finally:
        driver.close()


def test_is_owned_popup_admits_cross_process_owned_dialog_from_same_executable_only(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd, dialog_hwnd, other_dialog_hwnd = 66300, 459318, 459319
    target_pid, sibling_edge_pid, foreign_pid = 7952, 8500, 9999
    driver = PywinautoWindowsDriver(app_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", window_title_re=".*Edge")
    pid_map = {hwnd: target_pid, dialog_hwnd: sibling_edge_pid, other_dialog_hwnd: foreign_pid}
    exe_map = {
        target_pid: r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        sibling_edge_pid: r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        foreign_pid: r"C:\Windows\System32\notepad.exe",
    }
    monkeypatch.setattr(driver, "_window_process_id", pid_map.get)
    monkeypatch.setattr(driver, "_process_executable_path", exe_map.get)
    monkeypatch.setattr(driver, "_window_owner_handle", lambda handle: hwnd if handle in {dialog_hwnd, other_dialog_hwnd} else 0)
    monkeypatch.setattr(driver, "_window_class_name", lambda _handle: "#32770")
    try:
        assert driver._is_owned_popup(dialog_hwnd, hwnd, target_pid) is True
        assert driver._is_owned_popup(other_dialog_hwnd, hwnd, target_pid) is False
    finally:
        driver.close()


def test_is_owned_popup_admits_post_launch_same_pid_overlay_and_rejects_pre_existing_or_disjoint(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd, overlay_hwnd, pre_existing_hwnd, disjoint_hwnd = 66296, 262534, 262535, 262536
    target_pid = 8024
    driver = PywinautoWindowsDriver(app_path=r"C:\Apps\msedge.exe", window_title_re=".*Edge")
    driver._launched = True
    driver._pre_existing_handles = {pre_existing_hwnd}
    monkeypatch.setattr(driver, "_window_process_id", lambda _handle: target_pid)
    monkeypatch.setattr(driver, "_window_owner_handle", lambda _handle: 0)
    monkeypatch.setattr(driver, "_window_class_name", lambda _handle: "Chrome_WidgetWin_1")
    rect_map = {
        hwnd: (100, 100, 900, 700),
        overlay_hwnd: (100, 100, 900, 700),
        pre_existing_hwnd: (100, 100, 900, 700),
        disjoint_hwnd: (1000, 100, 1400, 700),
    }
    monkeypatch.setattr(driver, "_win32_window_rect", rect_map.get)
    try:
        assert driver._is_owned_popup(overlay_hwnd, hwnd, target_pid) is True
        assert driver._is_owned_popup(pre_existing_hwnd, hwnd, target_pid) is False
        assert driver._is_owned_popup(disjoint_hwnd, hwnd, target_pid) is False
    finally:
        driver.close()


def test_is_owned_popup_admits_hidden_owner_companion_widget_and_rejects_visible_or_tiny_or_foreign(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd = 66296
    hidden_owner_hwnd = 90001
    visible_other_owner_hwnd = 90002
    foreign_hidden_owner_hwnd = 90003
    search_bar_hwnd = 262600
    pre_existing_widget_hwnd = 262601
    tiny_helper_hwnd = 262602
    other_visible_owned_hwnd = 262603
    foreign_owned_hwnd = 262604
    sibling_browser_hwnd = 262605
    target_pid, foreign_pid = 8024, 9999

    driver = PywinautoWindowsDriver(app_path=r"C:\Apps\msedge.exe", window_title_re=".*Edge")
    driver._launched = True
    driver._pre_existing_handles = {pre_existing_widget_hwnd}
    pid_map = {
        hwnd: target_pid,
        hidden_owner_hwnd: target_pid,
        visible_other_owner_hwnd: target_pid,
        foreign_hidden_owner_hwnd: foreign_pid,
        search_bar_hwnd: target_pid,
        pre_existing_widget_hwnd: target_pid,
        tiny_helper_hwnd: target_pid,
        other_visible_owned_hwnd: target_pid,
        foreign_owned_hwnd: target_pid,
        sibling_browser_hwnd: target_pid,
    }
    exe_map = {
        target_pid: r"C:\Apps\msedge.exe",
        foreign_pid: r"C:\Windows\System32\notepad.exe",
    }
    owner_map = {
        search_bar_hwnd: hidden_owner_hwnd,
        pre_existing_widget_hwnd: hidden_owner_hwnd,
        tiny_helper_hwnd: hidden_owner_hwnd,
        other_visible_owned_hwnd: visible_other_owner_hwnd,
        foreign_owned_hwnd: foreign_hidden_owner_hwnd,
        sibling_browser_hwnd: 0,
    }
    rect_map = {
        hwnd: (100, 100, 900, 700),
        search_bar_hwnd: (1000, 20, 1450, 76),
        pre_existing_widget_hwnd: (1000, 20, 1450, 76),
        tiny_helper_hwnd: (1000, 20, 1016, 36),
        other_visible_owned_hwnd: (1000, 20, 1450, 76),
        foreign_owned_hwnd: (1000, 20, 1450, 76),
        sibling_browser_hwnd: (1000, 100, 1600, 700),
    }
    monkeypatch.setattr(driver, "_window_process_id", pid_map.get)
    monkeypatch.setattr(driver, "_process_executable_path", exe_map.get)
    monkeypatch.setattr(driver, "_window_owner_handle", lambda handle: owner_map.get(handle, 0))
    monkeypatch.setattr(driver, "_is_win32_window_visible", lambda handle: handle == visible_other_owner_hwnd)
    monkeypatch.setattr(driver, "_window_class_name", lambda _handle: "Chrome_WidgetWin_1")
    monkeypatch.setattr(driver, "_win32_window_rect", rect_map.get)
    try:
        assert driver._is_owned_popup(search_bar_hwnd, hwnd, target_pid) is True
        assert driver._is_owned_popup(pre_existing_widget_hwnd, hwnd, target_pid) is False
        assert driver._is_owned_popup(tiny_helper_hwnd, hwnd, target_pid) is False
        assert driver._is_owned_popup(other_visible_owned_hwnd, hwnd, target_pid) is False
        assert driver._is_owned_popup(foreign_owned_hwnd, hwnd, target_pid) is False
        assert driver._is_owned_popup(sibling_browser_hwnd, hwnd, target_pid) is False
    finally:
        driver.close()


def test_press_key_desktop_scope_sends_without_bound_window(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    driver = PywinautoWindowsDriver(app_path=r"C:\Apps\msedge.exe", window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_send_desktop_keys", sent.append)
    monkeypatch.setattr(
        driver,
        "_ensure_window_foreground",
        lambda: (_ for _ in ()).throw(RuntimeError("should not require bound window")),
    )
    try:
        result = driver.press_key(WindowsPressKeyParams(key="{LWIN down}+{f}{LWIN up}", scope="desktop"))
        assert result["status"] == "passed"
        assert result["output"]["scope"] == "desktop"
        assert sent == ["{LWIN down}+{f}{LWIN up}"]
        with pytest.raises(RuntimeError, match="should not require bound window"):
            driver.press_key(WindowsPressKeyParams(key="^l"))
    finally:
        driver.close()


def test_select_target_window_rebinds_to_post_launch_companion_window_only_after_initial_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    search_bar_hwnd, hidden_owner_hwnd, pre_existing_hwnd = 30010, 30001, 30002
    target_pid = 8120
    exe_path = r"C:\Apps\msedge.exe"
    driver = PywinautoWindowsDriver(app_path=exe_path, window_title_re=".*Edge")
    driver._launched = True
    driver._launched_pid = target_pid
    driver._pre_existing_handles = {pre_existing_hwnd}

    monkeypatch.setattr(driver, "_enumerate_launch_window_candidates", lambda _norm: ([], [], [], False))
    monkeypatch.setattr(driver, "_enumerate_visible_top_level_handles", lambda: [pre_existing_hwnd, search_bar_hwnd])
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _h: False)
    monkeypatch.setattr(driver, "_window_process_id", lambda _h: target_pid)
    monkeypatch.setattr(driver, "_safe_normalized_process_path", lambda _p: exe_path.lower())
    monkeypatch.setattr(driver, "_win32_window_rect", lambda _h: (456, 12, 846, 60))
    monkeypatch.setattr(driver, "_window_owner_handle", lambda h: hidden_owner_hwnd if h == search_bar_hwnd else 0)
    monkeypatch.setattr(driver, "_is_win32_window_visible", lambda h: h != hidden_owner_hwnd)
    monkeypatch.setattr(driver, "_try_connect_window_handle", lambda _cls, h, wait_for: ("app", f"win:{h}"))
    try:
        # Before initial main-window binding, never fall back to companion widget.
        with pytest.raises(LookupError, match="No visible top-level window"):
            driver._select_target_window(object, wait_for="exists visible")
        # After main window was bound and then closed, rebind to the surviving companion widget.
        driver._session_binding_mode = "post_launch"
        _app, win, handle, _owns = driver._select_target_window(object, wait_for="exists visible")
        assert win == f"win:{search_bar_hwnd}"
        assert handle == search_bar_hwnd
    finally:
        driver.close()


def test_is_owned_popup_admits_same_pid_system_menu_32768_and_rejects_other_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    hwnd, menu_hwnd, foreign_menu_hwnd = 7001, 7090, 7091
    target_pid, foreign_pid = 8800, 9999
    hidden_menu_hwnd = 7092
    driver = PywinautoWindowsDriver(window_title_re=".*Target")
    pid_map = {hwnd: target_pid, menu_hwnd: target_pid, hidden_menu_hwnd: target_pid, foreign_menu_hwnd: foreign_pid}
    monkeypatch.setattr(driver, "_window_process_id", pid_map.get)
    monkeypatch.setattr(driver, "_window_owner_handle", lambda _handle: 0)
    monkeypatch.setattr(driver, "_is_win32_window_visible", lambda handle: handle != hidden_menu_hwnd)
    monkeypatch.setattr(driver, "_window_class_name", lambda handle: "#32768" if handle in {menu_hwnd, hidden_menu_hwnd, foreign_menu_hwnd} else "Chrome_WidgetWin_1")
    try:
        assert driver._is_owned_popup(menu_hwnd, hwnd, target_pid) is True
        assert driver._is_owned_popup(hidden_menu_hwnd, hwnd, target_pid) is False
        assert driver._is_owned_popup(foreign_menu_hwnd, hwnd, target_pid) is False
    finally:
        driver.close()


def test_screenshot_composites_cross_process_owned_dialog_from_same_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    target_hwnd, dialog_hwnd = 66300, 459318
    target_pid, dialog_pid = 7952, 8500

    class _BoundWindow:
        handle = target_hwnd
        process_id = target_pid

    driver = PywinautoWindowsDriver(app_path=r"C:\Apps\msedge.exe", window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: _BoundWindow())
    monkeypatch.setattr(driver, "_is_win32_window", lambda hwnd: hwnd in {target_hwnd, dialog_hwnd})
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _hwnd: False)
    pid_map = {target_hwnd: target_pid, dialog_hwnd: dialog_pid}
    monkeypatch.setattr(driver, "_window_process_id", pid_map.get)
    monkeypatch.setattr(driver, "_window_owner_handle", lambda handle: target_hwnd if handle == dialog_hwnd else 0)
    monkeypatch.setattr(driver, "_process_executable_path", lambda pid: r"C:\Apps\msedge.exe" if pid in {target_pid, dialog_pid} else None)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda hwnd: (100, 50, 140, 90) if hwnd == target_hwnd else None)
    monkeypatch.setattr(driver, "_enumerate_visible_owned_popups", lambda hwnd, pid, base_rect: [(dialog_hwnd, (110, 60, 125, 75))])
    monkeypatch.setattr(
        driver,
        "_capture_window_via_print_window",
        lambda hwnd: Image.new("RGB", (40, 40), (10, 20, 30)) if hwnd == target_hwnd else Image.new("RGB", (15, 15), (220, 120, 0)),
    )
    try:
        decoded = Image.open(BytesIO(driver.screenshot()))
        assert decoded.getpixel((2, 2)) == (10, 20, 30)
        assert decoded.getpixel((15, 15)) == (220, 120, 0)
    finally:
        driver.close()


def test_ui_snapshot_and_locator_lookup_include_active_system_menu_32768(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Rect:
        def __init__(self, left: int, top: int, right: int, bottom: int) -> None:
            self.left, self.top, self.right, self.bottom = left, top, right, bottom

        def mid_point(self) -> tuple[int, int]:
            return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    class _MenuItem:
        def __init__(self, title: str) -> None:
            self._title = title
            self.element_info = SimpleNamespace(control_type="MenuItem", automation_id="", class_name="", runtime_id=(2, hash(title)))

        def window_text(self) -> str:
            return self._title

        def is_enabled(self) -> bool:
            return True

        def is_visible(self) -> bool:
            return True

        def rectangle(self) -> _Rect:
            return _Rect(120, 80, 300, 110)

        def children(self) -> list[Any]:
            return []

    class _MenuWindow:
        def __init__(self, items: list[_MenuItem]) -> None:
            self._items = items
            self.element_info = SimpleNamespace(control_type="Menu", automation_id="", class_name="#32768", runtime_id=(1, 32768))

        def window_text(self) -> str:
            return "System"

        def is_enabled(self) -> bool:
            return True

        def is_visible(self) -> bool:
            return True

        def rectangle(self) -> _Rect:
            return _Rect(110, 70, 310, 200)

        def children(self) -> list[Any]:
            return list(self._items)

        def descendants(self, **kwargs: Any) -> list[Any]:
            ct = kwargs.get("control_type")
            return [item for item in self._items if ct is None or item.element_info.control_type == ct]

    class _MainWindow:
        handle = 7001
        element_info = SimpleNamespace(control_type="Window", automation_id="", class_name="Chrome_WidgetWin_1", runtime_id=(1, 7001))

        def window_text(self) -> str:
            return "Google - Microsoft Edge"

        def is_enabled(self) -> bool:
            return True

        def is_visible(self) -> bool:
            return True

        def rectangle(self) -> _Rect:
            return _Rect(0, 0, 1200, 800)

        def children(self) -> list[Any]:
            return []

        def descendants(self, **kwargs: Any) -> list[Any]:
            return []

        def child_window(self, **kwargs: Any) -> Any:
            return SimpleNamespace(exists=lambda: False)

    menu_item = _MenuItem("Turn on vertical tabs")
    menu_window = _MenuWindow([menu_item])
    main_window = _MainWindow()

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_require_window", lambda: main_window)
    monkeypatch.setattr(driver, "_active_system_menu_windows", lambda _window: [menu_window])

    try:
        snap = driver._ui_snapshot()
        assert snap["format"] == "xml"
        assert "Turn on vertical tabs" in snap["xml"]
        assert "#32768" in snap["xml"]

        resolved_literal = driver._resolve_control_once({"title": "Turn on vertical tabs", "control_type": "MenuItem"})
        assert resolved_literal is menu_item

        resolved_regex = driver._resolve_control_once({"title_re": "^Turn on vertical", "control_type": "MenuItem"})
        assert resolved_regex is menu_item
    finally:
        driver.close()


def test_validated_pointer_point_allows_authorized_popup_extending_outside_bound_window(monkeypatch: pytest.MonkeyPatch) -> None:
    target_hwnd, popup_hwnd = 7001, 7090
    target_pid = 8800
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_require_window", lambda: SimpleNamespace(handle=target_hwnd))
    monkeypatch.setattr(driver, "_window_process_id", lambda handle: target_pid if handle in {target_hwnd, popup_hwnd} else None)
    monkeypatch.setattr(
        driver,
        "_enumerate_visible_owned_popups",
        lambda hwnd, pid, base_rect: [(popup_hwnd, (480, 120, 650, 500))] if hwnd == target_hwnd and pid == target_pid and base_rect is None else [],
    )
    monkeypatch.setattr(driver, "_win32_window_rect", lambda hwnd: (100, 100, 500, 400) if hwnd == target_hwnd else None)
    try:
        assert driver._validated_pointer_point(560, 460, target_hwnd) == (560, 460)
        with pytest.raises(LookupError, match="outside the bound window bounds"):
            driver._validated_pointer_point(700, 200, target_hwnd)
    finally:
        driver.close()


def test_resolve_locator_point_allows_menu_item_inside_authorized_popup_below_bound_window(monkeypatch: pytest.MonkeyPatch) -> None:
    target_hwnd, popup_hwnd = 7001, 7095
    target_pid = 8800
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    menu_item = SimpleNamespace(rectangle=lambda: SimpleNamespace(left=700, top=670, right=780, bottom=702, mid_point=lambda: SimpleNamespace(x=740, y=686)))
    monkeypatch.setattr(driver, "_poll_control_from_kwargs", lambda locator, deadline=None: (menu_item, False))
    monkeypatch.setattr(driver, "_window_process_id", lambda handle: target_pid if handle == target_hwnd else None)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda hwnd: (10, 10, 1060, 641) if hwnd == target_hwnd else None)
    monkeypatch.setattr(
        driver,
        "_enumerate_visible_owned_popups",
        lambda hwnd, pid, base_rect: [(popup_hwnd, (650, 90, 900, 720))] if hwnd == target_hwnd and pid == target_pid and base_rect is None else [],
    )
    try:
        point, retried = driver._resolve_locator_point({"title": "Settings", "control_type": "MenuItem"}, anchor=None, hwnd=target_hwnd, validate_center=True)
        assert point == (740, 686)
        assert retried is False
    finally:
        driver.close()


def test_click_on_system_menu_32768_moves_and_settles_before_click(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    target_hwnd, menu_hwnd = 7101, 7199
    target_pid = 8810
    mouse = _FakeMouse(events)
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_ensure_window_foreground_if_configured", lambda: target_hwnd)
    monkeypatch.setattr(driver, "_require_foreground", lambda hwnd: None)
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)
    monkeypatch.setattr(driver, "_resolve_pointer_coords", lambda params, hwnd, validate_center=True: ((420, 315), False))
    monkeypatch.setattr(driver, "_window_process_id", lambda handle: target_pid if handle == target_hwnd else None)
    monkeypatch.setattr(driver, "_enumerate_visible_system_menu_handles", lambda hwnd, pid: [menu_hwnd] if hwnd == target_hwnd and pid == target_pid else [])
    monkeypatch.setattr(driver, "_win32_window_rect", lambda hwnd: (320, 40, 620, 420) if hwnd == menu_hwnd else (0, 0, 1600, 1000))
    monkeypatch.setattr("fsq_agent.drivers.windows._pywinauto.time.sleep", lambda seconds: events.append(f"sleep:{seconds:.3f}"))
    try:
        result = driver._click_on(WindowsClickOnParams(locator={"title_re": "^Browser task manager\\b", "control_type": "MenuItem"}))
        assert result["status"] == "passed"
        assert events == ["mouse_move:(420, 315)", "sleep:0.050", "mouse_click:(420, 315):left"]
    finally:
        driver.close()


def test_click_on_non_system_menu_point_does_not_hover_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    target_hwnd = 7102
    target_pid = 8811
    mouse = _FakeMouse(events)
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_ensure_window_foreground_if_configured", lambda: target_hwnd)
    monkeypatch.setattr(driver, "_require_foreground", lambda hwnd: None)
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)
    monkeypatch.setattr(driver, "_resolve_pointer_coords", lambda params, hwnd, validate_center=True: ((200, 120), False))
    monkeypatch.setattr(driver, "_window_process_id", lambda handle: target_pid if handle == target_hwnd else None)
    monkeypatch.setattr(driver, "_enumerate_visible_system_menu_handles", lambda hwnd, pid: [])
    monkeypatch.setattr("fsq_agent.drivers.windows._pywinauto.time.sleep", lambda seconds: events.append(f"sleep:{seconds:.3f}"))
    try:
        result = driver._click_on(WindowsClickOnParams(locator={"title": "New tab", "control_type": "Button"}))
        assert result["status"] == "passed"
        assert events == ["mouse_click:(200, 120):left"]
    finally:
        driver.close()


def test_windows_parent_title_re_across_lookups_assertions_and_system_menu_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.models import (
        WindowsAssertElementsOrderParams,
        WindowsAssertNotVisibleParams,
        WindowsAssertStateParams,
        WindowsInspectElementParams,
    )

    class _Rect:
        def __init__(self, left: int, top: int, right: int, bottom: int) -> None:
            self.left, self.top, self.right, self.bottom = left, top, right, bottom

        def mid_point(self) -> tuple[int, int]:
            return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    class _Control:
        def __init__(
            self,
            title: str,
            *,
            control_type: str = "Button",
            value: str | None = None,
            visible: bool = True,
            rect: _Rect | None = None,
            children: list[_Control] | None = None,
        ) -> None:
            self._title = title
            self._value = value
            self._visible = visible
            self._rect = rect or _Rect(10, 10, 110, 40)
            self._children = list(children or [])
            self.element_info = SimpleNamespace(
                control_type=control_type,
                automation_id="",
                class_name="",
                runtime_id=(2, id(self)),
                name=title,
            )

        def window_text(self) -> str:
            return self._title

        def get_value(self) -> str:
            if self._value is None:
                raise AttributeError("no value")
            return self._value

        def is_enabled(self) -> bool:
            return True

        def is_visible(self) -> bool:
            return self._visible

        def has_keyboard_focus(self) -> bool:
            return False

        def rectangle(self) -> _Rect:
            return self._rect

        def children(self) -> list[_Control]:
            return list(self._children)

        def descendants(self, **kwargs: Any) -> list[_Control]:
            ct = kwargs.get("control_type")
            title = kwargs.get("title")
            out: list[_Control] = []

            def _walk(node: _Control) -> None:
                for child in node._children:
                    if (ct is None or child.element_info.control_type == ct) and (title is None or child.window_text() == title):
                        out.append(child)
                    _walk(child)

            _walk(self)
            return out

    bing_delete = _Control("Delete", control_type="Button", rect=_Rect(200, 100, 260, 130))
    bing_row = _Control(
        "Bing https://www.bing.com/?zx=123 7:33 PM",
        control_type="ListItem",
        rect=_Rect(10, 100, 400, 130),
        children=[bing_delete],
    )
    google_delete = _Control("Delete", control_type="Button", rect=_Rect(200, 160, 260, 190))
    google_row = _Control(
        "Google https://www.google.com/?zx=999 7:34 PM",
        control_type="ListItem",
        rect=_Rect(10, 160, 400, 190),
        children=[google_delete],
    )
    status_label = _Control("Ready", control_type="Text", value="https://www.bing.com/", rect=_Rect(10, 200, 300, 230))
    status_panel = _Control("Status Panel (Updated 7:35 PM)", control_type="Group", children=[status_label])
    main_window = _Control("History - Microsoft Edge", control_type="Window", children=[bing_row, google_row, status_panel])
    main_window.handle = 7201

    menu_action = _Control("Open in new tab", control_type="MenuItem", rect=_Rect(120, 80, 280, 110))
    menu_group = _Control("History Context Menu 7:33 PM", control_type="Menu", children=[menu_action])
    menu_window = _Control("System", control_type="Menu", children=[menu_group])

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_require_window", lambda: main_window)
    monkeypatch.setattr(driver, "_active_system_menu_windows", lambda _window: [menu_window])
    try:
        # Positive lookup with literal child title + parent_title_re
        resolved = driver._resolve_control_once({"title": "Delete", "control_type": "Button", "parent_title_re": r"bing\.com"})
        assert resolved is bing_delete

        # Positive lookup with title_re + parent_title_re
        resolved_both_re = driver._resolve_control_once({"title_re": r"^Del", "control_type": "Button", "parent_title_re": r"google\.com"})
        assert resolved_both_re is google_delete

        # Ambiguous visible parents raise LookupError without falling back to #32768
        with pytest.raises(LookupError, match="Multiple visible parent controls"):
            driver._resolve_control_once({"title": "Delete", "control_type": "Button", "parent_title_re": r"7:3\d PM"})

        # #32768 system-menu fallback with parent_title_re
        resolved_menu = driver._resolve_control_once({"title": "Open in new tab", "control_type": "MenuItem", "parent_title_re": r"History Context Menu"})
        assert resolved_menu is menu_action

        # inspect_element with parent_title_re
        inspected = driver._inspect_element(
            WindowsInspectElementParams(
                locator={"title": "Ready", "control_type": "Text", "parent_title_re": r"Status Panel"},
                attributes=("title", "value"),
            )
        )
        assert inspected["status"] == "passed"
        assert inspected["output"]["attributes"]["value"] == {"state": "value", "value": "https://www.bing.com/"}

        # assert_state with parent_title_re
        state_ok = driver._assert_state(
            WindowsAssertStateParams(
                locator={"title": "Ready", "control_type": "Text", "parent_title_re": r"Status Panel"},
                text={"contains": "bing.com"},
                visible=True,
            )
        )
        assert state_ok["status"] == "passed"

        # assert_elements_order with parent_title_re
        order_ok = driver._assert_elements_order(
            WindowsAssertElementsOrderParams(
                elements=[
                    {"locator": {"title": "Delete", "control_type": "Button", "parent_title_re": r"bing\.com"}},
                    {"locator": {"title": "Delete", "control_type": "Button", "parent_title_re": r"google\.com"}},
                ],
                direction="vertical",
            )
        )
        assert order_ok["status"] == "passed"

        # assert_not_visible with parent_title_re: missing parent passes, visible match fails, ambiguous parents fail
        not_vis_missing_parent = driver._assert_not_visible(WindowsAssertNotVisibleParams(locator={"title": "Delete", "control_type": "Button", "parent_title_re": r"example\.org"}))
        assert not_vis_missing_parent["status"] == "passed"

        not_vis_present = driver._assert_not_visible(WindowsAssertNotVisibleParams(locator={"title": "Delete", "control_type": "Button", "parent_title_re": r"bing\.com"}))
        assert not_vis_present["status"] == "failed"
        assert not_vis_present["failure_category"] == "assertion_error"

        not_vis_ambiguous = driver._assert_not_visible(WindowsAssertNotVisibleParams(locator={"title": "Delete", "control_type": "Button", "parent_title_re": r"7:3\d PM"}))
        assert not_vis_ambiguous["status"] == "failed"
        assert not_vis_ambiguous["failure_category"] == "target_resolution_error"
    finally:
        driver.close()


def test_right_click_on_moves_and_settles_before_native_click(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    hwnd = 7201
    mouse = _FakeMouse(events)
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_ensure_window_foreground_if_configured", lambda: hwnd)
    monkeypatch.setattr(driver, "_require_foreground", lambda _hwnd: None)
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)
    monkeypatch.setattr(driver, "_validated_pointer_point", lambda x, y, _hwnd: (int(x), int(y)))
    monkeypatch.setattr(driver, "_resolve_pointer_coords", lambda params, _hwnd, validate_center=True: ((310, 220), False))
    monkeypatch.setattr("fsq_agent.drivers.windows._pywinauto.time.sleep", lambda seconds: events.append(f"sleep:{seconds:.3f}"))
    try:
        assert driver.right_click_on(WindowsRightClickOnParams(locator={"title": "Tab"}))["status"] == "passed"
        assert events == ["mouse_move:(310, 220)", "sleep:0.050", "mouse_click:(310, 220):right"]

        events.clear()
        assert driver.right_click_on(WindowsRightClickOnParams(point={"x": 180, "y": 140}))["status"] == "passed"
        assert events == ["mouse_move:(180, 140)", "sleep:0.050", "mouse_click:(180, 140):right"]
    finally:
        driver.close()


def test_hover_on_two_step_approach_respects_control_window_edge_and_1px_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    hwnd = 7202
    mouse = _FakeMouse(events)
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    state = {"iconic": False, "focused": True}
    window = _FakeInteractiveWindow(hwnd, 9202, events, state)

    class _Control:
        def __init__(self, left: int, top: int, right: int, bottom: int) -> None:
            self._rect = SimpleNamespace(
                left=left,
                top=top,
                right=right,
                bottom=bottom,
                mid_point=lambda: ((left + right) // 2, (top + bottom) // 2),
            )

        def rectangle(self) -> Any:
            return self._rect

    controls = {
        "Panel": _Control(100, 200, 200, 300),
        "TwoPx": _Control(150, 250, 152, 251),
        "OnePx": _Control(150, 250, 151, 251),
    }

    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_mouse_module", lambda: mouse)
    monkeypatch.setattr(driver, "_is_win32_window", lambda candidate: candidate == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _candidate: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd)
    monkeypatch.setattr(driver, "_win32_window_rect", lambda candidate: (100, 200, 500, 600) if candidate == hwnd else None)
    monkeypatch.setattr(driver, "_control_from_kwargs", lambda locator: controls[locator["title"]])
    monkeypatch.setattr("fsq_agent.drivers.windows._pywinauto.time.sleep", lambda seconds: events.append(f"sleep:{seconds:.3f}"))
    try:
        # Locator center hover approaches from (x - 2, y) within control bounds
        assert driver.hover_on(WindowsHoverOnParams(locator={"title": "Panel"}))["status"] == "passed"
        assert events == ["mouse_move:(148, 250)", "sleep:0.030", "mouse_move:(150, 250)"]

        # Top-left anchor (0.0, 0.0) clamps inward to +2px instead of leaving control bounds
        events.clear()
        assert driver.hover_on(WindowsHoverOnParams(locator={"title": "Panel"}, anchor={"x": 0.0, "y": 0.0}))["status"] == "passed"
        assert events == ["mouse_move:(102, 200)", "sleep:0.030", "mouse_move:(100, 200)"]

        # 2px-wide control falls back to 1px inward offset when 2px does not fit
        events.clear()
        assert driver.hover_on(WindowsHoverOnParams(locator={"title": "TwoPx"}, anchor={"x": 0.0, "y": 0.0}))["status"] == "passed"
        assert events == ["mouse_move:(151, 250)", "sleep:0.030", "mouse_move:(150, 250)"]

        # 1x1 control has no distinct in-bounds approach point -> single mouse.move without sleep
        events.clear()
        assert driver.hover_on(WindowsHoverOnParams(locator={"title": "OnePx"}, anchor={"x": 0.0, "y": 0.0}))["status"] == "passed"
        assert events == ["mouse_move:(150, 250)"]

        # Explicit point uses bound window rectangle; top-left corner approaches from +2px inward
        events.clear()
        assert driver.hover_on(WindowsHoverOnParams(point={"x": 100, "y": 200}))["status"] == "passed"
        assert events == ["mouse_move:(102, 200)", "sleep:0.030", "mouse_move:(100, 200)"]
    finally:
        driver.close()


def test_owned_popup_unified_in_resolve_ui_snapshot_and_elements_order_without_duplication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Rect:
        def __init__(self, left: int, top: int, right: int, bottom: int) -> None:
            self.left, self.top, self.right, self.bottom = left, top, right, bottom

    class _Control:
        def __init__(self, title: str, runtime_id: tuple[int, int], rect: _Rect, control_type: str = "ListItem") -> None:
            self._title = title
            self._rect = rect
            self.element_info = SimpleNamespace(control_type=control_type, automation_id="", class_name="", runtime_id=runtime_id)

        def window_text(self) -> str:
            return self._title

        def is_enabled(self) -> bool:
            return True

        def is_visible(self) -> bool:
            return True

        def rectangle(self) -> _Rect:
            return self._rect

        def children(self) -> list[Any]:
            return []

    class _PopupWindow:
        def __init__(self, handle: int, title: str, items: list[_Control], class_name: str = "Chrome_WidgetWin_1") -> None:
            self.handle = handle
            self._title = title
            self._items = items
            self.element_info = SimpleNamespace(
                control_type="Window",
                automation_id="",
                class_name=class_name,
                runtime_id=(1, handle),
                handle=handle,
            )

        def window_text(self) -> str:
            return self._title

        def is_enabled(self) -> bool:
            return True

        def is_visible(self) -> bool:
            return True

        def rectangle(self) -> _Rect:
            return _Rect(100, 50, 420, 300)

        def children(self) -> list[Any]:
            return list(self._items)

        def descendants(self, **kwargs: Any) -> list[Any]:
            ct = kwargs.get("control_type")
            return [item for item in self._items if ct is None or item.element_info.control_type == ct]

    class _MainWindow:
        handle = 7001
        element_info = SimpleNamespace(control_type="Window", automation_id="", class_name="Chrome_WidgetWin_1", runtime_id=(1, 7001), handle=7001)

        def __init__(self, children: list[_Control]) -> None:
            self._children = children

        def window_text(self) -> str:
            return "Edge"

        def is_enabled(self) -> bool:
            return True

        def is_visible(self) -> bool:
            return True

        def rectangle(self) -> _Rect:
            return _Rect(0, 0, 1200, 800)

        def children(self) -> list[Any]:
            return list(self._children)

        def descendants(self, **kwargs: Any) -> list[Any]:
            ct = kwargs.get("control_type")
            return [item for item in self._children if ct is None or item.element_info.control_type == ct]

        def child_window(self, **kwargs: Any) -> Any:
            return SimpleNamespace(exists=lambda: False)

    shared_ctrl = _Control("Shared Toolbar Node", (10, 1), _Rect(10, 10, 90, 40), control_type="Button")
    lower_item = _Control("ZOrder Target", (10, 2), _Rect(110, 60, 250, 90))
    top_item = _Control("ZOrder Target", (10, 3), _Rect(110, 60, 250, 90))
    popup_first = _Control("Omnibox First", (10, 4), _Rect(110, 100, 300, 130))
    popup_second = _Control("Omnibox Second", (10, 5), _Rect(110, 140, 300, 170))
    menu_window = _PopupWindow(7050, "System", [], class_name="#32768")
    lower_popup = _PopupWindow(7060, "Lower Flyout", [lower_item])
    top_popup = _PopupWindow(7070, "Downloads Flyout", [shared_ctrl, top_item, popup_first, popup_second])
    main_window = _MainWindow([shared_ctrl])

    popup_map = {7050: menu_window, 7060: lower_popup, 7070: top_popup}
    connect_calls: list[int] = []

    class _FakeApplication:
        def __init__(self, *, backend: str) -> None:
            self.backend = backend

        def connect(self, *, handle: int) -> Any:
            connect_calls.append(handle)
            win = popup_map[handle]
            return SimpleNamespace(window=lambda handle: SimpleNamespace(wrapper_object=lambda: win))

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_require_window", lambda: main_window)
    monkeypatch.setattr(driver, "_real_window_handle", lambda w: 7001 if w is main_window else None)
    monkeypatch.setattr(driver, "_window_process_id", lambda hwnd: 8800 if hwnd == 7001 else None)
    monkeypatch.setattr(driver, "_active_system_menu_windows", lambda _window: [menu_window])
    # _enumerate_visible_owned_popups returns bottom-to-top painting order; 7070 is topmost and 7050 is already in system menus.
    monkeypatch.setattr(
        driver,
        "_enumerate_visible_owned_popups",
        lambda hwnd, pid, base_rect: [
            (7050, (100, 50, 420, 300)),
            (7060, (100, 50, 420, 300)),
            (7070, (100, 50, 420, 300)),
        ],
    )
    monkeypatch.setattr(driver, "_application_cls", lambda: _FakeApplication)

    try:
        # Handle 7050 deduplicated; top_popup (7070) searched before lower_popup (7060).
        resolved_literal = driver._resolve_control_once({"title": "ZOrder Target", "control_type": "ListItem"})
        assert resolved_literal is top_item
        assert connect_calls == [7070, 7060]

        resolved_regex = driver._resolve_control_once({"title_re": "^Omnibox First$", "control_type": "ListItem"})
        assert resolved_regex is popup_first

        # _ui_snapshot includes popup items and does NOT duplicate shared_ctrl already in main_window.
        snap = driver._ui_snapshot()
        assert snap["format"] == "xml"
        assert "Omnibox First" in snap["xml"]
        assert snap["xml"].count("Shared Toolbar Node") == 1

        # Active auxiliary popup is NOT starved when main window hits UI_SNAPSHOT_MAX_NODES.
        monkeypatch.setattr(_pywinauto, "UI_SNAPSHOT_MAX_NODES", 10)
        main_window._children = [shared_ctrl, *(_Control(f"DOM Node {i}", (20, i), _Rect(10, 50 + i, 90, 70 + i), control_type="Text") for i in range(25))]
        capped_snap = driver._ui_snapshot()
        assert capped_snap["format"] == "xml"
        assert "Omnibox First" in capped_snap["xml"]
        assert capped_snap["xml"].count("Shared Toolbar Node") == 1

        # _assert_elements_order falls back to auxiliary windows on non-ambiguous LookupError.
        order_result = driver._assert_elements_order(
            WindowsAssertElementsOrderParams(
                direction="vertical",
                elements=[
                    {"locator": {"title": "Omnibox First", "control_type": "ListItem"}},
                    {"locator": {"title": "Omnibox Second", "control_type": "ListItem"}},
                ],
            )
        )
        assert order_result["status"] == "passed"
        assert order_result["output"]["actual_order"] == [0, 1]
    finally:
        driver.close()


def test_assert_elements_order_polls_when_require_all_true_and_element_appears_on_second_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    sleeps: list[float] = []
    snapshot_calls = 0

    def fake_monotonic() -> float:
        return now

    def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_require_window", object)
    monkeypatch.setattr(driver, "_active_auxiliary_windows", lambda _window: [])
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=fake_monotonic, sleep=fake_sleep))

    def fake_visible_control(_window: object, locator: dict[str, Any], *, exact_control_titles: bool = False) -> str:
        nonlocal snapshot_calls
        title = str(locator["title"])
        if title == "First":
            snapshot_calls += 1
            return "First"
        if snapshot_calls == 1:
            raise LookupError("transiently missing")
        return "Second"

    monkeypatch.setattr(driver, "_visible_control_from_locator", fake_visible_control)
    monkeypatch.setattr(
        driver,
        "_element_rectangle",
        lambda ctrl: {"left": 10, "top": 10, "right": 50, "bottom": 30} if ctrl == "First" else {"left": 60, "top": 10, "right": 100, "bottom": 30},
    )
    monkeypatch.setattr(driver, "_element_runtime_id", lambda ctrl: (1,) if ctrl == "First" else (2,))

    try:
        result = driver.assert_elements_order(
            WindowsAssertElementsOrderParams(
                direction="horizontal",
                require_all=True,
                elements=[{"locator": {"title": "First"}}, {"locator": {"title": "Second"}}],
            )
        )
        assert result["status"] == "passed"
        assert snapshot_calls == 2
        assert sleeps == [pytest.approx(_pywinauto._LOCATOR_LOOKUP_POLL_SECONDS)]

        # Pure ordering mismatch returns assertion_error immediately without extra wait.
        sleeps.clear()
        mismatch = driver.assert_elements_order(
            WindowsAssertElementsOrderParams(
                direction="horizontal",
                require_all=True,
                expected_order=[1, 0],
                elements=[{"locator": {"title": "First"}}, {"locator": {"title": "Second"}}],
            )
        )
        assert mismatch["status"] == "failed"
        assert mismatch["failure_category"] == "assertion_error"
        assert sleeps == []
    finally:
        driver.close()


def test_ui_snapshot_and_assert_not_visible_retry_transient_com_error(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    sleeps: list[float] = []

    def fake_monotonic() -> float:
        return now

    def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    class _FlakyWindow:
        def __init__(self) -> None:
            self.extract_calls = 0
            self.descendant_calls = 0

        @property
        def element_info(self) -> Any:
            self.extract_calls += 1
            if self.extract_calls == 1:
                raise _FakeCOMError(-2147220991)
            return SimpleNamespace(control_type="Window", automation_id="", class_name="Edge", runtime_id=(1, 1))

        def window_text(self) -> str:
            return "Edge"

        def is_enabled(self) -> bool:
            return True

        def is_visible(self) -> bool:
            return True

        def rectangle(self) -> Any:
            return SimpleNamespace(left=0, top=0, right=800, bottom=600)

        def children(self) -> list[Any]:
            return []

        def descendants(self, **kwargs: Any) -> list[Any]:
            self.descendant_calls += 1
            if self.descendant_calls == 1:
                raise _FakeCOMError(-2147220991)
            return []

    flaky_window = _FlakyWindow()
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    monkeypatch.setattr(driver, "_require_window", lambda: flaky_window)
    monkeypatch.setattr(driver, "_active_auxiliary_windows", lambda _window: [])
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=fake_monotonic, sleep=fake_sleep))

    try:
        snap = driver._ui_snapshot()
        assert snap["format"] == "xml"
        assert "Edge" in snap["xml"]
        assert sleeps == [pytest.approx(_pywinauto._UIA_TRANSIENT_RETRY_POLL_SECONDS)]

        sleeps.clear()
        result = driver._assert_not_visible(WindowsAssertNotVisibleParams(locator={"title": "Toast"}))
        assert result["status"] == "passed"
        assert flaky_window.descendant_calls == 2
        assert sleeps == [pytest.approx(_pywinauto._UIA_TRANSIENT_RETRY_POLL_SECONDS)]

        # Non-transient COMError propagates immediately without sleeping.
        sleeps.clear()
        monkeypatch.setattr(driver, "_matching_controls", lambda *_a, **_kw: (_ for _ in ()).throw(_FakeCOMError(-2147467259)))
        with pytest.raises(_FakeCOMError):
            driver._assert_not_visible(WindowsAssertNotVisibleParams(locator={"title": "Toast"}))
        assert sleeps == []
    finally:
        driver.close()


@pytest.mark.parametrize("clear", [True, False])
def test_type_text_waits_for_focus_and_clear_settle(monkeypatch: pytest.MonkeyPatch, clear: bool) -> None:
    hwnd = 7010
    events: list[str] = []
    window = _FakeInteractiveWindow(hwnd, 8800, events, {"iconic": False, "focused": False})

    class _Control:
        def click_input(self) -> None:
            events.append("click_input")

        def set_focus(self) -> None:
            events.append("set_focus")

        def type_keys(self, text: str, **kwargs: Any) -> None:
            events.append(f"type_keys:{text}:with_spaces={kwargs.get('with_spaces')}:set_foreground={kwargs.get('set_foreground')}")

    def _fake_sleep(seconds: float) -> None:
        events.append(f"sleep:{seconds:.3f}")

    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    driver._bound_handle = hwnd
    monkeypatch.setattr(driver, "_resolve_main_window", lambda **kwargs: window)
    monkeypatch.setattr(driver, "_control_with_retry_flag", lambda _params: (_Control(), False))
    monkeypatch.setattr(driver, "_is_win32_window", lambda handle: handle == hwnd)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda _handle: False)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: hwnd)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=_fake_sleep))

    try:
        result = driver.type_text(WindowsTypeTextParams(locator={"control_type": "Edit", "automation_id": "view_1017"}, text="https://example.com", clear=clear))
        assert result["status"] == "passed"
        expected = ["click_input", "set_focus"]
        if clear:
            expected.append("type_keys:^a{BACKSPACE}:with_spaces=True:set_foreground=False")
        expected.extend(
            [
                f"sleep:{_pywinauto._TYPE_TEXT_CLEAR_SETTLE_SECONDS:.3f}",
                "type_keys:https://example.com:with_spaces=True:set_foreground=False",
            ]
        )
        assert events == expected
    finally:
        driver.close()


def test_window_ready_timeout_default_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _pywinauto.WINDOW_READY_TIMEOUT_SECONDS == 90.0

    monkeypatch.delenv("FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS", raising=False)
    assert _pywinauto._resolve_window_ready_timeout_seconds() == 90.0

    monkeypatch.setenv("FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS", "45")
    assert _pywinauto._resolve_window_ready_timeout_seconds() == 45.0

    monkeypatch.setenv("FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS", "120.5")
    assert _pywinauto._resolve_window_ready_timeout_seconds() == 120.5

    # Clamping positive values to [1.0, 300.0].
    monkeypatch.setenv("FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS", "0.25")
    assert _pywinauto._resolve_window_ready_timeout_seconds() == 1.0

    monkeypatch.setenv("FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS", "500")
    assert _pywinauto._resolve_window_ready_timeout_seconds() == 300.0

    # Invalid, non-positive, and non-finite values fall back to WINDOW_READY_TIMEOUT_SECONDS.
    for raw in ("", "   ", "not-a-number", "0", "-5", "nan", "inf", "-inf"):
        monkeypatch.setenv("FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS", raw)
        assert _pywinauto._resolve_window_ready_timeout_seconds() == 90.0

    # Monkeypatching WINDOW_READY_TIMEOUT_SECONDS still controls timeout when env var is unset.
    monkeypatch.delenv("FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 0.05)
    assert _pywinauto._resolve_window_ready_timeout_seconds() == 0.05

    now = [0.0]

    def _fake_monotonic() -> float:
        return now[0]

    def _fake_sleep(seconds: float) -> None:
        now[0] += seconds

    driver = PywinautoWindowsDriver(window_title_re=".*Missing")
    monkeypatch.setattr(driver, "_application_cls", lambda: object)
    monkeypatch.setattr(driver, "_select_target_window", lambda *_a, **_kw: (_ for _ in ()).throw(LookupError("not ready")))
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=_fake_monotonic, sleep=_fake_sleep))
    try:
        with pytest.raises(TimeoutError, match=r"Timed out after 0\.1 seconds") as exc_info:
            driver._resolve_main_window(wait=True)
        assert "diagnostics:" not in str(exc_info.value)
        assert now[0] == pytest.approx(0.05)
    finally:
        driver.close()


def test_resolve_main_window_timeout_includes_process_and_window_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    app_path = r"C:\Program Files\Example\app.exe"
    target_norm = _pywinauto._normalize_windows_executable_path(app_path)
    other_norm = _pywinauto._normalize_windows_executable_path(r"C:\Windows\System32\notepad.exe")

    monkeypatch.setenv("FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS", "12")
    now = [0.0]

    def _fake_monotonic() -> float:
        return now[0]

    def _fake_sleep(seconds: float) -> None:
        now[0] += seconds

    driver = PywinautoWindowsDriver(app_path=app_path, window_title_re=".*Example")
    driver._launched = True
    driver._launched_pid = 4100

    pid_paths = {
        4100: target_norm,
        4200: target_norm,
        9999: other_norm,
    }
    top_windows = [
        SimpleNamespace(handle=101, process_id=4100, visible=True),
        SimpleNamespace(handle=102, process_id=4200, visible=False),
        SimpleNamespace(handle=103, process_id=4200, visible=True),
        SimpleNamespace(handle=104, process_id=9999, visible=True),
    ]

    monkeypatch.setattr(driver, "_application_cls", lambda: object)
    monkeypatch.setattr(driver, "_select_target_window", lambda *_a, **_kw: (_ for _ in ()).throw(LookupError("no visible window")))
    monkeypatch.setattr(driver, "_is_launched_process_exited", lambda: False)
    monkeypatch.setattr(driver, "_list_process_ids", lambda: [4200, 9999, 4100])
    monkeypatch.setattr(driver, "_safe_normalized_process_path", pid_paths.get)
    monkeypatch.setattr(driver, "_list_top_windows", lambda **kwargs: top_windows)
    monkeypatch.setattr(driver, "_is_window_iconic", lambda hwnd: hwnd == 103)
    monkeypatch.setattr(driver, "_is_window_visible_and_non_iconic", lambda elem, hwnd: bool(elem.visible) and hwnd != 103)
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=_fake_monotonic, sleep=_fake_sleep))

    try:
        with pytest.raises(TimeoutError) as exc_info:
            driver._resolve_main_window(wait=True)
        message = str(exc_info.value)
        assert "Timed out after 12.0 seconds" in message
        assert "started_pid=4100 (alive)" in message
        assert "matching_pids=[4100, 4200]" in message
        assert "windows(visible=1, hidden=1, minimized=1)" in message

        now[0] = 0.0
        monkeypatch.setattr(driver, "_is_launched_process_exited", lambda: True)
        with pytest.raises(TimeoutError) as exited_exc_info:
            driver._resolve_main_window(wait=True)
        assert "started_pid=4100 (exited)" in str(exited_exc_info.value)
    finally:
        driver.close()


def test_resolve_main_window_timeout_diagnostics_failure_never_masks_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    app_path = r"C:\Program Files\Example\app.exe"
    monkeypatch.delenv("FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setattr(_pywinauto, "WINDOW_READY_TIMEOUT_SECONDS", 0.0)

    driver = PywinautoWindowsDriver(app_path=app_path, window_title_re=".*Example")
    driver._launched = True
    driver._launched_pid = 5100

    monkeypatch.setattr(driver, "_application_cls", lambda: object)
    monkeypatch.setattr(driver, "_select_target_window", lambda *_a, **_kw: (_ for _ in ()).throw(LookupError("still launching")))
    monkeypatch.setattr(driver, "_is_launched_process_exited", lambda: (_ for _ in ()).throw(OSError("access denied")))
    monkeypatch.setattr(driver, "_list_process_ids", lambda: (_ for _ in ()).throw(RuntimeError("enum failed")))
    monkeypatch.setattr(driver, "_list_top_windows", lambda **kwargs: (_ for _ in ()).throw(ConfigurationError("pywinauto unavailable")))

    try:
        with pytest.raises(TimeoutError) as exc_info:
            driver._resolve_main_window(wait=True)
        message = str(exc_info.value)
        assert "Timed out after 0.0 seconds" in message
        assert "started_pid=5100 (unknown)" in message
        assert "matching_pids=unavailable" in message
        assert "windows=unavailable" in message
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("bound_hwnd", "foreground_hwnd", "expected_set_foreground"),
    [
        pytest.param(101, 101, True, id="main-window-foreground"),
        pytest.param(101, 202, False, id="same-process-popup-foreground"),
        pytest.param(None, None, True, id="no-hwnd"),
    ],
)
def test_press_key_set_foreground_preserves_same_process_popups_and_focuses_main_window(
    monkeypatch: pytest.MonkeyPatch,
    bound_hwnd: int | None,
    foreground_hwnd: int | None,
    expected_set_foreground: bool,
) -> None:
    calls: list[dict[str, object]] = []

    class _RecordingWindow:
        def type_keys(self, key: str, **kwargs: object) -> None:
            calls.append({"key": key, **kwargs})

    driver = PywinautoWindowsDriver(app_path=r"C:\Program Files\Example\app.exe", window_title_re=".*Example")
    monkeypatch.setattr(driver, "_ensure_window_foreground", lambda: (_RecordingWindow(), bound_hwnd))
    monkeypatch.setattr(driver, "_require_foreground", lambda _hwnd: None)
    monkeypatch.setattr(driver, "_foreground_window_handle", lambda: foreground_hwnd)
    monkeypatch.setattr(driver, "_window_process_id", lambda _hwnd: 7000)
    monkeypatch.setattr(driver, "_is_external_popup", lambda *_args: False)
    monkeypatch.setattr(driver, "_is_win32_window_enabled", lambda _hwnd: True)

    try:
        result = driver.press_key(WindowsPressKeyParams(key="^t"))
        assert result["status"] == "passed"
        assert calls == [{"key": "^t", "with_spaces": True, "set_foreground": expected_set_foreground}]
    finally:
        driver.close()


def test_auxiliary_window_children_fallback_resolves_nested_submenu_and_parent_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    from types import SimpleNamespace

    from fsq_agent.models import WindowsAssertNotVisibleParams

    class _FakeUiaElement:
        def __init__(
            self,
            *,
            name: str,
            control_type: str,
            class_name: str = "",
            automation_id: str = "",
            visible: bool = True,
            runtime_id: tuple[int, ...] = (),
            find_all_results: list[object] | None = None,
        ) -> None:
            self.CurrentName = name
            self.CurrentClassName = ""
            self.CurrentAutomationId = automation_id
            self.CurrentIsOffscreen = not visible
            self._control_type = control_type
            self._class_name = class_name
            self._runtime_id = runtime_id
            self._find_all_results = find_all_results or []

        def FindAll(self, _scope: object, _condition: object) -> object:
            results = self._find_all_results
            return SimpleNamespace(Length=len(results), GetElement=lambda idx: results[idx])

    class _FakeWrapper:
        def __init__(
            self,
            native_el: _FakeUiaElement,
            *,
            children: list[_FakeWrapper] | None = None,
            backend: object | None = None,
        ) -> None:
            self._children = children or []
            self.children_calls = 0
            self.backend = backend
            self.element_info = SimpleNamespace(
                element=native_el,
                control_type=native_el._control_type,
                class_name=native_el._class_name,
                automation_id=native_el.CurrentAutomationId,
                runtime_id=native_el._runtime_id,
            )

        def children(self) -> list[_FakeWrapper]:
            self.children_calls += 1
            return list(self._children)

        def window_text(self) -> str:
            return self.element_info.element.CurrentName

        def is_visible(self) -> bool:
            return not self.element_info.element.CurrentIsOffscreen

    uia = SimpleNamespace(tree_scope={"descendants": 4}, build_condition=lambda **kwargs: kwargs)
    monkeypatch.setitem(sys.modules, "pywinauto.uia_defines", SimpleNamespace(IUIA=lambda: uia))

    backend = SimpleNamespace(
        element_info_class=lambda native_el: SimpleNamespace(
            element=native_el,
            control_type=native_el._control_type,
            class_name=native_el._class_name,
            automation_id=native_el.CurrentAutomationId,
            runtime_id=native_el._runtime_id,
        ),
        generic_wrapper_class=lambda info: _FakeWrapper(info.element, backend=None),
    )

    opened_item = _FakeWrapper(
        _FakeUiaElement(
            name="Google group - Opened",
            control_type="MenuItem",
            class_name="MenuItemView",
            automation_id="saved_group_opened",
            visible=True,
            runtime_id=(1, 10),
        ),
        backend=backend,
    )
    hidden_item = _FakeWrapper(
        _FakeUiaElement(
            name="Google group - Opened",
            control_type="MenuItem",
            class_name="MenuItemView",
            visible=False,
            runtime_id=(1, 11),
        ),
        backend=backend,
    )
    delete_item = _FakeWrapper(
        _FakeUiaElement(name="Delete", control_type="MenuItem", class_name="MenuItemView", visible=True, runtime_id=(1, 12)),
        backend=backend,
    )
    closed_item = _FakeWrapper(
        _FakeUiaElement(
            name="Google group - Closed",
            control_type="MenuItem",
            class_name="MenuItemView",
            visible=True,
            runtime_id=(1, 13),
        ),
        backend=backend,
    )
    submenu_view = _FakeWrapper(
        _FakeUiaElement(name="SavedTabGroup", control_type="Menu", class_name="SubmenuView", visible=True, runtime_id=(1, 3)),
        children=[hidden_item, opened_item, delete_item, closed_item],
        backend=backend,
    )
    scroll_container = _FakeWrapper(
        _FakeUiaElement(name="", control_type="Pane", class_name="MenuScrollViewContainer", visible=True, runtime_id=(1, 2)),
        children=[submenu_view],
        backend=backend,
    )
    # Auxiliary popup whose FindAll(TreeScope_Descendants) returns empty, but children() exposes the nested submenu.
    aux_popup = _FakeWrapper(
        _FakeUiaElement(name="Tab groups", control_type="Window", class_name="Chrome_WidgetWin_1", visible=True, runtime_id=(1, 1)),
        children=[scroll_container],
        backend=backend,
    )

    class _EmptyMainWindow:
        def child_window(self, **_kwargs: object) -> object:
            return SimpleNamespace(exists=lambda: False)

        def descendants(self, **_kwargs: object) -> list[object]:
            return []

    driver = PywinautoWindowsDriver()
    main_window = _EmptyMainWindow()
    monkeypatch.setattr(driver, "_require_window", lambda: main_window)
    monkeypatch.setattr(driver, "_should_prioritize_auxiliary_popups", lambda _w: True)
    monkeypatch.setattr(driver, "_active_auxiliary_windows", lambda _w: [aux_popup])

    try:
        # 1. Exact title + control_type + class_name resolves nested MenuItemView and skips invisible duplicate.
        found_opened = driver._resolve_control_once({"title": "Google group - Opened", "control_type": "MenuItem", "class_name": "MenuItemView"})
        assert found_opened is opened_item

        # 2. title_re resolves nested MenuItem.
        found_delete = driver._resolve_control_once({"title_re": "^Delete$", "control_type": "MenuItem"})
        assert found_delete is delete_item

        # 3. parent_* scoped lookup resolves parent Menu and nested MenuItemView via children() fallback.
        found_closed = driver._resolve_control_once(
            {
                "parent_control_type": "Menu",
                "parent_title": "SavedTabGroup",
                "title": "Google group - Closed",
                "control_type": "MenuItem",
                "class_name": "MenuItemView",
            }
        )
        assert found_closed is closed_item

        # 4. assert_not_visible also detects visible nested submenu items in auxiliary windows.
        not_visible_result = driver.assert_not_visible(WindowsAssertNotVisibleParams(locator={"title": "Google group - Opened", "control_type": "MenuItem"}))
        assert not_visible_result["status"] == "failed"
        assert not_visible_result["failure_category"] == "assertion_error"

        # 5. Fast path: when FindAll already finds the control, children() fallback is NOT invoked.
        direct_native = _FakeUiaElement(name="FastItem", control_type="MenuItem", class_name="MenuItemView", visible=True, runtime_id=(2, 2))
        fast_aux = _FakeWrapper(
            _FakeUiaElement(
                name="FastMenu",
                control_type="Window",
                visible=True,
                runtime_id=(2, 1),
                find_all_results=[direct_native],
            ),
            children=[opened_item],
            backend=backend,
        )
        monkeypatch.setattr(driver, "_active_auxiliary_windows", lambda _w: [fast_aux])
        found_fast = driver._resolve_control_once({"title": "FastItem", "control_type": "MenuItem"})
        assert found_fast.window_text() == "FastItem"
        assert fast_aux.children_calls == 0

        # 6. Bounded node cap stops traversal safely on oversized trees.
        monkeypatch.setattr(_pywinauto, "_CHILDREN_FALLBACK_MAX_NODES", 3)
        deep_leaf = _FakeWrapper(
            _FakeUiaElement(name="TooDeep", control_type="MenuItem", visible=True, runtime_id=(3, 99)),
            backend=backend,
        )
        chain = deep_leaf
        for idx in range(5):
            chain = _FakeWrapper(
                _FakeUiaElement(name=f"Layer{idx}", control_type="Pane", visible=True, runtime_id=(3, idx + 1)),
                children=[chain],
                backend=backend,
            )
        capped_aux = _FakeWrapper(
            _FakeUiaElement(name="DeepMenu", control_type="Window", visible=True, runtime_id=(3, 0)),
            children=[chain],
            backend=backend,
        )
        monkeypatch.setattr(driver, "_active_auxiliary_windows", lambda _w: [capped_aux])
        with pytest.raises(LookupError):
            driver._resolve_control_once({"title": "TooDeep", "control_type": "MenuItem"})
    finally:
        driver.close()


def test_main_window_and_aux_root_children_fallback_matches_edge_tab_groups_snapshot_structure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    from types import SimpleNamespace

    class _FakeUiaElement:
        def __init__(
            self,
            *,
            name: str,
            control_type: str,
            class_name: str = "",
            visible: bool = True,
            enabled: bool = True,
            runtime_id: tuple[int, ...] = (),
            find_all_results: list[object] | None = None,
            empty_text_pattern: bool = False,
        ) -> None:
            self.CurrentName = name
            self.CurrentClassName = class_name if empty_text_pattern else ""
            self.CurrentAutomationId = ""
            self.CurrentIsOffscreen = not visible
            self._enabled = enabled
            self._control_type = control_type
            self._class_name = class_name
            self._runtime_id = runtime_id
            self._find_all_results = find_all_results or []
            self._empty_text_pattern = empty_text_pattern

        def FindAll(self, _scope: object, _condition: object) -> object:
            results = self._find_all_results
            return SimpleNamespace(Length=len(results), GetElement=lambda idx: results[idx])

        def GetCurrentPropertyValue(self, _prop_id: object) -> bool:
            return self._empty_text_pattern

        def GetCurrentPattern(self, _pattern_id: object) -> object:
            native_text = SimpleNamespace(DocumentRange=SimpleNamespace(GetText=lambda _: ""))
            return SimpleNamespace(QueryInterface=lambda _: native_text)

    class _FakeWrapper:
        def __init__(
            self,
            native_el: _FakeUiaElement,
            *,
            children: list[_FakeWrapper] | None = None,
            backend: object | None = None,
        ) -> None:
            self._children = children or []
            self.backend = backend
            self.element_info = SimpleNamespace(
                element=native_el,
                control_type=native_el._control_type,
                class_name=native_el._class_name,
                automation_id=native_el.CurrentAutomationId,
                runtime_id=native_el._runtime_id,
            )

        def child_window(self, **_kwargs: object) -> object:
            return SimpleNamespace(exists=lambda: False)

        def children(self) -> list[_FakeWrapper]:
            return list(self._children)

        def window_text(self) -> str:
            return self.element_info.element.CurrentName

        def is_visible(self) -> bool:
            return not self.element_info.element.CurrentIsOffscreen

    uia = SimpleNamespace(
        tree_scope={"descendants": 4},
        build_condition=lambda **kwargs: kwargs,
        UIA_dll=SimpleNamespace(UIA_IsTextPatternAvailablePropertyId=30040, UIA_TextPatternId=10014),
        ui_automation_client=SimpleNamespace(IUIAutomationTextPattern=object()),
    )
    monkeypatch.setitem(sys.modules, "pywinauto.uia_defines", SimpleNamespace(IUIA=lambda: uia))

    backend = SimpleNamespace(
        element_info_class=lambda native_el: SimpleNamespace(
            element=native_el,
            control_type=native_el._control_type,
            class_name=native_el._class_name,
            automation_id=native_el.CurrentAutomationId,
            runtime_id=native_el._runtime_id,
        ),
        generic_wrapper_class=lambda info: _FakeWrapper(info.element, backend=None),
    )

    # Mirror real Edge #74/#75 UIA layout under main window: disabled Intermediate D3D Window + MenuItemView with empty TextPattern.
    closed_item = _FakeWrapper(
        _FakeUiaElement(
            name="Google group - Closed",
            control_type="MenuItem",
            class_name="MenuItemView",
            visible=True,
            runtime_id=(10, 4),
            empty_text_pattern=True,
        ),
        backend=backend,
    )
    d3d_pane = _FakeWrapper(
        _FakeUiaElement(
            name="",
            control_type="Pane",
            class_name="Intermediate D3D Window",
            visible=False,
            enabled=False,
            runtime_id=(10, 3),
        ),
        children=[closed_item],
        backend=backend,
    )
    tab_groups_menu = _FakeWrapper(
        _FakeUiaElement(name="Tab groups", control_type="Menu", class_name="SubmenuView", visible=True, runtime_id=(10, 2)),
        children=[d3d_pane],
        backend=backend,
    )
    invisible_findall_hit = _FakeUiaElement(
        name="Google group - Closed",
        control_type="MenuItem",
        class_name="MenuItemView",
        visible=False,
        runtime_id=(10, 99),
    )
    main_window = _FakeWrapper(
        _FakeUiaElement(
            name="Microsoft Edge",
            control_type="Window",
            class_name="Chrome_WidgetWin_1",
            visible=True,
            runtime_id=(10, 1),
            find_all_results=[invisible_findall_hit],
        ),
        children=[tab_groups_menu],
        backend=backend,
    )

    # Auxiliary window whose root ITSELF is the Menu parent ("Google group - Opened") containing "Delete".
    delete_item = _FakeWrapper(
        _FakeUiaElement(name="Delete", control_type="MenuItem", class_name="MenuItemView", visible=True, runtime_id=(20, 2)),
        backend=backend,
    )
    aux_menu_root = _FakeWrapper(
        _FakeUiaElement(
            name="Google group - Opened",
            control_type="Menu",
            class_name="SubmenuView",
            visible=True,
            runtime_id=(20, 1),
            find_all_results=[invisible_findall_hit],
        ),
        children=[delete_item],
        backend=backend,
    )

    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_require_window", lambda: main_window)
    monkeypatch.setattr(driver, "_should_prioritize_auxiliary_popups", lambda _w: False)
    monkeypatch.setattr(driver, "_active_auxiliary_windows", lambda _w: [])

    try:
        # 1. Exact title under main window resolves through disabled/invisible container & empty TextPattern.
        found_exact = driver._resolve_control_once({"class_name": "MenuItemView", "control_type": "MenuItem", "title": "Google group - Closed"})
        assert found_exact is closed_item

        # 2. title_re under main window resolves even when FindAll only returned an invisible duplicate.
        found_re = driver._resolve_control_once({"class_name": "MenuItemView", "control_type": "MenuItem", "title_re": r"^Google group\b"})
        assert found_re is closed_item

        # 3. parent_* scoped lookup under main window resolves parent Menu and nested MenuItemView.
        found_parented = driver._resolve_control_once(
            {
                "class_name": "MenuItemView",
                "control_type": "MenuItem",
                "parent_control_type": "Menu",
                "parent_title": "Tab groups",
                "title_re": r"^Google group\b",
            }
        )
        assert found_parented is closed_item

        # 4. Auxiliary window whose root itself is the Menu parent resolves parent_* + child MenuItemView.
        monkeypatch.setattr(driver, "_active_auxiliary_windows", lambda _w: [aux_menu_root])
        found_delete = driver._resolve_control_once(
            {
                "class_name": "MenuItemView",
                "control_type": "MenuItem",
                "parent_control_type": "Menu",
                "parent_title": "Google group - Opened",
                "title": "Delete",
            }
        )
        assert found_delete is delete_item
    finally:
        driver.close()


def test_locator_matches_leading_whitespace_uia_titles_across_title_title_re_and_parent_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    from types import SimpleNamespace

    from fsq_agent.models import WindowsAssertNotVisibleParams

    class _FakeUiaElement:
        def __init__(
            self,
            *,
            name: str,
            control_type: str,
            class_name: str = "",
            visible: bool = True,
            runtime_id: tuple[int, ...] = (),
            descendants: list[_FakeUiaElement] | None = None,
        ) -> None:
            self.CurrentName = name
            self.CurrentClassName = ""
            self.CurrentAutomationId = ""
            self.CurrentIsOffscreen = not visible
            self._control_type = control_type
            self._class_name = class_name
            self._runtime_id = runtime_id
            self._descendants = descendants or []

        def FindAll(self, _scope: object, condition: dict[str, object]) -> object:
            # Simulate real UIA NamePropertyId exact equality (fails when leading space differs).
            matched: list[_FakeUiaElement] = []
            for item in self._descendants:
                if "name" in condition and item.CurrentName != condition["name"]:
                    continue
                if "control_type" in condition and item._control_type != condition["control_type"]:
                    continue
                if "class_name" in condition and item._class_name != condition["class_name"]:
                    continue
                matched.append(item)
            return SimpleNamespace(Length=len(matched), GetElement=lambda idx: matched[idx])

    class _FakeWrapper:
        def __init__(self, native_el: _FakeUiaElement, *, backend: object | None = None) -> None:
            self.backend = backend
            self.element_info = SimpleNamespace(
                element=native_el,
                control_type=native_el._control_type,
                class_name=native_el._class_name,
                automation_id=native_el.CurrentAutomationId,
                runtime_id=native_el._runtime_id,
            )

        def child_window(self, **_kwargs: object) -> object:
            return SimpleNamespace(exists=lambda: False)

        def children(self) -> list[_FakeWrapper]:
            return []

        def window_text(self) -> str:
            return self.element_info.element.CurrentName

        def is_visible(self) -> bool:
            return not self.element_info.element.CurrentIsOffscreen

    uia = SimpleNamespace(tree_scope={"descendants": 4}, build_condition=lambda **kwargs: kwargs)
    monkeypatch.setitem(sys.modules, "pywinauto.uia_defines", SimpleNamespace(IUIA=lambda: uia))

    backend = SimpleNamespace(
        element_info_class=lambda native_el: SimpleNamespace(
            element=native_el,
            control_type=native_el._control_type,
            class_name=native_el._class_name,
            automation_id=native_el.CurrentAutomationId,
            runtime_id=native_el._runtime_id,
        ),
        generic_wrapper_class=lambda info: _FakeWrapper(info.element, backend=backend),
    )

    delete_native = _FakeUiaElement(name="Delete", control_type="MenuItem", class_name="MenuItemView", runtime_id=(30, 3))
    opened_menu_native = _FakeUiaElement(
        name=" Google group - Opened",
        control_type="Menu",
        class_name="SubmenuView",
        runtime_id=(30, 2),
        descendants=[delete_native],
    )
    closed_item_native = _FakeUiaElement(
        name=" Google group - Closed",
        control_type="MenuItem",
        class_name="MenuItemView",
        runtime_id=(30, 4),
    )
    aux_popup = _FakeWrapper(
        _FakeUiaElement(
            name="Tab groups",
            control_type="Window",
            class_name="Chrome_WidgetWin_1",
            runtime_id=(30, 1),
            descendants=[opened_menu_native, closed_item_native, delete_native],
        ),
        backend=backend,
    )
    main_window = _FakeWrapper(
        _FakeUiaElement(name="Microsoft Edge", control_type="Window", runtime_id=(30, 0)),
        backend=backend,
    )

    driver = PywinautoWindowsDriver()
    monkeypatch.setattr(driver, "_require_window", lambda: main_window)
    monkeypatch.setattr(driver, "_should_prioritize_auxiliary_popups", lambda _w: True)
    monkeypatch.setattr(driver, "_active_auxiliary_windows", lambda _w: [aux_popup])

    try:
        # 1. Stripped literal title matches UIA CurrentName with leading U+0020 space.
        found_closed = driver._resolve_control_once({"title": "Google group - Closed", "control_type": "MenuItem", "class_name": "MenuItemView"})
        assert found_closed.window_text() == " Google group - Closed"

        # 2. Anchored title_re matches stripped UIA CurrentName.
        found_re = driver._resolve_control_once({"title_re": r"^Google group\b", "control_type": "MenuItem", "class_name": "MenuItemView"})
        assert found_re.window_text() == " Google group - Closed"

        # 3. parent_title matches Menu whose UIA CurrentName has leading U+0020 space.
        found_delete = driver._resolve_control_once(
            {
                "parent_control_type": "Menu",
                "parent_title": "Google group - Opened",
                "title": "Delete",
                "control_type": "MenuItem",
                "class_name": "MenuItemView",
            }
        )
        assert found_delete.window_text() == "Delete"

        # 4. parent_title_re with ^ anchor matches stripped parent Menu title.
        found_delete_re = driver._resolve_control_once(
            {
                "parent_control_type": "Menu",
                "parent_title_re": r"^Google group - Opened$",
                "title": "Delete",
                "control_type": "MenuItem",
            }
        )
        assert found_delete_re.window_text() == "Delete"

        # 5. Raw exact title (including leading space) still matches with zero regression.
        found_raw = driver._resolve_control_once({"title": " Google group - Closed", "control_type": "MenuItem", "class_name": "MenuItemView"})
        assert found_raw.window_text() == " Google group - Closed"

        # 6. assert_not_visible detects leading-space visible control as present (assertion_error).
        not_visible = driver.assert_not_visible(WindowsAssertNotVisibleParams(locator={"title": "Google group - Closed", "control_type": "MenuItem", "class_name": "MenuItemView"}))
        assert not_visible["status"] == "failed"
        assert not_visible["failure_category"] == "assertion_error"
    finally:
        driver.close()
