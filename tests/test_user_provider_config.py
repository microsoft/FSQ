# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import errno
import json
import multiprocessing
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from fsq_agent.config import (
    activate_github_copilot_provider,
    load_platform_settings,
    load_settings,
    load_user_provider_config,
    refresh_provider_settings,
    save_azure_openai_provider,
    update_github_copilot_model,
    validate_provider_settings,
)
from fsq_agent.models import ConfigurationError

if TYPE_CHECKING:
    from multiprocessing.synchronize import Event


def _hold_windows_config_lock(user_root: Path, acquired: "Event", release: "Event") -> None:
    import msvcrt

    with (user_root / ".config.lock").open("a+b") as lock_file:
        lock_file.seek(0)
        msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
        try:
            acquired.set()
            assert release.wait(timeout=30), "Timed out waiting to release the test lock"
        finally:
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)


def _assert_provider_writer_is_excluded(lock_path: Path) -> None:
    with lock_path.open("r+b") as lock_file:
        if sys.platform == "win32":
            import msvcrt

            with pytest.raises(OSError) as caught:  # noqa: PT011 - Assert the lock contention errno, not the localized message.
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            assert caught.value.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}
        else:
            import fcntl

            with pytest.raises(BlockingIOError):
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _save_azure_repeatedly(user_root: Path, start: Any) -> None:
    start.wait()
    for index in range(20):
        save_azure_openai_provider(
            base_url="https://example.openai.azure.com",
            model=f"azure-{index}",
            api_key=f"azure-key-{index}",
            user_config_root=user_root,
        )


def _save_github_repeatedly(user_root: Path, start: Any) -> None:
    start.wait()
    for index in range(20):
        activate_github_copilot_provider(
            model=f"github-{index}",
            github_token={"access_token": f"github-token-{index}"},
            provider_token={"token": f"provider-token-{index}", "plan": "individual"},
            user_config_root=user_root,
        )


def _runtime_config(tmp_path: Path) -> Path:
    config_path = tmp_path / "platform.yaml"
    config_path.write_text(
        f"""
workspace:
  root_dir: {tmp_path.as_posix()}/workspace
agent_runtime:
  max_turns: 40
""",
        encoding="utf-8",
    )
    return config_path


def test_load_user_provider_config_initializes_explicit_unconfigured_state(tmp_path: Path) -> None:
    user_root = tmp_path / "user"

    config = load_user_provider_config(user_root)

    assert config.version == 3
    assert config.provider is None
    assert yaml.safe_load((user_root / "config.yaml").read_text(encoding="utf-8")) == {
        "version": 3,
        "provider": None,
    }
    assert (user_root / "auth").is_dir()


@pytest.mark.parametrize("version", [2, 3])
def test_load_user_provider_backfills_legacy_auth_mode_and_preserves_credentials(tmp_path: Path, version: int) -> None:
    user_root = tmp_path / "user"
    user_root.mkdir()
    (user_root / "config.yaml").write_text(
        f"""
version: {version}
provider:
  type: github_copilot
  model: copilot-model
workspaces: !historical [{{name: checkout, config_path: ../outside}}, null, 17]
""",
        encoding="utf-8",
    )
    auth_dir = user_root / "auth"
    auth_dir.mkdir()
    (auth_dir / "github-copilot-token.json").write_text('{"access_token":"github-token"}', encoding="utf-8")
    (auth_dir / "github-copilot-provider-token.json").write_text(
        '{"token":"provider-token","plan":"individual"}',
        encoding="utf-8",
    )
    (auth_dir / "openai.json").write_text('{"api_key":"stale-openai-key"}', encoding="utf-8")

    config = load_user_provider_config(user_root)

    assert config.version == 3
    assert config.provider is not None
    assert config.provider.type == "github_copilot"
    assert config.provider.auth_mode == "device_flow"
    assert config.github_token == {"access_token": "github-token"}
    assert config.provider_token == {"token": "provider-token", "plan": "individual"}
    assert yaml.safe_load((user_root / "config.yaml").read_text(encoding="utf-8")) == {
        "version": 3,
        "provider": {"type": "github_copilot", "auth_mode": "device_flow", "model": "copilot-model"},
    }
    assert not (auth_dir / "openai.json").exists()


