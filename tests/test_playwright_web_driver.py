# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from fsq_agent.core.harness._playwright_driver import PlaywrightWebDriver
from fsq_agent.models import (
    ConfigurationError,
    WebAssertNotVisibleParams,
    WebAssertTextParams,
    WebClickOnParams,
    WebCloseBrowserParams,
    WebHoverOnParams,
    WebNavigateToParams,
    WebSelectOptionParams,
    WebStartBrowserParams,
    WebUiSnapshotParams,
    WebWaitForParams,
)


class _FakeResponse:
    status = 200


class _FakePage:
    def __init__(self, *, aria_snapshot: str = '- document "Example"') -> None:
        self.url = "about:blank"
        self.viewport_size = {"width": 800, "height": 600}
        self.closed = False
        self._aria_snapshot = aria_snapshot
        self.thread_ids: list[int] = []
        self.aria_kwargs: dict[str, object] | None = None

    def _record_thread(self) -> None:
        self.thread_ids.append(threading.get_ident())

    def goto(self, url: str, **kwargs: object) -> _FakeResponse:
        self._record_thread()
        self.url = url
        return _FakeResponse()

    def aria_snapshot(self, **kwargs: object) -> str:
        self._record_thread()
        self.aria_kwargs = kwargs
        return self._aria_snapshot

    def close(self) -> None:
        self.closed = True


class _ThreadedFakePlaywrightDriver(PlaywrightWebDriver):
    def _create_page(self) -> object:
        self.create_thread_id = threading.get_ident()
        self.fake_page = _FakePage()
        return self.fake_page


class _FakeLocator:
    def inner_text(self, **kwargs: object) -> str:
        return "Search box\nResults"


class _ClickFakeLocator:
    def __init__(
        self,
        count: int = 1,
        visible: bool = True,
        *,
        inner_text: str = "Target text",
        multiple: bool = False,
        nth_results: list["_ClickFakeLocator"] | None = None,
        role_results: dict[str, "_ClickFakeLocator"] | None = None,
        bounding_box_value: dict[str, float] | object | None = ...,
        bounding_box_error: Exception | None = None,
    ) -> None:
        self.match_count = count
        self.visible = visible
        self.text = inner_text
        self.multiple = multiple
        self.nth_results = nth_results
        self.role_results = role_results or {}
        self.bounding_box_value = {"x": 10.0, "y": 20.0, "width": 200.0, "height": 100.0} if bounding_box_value is ... else bounding_box_value
        self.bounding_box_error = bounding_box_error
        self.bounding_box_calls = 0
        self.clicked = False
        self.click_calls: list[dict[str, object]] = []
        self.dblclick_calls: list[dict[str, object]] = []
        self.hover_calls: list[dict[str, object]] = []
        self.role_calls: list[tuple[str, dict[str, object]]] = []
        self.nth_calls: list[int] = []
        self.wait_calls: list[dict[str, object]] = []
        self.selection: dict[str, object] | None = None

    def get_by_role(self, role: str, **kwargs: object) -> "_ClickFakeLocator":
        self.role_calls.append((role, kwargs))
        return self.role_results.get(role, self)

    def count(self) -> int:
        return self.match_count

    def is_visible(self) -> bool:
        return self.visible

    def nth(self, index: int) -> "_ClickFakeLocator":
        self.nth_calls.append(index)
        if self.nth_results is not None:
            return self.nth_results[index]
        return self

    def wait_for(self, **kwargs: object) -> None:
        self.wait_calls.append(kwargs)

    def bounding_box(self) -> dict[str, float] | None:
        self.bounding_box_calls += 1
        if self.bounding_box_error is not None:
            raise self.bounding_box_error
        return self.bounding_box_value

    def click(self, **kwargs: object) -> None:
        self.clicked = True
        self.click_calls.append(kwargs)

    def dblclick(self, **kwargs: object) -> None:
        self.clicked = True
        self.dblclick_calls.append(kwargs)

    def hover(self, **kwargs: object) -> None:
        self.hover_calls.append(kwargs)

    def select_option(self, **kwargs: object) -> list[str]:
        self.selection = kwargs
        return list(kwargs.get("label", []))

    def evaluate(self, expression: str) -> bool:
        assert "multiple" in expression
        return self.multiple

    def inner_text(self, **kwargs: object) -> str:
        return self.text


