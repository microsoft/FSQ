# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Host-only provisioning, ownership, and idle expiry of the single Windows Sandbox slot."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from fsq_agent.application import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode, QuickTestSandboxMount, QuickTestSandboxSpec

from ._wsb_artifacts import _ArtifactFinalizationError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

_MUTEX_NAME = r"Global\FSQ.ManagedWindowsSandbox"
_STATE_FILENAME = "wsb-sandbox.json"
_UUID_PATTERN = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE | re.ASCII)
_SETUP_FINGERPRINT_PATTERN = re.compile(r"[0-9a-f]{64}")
_SITE_VARIANT = re.compile(r"fsq_site_[0-9]+", re.IGNORECASE | re.ASCII)
_DOS_ALIAS = re.compile(r"~[0-9]+(?:\.|$)")
_RESERVED_GUEST_PATHS = tuple(map(PureWindowsPath, (r"C:\fsq_sandbox", r"C:\fsq_user_cfg", r"C:\fsq_pybase", r"C:\fsq_site", r"C:\fsq_pkg", r"C:\Users\WDAGUtilityAccount")))
_RESET_ACTION = "Rebuild the managed instance with `fsq sandbox start --backend wsb --reset`."
_STOP_ACTION = "Close the managed Windows Sandbox window or retry `fsq sandbox stop` from the unlocked Windows desktop."
_INVALID_STATE_ACTION = "Inspect the Windows Sandbox and repair the local FSQ lease before retrying. FSQ will not stop an unverified instance."
_UNMANAGED_ACTION = "Close the running Windows Sandbox or stop it manually before using FSQ with Windows Sandbox."
_POLL_SECONDS = 1.0

SlotState = Literal["running", "stopped", "stale", "unmanaged_wsb_running"]
_LeasePhase = Literal["ready", "provisioning", "attached", "recovered"]


@dataclass(frozen=True, slots=True)
class Lease:
    wsb_id: str
    staging_dir: Path
    mounts: tuple[QuickTestSandboxMount, ...]
    setup_fingerprint: str
    ttl_seconds: int
    expires_at: float | None
    last_run_id: str | None
    phase: _LeasePhase
    watchdog_token: str | None
    tainted: bool = False
    taint_reason: str | None = None


@dataclass(frozen=True, slots=True)
class SlotStatus:
    state: SlotState
    lease: Lease | None = None
    health: bool | None = None
    message: str | None = None
    action: str | None = None


def _operation_error(message: str, action: str, *, stage: str) -> ApplicationError:
    return ApplicationError(
        code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
        category=ApplicationErrorCategory.UNAVAILABLE,
        message=message,
        action=action,
        details={"stage": stage},
    )


def _input_error(message: str, action: str) -> ApplicationError:
    return ApplicationError(
        code=ApplicationErrorCode.CONFIGURATION_INVALID,
        category=ApplicationErrorCategory.REQUEST_VALIDATION,
        message=message,
        action=action,
    )


@contextlib.contextmanager
def slot_lock(*, check_cancelled: Callable[[], None] | None = None) -> Iterator[None]:
    """Serialize use of WSB independently of the workspace or FSQ config root."""
    if os.name != "nt":
        raise _operation_error("Windows Sandbox is only supported on Windows.", "Run this command on a supported Windows host.", stage="lock")
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    for function in (kernel.ReleaseMutex, kernel.CloseHandle):
        function.argtypes = (wintypes.HANDLE,)
        function.restype = wintypes.BOOL

    handle = kernel.CreateMutexW(None, False, _MUTEX_NAME)
    if not handle:
        raise _operation_error("Could not open the Windows Sandbox slot lock.", "Use the same Windows account as the active FSQ Sandbox command and retry.", stage="lock")
    try:
        while True:
            if check_cancelled is not None:
                check_cancelled()
            # A bounded wait gives Python a chance to deliver Ctrl+C while waiting.
            result = kernel.WaitForSingleObject(handle, 250)
            if result in (0x00000000, 0x00000080):  # acquired, including an abandoned owner
                break
            if result != 0x00000102:  # WAIT_TIMEOUT
                raise _operation_error("Could not acquire the Windows Sandbox slot lock.", "Retry from the same Windows user session.", stage="lock")
        try:
            if check_cancelled is not None:
                check_cancelled()
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


def _is_uuid(value: object) -> bool:
    return isinstance(value, str) and _UUID_PATTERN.fullmatch(value) is not None


def _overlaps(first: Path | PureWindowsPath, second: Path | PureWindowsPath) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def _ordinary_path(path: Path, *, directory: bool, missing_ok: bool = False) -> bool:
    """Check every component, rather than following an alias to check its destination."""
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            if missing_ok:
                return False
            raise
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("An FSQ private path is a symbolic link or reparse point.")
        if component != path or directory:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("An FSQ private directory is not a directory.")
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("The FSQ lease is not an ordinary, private file.")
    if path.resolve(strict=True) != path:
        raise ValueError("An FSQ private path does not use its canonical filesystem name.")
    return True


