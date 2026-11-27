"""Structured diagnostics shared across all Litho channels (CLI, API, MCP, VS Code)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Diagnostic:
    severity: Severity
    code: str
    message: str
    line: int = 1
    column: int = 1
    source: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def __str__(self) -> str:
        loc = f"{self.source}:{self.line}:{self.column}" if self.source else f"{self.line}:{self.column}"
        return f"[{self.severity.upper()} {self.code}] {loc}: {self.message}"


class LithoError(Exception):
    """Base error carrying one or more structured diagnostics."""

    def __init__(self, message: str, diagnostics: list[Diagnostic] | None = None) -> None:
        super().__init__(message)
        self.diagnostics: list[Diagnostic] = diagnostics or [
            Diagnostic(severity="error", code="LITHO_ERR", message=message)
        ]
