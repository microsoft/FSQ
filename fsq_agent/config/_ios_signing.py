# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from fsq_agent.config._paths import _user_config_root
from fsq_agent.config._yaml import _UniqueKeyLoader
from fsq_agent.models import ConfigurationError


class IOSSigningConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, str_strip_whitespace=True)

    xcode_org_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", repr=False)
    xcode_signing_id: str = Field(min_length=1, max_length=128, repr=False)
    updated_wda_bundle_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9.-]{0,254}$", repr=False)

    @field_validator("xcode_signing_id")
    @classmethod
    def _validate_signing_id(cls, value: str) -> str:
        if not value.isascii() or not value.isprintable():
            raise ValueError("Invalid signing identity.")
        return value


def _read_signing_yaml(path: Path) -> str:
    if path.is_symlink() or path.resolve() != path or (path.exists() and not path.is_file()):
        raise ValueError("Signing path is not a regular unredirected file.")
    return path.read_text(encoding="utf-8")


def load_ios_signing(user_config_root: str | Path | None = None) -> IOSSigningConfig | None:
    """Read operator-managed WDA signing without creating or changing files."""
    try:
        source = _read_signing_yaml(_user_config_root(user_config_root).absolute() / "ios-signing.yaml")
        document = yaml.load(source, Loader=_UniqueKeyLoader)  # noqa: S506 -- SafeLoader subclass.
        return IOSSigningConfig.model_validate(document)
    except FileNotFoundError:
        return None
    except (OSError, RuntimeError, ValueError, yaml.YAMLError, ConfigurationError):
        raise ConfigurationError("Invalid local iOS signing configuration. Check ios-signing.yaml in your user configuration directory.") from None
