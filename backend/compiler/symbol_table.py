"""Symbol-table records and resolved references produced by semantic analysis."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from .diagnostics import Span

SymbolKind = Literal["variable", "parameter", "function", "builtin"]
ScopeKind = Literal["module", "function"]
Access = Literal["read", "write", "call", "declare"]


class ValueType(StrEnum):
    INTEGER = "integer"
    FLOAT = "float"
    BOOLEAN = "boolean"
    STRING = "string"
    LIST = "list"
    RANGE = "range"
    NO_VALUE = "no-value"


@dataclass(frozen=True, slots=True)
class Arity:
    minimum: int
    maximum: int | None

    def accepts(self, count: int) -> bool:
        return count >= self.minimum and (self.maximum is None or count <= self.maximum)

    def describe(self) -> str:
        if self.maximum == self.minimum:
            return f"{self.minimum}"
        if self.maximum is None:
            return f"at least {self.minimum}"
        return f"{self.minimum} to {self.maximum}"


@dataclass(frozen=True, slots=True)
class Symbol:
    id: int
    name: str
    kind: SymbolKind
    scope_id: int
    declaration_span: Span | None
    parameter_names: tuple[str, ...] = ()
    arity: Arity | None = None


@dataclass(frozen=True, slots=True)
class Scope:
    id: int
    name: str
    kind: ScopeKind
    parent_id: int | None
    owner_symbol_id: int | None
    symbols: tuple[Symbol, ...]


@dataclass(frozen=True, slots=True)
class ResolvedReference:
    node_id: int
    symbol_id: int
    access: Access
    span: Span
    requires_initialization_check: bool = False


@dataclass(frozen=True, slots=True)
class TypeFact:
    node_id: int
    possible_types: tuple[ValueType, ...]


@dataclass(frozen=True, slots=True)
class SemanticModel:
    """Inspectable semantic data indexed by symbol IDs and AST preorder node IDs."""

    module_scope: Scope
    function_scopes: tuple[Scope, ...]
    references: tuple[ResolvedReference, ...]
    type_facts: tuple[TypeFact, ...]
