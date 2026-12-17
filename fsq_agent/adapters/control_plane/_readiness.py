# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def _doctor_record(detail) -> dict[str, Any]:
    return {"status": detail.status, "message": detail.message or "", "action": detail.action or "", "code": detail.code}


def diagnosed_readiness(diagnosis) -> dict[str, Any]:
    checks = diagnosis.checks
    targets = (checks.runtime, checks.target_configuration, checks.target_availability)
    target = next((item for item in targets if item.status in {"unavailable", "error"}), None)
    target = target or next((item for item in targets if item.status != "ready"), checks.target_availability)
    payload = {
        "platformId": diagnosis.platform,
        "platform": _doctor_record(checks.configuration),
        "provider": _doctor_record(checks.provider),
        "target": _doctor_record(target),
        "strict": _doctor_record(checks.strict_core),
        "prerequisites": [item.model_dump(mode="json") for item in diagnosis.prerequisites],
        "commands": {
            "caseCreate": _doctor_record(diagnosis.commands.case_create),
            "caseTest": _doctor_record(diagnosis.commands.case_test),
            "caseTestSuggest": _doctor_record(diagnosis.commands.case_test_suggest),
        },
        "checkedAt": diagnosis.checked_at or datetime.now(UTC).isoformat(),
        "checks": checks.model_dump(mode="json"),
        "status": diagnosis.status,
    }
    if diagnosis.preparation is not None:
        payload["commands"]["prepare"] = _doctor_record(diagnosis.preparation)
    if diagnosis.platform in {"android", "ios"}:
        payload["targetId"] = diagnosis.target_id
    return payload
