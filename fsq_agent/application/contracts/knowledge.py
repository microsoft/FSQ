# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class KnowledgeCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    current_directory: Path
    knowledge_path: Path | None = None


class KnowledgeCheckDiagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    severity: Literal["error", "warning"]
    code: str
    path: str
    message: str


class KnowledgeCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    root_path: Path
    valid: bool
    checked_files: int
    platforms: list[str] = Field(default_factory=list)
    error_count: int
    warning_count: int
    diagnostics: list[KnowledgeCheckDiagnostic] = Field(default_factory=list)
