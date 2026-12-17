# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from fsq_agent.application.contracts import EnvironmentSummary
from fsq_agent.environments import PlatformRuntimeService

__all__ = ["list_environments"]


def list_environments(platform: str | None = None) -> list[EnvironmentSummary]:
    runtime = PlatformRuntimeService()
    return [
        EnvironmentSummary(name=f"local-{item}", platform=item, ready=fact.ready, message=fact.message)
        for item in ((platform,) if platform else ("android", "web", "windows", "macos", "ios"))
        for fact in (runtime.check(item),)
    ]
