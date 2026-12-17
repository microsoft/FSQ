# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import re
import shlex
from pathlib import Path

import yaml
from click.testing import CliRunner

from fsq_agent.adapters.cli import main

ROOT = Path(__file__).resolve().parents[1]
SKILL_PATH = ROOT / "fsq_agent/resources/skills/fsq/SKILL.md"
DESCRIPTION = "Guide FSQ UI testing from a natural-language goal using Case creation, strict replay, readiness checks, and persisted evidence."


def skill():
    return SKILL_PATH.read_text(encoding="utf-8")


def commands():
    return [shlex.split(text) for text in re.findall(r"`(fsq [^`\n]+)`", skill())]


def test_portable_skill_frontmatter():
    value = skill()
    assert value.startswith("---\n")
    assert yaml.safe_load(value.split("---\n")[1]) == {"name": "fsq", "description": DESCRIPTION}
    assert "{{" not in value


def test_every_skill_command_template_matches_real_parser(tmp_path):
    values = {
        "<platform>": "web",
        "<desktop-platform>": "macos",
        "<target-id>": "chrome",
        "<confirmed-goal>": "Verify https://example.test search",
        "<exact-url>": "https://example.test/path?q=%2f#part!",
        "<run-id>": "run-exact",
        "<exact-case-path>": str(tmp_path / "example.fsq.yaml"),
        "<app-target>": "edge-canary",
        "<module>/<slug>": "settings/dark-mode",
    }
    assert commands()
    for argv in commands():
        result = CliRunner().invoke(main, [*[values.get(item, item) for item in argv[1:]], "--help"])
        assert result.exit_code == 0, (argv, result.output)


def test_skill_guides_case_and_sandbox_commands_without_legacy_or_secret_mutations():
    parsed = commands()
    assert any("case" in argv and "create" in argv and "jsonl" in argv for argv in parsed)
    assert any("case" in argv and "test" in argv for argv in parsed)
    assert any("case" in argv and "format" in argv and "--check" in argv for argv in parsed)
    assert any("sandbox" in argv and "status" in argv for argv in parsed)
    forbidden = {"quick-test", "--api-key", "ui", "--suggest", "--write"}
    assert all(not forbidden.intersection(argv) for argv in parsed)
    assert all("--platform" not in argv for argv in parsed if "init" in argv)


def test_explicit_provider_free_fallback_is_not_default():
    text = skill().split("## Provider-free Web troubleshooting fallback", 1)[1]
    assert "assets/getting-started.web.fsq.yaml" in text
    assert "not a prerequisite for your Goal" in " ".join(text.split())
    assert (SKILL_PATH.parent / "assets/getting-started.web.fsq.yaml").is_file()


def test_skill_documents_project_knowledge_and_three_way_drift_triage():
    text = skill()
    assert "fsq-tests/knowledge/" in text
    assert "32 KiB" in text
    assert "Entry Navigation" in text
    assert "Stable Locators" in text
    assert "Operations & Verification Surfaces" in text
    assert "Known Gotchas" in text
    assert "Knowledge drift" in text
    assert "Harness gap" in text
    assert "Product bug" in text
    assert "Strict Replay" in text


def test_skill_documents_post_recording_case_quality_audit():
    text = skill()
    assert "## Post-recording Case quality audit" in text
    assert "Intent as source of truth" in text
    assert "Warning-only heuristics" in text
    assert "No assertion weakening" in text
    assert "Cold Strict Replay gate" in text
    assert "case.hygiene.*" in text
    assert "Detour / recovery sequences" in text
    assert "Lifecycle consistency" in text
    assert "Locator robustness" in text
    assert "Maintainability" in text
