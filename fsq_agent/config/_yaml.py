# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from collections.abc import Hashable
from typing import Any

import yaml

from fsq_agent.models import ConfigurationError


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_unique_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, Hashable):
            raise ConfigurationError("YAML configuration keys must be scalar values.")
        if key in mapping:
            raise ConfigurationError("Configuration contains a duplicate YAML key.", context={"key": str(key)})
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)