class _ClickFakePage(_FakePage):
    def __init__(self, locator: _ClickFakeLocator, *, role_results: dict[str, _ClickFakeLocator] | None = None, body: _ClickFakeLocator | None = None) -> None:
        super().__init__()
        self.result = locator
        self.role_results = role_results or {}
        self.body = body or _ClickFakeLocator(inner_text="Page body")
        self.role_calls: list[tuple[str, dict[str, object]]] = []

    def get_by_role(self, role: str, **kwargs: object) -> _ClickFakeLocator:
        self.role_calls.append((role, kwargs))
        return self.role_results.get(role, self.result)

    def locator(self, selector: str) -> _ClickFakeLocator:
        assert selector == "body"
        return self.body


class _TextFallbackFakePage(_FakePage):
    def __init__(self) -> None:
        super().__init__(aria_snapshot="")
        self.url = "https://example.com"

    def title(self) -> str:
        return "Example Search"

    def locator(self, selector: str) -> _FakeLocator:
        assert selector == "body"
        return _FakeLocator()


class _LaunchFakeContext:
    def __init__(self, page: _FakePage) -> None:
        self.page = page
        self.closed = False

    def new_page(self) -> _FakePage:
        return self.page

    def close(self) -> None:
        self.closed = True


class _LaunchFakeBrowser:
    def __init__(self, page: _FakePage) -> None:
        self.context = _LaunchFakeContext(page)
        self.context_kwargs: dict[str, object] | None = None
        self.closed = False

    def new_context(self, **kwargs: object) -> _LaunchFakeContext:
        self.context_kwargs = kwargs
        return self.context

    def close(self) -> None:
        self.closed = True


class _LaunchFakeBrowserType:
    def __init__(self, browser: _LaunchFakeBrowser) -> None:
        self.browser = browser
        self.launch_kwargs: dict[str, object] | None = None

    def launch(self, **kwargs: object) -> _LaunchFakeBrowser:
        self.launch_kwargs = kwargs
        return self.browser


class _LaunchFakePlaywright:
    def __init__(self, browser_type: _LaunchFakeBrowserType) -> None:
        self.chromium = browser_type
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class _LaunchFakeSyncPlaywright:
    def __init__(self, playwright: _LaunchFakePlaywright) -> None:
        self.playwright = playwright

    def start(self) -> _LaunchFakePlaywright:
        return self.playwright


class _AttachFakeBrowser:
    def __init__(self, context: _LaunchFakeContext) -> None:
        self.contexts = [context]
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _AttachFakeBrowserType:
    def __init__(self, browser: _AttachFakeBrowser) -> None:
        self.browser = browser
        self.endpoint_url: str | None = None
        self.launch_called = False

    def launch(self, **kwargs: object) -> _AttachFakeBrowser:
        self.launch_called = True
        return self.browser

    def connect_over_cdp(self, endpoint_url: str) -> _AttachFakeBrowser:
        self.endpoint_url = endpoint_url
        return self.browser


def test_playwright_web_driver_runs_page_operations_on_one_worker_thread() -> None:
    driver = _ThreadedFakePlaywrightDriver()
    start = driver.start_browser(WebStartBrowserParams())
    external_thread_ids: set[int] = set()

    def navigate(url: str) -> dict[str, object]:
        external_thread_ids.add(threading.get_ident())
        return driver.navigate_to(WebNavigateToParams(url=url))

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                navigate,
                ["https://example.com/one", "https://example.com/two"],
            )
        )

    snapshot = driver.ui_snapshot(WebUiSnapshotParams())
    context = driver.context()
    driver.close()

    assert start == {"status": "passed", "output": {"already_started": False, "url": "about:blank"}}
    assert [result["status"] for result in results] == ["passed", "passed"]
    assert snapshot == {
        "url": "https://example.com/two",
        "snapshot_type": "aria",
        "snapshot": '- document "Example"',
        "coverage": {"status": "complete", "scope": "observed_aria_snapshot", "reason": "backend_observation_retained_without_clipping"},
        "truncated": False,
    }
    assert driver.fake_page.aria_kwargs == {"mode": "default"}
    assert context["current_url"] == "https://example.com/two"
    assert set(driver.fake_page.thread_ids) == {driver.create_thread_id}
    assert driver.create_thread_id not in external_thread_ids


def test_playwright_web_driver_ui_snapshot_falls_back_when_aria_snapshot_is_empty() -> None:
    driver = PlaywrightWebDriver(page=_TextFallbackFakePage())

    snapshot = driver.ui_snapshot(WebUiSnapshotParams())

    assert snapshot == {
        "url": "https://example.com",
        "snapshot_type": "text",
        "title": "Example Search",
        "text": "Search box\nResults",
        "coverage": {"status": "partial", "scope": "visible_body_text", "reason": "backend_aria_snapshot_empty"},
        "truncated": False,
    }