def _guest_path(value: str) -> PureWindowsPath:
    path = PureWindowsPath(value)
    if not re.fullmatch(r"[A-Za-z]:", path.drive) or not path.is_absolute():
        raise ValueError("Use an absolute guest directory on a Windows drive.")
    if any(part == ".." or ":" in part or part.endswith((".", " ")) or _DOS_ALIAS.search(part) or PureWindowsPath(part).is_reserved() for part in path.parts[1:]):
        raise ValueError("Guest paths must not use device names, short aliases, or noncanonical components.")
    if any(_overlaps(path, reserved) for reserved in _RESERVED_GUEST_PATHS) or (path.drive.casefold() == "c:" and len(path.parts) > 1 and _SITE_VARIANT.fullmatch(path.parts[1])):
        raise ValueError("The guest directory overlaps a reserved FSQ Windows Sandbox path.")
    return path


def _setup_fingerprint(setup: QuickTestSandboxSpec) -> str:
    return hashlib.sha256(json.dumps([setup.setup, setup.setup_timeout_seconds], ensure_ascii=True).encode("utf-8")).hexdigest()


def _check_ttl(value: object) -> int:
    if type(value) is not int or value < 0 or value.bit_length() > 1023:
        raise ValueError("TTL must be a nonnegative duration in seconds.")
    return value


def _stage_list_error() -> ApplicationError:
    return _operation_error("Windows Sandbox returned an unusable environment list.", "Check `wsb list --raw` and retry; FSQ will not act on an unverified slot.", stage="list")


def _environment_ids(payload: object) -> tuple[str, ...]:
    if not isinstance(payload, dict) or not isinstance(payload.get("WindowsSandboxEnvironments"), list):
        raise TypeError("Expected a list of environments.")
    raw_ids = [item["Id"] for item in payload["WindowsSandboxEnvironments"]]
    if not all(_is_uuid(wsb_id) for wsb_id in raw_ids):
        raise ValueError("Expected a Windows Sandbox UUID.")
    ids = tuple(wsb_id.lower() for wsb_id in raw_ids)
    if len(set(ids)) != len(ids):
        raise ValueError("Windows Sandbox reported duplicate environments.")
    return ids


def _observed_status(ids: tuple[str, ...]) -> SlotStatus:
    if ids:
        return SlotStatus("unmanaged_wsb_running", message="Another Windows Sandbox instance is running without a verified FSQ lease.", action=_UNMANAGED_ACTION)
    return SlotStatus("stopped")


