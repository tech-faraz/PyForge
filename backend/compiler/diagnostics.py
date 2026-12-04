"""Shared result and source diagnostic types for PyForge compiler phases."""

from dataclasses import dataclass
from typing import Generic, Literal, TypeVar

Phase = Literal["lexer", "parser", "semantic", "ir", "optimizer", "codegen", "runtime"]
Severity = Literal["error", "warning"]
Artifact = TypeVar("Artifact")


@dataclass(frozen=True, slots=True)
class Position:
    """A one-based line and Unicode code point column."""

    line: int
    column: int


@dataclass(frozen=True, slots=True)
class Span:
    """A source range with an inclusive start and exclusive end."""

    start: Position
    end: Position


@dataclass(frozen=True, slots=True)
class RelatedLocation:
    message: str
    span: Span


@dataclass(frozen=True, slots=True)
class Diagnostic:
    phase: Phase
    severity: Severity
    code: str
    message: str
    span: Span | None
    related: tuple[RelatedLocation, ...] = ()


@dataclass(frozen=True, slots=True)
class PhaseResult(Generic[Artifact]):
    artifact: Artifact | None
    diagnostics: tuple[Diagnostic, ...] = ()
