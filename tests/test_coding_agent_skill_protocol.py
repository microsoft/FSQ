# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import re
import shlex
from pathlib import Path

import yaml
from click.testing import CliRunner

from fsq_agent.adapters.cli import main

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "fsq_agent/resources/skills/fsq"
SKILL_PATH = SKILL_DIR / "SKILL.md"
REFERENCE_BUDGETS = {
    "references/windows.md": (55, 80),
    "references/web.md": (40, 60),
    "references/mobile-and-macos.md": (55, 80),
    "references/install-and-upgrade.md": (45, 80),
    "references/provider-setup.md": (35, 65),
    "references/knowledge-and-drift-triage.md": (50, 85),
}
ALL_RESOURCE_PATHS = (
    "SKILL.md",
    *REFERENCE_BUDGETS,
    "assets/getting-started.web.fsq.yaml",
)
DESCRIPTION = (
    "Records and replays E2E UI test cases across Windows, Web, macOS, Android, and iOS "
    "from natural-language descriptions into reliably replayable YAML tests. Use when asked "
    "to create, record, run, or replay UI or E2E tests on a real app, or use FSQ."
)


def skill() -> str:
    return SKILL_PATH.read_text(encoding="utf-8")


def reference(relative: str) -> str:
    return (SKILL_DIR / relative).read_text(encoding="utf-8")


def markdown_documents() -> dict[str, str]:
    return {
        "SKILL.md": skill(),
        **{relative: reference(relative) for relative in REFERENCE_BUDGETS},
    }


def commands() -> list[tuple[str, list[str]]]:
    return [(doc_name, shlex.split(raw_cmd)) for doc_name, text in markdown_documents().items() for raw_cmd in re.findall(r"`(fsq [^`\n]+)`", text)]


def test_portable_skill_frontmatter_and_progressive_disclosure_structure() -> None:
    assert len(DESCRIPTION.split()) == 42
    assert len(DESCRIPTION) == 246
    assert "Use when " in DESCRIPTION
    assert not (SKILL_DIR / "references/platform-and-sandbox.md").exists()

    value = skill()
    assert value.startswith("---\n")
    assert value.count("\n---\n") == 1
    assert yaml.safe_load(value.split("---\n")[1]) == {"name": "fsq", "description": DESCRIPTION}

    skill_lines = len(value.splitlines())
    assert 130 <= skill_lines <= 165, f"SKILL.md line count {skill_lines} out of [130, 165]"

    docs = markdown_documents()
    assert len(docs) == 7

    linked_refs = re.findall(r"\]\((references/[A-Za-z0-9._/-]+\.md)\)", value)
    assert set(linked_refs) == set(REFERENCE_BUDGETS)
    assert linked_refs.index("references/windows.md") < linked_refs.index("references/web.md")
    assert linked_refs.index("references/web.md") < linked_refs.index("references/mobile-and-macos.md")

    for relative in ALL_RESOURCE_PATHS:
        path = SKILL_DIR / relative
        assert path.is_file(), relative
        assert b"\r\n" not in path.read_bytes(), f"CRLF detected in {relative}"

    for doc_name, text in docs.items():
        assert text.isascii(), f"Non-ASCII character in {doc_name}"
        assert "{{" not in text, doc_name
        assert "external_popups" not in text, f"Forbidden external_popups reference in {doc_name}"
        assert all(not line.endswith(" ") for line in text.splitlines()), f"Trailing space in {doc_name}"

    for relative, (min_lines, max_lines) in REFERENCE_BUDGETS.items():
        text = reference(relative)
        line_count = len(text.splitlines())
        assert min_lines <= line_count <= max_lines, f"{relative} line count {line_count} out of [{min_lines}, {max_lines}]"
        assert re.search(r"\]\((?:\./)?references/", text) is None, f"Nested reference link in {relative}"
        assert re.search(r"\]\((?!https?://|mailto:|#)[^)\s#]*\.md(?:[#)])", text) is None, f"Cross-reference markdown link in {relative}"


