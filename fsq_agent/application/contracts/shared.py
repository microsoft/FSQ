# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


class ApplicationErrorCode(StrEnum):
    QUICK_TEST_INSUFFICIENT = "quick_test.insufficient"
    QUICK_TEST_APPLICATION_MISSING = "quick_test.application_missing"
    QUICK_TEST_APPLICATION_NOT_FOUND = "quick_test.application_not_found"
    QUICK_TEST_APPLICATION_AMBIGUOUS = "quick_test.application_ambiguous"
    QUICK_TEST_TARGET_NOT_FOUND = "quick_test.target_not_found"
    QUICK_TEST_CASE_NAMING_FAILED = "quick_test.case_naming_failed"
    QUICK_TEST_INVALID_WEB_ADDRESS = "quick_test.invalid_web_address"
    QUICK_TEST_DISCOVERY_FAILED = "quick_test.discovery_failed"
    QUICK_TEST_INFERENCE_FAILED = "quick_test.inference_failed"
    QUICK_TEST_PREREQUISITES = "quick_test.prerequisites"
    QUICK_TEST_PERSISTENCE_FAILED = "quick_test.persistence_failed"
    QUICK_TEST_PLATFORM_REQUIRED = "quick_test.platform_required"
    QUICK_TEST_NO_CASES_MATCHED = "quick_test.no_cases_matched"
    CASE_NOT_FOUND = "case.not_found"
    CASE_INVALID = "case.invalid"
    SECRET_NOT_FOUND = "secret.not_found"  # noqa: S105 -- stable error code, not a credential.
    CONFIGURATION_INVALID = "configuration.invalid"
    PROVIDER_UNAVAILABLE = "provider.unavailable"
    ENVIRONMENT_UNAVAILABLE = "environment.unavailable"
    RUN_SOURCE_CHANGED = "run.source_changed"
    RUN_EXPORT_INVALID = "run.export_invalid"
    RUN_COMPARISON_INVALID = "run.comparison_invalid"
    RUN_EXECUTION_FAILED = "run.execution_failed"
    RUN_CANCELLED = "run.cancelled"
    RUN_NOT_FOUND = "run.not_found"
    RUN_ID_CONFLICT = "run.id_conflict"
    RUN_METADATA_INVALID = "run.metadata_invalid"
    RUN_LOGS_UNAVAILABLE = "run.logs_unavailable"
    RUN_LOGS_INVALID = "run.logs_invalid"
    RUN_REPORT_UNAVAILABLE = "run.report_unavailable"
    RUN_REPORT_GENERATION_FAILED = "run.report_generation_failed"
    RUN_REPORT_OPEN_FAILED = "run.report_open_failed"
    RUN_ID_ALLOCATION_FAILED = "run.id_allocation_failed"
    INTERNAL_ERROR = "internal.error"


class ApplicationErrorCategory(StrEnum):
    REQUEST_VALIDATION = "request_validation"
    CONFIGURATION = "configuration"
    UNAVAILABLE = "unavailable"
    INTERNAL = "internal"


class ApplicationRecordType(StrEnum):
    EVENT = "event"
    RESULT = "result"
    ERROR = "error"


def _record_metadata(*, operation: str, status: str) -> dict[str, object]:
    return {"schema_version": "fsq.machine/v1", "operation": operation, "status": status, "timestamp": datetime.now(UTC).isoformat()}


class ApplicationError(Exception):
    def __init__(self, *, code: ApplicationErrorCode, category: ApplicationErrorCategory, message: str, action: str | None = None, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code, self.category, self.message, self.action, self.details = code, category, message, action, details or {}

    def to_record(self, *, operation: str = "unknown") -> dict[str, object]:
        return {
            **_record_metadata(operation=operation, status="error"),
            "type": ApplicationRecordType.ERROR.value,
            "error": {"code": self.code.value, "category": self.category.value, "message": self.message, "action": self.action, "details": self.details},
        }


def result_record(result: object, *, operation: str = "unknown", status: str = "success", warnings: list[str] | None = None) -> dict[str, object]:
    return {**_record_metadata(operation=operation, status=status), "type": ApplicationRecordType.RESULT.value, "warnings": warnings or [], "result": result}


def event_record(event: object, *, operation: str = "unknown") -> dict[str, object]:
    return {**_record_metadata(operation=operation, status="running"), "type": ApplicationRecordType.EVENT.value, "event": event}
