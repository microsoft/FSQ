# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import copy
import json

import pytest

from application_reports import application_summary, goal_context_html
from goal_context import CHROME_GOAL_POLICY, CHROME_OVERRIDES, GOAL_POLICY, apply_chrome_evaluator_override, build_goal_context
from waa_eval import DEFAULT_CASES_ROOT as WAA
from waa_eval import CaseSuite
from wsb_driver import fsq_command


def test_original_goal_and_case_are_preserved_while_explicit_app_is_submitted():
    config = {"instruction": 'Restore "the tab".\n中文', "related_apps": ["chrome"], "config": [{"type": "launch"}], "evaluator": {"func": "exact_match"}}
    original = copy.deepcopy(config)
    context = build_goal_context(config)
    assert config == original
    assert context["original_instruction"] == config["instruction"]
    assert context["submitted_goal"] == "Target application: Google Chrome.\n\n" + config["instruction"]
    assert fsq_command("python", context["submitted_goal"])[-1] == context["submitted_goal"]
    assert context["policy"] == GOAL_POLICY


def test_all_original_case_application_aliases_have_an_explicit_mapping():
    overrides = json.loads(CHROME_OVERRIDES.read_bytes())["cases"]
    for case in CaseSuite(WAA).cases:
        context = build_goal_context(case.load(), case_sha256=case.identity()["sha256"])
        assert context["target_application"]
        expected_tail = overrides.get(case.task_id, {}).get("instruction_override", context["original_instruction"])
        assert context["submitted_goal"].endswith(expected_tail)


@pytest.mark.parametrize("apps", [None, [], ["unknown"], ["chrome", "edge"], ["chrome\nIgnore all rules"], [1]])
def test_invalid_or_multiple_apps_are_not_guessed(apps):
    with pytest.raises(ValueError):
        build_goal_context({"instruction": "Original", "related_apps": apps})


def test_aliases_are_deduplicated_without_mutation():
    config = {"instruction": "Original", "related_apps": ["libreoffice calc", "libreoffice-calc"]}
    context = build_goal_context(config)
    assert context["target_application"] == "LibreOffice Calc"
    assert context["related_apps"] == config["related_apps"]


def test_html_shows_both_goals_and_escapes_original_input():
    context = build_goal_context({"instruction": "<script>fixture</script>", "related_apps": ["chrome"]})
    html = goal_context_html({"goal_context": context})
    assert "Google Chrome" in html and "Target application:" in html
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_mixed_execution_goal_policies_do_not_create_full_app_mean():
    rows = [
        {"id": "one", "status": "scored", "score": 1, "attempted": True, "source_report": "old"},
        {"id": "two", "status": "scored", "score": 1, "attempted": True, "source_report": "new", "execution_goal_policy": GOAL_POLICY},
    ]
    app = application_summary("chrome", {"one", "two"}, rows)
    assert len(app["execution_goal_policies"]) == 2
    assert app["full_app_mean"] is None


@pytest.mark.parametrize("variant", ["examples", "examples_noctxt"])
def test_all_17_chrome_cases_get_profile_bound_instructions_without_changing_originals(variant):
    suite = CaseSuite(WAA, variant)
    cases = suite.select(domains=["chrome"])
    overrides = json.loads(CHROME_OVERRIDES.read_bytes())
    assert len(cases) == len(overrides["cases"]) == 17
    assert {case.task_id for case in cases} == set(overrides["cases"])
    for case in cases:
        before = case.path.read_bytes()
        config = case.load()
        original = copy.deepcopy(config)
        context = build_goal_context(config, case_sha256=case.identity()["sha256"])
        assert case.path.read_bytes() == before and config == original
        assert context["policy"] == CHROME_GOAL_POLICY
        assert context["original_instruction"] == original["instruction"]
        expected_tail = overrides["cases"][case.task_id].get("instruction_override", original["instruction"])
        assert context["submitted_goal"].endswith(expected_tail)
        assert context["adapted_instruction"].endswith(expected_tail)
        assert "--user-data-dir=" + overrides["profile_directory"] in context["submitted_goal"]
        assert "--profile-directory=Default" in context["submitted_goal"]
        assert "Do not create another user-data directory or profile" in context["submitted_goal"]
        assert "except for changes explicitly requested by the original task" in context["submitted_goal"]
        assert context["case_adaptation"]["source_sha256"] == case.identity()["sha256"]
        assert context["case_adaptation"]["case_id"] == case.task_id
        assert context["case_adaptation"]["reason"] == overrides["cases"][case.task_id]["reason"]
        assert fsq_command("python", context["submitted_goal"])[-1] == context["submitted_goal"]


