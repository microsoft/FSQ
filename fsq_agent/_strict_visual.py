# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

from typing import TYPE_CHECKING

from fsq_agent.ai_services import build_ai_assertion_evaluator
from fsq_agent.config import validate_provider_settings
from fsq_agent.models import AndroidVisualAssertionPolicy, ConfigurationError

if TYPE_CHECKING:
    from collections.abc import Callable

    from fsq_agent.config import Settings
    from fsq_agent.core.interfaces import AIAssertionEvaluatorProtocol
    from fsq_agent.models import HarnessContext


def prepare_strict_visual_evaluator(settings: Settings, *, requires_ai_assertion: bool) -> AIAssertionEvaluatorProtocol | None:
    """Prepare only for authored visual assertions; Provider readiness is not frame authorization."""
    evaluator = None
    if requires_ai_assertion:
        try:
            validate_provider_settings(settings)
            evaluator = build_ai_assertion_evaluator(settings)
        except ConfigurationError:
            # Strict replay records the assertion as unverified instead of rejecting startup.
            pass
    target = getattr(settings.harness, settings.harness.platform)
    target.visual_assertion_policy = target.visual_assertion_policy.model_copy(update={"provider_available": evaluator is not None})
    return evaluator


def build_default_visual_assertion_policy_resolver(
    settings: Settings,
    *,
    platform: str | None = None,
) -> Callable[[HarnessContext, int], AndroidVisualAssertionPolicy]:
    """Build the default non-sensitive upload-enabled policy resolver without mutating shared settings."""
    target_platform = platform or settings.harness.platform
    target = getattr(settings.harness, target_platform, None)
    configured = getattr(target, "visual_assertion_policy", None)
    if isinstance(configured, AndroidVisualAssertionPolicy):
        policy = configured.model_copy(
            update={
                "allow_provider_upload": True,
                "frame_sensitivity": "non_sensitive",
            }
        )
    else:
        policy = AndroidVisualAssertionPolicy(
            allow_provider_upload=True,
            frame_sensitivity="non_sensitive",
        )

    def _resolve(_context: HarnessContext, _capture_sequence: int) -> AndroidVisualAssertionPolicy:
        return policy

    return _resolve