def test_every_skill_command_template_matches_real_parser(tmp_path: Path) -> None:
    values = {
        "<platform>": "windows",
        "<target-id>": "chrome",
        "<confirmed-goal>": "Verify https://example.test search",
        "<exact-url>": "https://example.test/path?q=%2f#part!",
        "<run-id>": "run-exact",
        "<exact-case-path>": str(tmp_path / "example.fsq.yaml"),
        "<app-target>": "edge-canary",
        "<package-id>": "com.example.app",
        "<serial>": "emulator-5554",
        "<udid>": "00008110-001234567890001E",
        "<module>/<slug>": "settings/dark-mode",
        "<base-url>": "https://example.openai.azure.com",
        "<deployment>": "gpt-5",
        "<host-dir>": str(tmp_path),
        "<guest-dir>": r"C:\fsq_data",
    }
    parsed = commands()
    assert parsed
    for doc_name, argv in parsed:
        mapped = [values.get(item, item) for item in argv[1:]]
        assert not any(item.startswith("<") and item.endswith(">") for item in mapped), (doc_name, argv)
        result = CliRunner().invoke(main, [*mapped, "--help"])
        assert result.exit_code == 0, (doc_name, argv, result.output)


def test_skill_guides_case_knowledge_provider_and_sandbox_commands_safely() -> None:
    parsed = [argv for _, argv in commands()]
    assert any("case" in argv and "create" in argv and "jsonl" in argv for argv in parsed)
    assert any("case" in argv and "test" in argv for argv in parsed)
    assert any("case" in argv and "format" in argv and "--check" in argv for argv in parsed)
    assert any("--write" in argv for argv in parsed)
    assert all(argv[1:3] == ["case", "format"] for argv in parsed if "--write" in argv)
    assert any(argv[1:] == ["knowledge", "check", "--json"] for argv in parsed)
    assert any("providers" in argv and "configure" in argv and "github_copilot" in argv and "--gh" in argv for argv in parsed)
    assert any("providers" in argv and "configure" in argv and "azure_openai" in argv and "--credential" in argv for argv in parsed)
    assert any("sandbox" in argv and "status" in argv and "--json" in argv for argv in parsed)
    assert any("sandbox" in argv and "mount" in argv and "--backend" in argv and "wsb" in argv for argv in parsed)
    assert any("sandbox" in argv and "stop" in argv and "--json" in argv for argv in parsed)
    assert any(argv[1:] == ["init", "--agent", "skill"] for argv in parsed)

    forbidden = {"quick-test", "--api-key", "ui", "--suggest", "secrets", "--secret-env"}
    assert all(not forbidden.intersection(argv) for argv in parsed)
    assert all("--platform" not in argv for argv in parsed if "init" in argv)

    for doc_name, text in markdown_documents().items():
        inline_spans = re.findall(r"`([^`\n]+)`", text)
        for span in inline_spans:
            if span.startswith("gh "):
                assert span == "gh auth status --hostname github.com" or span == "gh auth login", (doc_name, span)


def test_skill_separates_workspace_root_from_project_root_and_protects_fsq_yaml() -> None:
    text = skill()
    assert "<workspace-root>" in text
    assert "<project-root>" in text
    assert "fsq.yaml" in text
    assert "Never create or modify `fsq.yaml`" in text
    assert "## Security Boundaries" in text
    assert "gh auth token" in text
    assert "--show-token" in text
    assert "fsq.machine/v1" in text
    assert "save_case: false" in text
    assert "diagnosis" in text


def test_skill_documents_post_recording_case_quality_audit() -> None:
    text = skill()
    assert "case.hygiene.*" in text
    assert "assertVisible" in text
    assert "assertNotVisible" in text
    assert "assertState" in text
    assert "assertWithAI" in text
    assert 'fsq case format "<exact-case-path>" --check --json' in text
    assert 'fsq case format "<exact-case-path>" --write --json' in text