def test_playwright_web_driver_ui_snapshot_compacts_only_long_semantic_values() -> None:
    long_name = 'Account: [primary] "quoted" \\ path 雪 ' + "N" * 100
    long_text = "Text: [state] 雪 " + "T" * 100
    long_url = "https://example.com/" + "u" * 140
    source = f'- document "Example":\n  - heading {json.dumps(long_name, ensure_ascii=False)} [level=2]\n  - paragraph: {long_text}\n  - link "Docs":\n    - /url: {long_url}'
    driver = PlaywrightWebDriver(page=_FakePage(aria_snapshot=source))

    snapshot = driver.ui_snapshot(WebUiSnapshotParams())

    assert snapshot["snapshot_type"] == "aria"
    assert snapshot["truncated"] is True
    assert snapshot["coverage"] == {
        "status": "complete",
        "scope": "observed_aria_snapshot",
        "reason": "semantic_values_compacted_to_100_characters",
    }
    assert f"heading {json.dumps(long_name[:100] + '...', ensure_ascii=False)} [level=2]" in snapshot["snapshot"]
    assert f"paragraph: {long_text[:100]}..." in snapshot["snapshot"]
    assert f"/url: {long_url}" in snapshot["snapshot"]
    assert snapshot["snapshot"].splitlines()[1].startswith("  - heading")


def test_playwright_web_driver_ui_snapshot_falls_back_when_compaction_cannot_preserve_syntax() -> None:
    page = _TextFallbackFakePage()
    page._aria_snapshot = '- heading "' + "A" * 101
    driver = PlaywrightWebDriver(page=page)

    snapshot = driver.ui_snapshot(WebUiSnapshotParams())

    assert snapshot["snapshot_type"] == "text"
    assert snapshot["coverage"] == {
        "status": "partial",
        "scope": "visible_body_text",
        "reason": "aria_snapshot_normalization_failed",
    }
    assert "snapshot" not in snapshot
    assert "ref" not in json.dumps(snapshot)


def test_playwright_web_driver_launches_configured_chrome_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _FakePage()
    browser = _LaunchFakeBrowser(page)
    browser_type = _LaunchFakeBrowserType(browser)
    playwright = _LaunchFakePlaywright(browser_type)
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: _LaunchFakeSyncPlaywright(playwright)
    playwright_package = types.ModuleType("playwright")
    playwright_package.sync_api = sync_api
    monkeypatch.setitem(sys.modules, "playwright", playwright_package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)

    driver = PlaywrightWebDriver(channel="chrome", executable_path="C:/Chrome/chrome.exe", headless=False, viewport=(1024, 768))
    try:
        start = driver.start_browser(WebStartBrowserParams())
        context = driver.context()
    finally:
        driver.close()

    assert start == {"status": "passed", "output": {"already_started": False, "url": "about:blank"}}
    assert browser_type.launch_kwargs == {"headless": False, "channel": "chrome", "executable_path": str(Path("C:/Chrome/chrome.exe"))}
    assert browser.context_kwargs == {"viewport": {"width": 1024, "height": 768}}
    assert context["metadata"]["channel"] == "chrome"
    assert context["metadata"]["browser_executable_configured"] is True
    assert browser.context.closed is True
    assert browser.closed is True
    assert playwright.stopped is True


def test_playwright_web_driver_attaches_to_existing_browser_and_closes_only_owned_page(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _FakePage()
    context = _LaunchFakeContext(page)
    browser = _AttachFakeBrowser(context)
    browser_type = _AttachFakeBrowserType(browser)
    playwright = _LaunchFakePlaywright(browser_type)
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: _LaunchFakeSyncPlaywright(playwright)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)

    driver = PlaywrightWebDriver(
        channel="chrome",
        executable_path="C:/Chrome/chrome.exe",
        headless=False,
        viewport=(1024, 768),
        attach=True,
        attach_endpoint="http://127.0.0.1:9333",
    )
    first_start = driver.start_browser(WebStartBrowserParams())
    second_start = driver.start_browser(WebStartBrowserParams())
    driver_context = driver.context()
    first_close = driver.close_browser(WebCloseBrowserParams())
    second_close = driver.close_browser(WebCloseBrowserParams())
    driver.close()

    assert first_start == {"status": "passed", "output": {"already_started": False, "url": "about:blank"}}
    assert second_start == {"status": "passed", "output": {"already_started": True, "url": "about:blank"}}
    assert first_close == {"status": "passed", "output": {"already_closed": False}}
    assert second_close == {"status": "passed", "output": {"already_closed": True}}
    assert browser_type.endpoint_url == "http://127.0.0.1:9333"
    assert browser_type.launch_called is False
    assert driver_context["screen_size"] == (800, 600)
    assert driver_context["metadata"]["attach"] is True
    assert page.closed is True
    assert context.closed is False
    assert browser.closed is False
    assert playwright.stopped is True


