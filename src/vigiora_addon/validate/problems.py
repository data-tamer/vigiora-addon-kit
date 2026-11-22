from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Problem:
    """A path (a manifest field like "run.images[0]", a file like "images/icon.png" or "files") and a plain sentence."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


@dataclass
class ValidationResult:
    ok: bool
    problems: list[Problem] = field(default_factory=list)
    #: Present when the manifest itself is valid, even if other files had problems.
    manifest: dict[str, Any] | None = None
