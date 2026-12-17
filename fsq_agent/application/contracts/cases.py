# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CaseFormatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    current_directory: Path
    case_path: Path
    mode: Literal["check", "diff", "write"] = "check"


class CaseFormatDiagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    code: str
    message: str
    file: str
    step_index: int | None = None
    field_path: list[str | int] = Field(default_factory=list)


class CaseFormatResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    path: Path
    mode: Literal["check", "diff", "write"]
    valid: bool
    formatted: bool = False
    changed: bool = False
    needs_formatting: bool = False
    diagnostics: list[CaseFormatDiagnostic] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    diff: str | None = None
    validation_scope: str = "document-local static validation; referenced files and runtime readiness are not checked"


class CaseFormatBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    current_directory: Path
    target_path: Path
    mode: Literal["check", "diff", "write"] = "check"


class CaseFormatBatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    root_path: Path
    mode: Literal["check", "diff", "write"]
    total: int
    valid_count: int
    formatted_count: int
    changed_count: int
    needs_formatting_count: int
    invalid_count: int
    valid: bool
    formatted: bool
    changed: bool
    needs_formatting: bool
    files: list[CaseFormatResult] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class CaseSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    candidate_path: Path
    destination_directory: Path
    platform: Literal["android", "web", "windows", "macos", "ios"]
    case_name: str


class CaseSaveResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    path: Path | None
    outcome: Literal["created", "unchanged", "conflict", "failed"]
    draft: bool = False
