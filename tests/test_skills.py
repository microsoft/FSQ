# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path

import pytest

from fsq_agent.models import FsqAgentError, SkillConfig
from fsq_agent.skills import SkillBundle, SkillLoader


def test_skill_loader_loads_markdown_file(tmp_path: Path) -> None:
    skill_path = tmp_path / "example.md"
    skill_path.write_text("Use configured tools only.", encoding="utf-8")

    bundles = SkillLoader(tmp_path).load([SkillConfig(name="example", path=skill_path)])

    assert len(bundles) == 1
    assert isinstance(bundles[0], SkillBundle)
    assert bundles[0].name == "example"
    assert bundles[0].instructions == "Use configured tools only."
    assert bundles[0].files == [skill_path]


def test_skill_loader_skips_missing_optional_skill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[str] = []
    monkeypatch.setattr("fsq_agent.skills._loader.logger.warning", lambda message, *args: messages.append(message % args))

    bundles = SkillLoader(tmp_path).load([SkillConfig(name="missing", path=Path("missing.md"))])

    assert bundles == []
    assert messages == [f"Skipping optional skill missing: Optional skill file does not exist. path={tmp_path / 'missing.md'}"]


def test_skill_loader_fails_missing_required_skill(tmp_path: Path) -> None:
    with pytest.raises(FsqAgentError, match="Required skill file") as exc_info:
        SkillLoader(tmp_path).load([SkillConfig(name="missing", path=Path("missing.md"), required=True)])

    assert exc_info.value.context == {"skill": "missing", "path": str(tmp_path / "missing.md")}


def test_repository_web_harness_skill_documents_snapshot_first_guidance() -> None:
    skill_path = Path(__file__).resolve().parents[1] / "fsq_agent" / "resources" / "skills" / "web-harness.md"

    bundles = SkillLoader(skill_path.parent).load([SkillConfig(name="web-harness", path=Path("web-harness.md"), required=True)])

    assert "Tool Selection" not in bundles[0].instructions
    assert "Snapshot-First Rules" in bundles[0].instructions
    assert "Tool Usage Error Recovery" in bundles[0].instructions
    assert "ui_snapshot" in bundles[0].instructions
    assert "assert_text" in bundles[0].instructions
    assert "ref-free role/name hierarchy" in bundles[0].instructions
    assert "unique `within` scope" in bundles[0].instructions
    assert "order-sensitive last resort" in bundles[0].instructions
    assert "locatorless `assert_text`" in bundles[0].instructions
    assert "visible option labels" in bundles[0].instructions
    assert "wait_ms" in bundles[0].instructions
    assert "textType" in bundles[0].instructions
    assert "runtimeSecret" in bundles[0].instructions
    assert "stable selectors" not in bundles[0].instructions
    assert "snapshot `ref`" not in bundles[0].instructions
    assert '"target":' not in bundles[0].instructions
    assert "Unsupported Capability Families" not in bundles[0].instructions
    assert "raw Playwright APIs" not in bundles[0].instructions
    assert "JavaScript evaluation" not in bundles[0].instructions
    assert "active tool schema already defines callable names and arguments" in bundles[0].instructions
    assert "ui_tree" not in bundles[0].instructions


def test_repository_windows_harness_skill_uses_exposed_assertions() -> None:
    skill_path = Path(__file__).resolve().parents[1] / "fsq_agent" / "resources" / "skills" / "windows-harness.md"

    bundles = SkillLoader(skill_path.parent).load([SkillConfig(name="windows-harness", path=skill_path.name, required=True)])

    assert "ui_snapshot" in bundles[0].instructions
    assert "assert_visible" in bundles[0].instructions
    assert "assert_not_visible" in bundles[0].instructions
    assert "assert_with_ai" in bundles[0].instructions


