# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from fsq_agent.application._quick_test import get_quick_test_context, prepare_quick_test, resolve_explicit_save_destination
from fsq_agent.application._quick_test_diagnosis import build_quick_test_error_diagnosis, build_quick_test_run_diagnosis
from fsq_agent.application._quick_test_execution import execute_prepared_quick_test, promote_recorded_quick_test_candidate, run_quick_test
from fsq_agent.application._quick_test_replay import (
    discover_quick_test_suite_cases,
    render_suite_junit_xml,
    render_suite_markdown_summary,
    replay_quick_test,
    replay_quick_test_suite,
)
from fsq_agent.application.contracts.quick_test import (
    QuickTestCheck,
    QuickTestChoice,
    QuickTestContextRequest,
    QuickTestContextResult,
    QuickTestDiagnosis,
    QuickTestDiagnosisStage,
    QuickTestPlatform,
    QuickTestPrepareRequest,
    QuickTestPrepareResult,
    QuickTestReplayRequest,
    QuickTestReplayResult,
    QuickTestRunResult,
    QuickTestSandboxMount,
    QuickTestSandboxSpec,
    QuickTestSpec,
    QuickTestSuiteReplayRequest,
    QuickTestSuiteReplayResult,
    QuickTestTargetSpec,
    QuickTestVerifyOnSaveResult,
)

__all__ = [
    "QuickTestCheck",
    "QuickTestChoice",
    "QuickTestContextRequest",
    "QuickTestContextResult",
    "QuickTestDiagnosis",
    "QuickTestDiagnosisStage",
    "QuickTestPlatform",
    "QuickTestPrepareRequest",
    "QuickTestPrepareResult",
    "QuickTestReplayRequest",
    "QuickTestReplayResult",
    "QuickTestRunResult",
    "QuickTestSandboxMount",
    "QuickTestSandboxSpec",
    "QuickTestSpec",
    "QuickTestSuiteReplayRequest",
    "QuickTestSuiteReplayResult",
    "QuickTestTargetSpec",
    "QuickTestVerifyOnSaveResult",
    "build_quick_test_error_diagnosis",
    "build_quick_test_run_diagnosis",
    "discover_quick_test_suite_cases",
    "execute_prepared_quick_test",
    "get_quick_test_context",
    "prepare_quick_test",
    "promote_recorded_quick_test_candidate",
    "render_suite_junit_xml",
    "render_suite_markdown_summary",
    "replay_quick_test",
    "replay_quick_test_suite",
    "resolve_explicit_save_destination",
    "run_quick_test",
]