def test_playwright_web_driver_attach_requires_existing_browser_context(monkeypatch: pytest.MonkeyPatch) -> None:
    context = _LaunchFakeContext(_FakePage())
    browser = _AttachFakeBrowser(context)
    browser.contexts = []
    browser_type = _AttachFakeBrowserType(browser)
    playwright = _LaunchFakePlaywright(browser_type)
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: _LaunchFakeSyncPlaywright(playwright)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    driver = PlaywrightWebDriver(attach=True)

    try:
        with pytest.raises(ConfigurationError, match="no browser context"):
            driver.start_browser(WebStartBrowserParams())
    finally:
        driver.close()

    assert browser.closed is False
    assert playwright.stopped is True


def test_playwright_web_driver_attach_close_failure_does_not_leave_page_started(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FlakyClosePage(_FakePage):
        def __init__(self) -> None:
            super().__init__()
            self.close_calls = 0

        def close(self) -> None:
            self.close_calls += 1
            raise OSError("page close failed")

    first_page = _FlakyClosePage()
    second_page = _FakePage()
    pages = iter((first_page, second_page))
    context = _LaunchFakeContext(first_page)
    context.new_page = lambda: next(pages)
    browser = _AttachFakeBrowser(context)
    browser_type = _AttachFakeBrowserType(browser)
    playwright = _LaunchFakePlaywright(browser_type)
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: _LaunchFakeSyncPlaywright(playwright)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    driver = PlaywrightWebDriver(attach=True)

    try:
        assert driver.start_browser(WebStartBrowserParams())["status"] == "passed"
        with pytest.raises(OSError, match="page close failed"):
            driver.close_browser(WebCloseBrowserParams())
        restarted = driver.start_browser(WebStartBrowserParams())
    finally:
        driver.close()

    assert restarted == {"status": "passed", "output": {"already_started": False, "url": "about:blank"}}
    assert first_page.close_calls == 1
    assert first_page.closed is False
    assert second_page.closed is True
    assert context.closed is False
    assert browser.closed is False


@pytest.mark.parametrize("failure_stage", ["launch", "context", "page"])
@pytest.mark.parametrize("cleanup_fails", [False, True])
@pytest.mark.parametrize("cancelled", [False, True])
def test_partial_browser_startup_releases_acquired_resources_on_owner_worker(monkeypatch, failure_stage, cleanup_fails, cancelled):
    import asyncio
    import threading
    from types import SimpleNamespace

    primary = asyncio.CancelledError("startup cancelled") if cancelled else RuntimeError("startup failed")
    acquired, disposed, workers = [], [], []
    attempts = {}

    def dispose(name):
        workers.append(threading.get_ident())
        attempts[name] = attempts.get(name, 0) + 1
        if cleanup_fails and attempts[name] == 1:
            raise OSError("secondary disposal failure")
        disposed.append(name)

    def new_page():
        workers.append(threading.get_ident())
        raise primary

    context = SimpleNamespace(new_page=new_page, close=lambda: dispose("context"))

    def new_context(**kwargs):
        workers.append(threading.get_ident())
        if failure_stage == "context":
            raise primary
        acquired.append("context")
        return context

    browser = SimpleNamespace(new_context=new_context, close=lambda: dispose("browser"))

    def launch(**kwargs):
        workers.append(threading.get_ident())
        if failure_stage == "launch":
            raise primary
        acquired.append("browser")
        return browser

    playwright = SimpleNamespace(chromium=SimpleNamespace(launch=launch), stop=lambda: dispose("playwright"))

    def start():
        workers.append(threading.get_ident())
        acquired.append("playwright")
        return playwright

    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: SimpleNamespace(start=start)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    driver = PlaywrightWebDriver(executable_path="C:/synthetic/chrome.exe")
    executor = None
    try:
        with pytest.raises(type(primary)) as failure:
            driver.start_browser(WebStartBrowserParams())
        assert failure.value is primary
        assert set(attempts) == set(acquired)
        if not cleanup_fails:
            assert disposed == list(reversed(acquired))
            assert driver._executor is None
        else:
            executor = driver._executor
            assert executor is not None
    finally:
        driver.close()
    assert disposed == list(reversed(acquired))
    assert driver._executor is None
    assert driver.page is driver._context is driver._browser is driver._playwright is None
    assert len(set(workers)) == 1
    assert workers[0] != threading.get_ident()
    if executor is not None:
        assert all(not thread.is_alive() for thread in executor._threads)
    driver.close()
    assert len(disposed) == len(acquired)


@pytest.mark.parametrize("retry_cleanup_fails", [False, True])
def test_repeated_start_preserves_pending_resources_before_replacement(monkeypatch, retry_cleanup_fails):
    import threading
    from types import SimpleNamespace

    startup_error = RuntimeError("first page creation failed")
    cleanup_error = OSError("first generation cleanup failed")
    acquired, disposed, workers = [], [], []
    resources = {}
    generation = 0
    cleanup_allowed = False

    def dispose(owner, kind):
        workers.append(threading.get_ident())
        if owner == 1 and not cleanup_allowed:
            raise cleanup_error
        disposed.append((owner, kind))

    def start():
        nonlocal generation
        workers.append(threading.get_ident())
        generation += 1
        owner = generation
        if owner > 1:
            assert set(disposed) == {(1, "context"), (1, "browser"), (1, "playwright")}

        def new_page():
            if owner == 1:
                raise startup_error
            return _FakePage()

        context = SimpleNamespace(new_page=new_page, close=lambda: dispose(owner, "context"))
        browser = SimpleNamespace(new_context=lambda **kwargs: context, close=lambda: dispose(owner, "browser"))
        playwright = SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kwargs: browser), stop=lambda: dispose(owner, "playwright"))
        resources[owner] = (context, browser, playwright)
        acquired.append(owner)
        return playwright

    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: SimpleNamespace(start=start)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    driver = PlaywrightWebDriver(executable_path="C:/synthetic/chrome.exe")
    executor = None
    try:
        with pytest.raises(RuntimeError, match="first page creation failed") as failure:
            driver.start_browser(WebStartBrowserParams())
        assert failure.value is startup_error
        executor = driver._executor
        assert executor is not None
        assert (driver._context, driver._browser, driver._playwright) == resources[1]
        cleanup_allowed = not retry_cleanup_fails
        if retry_cleanup_fails:
            with pytest.raises(OSError, match="first generation cleanup failed") as failure:
                driver.start_browser(WebStartBrowserParams())
            assert failure.value is cleanup_error
            assert acquired == [1]
            assert (driver._context, driver._browser, driver._playwright) == resources[1]
            assert driver._executor is executor
            cleanup_allowed = True
        assert driver.start_browser(WebStartBrowserParams())["status"] == "passed"
        assert acquired == [1, 2]
        assert driver._executor is executor
    finally:
        cleanup_allowed = True
        driver.close()
    assert disposed == [(owner, kind) for owner in (1, 2) for kind in ("context", "browser", "playwright")]
    assert len(set(workers)) == 1
    assert workers[0] != threading.get_ident()
    assert driver._executor is None
    assert all(not thread.is_alive() for thread in executor._threads)
    driver.close()
    assert len(disposed) == 6


