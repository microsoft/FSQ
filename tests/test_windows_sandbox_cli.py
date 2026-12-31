# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from hashlib import sha256
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

import pytest
import yaml
from click.testing import CliRunner

from fsq_agent.adapters.cli import main
from fsq_agent.adapters.cli._windows_sandbox import (
    SandboxCommandSpec,
    SandboxExecutionOutcome,
    SandboxRecoveredCandidate,
    _build_guest_cli_args,
    _rebase_guest_paths,
    _render_guest_project_config,
    execute_in_windows_sandbox,
)
from fsq_agent.application import ApplicationError
from fsq_agent.config import load_project_config, load_user_provider_config, save_openai_provider

if TYPE_CHECKING:
    from collections.abc import Sequence


@pytest.mark.parametrize(
    ("command_args", "expected_operation"),
    [
        (["case", "create", "--platform", "web", "--goal", "Verify heading", "--sandbox", "wsb"], "case.create"),
        (["case", "create", "--platform", "ios", "--goal", "Verify heading", "--sandbox", "wsb"], "case.create"),
        (["case", "test", "sample.fsq.yaml", "--platform", "android", "--sandbox", "wsb"], "case.test"),
        (["quick-test", "run", "--platform", "macos", "--goal", "Verify Calculator", "--sandbox", "wsb"], "quick-test.run"),
        (["quick-test", "run", "--platform", "web", "--target-id", "chrome", "--goal", "Verify heading", "--sandbox", "wsb"], "quick-test.run"),
        (["quick-test", "context", "--platform", "web", "--sandbox", "wsb"], "quick-test.context"),
        (["quick-test", "context", "--platform", "android", "--sandbox", "wsb"], "quick-test.context"),
        (["quick-test", "context", "--platform", "macos", "--sandbox", "wsb"], "quick-test.context"),
        (["quick-test", "context", "--platform", "ios", "--sandbox", "wsb"], "quick-test.context"),
    ],
)
def test_sandbox_flag_rejects_non_windows_platforms_with_exit_2(monkeypatch: pytest.MonkeyPatch, command_args: list[str], expected_operation: str) -> None:
    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", lambda *a, **k: pytest.fail("Non-windows sandbox must fail static validation"))
    result = CliRunner().invoke(main, ["--output", "json", "--non-interactive", *command_args])
    assert result.exit_code == 2, result.output
    record = json.loads(result.output)
    assert record["type"] == "error"
    assert record["operation"] == expected_operation
    assert record["error"]["category"] == "request_validation"
    assert "--platform windows" in record["error"]["message"]


@pytest.mark.parametrize(
    ("command_args", "expected_operation"),
    [
        (["doctor", "--sandbox"], "doctor"),
        (["doctor", "--sandbox", "hyperv"], "doctor"),
        (["quick-test", "context", "--platform", "windows", "--sandbox"], "quick-test.context"),
        (["quick-test", "context", "--platform", "windows", "--sandbox", "tart"], "quick-test.context"),
        (["quick-test", "run", "--platform", "windows", "--goal", "Open Notepad", "--sandbox"], "quick-test.run"),
        (["quick-test", "run", "--platform", "windows", "--goal", "Open Notepad", "--sandbox", "utm"], "quick-test.run"),
        (["case", "create", "--platform", "windows", "--goal", "Open Notepad", "--sandbox"], "case.create"),
        (["case", "create", "--platform", "windows", "--goal", "Open Notepad", "--sandbox", "unknown"], "case.create"),
        (["case", "test", "sample.fsq.yaml", "--platform", "windows", "--sandbox"], "case.test"),
        (["case", "test", "sample.fsq.yaml", "--platform", "windows", "--sandbox", "unknown"], "case.test"),
    ],
)
def test_sandbox_option_rejects_missing_or_unknown_backend_with_exit_2(monkeypatch: pytest.MonkeyPatch, command_args: list[str], expected_operation: str) -> None:
    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", lambda *a, **k: pytest.fail("Invalid --sandbox backend must fail static validation"))
    result = CliRunner().invoke(main, ["--output", "json", "--non-interactive", *command_args])
    assert result.exit_code == 2, result.output
    record = json.loads(result.output)
    assert record["type"] == "error"
    assert record["operation"] == expected_operation
    assert record["error"]["category"] == "request_validation"


def test_sandbox_flag_rejects_target_id_and_device_on_windows_case_commands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", lambda *a, **k: pytest.fail("Should reject invalid target options before sandbox start"))
    case = tmp_path / "a.fsq.yaml"
    case.write_text("schemaVersion: fsq.ai-test/v1\nname: Fixture\nplatform: windows\n---\n- waitMs:\n    duration_ms: 10\n", encoding="utf-8")
    for subcmd in (
        ["case", "create", "--platform", "windows", "--goal", "Test", "--target-id", "sim-1", "--sandbox", "wsb"],
        ["case", "test", str(case), "--platform", "windows", "--device", "sim-1", "--sandbox", "wsb"],
    ):
        result = CliRunner().invoke(main, ["--output", "json", *subcmd])
        assert result.exit_code == 2
        record = json.loads(result.output)
        assert record["type"] == "error"
        assert record["operation"] in {"case.create", "case.test"}


