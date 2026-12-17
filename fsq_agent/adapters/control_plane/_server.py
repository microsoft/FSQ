# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import stat
import tempfile
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from threading import Thread
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from fsq_agent import application
from fsq_agent.application import ApplicationError
from fsq_agent.application.contracts import runs as contracts
from fsq_agent.models import AndroidVisualAssertionPolicy, FsqAgentError, HarnessContext

from ._config import (
    ConfigAPIError,
    get_config,
    get_config_status,
    list_deepseek_config_models,
    list_google_gemini_config_models,
    list_kimi_config_models,
    list_openai_config_models,
    list_saved_github_config_models,
    map_config_exception,
    require_config_access,
    require_same_origin_write,
    save_azure_config,
    save_deepseek_config,
    save_github_config_model,
    save_google_gemini_config,
    save_kimi_config,
    save_openai_config,
    test_saved_connection,
)
from ._evidence import EvidenceProjection, read_replay_frames, read_screenshot, read_step_artifacts, read_ui_snapshot, safe_exception_message, safe_text
from ._provider_auth import ProviderAuthState
from ._replay import read_replay_video, replay_video_metadata, store_replay_video
from ._state import BusyError, ControlPlaneState, RequestNotFoundError

if TYPE_CHECKING:
    from collections.abc import Callable

    from ._execution import ExecutionHandle