def test_playwright_web_driver_rejects_unsupported_channel() -> None:
    with pytest.raises(ConfigurationError, match="Unsupported Playwright browser channel"):
        PlaywrightWebDriver(channel="firefox", page=_FakePage())


@pytest.mark.parametrize(
    "channel",
    ["chromium", "chrome", "chrome-beta", "chrome-dev", "chrome-canary", "msedge", "msedge-beta", "msedge-dev", "msedge-canary"],
)
def test_playwright_web_driver_accepts_all_supported_channels(channel: str) -> None:
    driver = PlaywrightWebDriver(channel=channel, page=_FakePage())
    try:
        assert driver.context()["metadata"]["channel"] == channel
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("url", "base_url", "expected"),
    [
        ("http://example.test/path", None, "http://example.test/path"),
        ("https://example.test/path", None, "https://example.test/path"),
        (
            "data:text/html,%3Ch1%3EFSQ%20Web%20Strict%20Replay%3C%2Fh1%3E",
            None,
            "data:text/html,%3Ch1%3EFSQ%20Web%20Strict%20Replay%3C%2Fh1%3E",
        ),
        ("settings/profile", "https://example.test/app", "https://example.test/app/settings/profile"),
    ],
)
def test_navigate_to_accepts_supported_absolute_and_relative_urls(url: str, base_url: str | None, expected: str) -> None:
    page = _FakePage()
    driver = PlaywrightWebDriver(page=page, base_url=base_url)

    try:
        result = driver.navigate_to(WebNavigateToParams(url=url))
    finally:
        driver.close()

    assert result == {"status": "passed", "output": {"url": expected, "status": 200}}
    assert page.url == expected


