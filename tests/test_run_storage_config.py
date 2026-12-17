# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path

import pytest
import yaml

from fsq_agent.config import load_ios_signing, load_platform_settings, refresh_provider_settings, resolve_run_store_root
from fsq_agent.models import ConfigurationError


def test_resolving_new_run_store_and_signing_does_not_initialize_user_state(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    assert resolve_run_store_root(user_root) == user_root / "quick-test"
    assert load_ios_signing(user_root) is None
    assert not user_root.exists()


def test_platform_preset_without_provider_does_not_read_malformed_user_config(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    user_root.mkdir()
    document = user_root / "config.yaml"
    document.write_bytes(b"not: [valid")
    settings = load_platform_settings("web", user_config_root=user_root, load_provider=False)
    assert settings.agent_runtime.user_config_root == user_root
    assert settings.agent_runtime.provider is None
    assert list(user_root.iterdir()) == [document]


def test_optional_provider_read_does_not_initialize_missing_user_config(tmp_path: Path) -> None:
    user_root = tmp_path / "user"
    loaded = load_platform_settings("web", user_config_root=user_root, initialize_missing=False)
    assert loaded.agent_runtime.provider is None
    assert not user_root.exists()


def test_optional_provider_read_keeps_existing_documents_and_credentials(tmp_path: Path) -> None:
    document = tmp_path / "config.yaml"
    document.write_bytes(b"version: 2\nprovider: {type: openai, model: gpt-5}\nworkspaces: ignored\n")
    key = tmp_path / "auth" / "openai.json"
    key.parent.mkdir()
    key.write_bytes(b'{"api_key":"test-openai-key"}')
    key_before = key.read_bytes()

    settings = load_platform_settings("web", user_config_root=tmp_path, load_provider=False)
    loaded = refresh_provider_settings(settings, tmp_path, initialize_missing=False)
    assert loaded.agent_runtime.provider == "openai"
    assert loaded.agent_runtime.auth_mode == "api_key"
    assert loaded.agent_runtime.api_key == "test-openai-key"
    assert yaml.safe_load(document.read_text(encoding="utf-8")) == {
        "version": 3,
        "provider": {"type": "openai", "auth_mode": "api_key", "model": "gpt-5"},
    }
    assert key.read_bytes() == key_before
    normalized_before = {path: path.read_bytes() for path in (document, key)}
    refresh_provider_settings(settings, tmp_path, initialize_missing=False)
    assert {path: path.read_bytes() for path in (document, key)} == normalized_before
    assert (tmp_path / ".config.lock").read_bytes() == b""


@pytest.mark.parametrize("component", ["quick-test", "quick-test/.fsq", "quick-test/.fsq/runs", "quick-test/.fsq/runs/ios", "quick-test/.fsq/suites"])
def test_managed_run_store_rejects_directory_redirects(tmp_path: Path, component: str) -> None:
    user_root = tmp_path / "user"
    outside = tmp_path / "outside"
    outside.mkdir()
    redirect = user_root / component
    redirect.parent.mkdir(parents=True)
    try:
        redirect.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")
    with pytest.raises(ConfigurationError, match="regular directories"):
        resolve_run_store_root(user_root)
    assert not list(outside.iterdir())


def test_ios_signing_reads_only_the_operator_file_and_preserves_bytes(tmp_path: Path) -> None:
    source = b"xcode_org_id: TEAMID\nxcode_signing_id: ' iPhone Developer '\nupdated_wda_bundle_id: com.example.wda\n"
    path = tmp_path / "ios-signing.yaml"
    path.write_bytes(source)
    signing = load_ios_signing(tmp_path)
    assert signing is not None
    assert (signing.xcode_org_id, signing.xcode_signing_id, signing.updated_wda_bundle_id) == ("TEAMID", "iPhone Developer", "com.example.wda")
    assert path.read_bytes() == source
    assert set(tmp_path.iterdir()) == {path}


@pytest.mark.parametrize("contents", ["xcode_org_id: SECRET_VALUE", "xcode_org_id: TEAM\nxcode_signing_id: ''", "xcode_org_id: TEAM\nxcode_signing_id: SECRET_VALUE\nunknown: true"])
def test_invalid_ios_signing_errors_offer_safe_operator_guidance(tmp_path: Path, contents: str) -> None:
    (tmp_path / "ios-signing.yaml").write_text(contents, encoding="utf-8")
    with pytest.raises(ConfigurationError, match=r"Check ios-signing\.yaml") as error:
        load_ios_signing(tmp_path)
    assert "SECRET_VALUE" not in str(error.value)
    assert not error.value.context