def test_provider_activation_writes_current_document_without_registry(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    user_root.mkdir()
    config_path = user_root / "config.yaml"
    config_path.write_text("version: 2\nprovider: null\nworkspaces: obsolete\n", encoding="utf-8")

    save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="azure-model",
        api_key="azure-key",
        user_config_root=user_root,
    )

    assert yaml.safe_load(config_path.read_text(encoding="utf-8")) == {
        "version": 3,
        "provider": {"type": "azure_openai", "auth_mode": "api_key", "model": "azure-model", "base_url": "https://example.openai.azure.com/openai/v1/"},
    }


@pytest.mark.parametrize("document", ["version: 4", "version: 3\nunknown: true", "version: 2\nprovider: {type: github_copilot, model: gpt, extra: true}"])
def test_provider_still_rejects_unsupported_or_unknown_fields(tmp_path: Path, document: str) -> None:
    (tmp_path / "config.yaml").write_text(document + "\nworkspaces: obsolete\n", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="Invalid user Provider configuration"):
        load_user_provider_config(tmp_path)


@pytest.mark.parametrize("previous", [None, "azure_openai", "github_copilot"])
def test_save_openai_provider_replaces_credentials_and_resolves_saved_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, previous: str | None) -> None:
    from fsq_agent.config import save_openai_provider

    user_root = tmp_path / "user"
    if previous == "azure_openai":
        save_azure_openai_provider(base_url="https://example.openai.azure.com", model="deployment", api_key="azure-key", user_config_root=user_root)
    elif previous == "github_copilot":
        activate_github_copilot_provider(model="gpt-5", github_token={"access_token": "github-token"}, provider_token={"token": "copilot-token", "plan": "individual"}, user_config_root=user_root)
    monkeypatch.setenv("OPENAI_API_KEY", "environment-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://other.example/v1/")
    saved = save_openai_provider(model=" gpt-5 ", api_key=" saved-openai-key ", user_config_root=user_root)
    loaded = load_user_provider_config(user_root)
    assert saved.provider is not None
    assert saved.provider.model_dump() == {"type": "openai", "auth_mode": "api_key", "model": "gpt-5"}
    assert loaded.provider == saved.provider
    assert loaded.api_key == "saved-openai-key"
    assert "saved-openai-key" not in loaded.model_dump_json()
    assert json.loads((user_root / "auth" / "openai.json").read_text(encoding="utf-8")) == {"api_key": "saved-openai-key"}
    assert {path.name for path in (user_root / "auth").iterdir()} == {"openai.json"}
    settings = load_settings(_runtime_config(tmp_path), user_config_root=user_root)
    validate_provider_settings(settings)
    assert settings.agent_runtime.provider == "openai"
    assert settings.agent_runtime.base_url == "https://api.openai.com/v1/"
    assert settings.agent_runtime.model == "gpt-5"
    assert settings.agent_runtime.api_key == "saved-openai-key"
    assert settings.agent_runtime.github_token is None
    assert settings.agent_runtime.provider_token is None
    assert "saved-openai-key" not in settings.model_dump_json()


@pytest.mark.parametrize("replacement", ["azure_openai", "github_copilot"])
def test_replacing_openai_removes_its_credentials(tmp_path: Path, replacement: str) -> None:
    from fsq_agent.config import save_openai_provider

    save_openai_provider(model="gpt-5", api_key="openai-key", user_config_root=tmp_path)
    if replacement == "azure_openai":
        save_azure_openai_provider(base_url="https://example.openai.azure.com", model="deployment", api_key="azure-key", user_config_root=tmp_path)
    else:
        activate_github_copilot_provider(model="gpt-5", github_token={"access_token": "github-token"}, provider_token={"token": "copilot-token", "plan": "individual"}, user_config_root=tmp_path)
    assert not (tmp_path / "auth" / "openai.json").exists()
    assert load_user_provider_config(tmp_path).provider.type == replacement


@pytest.mark.parametrize("api_key", ["", " ", "replace-with-key"])
def test_invalid_openai_candidate_preserves_active_provider(tmp_path: Path, api_key: str) -> None:
    from fsq_agent.config import save_openai_provider

    original = save_azure_openai_provider(base_url="https://example.openai.azure.com", model="deployment", api_key="azure-key", user_config_root=tmp_path)
    with pytest.raises(ConfigurationError) as caught:
        save_openai_provider(model="gpt-5", api_key=api_key, user_config_root=tmp_path)
    assert caught.value.context == {"provider": "openai", "reason": "invalid_candidate"}
    assert load_user_provider_config(tmp_path).provider == original.provider
    assert load_user_provider_config(tmp_path).api_key == "azure-key"


