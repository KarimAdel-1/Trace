"""Compiler diagnostics shared by the contract and scenario compilers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Level = Literal["error", "warning"]


@dataclass
class Diagnostic:
    """One compiler finding. ``line`` is the 1-based YAML line, or None if not attributable."""

    level: Level
    line: int | None
    message: str

    def to_dict(self) -> dict:
        return {"level": self.level, "line": self.line, "message": self.message}

    def format(self, path: str | None = None) -> str:
        """Render as ``path:line: level: message`` (compiler style, clickable in most editors)."""
        where = path or "<input>"
        if self.line is not None:
            where = f"{where}:{self.line}"
        return f"{where}: {self.level}: {self.message}"


@dataclass
class DiagnosticSink:
    """Collects diagnostics while a document is being compiled."""

    items: list[Diagnostic] = field(default_factory=list)

    def error(self, line: int | None, message: str) -> None:
        self.items.append(Diagnostic("error", line, message))

    def warning(self, line: int | None, message: str) -> None:
        self.items.append(Diagnostic("warning", line, message))

    @property
    def has_errors(self) -> bool:
        return any(d.level == "error" for d in self.items)

    def sorted(self) -> list[Diagnostic]:
        """Diagnostics in source order (file-level findings first); stable for equal lines."""
        return sorted(self.items, key=lambda d: (d.line if d.line is not None else 0))