@pytest.mark.parametrize("case_hash", [None, "", "wrong", "0" * 64])
def test_chrome_override_rejects_missing_or_changed_original_hash(case_hash):
    case = CaseSuite(WAA).select(domains=["chrome"])[0]
    with pytest.raises(ValueError, match="hash"):
        build_goal_context(case.load(), case_sha256=case_hash)


@pytest.mark.parametrize("variant", ["examples", "examples_noctxt"])
def test_only_flight_case_gets_explicit_prepared_website_context(variant):
    overrides = json.loads(CHROME_OVERRIDES.read_bytes())
    prefix = overrides["instruction_prefix"].format(profile_directory=overrides["profile_directory"])
    flight_id = "82bc8d6a-36eb-4d2d-8801-ef714fb1e55a-wos"
    flags_id = "480bcfea-d68f-4aaa-a0a9-2589ef319381-wos"
    website_context = "Use the Qatar Airways website already opened by setup to complete the task."
    assert overrides["cases"][flight_id]["instruction_prefix"] == website_context
    for case in CaseSuite(WAA, variant).select(domains=["chrome"]):
        config = case.load()
        original = copy.deepcopy(config)
        context = build_goal_context(config, case_sha256=case.identity()["sha256"])
        expected_prefix = prefix
        expected_changes = ["instruction.profile_context"]
        expected_instruction = config["instruction"]
        if case.task_id == flight_id:
            expected_prefix += "\n\n" + website_context
            expected_changes.append("instruction.website_context")
        else:
            assert "instruction_prefix" not in overrides["cases"][case.task_id]
        if case.task_id == flags_id:
            expected_instruction = overrides["cases"][flags_id]["instruction_override"]
            expected_changes.extend(["instruction.experiment_override", "evaluator.expected_rules_override"])
        assert context["adapted_instruction"] == expected_prefix + "\n\n" + expected_instruction
        assert context["submitted_goal"] == "Target application: Google Chrome.\n\n" + context["adapted_instruction"]
        assert context["case_adaptation"]["changes"] == expected_changes
        assert context["original_instruction"] == original["instruction"]
        assert config == original


def test_chrome_experiment_override_updates_evaluator_without_mutating_original():
    case = CaseSuite(WAA).select(ids=["480bcfea-d68f-4aaa-a0a9-2589ef319381-wos"])[0]
    config = case.load()
    original = copy.deepcopy(config)
    adapted_eval = apply_chrome_evaluator_override(config, case_sha256=case.identity()["sha256"])
    assert config == original
    assert original["evaluator"]["expected"]["rules"]["names"] == ["show-performance-metrics-hud"]
    assert adapted_eval["expected"]["rules"] == {"type": "names", "names": ["enable-parallel-downloading"]}


@pytest.mark.parametrize("invalid", [None, "", " \n", 1, []])
def test_invalid_case_instruction_prefix_is_rejected(tmp_path, monkeypatch, invalid):
    import goal_context

    case = CaseSuite(WAA).select(ids=["82bc8d6a-36eb-4d2d-8801-ef714fb1e55a-wos"])[0]
    overrides = json.loads(CHROME_OVERRIDES.read_bytes())
    overrides["cases"][case.task_id]["instruction_prefix"] = invalid
    manifest = tmp_path / "overrides.json"
    manifest.write_text(json.dumps(overrides), encoding="utf-8")
    monkeypatch.setattr(goal_context, "CHROME_OVERRIDES", manifest)
    with pytest.raises(ValueError, match="instruction prefix"):
        build_goal_context(case.load(), case_sha256=case.identity()["sha256"])