class WsbSlot:
    """All methods are called with slot_lock held, including across acquire/finish."""

    def __init__(
        self,
        user_config_root: Path,
        wsb_executable: Path,
        run_command: Callable[..., subprocess.CompletedProcess[str]],
        *,
        recover: Callable[[Lease], None] | None = None,
    ) -> None:
        self._root = Path(os.path.abspath(user_config_root.expanduser()))
        self._state_path = self._root / "quick-test" / _STATE_FILENAME
        self._wsb_executable = wsb_executable
        self._run_command = run_command
        self._recover = recover

    def _staging_dir(self, wsb_id: str) -> Path:
        return self._root / f"wsb-staging-{wsb_id.lower()}"

    def _live_ids(self) -> tuple[str, ...]:
        completed = self._run_command(["list", "--raw"], timeout=15.0, check=False)
        if completed.returncode != 0:
            raise _stage_list_error()
        try:
            return _environment_ids(json.loads(completed.stdout or ""))
        except (ValueError, KeyError, TypeError) as exc:
            raise _stage_list_error() from exc

    def _read(self) -> Lease | None:
        if not _ordinary_path(self._state_path, directory=False, missing_ok=True):
            return None
        data = json.loads(self._state_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
            raise ValueError("Unsupported FSQ Windows Sandbox lease.")
        wsb_id = data["wsb_id"]
        if not _is_uuid(wsb_id):
            raise ValueError("Invalid managed Windows Sandbox ID.")
        staging_dir = self._staging_dir(wsb_id)
        if not isinstance(data["staging_dir"], str) or Path(data["staging_dir"]) != staging_dir:
            raise ValueError("Invalid managed Windows Sandbox staging directory.")
        _ordinary_path(staging_dir, directory=True, missing_ok=True)
        fingerprint, ttl, expires, last_run, phase, token = (
            data["setup_fingerprint"],
            _check_ttl(data["ttl_seconds"]),
            data["expires_at"],
            data["last_run_id"],
            data["phase"],
            data["watchdog_token"],
        )
        if not isinstance(fingerprint, str) or not _SETUP_FINGERPRINT_PATTERN.fullmatch(fingerprint) or phase not in ("ready", "provisioning", "attached", "recovered"):
            raise ValueError("Invalid Windows Sandbox setup fingerprint or lease phase.")
        if ttl:
            if type(expires) not in (int, float) or not math.isfinite(expires) or expires <= 0 or not _is_uuid(token):
                raise ValueError("Invalid Windows Sandbox lease expiry or watchdog identity.")
        elif expires is not None or token is not None:
            raise ValueError("An indefinite lease cannot have an expiry or watchdog identity.")
        if last_run is not None and (not isinstance(last_run, str) or not last_run or any(ord(char) < 32 or ord(char) == 127 for char in last_run)):
            raise ValueError("Invalid Windows Sandbox last run ID.")
        raw_mounts = data["mounts"]
        if not isinstance(raw_mounts, list) or any(
            not isinstance(mount, dict)
            or mount.keys() != {"host", "guest", "readonly"}
            or not isinstance(mount["host"], str)
            or not isinstance(mount["guest"], str)
            or type(mount["readonly"]) is not bool
            for mount in raw_mounts
        ):
            raise ValueError("Invalid Windows Sandbox mount inventory.")
        mounts = tuple(QuickTestSandboxMount.model_validate(mount) for mount in raw_mounts)
        known: list[QuickTestSandboxMount] = []
        for mount in mounts:
            if (
                not mount.host.is_absolute()
                or ".." in mount.host.parts
                or _overlaps(mount.host, self._root)
                or str(_guest_path(mount.guest)) != mount.guest
                or self._matching_mount(known, mount) is not None
            ):
                raise ValueError("Invalid managed Windows Sandbox mount inventory.")
            known.append(mount)
        tainted = data.get("tainted", False)
        taint_reason = data.get("taint_reason")
        if type(tainted) is not bool:
            raise ValueError("Invalid Windows Sandbox taint flag.")
        if taint_reason is not None and (not isinstance(taint_reason, str) or not taint_reason or any(ord(char) < 32 or ord(char) == 127 for char in taint_reason)):
            raise ValueError("Invalid Windows Sandbox taint reason.")
        if not tainted and taint_reason is not None:
            raise ValueError("Untainted Windows Sandbox lease cannot carry a taint reason.")
        return Lease(wsb_id, staging_dir, mounts, fingerprint, ttl, expires, last_run, phase, token, tainted=tainted, taint_reason=taint_reason)

    def _prepare_state_directory(self) -> None:
        try:
            if not _ordinary_path(self._state_path.parent, directory=True, missing_ok=True):
                self._state_path.parent.mkdir(parents=True, exist_ok=True)
            _ordinary_path(self._state_path.parent, directory=True)
        except (OSError, ValueError) as exc:
            raise _operation_error("The FSQ Windows Sandbox lease directory is not safe to use.", _INVALID_STATE_ACTION, stage="lease") from exc

    def _write(self, lease: Lease) -> None:
        data = {
            "version": 1,
            "wsb_id": lease.wsb_id,
            "staging_dir": str(lease.staging_dir),
            "mounts": [mount.model_dump(mode="json") for mount in lease.mounts],
            "setup_fingerprint": lease.setup_fingerprint,
            "ttl_seconds": lease.ttl_seconds,
            "expires_at": lease.expires_at,
            "last_run_id": lease.last_run_id,
            "phase": lease.phase,
            "watchdog_token": lease.watchdog_token,
            **({"tainted": True, "taint_reason": lease.taint_reason} if lease.tainted else {}),
        }
        try:
            _ordinary_path(self._state_path.parent, directory=True)
            _ordinary_path(self._state_path, directory=False, missing_ok=True)
            # Keep authority outside the Run store while replacing the lease atomically.
            fd, name = tempfile.mkstemp(prefix=f".{_STATE_FILENAME}.", suffix=".tmp", dir=self._root)
            tmp = Path(name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, ensure_ascii=True)
                    handle.flush()
                    os.fsync(handle.fileno())
                _ordinary_path(tmp, directory=False)
                _ordinary_path(self._state_path, directory=False, missing_ok=True)
                tmp.replace(self._state_path)
            finally:
                if _ordinary_path(tmp, directory=False, missing_ok=True):
                    tmp.unlink()
        except (OSError, ValueError) as exc:
            raise _operation_error("Failed to update the FSQ Windows Sandbox lease.", _INVALID_STATE_ACTION, stage="lease") from exc

    def _forget(self, lease: Lease) -> None:
        # A confirmed-dead instance cannot write to its shares. Retain the
        # lease for retries if recovery does not complete; record success
        # before deletion so failed staging cleanup cannot repeat recovery.
        if self._recover is not None and lease.phase != "recovered":
            try:
                self._recover(lease)
            except (OSError, ValueError, KeyError, TypeError, _ArtifactFinalizationError) as exc:
                raise _operation_error("Failed to recover the managed Windows Sandbox artifacts.", _STOP_ACTION, stage="cleanup") from exc
            self._write(replace(lease, phase="recovered"))
        try:
            # Windows Sandbox can briefly retain share handles after the VM exits.
            deadline = time.monotonic() + 5.0
            while _ordinary_path(lease.staging_dir, directory=True, missing_ok=True):
                try:
                    # shutil.rmtree never follows directory symlinks or Windows junctions.
                    shutil.rmtree(lease.staging_dir)
                except OSError as exc:
                    if getattr(exc, "winerror", None) not in (5, 32, 33, 145) or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.25)
                else:
                    break
            if _ordinary_path(self._state_path, directory=False, missing_ok=True):
                self._state_path.unlink()
        except (OSError, ValueError) as exc:
            raise _operation_error(
                "Failed to remove verified Windows Sandbox staging or lease state.", "Close any handles to FSQ managed staging and retry `fsq sandbox stop`.", stage="cleanup"
            ) from exc

    def _stop_live(self, wsb_id: str) -> tuple[str, ...]:
        # A timed-out stop may still have completed. Only a fresh list can authorize cleanup.
        with contextlib.suppress(ApplicationError):
            self._run_command(["stop", "--id", wsb_id, "--raw"], timeout=30.0, check=False)
        ids = self._live_ids()
        if wsb_id.lower() in ids:
            raise _operation_error("Failed to stop the managed Windows Sandbox; any verified lease is retained.", _STOP_ACTION, stage="stop")
        return ids

    def _stop_verified(self, lease: Lease, ids: tuple[str, ...]) -> SlotStatus:
        try:
            if self._read() != lease:
                raise _operation_error("Windows Sandbox ownership changed before stop.", _INVALID_STATE_ACTION, stage="stop")
            if lease.wsb_id.lower() in ids:
                _ordinary_path(lease.staging_dir, directory=True)
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
            raise _operation_error("Cannot verify the Windows Sandbox lease and staging before stop.", _INVALID_STATE_ACTION, stage="stop") from exc
        if lease.wsb_id.lower() in ids:
            ids = self._stop_live(lease.wsb_id)
        self._forget(lease)
        return _observed_status(ids)

    def _rollback_fresh_launch(self, lease: Lease, *, created_staging: bool) -> None:
        # Before publication, only the UUID returned from our start into the empty
        # slot can authorize rollback; it must still be the sole live environment.
        with contextlib.suppress(ApplicationError, OSError, ValueError, KeyError, TypeError, OverflowError):
            ids = self._live_ids()
            wsb_id = lease.wsb_id.lower()
            if ids == (wsb_id,):
                ids = self._stop_live(lease.wsb_id)
            if wsb_id in ids or not created_staging:
                return
            current = self._read()
            if current == lease:
                self._forget(lease)
            elif current is None and _ordinary_path(lease.staging_dir, directory=True, missing_ok=True):
                lease.staging_dir.rmdir()

    def _observe(self) -> tuple[SlotStatus, tuple[str, ...]]:
        ids = self._live_ids()
        try:
            lease = self._read()
            if lease is not None and lease.wsb_id.lower() in ids:
                _ordinary_path(lease.staging_dir, directory=True)
        except (OSError, ValueError, KeyError, TypeError, OverflowError, ApplicationError):
            return SlotStatus("stale", message="The FSQ Windows Sandbox lease or staging could not be verified.", action=_INVALID_STATE_ACTION), ids
        return (SlotStatus("running", lease) if lease is not None else _observed_status(ids)), ids

    def reconcile(self) -> SlotStatus:
        observed, ids = self._observe()
        lease = observed.lease
        if lease is None:
            return observed
        if lease.wsb_id.lower() not in ids or lease.phase != "ready" or (lease.expires_at is not None and lease.expires_at <= time.time()):
            try:
                return self._stop_verified(lease, ids)
            except ApplicationError as exc:
                return SlotStatus("stale", lease, message=exc.message, action=exc.action)
        if len(ids) != 1:
            return SlotStatus("stale", lease, message="Another Windows Sandbox is occupying the managed slot.", action=_UNMANAGED_ACTION)
        return observed

    def _probe_existing_login(self, lease: Lease) -> bool:
        try:
            completed = self._run_command(["exec", "--id", lease.wsb_id, "-r", "ExistingLogin", "-c", "cmd.exe /c exit 0", "--raw"], timeout=15.0, check=False)
            raw = json.loads(completed.stdout or "")
        except (ApplicationError, OSError, subprocess.SubprocessError, ValueError):
            return False
        return completed.returncode == 0 and isinstance(raw, dict) and type(raw.get("ExitCode")) is int and raw["ExitCode"] == 0

    @staticmethod
    def _unhealthy(lease: Lease) -> SlotStatus:
        return SlotStatus("stale", lease, False, "The managed Windows Sandbox ExistingLogin session is not responsive.", f"Unlock the Windows desktop and retry. {_RESET_ACTION}")

    @staticmethod
    def _payload(status: SlotStatus) -> dict[str, object]:
        lease = status.lease
        expires = lease.expires_at if lease else None
        return {
            "backend": "wsb",
            "state": status.state,
            "wsb_id": lease.wsb_id if lease else None,
            "mounts": [mount.model_dump(mode="json") for mount in lease.mounts] if lease else [],
            "ttl_remaining_seconds": max(0, math.ceil(expires - time.time())) if expires is not None else None,
            "health": status.health,
            "last_run_id": lease.last_run_id if lease else None,
            "tainted": lease.tainted if lease else False,
            "taint_reason": lease.taint_reason if lease else None,
            "message": status.message,
            "action": status.action,
        }

    @staticmethod
    def _blocked(status: SlotStatus) -> ApplicationError:
        return _operation_error(
            status.message or "No managed Windows Sandbox is running.",
            status.action or "Start an instance with `fsq sandbox start --backend wsb`.",
            stage="lease",
        )

    def status(self) -> dict[str, object]:
        status = self.reconcile()
        if status.state == "running" and status.lease is not None:
            status = replace(status, health=True) if self._probe_existing_login(status.lease) else self._unhealthy(status.lease)
        return self._payload(status)

    def stop(self) -> dict[str, object]:
        observed, ids = self._observe()
        if observed.lease is not None:
            observed = self._stop_verified(observed.lease, ids)
        elif observed.state == "stale":
            raise self._blocked(observed)
        return self._payload(observed)

    def validate_mounts(self, mounts: Sequence[QuickTestSandboxMount]) -> tuple[QuickTestSandboxMount, ...]:
        """Validate only user mounts; callers add the trusted internal shares separately."""
        if not mounts:
            return ()
        try:
            resolved_root = self._root.resolve()
        except (OSError, RuntimeError) as exc:
            raise _operation_error("The private FSQ user configuration root cannot be resolved.", _INVALID_STATE_ACTION, stage="lease") from exc
        normalized: list[QuickTestSandboxMount] = []
        for mount in mounts:
            try:
                host = mount.host.expanduser().resolve(strict=True)
                guest = _guest_path(mount.guest)
            except (OSError, RuntimeError, ValueError) as exc:
                raise _input_error(f"Invalid Windows Sandbox mount: {exc}", "Use an existing host directory and an unreserved, absolute Windows guest path.") from exc
            if not host.is_dir():
                raise _input_error("The Windows Sandbox host mount is not a directory.", "Use an existing host directory.")
            if _overlaps(host, self._root) or _overlaps(host, resolved_root):
                raise _input_error("The Windows Sandbox host mount overlaps the private FSQ user configuration root.", "Choose a directory outside the user configuration root.")
            canonical = QuickTestSandboxMount(host=host, guest=str(guest), readonly=mount.readonly)
            try:
                match = self._matching_mount(normalized, canonical)
            except ApplicationError as exc:
                raise _input_error(exc.message, "Choose non-overlapping guest and host directories for the requested mounts.") from exc
            if match is None:
                normalized.append(canonical)
        return tuple(normalized)

    @staticmethod
    def _matching_mount(known: Sequence[QuickTestSandboxMount], requested: QuickTestSandboxMount) -> QuickTestSandboxMount | None:
        guest = PureWindowsPath(requested.guest)
        for existing in known:
            existing_guest = PureWindowsPath(existing.guest)
            if existing_guest == guest and existing.host == requested.host and existing.readonly == requested.readonly:
                return existing
            if _overlaps(existing_guest, guest) or _overlaps(existing.host, requested.host):
                raise _operation_error("The requested mount conflicts with an existing Windows Sandbox mapping.", _RESET_ACTION, stage="share")
        return None

    def _share(self, lease: Lease, additions: tuple[QuickTestSandboxMount, ...]) -> Lease:
        for mount in additions:
            args = ["share", "--id", lease.wsb_id, "-f", str(mount.host), "-s", mount.guest]
            if not mount.readonly:
                args.append("--allow-write")
            completed = self._run_command([*args, "--raw"], timeout=30.0, check=False)
            if completed.returncode != 0:
                raise _operation_error("Windows Sandbox failed to share the requested mount.", "Check that Windows Sandbox can access the host and guest paths before retrying.", stage="share")
        return replace(lease, mounts=lease.mounts + additions)

    def _renew(self, lease: Lease, ttl_seconds: int) -> Lease:
        token = (lease.watchdog_token or str(uuid4())) if ttl_seconds else None
        renewed = replace(lease, ttl_seconds=ttl_seconds, expires_at=time.time() + ttl_seconds if ttl_seconds else None, phase="ready", watchdog_token=token)
        if token is not None and token != lease.watchdog_token:
            self._spawn_watchdog(renewed)
        self._write(renewed)
        return renewed

    def _abandon(self, lease: Lease) -> None:
        # An operation failure may leave partial mappings or guest processes. The
        # persisted non-ready phase remains in place if verified stop also fails.
        with contextlib.suppress(ApplicationError):
            observed, ids = self._observe()
            if observed.lease is not None and observed.lease.wsb_id == lease.wsb_id and observed.lease.phase != "ready":
                self._stop_verified(observed.lease, ids)

    def _update_mounts(self, lease: Lease, additions: tuple[QuickTestSandboxMount, ...], ttl_seconds: int) -> Lease:
        if not additions:
            return self._renew(lease, ttl_seconds)
        pending = replace(lease, phase="provisioning")
        self._write(pending)
        try:
            return self._renew(self._share(pending, additions), ttl_seconds)
        except BaseException:
            self._abandon(pending)
            raise

    def acquire(self, *, mounts: Sequence[QuickTestSandboxMount], setup: QuickTestSandboxSpec | None, prefer_existing_app_mount: bool = False) -> Lease | None:
        requested = self.validate_mounts(mounts)
        observed = self.reconcile()
        if observed.state == "stopped":
            return None
        lease = observed.lease
        if observed.state != "running" or lease is None:
            raise self._blocked(observed)
        if lease.tainted:
            live_observed, ids = self._observe()
            if live_observed.lease == lease:
                self._stop_verified(lease, ids)
            return None
        if setup is not None and {"setup", "setup_timeout_seconds"} & setup.model_fields_set and _setup_fingerprint(setup) != lease.setup_fingerprint:
            raise _operation_error("The requested setup conflicts with the active Windows Sandbox setup.", _RESET_ACTION, stage="setup")
        if prefer_existing_app_mount:
            requested = tuple(mount for mount in requested if not any(existing.readonly and mount.host.is_relative_to(existing.host) for existing in lease.mounts))
        additions = tuple(mount for mount in requested if self._matching_mount(lease.mounts, mount) is None)
        if not self._probe_existing_login(lease):
            raise self._blocked(self._unhealthy(lease))
        attached = replace(lease, phase="attached")
        self._write(attached)
        if not additions:
            return attached
        try:
            updated = self._share(attached, additions)
            self._write(updated)
        except BaseException:
            self._abandon(attached)
            raise
        return updated

    def mount(self, mount: QuickTestSandboxMount) -> dict[str, object]:
        (normalized,) = self.validate_mounts((mount,))
        observed = self.reconcile()
        lease = observed.lease
        if observed.state != "running" or lease is None:
            raise self._blocked(observed)
        additions = (normalized,) if self._matching_mount(lease.mounts, normalized) is None else ()
        if not self._probe_existing_login(lease):
            raise self._blocked(self._unhealthy(lease))
        return self._payload(SlotStatus("running", self._update_mounts(lease, additions, lease.ttl_seconds), True))

    def start(
        self,
        *,
        mounts: Sequence[QuickTestSandboxMount],
        setup: QuickTestSandboxSpec,
        ttl_seconds: int,
        reset: bool,
        launch: Callable[[Sequence[QuickTestSandboxMount]], str],
        prepare: Callable[[Lease], None],
    ) -> dict[str, object]:
        try:
            _check_ttl(ttl_seconds)
        except ValueError as exc:
            raise _input_error(str(exc), "Specify a positive duration or 0 to disable expiry.") from exc
        requested = self.validate_mounts(mounts)
        fingerprint = _setup_fingerprint(setup)
        observed = self.reconcile()
        lease = observed.lease
        if observed.state == "running" and lease is not None:
            if reset or lease.tainted or fingerprint != lease.setup_fingerprint:
                observed, ids = self._observe()
                if observed.lease != lease:
                    raise self._blocked(observed)
                if len(ids) > 1:
                    raise self._blocked(_observed_status(ids))
                observed = self._stop_verified(lease, ids)
            else:
                additions = tuple(mount for mount in requested if self._matching_mount(lease.mounts, mount) is None)
                if not self._probe_existing_login(lease):
                    raise self._blocked(self._unhealthy(lease))
                return self._payload(SlotStatus("running", self._update_mounts(lease, additions, ttl_seconds), True))
        if observed.state != "stopped":
            raise self._blocked(observed)
        self._prepare_state_directory()
        wsb_id = launch(requested)
        if not _is_uuid(wsb_id):
            raise _operation_error(
                "Windows Sandbox did not return a verifiable environment ID.", "Check `wsb list --raw` and close any instance started by the failed command before retrying.", stage="start"
            )
        staging_dir = self._staging_dir(wsb_id)
        lease = Lease(
            wsb_id,
            staging_dir,
            requested,
            fingerprint,
            ttl_seconds,
            time.time() + ttl_seconds if ttl_seconds else None,
            None,
            "provisioning",
            str(uuid4()) if ttl_seconds else None,
        )
        created_staging = False
        try:
            try:
                staging_dir.mkdir()
                created_staging = True
                _ordinary_path(staging_dir, directory=True)
            except (OSError, ValueError) as exc:
                raise _operation_error("Could not establish verified Windows Sandbox staging.", _INVALID_STATE_ACTION, stage="start") from exc
            self._write(lease)
        except BaseException:
            self._rollback_fresh_launch(lease, created_staging=created_staging)
            raise
        try:
            return self._finish_startup(lease, prepare)
        except BaseException:
            self._abandon(lease)
            raise

    def _finish_startup(self, lease: Lease, prepare: Callable[[Lease], None]) -> dict[str, object]:
        if self._live_ids() != (lease.wsb_id.lower(),):
            raise _operation_error("Windows Sandbox did not list the newly started managed instance as the only live environment.", _UNMANAGED_ACTION, stage="start")
        if lease.watchdog_token is not None:
            self._spawn_watchdog(lease)
        prepare(lease)
        if not self._probe_existing_login(lease):
            raise self._blocked(self._unhealthy(lease))
        ready = self._renew(lease, lease.ttl_seconds)
        return self._payload(SlotStatus("running", ready, True))

    def finish(self, lease: Lease, *, last_run_id: str | None, healthy: bool, taint_reason: str | None = None) -> None:
        observed, ids = self._observe()
        if observed.lease != lease or lease.phase != "attached":
            return
        if not healthy or lease.wsb_id.lower() not in ids:
            self._stop_verified(lease, ids)
        elif taint_reason is not None:
            self._renew(
                replace(
                    lease,
                    last_run_id=last_run_id or lease.last_run_id,
                    tainted=True,
                    taint_reason=taint_reason,
                ),
                lease.ttl_seconds,
            )
        else:
            self._renew(replace(lease, last_run_id=last_run_id or lease.last_run_id), lease.ttl_seconds)

    def _spawn_watchdog(self, lease: Lease) -> None:
        # A watchdog is valid only for this exact lease generation.
        token = lease.watchdog_token
        if token is None:
            raise ValueError("An idle watchdog requires a watchdog token.")
        try:
            _spawn_detached("_watchdog_main", [str(self._root), str(self._wsb_executable), lease.wsb_id, token])
        except OSError as exc:
            raise _operation_error(
                "Could not start the Windows Sandbox idle watchdog.", "Check that the current FSQ Python runtime can launch child processes or specify --ttl 0.", stage="watchdog"
            ) from exc

    def _watchdog_step(self, wsb_id: str, token: str) -> float | None:
        # Poll only the local lease until expiry; --ttl may be shortened by another CLI.
        try:
            lease = self._read()
        except (OSError, ValueError, KeyError, TypeError, OverflowError, ApplicationError):
            return None
        if lease is None or lease.wsb_id != wsb_id or lease.watchdog_token != token or lease.expires_at is None:
            return None
        remaining = lease.expires_at - time.time()
        if lease.phase == "ready" and remaining > 0:
            return min(remaining, _POLL_SECONDS)
        try:
            self._stop_verified(lease, self._live_ids())
        except ApplicationError:
            return 5.0
        return None


