# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
EXACT_REQUIREMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9._,-]+\])?==[^;\s]+(?:\s*;.*)?$")
SKILL_RESOURCES = (
    "fsq_agent/resources/skills/fsq/SKILL.md",
    "fsq_agent/resources/skills/fsq/references/windows.md",
    "fsq_agent/resources/skills/fsq/references/web.md",
    "fsq_agent/resources/skills/fsq/references/mobile-and-macos.md",
    "fsq_agent/resources/skills/fsq/references/install-and-upgrade.md",
    "fsq_agent/resources/skills/fsq/references/provider-setup.md",
    "fsq_agent/resources/skills/fsq/references/knowledge-and-drift-triage.md",
    "fsq_agent/resources/skills/fsq/assets/getting-started.web.fsq.yaml",
)


def _load_workflow(name: str) -> tuple[str, dict[str, Any]]:
    raw = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    workflow = yaml.safe_load(raw)
    assert isinstance(workflow, dict)
    assert isinstance(workflow.get("jobs"), dict)
    for job_name, job in workflow["jobs"].items():
        assert isinstance(job, dict), job_name
        assert isinstance(job.get("steps"), list), job_name
        assert all(isinstance(step, dict) for step in job["steps"]), job_name
    return raw, workflow


def _workflow_step(workflow: dict[str, Any], job_name: str, step_name: str) -> dict[str, Any]:
    matches = [step for step in workflow["jobs"][job_name]["steps"] if step.get("name") == step_name]
    assert len(matches) == 1, (job_name, step_name)
    return matches[0]


def _delimited_python(script: str, opener: str, terminator: str) -> str:
    lines = script.splitlines()
    starts = [index for index, line in enumerate(lines) if opener in line]
    assert len(starts) == 1, opener
    start = starts[0]
    end = next((index for index in range(start + 1, len(lines)) if lines[index] == terminator), None)
    assert end is not None, terminator
    return "\n".join(lines[start + 1 : end]) + "\n"


def test_python_dependencies_are_lock_free_public_and_exactly_versioned() -> None:
    pyproject_path = ROOT / "pyproject.toml"
    pyproject_text = pyproject_path.read_text(encoding="utf-8")
    project = tomllib.loads(pyproject_text)

    ignored_paths = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "uv.lock" in ignored_paths
    assert "tool" not in project or "uv" not in project["tool"]
    assert "tool" not in project or "hatch" not in project["tool"] or "metadata" not in project["tool"]["hatch"]
    assert "packagefeedproxy.microsoft.io" not in pyproject_text
    assert all(EXACT_REQUIREMENT.fullmatch(requirement) for requirement in project["build-system"]["requires"])
    assert all(EXACT_REQUIREMENT.fullmatch(requirement) for requirement in project["project"]["dependencies"])
    assert all(EXACT_REQUIREMENT.fullmatch(requirement) for requirements in project["project"]["optional-dependencies"].values() for requirement in requirements)


def test_agent_engine_distribution_does_not_require_agents_sdk() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    metadata = project["project"]
    requirements = [*metadata["dependencies"], *project["build-system"]["requires"]]
    for optional in metadata["optional-dependencies"].values():
        requirements.extend(optional)
    assert "openai-agents" not in {canonicalize_name(Requirement(requirement).name) for requirement in requirements}
    assert "openai==2.34.0" in metadata["dependencies"]
    assert "google-genai==2.21.0" in metadata["dependencies"]
    assert "httpx==0.28.1" in metadata["dependencies"]
    assert "OpenAI Agents SDK" not in metadata["description"]


def test_default_distribution_contract() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    metadata = project["project"]

    assert metadata["name"] == "fsq-agent"
    assert metadata["version"] == "0.5.6"
    version = Version(metadata["version"])
    assert version.local is None
    dependencies = metadata["dependencies"]
    assert "appium-connect-agent==0.1.8" in dependencies
    for name in ("appium-connect-agent", "playwright", "pywinauto", "pillow"):
        assert any(dependency.startswith(f"{name}==") for dependency in dependencies)
    for retired in ("uiautomator2", "Appium-Python-Client", "selenium"):
        assert not any(dependency.startswith(retired) for dependency in dependencies)
    assert set(metadata["optional-dependencies"]) == {"dev"}
    assert metadata["scripts"] == {
        "fsq": "fsq_agent.adapters.cli:main",
        "fsq-agent": "fsq_agent.adapters.cli:main",
    }
    assert metadata["license"] == "MIT"
    assert metadata["authors"] == [{"name": "Microsoft Corporation"}]
    assert metadata["urls"] == {
        "Documentation": "https://github.com/microsoft/FSQ#readme",
        "Issues": "https://github.com/microsoft/FSQ/issues",
        "Repository": "https://github.com/microsoft/FSQ",
    }
    classifiers = set(metadata["classifiers"])
    assert "Operating System :: OS Independent" in classifiers
    assert "Intended Audience :: Developers" in classifiers
    for version in ("3.11", "3.12", "3.13"):
        assert f"Programming Language :: Python :: {version}" in classifiers