def test_skill_documents_cold_strict_replay_terminal_contract() -> None:
    text = skill()
    step3_section = text.split("### Step 3: Separately Confirmed Cold Strict Replay (`case test`)", 1)[1].split("\n## ", 1)[0]
    assert "fsq.machine/v1" in step3_section
    assert 'operation: "case.test"' in step3_section
    assert "terminal suite record" in step3_section
    assert "per-Case Run IDs" in step3_section
    assert "process exit status" in step3_section
    assert "`unknown`" in step3_section
    assert "Never auto-retry" in step3_section
    assert "Case YAML" in step3_section


def test_install_and_upgrade_reference_covers_three_branch_path_and_pure_uv() -> None:
    text = reference("references/install-and-upgrade.md")
    assert "fsq --output json --non-interactive --version" in text
    assert "uv tool dir --bin" in text
    assert "AstralSoftware.uv" in text
    assert "https://astral.sh/uv/install.ps1" in text
    assert "https://astral.sh/uv/install.sh" in text
    assert "uv tool install --force fsq-agent" in text
    assert "uv tool upgrade fsq-agent" in text
    assert "uv tool update-shell" in text
    assert ".agents/skills/fsq/" in text
    assert "fsq init --agent skill" in text
    assert "--no-overwrite" in text


def test_skill_uses_windows_first_ordering_and_platform_routing() -> None:
    text = skill()
    assert "`windows`, `web`, `macos`, `android`, and `ios`" in text
    assert 'fsq --output jsonl --non-interactive case create --platform windows --app "<app-target>" --sandbox wsb --save "<module>/<slug>" --goal "<confirmed-goal>"' in text
    assert text.index("references/windows.md") < text.index("references/web.md") < text.index("references/mobile-and-macos.md")


def test_provider_setup_reference_covers_secret_free_modes_without_web_fallback() -> None:
    text = reference("references/provider-setup.md")
    assert "gh auth status --hostname github.com" in text
    assert "GH_TOKEN" in text
    assert "GITHUB_TOKEN" in text
    assert "ghp_" in text
    assert "gh auth token" in text
    assert "--show-token" in text
    assert "fsq --output json --non-interactive providers configure github_copilot --gh" in text
    assert 'fsq --output json --non-interactive providers configure azure_openai --credential --base-url "<base-url>" --model "<deployment>"' in text
    assert "windows.sandbox: wsb" in text
    assert "assets/getting-started.web.fsq.yaml" not in text
    assert "Explicit Provider-Free Web Troubleshooting Fallback" not in text


def test_windows_reference_covers_presets_flag_prohibitions_spec_and_wsb() -> None:
    text = reference("references/windows.md")
    assert "Session 0" in text
    assert "fsq --output json --non-interactive doctor --platform windows" in text
    assert "fsq --output json --non-interactive doctor --sandbox wsb" in text
    for preset in ("edge", "edge-beta", "edge-dev", "edge-canary", "chrome", "notepad", "calculator"):
        assert f"`{preset}`" in text
    assert "--target-id" in text
    assert "--url" in text
    assert "exit 2" in text
    assert r"C:\fsq_app" in text
    assert "@'" in text
    assert "'@ | fsq --output jsonl --non-interactive case create --spec -" in text
    assert '"window_title_re"' in text
    assert '"launch_args"' in text
    assert '"mounts"' in text
    assert '"setup"' in text
    assert '"save_case": false' in text
    assert "target.app_id" in text
    assert "target.app_path" in text
    assert "external_popups" not in text
    assert "fsq sandbox status --json" in text
    assert 'fsq sandbox start --backend wsb --app "<app-target>"' in text
    assert 'fsq sandbox mount --backend wsb "<host-dir>" "<guest-dir>"' in text
    assert "fsq sandbox stop --json" in text

    preflight_section = text.split("## Desktop GUI Session Preflight and `doctor`", 1)[1].split("\n## ", 1)[0]
    assert "disposable-slot" in preflight_section
    assert "windows_sandbox_slot" in preflight_section
    assert "windows.sandbox_busy" in preflight_section
    assert "fsq sandbox status --json" in preflight_section
    assert "ExistingLogin" in preflight_section
    assert "unmanaged_wsb_running" in preflight_section

    lifecycle_section = text.split("## Warm Windows Sandbox Lifecycle", 1)[1]
    before_mutations, mutations_clause = lifecycle_section.split("Only **lifecycle mutations**", 1)
    assert "ordinary status check" in before_mutations
    assert "fsq sandbox status --json" in before_mutations
    assert "fsq sandbox status --json" not in mutations_clause
    assert 'fsq sandbox start --backend wsb --app "<app-target>"' in mutations_clause
    assert 'fsq sandbox mount --backend wsb "<host-dir>" "<guest-dir>"' in mutations_clause
    assert "start --reset" in mutations_clause
    assert "fsq sandbox stop --json" in mutations_clause
    assert "user confirmation" in mutations_clause