def _spawn_detached(
    entry: Literal["_provision_main", "_watchdog_main"],
    args: Sequence[str],
    *,
    stdin: int = subprocess.DEVNULL,
    stdout: int = subprocess.DEVNULL,
    cancel_handle: int | None = None,
) -> subprocess.Popen[bytes]:
    # Import the normal adapter module once, and do not receive the foreground
    # console's Ctrl+C or depend on its console remaining open.
    startupinfo = None
    if cancel_handle is not None:
        startupinfo = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [cancel_handle]})
        os.set_handle_inheritable(cancel_handle, True)
    try:
        return subprocess.Popen(  # noqa: S603
            [sys.executable, "-u", "-c", f"from fsq_agent.adapters.cli._wsb_lease import {entry}; {entry}()", *args],
            cwd=Path(__file__).resolve().parents[3],
            stdin=stdin,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            startupinfo=startupinfo,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    finally:
        if cancel_handle is not None:
            os.set_handle_inheritable(cancel_handle, False)


def _broker_error(message: str) -> ApplicationError:
    return _operation_error(message, "Check the local FSQ Python runtime and `fsq sandbox status` before retrying.", stage="start")


class _ProvisionCancelledError(Exception):
    """The foreground explicitly interrupted before the native launch."""


@contextlib.contextmanager
def _provision_cancel_event() -> Iterator[tuple[int, Callable[[], None]]]:
    import win32event
    from pywintypes import error as win32_error

    try:
        event = win32event.CreateEvent(None, True, False, None)
    except win32_error as exc:
        raise _broker_error("Could not create the Windows Sandbox provisioning cancel event.") from exc
    try:
        yield int(event), partial(win32event.SetEvent, event)
    finally:
        event.Close()


def start_managed_slot(
    user_root: Path,
    wsb_executable: Path,
    *,
    mounts: Sequence[QuickTestSandboxMount],
    setup: QuickTestSandboxSpec,
    ttl_seconds: int,
    reset: bool,
) -> dict[str, object]:
    """Wait for a detached broker; only the broker acquires the slot and starts WSB."""
    request: bytes | None = json.dumps({"mounts": [mount.model_dump(mode="json") for mount in mounts], "setup": setup.model_dump(mode="json"), "ttl_seconds": ttl_seconds, "reset": reset}).encode(
        "utf-8"
    )
    try:
        with (
            _provision_cancel_event() as (cancel_handle, cancel),
            _spawn_detached("_provision_main", [str(user_root), str(wsb_executable), str(cancel_handle)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cancel_handle=cancel_handle) as broker,
        ):
            try:
                while True:
                    try:
                        # Windows pipe reader threads need a bounded join so the
                        # foreground can handle Ctrl+C while the broker is queued.
                        response_bytes, _ = broker.communicate(request, timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        request = None  # The first call submitted the complete request.
            except KeyboardInterrupt:
                # Only an explicit interrupt signals cancellation. Closing the
                # foreground handles implicitly (e.g. TerminateProcess) does not.
                cancel()
                raise
    except OSError as exc:
        raise _broker_error("Could not run the Windows Sandbox provisioning broker.") from exc
    try:
        if broker.returncode == 0:
            response = json.loads(response_bytes)
            if isinstance(response.get("result"), dict):
                return response["result"]
            error = response["error"]
            raise ApplicationError(
                code=ApplicationErrorCode(error["code"]),
                category=ApplicationErrorCategory(error["category"]),
                message=error["message"],
                action=error["action"],
                details=error["details"],
            )
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise _broker_error("The Windows Sandbox provisioning broker returned an invalid response.") from exc
    raise _broker_error("The Windows Sandbox provisioning broker did not complete.")


def _provision_main() -> None:
    import win32event

    from ._windows_sandbox import _launch_with_mounts, _prepare_warm_sandbox, _wsb_slot

    root_arg, executable_arg, cancel_arg = sys.argv[1:]
    root, executable = Path(root_arg), Path(executable_arg)
    cancel_handle = int(cancel_arg)
    os.set_handle_inheritable(cancel_handle, False)

    def check_cancelled() -> None:
        if win32event.WaitForSingleObject(cancel_handle, 0) == win32event.WAIT_OBJECT_0:
            raise _ProvisionCancelledError

    def launch(mounts: Sequence[QuickTestSandboxMount]) -> str:
        check_cancelled()
        return _launch_with_mounts(executable, mounts)

    # The complete request is required before entering the slot transaction.
    # Setup commands travel only over this inherited pipe, not in command-line
    # arguments, persisted ownership records, or guest-writable control files.
    request = json.loads(sys.stdin.buffer.read())
    setup = QuickTestSandboxSpec.model_validate(request["setup"])
    mounts = tuple(QuickTestSandboxMount.model_validate(mount) for mount in request["mounts"])
    try:
        with slot_lock(check_cancelled=check_cancelled):
            result = _wsb_slot(root, executable).start(
                mounts=mounts,
                setup=setup,
                ttl_seconds=request["ttl_seconds"],
                reset=request["reset"],
                launch=launch,
                prepare=partial(_prepare_warm_sandbox, executable, setup),
            )
        response: dict[str, object] = {"result": result}
    except _ProvisionCancelledError:
        return
    except ApplicationError as exc:
        response = exc.to_record()

    # The launcher may have exited without reading. Its lifetime does not
    # determine whether the already completed transaction is kept.
    try:
        sys.stdout.buffer.write(json.dumps(response).encode("utf-8"))
    except OSError as exc:
        # Windows CRT writes to a disconnected anonymous pipe can report EINVAL.
        if exc.errno not in (errno.EPIPE, errno.EINVAL):
            raise


def _run_watchdog(slot: WsbSlot, wsb_id: str, token: str) -> None:
    while True:
        with slot_lock():
            delay = slot._watchdog_step(wsb_id, token)
        if delay is None:
            return
        time.sleep(delay)


def _watchdog_main() -> None:
    from ._windows_sandbox import _wsb_slot

    root, executable, wsb_id, token = sys.argv[1:]
    if not _is_uuid(wsb_id) or not _is_uuid(token):
        return

    slot = _wsb_slot(Path(root), Path(executable))
    with contextlib.suppress(ApplicationError):
        _run_watchdog(slot, wsb_id, token)