@pytest.mark.parametrize(
    "url",
    [
        "data:application/json,%7B%7D",
        "file:///tmp/page.html",
        "ftp://example.test/page.html",
        "javascript:alert(1)",
    ],
)
def test_navigate_to_rejects_unsupported_absolute_schemes_instead_of_joining_to_base_url(url: str) -> None:
    page = _FakePage()
    driver = PlaywrightWebDriver(page=page, base_url="https://example.test/app")

    try:
        with pytest.raises(ConfigurationError, match=r"absolute URL or configured harness\.web\.base_url"):
            driver.navigate_to(WebNavigateToParams(url=url))
    finally:
        driver.close()

    assert page.url == "about:blank"


def test_click_on_uses_case_sensitive_snapshot_name_matching() -> None:
    locator = _ClickFakeLocator()
    page = _ClickFakePage(locator)
    driver = PlaywrightWebDriver(page=page)

    result = driver.click_on(WebClickOnParams(locator={"role": "link", "name": "GitHub - microsoft/FSQ: FSQ is an evidence-first agent ..."}))

    assert result["status"] == "passed"
    role, kwargs = page.role_calls[0]
    assert role == "link"
    assert kwargs["name"].match("GitHub - microsoft/FSQ: FSQ is an evidence-first agent harness")
    assert not kwargs["name"].match("github - microsoft/FSQ: FSQ is an evidence-first agent harness")
    assert locator.clicked is True


def test_click_on_uses_exact_complete_accessible_name() -> None:
    locator = _ClickFakeLocator()
    page = _ClickFakePage(locator)
    driver = PlaywrightWebDriver(page=page)

    result = driver.click_on(WebClickOnParams(locator={"role": "link", "name": "microsoft/FSQ"}))

    assert result["status"] == "passed"
    assert page.role_calls == [("link", {"name": "microsoft/FSQ", "exact": True})]


def test_click_on_resolves_unique_parent_before_final_index() -> None:
    first = _ClickFakeLocator()
    second = _ClickFakeLocator()
    targets = _ClickFakeLocator(count=2, nth_results=[first, second])
    scope = _ClickFakeLocator(role_results={"button": targets})
    page = _ClickFakePage(targets, role_results={"row": scope})
    driver = PlaywrightWebDriver(page=page)

    result = driver.click_on(WebClickOnParams(locator={"role": "button", "name": "Edit", "within": {"role": "row", "name": "Alice"}, "index": 1}))

    assert result["status"] == "passed"
    assert page.role_calls == [("row", {"name": "Alice", "exact": True})]
    assert scope.role_calls == [("button", {"name": "Edit", "exact": True})]
    assert targets.nth_calls == [1]
    assert second.clicked is True


def test_click_on_reports_ambiguous_parent_scope() -> None:
    scope = _ClickFakeLocator(count=2)
    driver = PlaywrightWebDriver(page=_ClickFakePage(_ClickFakeLocator(), role_results={"row": scope}))

    result = driver.click_on(WebClickOnParams(locator={"role": "button", "within": {"role": "row"}}))

    assert result["failure_category"] == "target_ambiguous"
    assert result["metadata"]["scope_match_count"] == 2


def test_click_on_reports_ambiguous_target() -> None:
    driver = PlaywrightWebDriver(page=_ClickFakePage(_ClickFakeLocator(count=2)))

    result = driver.click_on(WebClickOnParams(locator={"role": "link"}))

    assert result["failure_category"] == "target_ambiguous"
    assert result["metadata"]["match_count"] == 2


def test_click_on_reports_out_of_range_final_index() -> None:
    driver = PlaywrightWebDriver(page=_ClickFakePage(_ClickFakeLocator(count=1)))

    result = driver.click_on(WebClickOnParams(locator={"role": "link", "index": 1}))

    assert result["failure_category"] == "target_not_found"
    assert result["metadata"]["match_count"] == 1


