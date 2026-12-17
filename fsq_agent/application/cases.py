# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from fsq_agent.application._case_format import format_case, format_cases
from fsq_agent.application.contracts.cases import (
    CaseFormatBatchRequest,
    CaseFormatBatchResult,
    CaseFormatDiagnostic,
    CaseFormatRequest,
    CaseFormatResult,
    CaseSaveRequest,
    CaseSaveResult,
)
from fsq_agent.application.contracts.quick_test import QuickTestPrepareRequest, QuickTestRunResult, QuickTestSuiteReplayRequest, QuickTestSuiteReplayResult
from fsq_agent.application.quick_test import replay_quick_test_suite, run_quick_test
from fsq_agent.models import ConfigurationError


async def create_case(request: QuickTestPrepareRequest, *, agent_factory, event_sink=None, check_cancelled=None) -> QuickTestRunResult:
    """Explore one Goal and save a validated passing recording by default."""
    if request.save_case is None:
        request = request.model_copy(update={"save_case": True})
    return await run_quick_test(request, agent_factory=agent_factory, event_sink=event_sink, check_cancelled=check_cancelled)


def test_case(request: QuickTestSuiteReplayRequest, *, event_sink=None, cancel_check=None, visual_assertion_policy_resolver=None) -> QuickTestSuiteReplayResult:  # noqa: PT028 - Application operation, not a pytest test.
    """Strictly replay each selected Case through the shared suite operation."""
    return replay_quick_test_suite(request, event_sink=event_sink, cancel_check=cancel_check, visual_assertion_policy_resolver=visual_assertion_policy_resolver)


def save_recorded_case(request: CaseSaveRequest) -> CaseSaveResult:
    import json

    from fsq_agent.execution import publish_recorded_case

    draft = False
    try:
        metadata = json.loads(request.candidate_path.with_name("recording.json").read_text(encoding="utf-8"))
        if not isinstance(metadata, dict) or not isinstance(metadata.get("draft"), bool):
            raise ConfigurationError("Invalid recording metadata.")
        draft = metadata["draft"]
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        raise ConfigurationError("Unable to read recording metadata.") from exc
    path, outcome = publish_recorded_case(candidate_path=request.candidate_path, destination_directory=request.destination_directory, platform=request.platform, case_name=request.case_name)
    return CaseSaveResult(path=path, outcome=outcome, draft=draft)


__all__ = [
    "CaseFormatBatchRequest",
    "CaseFormatBatchResult",
    "CaseFormatDiagnostic",
    "CaseFormatRequest",
    "CaseFormatResult",
    "CaseSaveRequest",
    "CaseSaveResult",
    "create_case",
    "format_case",
    "format_cases",
    "save_recorded_case",
    "test_case",
]