@pytest.mark.parametrize("rollback_succeeds", [True, False])
def test_openai_failed_transaction_reports_only_confirmed_rollback_as_storage(tmp_path, monkeypatch, rollback_succeeds):
    from fsq_agent.config import _user_provider, save_openai_provider

    original = save_azure_openai_provider(base_url="https://example.openai.azure.com", model="deployment", api_key="old-key", user_config_root=tmp_path)
    original_stage = _user_provider._stage_write
    attempts = 0

    def fail_candidate_once(path, payload):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("synthetic storage failure")
        return original_stage(path, payload)

    monkeypatch.setattr(_user_provider, "_stage_write", fail_candidate_once)
    if not rollback_succeeds:
        monkeypatch.setattr(_user_provider, "_restore_snapshots", lambda snapshots: False)
    with pytest.raises(ConfigurationError) as caught:
        save_openai_provider(model="gpt-5", api_key="candidate-key", user_config_root=tmp_path)
    assert caught.value.context == {"provider": "openai", "reason": "storage" if rollback_succeeds else "internal"}
    assert load_user_provider_config(tmp_path).provider == original.provider
    assert load_user_provider_config(tmp_path).api_key == "old-key"
    assert "candidate-key" not in str(caught.value)


def test_save_azure_provider_normalizes_and_keeps_secret_out_of_serialization(tmp_path: Path) -> None:
    user_root = tmp_path / "user"

    saved = save_azure_openai_provider(
        base_url="https://example.openai.azure.com/openai/responses?api-version=preview",
        model="  gpt-5.4  ",
        api_key="complete-local-key",
        user_config_root=user_root,
    )
    loaded = load_user_provider_config(user_root)

    assert saved.provider is not None
    assert saved.provider.type == "azure_openai"
    assert saved.provider.model == "gpt-5.4"
    assert saved.provider.base_url == "https://example.openai.azure.com/openai/v1/"
    assert loaded.provider == saved.provider
    assert loaded.api_key == "complete-local-key"
    assert "api_key" not in loaded.model_dump()
    assert json.loads((user_root / "auth" / "azure-openai.json").read_text(encoding="utf-8")) == {"api_key": "complete-local-key"}


def test_activate_github_provider_replaces_azure_only_after_complete_auth(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="azure-model",
        api_key="azure-key",
        user_config_root=user_root,
    )
    github_token = {"access_token": "github-token", "expires_at": 12345}
    provider_token = {"token": "provider-token", "expires_at": 67890, "plan": "individual"}

    saved = activate_github_copilot_provider(
        model="copilot-model",
        github_token=github_token,
        provider_token=provider_token,
        user_config_root=user_root,
    )

    assert saved.provider is not None
    assert saved.provider.type == "github_copilot"
    assert saved.provider.model == "copilot-model"
    assert saved.github_token == github_token
    assert saved.provider_token == provider_token
    assert not (user_root / "auth" / "azure-openai.json").exists()