def test_cli_delegates_windows_commands_to_sandbox_and_emits_single_terminal_record(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    case = tmp_path / "notepad-smoke.fsq.yaml"
    case.write_text("schemaVersion: fsq.ai-test/v1\nname: Fixture\nplatform: windows\n---\n- waitMs:\n    duration_ms: 10\n", encoding="utf-8")
    seen_specs: list[SandboxCommandSpec] = []

    def fake_execute(spec: SandboxCommandSpec, *, event_callback=None, timeout_seconds: float = 1800.0) -> SandboxExecutionOutcome:
        seen_specs.append(spec)
        if event_callback is not None:
            event_callback({"phase": "running", "message": "Executing inside Sandbox"})
        report_path = str(tmp_path / ".fsq" / "runs" / "windows" / "run-1" / "report.html")
        if spec.kind == "case_test":
            payload = {
                "type": "result",
                "status": "success",
                "result": {
                    "status": "success",
                    "suite_id": "suite-1",
                    "total": 1,
                    "passed": 1,
                    "cases": [{"status": "success", "case_path": str(case), "report_path": report_path}],
                    "warnings": [],
                },
            }
        else:
            payload = {
                "type": "result",
                "status": "success",
                "result": {
                    "status": "success",
                    "run_id": "run-1",
                    "report_path": report_path,
                    "warnings": [],
                },
            }
        return SandboxExecutionOutcome(exit_code=0, terminal_record=payload, stderr_text="")

    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", fake_execute)

    qt_res = CliRunner().invoke(
        main,
        ["--output", "jsonl", "--non-interactive", "quick-test", "run", "--platform", "windows", "--goal", "Open Notepad", "--sandbox", "WSB"],
    )
    assert qt_res.exit_code == 0, qt_res.output
    qt_records = [json.loads(line) for line in qt_res.output.splitlines()]
    assert [r["type"] for r in qt_records] == ["event", "result"]
    assert {r["operation"] for r in qt_records} == {"quick-test.run"}
    assert seen_specs[-1].kind == "quick_test_run"
    assert seen_specs[-1].goal == "Open Notepad"

    cc_res = CliRunner().invoke(
        main,
        ["--output", "jsonl", "case", "create", "--platform", "windows", "--goal", "Verify Notepad", "--save", "smoke/notepad", "--sandbox", "wsb"],
    )
    assert cc_res.exit_code == 0, cc_res.output
    cc_records = [json.loads(line) for line in cc_res.output.splitlines()]
    assert [r["type"] for r in cc_records] == ["event", "result"]
    assert {r["operation"] for r in cc_records} == {"case.create"}
    assert seen_specs[-1].kind == "case_create"
    assert seen_specs[-1].save_case == "smoke/notepad"

    ct_res = CliRunner().invoke(
        main,
        ["--output", "human", "case", "test", str(case), "--platform", "windows", "--suggest", "--sandbox", "wsb"],
    )
    assert ct_res.exit_code == 0, ct_res.output
    assert "Case suite: success (1/1 passed)" in ct_res.output
    assert seen_specs[-1].kind == "case_test"
    assert seen_specs[-1].suggest is True


def test_rebase_guest_paths_rewrites_windows_paths_to_host_paths(tmp_path: Path) -> None:
    host_ws = tmp_path / "my-workspace"
    payload = {
        "type": "result",
        "result": {
            "root_path": r"C:\fsq_workspace",
            "report_path": r"C:\fsq_workspace\.fsq\runs\windows\20261125\report.html",
            "slash_path": "C:/fsq_workspace/cases/windows/notepad.fsq.yaml",
            "untouched": r"C:\Windows\System32\notepad.exe",
        },
    }
    rebased = _rebase_guest_paths(payload, guest_mount_root=r"C:\fsq_workspace", host_mount_root=host_ws)
    assert isinstance(rebased, dict)
    res = rebased["result"]
    assert res["root_path"] == str(host_ws)
    assert res["report_path"] == str(host_ws / ".fsq/runs/windows/20261125/report.html")
    assert res["slash_path"] == str(host_ws).replace("\\", "/") + "/cases/windows/notepad.fsq.yaml"
    assert res["untouched"] == r"C:\Windows\System32\notepad.exe"


def test_execute_in_windows_sandbox_rejects_non_win32_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.sys.platform", "darwin")
    with pytest.raises(ApplicationError) as exc_info:
        execute_in_windows_sandbox(
            SandboxCommandSpec(
                kind="quick_test_run",
                current_directory=tmp_path,
                output_format="json",
                non_interactive=True,
                goal="Open Notepad",
            )
        )
    assert exc_info.value.category.value == "unavailable"


def _create_fake_python_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    fake_windir = tmp_path / "EmptyWindows"
    (fake_windir / "System32").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SYSTEMROOT", str(fake_windir))
    monkeypatch.setenv("WINDIR", str(fake_windir))

    fake_py_base = tmp_path / "pybase"
    fake_py_base.mkdir(exist_ok=True)
    (fake_py_base / "python.exe").write_text("stub", encoding="utf-8")
    for dll_name in ("mfc140u.dll", "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        (fake_py_base / dll_name).write_bytes(b"stub-dll")
    fake_site = tmp_path / "site-packages"
    fake_site.mkdir(exist_ok=True)
    return fake_py_base, fake_site


def test_guest_provider_snapshot_excludes_historical_workspace_registry(tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _prepare_guest_user_config_snapshot

    user_root = tmp_path / "user"
    save_openai_provider(api_key="sk-test-key", model="gpt-4.1", user_config_root=user_root)
    config = user_root / "config.yaml"
    document = yaml.safe_load(config.read_bytes())
    document["workspaces"] = [{"name": "old", "root_path": str(tmp_path / "project")}]
    config.write_text(yaml.safe_dump(document), encoding="utf-8")
    snapshot = tmp_path / "snapshot"

    _prepare_guest_user_config_snapshot(host_user_root=user_root, snapshot_dir=snapshot)

    assert load_user_provider_config(snapshot).provider.model == "gpt-4.1"
    assert "workspaces" not in yaml.safe_load((snapshot / "config.yaml").read_bytes())
    assert "workspaces" not in yaml.safe_load(config.read_bytes())


def test_ensure_no_running_sandboxes_rejects_non_json_and_active_instances(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _ensure_no_running_sandboxes

    fake_wsb = tmp_path / "wsb.exe"
    fake_wsb.write_text("stub", encoding="utf-8")

    monkeypatch.setattr(
        "fsq_agent.adapters.cli._windows_sandbox._run_wsb_command",
        lambda *a, **k: subprocess.CompletedProcess(a[1], 0, stdout="not-json-output", stderr=""),
    )
    with pytest.raises(ApplicationError) as bad_json_exc:
        _ensure_no_running_sandboxes(fake_wsb)
    assert bad_json_exc.value.category.value == "unavailable"
    assert bad_json_exc.value.details.get("stage") == "list"

    monkeypatch.setattr(
        "fsq_agent.adapters.cli._windows_sandbox._run_wsb_command",
        lambda *a, **k: subprocess.CompletedProcess(a[1], 0, stdout='{"WindowsSandboxEnvironments": [{"Id": "abc"}]}', stderr=""),
    )
    with pytest.raises(ApplicationError) as running_exc:
        _ensure_no_running_sandboxes(fake_wsb)
    assert running_exc.value.category.value == "unavailable"
    assert running_exc.value.details.get("running_count") == 1


def test_prepare_guest_user_config_snapshot_preserves_malformed_host_config(tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _prepare_guest_user_config_snapshot

    host_user_root = tmp_path / "host_fsq"
    host_user_root.mkdir()
    bad_yaml = "provider: [unclosed\n"
    (host_user_root / "config.yaml").write_text(bad_yaml, encoding="utf-8")

    snapshot_dir = tmp_path / "snap"
    with pytest.raises(ApplicationError) as exc_info:
        _prepare_guest_user_config_snapshot(
            host_user_root=host_user_root,
            snapshot_dir=snapshot_dir,
        )
    assert exc_info.value.code.value == "configuration.invalid"
    assert exc_info.value.category.value == "configuration"


@pytest.mark.parametrize("provider", ["azure_openai", "github_copilot"])
def test_guest_provider_snapshot_degrades_when_optional_credentials_are_malformed(tmp_path: Path, provider: str) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _prepare_guest_user_config_snapshot

    user_root = tmp_path / "user"
    auth = user_root / "auth"
    auth.mkdir(parents=True)
    metadata = {"type": provider, "model": "gpt-5"}
    if provider == "azure_openai":
        metadata["base_url"] = "https://example.openai.azure.com/openai/v1/"
        names = ["azure-openai.json"]
    else:
        names = ["github-copilot-token.json", "github-copilot-provider-token.json"]
    config = user_root / "config.yaml"
    config.write_text(yaml.safe_dump({"version": 3, "provider": metadata}), encoding="utf-8")
    original_config = config.read_bytes()
    for name in names:
        (auth / name).write_bytes(b"{}")
    snapshot = tmp_path / "snapshot"

    _prepare_guest_user_config_snapshot(host_user_root=user_root, snapshot_dir=snapshot)

    assert load_user_provider_config(snapshot).provider is None
    assert config.read_bytes() == original_config
    assert all((auth / name).read_bytes() == b"{}" for name in names)


@pytest.mark.parametrize("source_changed", [False, True])
def test_external_case_stages_only_the_selected_bytes_before_launch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source_changed: bool) -> None:
    user_root = tmp_path / "host_user_fsq"
    save_openai_provider(api_key="sk-real-secret-test-key", model="gpt-4.1", user_config_root=user_root)

    external_dir = tmp_path / "external_dir"
    external_dir.mkdir()
    external_case = external_dir / "ext.fsq.yaml"
    external_case.write_text("name: ext\nplatform: windows\nsteps: []\n", encoding="utf-8")
    selected_bytes = external_case.read_bytes()
    changed_bytes = selected_bytes.replace(b"name: ext", b"name: another-case")
    if source_changed:
        original_read = Path.read_bytes

        def mutate_at_staging_read(path):
            if path == external_case:
                path.write_bytes(changed_bytes)
            return original_read(path)

        monkeypatch.setattr(Path, "read_bytes", mutate_at_staging_read)
    unrelated_secret = external_dir / "secret.txt"
    unrelated_secret.write_text("do-not-mount-parent", encoding="utf-8")

    fake_wsb = tmp_path / "wsb.exe"
    fake_wsb.write_text("stub", encoding="utf-8")
    fake_py_base, fake_site = _create_fake_python_env(tmp_path, monkeypatch)
    wsb_calls: list[list[str]] = []
    shared_host_paths: list[str] = []

    def fake_run_wsb(wsb_executable: Path, args: Sequence[str], *, timeout: float = 60.0, check: bool = True) -> subprocess.CompletedProcess[str]:
        wsb_calls.append(list(args))
        if args[0] == "list":
            return subprocess.CompletedProcess(args, 0, stdout='{"WindowsSandboxEnvironments": []}', stderr="")
        if args[0] == "start":
            assert not source_changed, "The guest must not launch after a selected Case edit"
            return subprocess.CompletedProcess(args, 0, stdout='{"Id": "sandbox-ext-1"}', stderr="")
        if args[0] == "share":
            shared_host_paths.append(args[args.index("-f") + 1])
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    class DummyProc:
        def __init__(self) -> None:
            self.waited = False

        def poll(self) -> int | None:
            return 0

        def terminate(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            self.waited = True
            return 0

    def fake_popen(args: Sequence[str], **kwargs):
        if "exec" in args and "ExistingLogin" in args:
            share_call = next(c for c in wsb_calls if c[0] == "share" and c[c.index("-s") + 1] == r"C:\fsq_sandbox")
            staging = Path(share_call[share_call.index("-f") + 1])
            assert (staging / "case_src" / "000" / "ext.fsq.yaml").read_bytes() == selected_bytes
            assert not list((staging / "case_src").rglob("secret.txt"))
            (staging / "guest_stdout.jsonl").write_text(
                json.dumps(
                    {
                        "type": "result",
                        "status": "success",
                        "result": {
                            "status": "success",
                            "case_path": r"C:\fsq_sandbox\case_src\000\ext.fsq.yaml",
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (staging / "exit_code.txt").write_text("0", encoding="utf-8")
            (staging / "done.marker").write_text("done\n", encoding="utf-8")
        return DummyProc()

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.sys.platform", "win32")
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._resolve_wsb_executable", lambda: fake_wsb)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.slot_lock", nullcontext)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._discover_python_mounts", lambda: (fake_py_base, fake_site, None))
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._run_wsb_command", fake_run_wsb)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._find_sandbox_client_hwnd", lambda: 123)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._send_window_to_bottom_restore_foreground", lambda hwnd, fg: None)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.subprocess.Popen", fake_popen)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._stop_sandbox_instance", lambda wsb, sid: None)

    spec = SandboxCommandSpec(
        kind="quick_test_replay",
        current_directory=tmp_path,
        output_format="json",
        non_interactive=True,
        case_path=external_case,
        user_config_root=user_root,
        expected_case_digests={external_case: sha256(selected_bytes).hexdigest()},
    )
    from fsq_agent.adapters.cli import _windows_sandbox as runner
    from fsq_agent.adapters.control_plane._evidence import EvidenceProjection, read_screenshot
    from fsq_agent.adapters.control_plane._state import ControlPlaneState
    from fsq_agent.models import RunEvent

    state = ControlPlaneState()
    request_id = state.reserve(platform="windows", target_id=None, mode="explore", source={"sandbox": "wsb"})
    projection = EvidenceProjection(state, request_id, user_root.resolve() / "quick-test/.fsq/runs/windows")
    read_opened, release_read, read_closed, closing = Event(), Event(), Event(), Event()
    source_image: Path | None = None
    original_open = Path.open
    original_harvest = runner.harvest_artifacts

    @contextmanager
    def held_handle(path, *args, **kwargs):
        try:
            with original_open(path, *args, **kwargs) as stream:
                read_opened.set()
                assert release_read.wait(5), "Timed out holding Windows media handle"
                yield stream
        finally:
            read_closed.set()

    def open_path(path, mode="r", *args, **kwargs):
        if path == source_image and mode == "rb" and not read_closed.is_set():
            return held_handle(path, mode, *args, **kwargs)
        return original_open(path, mode, *args, **kwargs)

    def harvest(*args, **kwargs):
        if not source_changed:
            assert read_closed.is_set(), "Windows cannot clear the mirror while its screenshot handle is open"
            artifact, _ = state.artifact(request_id, "screenshot")
            with pytest.raises(FileNotFoundError, match="Sandbox evidence is unavailable"):
                read_screenshot(artifact)  # No new staged opens once draining starts.
        return original_harvest(*args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    monkeypatch.setattr(runner, "harvest_artifacts", harvest)
    live_roots: list[Path] = []

    def on_live_runs(live_root: Path):
        nonlocal source_image
        live_roots.append(live_root)
        close = projection.bind_live_runs(live_root)
        source_image = live_root / "guest-run/artifacts/screenshots/frame.png"
        source_image.parent.mkdir(parents=True)
        source_image.write_bytes(b"guest-frame")
        projection.project_run_event(
            RunEvent(run_id="guest-run", task_id="fixture", type="step_completed", title="Screenshot", payload={"artifact_refs": [{"kind": "screenshot", "path": "artifacts/screenshots/frame.png"}]})
        )
        return close

    if source_changed:
        with pytest.raises(ApplicationError) as error:
            execute_in_windows_sandbox(spec, on_live_runs=on_live_runs)
        assert error.value.code.value == "run.source_changed"
        assert external_case.read_bytes() == changed_bytes
        assert not shared_host_paths
        assert not live_roots
        return
    with ThreadPoolExecutor(max_workers=2) as threads:

        def watch_live_root(live_root: Path):
            close = on_live_runs(live_root)
            artifact, _ = state.artifact(request_id, "screenshot")
            reading = threads.submit(read_screenshot, artifact)
            assert read_opened.wait(5), "Screenshot reader did not open the staged file"

            def close_and_drain():
                closing.set()
                close()
                assert reading.result(timeout=5)[0] == b"guest-frame"

            return close_and_drain

        running = threads.submit(execute_in_windows_sandbox, spec, on_live_runs=watch_live_root)
        try:
            assert closing.wait(5), "Runner did not close the live media before harvest"
            assert not read_closed.is_set()
        finally:
            release_read.set()
        outcome = running.result(timeout=10)
    artifact, _ = state.artifact(request_id, "screenshot")
    assert read_screenshot(artifact)[0] == b"guest-frame"
    assert source_image is not None
    assert not source_image.exists()
    [live_root] = live_roots
    assert live_root.parent.parent.parent.name == "artifacts"
    assert str(live_root.parent.parent.parent) in shared_host_paths

    assert str(external_dir.resolve()) not in shared_host_paths
    assert outcome.terminal_record is not None
    assert outcome.terminal_record["result"]["case_path"] == str(external_case.resolve())


def test_stream_and_collect_incremental_offset_and_bootstrap_diagnostics(tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _stream_and_collect_guest_result

    staging = tmp_path / "staging"
    staging.mkdir()
    stdout_path = staging / "guest_stdout.jsonl"
    done_marker = staging / "done.marker"
    exit_code_path = staging / "exit_code.txt"

    # Test partial line followed by completion across incremental polls
    class SteppingProc:
        def __init__(self) -> None:
            self.polls = 0

        def poll(self) -> int | None:
            self.polls += 1
            if self.polls == 1:
                stdout_path.write_text('{"type": "event", "event": {"phase": "p1"}}\n{"type": "res', encoding="utf-8")
            elif self.polls == 2:
                with stdout_path.open("a", encoding="utf-8") as handle:
                    handle.write('ult", "status": "success", "result": {"status": "success"}}\n')
                exit_code_path.write_text("0", encoding="utf-8")
                done_marker.write_text("done\n", encoding="utf-8")
                return 0
            return None

    seen_events: list[dict[str, object]] = []
    code, record, _stderr = _stream_and_collect_guest_result(
        staging_dir=staging,
        exec_proc=SteppingProc(),  # type: ignore[arg-type]
        host_mount_root=tmp_path,
        guest_mount_root=r"C:\Users\WDAGUtilityAccount\fsq-workspace",
        event_callback=seen_events.append,
        timeout_seconds=10.0,
    )
    assert code == 0
    assert seen_events == [{"phase": "p1"}]
    assert record is not None
    assert record["type"] == "result"

    # Test abnormal termination emits safe exception type & presence flags without raw exception text/stderr
    staging_err = tmp_path / "staging_err"
    staging_err.mkdir()
    (staging_err / "bootstrap_error.txt").write_text("RuntimeError: secret-token-should-not-leak\n", encoding="utf-8")
    (staging_err / "guest_stderr.log").write_text("Traceback: raw stderr\n", encoding="utf-8")

    class DeadProc:
        def poll(self) -> int | None:
            return 1

    with pytest.raises(ApplicationError) as exc_info:
        _stream_and_collect_guest_result(
            staging_dir=staging_err,
            exec_proc=DeadProc(),  # type: ignore[arg-type]
            host_mount_root=tmp_path,
            guest_mount_root=r"C:\Users\WDAGUtilityAccount\fsq-workspace",
            event_callback=None,
            timeout_seconds=10.0,
        )
    assert exc_info.value.details.get("bootstrap_exception_type") == "RuntimeError"
    assert exc_info.value.details.get("has_guest_stderr") is True
    assert "secret-token-should-not-leak" not in json.dumps(exc_info.value.details)
    assert "raw stderr" not in json.dumps(exc_info.value.details)


@pytest.mark.parametrize(("interrupt", "completed_before_interrupt"), [(False, False), (True, False), (True, True)])
def test_warm_cancellation_waits_for_guest_finalized_run(tmp_path: Path, interrupt: bool, completed_before_interrupt: bool) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _stream_and_collect_guest_result

    status = "success" if completed_before_interrupt else "cancelled"
    expected_exit = 0 if completed_before_interrupt else 130
    result = {"type": "result", "result": {"status": status, "run_id": "original-run", "report_path": r"C:\mirror\report.html"}}
    stdout = tmp_path / "guest_stdout.jsonl"
    if completed_before_interrupt:
        stdout.write_text(json.dumps(result) + "\n", encoding="utf-8")

    def request_cancel() -> bool:
        if interrupt:
            raise KeyboardInterrupt
        return True

    class Guest:
        def poll(self):
            if not (tmp_path / "cancel.marker").is_file():
                return None
            if not completed_before_interrupt:
                stdout.write_text(json.dumps(result) + "\n", encoding="utf-8")
            (tmp_path / "exit_code.txt").write_text(str(expected_exit), encoding="ascii")
            (tmp_path / "done.marker").touch()
            return expected_exit

    code, terminal, _ = _stream_and_collect_guest_result(
        staging_dir=tmp_path,
        exec_proc=Guest(),  # type: ignore[arg-type]
        host_mount_root=tmp_path,
        guest_mount_root=r"C:\mirror",
        event_callback=None,
        cancel_check=request_cancel,
        cooperative_cancel=True,
        timeout_seconds=5,
    )
    assert code == expected_exit
    assert terminal is not None
    assert terminal["result"] == {"status": status, "run_id": "original-run", "report_path": str(tmp_path / "report.html")}


@pytest.mark.parametrize(
    ("listed_id", "message"),
    [("00000000-0000-0000-0000-000000000001", "still running"), ("", "could not be verified"), ("invalid-id", "could not be verified")],
)
def test_disposable_stop_requires_verified_guest_exit(monkeypatch: pytest.MonkeyPatch, listed_id: str, message: str) -> None:
    from fsq_agent.adapters.cli import _windows_sandbox as runner

    def run(_executable, args, **_):
        if args[0] == "stop":
            return subprocess.CompletedProcess(args, 1, "", "")
        return subprocess.CompletedProcess(args, 0, json.dumps({"WindowsSandboxEnvironments": [{"Id": listed_id}]}), "")

    monkeypatch.setattr(runner, "_run_wsb_command", run)
    with pytest.raises(ApplicationError, match=message):
        runner._stop_sandbox_instance(Path("wsb.exe"), "00000000-0000-0000-0000-000000000001")


def test_emit_sandbox_outcome_preserves_guest_error_exit_code_and_rejects_malformed_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda *a, **k: SandboxExecutionOutcome(
            exit_code=130,
            terminal_record={
                "type": "error",
                "error": {
                    "code": "internal.error",
                    "category": "internal",
                    "message": "Interrupted in guest.",
                },
            },
            stderr_text="guest trace",
        ),
    )
    res = CliRunner().invoke(
        main,
        ["--output", "json", "quick-test", "run", "--platform", "windows", "--goal", "Open Notepad", "--sandbox", "wsb"],
    )
    assert res.exit_code == 130, res.output
    payload = json.loads(res.output)
    assert payload["type"] == "error"
    assert payload["error"]["message"] == "Interrupted in guest."

    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda *a, **k: SandboxExecutionOutcome(
            exit_code=0,
            terminal_record={"type": "unknown", "result": None},
            stderr_text="",
        ),
    )
    bad_res = CliRunner().invoke(
        main,
        ["--output", "json", "quick-test", "run", "--platform", "windows", "--goal", "Open Notepad", "--sandbox", "wsb"],
    )
    assert bad_res.exit_code == 5, bad_res.output
    bad_payload = json.loads(bad_res.output)
    assert bad_payload["type"] == "error"


def test_sitecustomize_source_guards_comtypes_and_uses_shared_mount_constants() -> None:
    from fsq_agent.adapters.cli._windows_sandbox import (
        _GUEST_OUT_DIR,
        _GUEST_QUICK_TEST_ROOT,
        _GUEST_SITE_PACKAGES,
        _render_guest_bootstrap_source,
        _render_sitecustomize_source,
    )

    source = _render_sitecustomize_source()
    assert repr(_GUEST_QUICK_TEST_ROOT) in source
    assert repr(_GUEST_SITE_PACKAGES) in source
    assert "site.addsitedir(" in source
    assert "os.add_dll_directory(" in source
    assert "try:\n    import comtypes.client" in source
    compile(source, "sitecustomize.py", "exec")

    bootstrap = _render_guest_bootstrap_source()
    assert repr(_GUEST_OUT_DIR) in bootstrap
    compile(bootstrap, "guest_bootstrap.py", "exec")


def test_guest_bootstrap_enables_file_extensions_before_running_guest_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import runpy
    import sys
    from contextlib import nullcontext
    from types import SimpleNamespace

    from fsq_agent.adapters.cli._windows_sandbox import _render_guest_bootstrap_source

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    snapshot_dir = tmp_path / "snapshot"
    snapshot_dir.mkdir()
    (out_dir / "command.json").write_text(
        json.dumps({"cwd": str(tmp_path), "cli_args": ["--version"], "sandbox_reused": False}),
        encoding="utf-8",
    )
    (out_dir / "_run_job.py").write_text("", encoding="utf-8")

    events: list[tuple[object, ...]] = []

    class _FakeKey:
        def __enter__(self) -> object:
            return "fake-key-handle"

        def __exit__(self, *_args: object) -> None:
            return None

    fake_winreg = SimpleNamespace(
        HKEY_CURRENT_USER="HKCU",
        KEY_SET_VALUE=0x0002,
        REG_DWORD=4,
        CreateKeyEx=lambda root, sub_key, reserved, access: (events.append(("create", root, sub_key, reserved, access)), _FakeKey())[1],
        SetValueEx=lambda key, name, reserved, reg_type, value: events.append(("set", key, name, reserved, reg_type, value)),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    def _fake_run_guest_command(cmd: list[str], **kwargs: object) -> int:
        events.append(("run_guest_command", cmd))
        return 0

    fake_helpers = {
        "isolated_guest_user_config": lambda _root: nullcontext(),
        "run_guest_command": _fake_run_guest_command,
    }

    bootstrap_path = out_dir / "guest_bootstrap.py"
    bootstrap_path.write_text(
        _render_guest_bootstrap_source(guest_out_dir=str(out_dir), guest_snapshot=str(snapshot_dir)),
        encoding="utf-8",
    )
    namespace = runpy.run_path(str(bootstrap_path))
    main_fn = namespace["main"]
    main_fn.__globals__["run_path"] = lambda _path: fake_helpers
    main_fn.__globals__["GUEST_FSQ"] = tmp_path / "guest_fsq"

    rc = main_fn()
    assert rc == 0
    assert events[0] == (
        "create",
        "HKCU",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced",
        0,
        0x0002,
    )
    assert events[1] == ("set", "fake-key-handle", "HideFileExt", 0, 4, 0)
    assert events[2][0] == "run_guest_command"


def test_guest_bootstrap_file_extensions_failure_is_best_effort(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import runpy
    import sys
    from contextlib import nullcontext
    from types import SimpleNamespace

    from fsq_agent.adapters.cli._windows_sandbox import _render_guest_bootstrap_source

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    snapshot_dir = tmp_path / "snapshot"
    snapshot_dir.mkdir()
    (out_dir / "command.json").write_text(
        json.dumps({"cwd": str(tmp_path), "cli_args": ["--version"], "sandbox_reused": False}),
        encoding="utf-8",
    )
    (out_dir / "_run_job.py").write_text("", encoding="utf-8")

    def _raise_os_error(*_args: object) -> None:
        raise OSError("registry unavailable")

    fake_winreg = SimpleNamespace(
        HKEY_CURRENT_USER="HKCU",
        KEY_SET_VALUE=0x0002,
        REG_DWORD=4,
        CreateKeyEx=_raise_os_error,
        SetValueEx=_raise_os_error,
    )
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    ran: list[bool] = []
    fake_helpers = {
        "isolated_guest_user_config": lambda _root: nullcontext(),
        "run_guest_command": lambda _cmd, **_kwargs: (ran.append(True), 0)[1],
    }

    bootstrap_path = out_dir / "guest_bootstrap.py"
    bootstrap_path.write_text(
        _render_guest_bootstrap_source(guest_out_dir=str(out_dir), guest_snapshot=str(snapshot_dir)),
        encoding="utf-8",
    )
    namespace = runpy.run_path(str(bootstrap_path))
    main_fn = namespace["main"]
    main_fn.__globals__["run_path"] = lambda _path: fake_helpers
    main_fn.__globals__["GUEST_FSQ"] = tmp_path / "guest_fsq"

    rc = main_fn()
    assert rc == 0
    assert ran == [True]


def test_stage_runtime_dlls_uses_fallback_dirs_and_includes_pywin32_and_optional_dlls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _stage_sandbox_files

    fake_windir = tmp_path / "Windows"
    sys32 = fake_windir / "System32"
    sys32.mkdir(parents=True)
    (sys32 / "msvcp140.dll").write_bytes(b"msvcp")
    (sys32 / "concrt140.dll").write_bytes(b"concrt")

    py_base = tmp_path / "pybase"
    py_base.mkdir()
    (py_base / "vcruntime140.dll").write_bytes(b"vcr")
    (py_base / "vcruntime140_1.dll").write_bytes(b"vcr1")

    site_pkg = tmp_path / "site-packages"
    (site_pkg / "Pythonwin").mkdir(parents=True)
    (site_pkg / "Pythonwin" / "mfc140u.dll").write_bytes(b"mfc")
    (site_pkg / "pywin32_system32").mkdir(parents=True)
    (site_pkg / "pywin32_system32" / "pythoncom312.dll").write_bytes(b"pycom")
    (site_pkg / "pywin32_system32" / "pywintypes312.dll").write_bytes(b"pywin")

    monkeypatch.setenv("SYSTEMROOT", str(fake_windir))
    staging = tmp_path / "staging"
    staging.mkdir()

    _stage_sandbox_files(
        staging_dir=staging,
        guest_cwd=r"C:\fsq_sandbox",
        guest_cli_args=["--output", "jsonl"],
        include_package_root=False,
        python_base=py_base,
        site_packages=site_pkg,
    )

    staged_names = {p.name.lower() for p in (staging / "vc_dlls").glob("*.dll")}
    assert {"mfc140u.dll", "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll", "concrt140.dll", "pythoncom312.dll", "pywintypes312.dll"} <= staged_names
    setup_cmd = (staging / "_setup.cmd").read_text(encoding="ascii")
    assert "if exist" in setup_cmd.lower()
    assert r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application" in setup_cmd
    assert "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" in setup_cmd
    assert r"^\d+(\.\d+){1,3}$" in setup_cmd
    assert "msedgewebview2.exe" in setup_cmd
    assert "EBWebView" in setup_cmd
    assert setup_cmd.rstrip().endswith("exit /b 0")


def test_runtime_signature_uses_v2_and_rejects_v1_warm_lease(tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _ensure_warm_runtime, _runtime_signature
    from fsq_agent.adapters.cli._wsb_lease import Lease

    runtime = (tmp_path / "py", (tmp_path / "site",), None)
    sig = _runtime_signature(runtime)
    assert b'"unified-run-store-v2"' in sig

    staging = tmp_path / "lease_staging"
    staging.mkdir()
    v1_sig = sig.replace(b'"unified-run-store-v2"', b'"unified-run-store-v1"')
    (staging / "runtime.json").write_bytes(v1_sig)
    lease = Lease(
        wsb_id="wsb-1",
        staging_dir=staging,
        mounts=(),
        setup_fingerprint="fp",
        ttl_seconds=3600,
        expires_at=None,
        last_run_id=None,
        phase="ready",
        watchdog_token=None,
    )

    with pytest.raises(ApplicationError) as exc_info:
        _ensure_warm_runtime(lease, runtime)
    assert exc_info.value.category.value == "unavailable"
    assert "--reset" in exc_info.value.action

    (staging / "runtime.json").write_bytes(sig)
    _ensure_warm_runtime(lease, runtime)


def test_stage_runtime_dlls_raises_unavailable_when_required_dll_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _stage_sandbox_files

    fake_windir = tmp_path / "EmptyWindows"
    (fake_windir / "System32").mkdir(parents=True)
    monkeypatch.setenv("SYSTEMROOT", str(fake_windir))
    monkeypatch.setenv("WINDIR", str(fake_windir))

    py_base = tmp_path / "pybase"
    py_base.mkdir()
    site_pkg = tmp_path / "site-packages"
    site_pkg.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()

    with pytest.raises(ApplicationError) as exc_info:
        _stage_sandbox_files(
            staging_dir=staging,
            guest_cwd=r"C:\fsq_sandbox",
            guest_cli_args=["--output", "jsonl"],
            include_package_root=False,
            python_base=py_base,
            site_packages=site_pkg,
        )
    assert exc_info.value.category.value == "unavailable"
    assert exc_info.value.details.get("stage") == "runtime_dlls"
    missing = exc_info.value.details.get("missing_dlls")
    assert isinstance(missing, list)
    assert "mfc140u.dll" in missing


def test_windows_sandbox_environment_prerequisites_ready_and_single_wsb_list_probe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.config import Settings
    from fsq_agent.environments import PlatformRuntimeService

    service = PlatformRuntimeService()
    settings = Settings(harness={"platform": "windows"})
    assert service.check_prerequisites(settings) == ()

    wsb_path = tmp_path / "System32" / "wsb.exe"
    wsb_path.parent.mkdir(parents=True)
    wsb_path.write_bytes(b"wsb")
    for dll_name in ("mfc140u.dll", "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        (wsb_path.parent / dll_name).write_bytes(b"dll")

    py_base = tmp_path / "pybase"
    py_base.mkdir()
    (py_base / "python.exe").write_bytes(b"py")
    site_pkg = tmp_path / "site-packages"
    site_pkg.mkdir()

    monkeypatch.setattr("fsq_agent.environments.providers._windows.sys.platform", "win32")
    monkeypatch.setattr("fsq_agent.environments.providers._windows.sys.base_prefix", str(py_base))
    monkeypatch.setattr("fsq_agent.environments.providers._windows.site.getsitepackages", lambda: [str(site_pkg)])
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    monkeypatch.setattr("fsq_agent.environments.providers._windows.shutil.which", lambda name: str(wsb_path) if name in {"wsb.exe", "wsb"} else None)

    wsb_calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        wsb_calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout='{"WindowsSandboxEnvironments": []}', stderr="")

    monkeypatch.setattr("fsq_agent.environments.providers._windows.subprocess.run", fake_run)

    facts = service.check_prerequisites(settings, sandbox="wsb")
    assert [f.identifier for f in facts] == [
        "windows_sandbox_cli",
        "windows_sandbox_service",
        "windows_sandbox_slot",
        "windows_sandbox_runtime",
    ]
    assert all(f.status == "ready" for f in facts)
    assert wsb_calls == [[str(wsb_path.resolve()), "list", "--raw"]]

    app_exe = tmp_path / "notepad.exe"
    app_exe.write_bytes(b"exe")
    settings.harness.windows.app_path = app_exe
    ready, msg, _ = service.check_target_availability(settings, facts, sandbox="wsb")
    assert ready is True
    assert "available" in msg


def test_windows_sandbox_environment_prerequisites_busy_slot_and_missing_wsb(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.config import Settings
    from fsq_agent.environments import PlatformRuntimeService

    service = PlatformRuntimeService()
    settings = Settings(harness={"platform": "windows"})
    app_exe = tmp_path / "notepad.exe"
    app_exe.write_bytes(b"exe")
    settings.harness.windows.app_path = app_exe

    fake_windir = tmp_path / "WinNoWsb"
    (fake_windir / "System32").mkdir(parents=True)
    fake_localappdata = tmp_path / "EmptyLocalAppData"
    fake_localappdata.mkdir()
    monkeypatch.setenv("SYSTEMROOT", str(fake_windir))
    monkeypatch.setenv("WINDIR", str(fake_windir))
    monkeypatch.setenv("LOCALAPPDATA", str(fake_localappdata))
    monkeypatch.setattr("fsq_agent.environments.providers._windows.sys.platform", "win32")
    monkeypatch.setattr("fsq_agent.environments.providers._windows.shutil.which", lambda _name: None)

    missing_facts = service.check_prerequisites(settings, sandbox="wsb")
    by_id = {f.identifier: f for f in missing_facts}
    assert by_id["windows_sandbox_cli"].status == "unavailable"
    assert by_id["windows_sandbox_cli"].code == "windows.sandbox_cli_missing"
    assert "not installed or not enabled" in by_id["windows_sandbox_cli"].message
    assert 'Enable-WindowsOptionalFeature -FeatureName "Containers-DisposableClientVM" -All -Online' in (by_id["windows_sandbox_cli"].action or "")
    assert "nested virtualization" in (by_id["windows_sandbox_cli"].action or "").lower()
    assert "24H2" in (by_id["windows_sandbox_cli"].action or "")
    assert "launch Windows Sandbox once" in (by_id["windows_sandbox_cli"].action or "")
    assert by_id["windows_sandbox_cli"].commands == ('Enable-WindowsOptionalFeature -FeatureName "Containers-DisposableClientVM" -All -Online',)
    assert by_id["windows_sandbox_service"].status == "not_applicable"
    assert by_id["windows_sandbox_service"].code == "windows.dependency_unavailable"
    assert by_id["windows_sandbox_slot"].status == "not_applicable"
    assert by_id["windows_sandbox_runtime"].status == "unavailable"
    ready, _, _ = service.check_target_availability(settings, missing_facts, sandbox="wsb")
    assert ready is False

    # WindowsSandbox.exe present on Windows 11 24H2+ (build >= 26100): enabled but not yet initialized.
    legacy_sandbox_exe = fake_windir / "System32" / "WindowsSandbox.exe"
    legacy_sandbox_exe.write_bytes(b"legacy-wsb")
    monkeypatch.setattr("fsq_agent.environments.providers._windows._windows_build_number", lambda: 26100)
    uninit_facts = service.check_prerequisites(settings, sandbox="wsb")
    uninit_by_id = {f.identifier: f for f in uninit_facts}
    assert uninit_by_id["windows_sandbox_cli"].status == "unavailable"
    assert uninit_by_id["windows_sandbox_cli"].code == "windows.sandbox_not_initialized"
    assert "not yet initialized" in uninit_by_id["windows_sandbox_cli"].message.lower()
    assert "WindowsSandbox.exe" in (uninit_by_id["windows_sandbox_cli"].action or "")
    assert "close" in (uninit_by_id["windows_sandbox_cli"].action or "").lower()
    assert uninit_by_id["windows_sandbox_cli"].commands == ("WindowsSandbox.exe",)
    assert uninit_by_id["windows_sandbox_service"].status == "not_applicable"
    assert uninit_by_id["windows_sandbox_slot"].status == "not_applicable"
    ready_uninit, _, _ = service.check_target_availability(settings, uninit_facts, sandbox="wsb")
    assert ready_uninit is False

    # WindowsSandbox.exe present on pre-24H2 host (build < 26100): legacy Windows Sandbox without CLI.
    monkeypatch.setattr("fsq_agent.environments.providers._windows._windows_build_number", lambda: 22631)
    legacy_facts = service.check_prerequisites(settings, sandbox="wsb")
    legacy_by_id = {f.identifier: f for f in legacy_facts}
    assert legacy_by_id["windows_sandbox_cli"].status == "unavailable"
    assert legacy_by_id["windows_sandbox_cli"].code == "windows.sandbox_legacy_without_cli"
    assert "wsb.exe" in legacy_by_id["windows_sandbox_cli"].message
    assert "24H2" in (legacy_by_id["windows_sandbox_cli"].action or "")
    assert legacy_by_id["windows_sandbox_cli"].commands == ()
    assert legacy_by_id["windows_sandbox_service"].status == "not_applicable"
    assert legacy_by_id["windows_sandbox_slot"].status == "not_applicable"
    ready_legacy, _, _ = service.check_target_availability(settings, legacy_facts, sandbox="wsb")
    assert ready_legacy is False
    wsb_path = fake_windir / "System32" / "wsb.exe"
    wsb_path.write_bytes(b"wsb")
    for dll_name in ("mfc140u.dll", "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        (fake_windir / "System32" / dll_name).write_bytes(b"dll")
    py_base = tmp_path / "pybase"
    py_base.mkdir()
    (py_base / "python.exe").write_bytes(b"py")
    site_pkg = tmp_path / "site-packages"
    site_pkg.mkdir()
    monkeypatch.setattr("fsq_agent.environments.providers._windows.sys.base_prefix", str(py_base))
    monkeypatch.setattr("fsq_agent.environments.providers._windows.site.getsitepackages", lambda: [str(site_pkg)])
    monkeypatch.setattr(
        "fsq_agent.environments.providers._windows.subprocess.run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout='{"WindowsSandboxEnvironments": [{"Id": "active-1"}]}', stderr=""),
    )

    busy_facts = service.check_prerequisites(settings, sandbox="wsb")
    busy_by_id = {f.identifier: f for f in busy_facts}
    assert busy_by_id["windows_sandbox_cli"].status == "ready"
    assert busy_by_id["windows_sandbox_service"].status == "ready"
    assert busy_by_id["windows_sandbox_slot"].status == "unavailable"
    assert busy_by_id["windows_sandbox_slot"].code == "windows.sandbox_busy"
    assert busy_by_id["windows_sandbox_runtime"].status == "ready"
    ready_busy, msg_busy, _ = service.check_target_availability(settings, busy_facts, sandbox="wsb")
    assert ready_busy is False
    assert "already running" in msg_busy


def test_resolve_wsb_executable_distinguishes_not_enabled_uninitialized_and_legacy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _resolve_wsb_executable

    fake_windir = tmp_path / "WinCheck"
    sys32 = fake_windir / "System32"
    sys32.mkdir(parents=True)
    fake_localappdata = tmp_path / "LocalAppData"
    fake_localappdata.mkdir()
    monkeypatch.setenv("SYSTEMROOT", str(fake_windir))
    monkeypatch.setenv("WINDIR", str(fake_windir))
    monkeypatch.setenv("LOCALAPPDATA", str(fake_localappdata))
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.shutil.which", lambda _name: None)

    with pytest.raises(ApplicationError) as missing_exc:
        _resolve_wsb_executable()
    assert missing_exc.value.code.value == "environment.unavailable"
    assert missing_exc.value.category.value == "unavailable"
    assert missing_exc.value.details.get("reason") == "windows_sandbox_not_enabled"
    assert missing_exc.value.details.get("stage") == "wsb_cli"
    assert "not installed or not enabled" in missing_exc.value.message
    assert 'Enable-WindowsOptionalFeature -FeatureName "Containers-DisposableClientVM" -All -Online' in (missing_exc.value.action or "")
    assert "nested virtualization" in (missing_exc.value.action or "").lower()
    assert "24H2" in (missing_exc.value.action or "")
    assert "launch Windows Sandbox once" in (missing_exc.value.action or "")

    # WindowsSandbox.exe found in System32 on Windows 11 24H2+ (build >= 26100) while wsb.exe is absent.
    legacy_exe = sys32 / "WindowsSandbox.exe"
    legacy_exe.write_bytes(b"legacy")
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._windows_build_number", lambda: 26300)
    with pytest.raises(ApplicationError) as uninit_exc:
        _resolve_wsb_executable()
    assert uninit_exc.value.code.value == "environment.unavailable"
    assert uninit_exc.value.category.value == "unavailable"
    assert uninit_exc.value.details.get("reason") == "windows_sandbox_not_initialized"
    assert uninit_exc.value.details.get("stage") == "wsb_cli"
    assert "not yet initialized" in uninit_exc.value.message.lower()
    assert "WindowsSandbox.exe" in (uninit_exc.value.action or "")

    # CLI quick-test run --sandbox wsb surfaces exit code 4 and windows_sandbox_not_initialized in JSON error envelope.
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.sys.platform", "win32")
    uninit_cli_res = CliRunner().invoke(
        main,
        ["--output", "json", "--non-interactive", "quick-test", "run", "--platform", "windows", "--sandbox", "wsb", "--goal", "Open Notepad"],
    )
    assert uninit_cli_res.exit_code == 4, uninit_cli_res.output
    uninit_cli_err = json.loads(uninit_cli_res.output)
    assert uninit_cli_err["type"] == "error"
    assert uninit_cli_err["error"]["code"] == "environment.unavailable"
    assert uninit_cli_err["error"]["details"]["reason"] == "windows_sandbox_not_initialized"

    # Legacy WindowsSandbox.exe found in System32 on pre-24H2 host (build < 26100) while wsb.exe is absent.
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._windows_build_number", lambda: 22631)
    with pytest.raises(ApplicationError) as legacy_exc:
        _resolve_wsb_executable()
    assert legacy_exc.value.code.value == "environment.unavailable"
    assert legacy_exc.value.category.value == "unavailable"
    assert legacy_exc.value.details.get("reason") == "legacy_windows_sandbox_without_cli"
    assert legacy_exc.value.details.get("stage") == "wsb_cli"
    assert "legacy" in legacy_exc.value.message.lower() or "WindowsSandbox.exe" in legacy_exc.value.message
    assert "24H2" in (legacy_exc.value.action or "")

    # Legacy WindowsSandbox.exe discovered via PATH when absent from System32.
    legacy_exe.unlink()
    path_legacy = tmp_path / "PathDir" / "WindowsSandbox.exe"
    path_legacy.parent.mkdir(parents=True)
    path_legacy.write_bytes(b"legacy-path")
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._windows_sandbox.shutil.which",
        lambda name: str(path_legacy) if name.casefold() in {"windowssandbox.exe", "windowssandbox"} else None,
    )
    with pytest.raises(ApplicationError) as path_legacy_exc:
        _resolve_wsb_executable()
    assert path_legacy_exc.value.details.get("reason") == "legacy_windows_sandbox_without_cli"

    # CLI quick-test run --sandbox wsb surfaces exit code 4 and details in JSON error envelope.
    cli_res = CliRunner().invoke(
        main,
        ["--output", "json", "--non-interactive", "quick-test", "run", "--platform", "windows", "--sandbox", "wsb", "--goal", "Open Notepad"],
    )
    assert cli_res.exit_code == 4, cli_res.output
    cli_err = json.loads(cli_res.output)
    assert cli_err["type"] == "error"
    assert cli_err["error"]["code"] == "environment.unavailable"
    assert cli_err["error"]["details"]["reason"] == "legacy_windows_sandbox_without_cli"

    # wsb.exe resolved from %LOCALAPPDATA%\Microsoft\WindowsApps even when missing from PATH and System32.
    windows_apps_wsb = fake_localappdata / "Microsoft" / "WindowsApps" / "wsb.exe"
    windows_apps_wsb.parent.mkdir(parents=True)
    windows_apps_wsb.write_bytes(b"wsb-store-alias")
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.shutil.which", lambda _name: None)
    assert _resolve_wsb_executable() == windows_apps_wsb.resolve()


def test_windows_sandbox_prerequisites_resolves_windowsapps_wsb_and_retries_cold_start(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.config import Settings
    from fsq_agent.environments import PlatformRuntimeService

    fake_windir = tmp_path / "WinAppsCheck"
    (fake_windir / "System32").mkdir(parents=True)
    for dll_name in ("mfc140u.dll", "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        (fake_windir / "System32" / dll_name).write_bytes(b"dll")
    fake_localappdata = tmp_path / "LocalAppData"
    windows_apps_wsb = fake_localappdata / "Microsoft" / "WindowsApps" / "wsb.exe"
    windows_apps_wsb.parent.mkdir(parents=True)
    windows_apps_wsb.write_bytes(b"wsb-store-alias")
    py_base = tmp_path / "pybase"
    py_base.mkdir()
    (py_base / "python.exe").write_bytes(b"py")
    site_pkg = tmp_path / "site-packages"
    site_pkg.mkdir()

    monkeypatch.setenv("SYSTEMROOT", str(fake_windir))
    monkeypatch.setenv("WINDIR", str(fake_windir))
    monkeypatch.setenv("LOCALAPPDATA", str(fake_localappdata))
    monkeypatch.setattr("fsq_agent.environments.providers._windows.sys.platform", "win32")
    monkeypatch.setattr("fsq_agent.environments.providers._windows.shutil.which", lambda _name: None)
    monkeypatch.setattr("fsq_agent.environments.providers._windows.sys.base_prefix", str(py_base))
    monkeypatch.setattr("fsq_agent.environments.providers._windows.site.getsitepackages", lambda: [str(site_pkg)])
    monkeypatch.setattr("fsq_agent.environments.providers._windows.time.sleep", lambda _s: None)

    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if len(calls) == 1:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="transient cold start")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"WindowsSandboxEnvironments": []}', stderr="")

    monkeypatch.setattr("fsq_agent.environments.providers._windows.subprocess.run", fake_run)

    service = PlatformRuntimeService()
    facts = service.check_prerequisites(Settings(harness={"platform": "windows"}), sandbox="wsb")
    by_id = {f.identifier: f for f in facts}
    assert by_id["windows_sandbox_cli"].status == "ready"
    assert by_id["windows_sandbox_service"].status == "ready"
    assert by_id["windows_sandbox_slot"].status == "ready"
    assert by_id["windows_sandbox_runtime"].status == "ready"
    assert calls == [
        [str(windows_apps_wsb.resolve()), "list", "--raw"],
        [str(windows_apps_wsb.resolve()), "list", "--raw"],
    ]


def test_cli_quick_test_context_sandbox_gates_can_start_and_preserves_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.models import PlatformPrerequisiteCheck, PlatformRuntimeCheck
    from fsq_agent.providers import ProviderReadiness

    monkeypatch.setattr(
        "fsq_agent.application.doctor.PlatformRuntimeService.check",
        lambda _self, platform: PlatformRuntimeCheck(platform=platform, status="ready", ready=True, message="ready"),
    )
    monkeypatch.setattr(
        "fsq_agent.application.doctor.check_provider_readiness",
        lambda _settings: ProviderReadiness(ready=True, code="provider_configured", message="ready", action=""),
    )
    monkeypatch.setattr("fsq_agent.application.doctor.check_case_suggestion_readiness", lambda _settings: (True, "ready", ""))

    seen_sandbox_flags: list[str | None] = []

    def fake_prereqs(_self, _settings, *, application_pending=False, require_explicit_selection=False, sandbox=None):
        seen_sandbox_flags.append(sandbox)
        if sandbox != "wsb":
            return ()
        return (
            PlatformPrerequisiteCheck(
                identifier="windows_sandbox_cli",
                code="windows.sandbox_cli_missing",
                status="unavailable",
                message="Windows Sandbox CLI (wsb.exe) is unavailable on this host.",
                action="Enable the Windows Sandbox optional feature.",
            ),
        )

    monkeypatch.setattr("fsq_agent.application.doctor.PlatformRuntimeService.check_prerequisites", fake_prereqs)

    default_res = CliRunner().invoke(main, ["--output", "json", "quick-test", "context", "--platform", "windows"])
    assert default_res.exit_code == 0, default_res.output
    default_payload = json.loads(default_res.output)["result"]
    assert default_payload["can_start"] is True
    assert seen_sandbox_flags[-1] is None

    sandbox_res = CliRunner().invoke(main, ["--output", "json", "quick-test", "context", "--platform", "windows", "--sandbox", "WSB"])
    assert sandbox_res.exit_code == 4, sandbox_res.output
    sandbox_payload = json.loads(sandbox_res.output)["result"]
    assert sandbox_payload["can_start"] is False
    assert seen_sandbox_flags[-1] == "wsb"
    check_ids = {item["id"]: item["status"] for item in sandbox_payload["checks"]}
    assert check_ids["windows_sandbox_cli"] == "unavailable"

    # Verify dependency-blocked Windows Sandbox prerequisite (`not_applicable` + `windows.dependency_unavailable`)
    # also gates `target_availability`, `preparation`, and `can_start` in Quick Test context mode.
    def fake_dependency_blocked_prereqs(_self, _settings, *, sandbox=None, **_kw):
        if sandbox != "wsb":
            return ()
        return (
            PlatformPrerequisiteCheck(
                identifier="windows_sandbox_service",
                code="windows.dependency_unavailable",
                status="not_applicable",
                message="Check blocked by windows_sandbox_cli.",
                action="Resolve the blocking Windows Sandbox prerequisite first.",
            ),
        )

    monkeypatch.setattr("fsq_agent.application.doctor.PlatformRuntimeService.check_prerequisites", fake_dependency_blocked_prereqs)
    blocked_res = CliRunner().invoke(main, ["--output", "json", "quick-test", "context", "--platform", "windows", "--sandbox", "wsb"])
    assert blocked_res.exit_code == 4, blocked_res.output
    blocked_payload = json.loads(blocked_res.output)["result"]
    assert blocked_payload["can_start"] is False
    assert blocked_payload["diagnosis"]["preparation"]["status"] == "unavailable"
    assert blocked_payload["diagnosis"]["checks"]["target_availability"]["status"] == "unavailable"
    assert blocked_payload["diagnosis"]["checks"]["target_availability"]["code"] == "windows.dependency_unavailable"


def test_cli_doctor_sandbox_requires_windows_platform_and_renders_sandbox_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.application import DoctorChecks, DoctorCommands, DoctorPlatformResult, DoctorPrerequisite, DoctorResult, DoctorStatusDetail

    runner = CliRunner()
    rejected = runner.invoke(main, ["--output", "json", "doctor", "--platform", "web", "--sandbox", "wsb"])
    assert rejected.exit_code == 2, rejected.output
    assert json.loads(rejected.output)["error"]["category"] == "request_validation"

    unavailable = DoctorStatusDetail(status="unavailable", message="The Sandbox slot is busy.")
    fields = ("configuration", "runtime", "target_configuration", "target_availability", "strict_core", "provider", "suggestion_analyzer", "dynamic_agent")
    result = DoctorResult(
        status="unavailable",
        platforms=[
            DoctorPlatformResult(
                platform="windows",
                status="unavailable",
                prerequisites=[
                    DoctorPrerequisite(identifier="windows_sandbox_cli", status="ready", message="wsb.exe ready."),
                    DoctorPrerequisite(identifier="windows_sandbox_slot", status="unavailable", code="windows.sandbox_busy", message="Another instance is running."),
                ],
                checks=DoctorChecks(**dict.fromkeys(fields, unavailable)),
                commands=DoctorCommands(case_test=unavailable, case_test_suggest=unavailable, case_create=unavailable),
            )
        ],
        actions=["Close the running Windows Sandbox instance before retrying."],
    )
    monkeypatch.setattr("fsq_agent.adapters.cli._main.diagnose_host", lambda _: result)
    monkeypatch.setattr("fsq_agent.adapters.cli._main.reconcile_managed_windows_sandbox", lambda: None)
    human = runner.invoke(main, ["doctor", "--sandbox", "WSB"])
    assert human.exit_code == 4, human.output
    assert "Windows Sandbox CLI" in human.output
    assert "Windows Sandbox slot" in human.output
    assert "windows.sandbox_busy" in human.output


def test_discover_python_mounts_and_stage_share_split_base_and_user_site_packages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import fsq_agent
    from fsq_agent.adapters.cli._windows_sandbox import (
        _discover_python_mounts,
        _share_sandbox_folders,
        _stage_sandbox_files,
    )

    fake_windir = tmp_path / "WindowsSplit"
    sys32 = fake_windir / "System32"
    sys32.mkdir(parents=True)
    for dll_name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        (sys32 / dll_name).write_bytes(b"sys-dll")
    monkeypatch.setenv("SYSTEMROOT", str(fake_windir))
    monkeypatch.setenv("WINDIR", str(fake_windir))

    py_base = tmp_path / "Python312"
    base_site = py_base / "Lib" / "site-packages"
    base_site.mkdir(parents=True)
    (py_base / "python.exe").write_bytes(b"py")

    user_site = tmp_path / "Roaming" / "Python" / "Python312" / "site-packages"
    (user_site / "Pythonwin").mkdir(parents=True)
    (user_site / "pywin32_system32").mkdir(parents=True)
    # mfc140u.dll and pywintypes312.dll live in user-site pywin32!
    (user_site / "Pythonwin" / "mfc140u.dll").write_bytes(b"mfc-user")
    (user_site / "pywin32_system32" / "pywintypes312.dll").write_bytes(b"pywin-user")

    fake_fsq_init = base_site / "fsq_agent" / "__init__.py"
    fake_fsq_init.parent.mkdir(parents=True)
    fake_fsq_init.write_text("# stub\n", encoding="utf-8")

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.sys.base_prefix", str(py_base))
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.sys.prefix", str(py_base))
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.sys.path", [str(base_site), str(user_site)])
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.site.getsitepackages", lambda: [str(py_base), str(base_site)])
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.site.ENABLE_USER_SITE", True)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.site.getusersitepackages", lambda: str(user_site))
    monkeypatch.setattr(fsq_agent, "__file__", str(fake_fsq_init))

    discovered_base, discovered_sites, pkg_root = _discover_python_mounts()
    assert discovered_base == py_base.resolve()
    assert discovered_sites == (base_site.resolve(), user_site.resolve())
    assert pkg_root is None

    staging = tmp_path / "staging"
    staging.mkdir()
    _stage_sandbox_files(
        staging_dir=staging,
        guest_cwd=r"C:\Users\WDAGUtilityAccount\.fsq\quick-test",
        guest_cli_args=["--output", "jsonl", "quick-test", "run", "--platform", "windows", "--goal", "Open Edge"],
        include_package_root=False,
        python_base=discovered_base,
        site_packages=discovered_sites,
    )
    assert (staging / "vc_dlls" / "mfc140u.dll").read_bytes() == b"mfc-user"
    assert (staging / "vc_dlls" / "pywintypes312.dll").read_bytes() == b"pywin-user"

    sitecustomize_src = (staging / "py_shim" / "sitecustomize.py").read_text(encoding="utf-8")
    assert r"C:\\fsq_site" in sitecustomize_src
    assert r"C:\\fsq_site_1" in sitecustomize_src
    compile(sitecustomize_src, "sitecustomize.py", "exec")

    user_run_cmd = (staging / "_user_run.cmd").read_text(encoding="ascii")
    assert r"C:\fsq_site" in user_run_cmd
    assert r"C:\fsq_site_1" in user_run_cmd
    assert r"C:\fsq_site_1\pywin32_system32" in user_run_cmd

    shared_mounts: list[tuple[str, str, bool]] = []

    def capture_wsb(_exe: Path, cmd: Sequence[str], **_kw):
        host_dir = cmd[cmd.index("-f") + 1]
        guest_dir = cmd[cmd.index("-s") + 1]
        writable = "--allow-write" in cmd
        shared_mounts.append((host_dir, guest_dir, writable))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._run_wsb_command", capture_wsb)
    _share_sandbox_folders(
        wsb_executable=tmp_path / "wsb.exe",
        sandbox_id="sbx-1",
        staging_dir=staging,
        python_base=discovered_base,
        site_packages=discovered_sites,
        package_root=None,
        snapshot_fsq_dir=tmp_path / "snap",
        host_mount_root=tmp_path / "ws",
        guest_mount_root=r"C:\Users\WDAGUtilityAccount\.fsq\quick-test",
    )
    assert (str(base_site.resolve()), r"C:\fsq_site", False) in shared_mounts
    assert (str(user_site.resolve()), r"C:\fsq_site_1", False) in shared_mounts


def test_windows_sandbox_runtime_prerequisite_finds_dlls_in_user_site_packages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.environments.providers._windows import _check_sandbox_runtime

    fake_windir = tmp_path / "WinNoMfc"
    sys32 = fake_windir / "System32"
    sys32.mkdir(parents=True)
    for dll_name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        (sys32 / dll_name).write_bytes(b"dll")
    monkeypatch.setenv("SYSTEMROOT", str(fake_windir))
    monkeypatch.setenv("WINDIR", str(fake_windir))

    py_base = tmp_path / "pybase"
    base_site = py_base / "Lib" / "site-packages"
    base_site.mkdir(parents=True)
    (py_base / "python.exe").write_bytes(b"py")

    user_site = tmp_path / "AppData" / "Roaming" / "Python" / "Python312" / "site-packages"
    (user_site / "Pythonwin").mkdir(parents=True)
    (user_site / "Pythonwin" / "mfc140u.dll").write_bytes(b"mfc")

    monkeypatch.setattr("fsq_agent.environments.providers._windows.sys.base_prefix", str(py_base))
    monkeypatch.setattr("fsq_agent.environments.providers._windows.sys.prefix", str(py_base))
    monkeypatch.setattr("fsq_agent.environments.providers._windows.sys.path", [str(base_site)])
    monkeypatch.setattr("fsq_agent.environments.providers._windows.site.getsitepackages", lambda: [str(base_site)])
    monkeypatch.setattr("fsq_agent.environments.providers._windows.site.ENABLE_USER_SITE", True)
    monkeypatch.setattr("fsq_agent.environments.providers._windows.site.getusersitepackages", lambda: str(user_site))
    fake_result = type("R", (), {"ready": True, "message": "ok"})()
    fake_provider = type("FakeProvider", (), {"check": staticmethod(lambda: fake_result)})()
    monkeypatch.setattr("fsq_agent.environments.providers._windows.WINDOWS_RUNTIME_PROVIDER", fake_provider)

    fact = _check_sandbox_runtime()
    assert fact.status == "ready"
    assert fact.identifier == "windows_sandbox_runtime"


def test_emit_sandbox_outcome_surfaces_safe_guest_exception_type_without_leaking_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_stderr = (
        "Traceback (most recent call last):\n"
        '  File "C:\\fsq_site\\fsq_agent\\cli\\__main__.py", line 4, in <module>\n'
        "ModuleNotFoundError: No module named 'annotated_types' (host=C:\\Users\\secret_user\\token_xyz)\n"
    )
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda *_a, **_kw: SandboxExecutionOutcome(
            exit_code=1,
            terminal_record=None,
            stderr_text=raw_stderr,
        ),
    )
    json_res = CliRunner().invoke(
        main,
        ["--output", "json", "quick-test", "run", "--platform", "windows", "--goal", "Open Edge", "--sandbox", "wsb"],
    )
    assert json_res.exit_code == 5, json_res.output
    payload = json.loads(json_res.output)
    details = payload["error"]["details"]
    assert details["exception_type"] == "SandboxMissingTerminalRecordError"
    assert details["has_guest_stderr"] is True
    assert details["guest_exception_type"] == "ModuleNotFoundError"
    assert "annotated_types" not in json_res.output
    assert "secret_user" not in json_res.output
    assert "token_xyz" not in json_res.output

    human_res = CliRunner().invoke(
        main,
        ["quick-test", "run", "--platform", "windows", "--goal", "Open Edge", "--sandbox", "wsb"],
    )
    assert human_res.exit_code == 5
    assert "Diagnostic: SandboxMissingTerminalRecordError (ModuleNotFoundError)" in human_res.output
    assert "secret_user" not in human_res.output


def test_emit_sandbox_outcome_normalizes_ntstatus_exit_code_and_preserves_safe_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_stderr = (
        "Traceback (most recent call last):\n"
        '  File "C:\\fsq_site\\fsq_agent\\cli\\__main__.py", line 4, in <module>\n'
        "ModuleNotFoundError: No module named 'annotated_types' (secret=C:\\Users\\alice\\token123)\n"
    )
    # 0xC0000135 STATUS_DLL_NOT_FOUND as signed 32-bit int
    ntstatus_dll_missing = -1073741515
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda *_a, **_kw: SandboxExecutionOutcome(
            exit_code=ntstatus_dll_missing,
            terminal_record=None,
            stderr_text=raw_stderr,
        ),
    )
    json_res = CliRunner().invoke(
        main,
        ["--output", "json", "quick-test", "run", "--platform", "windows", "--goal", "Open Edge", "--sandbox", "wsb"],
    )
    assert json_res.exit_code == 5, json_res.output
    payload = json.loads(json_res.output)
    details = payload["error"]["details"]
    assert details["stage"] == "guest_result"
    assert details["exception_type"] == "SandboxMissingTerminalRecordError"
    assert details["guest_exception_type"] == "ModuleNotFoundError"
    assert details["guest_exit_code"] == ntstatus_dll_missing
    assert details["guest_exit_code_hex"] == "0xC0000135"
    assert details["guest_exit_code_name"] == "STATUS_DLL_NOT_FOUND"
    assert "alice" not in json_res.output
    assert "token123" not in json_res.output

    human_res = CliRunner().invoke(
        main,
        ["quick-test", "run", "--platform", "windows", "--goal", "Open Edge", "--sandbox", "wsb"],
    )
    assert human_res.exit_code == 5
    assert "Code: internal.error (exit 5, internal)" in human_res.output
    assert "Stage: guest_result" in human_res.output
    assert "Guest Exit Code: -1073741515 (0xC0000135, STATUS_DLL_NOT_FOUND)" in human_res.output
    assert "Diagnostic: SandboxMissingTerminalRecordError (ModuleNotFoundError)" in human_res.output
    assert "token123" not in human_res.output


def test_emit_sandbox_outcome_normalizes_non_contract_exit_codes_for_error_and_result_records(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda *_a, **_kw: SandboxExecutionOutcome(
            exit_code=3221225477,  # 0xC0000005 STATUS_ACCESS_VIOLATION
            terminal_record={
                "type": "error",
                "error": {
                    "code": "environment.unavailable",
                    "category": "unavailable",
                    "message": "Sandbox desktop unavailable.",
                },
            },
            stderr_text="",
        ),
    )
    err_res = CliRunner().invoke(
        main,
        ["--output", "json", "quick-test", "run", "--platform", "windows", "--goal", "Open Notepad", "--sandbox", "wsb"],
    )
    assert err_res.exit_code == 4, err_res.output
    err_payload = json.loads(err_res.output)
    assert err_payload["error"]["details"]["guest_exit_code"] == 3221225477
    assert err_payload["error"]["details"]["guest_exit_code_hex"] == "0xC0000005"
    assert err_payload["error"]["details"]["guest_exit_code_name"] == "STATUS_ACCESS_VIOLATION"

    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda *_a, **_kw: SandboxExecutionOutcome(
            exit_code=42,
            terminal_record={
                "type": "result",
                "status": "failed",
                "result": {"status": "failed", "summary": "Assertion failed."},
            },
            stderr_text="",
        ),
    )
    res = CliRunner().invoke(
        main,
        ["--output", "json", "quick-test", "run", "--platform", "windows", "--goal", "Open Notepad", "--sandbox", "wsb"],
    )
    assert res.exit_code == 1, res.output


def test_wsb_command_and_guest_exec_termination_record_windows_exit_codes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _run_wsb_command, _stream_and_collect_guest_result

    fake_wsb = tmp_path / "wsb.exe"
    fake_wsb.write_text("stub", encoding="utf-8")
    hresult_access_denied = -2147024891  # 0x80070005 E_ACCESSDENIED
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._windows_sandbox.subprocess.run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, hresult_access_denied, stdout="", stderr="access denied"),
    )
    with pytest.raises(ApplicationError) as wsb_exc:
        _run_wsb_command(fake_wsb, ["start", "--raw"])
    assert wsb_exc.value.details["stage"] == "start"
    assert wsb_exc.value.details["wsb_exit_code"] == hresult_access_denied
    assert wsb_exc.value.details["wsb_exit_code_hex"] == "0x80070005"
    assert wsb_exc.value.details["wsb_exit_code_name"] == "E_ACCESSDENIED"

    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", lambda *_a, **_kw: (_ for _ in ()).throw(wsb_exc.value))
    human_wsb = CliRunner().invoke(
        main,
        ["quick-test", "run", "--platform", "windows", "--goal", "Open Notepad", "--sandbox", "wsb"],
    )
    assert human_wsb.exit_code == 4
    assert "Code: environment.unavailable (exit 4, unavailable)" in human_wsb.output
    assert "Stage: start" in human_wsb.output
    assert "WSB Exit Code: -2147024891 (0x80070005, E_ACCESSDENIED)" in human_wsb.output

    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "boot_stdout.log").write_text("Traceback (most recent call last):\nImportError: secret path\n", encoding="utf-8")

    class TerminatedProc:
        def poll(self) -> int:
            return -1073741515  # 0xC0000135 STATUS_DLL_NOT_FOUND

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.time.sleep", lambda _s: None)
    with pytest.raises(ApplicationError) as exec_exc:
        _stream_and_collect_guest_result(
            staging_dir=staging,
            exec_proc=TerminatedProc(),  # type: ignore[arg-type]
            host_mount_root=tmp_path,
            guest_mount_root=r"C:\Users\WDAGUtilityAccount\.fsq\quick-test",
            event_callback=None,
            timeout_seconds=10.0,
        )
    assert exec_exc.value.details["stage"] == "guest_exec"
    assert exec_exc.value.details["exec_exit_code"] == -1073741515
    assert exec_exc.value.details["exec_exit_code_hex"] == "0xC0000135"
    assert exec_exc.value.details["exec_exit_code_name"] == "STATUS_DLL_NOT_FOUND"
    assert exec_exc.value.details["bootstrap_exception_type"] == "ImportError"

    # F2: non-exception prefix in bootstrap_error.txt is rejected and falls back to validated boot_stdout.log
    (staging / "bootstrap_error.txt").write_text("secret_token_not_exception: details\n", encoding="utf-8")
    with pytest.raises(ApplicationError) as fallback_exc:
        _stream_and_collect_guest_result(
            staging_dir=staging,
            exec_proc=TerminatedProc(),  # type: ignore[arg-type]
            host_mount_root=tmp_path,
            guest_mount_root=r"C:\Users\WDAGUtilityAccount\.fsq\quick-test",
            event_callback=None,
            timeout_seconds=10.0,
        )
    assert fallback_exc.value.details["bootstrap_exception_type"] == "ImportError"

    # F4: success result with non-contract guest teardown crash normalizes to INTERNAL (5)
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._main.execute_in_windows_sandbox",
        lambda *_a, **_kw: SandboxExecutionOutcome(
            exit_code=-1073741819,  # 0xC0000005 STATUS_ACCESS_VIOLATION
            terminal_record={
                "type": "result",
                "status": "success",
                "result": {"status": "success", "summary": "All steps passed."},
            },
            stderr_text="",
        ),
    )
    crash_res = CliRunner().invoke(
        main,
        ["--output", "json", "quick-test", "run", "--platform", "windows", "--goal", "Open Notepad", "--sandbox", "wsb"],
    )
    assert crash_res.exit_code == 5, crash_res.output
    assert json.loads(crash_res.stdout)["type"] == "result"
    assert crash_res.stderr == ""

    human_crash_res = CliRunner().invoke(
        main,
        ["quick-test", "run", "--platform", "windows", "--goal", "Open Notepad", "--sandbox", "wsb"],
    )
    assert human_crash_res.exit_code == 5, human_crash_res.output
    assert "Guest Exit Code: -1073741819 (0xC0000005, STATUS_ACCESS_VIOLATION) (normalized to exit 5, internal)" in human_crash_res.stderr


def test_wsb_stages_guest_spec_target_options_and_preserves_project_config_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.application.contracts.quick_test import QuickTestSandboxSpec

    user_root = tmp_path / "host_user_fsq"
    save_openai_provider(api_key="sk-real-secret-test-key", model="gpt-4.1", user_config_root=user_root)

    case_file = tmp_path / "replay-win.fsq.yaml"
    case_file.write_text(
        "schemaVersion: fsq.ai-test/v1\nname: WinReplay\nplatform: windows\n---\n- waitMs:\n    duration_ms: 10\n",
        encoding="utf-8",
    )
    app_exe = tmp_path / "build" / "custom.exe"
    app_exe.parent.mkdir(parents=True)
    app_exe.write_bytes(b"MZ")

    fake_wsb = tmp_path / "wsb.exe"
    fake_wsb.write_text("stub", encoding="utf-8")
    fake_py_base, fake_site = _create_fake_python_env(tmp_path, monkeypatch)
    wsb_calls: list[list[str]] = []

    def fake_run_wsb(wsb_executable: Path, args: Sequence[str], *, timeout: float = 60.0, check: bool = True) -> subprocess.CompletedProcess[str]:
        wsb_calls.append(list(args))
        if args[0] == "list":
            return subprocess.CompletedProcess(args, 0, stdout='{"WindowsSandboxEnvironments": []}', stderr="")
        if args[0] == "start":
            return subprocess.CompletedProcess(args, 0, stdout='{"Id": "sandbox-f02-f06"}', stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    setup_exec_cmds: list[list[str]] = []

    def fake_setup_subproc_run(cmd: Sequence[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        setup_exec_cmds.append(list(cmd))
        share_call = next(c for c in wsb_calls if c[0] == "share" and c[c.index("-s") + 1] == r"C:\fsq_sandbox")
        staging = Path(share_call[share_call.index("-f") + 1])
        (staging / "_setup_rc_0.txt").write_text("0\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    class DummyProc:
        def poll(self) -> int | None:
            return 0

        def terminate(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            return 0

    observed_guest_spec: dict[str, object] = {}
    observed_cli_args: list[str] = []

    def fake_popen(args: Sequence[str], **kwargs):
        if "exec" in args and "ExistingLogin" in args:
            share_call = next(c for c in wsb_calls if c[0] == "share" and c[c.index("-s") + 1] == r"C:\fsq_sandbox")
            staging = Path(share_call[share_call.index("-f") + 1])
            guest_spec_file = staging / "_guest_spec.json"
            assert guest_spec_file.is_file()
            observed_guest_spec.update(json.loads(guest_spec_file.read_text(encoding="utf-8")))
            cmd_doc = json.loads((staging / "command.json").read_text(encoding="utf-8"))
            observed_cli_args.extend(cmd_doc["cli_args"])
            (staging / "guest_stdout.jsonl").write_text(
                json.dumps(
                    {
                        "type": "result",
                        "status": "success",
                        "result": {
                            "status": "success",
                            "run_id": "replay-wsb-1",
                            "case_path": rf"C:\fsq_sandbox\case_src\000\{case_file.name}",
                            "resolved_target": {
                                "platform": "windows",
                                "app_path": r"C:\fsq_app\custom.exe",
                                "source": "cli",
                                "launch_args": ["--flag=1"],
                                "window_title_re": "^Custom.*",
                            },
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (staging / "exit_code.txt").write_text("0", encoding="utf-8")
            (staging / "done.marker").write_text("done\n", encoding="utf-8")
        return DummyProc()

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.sys.platform", "win32")
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._resolve_wsb_executable", lambda: fake_wsb)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.slot_lock", nullcontext)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._discover_python_mounts", lambda: (fake_py_base, fake_site, None))
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._run_wsb_command", fake_run_wsb)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.subprocess.run", fake_setup_subproc_run)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._find_sandbox_client_hwnd", lambda: 456)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._send_window_to_bottom_restore_foreground", lambda hwnd, fg: None)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.subprocess.Popen", fake_popen)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._stop_sandbox_instance", lambda wsb, sid: None)

    outcome = execute_in_windows_sandbox(
        SandboxCommandSpec(
            kind="quick_test_replay",
            current_directory=tmp_path,
            output_format="json",
            non_interactive=True,
            case_path=case_file,
            app="build/custom.exe",
            app_source="project_config",
            launch_args=("--flag=1",),
            window_title_re="^Custom.*",
            sandbox_spec=QuickTestSandboxSpec(backend="wsb", setup=["echo ready"]),
            user_config_root=user_root,
        )
    )
    assert outcome.exit_code == 0
    assert len(setup_exec_cmds) == 1
    setup_cmd = setup_exec_cmds[0]
    assert setup_cmd == [
        str(fake_wsb),
        "exec",
        "--id",
        "sandbox-f02-f06",
        "-r",
        "ExistingLogin",
        "-c",
        r"cmd.exe /d /c C:\fsq_sandbox\_setup_cmd_0.cmd",
        "--raw",
    ]
    assert "-d" not in setup_cmd
    assert observed_guest_spec == {"target": {"launch_args": ["--flag=1"], "window_title_re": "^Custom.*"}}
    assert "--spec" in observed_cli_args
    assert observed_cli_args[observed_cli_args.index("--spec") + 1] == r"C:\fsq_sandbox\_guest_spec.json"
    assert outcome.terminal_record is not None
    resolved_target = outcome.terminal_record["result"]["resolved_target"]
    assert resolved_target["source"] == "project_config"
    assert resolved_target["app_path"] == str(app_exe.resolve())


def test_wsb_prestages_setup_scripts_before_share_without_recreating_on_exec(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import (
        _run_sandbox_setup_commands,
        _write_sandbox_setup_scripts,
    )
    from fsq_agent.application.contracts.quick_test import QuickTestSandboxSpec

    unit_staging = tmp_path / "unit_staging"
    unit_staging.mkdir()
    _write_sandbox_setup_scripts(unit_staging, ["echo one", "echo two"])
    assert (unit_staging / "_setup_inner_0.cmd").read_bytes() == b"@echo off\r\necho one\r\n"
    assert (unit_staging / "_setup_inner_1.cmd").read_bytes() == b"@echo off\r\necho two\r\n"
    assert (unit_staging / "_setup_cmd_0.cmd").is_file()
    assert (unit_staging / "_setup_cmd_1.cmd").is_file()

    # Partial staging (missing wrapper) auto-heals when _run_sandbox_setup_commands is called directly
    partial_staging = tmp_path / "partial_staging"
    partial_staging.mkdir()
    (partial_staging / "_setup_inner_0.cmd").write_bytes(b"@echo off\r\necho stale\r\n")
    wsb_stub = tmp_path / "wsb.exe"
    wsb_stub.write_text("stub", encoding="utf-8")
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._windows_sandbox.subprocess.run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout='{"ExitCode": 0}\n', stderr=""),
    )
    _run_sandbox_setup_commands(
        wsb_stub,
        sandbox_id="sb-partial",
        commands=["echo healed"],
        timeout_seconds=10,
        staging_dir=partial_staging,
    )
    assert (partial_staging / "_setup_inner_0.cmd").read_bytes() == b"@echo off\r\necho healed\r\n"
    assert (partial_staging / "_setup_cmd_0.cmd").is_file()

    # Full execute_in_windows_sandbox flow: scripts exist BEFORE start & share, and are NOT unlinked/rewritten before exec
    user_root = tmp_path / "host_user_fsq"
    save_openai_provider(api_key="sk-real-secret-test-key", model="gpt-4.1", user_config_root=user_root)
    fake_py_base, fake_site = _create_fake_python_env(tmp_path, monkeypatch)

    events_timeline: list[str] = []
    staged_before_share_snapshot: dict[str, bytes] = {}
    post_share_mutations: list[str] = []
    shared_staging_holder: list[Path] = []

    orig_unlink = Path.unlink
    orig_write_bytes = Path.write_bytes

    def spy_unlink(self: Path, *args, **kwargs) -> None:
        if shared_staging_holder and self.parent == shared_staging_holder[0] and self.name.startswith(("_setup_inner_", "_setup_cmd_")):
            post_share_mutations.append(f"unlink:{self.name}")
        return orig_unlink(self, *args, **kwargs)

    def spy_write_bytes(self: Path, data: bytes) -> int:
        if shared_staging_holder and self.parent == shared_staging_holder[0] and self.name.startswith(("_setup_inner_", "_setup_cmd_")):
            post_share_mutations.append(f"write_bytes:{self.name}")
        return orig_write_bytes(self, data)

    monkeypatch.setattr(Path, "unlink", spy_unlink)
    monkeypatch.setattr(Path, "write_bytes", spy_write_bytes)

    def fake_run_wsb(wsb_executable: Path, args: Sequence[str], *, timeout: float = 60.0, check: bool = True) -> subprocess.CompletedProcess[str]:
        verb = args[0]
        if verb == "list":
            return subprocess.CompletedProcess(args, 0, stdout='{"WindowsSandboxEnvironments": []}', stderr="")
        if verb == "start":
            events_timeline.append("start")
            return subprocess.CompletedProcess(args, 0, stdout='{"Id": "sandbox-prestage-1"}', stderr="")
        if verb == "share" and "-s" in args and args[args.index("-s") + 1] == r"C:\fsq_sandbox":
            events_timeline.append("share_staging")
            staging = Path(args[args.index("-f") + 1])
            for name in ("_setup_inner_0.cmd", "_setup_cmd_0.cmd", "_setup_inner_1.cmd", "_setup_cmd_1.cmd"):
                target = staging / name
                assert target.is_file(), f"{name} must be staged before wsb share"
                staged_before_share_snapshot[name] = target.read_bytes()
            shared_staging_holder.append(staging)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    def fake_setup_exec(cmd: Sequence[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        events_timeline.append(f"setup_exec:{cmd[cmd.index('-c') + 1]}")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"ExitCode": 0}\n', stderr="")

    class DummyProc:
        def poll(self) -> int | None:
            return 0

        def terminate(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            return 0

    def fake_popen(args: Sequence[str], **_kwargs):
        if "exec" in args and "ExistingLogin" in args:
            staging = shared_staging_holder[0]
            (staging / "guest_stdout.jsonl").write_text(
                json.dumps({"type": "result", "status": "success", "result": {"status": "success", "run_id": "r-prestage"}}) + "\n",
                encoding="utf-8",
            )
            (staging / "exit_code.txt").write_text("0", encoding="utf-8")
            (staging / "done.marker").write_text("done\n", encoding="utf-8")
        return DummyProc()

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.sys.platform", "win32")
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._resolve_wsb_executable", lambda: wsb_stub)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.slot_lock", nullcontext)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._discover_python_mounts", lambda: (fake_py_base, fake_site, None))
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._run_wsb_command", fake_run_wsb)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.subprocess.run", fake_setup_exec)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._find_sandbox_client_hwnd", lambda: 789)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._send_window_to_bottom_restore_foreground", lambda hwnd, fg: None)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.subprocess.Popen", fake_popen)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox._stop_sandbox_instance", lambda wsb, sid: None)

    outcome = execute_in_windows_sandbox(
        SandboxCommandSpec(
            kind="quick_test_run",
            current_directory=tmp_path,
            output_format="json",
            non_interactive=True,
            goal="Verify prestage",
            sandbox_spec=QuickTestSandboxSpec(backend="wsb", setup=["echo alpha", "echo beta"]),
            user_config_root=user_root,
        )
    )
    assert outcome.exit_code == 0
    assert events_timeline == [
        "start",
        "share_staging",
        r"setup_exec:cmd.exe /d /c C:\fsq_sandbox\_setup_cmd_0.cmd",
        r"setup_exec:cmd.exe /d /c C:\fsq_sandbox\_setup_cmd_1.cmd",
    ]
    assert staged_before_share_snapshot["_setup_inner_0.cmd"] == b"@echo off\r\necho alpha\r\n"
    assert staged_before_share_snapshot["_setup_inner_1.cmd"] == b"@echo off\r\necho beta\r\n"
    assert post_share_mutations == []


def test_wsb_setup_commands_waits_briefly_for_vsmb_stderr_flush_on_nonzero_raw_exit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import (
        _run_sandbox_setup_commands,
        _write_sandbox_setup_scripts,
    )

    wsb_stub = tmp_path / "wsb.exe"
    wsb_stub.write_text("stub", encoding="utf-8")

    # 1. Delayed VSMB flush: rc appears on sleep #1, stderr flushes on sleep #2
    staging_delayed = tmp_path / "staging_delayed"
    staging_delayed.mkdir()
    _write_sandbox_setup_scripts(staging_delayed, ["echo guest_setup_failure_marker 1>&2 & exit /b 7"])

    def fake_real_subproc_delayed(cmd: Sequence[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout='{\n  "ExitCode": 7\n}\n', stderr="")

    fake_real_subproc_delayed.__module__ = "subprocess"
    sleep_delays: list[float] = []

    def fake_sleep_delayed(seconds: float) -> None:
        sleep_delays.append(seconds)
        if len(sleep_delays) == 1:
            (staging_delayed / "_setup_stderr_0.log").write_text("", encoding="utf-8")
            (staging_delayed / "_setup_rc_0.txt").write_text("7\n", encoding="utf-8")
        elif len(sleep_delays) == 2:
            (staging_delayed / "_setup_stderr_0.log").write_text(
                "guest_setup_failure_marker api_key=FLUSH_SECRET_321\n",
                encoding="utf-8",
            )

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.subprocess.run", fake_real_subproc_delayed)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.time.sleep", fake_sleep_delayed)

    with pytest.raises(ApplicationError) as delayed_exc:
        _run_sandbox_setup_commands(
            wsb_stub,
            sandbox_id="sb-vsmb-flush",
            commands=["echo guest_setup_failure_marker 1>&2 & exit /b 7"],
            timeout_seconds=10,
            staging_dir=staging_delayed,
        )
    assert sleep_delays == [0.05, 0.05]
    assert delayed_exc.value.details["stage"] == "sandbox_setup"
    assert delayed_exc.value.details["reason"] == "setup_failed"
    assert delayed_exc.value.details["exit_code"] == 7
    assert "guest_setup_failure_marker" in str(delayed_exc.value.details["stderr_excerpt"])
    assert "FLUSH_SECRET_321" not in str(delayed_exc.value.details["stderr_excerpt"])
    assert "[REDACTED]" in str(delayed_exc.value.details["stderr_excerpt"])

    # 2. Bounded VSMB wait when failing command never writes stderr/rc files (<= 0.5s total)
    staging_empty = tmp_path / "staging_empty"
    staging_empty.mkdir()
    _write_sandbox_setup_scripts(staging_empty, ["exit /b 1"])

    def fake_real_subproc_empty(cmd: Sequence[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout='{\n  "ExitCode": 1\n}\n', stderr="")

    fake_real_subproc_empty.__module__ = "subprocess"
    bounded_sleeps: list[float] = []
    fake_clock = [200.0]

    def fake_monotonic() -> float:
        return fake_clock[0]

    def fake_sleep_bounded(seconds: float) -> None:
        bounded_sleeps.append(seconds)
        fake_clock[0] += seconds

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.subprocess.run", fake_real_subproc_empty)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.time.monotonic", fake_monotonic)
    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.time.sleep", fake_sleep_bounded)

    with pytest.raises(ApplicationError) as empty_exc:
        _run_sandbox_setup_commands(
            wsb_stub,
            sandbox_id="sb-vsmb-empty",
            commands=["exit /b 1"],
            timeout_seconds=10,
            staging_dir=staging_empty,
        )
    assert 1 <= len(bounded_sleeps) <= 10
    assert sum(bounded_sleeps) <= 0.5 + 1e-9
    assert empty_exc.value.details["exit_code"] == 1


def test_wsb_client_window_sizing_clamps_to_work_area_and_minimizes_without_activation(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.adapters.cli import _windows_sandbox as wsb_mod

    calls: list[tuple[str, tuple[object, ...]]] = []

    class _FakeUser32:
        def SystemParametersInfoW(self, action: int, _param: int, rect_ptr: object, _winini: int) -> int:
            assert action == wsb_mod._SPI_GETWORKAREA
            rect = rect_ptr._obj  # type: ignore[attr-defined]
            rect.left = 10
            rect.top = 20
            rect.right = 1376
            rect.bottom = 788
            return 1

        def SetWindowPos(self, hwnd: int, insert_after: int, x: int, y: int, cx: int, cy: int, flags: int) -> int:
            calls.append(("SetWindowPos", (hwnd, insert_after, x, y, cx, cy, flags)))
            return 1

        def SetForegroundWindow(self, hwnd: int) -> int:
            calls.append(("SetForegroundWindow", (hwnd,)))
            return 1

        def ShowWindowAsync(self, hwnd: int, cmd: int) -> int:
            calls.append(("ShowWindowAsync", (hwnd, cmd)))
            return 1

        def IsHungAppWindow(self, _hwnd: int) -> int:
            return 0

    fake_windll = SimpleNamespace(user32=_FakeUser32())
    monkeypatch.setattr(wsb_mod.os, "name", "nt")
    monkeypatch.setattr(wsb_mod.ctypes, "windll", fake_windll, raising=False)
    monkeypatch.setattr(wsb_mod, "_find_sandbox_client_hwnd", lambda: 777)

    assert wsb_mod._sandbox_client_target_rect() == (10, 20, 1366, 768)

    wsb_mod._send_window_to_bottom_restore_foreground(777, 999)
    wsb_mod._minimize_sandbox_client_window()

    assert calls == [
        ("SetWindowPos", (777, wsb_mod._HWND_BOTTOM, 10, 20, 1366, 768, wsb_mod._SWP_NOACTIVATE | wsb_mod._SWP_ASYNCWINDOWPOS)),
        ("SetForegroundWindow", (999,)),
        ("ShowWindowAsync", (777, wsb_mod._SW_SHOWMINNOACTIVE)),
    ]


def test_wsb_client_window_helpers_skip_hung_windows_and_preexisting_pids(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.adapters.cli import _windows_sandbox as wsb_mod

    calls: list[tuple[str, tuple[object, ...]]] = []

    class _HungAwareUser32:
        def IsWindowVisible(self, _hwnd: int) -> int:
            return 1

        def GetWindowThreadProcessId(self, hwnd: int, pid_ptr: object) -> int:
            pid_ptr._obj.value = {101: 1111, 202: 2222, 303: 3333}[hwnd]  # type: ignore[attr-defined]
            return 1

        def IsHungAppWindow(self, hwnd: int) -> int:
            return 1 if hwnd == 101 else 0

        def EnumWindows(self, callback: object, _lparam: int) -> int:
            for hwnd in (101, 202, 303):
                if not callback(hwnd, 0):  # type: ignore[operator]
                    break
            return 1

        def SetWindowPos(self, *args: object) -> int:
            calls.append(("SetWindowPos", args))
            return 1

        def SetForegroundWindow(self, hwnd: int) -> int:
            calls.append(("SetForegroundWindow", (hwnd,)))
            return 1

        def ShowWindowAsync(self, hwnd: int, cmd: int) -> int:
            calls.append(("ShowWindowAsync", (hwnd, cmd)))
            return 1

    monkeypatch.setattr(wsb_mod.os, "name", "nt")
    monkeypatch.setattr(wsb_mod.ctypes, "windll", SimpleNamespace(user32=_HungAwareUser32()), raising=False)
    monkeypatch.setattr(wsb_mod.ctypes, "WINFUNCTYPE", lambda *types: lambda fn: fn, raising=False)
    monkeypatch.setattr(wsb_mod, "_find_sandbox_client_pids", lambda: {1111, 2222, 3333})

    # Hung window (hwnd 101 / pid 1111) is skipped; responsive hwnd 202 is selected.
    assert wsb_mod._find_sandbox_client_hwnd() == 202
    # Pre-existing PIDs are excluded so a newly spawned client window is selected.
    assert wsb_mod._find_sandbox_client_hwnd(exclude_pids={1111, 2222}) == 303
    # Direct calls against a hung hwnd no-op without blocking Win32 calls.
    wsb_mod._send_window_to_bottom_restore_foreground(101, 999)
    monkeypatch.setattr(wsb_mod, "_find_sandbox_client_hwnd", lambda: 101)
    wsb_mod._minimize_sandbox_client_window()
    assert calls == []


def test_wsb_client_window_sizing_uses_default_1600x1000_on_large_display(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from fsq_agent.adapters.cli import _windows_sandbox as wsb_mod

    class _LargeUser32:
        def SystemParametersInfoW(self, _action: int, _param: int, rect_ptr: object, _winini: int) -> int:
            rect = rect_ptr._obj  # type: ignore[attr-defined]
            rect.left = 0
            rect.top = 0
            rect.right = 2560
            rect.bottom = 1400
            return 1

    monkeypatch.setattr(wsb_mod.os, "name", "nt")
    monkeypatch.setattr(wsb_mod.ctypes, "windll", SimpleNamespace(user32=_LargeUser32()), raising=False)
    assert wsb_mod._sandbox_client_target_rect() == (0, 0, 1600, 1000)


def test_wsb_explore_stages_isolated_knowledge_and_strict_replay_skips_it(tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import (
        SandboxCommandSpec,
        _resolve_explore_knowledge_project_root,
        _stage_sandbox_files,
    )
    from fsq_agent.application import ApplicationErrorCode

    project_root = tmp_path / "repo"
    knowledge = project_root / "fsq-tests" / "knowledge"
    (knowledge / "windows" / "pages").mkdir(parents=True)
    (knowledge / "web" / "pages").mkdir(parents=True)
    (knowledge / "project.md").write_text("# Global", encoding="utf-8")
    (knowledge / "windows" / "index.md").write_text("# Win Index", encoding="utf-8")
    (knowledge / "windows" / "pages" / "settings.md").write_text("# Win Settings", encoding="utf-8")
    (knowledge / "web" / "pages" / "home.md").write_text("# Web Home", encoding="utf-8")

    create_spec = SandboxCommandSpec(kind="case_create", current_directory=project_root, project_root=project_root, output_format="json", non_interactive=True)
    replay_spec = SandboxCommandSpec(kind="case_test", current_directory=project_root, project_root=project_root, output_format="json", non_interactive=True)
    assert _resolve_explore_knowledge_project_root(create_spec) == project_root
    assert _resolve_explore_knowledge_project_root(replay_spec) is None

    staging = tmp_path / "staging"
    staging.mkdir()
    _stage_sandbox_files(
        staging_dir=staging,
        guest_cwd=r"C:\fsq_sandbox",
        guest_cli_args=["case", "create"],
        include_package_root=False,
        sandbox_reused=True,
        knowledge_project_root=project_root,
    )
    assert (staging / "fsq-tests" / "knowledge" / "project.md").read_text(encoding="utf-8") == "# Global"
    assert (staging / "fsq-tests" / "knowledge" / "windows" / "index.md").read_text(encoding="utf-8") == "# Win Index"
    assert (staging / "fsq-tests" / "knowledge" / "windows" / "pages" / "settings.md").read_text(encoding="utf-8") == "# Win Settings"
    assert not (staging / "fsq-tests" / "knowledge" / "web").exists()

    # Strict replay staging does not copy knowledge.
    staging_replay = tmp_path / "staging_replay"
    staging_replay.mkdir()
    _stage_sandbox_files(
        staging_dir=staging_replay,
        guest_cwd=r"C:\fsq_sandbox",
        guest_cli_args=["case", "test"],
        include_package_root=False,
        sandbox_reused=True,
        knowledge_project_root=_resolve_explore_knowledge_project_root(replay_spec),
    )
    assert not (staging_replay / "fsq-tests").exists()

    # Escaping symlink inside windows/pages is rejected.
    outside_secret = tmp_path / "outside.md"
    outside_secret.write_text("secret", encoding="utf-8")
    try:
        (knowledge / "windows" / "pages" / "escape.md").symlink_to(outside_secret)
    except OSError:
        return
    staging_bad = tmp_path / "staging_bad"
    staging_bad.mkdir()
    with pytest.raises(ApplicationError) as exc_info:
        _stage_sandbox_files(
            staging_dir=staging_bad,
            guest_cwd=r"C:\fsq_sandbox",
            guest_cli_args=["case", "create"],
            include_package_root=False,
            sandbox_reused=True,
            knowledge_project_root=project_root,
        )
    assert exc_info.value.code == ApplicationErrorCode.CONFIGURATION_INVALID

    # Non-directory fsq-tests and non-directory platform knowledge dir are rejected.
    bad_root = tmp_path / "bad_repo"
    bad_root.mkdir()
    (bad_root / "fsq-tests").write_text("not a dir", encoding="utf-8")
    staging_bad_root = tmp_path / "staging_bad_root"
    staging_bad_root.mkdir()
    with pytest.raises(ApplicationError) as bad_root_err:
        _stage_sandbox_files(
            staging_dir=staging_bad_root,
            guest_cwd=r"C:\fsq_sandbox",
            guest_cli_args=["case", "create"],
            include_package_root=False,
            sandbox_reused=True,
            knowledge_project_root=bad_root,
        )
    assert bad_root_err.value.code == ApplicationErrorCode.CONFIGURATION_INVALID

    bad_plat_root = tmp_path / "bad_plat_repo"
    (bad_plat_root / "fsq-tests" / "knowledge").mkdir(parents=True)
    (bad_plat_root / "fsq-tests" / "knowledge" / "windows").write_text("not a dir", encoding="utf-8")
    staging_bad_plat = tmp_path / "staging_bad_plat"
    staging_bad_plat.mkdir()
    with pytest.raises(ApplicationError) as bad_plat_err:
        _stage_sandbox_files(
            staging_dir=staging_bad_plat,
            guest_cwd=r"C:\fsq_sandbox",
            guest_cli_args=["case", "create"],
            include_package_root=False,
            sandbox_reused=True,
            knowledge_project_root=bad_plat_root,
        )
    assert bad_plat_err.value.code == ApplicationErrorCode.CONFIGURATION_INVALID


def test_guest_provider_snapshot_syncs_gh_cli_and_stamps_only_guest_copy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _prepare_guest_user_config_snapshot
    from fsq_agent.config import activate_github_copilot_provider

    host_root = tmp_path / "host_fsq"
    activate_github_copilot_provider(
        model="gpt-6.2-sol",
        github_token={"access_token": "gho_old", "auth_source": "gh_cli"},
        provider_token={"token": "gho_old", "plan": "enterprise", "auth_mode": "direct_bearer", "auth_source": "gh_cli"},
        auth_mode="gh_cli",
        user_config_root=host_root,
    )

    fresh_val = f"gho_{'fresh'}"

    class _FakeSession:
        def close_sync(self) -> None:
            return None

    def fake_refresh(settings):
        activate_github_copilot_provider(
            model="gpt-5.4",
            github_token={"access_token": fresh_val, "auth_source": "gh_cli"},
            provider_token={"token": fresh_val, "plan": "individual", "auth_mode": "direct_bearer", "auth_source": "gh_cli"},
            auth_mode="gh_cli",
            user_config_root=settings.agent_runtime.user_config_root,
        )
        return _FakeSession()

    monkeypatch.setattr("fsq_agent.adapters.cli._windows_sandbox.refresh_model_provider_session", fake_refresh)
    snapshot = tmp_path / "snapshot"
    _prepare_guest_user_config_snapshot(host_user_root=host_root, snapshot_dir=snapshot, require_provider=True)

    assert load_user_provider_config(snapshot).provider.model == "gpt-5.4"
    guest_token = json.loads((snapshot / "auth" / "github-copilot-provider-token.json").read_text(encoding="utf-8"))
    host_token = json.loads((host_root / "auth" / "github-copilot-provider-token.json").read_text(encoding="utf-8"))
    assert guest_token["token"] == fresh_val
    assert guest_token["sandbox_snapshot"] is True
    assert "sandbox_snapshot" not in host_token


def test_guest_provider_snapshot_handles_unavailable_gh_cli_by_requirement(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _prepare_guest_user_config_snapshot
    from fsq_agent.config import activate_github_copilot_provider
    from fsq_agent.models import ConfigurationError

    host_root = tmp_path / "host_fsq"
    activate_github_copilot_provider(
        model="gpt-5.4",
        github_token={"access_token": "gho_stale", "auth_source": "gh_cli"},
        provider_token={"token": "gho_stale", "plan": "enterprise", "auth_mode": "direct_bearer", "auth_source": "gh_cli"},
        auth_mode="gh_cli",
        user_config_root=host_root,
    )
    monkeypatch.setattr(
        "fsq_agent.adapters.cli._windows_sandbox.refresh_model_provider_session",
        lambda _settings: (_ for _ in ()).throw(
            ConfigurationError("GitHub CLI authentication is required.", context={"provider": "github_copilot", "auth_source": "gh_cli", "reason": "authentication"})
        ),
    )

    with pytest.raises(ApplicationError) as exc_info:
        _prepare_guest_user_config_snapshot(host_user_root=host_root, snapshot_dir=tmp_path / "snap_req", require_provider=True)
    assert exc_info.value.code.value == "provider.unavailable"

    snap_strict = tmp_path / "snap_strict"
    _prepare_guest_user_config_snapshot(host_user_root=host_root, snapshot_dir=snap_strict, require_provider=False)
    assert not (snap_strict / "auth" / "github-copilot-provider-token.json").exists()


@pytest.mark.parametrize("kind", ["case_create", "case_test"])
def test_execute_in_windows_sandbox_rejects_azure_credential_mode_before_wsb_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kind: str,
) -> None:
    from fsq_agent.adapters.cli import _windows_sandbox as wsb_mod
    from fsq_agent.application import ApplicationErrorCode
    from fsq_agent.config import save_azure_openai_provider

    host_root = tmp_path / "host_fsq"
    save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="cred-deploy",
        auth_mode="credential",
        user_config_root=host_root,
    )
    monkeypatch.setattr(wsb_mod, "_require_wsb_executable", lambda: pytest.fail("Must reject Azure credential mode before locating WSB executable"))
    monkeypatch.setattr(wsb_mod, "slot_lock", lambda: pytest.fail("Must reject Azure credential mode before acquiring WSB slot lock"))
    monkeypatch.setattr(wsb_mod, "_prepare_guest_user_config_snapshot", lambda **_kwargs: pytest.fail("Must reject Azure credential mode before staging snapshot"))

    spec = SandboxCommandSpec(
        kind=kind,
        current_directory=tmp_path,
        output_format="json",
        non_interactive=True,
        goal="Verify heading" if kind == "case_create" else None,
        case_paths=(tmp_path / "sample.fsq.yaml",) if kind == "case_test" else (),
        user_config_root=host_root,
    )
    with pytest.raises(ApplicationError) as exc_info:
        execute_in_windows_sandbox(spec)

    assert exc_info.value.code == ApplicationErrorCode.CONFIGURATION_INVALID
    assert exc_info.value.details == {"provider": "azure_openai", "auth_mode": "credential", "sandbox": "wsb"}
    assert "Windows Sandbox" in exc_info.value.message


@pytest.mark.parametrize("require_provider", [True, False])
def test_guest_provider_snapshot_rejects_azure_credential_mode_for_explore_and_strict(tmp_path: Path, require_provider: bool) -> None:
    from fsq_agent.adapters.cli._windows_sandbox import _prepare_guest_user_config_snapshot
    from fsq_agent.application import ApplicationErrorCode
    from fsq_agent.config import save_azure_openai_provider

    host_root = tmp_path / "host_fsq"
    save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="cred-deploy",
        auth_mode="credential",
        user_config_root=host_root,
    )

    with pytest.raises(ApplicationError) as exc_info:
        _prepare_guest_user_config_snapshot(host_user_root=host_root, snapshot_dir=tmp_path / "snap", require_provider=require_provider)

    assert exc_info.value.code == ApplicationErrorCode.CONFIGURATION_INVALID
    assert exc_info.value.details == {"provider": "azure_openai", "auth_mode": "credential", "sandbox": "wsb"}
    assert "Windows Sandbox" in exc_info.value.message


def _setup_disposable_boot_mocks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[SandboxCommandSpec, list[tuple[object, ...]]]:
    from contextlib import nullcontext

    from fsq_agent.adapters.cli import _windows_sandbox as runner

    events: list[tuple[object, ...]] = []
    monkeypatch.setattr(runner, "_reject_unsupported_wsb_provider", lambda _root: None)
    monkeypatch.setattr(runner, "_require_wsb_executable", lambda: tmp_path / "wsb.exe")
    monkeypatch.setattr(runner, "slot_lock", nullcontext)
    monkeypatch.setattr(runner, "_ensure_no_running_sandboxes", lambda _wsb: None)
    monkeypatch.setattr(runner, "_wsb_slot", lambda _root, _wsb: type("_Slot", (), {"validate_mounts": staticmethod(lambda _m: None)})())
    monkeypatch.setattr(runner, "resolve_sandbox_mounts_and_guest_app", lambda **_kw: ((), None, []))
    monkeypatch.setattr(runner, "_discover_python_mounts", lambda: (tmp_path / "py", (tmp_path / "site",), None))
    monkeypatch.setattr(runner, "_build_guest_cli_args", lambda _spec, **_kw: ([], ["--version"]))
    monkeypatch.setattr(runner, "_prepare_guest_user_config_snapshot", lambda **_kw: None)
    monkeypatch.setattr(runner, "_stage_sandbox_files", lambda **_kw: None)
    monkeypatch.setattr(runner, "_stage_guest_target_spec", lambda _spec, _dir: None)
    monkeypatch.setattr(runner, "_share_sandbox_folders", lambda _wsb, **kw: events.append(("share", kw["sandbox_id"])))
    monkeypatch.setattr(runner, "_minimize_sandbox_client_window", lambda: events.append(("minimize",)))
    monkeypatch.setattr(runner, "_run_wsb_command", lambda _wsb, args, **_kw: events.append(("wsb_cmd", args[0], args[2] if len(args) > 2 else None)))
    monkeypatch.setattr(runner, "_stop_sandbox_instance", lambda _wsb, sid: events.append(("stop", sid)))
    monkeypatch.setattr(runner, "_terminate_process_safely", lambda proc, **_kw: events.append(("terminate", proc)) if proc is not None else None)
    monkeypatch.setattr(runner, "_project_guest_result", lambda _spec, _rec: None)
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: events.append(("sleep", seconds)))

    class _FakeProc:
        def __init__(self, label: str) -> None:
            self.label = label

        def __repr__(self) -> str:
            return f"FakeProc({self.label})"

    monkeypatch.setattr(
        runner,
        "_connect_and_background_sandbox_window",
        lambda _wsb, *, sandbox_id: (events.append(("connect", sandbox_id)), _FakeProc(f"connect-{sandbox_id}"))[1],
    )
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *_a, **_kw: (events.append(("user_run",)), _FakeProc("exec"))[1])
    monkeypatch.setattr(
        runner,
        "_stream_and_collect_guest_result",
        lambda **_kw: (0, {"type": "result", "status": "success", "result": {}}, ""),
    )
    spec = SandboxCommandSpec(
        kind="case_test",
        current_directory=tmp_path,
        output_format="json",
        non_interactive=True,
        case_paths=(tmp_path / "sample.fsq.yaml",),
        user_config_root=tmp_path / "host_fsq",
    )
    return spec, events


def test_disposable_sandbox_boot_retries_once_on_transient_error_and_succeeds(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli import _windows_sandbox as runner

    spec, events = _setup_disposable_boot_mocks(monkeypatch, tmp_path)
    start_calls = 0

    def _start(_wsb: Path, *, mounts: object) -> str:
        nonlocal start_calls
        start_calls += 1
        sid = f"wsb-{start_calls}"
        events.append(("start", sid))
        return sid

    login_calls = 0

    def _wait_login(_wsb: Path, *, sandbox_id: str) -> None:
        nonlocal login_calls
        login_calls += 1
        events.append(("login", sandbox_id))
        if login_calls == 1:
            raise runner._sandbox_unavailable("ExistingLogin timed out", "Retry", details={"stage": "existing_login"})

    monkeypatch.setattr(runner, "_start_sandbox_instance", _start)
    monkeypatch.setattr(runner, "_wait_for_existing_login_session", _wait_login)

    outcome = execute_in_windows_sandbox(spec)
    assert outcome.exit_code == 0
    assert start_calls == 2
    assert ("stop", "wsb-1") in events
    assert ("sleep", 2.0) in events
    assert events.count(("user_run",)) == 1
    assert ("stop", "wsb-2") in events


def test_disposable_sandbox_boot_does_not_retry_unmanaged_wsb_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli import _windows_sandbox as runner

    spec, events = _setup_disposable_boot_mocks(monkeypatch, tmp_path)

    def _unmanaged_running(_wsb: Path) -> None:
        raise runner._sandbox_unavailable(
            "Another Windows Sandbox instance is already running.",
            "Stop it first.",
            details={"running_count": 1},
        )

    start_calls = 0

    def _start(_wsb: Path, *, mounts: object) -> str:
        nonlocal start_calls
        start_calls += 1
        return f"wsb-{start_calls}"

    monkeypatch.setattr(runner, "_ensure_no_running_sandboxes", _unmanaged_running)
    monkeypatch.setattr(runner, "_start_sandbox_instance", _start)

    with pytest.raises(ApplicationError, match="Another Windows Sandbox instance is already running"):
        execute_in_windows_sandbox(spec)

    assert start_calls == 0
    assert ("sleep", 2.0) not in events


def test_disposable_sandbox_boot_propagates_error_after_second_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fsq_agent.adapters.cli import _windows_sandbox as runner

    spec, events = _setup_disposable_boot_mocks(monkeypatch, tmp_path)
    start_calls = 0

    def _start(_wsb: Path, *, mounts: object) -> str:
        nonlocal start_calls
        start_calls += 1
        sid = f"wsb-fail-{start_calls}"
        events.append(("start", sid))
        return sid

    def _connect(_wsb: Path, *, sandbox_id: str) -> object:
        events.append(("connect", sandbox_id))
        raise runner._sandbox_unavailable("Connect failed", "Retry", details={"stage": "connect"})

    monkeypatch.setattr(runner, "_start_sandbox_instance", _start)
    monkeypatch.setattr(runner, "_connect_and_background_sandbox_window", _connect)

    with pytest.raises(ApplicationError, match="Connect failed"):
        execute_in_windows_sandbox(spec)

    assert start_calls == 2
    assert ("stop", "wsb-fail-1") in events
    assert ("stop", "wsb-fail-2") in events
    assert events.count(("sleep", 2.0)) == 1
    assert ("user_run",) not in events


def test_render_guest_project_config_round_trips_case_lifecycle_and_launch_args(tmp_path: Path) -> None:
    host_root = tmp_path / "host_project"
    host_root.mkdir()
    (host_root / "fsq.yaml").write_text(
        yaml.safe_dump(
            {
                "windows": {
                    "app": "edge",
                    "sandbox": "wsb",
                    "isolation": "clean",
                    "launchArgs": ["--disable-features=EdgeFirstRun", "--no-first-run"],
                    "caseLifecycle": {
                        "onCaseStart": [
                            {"runCase": "@hooks/windows/launch_clean_edge.fsq.yaml"},
                            {"runShell": "fsq-tests/scripts/prepare.ps1", "timeoutSec": 45},
                        ],
                        "onCaseComplete": [
                            {"runCase": "@hooks/windows/cleanup_edge.fsq.yaml", "timeoutSec": 30.5},
                            {"runShell": "echo cleanup"},
                        ],
                    },
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    host_cfg = load_project_config(host_root)
    assert host_cfg is not None
    assert host_cfg.windows is not None

    rendered = _render_guest_project_config(host_root)
    assert "action_name" not in rendered
    assert "actions:" not in rendered

    guest_root = tmp_path / "guest_staging"
    guest_root.mkdir()
    (guest_root / "fsq.yaml").write_text(rendered, encoding="utf-8")

    guest_cfg = load_project_config(guest_root)
    assert guest_cfg is not None
    assert guest_cfg.windows is not None
    assert guest_cfg.windows.app is None
    assert guest_cfg.windows.sandbox is None
    assert guest_cfg.windows.isolation == "clean"
    assert guest_cfg.windows.launch_args == ["--disable-features=EdgeFirstRun", "--no-first-run"]
    assert guest_cfg.windows.case_lifecycle == host_cfg.windows.case_lifecycle
    assert guest_cfg.windows.case_lifecycle is not None
    assert [(a.action_name, a.value) for h in guest_cfg.windows.case_lifecycle.on_case_start for a in h.actions] == [
        ("runCase", "@hooks/windows/launch_clean_edge.fsq.yaml"),
        ("runShell", "fsq-tests/scripts/prepare.ps1"),
    ]
    assert [h.timeout_seconds for h in guest_cfg.windows.case_lifecycle.on_case_start] == [None, 45.0]
    assert [(a.action_name, a.value) for h in guest_cfg.windows.case_lifecycle.on_case_complete for a in h.actions] == [
        ("runCase", "@hooks/windows/cleanup_edge.fsq.yaml"),
        ("runShell", "echo cleanup"),
    ]
    assert [h.timeout_seconds for h in guest_cfg.windows.case_lifecycle.on_case_complete] == [30.5, None]


def _make_recovered_wsb_candidate(store_root: Path, *, name: str) -> SandboxRecoveredCandidate:
    from fsq_agent.execution import RunLifecycleService, RunSource, allocate_run
    from fsq_agent.models import EvidenceBundle, RunnerStepResult, VerificationResult

    metadata = allocate_run(
        workspace=store_root,
        workspace_name="quick-test",
        platform="windows",
        source_id="wsb-verify-fixture",
        mode="explore",
        source=RunSource(kind="goal", goal_summary=name),
    )
    run_dir = store_root / ".fsq" / "runs" / "windows" / metadata.run_id
    result = RunLifecycleService.freeze(
        run_dir,
        metadata,
        bundle=EvidenceBundle(
            bundle_id="evidence",
            run_id=metadata.run_id,
            completeness="complete",
            steps=[RunnerStepResult(step_id="wait", step_execution_id="wait", source_step_id="source-wait", invocation_path=("root", "0"), status="passed")],
        ),
        verification=VerificationResult(status="success", summary="Recorded cleanly."),
        status="success",
    )
    candidate_path = run_dir / "recorded.fsq.yaml"
    candidate_bytes = f"schemaVersion: fsq.ai-test/v1\nname: {name}\nplatform: windows\nappId: edge\n---\n- waitMs:\n    duration_ms: 10\n".encode()
    candidate_path.write_bytes(candidate_bytes)
    (run_dir / "recording.json").write_text(
        json.dumps(
            {
                "status": "recorded",
                "validation_status": "passed",
                "draft": False,
                "source_run_id": metadata.run_id,
                "source_status": "success",
                "command_mapping": [{"command_index": 0, "step_execution_id": "wait", "source_step_id": "source-wait", "invocation_path": ["root", "0"]}],
            }
        ),
        encoding="utf-8",
    )
    RunLifecycleService.finalize(run_dir, metadata, execution_result=result)
    return SandboxRecoveredCandidate(
        path=candidate_path,
        publication_bytes=candidate_bytes,
        sha256=sha256(candidate_bytes).hexdigest(),
    )


def test_wsb_case_create_verify_on_save_runs_cold_strict_replay_and_preserves_json_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "proj"
    project_root.mkdir()
    (project_root / "fsq.yaml").write_text(
        "windows:\n  app: edge\n  sandbox: wsb\n  isolation: clean\n",
        encoding="utf-8",
    )
    candidate = _make_recovered_wsb_candidate(tmp_path, name="Pilot 1")
    candidate_path = candidate.path

    seen_specs: list[SandboxCommandSpec] = []
    seen_events: list[dict[str, object]] = []

    def fake_execute(spec: SandboxCommandSpec, *, event_callback=None, timeout_seconds: float = 1800.0) -> SandboxExecutionOutcome:
        seen_specs.append(spec)
        if spec.kind == "case_create":
            _, guest_args = _build_guest_cli_args(spec)
            assert "--save=false" in guest_args
            assert "--verify-on-save" not in guest_args
            if event_callback is not None:
                event_callback({"phase": "running", "message": "Recording in WSB"})
            return SandboxExecutionOutcome(
                exit_code=0,
                terminal_record={
                    "type": "result",
                    "status": "success",
                    "result": {
                        "status": "success",
                        "run_id": "run-create-1",
                        "summary": "Recorded cleanly.",
                        "candidate_case_path": str(candidate_path),
                        "recording_draft": False,
                        "verify_on_save": None,
                        "warnings": [],
                    },
                },
                stderr_text="",
                recovered_candidate=candidate,
            )
        assert spec.kind == "case_test"
        assert spec.case_path is not None
        assert spec.case_path.is_file()
        if event_callback is not None:
            seen_events.append({"phase": "replaying", "case_path": str(spec.case_path)})
            event_callback({"phase": "running", "message": "Replaying in WSB"})
        return SandboxExecutionOutcome(
            exit_code=0,
            terminal_record={
                "type": "result",
                "status": "success",
                "result": {
                    "suite_id": "suite-verify-1",
                    "status": "success",
                    "total": 1,
                    "passed": 1,
                    "cases": [
                        {
                            "run_id": "run-verify-1",
                            "platform": "windows",
                            "case_id": "pilot-1",
                            "case_path": str(spec.case_path),
                            "status": "success",
                            "summary": "Cold strict replay passed.",
                            "duration_ms": 321,
                            "report_path": str(tmp_path / "verify-report.html"),
                            "warnings": ["case.warning_one"],
                        }
                    ],
                    "warnings": ["suite.warning_two"],
                },
            },
            stderr_text="",
        )

    monkeypatch.setattr("fsq_agent.application._quick_test_execution.resolve_run_store_root", lambda _root=None: tmp_path)
    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", fake_execute)
    monkeypatch.chdir(project_root)

    res = CliRunner().invoke(
        main,
        [
            "--output",
            "json",
            "--non-interactive",
            "case",
            "create",
            "--platform",
            "windows",
            "--goal",
            "Verify Edge welcome page",
            "--save",
            "smoke/pilot-1",
            "--verify-on-save",
        ],
    )
    assert res.exit_code == 0, res.output
    # --output json must remain strictly pure JSON (single JSON document).
    record = json.loads(res.output)
    assert record["type"] == "result"
    assert record["operation"] == "case.create"
    assert record["status"] == "success"

    assert [s.kind for s in seen_specs] == ["case_create", "case_test"]
    assert seen_specs[0].verify_on_save is True
    saved_path = Path(record["result"]["saved_case_path"])
    assert saved_path.is_file()
    # Verify-Before-Publish: WSB cold strict replay runs on the Run-local candidate BEFORE publishing to target repo.
    assert seen_specs[1].case_path == candidate_path
    assert seen_specs[1].case_paths == (candidate_path,)
    assert seen_specs[1].project_root == project_root
    assert seen_specs[1].app == "edge"
    assert seen_specs[1].cli_wsb is True

    verify_obj = record["result"]["verify_on_save"]
    assert verify_obj is not None
    assert verify_obj["status"] == "success"
    assert verify_obj["run_id"] == "run-verify-1"
    assert verify_obj["case_path"] == str(saved_path)
    assert verify_obj["duration_ms"] == 321
    assert verify_obj["report_path"] == str(tmp_path / "verify-report.html")
    assert verify_obj["warnings"] == ["case.warning_one", "suite.warning_two"]
    assert len(seen_events) == 1


def test_wsb_case_create_verify_on_save_failure_sets_nonzero_exit_and_pure_json(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "proj"
    project_root.mkdir()
    (project_root / "fsq.yaml").write_text("windows:\n  app: edge\n  sandbox: wsb\n", encoding="utf-8")
    candidate = _make_recovered_wsb_candidate(tmp_path, name="Pilot Fail")
    candidate_path = candidate.path

    def fake_execute(spec: SandboxCommandSpec, *, event_callback=None, timeout_seconds: float = 1800.0) -> SandboxExecutionOutcome:
        if spec.kind == "case_create":
            return SandboxExecutionOutcome(
                exit_code=0,
                terminal_record={
                    "type": "result",
                    "status": "success",
                    "result": {
                        "status": "success",
                        "run_id": "run-create-2",
                        "summary": "Recorded cleanly.",
                        "candidate_case_path": str(candidate_path),
                        "recording_draft": False,
                        "verify_on_save": None,
                        "warnings": [],
                    },
                },
                stderr_text="",
                recovered_candidate=candidate,
            )
        return SandboxExecutionOutcome(
            exit_code=1,
            terminal_record={
                "type": "result",
                "status": "failed",
                "result": {
                    "suite_id": "suite-verify-fail",
                    "status": "failed",
                    "total": 1,
                    "passed": 0,
                    "cases": [
                        {
                            "run_id": "run-verify-fail",
                            "platform": "windows",
                            "case_id": "pilot-fail",
                            "case_path": str(spec.case_path),
                            "status": "failed",
                            "summary": "Assertion failed on cold replay.",
                            "duration_ms": 111,
                            "warnings": [],
                        }
                    ],
                    "warnings": [],
                },
            },
            stderr_text="",
        )

    monkeypatch.setattr("fsq_agent.application._quick_test_execution.resolve_run_store_root", lambda _root=None: tmp_path)
    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", fake_execute)
    monkeypatch.chdir(project_root)

    res = CliRunner().invoke(
        main,
        [
            "--output",
            "json",
            "--non-interactive",
            "case",
            "create",
            "--platform",
            "windows",
            "--goal",
            "Verify failing replay",
            "--save",
            "smoke/pilot-fail",
            "--verify-on-save",
        ],
    )
    assert res.exit_code == 1, res.output
    record = json.loads(res.output)
    assert record["type"] == "result"
    assert record["status"] == "failed"
    assert record["result"]["status"] == "success"
    assert record["result"]["saved_case_path"] is None
    assert record["result"]["save_case_outcome"] == "skipped"
    assert not (project_root / "fsq-tests").exists()
    assert record["result"]["verify_on_save"]["status"] == "failed"
    assert record["result"]["verify_on_save"]["run_id"] == "run-verify-fail"


def test_wsb_case_create_verify_on_save_default_false_and_save_false_skipped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "proj"
    project_root.mkdir()
    (project_root / "fsq.yaml").write_text("windows:\n  app: edge\n  sandbox: wsb\n", encoding="utf-8")
    candidate = _make_recovered_wsb_candidate(tmp_path, name="Pilot Default")
    candidate_path = candidate.path

    seen_specs: list[SandboxCommandSpec] = []

    def fake_execute(spec: SandboxCommandSpec, *, event_callback=None, timeout_seconds: float = 1800.0) -> SandboxExecutionOutcome:
        seen_specs.append(spec)
        return SandboxExecutionOutcome(
            exit_code=0,
            terminal_record={
                "type": "result",
                "status": "success",
                "result": {
                    "status": "success",
                    "run_id": "run-create-default",
                    "summary": "Recorded cleanly.",
                    "candidate_case_path": str(candidate_path),
                    "recording_draft": False,
                    "verify_on_save": None,
                    "warnings": [],
                },
            },
            stderr_text="",
            recovered_candidate=candidate,
        )

    monkeypatch.setattr("fsq_agent.application._quick_test_execution.resolve_run_store_root", lambda _root=None: tmp_path)
    monkeypatch.setattr("fsq_agent.adapters.cli._main.execute_in_windows_sandbox", fake_execute)
    monkeypatch.chdir(project_root)

    # 1. Default (verify_on_save=False): only one WSB invocation, verify_on_save remains None.
    res_default = CliRunner().invoke(
        main,
        [
            "--output",
            "json",
            "--non-interactive",
            "case",
            "create",
            "--platform",
            "windows",
            "--goal",
            "Default no verify",
            "--save",
            "smoke/pilot-default",
        ],
    )
    assert res_default.exit_code == 0, res_default.output
    record_default = json.loads(res_default.output)
    assert [s.kind for s in seen_specs] == ["case_create"]
    assert seen_specs[0].verify_on_save is False
    assert record_default["result"]["verify_on_save"] is None

    # 2. --verify-on-save with --save=false: skipped without triggering a second WSB invocation.
    seen_specs.clear()
    res_skipped = CliRunner().invoke(
        main,
        [
            "--output",
            "json",
            "--non-interactive",
            "case",
            "create",
            "--platform",
            "windows",
            "--goal",
            "Verify skipped when not saved",
            "--save=false",
            "--verify-on-save",
        ],
    )
    assert res_skipped.exit_code == 0, res_skipped.output
    record_skipped = json.loads(res_skipped.output)
    assert [s.kind for s in seen_specs] == ["case_create"]
    assert seen_specs[0].verify_on_save is True
    assert record_skipped["result"]["verify_on_save"]["status"] == "skipped"
