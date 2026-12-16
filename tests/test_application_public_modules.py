# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from fsq_agent import application
from fsq_agent.application import cases, contracts, environments, providers, quick_test, runs, secrets


def test_resource_modules_export_the_package_public_objects() -> None:
    assert cases.create_case is application.create_case
    assert cases.test_case is application.test_case
    assert runs.list_runs is application.list_runs
    assert runs.show_run is application.show_run
    assert runs.read_run_logs is application.read_run_logs
    assert providers.configure_azure_openai is application.configure_azure_openai
    assert providers.request_github_device_code is application.request_github_device_code
    assert providers.complete_github_configuration is application.complete_github_configuration
    assert providers.provider_status is application.provider_status
    assert environments.list_environments is application.list_environments
    assert secrets.list_runtime_secrets is application.list_runtime_secrets
    assert secrets.set_runtime_secret is application.set_runtime_secret
    assert secrets.delete_runtime_secret is application.delete_runtime_secret
    assert set(secrets.__all__) == {"list_runtime_secrets", "set_runtime_secret", "delete_runtime_secret"}


def test_contracts_use_canonical_type_identity() -> None:
    for name in contracts.__all__:
        assert getattr(application, name) is getattr(contracts, name)
        if name.startswith("QuickTest"):
            assert getattr(quick_test, name) is getattr(contracts, name)