def test_update_github_model_preserves_credential_files_byte_for_byte(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    activate_github_copilot_provider(
        model="gpt-5",
        github_token={"access_token": "github-token", "expires_at": 9999999999},
        provider_token={"token": "provider-token", "expires_at": 9999999999, "plan": "individual"},
        user_config_root=user_root,
    )
    github_path = user_root / "auth" / "github-copilot-token.json"
    provider_path = user_root / "auth" / "github-copilot-provider-token.json"
    github_before = github_path.read_bytes()
    provider_before = provider_path.read_bytes()

    saved = update_github_copilot_model(model="gpt-5.2", user_config_root=user_root)

    assert saved.provider is not None
    assert saved.provider.model == "gpt-5.2"
    assert github_path.read_bytes() == github_before
    assert provider_path.read_bytes() == provider_before


def test_update_github_model_requires_complete_active_github_configuration(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="azure-model",
        api_key="azure-key",
        user_config_root=user_root,
    )

    with pytest.raises(ConfigurationError, match="not the active Provider"):
        update_github_copilot_model(model="gpt-5.2", user_config_root=user_root)

    assert load_user_provider_config(user_root).provider.model == "azure-model"


def test_invalid_replacement_preserves_active_provider(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    active = activate_github_copilot_provider(
        model="copilot-model",
        github_token={"access_token": "github-token"},
        provider_token={"token": "provider-token", "plan": "individual"},
        user_config_root=user_root,
    )

    with pytest.raises(ConfigurationError, match="API key"):
        save_azure_openai_provider(
            base_url="https://example.openai.azure.com",
            model="azure-model",
            api_key=" ",
            user_config_root=user_root,
        )

    assert load_user_provider_config(user_root).provider == active.provider
    assert (user_root / "auth" / "github-copilot-token.json").exists()
    assert (user_root / "auth" / "github-copilot-provider-token.json").exists()


def test_optional_read_locks_legacy_metadata_and_credentials_as_one_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_bytes(b"version: 2\nprovider: {type: openai, model: gpt-5}\n")
    key_path = tmp_path / "auth" / "openai.json"
    key_path.parent.mkdir()
    key_path.write_bytes(b'{"api_key":"saved-key"}')
    credential = key_path.read_bytes()
    context = multiprocessing.get_context("spawn")
    writer = context.Process(target=_assert_provider_writer_is_excluded, args=(tmp_path / ".config.lock",))
    read_text = Path.read_text
    checked = False

    def read_with_writer_contending(path: Path, *args, **kwargs):
        nonlocal checked
        if path == key_path and not checked:
            checked = True
            writer.start()
            writer.join(timeout=10)
            assert writer.exitcode == 0
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_with_writer_contending)
    settings = load_platform_settings("web", user_config_root=tmp_path, load_provider=False)
    try:
        selected = refresh_provider_settings(settings, tmp_path, initialize_missing=False)
    finally:
        if writer.is_alive():
            writer.terminate()
            writer.join(timeout=5)
    assert selected.agent_runtime.model == "gpt-5"
    assert selected.agent_runtime.auth_mode == "api_key"
    assert selected.agent_runtime.api_key == "saved-key"
    assert yaml.safe_load(config_path.read_text(encoding="utf-8")) == {
        "version": 3,
        "provider": {"type": "openai", "auth_mode": "api_key", "model": "gpt-5"},
    }
    assert key_path.read_bytes() == credential


def test_optional_read_returns_empty_if_a_writer_starts_after_absence_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = tmp_path / "config.yaml"
    stat = Path.stat

    def stat_before_activation(path: Path, *args, **kwargs):
        try:
            return stat(path, *args, **kwargs)
        except FileNotFoundError:
            if path == config_path:
                patch.setattr(Path, "stat", stat)
                save_azure_openai_provider(base_url="https://example.openai.azure.com", model="new-model", api_key="new-key", user_config_root=tmp_path)
            raise

    settings = load_platform_settings("web", user_config_root=tmp_path, load_provider=False)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", stat_before_activation)
        first = refresh_provider_settings(settings, tmp_path, initialize_missing=False)
    assert first.agent_runtime.provider is None
    second = refresh_provider_settings(settings, tmp_path, initialize_missing=False)
    assert second.agent_runtime.provider == "azure_openai"
    assert second.agent_runtime.api_key == "new-key"


@pytest.mark.parametrize(
    ("provider", "filename", "payload"),
    [
        ("azure_openai", "azure-openai.json", None),
        ("azure_openai", "azure-openai.json", b'{"unused":"secret-canary"}'),
        ("azure_openai", "azure-openai.json", b'{"api_key": ["secret-canary"]}'),
        ("azure_openai", "azure-openai.json", b"\xffsecret-canary"),
        ("github_copilot", "github-copilot-token.json", b'{"access_token": " "}'),
        ("github_copilot", "github-copilot-provider-token.json", b'{"token":"secret-canary"}'),
        ("github_copilot", "github-copilot-provider-token.json", b'{"token":"secret-canary",'),
    ],
)
def test_optional_provider_read_rejects_bad_credentials_without_disclosing_or_replacing_them(tmp_path: Path, provider: str, filename: str, payload: bytes | None) -> None:
    metadata = {"type": provider, "model": "saved-model"}
    if provider == "azure_openai":
        metadata["base_url"] = "https://example.openai.azure.com/openai/v1/"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({"version": 3, "provider": metadata}), encoding="utf-8")
    auth = tmp_path / "auth"
    auth.mkdir()
    if provider == "github_copilot":
        (auth / "github-copilot-token.json").write_bytes(b'{"access_token":"saved-token"}')
        (auth / "github-copilot-provider-token.json").write_bytes(b'{"token":"saved-provider-token","plan":"individual"}')
    if payload is not None:
        (auth / filename).write_bytes(payload)
    before = {path: path.read_bytes() for path in (config_path, *auth.iterdir())}

    with pytest.raises(ConfigurationError) as caught:
        load_platform_settings("web", user_config_root=tmp_path, initialize_missing=False)

    assert "secret-canary" not in str(caught.value)
    assert "secret-canary" not in str(caught.value.context)
    assert caught.value.__cause__ is None
    assert {path: path.read_bytes() for path in (config_path, *auth.iterdir())} == before