_HISTORY_PREFIX = "/api/control-plane/history"
_HISTORY_HEADERS = {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_CONTROL_PLANE_HISTORY_PLATFORMS = ("android", "web", "windows", "macos", "ios")


@dataclass(frozen=True)
class _HistoryFile:
    path: Path
    size: int
    sha256: str | None = None


def _open_history_file(path: Path):
    path = path.absolute()
    if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
        descriptor = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in path.parts[1:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            return os.fdopen(os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor), "rb")
        finally:
            os.close(descriptor)
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("History file path changed.")
    return path.open("rb")


def _copy_verified_history_file(body: _HistoryFile, target) -> None:
    if not body.sha256 or body.size < 0 or body.size > 512 * 1024 * 1024:
        raise ValueError("History file identity is unavailable.")
    digest = hashlib.sha256()
    with _open_history_file(body.path) as source:
        observed = os.fstat(source.fileno())
        if not stat.S_ISREG(observed.st_mode) or observed.st_size != body.size:
            raise ValueError("History file identity changed.")
        remaining = body.size
        while remaining:
            content = source.read(min(65536, remaining))
            if not content:
                raise ValueError("History file changed while reading.")
            digest.update(content)
            target.write(content)
            remaining -= len(content)
        if source.read(1) or digest.hexdigest() != body.sha256:
            raise ValueError("History file integrity changed.")
    target.seek(0)


def _history_one(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name, [])
    if len(values) > 1 or (values and not values[0].strip()):
        raise ValueError(f"A single non-empty {name} is required.")
    return values[0] if values else None


def _history_route(path: str) -> tuple[str, str, tuple[str, ...]]:
    parts = tuple(unquote(part) for part in path.removeprefix(_HISTORY_PREFIX + "/").split("/"))
    if len(parts) < 2 or parts[0] not in _CONTROL_PLANE_HISTORY_PLATFORMS or any(not part or part in {".", ".."} or "/" in part or "\\" in part for part in parts):
        raise ValueError("Invalid historical Run address.")
    return parts[0], parts[1], parts[2:]


def _list_history(query: dict[str, list[str]], user_root: Path | None) -> dict[str, Any]:
    if set(query) - {"platform", "status", "mode", "case", "since", "limit"}:
        raise ValueError("Unsupported Run filter.")
    platform_filter = _history_one(query, "platform")
    if platform_filter is not None and platform_filter not in _CONTROL_PLANE_HISTORY_PLATFORMS:
        raise ValueError("platform must be one of android, web, windows, macos, or ios.")
    request = contracts.ListRunsRequest(
        user_config_root=user_root,
        platform=platform_filter,
        statuses=tuple(query.get("status", [])),
        mode=_history_one(query, "mode"),
        case_id=_history_one(query, "case"),
        since=_history_one(query, "since"),
        limit=int(_history_one(query, "limit") or 20),
    )
    return application.list_runs(request).model_dump(mode="json")


def _get_history(platform: str, run_id: str, query: dict[str, list[str]], user_root: Path | None) -> dict[str, Any]:
    if set(query) - {"baselineRunId", "relatedRunId"}:
        raise ValueError("Unsupported report query.")
    request = contracts.GetRunReportRequest(
        user_config_root=user_root,
        platform=platform,
        run_id=run_id,
        baseline_run_id=_history_one(query, "baselineRunId"),
        related_run_ids=tuple(query.get("relatedRunId", [])),
    )
    return application.get_run_report(request).model_dump(mode="json")


def _export_history(platform: str, run_id: str, body: dict[str, Any], user_root: Path | None) -> dict[str, Any]:
    if set(body) - {"format", "baselineRunId", "relatedRunIds"} or "format" not in body:
        raise ValueError("Choose one report format.")
    request = contracts.ExportRunReportRequest(
        user_config_root=user_root,
        platform=platform,
        run_id=run_id,
        format=body["format"],
        baseline_run_id=body.get("baselineRunId"),
        related_run_ids=body.get("relatedRunIds", ()),
    )
    result = application.export_run_report(request).model_dump(mode="json")
    result.pop("output_path", None)
    base = f"{_HISTORY_PREFIX}/{quote(platform, safe='')}/{quote(run_id, safe='')}/exports/{quote(str(result['export_id']), safe='')}/files"
    result["files"] = [
        {
            **{key: item[key] for key in ("file_id", "name", "mime_type", "size_bytes", "sha256") if key in item},
            "download_url": f"{base}/{quote(item['file_id'], safe='')}",
        }
        for item in result.get("files", [])
    ]
    return result


def _resolve_history_file(platform: str, run_id: str, suffix: tuple[str, ...], query: dict[str, list[str]], user_root: Path | None):
    if query:
        raise ValueError("Report file endpoints do not accept query fields.")
    if len(suffix) == 2 and suffix[0] == "artifacts":
        reference = {"kind": "source", "artifact_id": suffix[1]}
    elif len(suffix) == 4 and suffix[0] == "exports" and suffix[2] == "files":
        reference = {"kind": "export", "export_id": suffix[1], "file_id": suffix[3]}
    else:
        raise ValueError("Invalid report file address.")
    request = contracts.ResolveRunArtifactRequest(user_config_root=user_root, platform=platform, run_id=run_id, reference=reference)
    return application.resolve_run_artifact(request)


def _history_file_response(resolved) -> tuple[_HistoryFile, dict[str, str]]:
    filename = getattr(resolved, "filename", resolved.path.name)
    disposition = "inline" if resolved.mime_type in {"image/png", "image/jpeg", "image/webp"} else "attachment"
    headers = {**_HISTORY_HEADERS, "Content-Type": resolved.mime_type, "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename, safe='')}"}
    return _HistoryFile(resolved.path, resolved.size, getattr(resolved, "sha256", None)), headers


_API_PREFIX = "/api/control-plane"
_JSON_HEADERS = _HISTORY_HEADERS
_MAX_BODY_BYTES = 36 * 1024 * 1024


class _RunNotTerminalError(RuntimeError):
    pass


@dataclass(frozen=True)
class ControlPlaneServerOptions:
    host: str = "127.0.0.1"
    port: int = 8879
    open_browser: bool = True
    static_path: Path | None = None
    user_config_root: Path | None = None
    visual_assertion_policy_resolver: Callable[[HarnessContext, int], AndroidVisualAssertionPolicy | None] | None = None
    project_root: Path | None = None


class ControlPlaneServer:
    def __init__(self, options: ControlPlaneServerOptions | None = None) -> None:
        self.options = options or ControlPlaneServerOptions()
        self.state = ControlPlaneState()
        self._project_root = (self.options.project_root or Path.cwd()).expanduser().resolve()
        self._static_root = (self.options.static_path or Path(__file__).parent / "static").resolve()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: Thread | None = None
        self._handles: dict[str, ExecutionHandle] = {}
        self._provider_auth = ProviderAuthState(self.options.user_config_root)

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1]) if self._httpd is not None else self.options.port

    @property
    def url(self) -> str:
        return f"http://{self.options.host}:{self.port}"

    def start(self) -> None:
        if self._httpd is not None:
            return
        if self._entry_path() is None:
            raise FileNotFoundError(f"Control Plane frontend build not found under {self._static_root}. Run npm ci and npm run build.")
        self._httpd = _ControlPlaneHTTPServer((self.options.host, self.options.port), _RequestHandler, self)
        self._thread = Thread(target=self._httpd.serve_forever, name="fsq-control-plane-server", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        active = self.state.bootstrap()["activeTask"]
        if active is not None:
            self.state.request_cancel(active["requestId"])
            handle = self._handles.get(active["requestId"])
            if handle is not None:
                handle.cancel()
        self._provider_auth.shutdown()
        httpd = self._httpd
        self._httpd = None
        if httpd is None:
            return
        httpd.shutdown()
        httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None

    def handle_get(self, path: str, query: dict[str, list[str]] | None = None, *, peer_host: str | None = "127.0.0.1") -> tuple[int, Any, dict[str, str]]:
        query = query or {}
        try:
            if path == f"{_API_PREFIX}/quick-test/context":
                from ._quick_test import context

                self._require_config_access(peer_host)
                try:
                    return 200, context(self, query), dict(_JSON_HEADERS)
                except (TypeError, ValueError):
                    return 400, _error("invalid_quick_test", "Invalid Quick Test context fields.", "Select a supported platform and applicable device or browser."), dict(_JSON_HEADERS)
            if path == f"{_API_PREFIX}/quick-test/cases":
                from ._quick_test import QuickTestAPIError, list_project_cases

                self._require_config_access(peer_host)
                try:
                    return 200, list_project_cases(self, query), {**_JSON_HEADERS, "X-Content-Type-Options": "nosniff"}
                except QuickTestAPIError as exc:
                    return exc.status, _error(exc.code, exc.message, exc.action, details=exc.details), dict(_JSON_HEADERS)
                except (TypeError, ValueError):
                    return 400, _error("invalid_quick_test", "Invalid Quick Test cases query.", "Provide a supported platform filter or omit it."), dict(_JSON_HEADERS)
            if path.startswith(f"{_API_PREFIX}/quick-test/replay-batch/"):
                from ._quick_test import QuickTestAPIError, get_replay_batch

                self._require_config_access(peer_host)
                batch_id = unquote(path.removeprefix(f"{_API_PREFIX}/quick-test/replay-batch/")).strip()
                if not batch_id or "/" in batch_id:
                    return 404, _error("not_found", "Quick Test batch replay endpoint not found.", "Check the API path."), dict(_JSON_HEADERS)
                try:
                    return 200, get_replay_batch(self, batch_id), {**_JSON_HEADERS, "X-Content-Type-Options": "nosniff"}
                except QuickTestAPIError as exc:
                    return exc.status, _error(exc.code, exc.message, exc.action, details=exc.details), dict(_JSON_HEADERS)
            if path == _HISTORY_PREFIX or path.startswith(_HISTORY_PREFIX + "/"):
                self._require_config_access(peer_host)
                if path == _HISTORY_PREFIX:
                    return 200, _list_history(query, self.options.user_config_root), dict(_HISTORY_HEADERS)
                platform, run_id, suffix = _history_route(path)
                if not suffix:
                    return 200, _get_history(platform, run_id, query, self.options.user_config_root), dict(_HISTORY_HEADERS)
                resolved = _resolve_history_file(platform, run_id, suffix, query, self.options.user_config_root)
                body, headers = _history_file_response(resolved)
                return 200, body, headers
            if path == f"{_API_PREFIX}/config":
                self._require_config_access(peer_host)
                return 200, get_config(self.options.user_config_root), dict(_JSON_HEADERS)
            if path == f"{_API_PREFIX}/config/status":
                self._require_config_access(peer_host)
                return 200, get_config_status(self.options.user_config_root), dict(_JSON_HEADERS)
            auth_request_id = _device_flow_route_or_none(path)
            if auth_request_id is not None:
                self._require_config_access(peer_host)
                return 200, self._provider_auth.get(auth_request_id), dict(_JSON_HEADERS)
            if path == f"{_API_PREFIX}/bootstrap":
                self._require_config_access(peer_host)
                return 200, self.state.bootstrap(), dict(_JSON_HEADERS)
            request_id, suffix = _run_route_or_empty(path)
            if request_id is None:
                return 404, _error("not_found", "Control Plane endpoint not found.", "Check the API path."), dict(_JSON_HEADERS)
            self._require_config_access(peer_host)
            if suffix == "":
                if self.state.snapshot(request_id).get("terminal"):
                    self._hydrate_evidence(request_id)
                return 200, self.state.snapshot(request_id), dict(_JSON_HEADERS)
            if suffix == "/screen":
                self._hydrate_evidence(request_id)
                artifact, _ = self.state.artifact(request_id, "screenshot")
                data, headers = read_screenshot(artifact)
                frozen_platform = str(self.state.snapshot(request_id)["platform"])
                return 200, data, {**headers, "X-Evidence-Platform": frozen_platform, "Cache-Control": "no-store"}
            if suffix == "/ui-snapshot":
                self._hydrate_evidence(request_id)
                artifact, _ = self.state.artifact(request_id, "ui_snapshot")
                payload, headers = read_ui_snapshot(artifact)
                return 200, payload, {**_JSON_HEADERS, **headers}
            if suffix.startswith("/step-artifacts/"):
                run_dir = self._terminal_run_dir(request_id)
                step_id = unquote(suffix.removeprefix("/step-artifacts/")).strip()
                payload = read_step_artifacts(run_dir, step_id)
                snapshot = self.state.snapshot(request_id)
                try:
                    report = _get_history(snapshot["platform"], snapshot["runId"], {}, self.options.user_config_root)["report"]
                    payload["comparison"] = next((item for item in report.get("comparison", {}).get("before_after", []) if item.get("step_execution_id") == step_id), None)
                    normalized = {item.get("artifact_id"): item for item in report.get("artifacts", []) if item.get("step_execution_id") == step_id}
                    for item in payload["artifacts"]:
                        projected = normalized.get(item.get("artifactId"), {})
                        if not projected or projected.get("availability") != "available" or projected.get("display_availability") == "omitted":
                            item.pop("content", None)
                            item.pop("contentBase64", None)
                            item.update(availability=projected.get("availability", "unavailable"), error=projected.get("unavailable_reason") or "Validated evidence is unavailable.")
                        elif item.get("kind") == "ui_snapshot":
                            item.pop("content", None)
                            if isinstance(projected.get("content"), str):
                                item["content"] = projected["content"]
                            else:
                                item.update(availability="unavailable", error=projected.get("unavailable_reason") or "Validated snapshot content is unavailable.")
                        if isinstance(projected.get("normalized_content"), str):
                            item["normalizedContent"] = projected["normalized_content"]
                        item["truncated"] = bool(item.get("truncated") or projected.get("truncated"))
                        for source, target in (("redacted", "redacted"), ("transformed", "transformed"), ("display_transformed", "displayTransformed")):
                            item[target] = bool(item.get(target) or projected.get(source))
                        for source, target in (
                            ("coverage", "coverage"),
                            ("compaction", "compaction"),
                            ("capture_occurrence", "captureOccurrence"),
                            ("capture_reason", "captureReason"),
                            ("attempt_index", "attemptIndex"),
                            ("step_execution_id", "stepExecutionId"),
                        ):
                            if projected.get(source) is not None:
                                item[target] = projected[source]
                except (ApplicationError, ValueError, OSError):
                    payload["comparison"] = {"status": "unavailable", "reason": "Persisted snapshot comparison is unavailable.", "rows": []}
                return 200, payload, dict(_JSON_HEADERS)
            if suffix == "/replay":
                return 200, read_replay_frames(self._terminal_run_dir(request_id)), dict(_JSON_HEADERS)
            if suffix == "/replay-video":
                video_url = f"{_API_PREFIX}/runs/{request_id}/replay-video/file"
                return 200, replay_video_metadata(self._terminal_run_dir(request_id), video_url), dict(_JSON_HEADERS)
            if suffix == "/stream":
                return 400, _error("sse_required", "Use an SSE client for the stream endpoint.", "Connect with EventSource."), dict(_JSON_HEADERS)
            return 404, _error("not_found", "Control Plane endpoint not found.", "Check the API path."), dict(_JSON_HEADERS)
        except ConfigAPIError as exc:
            return exc.status, _error(exc.code, exc.message, exc.action), dict(_JSON_HEADERS)
        except RequestNotFoundError:
            return 404, _error("request_not_found", "Run request not found.", "Reload Control Plane to find the active request."), dict(_JSON_HEADERS)
        except FileNotFoundError as exc:
            return 404, _error("evidence_unavailable", str(exc), "Wait for evidence capture or select another evidence view."), dict(_JSON_HEADERS)
        except OverflowError as exc:
            return 413, _error("evidence_too_large", str(exc), "Inspect the persisted artifact outside the Control Plane display."), dict(_JSON_HEADERS)
        except _RunNotTerminalError as exc:
            return 409, _exception_error("run_not_terminal", exc, "Wait for the run to finish."), dict(_JSON_HEADERS)
        except ApplicationError as exc:
            return 400, _error(exc.code.value, exc.message, exc.action or "Repair configuration and recheck.", details=exc.details), dict(_JSON_HEADERS)
        except (ValueError, FsqAgentError) as exc:
            return 400, _exception_error("invalid_request", exc, "Correct the request and retry."), dict(_JSON_HEADERS)
        except OSError as exc:
            return 503, _exception_error("unavailable", exc, "Verify local platform configuration and retry."), dict(_JSON_HEADERS)
        except Exception as exc:  # noqa: BLE001 - HTTP boundary does not expose tracebacks.
            return 500, _exception_error("internal_error", exc, "Retry or inspect the local server logs.", unexpected=True), dict(_JSON_HEADERS)

    def handle_post(
        self,
        path: str,
        body: dict[str, Any],
        *,
        query: dict[str, list[str]] | None = None,
        peer_host: str | None = "127.0.0.1",
        origin: str | None = None,
        host: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if path == f"{_API_PREFIX}/quick-test/runs":
            from ._quick_test import start

            try:
                self._require_config_access(peer_host)
                require_same_origin_write(origin, host)
                return 202, start(self, body)
            except ConfigAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action)
            except BusyError:
                return 409, _error("busy", "Another Control Plane task is active.", "Wait for the active task or cancel it.")
            except (TypeError, ValueError):
                return 400, _error("invalid_quick_test", "Invalid Quick Test start fields.", "Supply a goal, platform, and applicable device or browser only.")
        if path == f"{_API_PREFIX}/quick-test/name-suggestion":
            from ._quick_test import QuickTestAPIError, suggest_case_name

            try:
                self._require_config_access(peer_host)
                require_same_origin_write(origin, host)
                return 200, suggest_case_name(self, body)
            except ConfigAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action)
            except QuickTestAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action, details=exc.details)
        if path == f"{_API_PREFIX}/quick-test/save-case":
            from ._quick_test import QuickTestAPIError, save_case

            try:
                self._require_config_access(peer_host)
                require_same_origin_write(origin, host)
                return 200, save_case(self, body)
            except ConfigAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action)
            except QuickTestAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action, details=exc.details)
        if path == f"{_API_PREFIX}/quick-test/replay":
            from ._quick_test import QuickTestAPIError, start_replay

            try:
                self._require_config_access(peer_host)
                require_same_origin_write(origin, host)
                return 202, start_replay(self, body)
            except ConfigAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action)
            except BusyError:
                return 409, _error("busy", "Another Control Plane task is active.", "Wait for the active task or cancel it.")
            except QuickTestAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action, details=exc.details)
            except (TypeError, ValueError):
                return 400, _error("invalid_quick_test", "Invalid Quick Test replay fields.", "Provide a valid fsq-tests/ case path and optional overrides.")
        if path == f"{_API_PREFIX}/quick-test/replay-batch":
            from ._quick_test import QuickTestAPIError, start_replay_batch

            try:
                self._require_config_access(peer_host)
                require_same_origin_write(origin, host)
                return 202, start_replay_batch(self, body)
            except ConfigAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action)
            except QuickTestAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action, details=exc.details)
            except (TypeError, ValueError):
                return 400, _error("invalid_quick_test", "Invalid Quick Test batch replay fields.", "Provide valid fsq-tests/ casePaths and optional overrides.")
        if path.startswith(f"{_API_PREFIX}/quick-test/replay-batch/") and path.endswith("/cancel"):
            from ._quick_test import QuickTestAPIError, cancel_replay_batch

            batch_id = unquote(path.removeprefix(f"{_API_PREFIX}/quick-test/replay-batch/").removesuffix("/cancel")).strip()
            if not batch_id or "/" in batch_id:
                return 404, _error("not_found", "Quick Test batch replay endpoint not found.", "Check the API path.")
            try:
                self._require_config_access(peer_host)
                require_same_origin_write(origin, host)
                return 200, cancel_replay_batch(self, batch_id)
            except ConfigAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action)
            except QuickTestAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action, details=exc.details)
        if path.startswith(_HISTORY_PREFIX + "/"):
            try:
                self._require_config_access(peer_host)
                require_same_origin_write(origin, host)
                platform, run_id, suffix = _history_route(path)
                if suffix != ("exports",):
                    return 404, _error("not_found", "Report export endpoint not found.", "Check the API path.")
                if query:
                    return 400, _error("invalid_export", "Report exports do not accept query fields.", "Supply the export format in the request body.")
                return 201, _export_history(platform, run_id, body, self.options.user_config_root)
            except ConfigAPIError as exc:
                return exc.status, _error(exc.code, exc.message, exc.action)
            except ApplicationError as exc:
                return 400, _error(exc.code.value, exc.message, exc.action or "Inspect the Run and retry.", details=exc.details)
            except (TypeError, ValueError):
                return 400, _error("invalid_export", "Invalid report export request.", "Select one supported format.")
            except Exception as exc:  # noqa: BLE001 - transport boundary exposes only safe errors.
                return 500, _exception_error("export_failed", exc, "Inspect the Run and retry.", unexpected=True)
        if path.startswith(f"{_API_PREFIX}/config/"):
            return self._handle_config_write("POST", path, body, peer_host=peer_host, origin=origin, host=host)
        request_id, suffix = _run_route_or_empty(path)
        if request_id is None or suffix not in {"/cancel", "/replay-video"}:
            return 404, _error("not_found", "Control Plane endpoint not found.", "Check the API path.")
        try:
            self._require_config_access(peer_host)
            require_same_origin_write(origin, host)
            if suffix == "/replay-video":
                stored = store_replay_video(self._terminal_run_dir(request_id), body.get("mimeType"), body.get("videoBase64"))
                return 200, {**stored, "videoUrl": f"{_API_PREFIX}/runs/{request_id}/replay-video/file"}
            snapshot = self.state.request_cancel(request_id)
            handle = self._handles.get(request_id)
            if handle is not None:
                handle.cancel()
        except ConfigAPIError as exc:
            return exc.status, _error(exc.code, exc.message, exc.action)
        except RequestNotFoundError:
            return 404, _error("request_not_found", "Run request not found.", "Reload Control Plane to find the active request.")
        except FileNotFoundError as exc:
            return 404, _exception_error("evidence_unavailable", exc, "Wait for evidence capture or select another evidence view.")
        except ValueError as exc:
            return 400, _exception_error("invalid_request", exc, "Correct the request and retry.")
        except OverflowError as exc:
            return 413, _exception_error("body_too_large", exc, "Upload a smaller replay video.")
        except _RunNotTerminalError as exc:
            return 409, _exception_error("run_not_terminal", exc, "Wait for the run to finish.")
        except OSError as exc:
            return 503, _exception_error("replay_video_unavailable", exc, "Check local Run file permissions and retry.")
        else:
            return 200, snapshot

    def handle_replay_video_file(self, request_id: str, range_header: str | None) -> tuple[int, bytes, dict[str, str]]:
        return read_replay_video(self._terminal_run_dir(request_id), range_header)

    def handle_put(
        self,
        path: str,
        body: dict[str, Any],
        *,
        peer_host: str | None = "127.0.0.1",
        origin: str | None = None,
        host: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if not path.startswith(f"{_API_PREFIX}/config/"):
            return 404, _error("not_found", "Control Plane endpoint not found.", "Check the API path.")
        return self._handle_config_write("PUT", path, body, peer_host=peer_host, origin=origin, host=host)

    def handle_delete(
        self,
        path: str,
        *,
        peer_host: str | None = "127.0.0.1",
        origin: str | None = None,
        host: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if not path.startswith(f"{_API_PREFIX}/config/"):
            return 404, _error("not_found", "Control Plane endpoint not found.", "Check the API path.")
        return self._handle_config_write("DELETE", path, {}, peer_host=peer_host, origin=origin, host=host)

    def _handle_config_write(
        self,
        method: str,
        path: str,
        body: dict[str, Any],
        *,
        peer_host: str | None,
        origin: str | None,
        host: str | None,
    ) -> tuple[int, dict[str, Any]]:
        try:
            self._require_config_access(peer_host)
            require_same_origin_write(origin, host)
            if method == "POST" and path == f"{_API_PREFIX}/config/openai/models":
                return 200, list_openai_config_models(body)
            if method == "POST" and path == f"{_API_PREFIX}/config/deepseek/models":
                return 200, list_deepseek_config_models(body)
            if method == "POST" and path == f"{_API_PREFIX}/config/google-gemini/models":
                return 200, list_google_gemini_config_models(body)
            if method == "POST" and path == f"{_API_PREFIX}/config/kimi/models":
                return 200, list_kimi_config_models(body)
            if method == "POST" and path == f"{_API_PREFIX}/config/github/models":
                return 200, list_saved_github_config_models(body, self.options.user_config_root)
            if method == "PUT" and path == f"{_API_PREFIX}/config/google-gemini":
                return 200, save_google_gemini_config(body, self.options.user_config_root)
            if method == "PUT" and path == f"{_API_PREFIX}/config/kimi":
                return 200, save_kimi_config(body, self.options.user_config_root)
            if method == "PUT" and path == f"{_API_PREFIX}/config/openai":
                return 200, save_openai_config(body, self.options.user_config_root)
            if method == "PUT" and path == f"{_API_PREFIX}/config/deepseek":
                return 200, save_deepseek_config(body, self.options.user_config_root)
            if method == "PUT" and path == f"{_API_PREFIX}/config/azure":
                return 200, save_azure_config(body, self.options.user_config_root)
            if method == "PUT" and path == f"{_API_PREFIX}/config/github/model":
                return 200, save_github_config_model(body, self.options.user_config_root)
            if method == "POST" and path == f"{_API_PREFIX}/config/github/device-flow":
                return 202, self._provider_auth.start(body)
            models_auth_request_id = _device_flow_models_route_or_none(path)
            if method == "POST" and models_auth_request_id is not None:
                return 202, self._provider_auth.retry_models(models_auth_request_id, body)
            if method == "POST" and path == f"{_API_PREFIX}/config/test-connection":
                return 200, test_saved_connection(body, self.options.user_config_root)
            auth_request_id = _device_flow_route_or_none(path)
            if method == "PUT" and auth_request_id is not None:
                self._provider_auth.save(auth_request_id, body)
                return 200, get_config(self.options.user_config_root)
            if method == "DELETE" and auth_request_id is not None:
                return 200, self._provider_auth.cancel(auth_request_id)
            return 404, _error("not_found", "Control Plane Config endpoint not found.", "Check the API path and method.")
        except Exception as exc:  # noqa: BLE001 - Config boundary maps safe errors.
            mapped = map_config_exception(exc)
            return mapped.status, _error(mapped.code, mapped.message, mapped.action)

    def _require_config_access(self, peer_host: str | None) -> None:
        require_config_access(self.options.host, peer_host)

    def sse_snapshots(self, request_id: str, *, after_sequence: int = 0, timeout: float = 15.0):
        revision = -1
        sequence = max(0, after_sequence)
        while True:
            snapshot, revision = self.state.wait_for_update(request_id, after_sequence=sequence, revision=revision, timeout=timeout)
            events = snapshot.get("events") or []
            if events:
                sequence = max(sequence, *(int(event.get("sequence", 0)) for event in events))
            yield snapshot
            if snapshot.get("terminal"):
                return

    def static_response(self, request_path: str) -> tuple[int, bytes, str]:
        decoded = unquote(urlsplit(request_path).path)
        relative = PurePosixPath(decoded.lstrip("/"))
        if any(part in {"..", "."} for part in relative.parts):
            return 404, b"Not found", "text/plain; charset=utf-8"
        candidate = (self._static_root / Path(*relative.parts)).resolve()
        if _is_relative_to(candidate, self._static_root) and candidate.is_file():
            return 200, candidate.read_bytes(), mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if relative.suffix:
            return 404, b"Not found", "text/plain; charset=utf-8"
        entry = self._entry_path()
        if entry is None:
            return 404, b"Control Plane frontend build not found. Run npm ci and npm run build.", "text/plain; charset=utf-8"
        return 200, entry.read_bytes(), "text/html; charset=utf-8"

    def _hydrate_evidence(self, request_id: str) -> None:
        artifact, run_id = self.state.artifact(request_id, "screenshot")
        ui_artifact, _ = self.state.artifact(request_id, "ui_snapshot")
        if not run_id:
            return
        run_dir = self.state.run_directory(request_id)
        if not isinstance(run_dir, Path) or not run_dir.is_dir():
            return
        projection = EvidenceProjection(self.state, request_id, run_dir.parent)
        projection.bind_run(run_id)
        if not (artifact and ui_artifact):
            projection.load_persisted_manifest()
        projection.load_persisted_step_ids()

    def _terminal_run_dir(self, request_id: str) -> Path:
        snapshot = self.state.snapshot(request_id)
        if not snapshot.get("terminal"):
            raise _RunNotTerminalError("Run evidence is available after the run reaches a terminal state.")
        run_id = snapshot.get("runId")
        if not isinstance(run_id, str) or not run_id:
            raise FileNotFoundError("Run artifacts are unavailable.")
        run_dir = self.state.run_directory(request_id)
        if not isinstance(run_dir, Path) or not run_dir.is_dir():
            raise FileNotFoundError("Run artifacts are unavailable.")
        return run_dir

    def _entry_path(self) -> Path | None:
        candidates = (self._static_root / "control-plane" / "index.html", self._static_root / "index.html")
        return next((path for path in candidates if path.is_file()), None)


class _ControlPlaneHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, control_plane: ControlPlaneServer) -> None:
        self.control_plane = control_plane
        super().__init__(address, handler)


class _RequestHandler(BaseHTTPRequestHandler):
    server: _ControlPlaneHTTPServer

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        if parsed.path.startswith(_API_PREFIX):
            request_id, suffix = _run_route_or_empty(parsed.path)
            if request_id and suffix in {"/stream", "/replay-video/file"}:
                try:
                    self.server.control_plane._require_config_access(self.client_address[0])
                except ConfigAPIError as exc:
                    self._send(exc.status, _error(exc.code, exc.message, exc.action), _JSON_HEADERS)
                    return
            if request_id and suffix == "/stream":
                self._send_sse(request_id, query)
                return
            if request_id and suffix == "/replay-video/file":
                try:
                    status, body, headers = self.server.control_plane.handle_replay_video_file(request_id, self.headers.get("Range"))
                    self._send(status, body, headers)
                except RequestNotFoundError:
                    self._send(404, _error("request_not_found", "Run request not found.", "Reload Control Plane."), _JSON_HEADERS)
                except FileNotFoundError as exc:
                    self._send(404, _error("evidence_unavailable", str(exc), "Wait for replay generation."), _JSON_HEADERS)
                except (_RunNotTerminalError, ValueError) as exc:
                    self._send(409 if isinstance(exc, _RunNotTerminalError) else 416, _error("invalid_range", str(exc), "Retry with a valid range after completion."), _JSON_HEADERS)
                return
            status, body, headers = self.server.control_plane.handle_get(parsed.path, query, peer_host=self.client_address[0])
            self._send(status, body, headers)
            return
        status, body, content_type = self.server.control_plane.static_response(self.path)
        self._send(status, body, {"Content-Type": content_type})

    def do_POST(self) -> None:
        self._handle_json_write("POST")

    def do_PUT(self) -> None:
        self._handle_json_write("PUT")

    def do_DELETE(self) -> None:
        self._handle_json_write("DELETE")

    def _handle_json_write(self, method: str) -> None:
        parsed = urlsplit(self.path)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            limit = 128 * 1024 if parsed.path == f"{_API_PREFIX}/quick-test/runs" else _MAX_BODY_BYTES
            if length < 0:
                raise ValueError("Invalid body length.")  # noqa: TRY301 -- handled as invalid JSON at the HTTP boundary.
            if length > limit:
                self._send(413, _error("body_too_large", "Request body is too large.", "Send a smaller JSON request."), _JSON_HEADERS)
                return
            body = _decode_json_body(self.rfile.read(length))
        except (TypeError, ValueError, json.JSONDecodeError):
            self._send(400, _error("invalid_json", "Request body must be a JSON object.", "Correct the request body."), _JSON_HEADERS)
            return
        request_kwargs = {
            "peer_host": self.client_address[0],
            "origin": self.headers.get("Origin"),
            "host": self.headers.get("Host"),
        }
        if method == "POST":
            query = parse_qs(parsed.query, keep_blank_values=True) if parsed.path.startswith(_HISTORY_PREFIX + "/") else None
            status, payload = self.server.control_plane.handle_post(parsed.path, body, query=query, **request_kwargs)
        elif method == "PUT":
            status, payload = self.server.control_plane.handle_put(parsed.path, body, **request_kwargs)
        else:
            status, payload = self.server.control_plane.handle_delete(parsed.path, **request_kwargs)
        self._send(status, payload, _JSON_HEADERS)

    def log_message(self, format_string: str, *args: Any) -> None:
        return

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self.close_connection = True

    def _send_sse(self, request_id: str, query: dict[str, list[str]]) -> None:
        try:
            after = _after_sequence(query)
            snapshots = self.server.control_plane.sse_snapshots(request_id, after_sequence=after)
            snapshot = next(snapshots)
        except RequestNotFoundError:
            self._send(404, _error("request_not_found", "Run request not found.", "Reload Control Plane."), _JSON_HEADERS)
            return
        except ValueError as exc:
            self._send(400, _exception_error("invalid_request", exc, "Use a valid sequence and reconnect."), _JSON_HEADERS)
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            while True:
                events = snapshot.get("events") or []
                sequence = max((int(event.get("sequence", 0)) for event in events), default=after)
                payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
                self.wfile.write(f"id: {sequence}\nevent: snapshot\ndata: {payload}\n\n".encode())
                self.wfile.flush()
                if snapshot["terminal"]:
                    return
                snapshot = next(snapshots)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _send(self, status: int, body: Any, headers: dict[str, str]) -> None:
        if isinstance(body, _HistoryFile):
            with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as stream:
                try:
                    _copy_verified_history_file(body, stream)
                except (OSError, ValueError):
                    self._send(409, _error("artifact_changed", "Artifact changed or became unavailable before delivery.", "Reload the report and retry the download."), dict(_HISTORY_HEADERS))
                    return
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(body.size))
                self.end_headers()
                while chunk := stream.read(65536):
                    self.wfile.write(chunk)
            return
        if isinstance(body, bytes):
            encoded = body
        else:
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if urlsplit(self.path).path.startswith(_HISTORY_PREFIX):
            headers = {**headers, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def run_control_plane(options: ControlPlaneServerOptions) -> None:
    server = ControlPlaneServer(options)
    server.start()
    try:
        print(f"Control Plane: {server.url}")
        if options.open_browser:
            webbrowser.open(server.url)
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return
    finally:
        server.stop()


def _decode_json_body(raw: bytes) -> dict[str, Any]:
    body = json.loads(raw or b"{}")
    if not isinstance(body, dict):
        raise TypeError("Request body must be a JSON object.")
    return body


def _after_sequence(query: dict[str, list[str]]) -> int:
    values = query.get("afterSequence") or ["0"]
    if len(values) != 1:
        raise ValueError("afterSequence must be one non-negative integer.")
    value = int(values[0])
    if value < 0:
        raise ValueError("afterSequence must be non-negative.")
    return value


def _run_route(path: str) -> tuple[str, str]:
    prefix = f"{_API_PREFIX}/runs/"
    if not path.startswith(prefix):
        raise ValueError("Invalid run endpoint.")
    remainder = unquote(path.removeprefix(prefix))
    request_id, separator, suffix = remainder.partition("/")
    if not request_id:
        raise ValueError("request id is required.")
    return request_id, f"/{suffix}" if separator else ""


def _run_route_or_empty(path: str) -> tuple[str | None, str | None]:
    try:
        return _run_route(path)
    except ValueError:
        return None, None


def _device_flow_route_or_none(path: str) -> str | None:
    prefix = f"{_API_PREFIX}/config/github/device-flow/"
    if not path.startswith(prefix):
        return None
    auth_request_id = unquote(path.removeprefix(prefix))
    return auth_request_id if auth_request_id and "/" not in auth_request_id else None


def _device_flow_models_route_or_none(path: str) -> str | None:
    suffix = "/models"
    if not path.endswith(suffix):
        return None
    return _device_flow_route_or_none(path.removesuffix(suffix))


def _error(code: str, message: str, action: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": safe_text(message), "action": safe_text(action, limit=500)}
    if details:
        payload["details"] = _safe_details(details)
    return payload


def _exception_error(code: str, exc: BaseException, action: str, *, settings: Any | None = None, unexpected: bool = False) -> dict[str, Any]:
    return _error(code, safe_exception_message(exc, settings=settings, unexpected=unexpected, limit=1000), action)


def _safe_details(value: Any, *, depth: int = 0) -> Any:
    if depth >= 4:
        return "[details omitted]"
    if isinstance(value, dict):
        return {safe_text(key, limit=100): _safe_details(item, depth=depth + 1) for key, item in list(value.items())[:50]}
    if isinstance(value, list):
        return [_safe_details(item, depth=depth + 1) for item in value[:50]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return safe_text(value, limit=500)


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


__all__ = ["ControlPlaneServer", "ControlPlaneServerOptions", "run_control_plane"]
