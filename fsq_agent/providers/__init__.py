# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from fsq_agent.providers._azure_openai import verify_azure_openai_candidate, verify_azure_openai_credential
from fsq_agent.providers._base import ApiKeyProvider, BaseProvider, ProviderReadiness, get_provider
from fsq_agent.providers._connection_test import ProviderConnectionTestResult, test_model_provider_connection
from fsq_agent.providers._deepseek import DeepSeekModel, list_deepseek_models
from fsq_agent.providers._factory import (
    ModelProviderFactory,
    build_model_provider_session,
    check_provider_readiness,
    prepare_model_provider_session,
    refresh_model_provider_session,
)
from fsq_agent.providers._github_copilot import (
    GitHubCopilotAuthorization,
    GitHubCopilotModel,
    GitHubDeviceCode,
    activate_github_copilot_authorization,
    activate_github_copilot_from_gh_cli,
    complete_github_copilot_device_flow,
    list_github_copilot_models,
    list_saved_github_copilot_models,
    request_github_copilot_device_code,
)
from fsq_agent.providers._google_gemini import GoogleGeminiModel, list_google_gemini_models
from fsq_agent.providers._kimi import KimiModel, list_kimi_models
from fsq_agent.providers._openai import OpenAIModel, list_openai_models
from fsq_agent.providers._session import ModelProviderSession

__all__ = [
    "ApiKeyProvider",
    "BaseProvider",
    "DeepSeekModel",
    "GitHubCopilotAuthorization",
    "GitHubCopilotModel",
    "GitHubDeviceCode",
    "GoogleGeminiModel",
    "KimiModel",
    "ModelProviderFactory",
    "ModelProviderSession",
    "OpenAIModel",
    "ProviderConnectionTestResult",
    "ProviderReadiness",
    "activate_github_copilot_authorization",
    "activate_github_copilot_from_gh_cli",
    "build_model_provider_session",
    "check_provider_readiness",
    "complete_github_copilot_device_flow",
    "get_provider",
    "list_deepseek_models",
    "list_github_copilot_models",
    "list_google_gemini_models",
    "list_kimi_models",
    "list_openai_models",
    "list_saved_github_copilot_models",
    "prepare_model_provider_session",
    "refresh_model_provider_session",
    "request_github_copilot_device_code",
    "test_model_provider_connection",
    "verify_azure_openai_candidate",
    "verify_azure_openai_credential",
]