def test_provider_replacement_is_serialized_across_processes(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    context = multiprocessing.get_context("spawn")
    start = context.Event()
    processes = [
        context.Process(target=_save_azure_repeatedly, args=(user_root, start)),
        context.Process(target=_save_github_repeatedly, args=(user_root, start)),
    ]
    try:
        for process in processes:
            process.start()
        start.set()
        for process in processes:
            process.join(timeout=30)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
            if process.pid is not None:
                process.join(timeout=5)

    saved = load_user_provider_config(user_root)
    assert saved.provider is not None
    if saved.provider.type == "azure_openai":
        assert saved.api_key.startswith("azure-key-")
        assert not (user_root / "auth" / "github-copilot-token.json").exists()
        assert not (user_root / "auth" / "github-copilot-provider-token.json").exists()
    else:
        assert saved.github_token is not None
        assert saved.provider_token is not None
        assert not (user_root / "auth" / "azure-openai.json").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows CRT file locking")
@pytest.mark.parametrize("lock_content", [b"", b"\0"])
def test_windows_provider_replacement_waits_past_native_lock_retry_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lock_content: bytes) -> None:
    import msvcrt

    user_root = tmp_path / "user"
    save_azure_openai_provider(base_url="https://example.openai.azure.com", model="azure-model", api_key="azure-key", user_config_root=user_root)
    config_path = user_root / "config.yaml"
    credentials_path = user_root / "auth" / "azure-openai.json"
    before = (config_path.read_bytes(), credentials_path.read_bytes())
    lock_path = user_root / ".config.lock"
    lock_path.write_bytes(lock_content)
    context = multiprocessing.get_context("spawn")
    acquired, release = context.Event(), context.Event()
    holder = context.Process(target=_hold_windows_config_lock, args=(user_root, acquired, release))
    native_locking = msvcrt.locking
    contention_errors: list[int] = []

    def locking(fd: int, mode: int, size: int) -> None:
        try:
            native_locking(fd, mode, size)
        except OSError as error:
            if mode == msvcrt.LK_LOCK and error.errno == errno.EDEADLK:
                contention_errors.append(error.errno)
                assert (config_path.read_bytes(), credentials_path.read_bytes()) == before
                assert not (user_root / "auth" / "github-copilot-token.json").exists()
                release.set()
            raise

    holder.start()
    try:
        assert acquired.wait(timeout=15), "Test process did not acquire the lock"
        with monkeypatch.context() as patch:
            patch.setattr(msvcrt, "locking", locking)
            saved = activate_github_copilot_provider(
                model="copilot-model",
                github_token={"access_token": "github-token"},
                provider_token={"token": "provider-token", "plan": "individual"},
                user_config_root=user_root,
            )
        holder.join(timeout=5)
        assert holder.exitcode == 0
    finally:
        release.set()
        holder.join(timeout=5)
        if holder.is_alive():
            holder.terminate()
            holder.join(timeout=5)

    assert contention_errors == [errno.EDEADLK]
    assert saved.provider is not None
    assert saved.provider.type == "github_copilot"
    assert load_user_provider_config(user_root).provider == saved.provider
    assert not credentials_path.exists()
    assert lock_path.read_bytes() == lock_content