@pytest.mark.parametrize(
    "box, anchor, expected",
    [
        ({"x": 10.0, "y": 20.0, "width": 200.0, "height": 100.0}, {"x": 0.25, "y": 0.75}, {"x": 50.0, "y": 75.0}),
        ({"x": 10.0, "y": 20.0, "width": 200.0, "height": 100.0}, {"x": 0.0, "y": 0.0}, {"x": 0.0, "y": 0.0}),
        ({"x": 10.0, "y": 20.0, "width": 200.0, "height": 100.0}, {"x": 1.0, "y": 1.0}, {"x": 199.999, "y": 99.999}),
        ({"x": 0.0, "y": 0.0, "width": 0.0005, "height": 0.0005}, {"x": 1.0, "y": 1.0}, {"x": 0.0, "y": 0.0}),
    ],
)
def test_click_on_and_hover_on_with_anchor_compute_clamped_position(
    box: dict[str, float],
    anchor: dict[str, float],
    expected: dict[str, float],
) -> None:
    click_locator = _ClickFakeLocator(bounding_box_value=box)
    click_driver = PlaywrightWebDriver(page=_ClickFakePage(click_locator))
    click_result = click_driver.click_on(WebClickOnParams(locator={"role": "region", "name": "Canvas"}, anchor=anchor, button="right"))
    assert click_result["status"] == "passed"
    assert click_locator.bounding_box_calls == 1
    assert len(click_locator.click_calls) == 1
    assert click_locator.click_calls[0]["button"] == "right"
    assert click_locator.click_calls[0]["position"]["x"] == pytest.approx(expected["x"])
    assert click_locator.click_calls[0]["position"]["y"] == pytest.approx(expected["y"])

    dbl_locator = _ClickFakeLocator(bounding_box_value=box)
    dbl_driver = PlaywrightWebDriver(page=_ClickFakePage(dbl_locator))
    dbl_result = dbl_driver.click_on(WebClickOnParams(locator={"role": "region", "name": "Canvas"}, anchor=anchor, double=True))
    assert dbl_result["status"] == "passed"
    assert dbl_locator.bounding_box_calls == 1
    assert len(dbl_locator.dblclick_calls) == 1
    assert dbl_locator.dblclick_calls[0]["position"]["x"] == pytest.approx(expected["x"])
    assert dbl_locator.dblclick_calls[0]["position"]["y"] == pytest.approx(expected["y"])

    hover_locator = _ClickFakeLocator(bounding_box_value=box)
    hover_driver = PlaywrightWebDriver(page=_ClickFakePage(hover_locator))
    hover_result = hover_driver.hover_on(WebHoverOnParams(locator={"role": "region", "name": "Canvas"}, anchor=anchor))
    assert hover_result["status"] == "passed"
    assert hover_locator.bounding_box_calls == 1
    assert len(hover_locator.hover_calls) == 1
    assert hover_locator.hover_calls[0]["position"]["x"] == pytest.approx(expected["x"])
    assert hover_locator.hover_calls[0]["position"]["y"] == pytest.approx(expected["y"])


@pytest.mark.parametrize(
    "box, box_error",
    [
        (None, None),
        ({"x": 0.0, "y": 0.0, "width": 0.0, "height": 100.0}, None),
        ({"x": 0.0, "y": 0.0, "width": 100.0, "height": 0.0}, None),
        ({"x": 0.0, "y": 0.0, "width": -5.0, "height": 100.0}, None),
        (None, RuntimeError("detached while reading box")),
    ],
)
def test_anchored_web_click_and_hover_fail_closed_on_missing_or_non_positive_bounding_box(
    box: dict[str, float] | None,
    box_error: Exception | None,
) -> None:
    click_locator = _ClickFakeLocator(bounding_box_value=box, bounding_box_error=box_error)
    click_driver = PlaywrightWebDriver(page=_ClickFakePage(click_locator))
    click_result = click_driver.click_on(WebClickOnParams(locator={"role": "region", "name": "Canvas"}, anchor={"x": 0.5, "y": 0.5}))
    assert click_result["status"] == "failed"
    assert click_result["failure_category"] == "target_resolution_error"
    assert click_locator.click_calls == []
    assert click_locator.dblclick_calls == []

    hover_locator = _ClickFakeLocator(bounding_box_value=box, bounding_box_error=box_error)
    hover_driver = PlaywrightWebDriver(page=_ClickFakePage(hover_locator))
    hover_result = hover_driver.hover_on(WebHoverOnParams(locator={"role": "region", "name": "Canvas"}, anchor={"x": 0.5, "y": 0.5}))
    assert hover_result["status"] == "failed"
    assert hover_result["failure_category"] == "target_resolution_error"
    assert hover_locator.hover_calls == []


def test_web_click_and_hover_without_anchor_skip_bounding_box_and_position() -> None:
    locator = _ClickFakeLocator(bounding_box_error=AssertionError("bounding_box must not be called when anchor is None"))
    driver = PlaywrightWebDriver(page=_ClickFakePage(locator))

    click_result = driver.click_on(WebClickOnParams(locator={"role": "button", "name": "Save"}))
    hover_result = driver.hover_on(WebHoverOnParams(locator={"role": "button", "name": "Save"}))

    assert click_result["status"] == "passed"
    assert hover_result["status"] == "passed"
    assert locator.bounding_box_calls == 0
    assert locator.click_calls == [{}]
    assert locator.hover_calls == [{}]