def test_package_macos_skill_preserves_element_only_guidance(tmp_path: Path) -> None:
    from fsq_agent.config import load_platform_settings

    settings = load_platform_settings("macos", workspace=tmp_path / "workspace", user_config_root=tmp_path / "user")
    config = settings.agent_context.knowledge.skills
    expected = Path(__file__).resolve().parents[1] / "fsq_agent" / "resources" / "skills"
    assert config.dir == expected
    bundles = SkillLoader(config.dir).load(config.items)
    macos = next(bundle for bundle in bundles if bundle.name == "macos-harness")
    assert macos.files == [expected / "macos-harness.md"]
    assert "use `search_artifact` to find relevant text" in macos.instructions
    assert "Honor explicit element-only requests" in macos.instructions
    assert "Detail-page variant selection does not substitute for result-list filtering" in macos.instructions
    assert "Existing cart contents are initial state, not proof of a new add" in macos.instructions
    assert "Do not routinely call `kill_app` at the end of a task" in macos.instructions
    assert "End each macOS case with `kill_app`" not in macos.instructions
    assert "`scroll_on`" in macos.instructions
    assert "`inspect_element`" in macos.instructions
    assert "`inspect_with_ai`" in macos.instructions
    assert "`assert_not_visible`" in macos.instructions
    assert "bundle_id" in macos.instructions
    assert '"auto"' in macos.instructions
    assert "actually enter the text into the target GUI control with `type_text`" in macos.instructions
    assert "Save As" in macos.instructions
    assert "Hide Extension" in macos.instructions
    assert "Command+Shift+G" in macos.instructions
    assert "Go to Folder" in macos.instructions
    assert "new_session=false" in macos.instructions
    assert ".pages" in macos.instructions
    assert ".numbers" in macos.instructions
    assert ".key" in macos.instructions
    assert ".scpt" in macos.instructions
    assert "[[NoteName]]" in macos.instructions
    assert ".workflow" in macos.instructions
    assert "Keynote" in macos.instructions
    assert "LibreOffice" in macos.instructions
    assert "double_click_on" in macos.instructions


@pytest.mark.parametrize("platform", ["web", "windows"])
def test_loaded_platform_guidance_preserves_web_and_windows_assertions(platform: str, tmp_path: Path) -> None:
    from fsq_agent.config import load_platform_settings

    config = load_platform_settings(platform, workspace=tmp_path / "workspace", user_config_root=tmp_path / "user").agent_context.knowledge.skills
    bundles = SkillLoader(config.dir).load(config.items)
    platform_guidance = next(bundle.instructions for bundle in bundles if bundle.name == f"{platform}-harness")
    assert "`inspect_with_ai`" in platform_guidance
    assert "`assert_with_ai`" in platform_guidance
    assert "`allow_provider_upload`" in platform_guidance
    assert "invoke visual AI tools directly" in platform_guidance
    assert "allow_provider_upload=False" not in platform_guidance


def test_agent_instructions_and_shared_skills_direct_eligible_visual_invocation() -> None:
    root = Path(__file__).resolve().parents[1] / "fsq_agent"
    template = (root / "agent" / "templates" / "agent_instructions.j2").read_text(encoding="utf-8")
    assert "do not wait for separate prompt-level upload approval" in template
    assert "requires fresh upload approval" not in template

    skills_dir = root / "resources" / "skills"
    for skill_name in ("automation-basics.md", "android-harness.md", "ios-harness.md", "macos-harness.md", "web-harness.md", "windows-harness.md"):
        content = (skills_dir / skill_name).read_text(encoding="utf-8")
        assert "allow_provider_upload=False" not in content, f"{skill_name} still claims allow_provider_upload=False by default"
        assert "requires fresh frame authorization" not in content, f"{skill_name} still requires fresh frame authorization"
        assert "denied by default" not in content, f"{skill_name} still claims upload is denied by default"


def test_loaded_automation_skill_preserves_coverage_and_completion_reserves() -> None:
    root = Path(__file__).resolve().parents[1] / "fsq_agent" / "resources" / "skills"
    [bundle] = SkillLoader(root).load([SkillConfig(name="automation-basics", path=Path("automation-basics.md"), required=True)])
    guidance = bundle.instructions

    assert "all relevant required sources and applicable scopes" in guidance
    assert "requested window" in guidance
    assert "unverified, never zero" in guidance
    assert "Disclose coverage and gaps" in guidance
    assert "downstream writes only from verified inputs" in guidance
    assert "effective `max_turns`" in guidance
    assert "saved-state readback/repair" in guidance
    assert "stop optional browsing" in guidance
    assert "core coverage" in guidance
    assert "two thirds" in guidance
    assert "relevant permitted adjacent tabs" in guidance
    assert "unique structured `locator` on the first attempt" in guidance


