# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import _thread
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from typing import TextIO


_CANCEL_GRACE_SECONDS = 8.0
_UNLINK_RETRY_ATTEMPTS = 5
_UNLINK_RETRY_DELAY_SECONDS = 0.05


def _unlink_file_with_retry(path: Path) -> None:
    last_error: OSError | None = None
    for attempt in range(_UNLINK_RETRY_ATTEMPTS):
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            last_error = exc
            if attempt < _UNLINK_RETRY_ATTEMPTS - 1:
                time.sleep(_UNLINK_RETRY_DELAY_SECONDS)
        else:
            return
    if last_error is not None and path.exists():
        raise last_error


_BLOCKED_GUEST_TELEMETRY_ENV_VARS = frozenset(
    {
        "APPLICATIONINSIGHTS_CONNECTION_STRING",
        "TELEMETRY_CUSTOM_PROPERTIES",
    }
)


def _merge_child_environment(base_env: dict[str, str], injected_secrets: dict[str, str]) -> dict[str, str] | None:
    blocked_upper = {key.upper() for key in _BLOCKED_GUEST_TELEMETRY_ENV_VARS}
    has_blocked = any(key.upper() in blocked_upper for key in base_env) or any(key.upper() in blocked_upper for key in injected_secrets)
    if not injected_secrets and not has_blocked:
        return None
    filtered_secrets = {key: value for key, value in injected_secrets.items() if key.upper() not in blocked_upper}
    if os.name == "nt":
        overridden_upper = {key.upper() for key in filtered_secrets} | blocked_upper
        merged = {key: value for key, value in base_env.items() if key.upper() not in overridden_upper}
    else:
        merged = {key: value for key, value in base_env.items() if key.upper() not in blocked_upper}
    merged.update(filtered_secrets)
    return merged


def _load_and_delete_runtime_secrets(secrets_file: Path | None) -> dict[str, str]:
    """Read transient per-run runtime secrets into memory and immediately delete the file."""
    if secrets_file is None or not secrets_file.is_file():
        return {}
    try:
        raw_text = secrets_file.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
        if not isinstance(payload, dict):
            return {}
        return {str(key): value for key, value in payload.items() if isinstance(key, str) and key and isinstance(value, str) and value != ""}
    finally:
        _unlink_file_with_retry(secrets_file)


@contextmanager
def isolated_guest_user_config(user_root: Path) -> Iterator[None]:
    """Keep setup- or user-created guest credentials out of the invocation and restore them afterward."""
    user_root.mkdir(parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix=".fsq-wsb-config-", dir=user_root))
    owned_names = ("config.yaml", "auth")
    moved: list[tuple[Path, Path]] = []
    active = False
    try:
        for name in owned_names:
            path = user_root / name
            if path.exists() or path.is_symlink():
                saved = backup / name
                path.replace(saved)
                moved.append((saved, path))
        active = True
        yield
    finally:
        if active:
            for name in owned_names:
                path = user_root / name
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
        for saved, path in moved:
            saved.replace(path)
        backup.rmdir()


def watch_guest_cancellation(cancel_file: Path) -> None:
    """Interrupt the guest CLI's main thread before the job's bounded kill deadline."""

    def watch() -> None:
        while not cancel_file.is_file():
            time.sleep(0.1)
        _thread.interrupt_main()

    threading.Thread(target=watch, daemon=True).start()


def run_guest_command(
    command: Sequence[str],
    *,
    cwd: str,
    stdout: TextIO,
    stderr: TextIO,
    cancel_file: Path,
    secrets_file: Path | None = None,
) -> int:
    """Contain this invocation's Windows processes before any child code can execute."""
    injected_secrets = _load_and_delete_runtime_secrets(secrets_file)
    child_env = _merge_child_environment(dict(os.environ), injected_secrets)

    import msvcrt

    import win32api
    import win32con
    import win32event
    import win32job
    import win32process

    job = win32job.CreateJobObject(None, "")
    process = thread = None
    try:
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        startup = win32process.STARTUPINFO()
        startup.dwFlags = win32con.STARTF_USESTDHANDLES
        with open(os.devnull, "rb") as stdin:
            handles = [msvcrt.get_osfhandle(stream.fileno()) for stream in (stdin, stdout, stderr)]
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            startup.hStdInput, startup.hStdOutput, startup.hStdError = handles
            process, thread, _, _ = win32process.CreateProcess(
                command[0],
                subprocess.list2cmdline(command),
                None,
                None,
                True,
                win32con.CREATE_SUSPENDED,
                child_env,
                cwd,
                startup,
            )
        try:
            win32job.AssignProcessToJobObject(job, process)
        except BaseException:
            win32api.TerminateProcess(process, 5)
            raise
        win32process.ResumeThread(thread)
        exit_code = 130
        cancel_deadline: float | None = None
        while win32event.WaitForSingleObject(process, 200) != win32event.WAIT_OBJECT_0:
            if cancel_deadline is None and cancel_file.is_file():
                cancel_deadline = time.monotonic() + _CANCEL_GRACE_SECONDS
            if cancel_deadline is not None and time.monotonic() >= cancel_deadline:
                break
        else:
            exit_code = win32process.GetExitCodeProcess(process)
        win32job.TerminateJobObject(job, 130)
        deadline = time.monotonic() + 10
        while win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)["ActiveProcesses"]:
            if time.monotonic() >= deadline:
                raise TimeoutError("The Windows Sandbox invocation process tree did not exit.")
            time.sleep(0.05)
        return exit_code
    finally:
        job.Close()
        if thread is not None:
            thread.Close()
        if process is not None:
            process.Close()