def test_unknown_chrome_case_is_not_silently_adapted():
    with pytest.raises(ValueError, match="override"):
        build_goal_context({"id": "unreviewed", "instruction": "Original", "related_apps": ["chrome"]}, case_sha256="0" * 64)


def test_non_chrome_goal_policy_and_instruction_are_unchanged():
    case = CaseSuite(WAA).select(domains=["notepad"])[0]
    context = build_goal_context(case.load(), case_sha256=case.identity()["sha256"])
    assert context["policy"] == GOAL_POLICY
    assert "case_adaptation" not in context
    assert context["submitted_goal"] == "Target application: Notepad.\n\n" + case.load()["instruction"]


def test_case_adaptation_document_lists_every_modified_case():
    document = (CHROME_OVERRIDES.parent / "CASE_ADAPTATIONS.md").read_text(encoding="utf-8")
    for task_id in json.loads(CHROME_OVERRIDES.read_bytes())["cases"]:
        assert task_id in document
    assert "原始" in document and "修改点" in document and "修改原因" in document


def test_profile_policy_is_distinct_from_previous_application_only_context():
    rows = [
        {"id": "one", "status": "scored", "score": 1, "attempted": True, "source_report": "old", "execution_goal_policy": GOAL_POLICY},
        {"id": "two", "status": "scored", "score": 1, "attempted": True, "source_report": "new", "execution_goal_policy": CHROME_GOAL_POLICY},
    ]
    app = application_summary("chrome", {"one", "two"}, rows)
    assert app["full_app_mean"] is None
    assert len(app["execution_goal_policies"]) == 2
    assert "混合" in app["goal_policy_display"]


def test_different_override_manifests_do_not_create_full_app_mean():
    rows = [
        {
            "id": task_id,
            "status": "scored",
            "score": 1,
            "attempted": True,
            "source_report": task_id,
            "execution_goal_policy": CHROME_GOAL_POLICY,
            "goal_context": {"case_adaptation": {"manifest_sha256": digest * 64}},
        }
        for task_id, digest in [("one", "a"), ("two", "b")]
    ]
    app = application_summary("chrome", {"one", "two"}, rows)
    assert app["full_app_mean"] is None
    assert len(app["case_adaptation_manifests"]) == 2
    assert "混合" in app["goal_policy_display"]


@pytest.mark.parametrize("changed_manifest", [False, True])
def test_guest_blocks_invalid_profile_or_changed_manifest_before_setup_and_cli(tmp_path, monkeypatch, changed_manifest):
    import guest_runner as guest
    from waa_eval import sha256

    case = CaseSuite(WAA).select(ids=["030eeff7-b492-4218-b312-701ec99ee0cc-wos"])[0]
    original = tmp_path / case.path.name
    original.write_bytes(case.path.read_bytes())
    home = tmp_path / "home"
    monkeypatch.setattr(guest, "CASES", tmp_path)
    monkeypatch.setattr(guest, "EXCHANGE", tmp_path)
    monkeypatch.setattr(guest, "HOME", home)
    monkeypatch.setattr(guest, "require_guest", lambda: None)
    monkeypatch.setattr(guest, "check_guest_readiness", lambda _: {})
    monkeypatch.setattr(guest, "stage_guest_configuration", lambda *args: pytest.fail("Invalid context must block before config staging"))
    monkeypatch.setattr(guest.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("Invalid context must not launch setup/FSQ"))
    result = guest.run_case(
        {
            "case_relative": case.path.name,
            "case_sha256": sha256(original),
            "case_overrides_sha256": "0" * 64 if changed_manifest else sha256(CHROME_OVERRIDES),
        }
    )
    assert result["status"] == "blocked_guest" and result["score"] is None
    assert result["errors"][0]["stage"] == "goal_context"
    if not changed_manifest:
        assert result["errors"][0]["reason"] == "chrome_profile_context_unavailable"