def test_assert_not_visible_passes_without_visible_target_and_fails_for_any_visible_match() -> None:
    absent_driver = PlaywrightWebDriver(page=_ClickFakePage(_ClickFakeLocator(count=0)))
    visible_driver = PlaywrightWebDriver(
        page=_ClickFakePage(
            _ClickFakeLocator(
                count=2,
                nth_results=[_ClickFakeLocator(visible=False), _ClickFakeLocator(visible=True)],
            )
        )
    )

    absent = absent_driver.assert_not_visible(WebAssertNotVisibleParams(locator={"role": "dialog"}))
    visible = visible_driver.assert_not_visible(WebAssertNotVisibleParams(locator={"role": "dialog"}))

    assert absent["status"] == "passed"
    assert visible["failure_category"] == "assertion_error"
    assert visible["metadata"]["visible_match_count"] == 1


def test_wait_for_hidden_treats_absence_as_satisfied() -> None:
    driver = PlaywrightWebDriver(page=_ClickFakePage(_ClickFakeLocator(count=0)))

    result = driver.wait_for(WebWaitForParams(locator={"role": "status"}, state="hidden", timeout_ms=50))

    assert result == {"status": "passed", "output": {"state": "hidden"}}


def test_select_option_uses_exact_authored_labels_and_requires_multiple_target() -> None:
    single = _ClickFakeLocator(multiple=False)
    multiple = _ClickFakeLocator(multiple=True)
    single_driver = PlaywrightWebDriver(page=_ClickFakePage(single))
    multiple_driver = PlaywrightWebDriver(page=_ClickFakePage(multiple))

    one = single_driver.select_option(WebSelectOptionParams(locator={"role": "combobox"}, labels=["Newest"]))
    invalid_many = single_driver.select_option(WebSelectOptionParams(locator={"role": "combobox"}, labels=["Newest", "Oldest"]))
    many = multiple_driver.select_option(WebSelectOptionParams(locator={"role": "combobox"}, labels=["Newest", "Oldest"]))

    assert one["status"] == "passed"
    assert single.selection == {"label": ["Newest"]}
    assert invalid_many["failure_category"] == "action_error"
    assert many["status"] == "passed"
    assert multiple.selection == {"label": ["Newest", "Oldest"]}


def test_assert_text_uses_target_or_page_body_without_normalization() -> None:
    target = _ClickFakeLocator(inner_text="Target\r\nText")
    body = _ClickFakeLocator(inner_text="Page body literal")
    driver = PlaywrightWebDriver(page=_ClickFakePage(target, body=body))

    target_result = driver.assert_text(WebAssertTextParams(locator={"role": "main"}, text={"equals": "Target\r\nText"}))
    body_result = driver.assert_text(WebAssertTextParams(text={"contains": "body literal"}))

    assert target_result["status"] == "passed"
    assert body_result["status"] == "passed"


def test_playwright_web_driver_does_not_launch_until_start_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: pytest.fail("Playwright must not be imported or started during construction")
    playwright_package = types.ModuleType("playwright")
    playwright_package.sync_api = sync_api
    monkeypatch.setitem(sys.modules, "playwright", playwright_package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)

    driver = PlaywrightWebDriver(channel="chrome", executable_path="C:/Chrome/chrome.exe")

    try:
        context = driver.context()
        result = driver.navigate_to(WebNavigateToParams(url="https://example.com"))
    finally:
        driver.close()

    assert context["current_url"] is None
    assert context["metadata"]["browser_started"] is False
    assert result["status"] == "failed"
    assert result["failure_category"] == "context_error"
    assert result["error_message"] == "Browser is not started. Call startBrowser before Web page actions."


def test_playwright_web_driver_start_and_close_browser_are_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _FakePage()
    browser = _LaunchFakeBrowser(page)
    browser_type = _LaunchFakeBrowserType(browser)
    playwright = _LaunchFakePlaywright(browser_type)
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: _LaunchFakeSyncPlaywright(playwright)
    playwright_package = types.ModuleType("playwright")
    playwright_package.sync_api = sync_api
    monkeypatch.setitem(sys.modules, "playwright", playwright_package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)

    driver = PlaywrightWebDriver(channel="chrome", executable_path="C:/Chrome/chrome.exe")
    first_start = driver.start_browser(WebStartBrowserParams())
    second_start = driver.start_browser(WebStartBrowserParams())
    first_close = driver.close_browser(WebCloseBrowserParams())
    second_close = driver.close_browser(WebCloseBrowserParams())
    driver.close()

    assert first_start == {"status": "passed", "output": {"already_started": False, "url": "about:blank"}}
    assert second_start == {"status": "passed", "output": {"already_started": True, "url": "about:blank"}}
    assert first_close == {"status": "passed", "output": {"already_closed": False}}
    assert second_close == {"status": "passed", "output": {"already_closed": True}}
    assert browser.context.closed is True
    assert browser.closed is True
    assert playwright.stopped is True