@pytest.mark.skipif(sys.platform != "win32", reason="Windows CRT file locking")
@pytest.mark.parametrize("operation", ["load", "save"])
def test_windows_user_config_retries_repeated_lock_contention(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str) -> None:
    import msvcrt

    native_locking = msvcrt.locking
    attempts: list[int] = []
    unlocks: list[int] = []

    def locking(fd: int, mode: int, size: int) -> None:
        if mode == msvcrt.LK_LOCK:
            attempts.append(mode)
            if len(attempts) <= 2:
                raise OSError(errno.EDEADLK, "Lock contention")
        else:
            unlocks.append(mode)
        native_locking(fd, mode, size)

    monkeypatch.setattr(msvcrt, "locking", locking)
    if operation == "load":
        assert load_user_provider_config(tmp_path).provider is None
    else:
        saved = save_azure_openai_provider(base_url="https://example.openai.azure.com", model="azure-model", api_key="azure-key", user_config_root=tmp_path)
        assert saved.provider is not None
    assert attempts == [msvcrt.LK_LOCK] * 3
    assert unlocks == [msvcrt.LK_UNLCK]
    assert (tmp_path / ".config.lock").read_bytes() == b""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows CRT file locking")
@pytest.mark.parametrize("error_number", [errno.EACCES, errno.EBADF, errno.EINVAL, errno.EIO])
def test_windows_lock_io_errors_preserve_cause_and_active_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_number: int) -> None:
    import msvcrt

    active = save_azure_openai_provider(base_url="https://example.openai.azure.com", model="azure-model", api_key="azure-key", user_config_root=tmp_path)
    before = {path.relative_to(tmp_path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    failure = OSError(error_number, "Lock I/O failure")
    calls: list[int] = []

    def locking(fd: int, mode: int, size: int) -> None:
        calls.append(mode)
        raise failure

    with monkeypatch.context() as patch:
        patch.setattr(msvcrt, "locking", locking)
        with pytest.raises(ConfigurationError, match="Unable to lock user Provider configuration") as caught:
            save_azure_openai_provider(base_url="https://example.openai.azure.com", model="replacement", api_key="replacement-key", user_config_root=tmp_path)
    assert caught.value.__cause__ is failure
    assert calls == [msvcrt.LK_LOCK]
    assert {path.relative_to(tmp_path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before
    assert load_user_provider_config(tmp_path).provider == active.provider


@pytest.mark.skipif(sys.platform != "win32", reason="Windows CRT file locking")
def test_windows_lock_wait_preserves_interruption(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import msvcrt

    calls: list[int] = []

    def locking(fd: int, mode: int, size: int) -> None:
        calls.append(mode)
        if len(calls) == 1:
            raise OSError(errno.EDEADLK, "Lock contention")
        raise KeyboardInterrupt

    monkeypatch.setattr(msvcrt, "locking", locking)
    with pytest.raises(KeyboardInterrupt):
        load_user_provider_config(tmp_path)
    assert calls == [msvcrt.LK_LOCK] * 2
    assert not (tmp_path / "config.yaml").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows CRT file locking")
def test_windows_unlock_failure_is_not_retried_as_contention(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import msvcrt

    native_locking = msvcrt.locking
    failure = OSError(errno.EDEADLK, "Unlock failure")
    calls: list[int] = []

    def locking(fd: int, mode: int, size: int) -> None:
        calls.append(mode)
        if mode == msvcrt.LK_UNLCK:
            raise failure
        native_locking(fd, mode, size)

    with monkeypatch.context() as patch:
        patch.setattr(msvcrt, "locking", locking)
        with pytest.raises(OSError, match="Unlock failure") as caught:
            load_user_provider_config(tmp_path)
    assert caught.value is failure
    assert calls == [msvcrt.LK_LOCK, msvcrt.LK_UNLCK]
    assert load_user_provider_config(tmp_path).provider is None


def test_runtime_load_ignores_provider_environment_and_refreshes_only_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_root = tmp_path / "user"
    config_path = _runtime_config(tmp_path)
    monkeypatch.setenv("FSQ_LLM_PROVIDER", "azure_openai")
    monkeypatch.setenv("AZURE_OPENAI_BASE_URL", "https://environment.example/openai/v1/")
    monkeypatch.setenv("AZURE_OPENAI_MODEL", "environment-model")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "environment-key")

    settings = load_settings(config_path, user_config_root=user_root)

    assert settings.agent_runtime.provider is None
    assert settings.agent_runtime.model == ""
    assert settings.agent_runtime.base_url == ""
    assert settings.agent_runtime.api_key == ""
    with pytest.raises(ConfigurationError, match="not configured"):
        validate_provider_settings(settings)

    save_azure_openai_provider(
        base_url="https://saved.example.openai.azure.com",
        model="saved-model",
        api_key="saved-key",
        user_config_root=user_root,
    )
    refreshed = refresh_provider_settings(settings, user_config_root=user_root)

    assert refreshed is not settings
    assert refreshed.agent_runtime.provider == "azure_openai"
    assert refreshed.agent_runtime.model == "saved-model"
    assert refreshed.agent_runtime.base_url == "https://saved.example.openai.azure.com/openai/v1/"
    assert refreshed.agent_runtime.api_key == "saved-key"
    assert refreshed.agent_runtime.auth_mode == "api_key"
    assert refreshed.agent_runtime.max_turns == 40
    assert refreshed.workspace.root_dir == settings.workspace.root_dir


@pytest.mark.parametrize("version", [2, 3])
def test_azure_legacy_config_without_auth_mode_backfills_api_key(tmp_path: Path, version: int) -> None:
    user_root = tmp_path / "user"
    (user_root / "auth").mkdir(parents=True)
    config_path = user_root / "config.yaml"
    original_yaml = f"version: {version}\nprovider:\n  type: azure_openai\n  model: legacy-deploy\n  base_url: https://legacy.openai.azure.com/openai/v1/\n"
    config_path.write_text(original_yaml, encoding="utf-8")
    (user_root / "auth" / "azure-openai.json").write_text(json.dumps({"api_key": "legacy-key"}), encoding="utf-8")

    loaded = load_user_provider_config(user_root)

    assert loaded.provider is not None
    assert loaded.provider.type == "azure_openai"
    assert loaded.provider.auth_mode == "api_key"
    assert loaded.api_key == "legacy-key"
    assert yaml.safe_load(config_path.read_text(encoding="utf-8")) == {
        "version": 3,
        "provider": {
            "type": "azure_openai",
            "auth_mode": "api_key",
            "model": "legacy-deploy",
            "base_url": "https://legacy.openai.azure.com/openai/v1/",
        },
    }


def test_github_legacy_gh_cli_derives_backfills_and_yaml_authority_cleans_conflicts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.config import _user_provider as user_provider_mod

    user_root = tmp_path / "user"
    auth_dir = user_root / "auth"
    auth_dir.mkdir(parents=True)
    config_path = user_root / "config.yaml"
    config_path.write_text("version: 3\nprovider:\n  type: github_copilot\n  model: gpt-5.4\n", encoding="utf-8")
    (auth_dir / "github-copilot-token.json").write_text(json.dumps({"access_token": "gho_tok", "auth_source": "gh_cli"}), encoding="utf-8")
    (auth_dir / "github-copilot-provider-token.json").write_text(
        json.dumps({"token": "gho_tok", "plan": "business", "auth_mode": "direct_bearer", "auth_source": "gh_cli"}),
        encoding="utf-8",
    )

    loaded = load_user_provider_config(user_root)
    assert loaded.provider is not None
    assert loaded.provider.auth_mode == "gh_cli"
    assert yaml.safe_load(config_path.read_text(encoding="utf-8")) == {
        "version": 3,
        "provider": {"type": "github_copilot", "auth_mode": "gh_cli", "model": "gpt-5.4"},
    }

    # Explicit YAML auth_mode: device_flow takes precedence and scrubs conflicting gh_cli metadata.
    config_path.write_text("version: 3\nprovider:\n  type: github_copilot\n  auth_mode: device_flow\n  model: gpt-5.4\n", encoding="utf-8")
    reloaded = load_user_provider_config(user_root)
    assert reloaded.provider is not None
    assert reloaded.provider.auth_mode == "device_flow"
    assert reloaded.github_token == {"access_token": "gho_tok"}
    assert reloaded.provider_token == {"token": "gho_tok", "plan": "business"}
    assert json.loads((auth_dir / "github-copilot-token.json").read_text(encoding="utf-8")) == {"access_token": "gho_tok"}
    assert json.loads((auth_dir / "github-copilot-provider-token.json").read_text(encoding="utf-8")) == {"token": "gho_tok", "plan": "business"}

    # Read-only backfill degrades gracefully to in-memory normalization without failing reads.
    ro_root = tmp_path / "readonly"
    (ro_root / "auth").mkdir(parents=True)
    (ro_root / "config.yaml").write_text("version: 3\nprovider:\n  type: openai\n  model: gpt-5\n", encoding="utf-8")
    (ro_root / "auth" / "openai.json").write_text(json.dumps({"api_key": "ro-key"}), encoding="utf-8")
    monkeypatch.setattr(user_provider_mod, "_commit_replacement", lambda *_args, **_kwargs: (_ for _ in ()).throw(ConfigurationError("ro") if False else _raise_ro()))
    ro_loaded = load_user_provider_config(ro_root)
    assert ro_loaded.provider is not None
    assert ro_loaded.provider.auth_mode == "api_key"


def _raise_ro():
    err = ConfigurationError("readonly")
    err.__cause__ = PermissionError(errno.EACCES, "Permission denied")
    raise err


def test_azure_credential_mode_persists_without_auth_file_and_validates(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="old-deploy",
        api_key="old-secret",
        user_config_root=user_root,
    )
    assert (user_root / "auth" / "azure-openai.json").is_file()

    with pytest.raises(ConfigurationError) as rejected:
        save_azure_openai_provider(
            base_url="https://example.openai.azure.com",
            model="new-deploy",
            api_key="unexpected-secret",
            auth_mode="credential",
            user_config_root=user_root,
        )
    assert rejected.value.context == {"provider": "azure_openai", "auth_mode": "credential", "reason": "invalid_candidate"}
    assert load_user_provider_config(user_root).api_key == "old-secret"

    saved = save_azure_openai_provider(
        base_url="https://example.openai.azure.com",
        model="cred-deploy",
        auth_mode="credential",
        user_config_root=user_root,
    )
    assert saved.provider is not None
    assert saved.provider.auth_mode == "credential"
    assert saved.api_key == ""
    assert not (user_root / "auth" / "azure-openai.json").exists()
    assert yaml.safe_load((user_root / "config.yaml").read_text(encoding="utf-8")) == {
        "version": 3,
        "provider": {
            "type": "azure_openai",
            "auth_mode": "credential",
            "model": "cred-deploy",
            "base_url": "https://example.openai.azure.com/openai/v1/",
        },
    }

    settings = load_settings(_runtime_config(tmp_path), user_config_root=user_root)
    assert settings.agent_runtime.auth_mode == "credential"
    assert settings.agent_runtime.api_key == ""
    validate_provider_settings(settings)

    settings.agent_runtime.auth_mode = "api_key"
    with pytest.raises(ConfigurationError, match="API key"):
        validate_provider_settings(settings)


@pytest.mark.parametrize("rollback_succeeds", [True, False])
def test_azure_api_key_failed_transaction_classifies_rollback_outcome(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rollback_succeeds: bool) -> None:
    from fsq_agent.application import ApplicationError, ApplicationErrorCode, configure_azure_openai
    from fsq_agent.config import _user_provider, save_openai_provider

    original = save_openai_provider(model="gpt-5", api_key="old-key", user_config_root=tmp_path)
    original_stage = _user_provider._stage_write
    attempts = 0

    def fail_candidate_once(path, payload):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("synthetic storage failure")
        return original_stage(path, payload)

    monkeypatch.setattr("fsq_agent.providers._azure_openai.verify_azure_openai_candidate", lambda **_kwargs: None)
    monkeypatch.setattr(_user_provider, "_stage_write", fail_candidate_once)
    if not rollback_succeeds:
        monkeypatch.setattr(_user_provider, "_restore_snapshots", lambda snapshots: False)

    with pytest.raises(ApplicationError) as caught:
        configure_azure_openai(
            base_url="https://example.openai.azure.com",
            model="gpt-5.4",
            api_key="candidate-key",
            auth_mode="api_key",
            user_config_root=tmp_path,
        )

    assert caught.value.code == (ApplicationErrorCode.CONFIGURATION_INVALID if rollback_succeeds else ApplicationErrorCode.INTERNAL_ERROR)
    assert caught.value.details == {
        "provider": "azure_openai",
        "auth_mode": "api_key",
        "reason": "storage" if rollback_succeeds else "internal",
    }
    loaded = load_user_provider_config(tmp_path)
    assert loaded.provider == original.provider
    assert loaded.api_key == "old-key"
    assert "candidate-key" not in str(caught.value)
