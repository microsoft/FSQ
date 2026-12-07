# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Explicit benchmark application context without modifying original case JSON."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

GOAL_POLICY = "related_apps_context_prefix/v1"
CHROME_GOAL_POLICY = "related_apps_and_chrome_profile_prefix/v1"
CHROME_OVERRIDES = Path(__file__).with_name("chrome_case_overrides.json")
APPLICATIONS = {
    "chrome": "Google Chrome",
    "google_chrome": "Google Chrome",
    "edge": "Microsoft Edge",
    "msedge": "Microsoft Edge",
    "notepad": "Notepad",
    "file_explorer": "File Explorer",
    "libreoffice_calc": "LibreOffice Calc",
    "libreoffice_writer": "LibreOffice Writer",
    "microsoft_paint": "Microsoft Paint",
    "settings": "Windows Settings",
    "vscode": "Visual Studio Code",
    "vs_code": "Visual Studio Code",
    "vlc": "VLC media player",
    "windows_calc": "Calculator",
    "clock": "Windows Clock",
}


def build_goal_context(config, *, case_sha256=None, workbook_path=None, launch_urls=None, retained=False):
    instruction = config["instruction"]
    related = config.get("related_apps")
    if not isinstance(instruction, str) or not instruction.strip():
        raise ValueError("Original benchmark instruction is missing")
    if not isinstance(related, list) or not related or any(not isinstance(item, str) for item in related):
        raise ValueError("Original related_apps must be a nonempty string list")
    names = []
    for app in related:
        key = re.sub(r"[\s-]+", "_", app.strip().lower())
        if key not in APPLICATIONS and not retained:
            raise ValueError("Benchmark application has no explicit supported mapping")
        name = APPLICATIONS.get(key, app.strip().replace("_", " "))
        if name not in names:
            names.append(name)
    if len(names) != 1:
        raise ValueError("Multiple distinct related_apps require an explicit entry-application decision")
    application = names[0]
    context = {
        "policy": GOAL_POLICY,
        "related_apps": list(related),
        "target_application": application,
        "original_instruction": instruction,
        "submitted_goal": f"Target application: {application}.\n\n{instruction}",
    }
    if workbook_path is not None:
        if application != "LibreOffice Calc" or not isinstance(workbook_path, str) or not workbook_path.strip():
            raise ValueError("Prepared workbook context requires LibreOffice Calc")
        prefix = f"The existing workbook is already prepared and open: {workbook_path}. Work in this workbook, not a new blank document. Save changes to the same file in its original format."
        context.update(
            policy="related_apps_and_prepared_workbook_prefix/v1",
            document_path=workbook_path,
            adapted_instruction=prefix + "\n\n" + instruction,
            submitted_goal=f"Target application: {application}.\n\n{prefix}\n\n{instruction}",
        )
    if launch_urls:
        if application != "Microsoft Edge" or not isinstance(launch_urls, list) or any(not isinstance(u, str) or not u.strip() for u in launch_urls):
            raise ValueError("Launch URL context requires Microsoft Edge with nonempty URL strings")
        joined = ", ".join(launch_urls)
        prefix = f"The target website to work with in Microsoft Edge is: {joined}."
        context.update(
            policy="related_apps_and_launch_url_prefix/v1",
            launch_urls=list(launch_urls),
            adapted_instruction=prefix + "\n\n" + instruction,
            submitted_goal=f"Target application: {application}.\n\n{prefix}\n\n{instruction}",
        )
    if application == "Google Chrome" and "id" in config:
        contents = CHROME_OVERRIDES.read_bytes()
        overrides = json.loads(contents)
        if overrides["policy"] != CHROME_GOAL_POLICY:
            raise ValueError("Unsupported Chrome case override policy")
        entry = overrides["cases"].get(config["id"])
        if entry is None:
            raise ValueError("Original Chrome case has no reviewed override")
        if not isinstance(case_sha256, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", case_sha256) or case_sha256.lower() != entry["source_sha256"]:
            raise ValueError("Original Chrome case hash does not match the reviewed override")
        prefix = overrides["instruction_prefix"].format(profile_directory=overrides["profile_directory"])
        changes = ["instruction.profile_context"]
        if "instruction_prefix" in entry:
            case_prefix = entry["instruction_prefix"]
            if not isinstance(case_prefix, str) or not case_prefix.strip():
                raise ValueError("Chrome case instruction prefix must be a nonempty string")
            prefix += "\n\n" + case_prefix
            changes.append("instruction.website_context")
        effective_instruction = instruction
        if "instruction_override" in entry:
            override_text = entry["instruction_override"]
            if not isinstance(override_text, str) or not override_text.strip():
                raise ValueError("Chrome case instruction override must be a nonempty string")
            effective_instruction = override_text
            changes.append("instruction.experiment_override")
        if "evaluator_expected_rules_override" in entry:
            changes.append("evaluator.expected_rules_override")
        adapted = prefix + "\n\n" + effective_instruction
        context.update(
            policy=CHROME_GOAL_POLICY,
            profile_directory=overrides["profile_directory"],
            profile_name=overrides["profile_name"],
            adapted_instruction=adapted,
            submitted_goal=f"Target application: {application}.\n\n{adapted}",
            case_adaptation={
                "manifest": CHROME_OVERRIDES.name,
                "manifest_sha256": hashlib.sha256(contents).hexdigest(),
                "case_id": config["id"],
                "source_sha256": case_sha256.lower(),
                "changes": changes,
                "reason": entry["reason"],
            },
        )
    return context


def apply_chrome_evaluator_override(config, *, case_sha256=None):
    evaluator = config["evaluator"]
    related = config.get("related_apps") or []
    if not any(re.sub(r"[\s-]+", "_", app.strip().lower()) in {"chrome", "google_chrome"} for app in related if isinstance(app, str)):
        return evaluator
    if "id" not in config:
        return evaluator
    overrides = json.loads(CHROME_OVERRIDES.read_bytes())
    entry = overrides["cases"].get(config["id"])
    if entry is None or "evaluator_expected_rules_override" not in entry:
        return evaluator
    if not isinstance(case_sha256, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", case_sha256) or case_sha256.lower() != entry["source_sha256"]:
        raise ValueError("Original Chrome case hash does not match the reviewed override")
    rules_override = entry["evaluator_expected_rules_override"]
    if not isinstance(rules_override, dict) or not rules_override:
        raise ValueError("Chrome case evaluator expected rules override must be a nonempty mapping")
    adapted = copy.deepcopy(evaluator)
    expected = adapted.get("expected")
    if isinstance(expected, dict):
        expected["rules"] = copy.deepcopy(rules_override)
    return adapted