@pytest.mark.parametrize(("platform", "keyboard_dismissal"), [("android", "`Back` only while the keyboard is open"), ("ios", "`hide_keyboard`")])
def test_loaded_mobile_skills_preserve_structured_deliverable_evidence(platform: str, keyboard_dismissal: str, tmp_path: Path) -> None:
    from fsq_agent.config import load_platform_settings

    config = load_platform_settings(platform, workspace=tmp_path / "workspace", user_config_root=tmp_path / "user").agent_context.knowledge.skills
    bundles = SkillLoader(config.dir).load(config.items)
    guidance = next(bundle.instructions for bundle in bundles if bundle.name == f"{platform}-harness")

    assert keyboard_dismissal in guidance
    assert "dedicated fields" in guidance
    assert "single-body editor" in guidance
    assert "Never merge inputs meant for dedicated fields into another field" in guidance
    assert "per viewport" in guidance
    assert "pre-submit readback and repair" in guidance
    assert "list-level signatures" in guidance
    assert "unresolved same-title collisions" in guidance
    assert "only for confirmed duplicates" in guidance
    assert "stable mid-segment" in guidance
    assert "trailing characters and diacritics" in guidance
    assert "structurally first" in guidance
    assert "only under the upload permission and refusal rules" in guidance
    assert '`mode: "extract"`' in guidance
    assert "`region`" in guidance
    assert "waypoint list membership and count increment" in guidance
    assert "Standalone details are not proof of attachment" in guidance
    assert "explicit attach control" in guidance
    assert "return to the builder" in guidance


def test_all_skills_align_with_issue_124_recording_guard() -> None:
    root = Path(__file__).resolve().parents[1] / "fsq_agent" / "resources" / "skills"
    loaded = {
        name: SkillLoader(root).load([SkillConfig(name=name, path=Path(f"{name}.md"), required=True)])[0].instructions
        for name in ("automation-basics", "windows-harness", "macos-harness", "web-harness", "android-harness", "ios-harness")
    }

    assert "recording.absolute_coordinates_unsupported" in loaded["automation-basics"]
    assert "destination.offset" in loaded["windows-harness"]
    assert "destination.point" in loaded["windows-harness"]
    assert "automatic Case recording" in loaded["windows-harness"]
    assert '"full_screen_reason"' in loaded["windows-harness"]
    assert '"full_screen_reason"' in loaded["macos-harness"]
    assert '"full_screen_reason"' in loaded["web-harness"]
    assert "automatic Case recording" in loaded["macos-harness"]
    assert "automatic Case recording" in loaded["android-harness"]
    assert "automatic Case recording" in loaded["ios-harness"]
    assert "internal Strict/Replay recording only" not in loaded["android-harness"]
    assert "belongs strictly to offline Strict/Replay" not in loaded["ios-harness"]


def test_loaded_shared_skill_prefers_recordable_pointer_targets() -> None:
    root = Path(__file__).resolve().parents[1] / "fsq_agent" / "resources" / "skills"
    [bundle] = SkillLoader(root).load([SkillConfig(name="automation-basics", path=Path("automation-basics.md"), required=True)])
    pointer_rule = next(line for line in bundle.instructions.splitlines() if "recording.absolute_coordinates_unsupported" in line)

    assert all(platform in pointer_rule for platform in ("Android", "iOS", "macOS", "Windows", "Web"))
    assert pointer_rule.index("unique structural `locator`") < pointer_rule.index("normalized `anchor`") < pointer_rule.index("explicit current `point`")
    assert "0.0..1.0" in pointer_rule
    assert "remain recordable" in pointer_rule


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_loaded_mobile_skill_distinguishes_anchored_taps_from_absolute_taps(platform: str) -> None:
    root = Path(__file__).resolve().parents[1] / "fsq_agent" / "resources" / "skills"
    name = f"{platform}-harness"
    [bundle] = SkillLoader(root).load([SkillConfig(name=name, path=Path(f"{name}.md"), required=True)])
    touch_rule = next(line for line in bundle.instructions.splitlines() if "`doubleTapOn`" in line)

    assert all(alias in touch_rule for alias in ("`tapOn`", "`longPressOn`"))
    assert "normalized `anchor`" in touch_rule
    point_rule = next(line for line in bundle.instructions.splitlines() if "`tapAt`" in line)
    assert "not a locator or anchor" in point_rule
    if platform == "android":
        assert "not two separate `tap_on` calls" in touch_rule
        budget_rule = next(line for line in bundle.instructions.splitlines() if "receipt activates write-quota" in line)
        assert "`double_tap_on`" in budget_rule
    else:
        assert "logical points" in point_rule


def test_loaded_macos_skill_distinguishes_drag_endpoint_modes() -> None:
    root = Path(__file__).resolve().parents[1] / "fsq_agent" / "resources" / "skills"
    [bundle] = SkillLoader(root).load([SkillConfig(name="macos-harness", path=Path("macos-harness.md"), required=True)])
    drag_rule = next(line for line in bundle.instructions.splitlines() if "`destination.offset`" in line)

    assert "Each element endpoint may have its own `anchor`" in drag_rule
    assert "from the resolved source position (including its anchor" in drag_rule
    assert "cannot be combined with a destination `target`, `locator`, `anchor`, or `point`" in drag_rule