def test_sdist_includes_public_release_documentation_and_example() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    includes = set(project["tool"]["hatch"]["build"]["targets"]["sdist"]["include"])

    assert {
        "/CHANGELOG.md",
        "/README.zh-CN.md",
        "/docs/assets/fsq-workflow.svg",
        "/docs/assets/social-preview.png",
        "/docs/assets/social-preview.svg",
        "/docs/case-format.md",
        "/docs/cli-reference.md",
        "/docs/getting-started.md",
        "/docs/getting-started.zh-CN.md",
        "/docs/media",
        "/docs/platform-prerequisites.md",
        "/docs/releases",
        "/docs/support-and-stability.md",
        "/examples",
    } <= includes


def test_release_workflow_is_manual_safe_and_uses_oidc_trusted_publishing() -> None:
    raw, workflow = _load_workflow("release.yml")
    trigger = workflow[True]  # PyYAML 1.1 parses the unquoted GitHub Actions `on` key as true.
    dispatch = trigger["workflow_dispatch"]
    assert set(trigger) == {"workflow_dispatch"}
    assert dispatch["inputs"]["publish"] == {
        "description": "Publish the verified distributions to PyPI",
        "required": True,
        "type": "boolean",
        "default": False,
    }
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"verify", "install-smoke", "publish"}
    publish = workflow["jobs"]["publish"]
    assert publish["if"] == "${{ inputs.publish }}"
    assert publish["needs"] == ["verify", "install-smoke"]
    assert publish["environment"] == "pypi"
    assert publish["permissions"] == {"contents": "read", "id-token": "write"}
    assert all(re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", step["uses"]) for job in workflow["jobs"].values() for step in job["steps"] if "uses" in step)
    assert any(step.get("uses", "").startswith("actions/download-artifact@") for step in publish["steps"])
    guard_step = _workflow_step(workflow, "publish", "Verify PyPI-compatible dependency metadata")
    assert guard_step["shell"] == "python"
    assert "Requires-Dist" in guard_step["run"]
    assert "PyPI publication blocked: wheel metadata contains a direct URL dependency" in guard_step["run"]
    attest_step = _workflow_step(workflow, "publish", "Generate PyPI publish attestations")
    assert attest_step["uses"] == "astral-sh/attest-action@feb3cb0c981e24ce823147a4d0027be06c8276d5"
    step_names = [step.get("name") for step in publish["steps"]]
    assert (
        step_names.index("Download verified distributions")
        < step_names.index("Verify PyPI-compatible dependency metadata")
        < step_names.index("Set up uv")
        < step_names.index("Generate PyPI publish attestations")
        < step_names.index("Publish with PyPI Trusted Publishing")
    )
    assert publish["steps"][-1]["run"] == "uv publish --trusted-publishing always"
    install_smoke = workflow["jobs"]["install-smoke"]
    assert install_smoke["needs"] == "verify"
    assert set(install_smoke["strategy"]["matrix"]["os"]) == {"ubuntu-latest", "macos-latest", "windows-latest"}
    assert any(step.get("uses", "").startswith("actions/download-artifact@") for step in install_smoke["steps"])
    install_smoke_commands = "\n".join(str(step.get("run", "")) for step in install_smoke["steps"])
    for command in (
        "python -m venv",
        'python -c "import fsq_agent"',
        "& $fsq --output json --non-interactive init --agent skill",
        "fsq",
        "fsq-agent",
    ):
        assert command in install_smoke_commands
    for skill_rel in (
        "SKILL.md",
        "references/windows.md",
        "references/web.md",
        "references/mobile-and-macos.md",
        "references/install-and-upgrade.md",
        "references/provider-setup.md",
        "references/knowledge-and-drift-triage.md",
        "assets/getting-started.web.fsq.yaml",
    ):
        assert skill_rel in install_smoke_commands
    assert "references/platform-and-sandbox.md" not in install_smoke_commands
    assert "load_platform_settings" in install_smoke_commands
    verify = workflow["jobs"]["verify"]
    assert any(step.get("uses", "").startswith("actions/upload-artifact@") for step in verify["steps"])
    commands = "\n".join(str(step.get("run", "")) for step in verify["steps"])
    for command in (
        "ruff check .",
        "ruff format --check .",
        "python -m pytest",
        "npm run typecheck",
        "npm test",
        "npm run build",
        "uv build",
        "twine check dist/*",
        "tests/test_distribution_contract.py",
        '"$RUNNER_TEMP/fsq-release-smoke/bin/fsq" --help',
        '"$RUNNER_TEMP/fsq-release-smoke/bin/fsq-agent" --help',
        '"$RUNNER_TEMP/fsq-release-smoke/bin/fsq" --output json --non-interactive init --agent skill',
        "load_platform_settings",
    ):
        assert command in commands
    for skill_rel in (
        "SKILL.md",
        "references/windows.md",
        "references/web.md",
        "references/mobile-and-macos.md",
        "references/install-and-upgrade.md",
        "references/provider-setup.md",
        "references/knowledge-and-drift-triage.md",
        "assets/getting-started.web.fsq.yaml",
    ):
        assert skill_rel in commands
    assert "references/platform-and-sandbox.md" not in commands
    assert "uv sync --extra dev --reinstall-package fsq-agent" in commands
    assert "--frozen" not in commands
    assert "--locked" not in commands
    assert "uv run --no-sync ruff check ." in commands
    assert "uv run --no-sync ruff format --check ." in commands
    assert "uv run --no-sync python -m pytest" in commands
    assert "PYPI_API_TOKEN" not in raw
    assert "password:" not in raw


def test_workflow_embedded_python_is_syntactically_valid() -> None:
    _, ci = _load_workflow("ci.yml")
    for job_name, step_name in (
        ("quality", "Verify clean checkout package resource ownership"),
        ("tests", "Verify clean checkout package resource ownership"),
        ("package", "Verify distribution contracts"),
    ):
        step = _workflow_step(ci, job_name, step_name)
        assert step["shell"] == "python"
        compile(step["run"], f"ci.yml:{job_name}:{step_name}", "exec")

    _, release = _load_workflow("release.yml")
    verify_script = _workflow_step(release, "verify", "Install wheel in a clean environment")["run"]
    compile(_delimited_python(verify_script, "<<'PY'", "PY"), "release.yml:verify:installed-wheel", "exec")
    matrix_script = _workflow_step(release, "install-smoke", "Install wheel and verify console scripts")["run"]
    compile(_delimited_python(matrix_script, "$resourceSmoke = @'", "'@"), "release.yml:install-smoke:resources", "exec")
    publish_guard = _workflow_step(release, "publish", "Verify PyPI-compatible dependency metadata")
    assert publish_guard["shell"] == "python"
    compile(publish_guard["run"], "release.yml:publish:Verify PyPI-compatible dependency metadata", "exec")


def test_release_install_smoke_checks_every_native_command_exit() -> None:
    _, release = _load_workflow("release.yml")
    script = _workflow_step(release, "install-smoke", "Install wheel and verify console scripts")["run"]
    lines = script.splitlines()

    for command in (
        "python -m venv $venv",
        "& $python -m pip install --upgrade pip",
        "& $python -m pip install $wheels[0].FullName",
        '& $python -c "import fsq_agent"',
        "& $fsq --help",
        "& $fsq --version",
        "& $fsqAgent --help",
        "& $fsqAgent --version",
        "& $fsq --output json --non-interactive init --agent skill",
        "$resourceSmoke | & $python -",
    ):
        command_index = lines.index(command)
        assert lines[command_index + 1] == "if ($LASTEXITCODE -ne 0) {"
        assert lines[command_index + 2].strip().startswith('throw "')
        assert lines[command_index + 3] == "}"


def test_distribution_includes_only_control_plane_frontend_assets() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    expected = "fsq_agent/adapters/control_plane/static/**"
    retired = "fsq_agent/adapters/control_plane/playground/static/**"

    wheel = project["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert set(wheel["artifacts"]) == {expected}
    assert retired not in wheel["artifacts"]
    assert "force-include" not in wheel
    sdist = project["tool"]["hatch"]["build"]["targets"]["sdist"]
    assert set(sdist["artifacts"]) == {expected}
    assert retired not in sdist["artifacts"]
    assert "force-include" not in sdist


def test_frontend_distribution_script_does_not_mutate_python_resources() -> None:
    script = (ROOT / "scripts" / "distribute-frontend-build.mjs").read_text(encoding="utf-8")

    assert "fsq_agent/resources" not in script
    assert "knowledge/skills" not in script


def test_sdist_uses_tracked_package_runtime_resources() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    sdist = project["tool"]["hatch"]["build"]["targets"]["sdist"]
    includes = set(sdist["include"])

    assert "/fsq_agent" in includes
    assert not {"/config.android.yaml", "/config.web.yaml", "/config.windows.yaml", "/config.macos.yaml", "/config.ios.yaml", "/knowledge/skills"} & includes
    for path in (
        ROOT / "fsq_agent/config/config.android.yaml",
        ROOT / "fsq_agent/config/config.web.yaml",
        ROOT / "fsq_agent/config/config.windows.yaml",
        ROOT / "fsq_agent/config/config.macos.yaml",
        ROOT / "fsq_agent/config/config.ios.yaml",
        ROOT / "fsq_agent/config/config.example.yaml",
        ROOT / "fsq_agent/resources/skills/android-harness.md",
        ROOT / "fsq_agent/resources/skills/web-harness.md",
        ROOT / "fsq_agent/resources/skills/windows-harness.md",
        ROOT / "fsq_agent/resources/skills/macos-harness.md",
        ROOT / "fsq_agent/resources/skills/ios-harness.md",
        ROOT / "fsq_agent/resources/skills/automation-basics.md",
        *(ROOT / resource for resource in SKILL_RESOURCES),
    ):
        assert path.is_file()


def test_canonical_skill_resources_are_checked_out_with_lf() -> None:
    resources = SKILL_RESOURCES
    result = subprocess.run(  # noqa: S603 - Fixed Git query against repository-owned paths.
        ["git", "check-attr", "-z", "text", "eol", "--", *resources],  # noqa: S607 - Git is provided by CI.
        cwd=ROOT,
        capture_output=True,
        check=True,
    )
    fields = result.stdout.decode("utf-8").split("\0")
    assert fields.pop() == ""
    attributes = {(path, attribute): value for path, attribute, value in zip(fields[::3], fields[1::3], fields[2::3], strict=True)}

    for resource in resources:
        assert attributes[(resource, "text")] == "set"
        assert attributes[(resource, "eol")] == "lf"
        assert b"\r\n" not in (ROOT / resource).read_bytes(), resource


def _markdown_section(document: str, heading: str) -> str:
    start = re.search(rf"(?m)^{re.escape(heading)}$", document)
    assert start is not None, heading
    level = len(heading.split(" ", 1)[0])
    rest = document[start.end() :]
    end = re.search(rf"(?m)^#{{1,{level}}} ", rest)
    return rest[: end.start()] if end else rest


def test_readmes_share_current_media_and_resolvable_local_destinations() -> None:
    expected_images = {
        "docs/media/v0.5.5-edge-toolbar-persisted-in-wsb.png",
        "docs/media/v0.5.5-run-report-overview.png",
        "docs/media/v0.5.5-android-pro-expense-persisted.png",
        "docs/media/v0.5.5-android-run-report-overview.png",
    }
    for name in ("README.md", "README.zh-CN.md"):
        path = ROOT / name
        readme = path.read_text(encoding="utf-8")
        showcase_heading = "## Showcase" if name == "README.md" else "## 实机展示"
        showcase = _markdown_section(readme, showcase_heading)
        assert "examples/windows/settings-toolbar-persistence.fsq.yaml" in showcase
        assert "examples/android/cross-app-receipt-to-expense.fsq.yaml" in showcase
        assert "docs/media/v0.5.5-android-markor-status-persisted.png" in showcase
        assert "https://microsoft.github.io/FSQ/media/v0.5.5-android-strict-replay-demo.mp4" in showcase
        assert "docs/media/v0.5.5-android-strict-replay-demo.en.srt" in showcase
        assert "docs/media/v0.5.5-android-demo-provenance.md" in showcase
        assert "aa9d0a12-2f93-4894-8349-52a013424939" not in readme
        assert "3acfecf4-bf48-4c76-8245-2eeef0dedb1f" not in readme
        assert "f1sobvVHNg0" not in readme
        assert "QqCahxGDdS0" not in readme
        assert "quick-test-task.png" not in readme
        assert "quick-test-execution.png" not in readme
        assert "quick-test-result.png" not in readme
        images = re.findall(r"!\[([^\]]+)\]\((docs/media/[^)]+)\)", readme)
        assert "\n\nhttps://github.com/user-attachments/assets/e0fa7832-34dc-4517-9e76-d8e83da366dc\n\n" in readme
        assert {target for _, target in images} == expected_images
        for alt, target in images:
            assert alt.strip()
            assert (ROOT / target).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert (ROOT / "docs/media/v0.5.5-android-demo-poster.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert (ROOT / "docs/media/v0.5.5-android-markor-status-persisted.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert "https://microsoft.github.io/FSQ/" in readme
        assert "https://fsq-lab.github.io/FSQ/" not in readme
        for platform_name in ("Web", "Android", "iOS", "Windows", "macOS"):
            assert platform_name in readme

        # Check actual linked files and heading fragments, not just expected strings.
        targets = re.findall(r'\]\(([^)\s]+)\)|(?:href|src|srcset)="([^"]+)"', readme)
        assert targets
        for markdown_target, html_target in targets:
            target = markdown_target or html_target
            if target.startswith(("https://", "http://")):
                continue
            local, _, fragment = target.partition("#")
            destination = path.parent / local if local else path
            assert destination.is_file(), target
            if fragment:
                headings = re.findall(r"(?m)^#{1,6} (.+)$", destination.read_text(encoding="utf-8"))
                anchors = {re.sub(r"[^\w\s-]", "", heading).lower().replace(" ", "-") for heading in headings}
                assert fragment in anchors, target

    for stem in ("quick-test", "v0.5.5-android-strict-replay-demo"):
        srt = (ROOT / f"docs/media/{stem}.en.srt").read_text(encoding="utf-8")
        assert re.search(r"\d{2}:\d{2}:\d{2},\d{3} --> ", srt)
        expected_vtt = "WEBVTT\n\n" + re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", srt)
        assert (ROOT / f"docs/media/{stem}.en.vtt").read_text(encoding="utf-8") == expected_vtt
    demo_mp4 = ROOT / "frontend" / "website" / "public" / "media" / "v0.5.5-android-strict-replay-demo.mp4"
    assert demo_mp4.is_file()
    assert demo_mp4.stat().st_size < 10_000_000


def test_bilingual_readmes_present_two_complete_quick_start_paths() -> None:
    contracts = (
        ("README.md", "## Quick start", "getting-started.md"),
        ("README.zh-CN.md", "## 快速开始", "getting-started.zh-CN.md"),
    )
    for name, heading, guide_name in contracts:
        readme = (ROOT / name).read_text(encoding="utf-8")
        quick_start = _markdown_section(readme, heading)
        # Equal entry paths are links, not a prescribed heading/detail layout.
        for title, anchor in (("Coding Agent", "coding-agent"), ("FSQ UI", "fsq-ui")):
            assert title in quick_start
            assert re.search(rf"\[[^\]]+\]\(docs/{re.escape(guide_name)}#{anchor}\)", quick_start)
        assert "python -m pip install --upgrade fsq-agent" in quick_start
        assert "fsq ui" in quick_start
        assert all(marker in quick_start for marker in ("fsq case create", "Create / Run", "Settings", "Provider", "Web"))
        assert re.search(r"model|模型", quick_start, re.IGNORECASE)
        assert re.search(r"reload|重新加载", quick_start, re.IGNORECASE)
        assert re.search(r"never[^\n]*chat|不要[^\n]*聊天", quick_start, re.IGNORECASE)

        guide = (ROOT / "docs" / guide_name).read_text(encoding="utf-8")
        first_goal_heading = "## Complete first test" if name == "README.md" else "## 完整首次测试"
        readme_goals = re.findall(r"```text\n(.*?)\n```", quick_start, re.DOTALL)
        assert len(readme_goals) == 1
        readme_goal = " ".join(readme_goals[0].split())
        assert readme_goal.index("https://github.com/microsoft/FSQ") < readme_goal.index("Describe a goal.") < readme_goal.index("Test the real app.")
        assert "[describe the outcome]" not in readme_goal
        assert "[描述期望结果]" not in readme_goal
        readme_markers = (
            ("selected browser", "Website link", "captured page evidence", "Browse public pages only") if name == "README.md" else ("已选择的浏览器", "官网链接", "页面证据", "只浏览公开页面")
        )
        assert all(marker in readme_goal for marker in readme_markers)

        guide_goals = re.findall(r"```text\n(.*?)\n```", _markdown_section(guide, first_goal_heading), re.DOTALL)
        assert len(guide_goals) == 1
        guide_goal = " ".join(guide_goals[0].split())
        assert guide_goal.index("FSQ-lab/FSQ") < guide_goal.index("About") < guide_goal.index("Describe a goal.") < guide_goal.index("Test the real app.")
        assert "[describe the outcome]" not in guide_goal
        assert "[描述期望结果]" not in guide_goal
        guide_markers = (
            (
                "search",
                "selected browser",
                "website link",
                "captured page evidence",
                "Only browse public pages",
                "Do not sign in",
                "change repository content",
                "submit forms",
                "Stop and report a blocker",
            )
            if name == "README.md"
            else ("搜索", "已选择的浏览器", "官网链接", "页面证据", "只浏览公开页面", "不登录", "不修改仓库内容", "不提交表单", "停止并报告阻碍")
        )
        assert all(marker in guide_goal for marker in guide_markers)


def test_bilingual_getting_started_guides_follow_the_guided_skill_protocol() -> None:
    contracts = (
        (
            "getting-started.md",
            "## Review results before choosing advanced workflows",
            "## Provider-free Web troubleshooting fallback",
            "No project registration or platform initialization is needed",
            "does not retry missing or uncertain outcomes",
            "not the primary experience or a prerequisite",
        ),
        (
            "getting-started.zh-CN.md",
            "## 检查结果\uff0c再选择进阶操作",
            "## 无需 Provider 的 Web 故障排查后备流程",
            "无需注册项目或初始化平台",
            "执行结果未知时不重提",
            "不是主要体验\uff0c也不是用户 Goal 的前置步骤",
        ),
    )
    for name, review_heading, fallback_heading, no_project_setup, no_retry, fallback_boundary in contracts:
        guide = (ROOT / "docs" / name).read_text(encoding="utf-8")
        first_use = guide[: guide.index(review_heading)]
        assert "~/.fsq/quick-test/" in first_use
        assert no_project_setup in first_use
        assert "<project-root>/fsq_workspace" not in first_use
        agent = _markdown_section(guide, "## Coding Agent")
        assert "https://github.com/microsoft/FSQ" in agent
        assert agent.index("fsq init --agent skill") < agent.index(".agents/skills/fsq/")
        assert agent.index("fsq doctor") < agent.index("JSONL")
        assert no_retry in agent
        assert all(marker in agent for marker in ("fsq case create", "save_case: false", "Settings", "Provider"))
        ui = _markdown_section(guide, "## FSQ UI")
        assert all(marker in ui for marker in ("python -m pip install --upgrade fsq-agent", "fsq ui", "Create / Run", "Settings", "Open report"))
        advanced = _markdown_section(guide, review_heading)
        assert all(marker in advanced for marker in ("fsq case test", "fsq case format --check", "**Cases**", "**Runs**"))
        fallback = " ".join(_markdown_section(guide, fallback_heading).split())
        assert "assets/getting-started.web.fsq.yaml" in fallback
        assert fallback_boundary in fallback
        assert "https://raw.githubusercontent.com/microsoft/FSQ/main/examples/web/example-domain.fsq.yaml" in guide
        assert "https://github.com/FSQ-lab/FSQ" not in guide
        assert "https://raw.githubusercontent.com/FSQ-lab/FSQ" not in guide
        assert "fsq quick-test" not in guide


def test_changelog_keeps_released_skill_behavior_historical() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    release_015 = changelog[changelog.index("## [0.1.5]") : changelog.index("## [0.1.0]")]

    assert ("Package-owned, host-neutral FSQ Agent Skill onboarding for a provider-free Web Strict self-check and exact Run handoff to the local Control Plane.") in release_015
    assert "platform-neutral guided AI testing workflow" not in release_015


def test_ci_verifies_all_runtime_package_resources() -> None:
    workflow_raw, ci = _load_workflow("ci.yml")
    quality_step = _workflow_step(ci, "quality", "Verify clean checkout package resource ownership")["run"]
    tests_step = _workflow_step(ci, "tests", "Verify clean checkout package resource ownership")["run"]
    package_step = _workflow_step(ci, "package", "Verify distribution contracts")["run"]

    for resource in (
        "fsq_agent/config/config.android.yaml",
        "fsq_agent/config/config.web.yaml",
        "fsq_agent/config/config.windows.yaml",
        "fsq_agent/config/config.macos.yaml",
        "fsq_agent/config/config.ios.yaml",
        "fsq_agent/config/config.example.yaml",
        "fsq_agent/resources/skills/android-harness.md",
        "fsq_agent/resources/skills/web-harness.md",
        "fsq_agent/resources/skills/windows-harness.md",
        "fsq_agent/resources/skills/macos-harness.md",
        "fsq_agent/resources/skills/ios-harness.md",
        "fsq_agent/resources/skills/automation-basics.md",
        *SKILL_RESOURCES,
    ):
        assert resource in quality_step
        assert resource in tests_step
        assert resource in package_step

    for resource in (
        "fsq_agent/agent/templates/agent_instructions.j2",
        "fsq_agent/agent/templates/task_input.j2",
    ):
        assert resource in package_step

    workflow = workflow_raw
    assert "references/platform-and-sandbox.md" not in workflow

    for contract in (
        "Verify clean checkout package resource ownership",
        "uv.lock must not be tracked",
        "uv build --wheel dist/*.tar.gz --out-dir rebuilt-dist",
        "Wheel rebuilt from sdist has different runtime package resources",
        "Sdist contains retired root resource",
    ):
        assert contract in workflow
    assert "uv sync --extra dev --reinstall-package fsq-agent" in workflow
    assert "uv sync --all-extras --reinstall-package fsq-agent" in workflow
    assert "cache-dependency-glob: pyproject.toml" in workflow
    assert "cache-dependency-glob: uv.lock" not in workflow
    assert "--frozen" not in workflow
    assert "--locked" not in workflow
    assert "uv run --no-sync ruff check ." in workflow
    assert "uv run --no-sync ruff format --check ." in workflow
    assert "uv run --no-sync python -m pytest" in workflow


@pytest.mark.parametrize(
    ("name", "showcase_heading", "why_heading", "quick_heading", "ci_heading", "platform_heading", "benchmarks_heading", "feedback_heading", "safety_patterns"),
    [
        (
            "README.md",
            "## Showcase",
            "## Why FSQ",
            "## Quick start",
            "## CI integration",
            "## Platform support",
            "## Benchmarks",
            "## Help shape FSQ",
            (
                r"supported[^\n]*Provider",
                r"explicit[^\n]*model",
                r"(?:API keys|credentials)[^\n]*Settings",
                r"never[^\n]*chat",
                r"Evidence[^\n]*local",
                r"private app data",
                r"review[^\n]*sharing",
                r"alpha",
            ),
        ),
        (
            "README.zh-CN.md",
            "## 实机展示",
            "## 为什么选择 FSQ",
            "## 快速开始",
            "## CI 集成示例",
            "## 平台支持矩阵",
            "## 基准测评",
            "## 参与贡献与反馈",
            (
                r"受支持[^\n]*Provider",
                r"明确[^\n]*模型",
                r"(?:API key|凭据)[^\n]*(?:Settings|设置)",
                r"不要[^\n]*聊天",
                r"证据[^\n]*本地",
                r"私有应用数据",
                r"分享[^\n]*审查",
                r"Alpha",
            ),
        ),
    ],
    ids=("english", "chinese"),
)
def test_readme_uses_current_installation_and_cli_contract(
    name: str,
    showcase_heading: str,
    why_heading: str,
    quick_heading: str,
    ci_heading: str,
    platform_heading: str,
    benchmarks_heading: str,
    feedback_heading: str,
    safety_patterns: tuple[str, ...],
) -> None:
    readme = (ROOT / name).read_text(encoding="utf-8")
    quick = " ".join(_markdown_section(readme, quick_heading).split())
    assert "Python 3.11+" in quick
    assert all(marker in quick for marker in ("fsq case create", "fsq case test", "**Cases**", "**Runs**", "#managed-windows-sandbox"))
    for provider_id in ("openai", "azure_openai", "github_copilot", "google_gemini", "deepseek", "kimi"):
        assert f"`{provider_id}`" in quick
    # Source wrapping is presentation, not a safety contract.
    safety_text = re.sub(r"(?<!\n)\n(?!\n)", " ", readme)
    for pattern in safety_patterns:
        assert re.search(pattern, safety_text, re.IGNORECASE), (name, pattern)
    ci_section = _markdown_section(readme, ci_heading)
    assert "fsq case test" in ci_section
    assert "--junit-xml" in ci_section
    assert "actions/upload-artifact@v4" in ci_section
    platform_section = _markdown_section(readme, platform_heading)
    for platform_name in ("Web", "Android", "iOS", "Windows", "macOS"):
        assert platform_name in platform_section
    assert (
        readme.index("https://github.com/user-attachments/assets/e0fa7832-34dc-4517-9e76-d8e83da366dc")
        < readme.index(why_heading)
        < readme.index(showcase_heading)
        < readme.index(quick_heading)
        < readme.index(ci_heading)
        < readme.index(platform_heading)
        < readme.index(benchmarks_heading)
        < readme.index(feedback_heading)
    )
    assert "https://github.com/microsoft/FSQ/actions/workflows/ci.yml" in readme
    assert "https://github.com/microsoft/FSQ/actions/workflows/ci.yml/badge.svg" in readme
    feedback = _markdown_section(readme, feedback_heading)
    assert "https://github.com/microsoft/FSQ" in feedback
    assert "https://github.com/microsoft/FSQ/issues/new/choose" in feedback
    assert "https://github.com/FSQ-lab/FSQ" not in readme
    for link in (
        "README.md" if "zh-CN" in name else "README.zh-CN.md",
        "docs/getting-started.zh-CN.md" if "zh-CN" in name else "docs/getting-started.md",
        "docs/platform-prerequisites.md",
        "docs/support-and-stability.md",
        "docs/ci-evidence.md",
        "SECURITY.md",
        "CONTRIBUTING.md",
        "LICENSE",
    ):
        assert re.search(rf"(?:\]\(|href=\"){re.escape(link)}(?:\)|\")", readme)
    for obsolete in (
        "fsq-agent run",
        "run --strict",
        "fsq-agent control-plane",
        "fsq-agent report",
        "fsq-agent playground",
        "init --name",
        "init --platform",
        "fsq quick-test",
        "FSQ Case Manager",
        "fsq-agent[web]",
        "fsq-agent[android]",
        "fsq-agent[windows]",
        "fsq-agent[macos]",
    ):
        assert obsolete not in readme


def test_issue_templates_reference_canonical_repository() -> None:
    bug_report = (ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml").read_text(encoding="utf-8")
    config_text = (ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml").read_text(encoding="utf-8")
    config = yaml.safe_load(config_text)

    assert "https://github.com/microsoft/FSQ/security/policy" in bug_report
    assert "FSQ-lab/FSQ" not in bug_report
    assert "FSQ-lab/FSQ" not in config_text
    assert {item["url"] for item in config["contact_links"]} == {
        "https://github.com/microsoft/FSQ#readme",
        "https://github.com/microsoft/FSQ/security/policy",
    }


def test_release_demo_gif_is_lightweight_and_committed() -> None:
    demo_gif = ROOT / "docs" / "media" / "fsq-v0.1.0-android-demo-preview.gif"

    assert demo_gif.is_file()
    assert demo_gif.stat().st_size < 1_000_000


def test_v010_release_materials_cover_public_launch_contract() -> None:
    notes = (ROOT / "docs" / "releases" / "v0.1.0.md").read_text(encoding="utf-8")
    release_copy = (ROOT / "docs" / "releases" / "v0.1.0-github-release.md").read_text(encoding="utf-8")

    for text in (notes, release_copy):
        assert "python -m pip install fsq-agent" in text
        assert "https://github.com/user-attachments/assets/aa9d0a12-2f93-4894-8349-52a013424939" in text
        assert "https://youtu.be/QqCahxGDdS0" in text
        assert "alpha" in text.lower()
        assert "Playwright" in text
        assert "uiautomator2" in text
        assert "pywinauto" in text
        assert "Appium" in text
        assert "token" in text.lower()
        assert "API key" in text
        assert "/Users/" not in text
        assert "production ready" not in text.lower()