def test_web_reference_covers_channels_url_boundary_and_provider_free_fallback() -> None:
    text = reference("references/web.md")
    assert "DISPLAY" in text
    assert "WAYLAND_DISPLAY" in text
    assert "fsq --output json --non-interactive doctor --platform web" in text
    assert '--target-id "<target-id>"' in text
    assert '--device "<target-id>"' in text
    assert '--url "<exact-url>"' in text
    assert "--app" in text
    assert "--sandbox" in text
    assert 'fsq --output jsonl --non-interactive case create --platform web --target-id "<target-id>" --url "<exact-url>" --goal "<confirmed-goal>"' in text
    assert "assets/getting-started.web.fsq.yaml" in text
    assert "never as a prerequisite" in text.lower()
    assert 'fsq case format "<exact-case-path>" --check --json' in text
    assert 'fsq --output json --non-interactive case test "<exact-case-path>"' in text
    assert (SKILL_DIR / "assets/getting-started.web.fsq.yaml").is_file()


def test_mobile_and_macos_reference_covers_managed_appium_and_target_boundaries() -> None:
    text = reference("references/mobile-and-macos.md")
    assert "appium-connect-agent" in text
    assert 'fsq --output json --non-interactive doctor --platform "<platform>"' in text
    assert r'& "$(uv tool dir)\fsq-agent\Scripts\python.exe" -c' in text
    assert '"$(uv tool dir)/fsq-agent/bin/python" -c' in text
    assert "uv run python" in text
    assert "Runtime(LocalSettings()).install(InstallRequest())" in text
    assert "ensure_managed_driver('mac2')" in text
    assert "ensure_managed_driver('xcuitest')" in text
    assert 'fsq --output jsonl --non-interactive case create --platform macos --app "<app-target>" --goal "<confirmed-goal>"' in text
    assert 'fsq --output jsonl --non-interactive case create --platform android --target-id "<serial>" --app "<package-id>" --goal "<confirmed-goal>"' in text
    assert 'fsq --output jsonl --non-interactive case create --platform ios --target-id "<udid>" --app "<app-target>" --goal "<confirmed-goal>"' in text
    assert "wda_signing" in text
    assert "ios-signing.yaml" in text


def test_knowledge_and_drift_triage_reference_covers_layout_check_and_three_way_triage() -> None:
    text = reference("references/knowledge-and-drift-triage.md")
    assert "fsq-tests/knowledge/" in text
    assert "page_knowledge_index_v1" in text
    assert "32 KiB" in text
    assert "Entry Navigation" in text
    assert "Stable Locators" in text
    assert "Operations & Verification Surfaces" in text
    assert "Known Gotchas" in text
    assert "fsq knowledge check --json" in text
    assert "Knowledge drift" in text
    assert "Harness gap" in text
    assert "Product bug" in text
    assert "Strict Replay" in text
