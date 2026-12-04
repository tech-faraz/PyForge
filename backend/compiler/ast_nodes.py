"""Source-spanned syntax tree for the PyForge language."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, fields

from .diagnostics import Span


@dataclass(frozen=True, slots=True)
class Node:
    span: Span


@dataclass(frozen=True, slots=True)
class Statement(Node):
    """An instruction in the module or a block."""


@dataclass(frozen=True, slots=True)
class Expression(Node):
    """Syntax that produces a value."""


@dataclass(frozen=True, slots=True)
class AssignmentTarget(Node):
    """A name or indexed location written by an assignment."""


@dataclass(frozen=True, slots=True)
class Module(Node):
    items: tuple[FunctionDef | Statement, ...]


@dataclass(frozen=True, slots=True)
class FunctionDef(Node):
    name: str
    name_span: Span
    parameters: tuple[Parameter, ...]
    body: Block


@dataclass(frozen=True, slots=True)
class Parameter(Node):
    name: str


@dataclass(frozen=True, slots=True)
class Block(Node):
    statements: tuple[Statement, ...]


@dataclass(frozen=True, slots=True)
class Assign(Statement):
    target: AssignmentTarget
    value: Expression


@dataclass(frozen=True, slots=True)
class If(Statement):
    branches: tuple[tuple[Expression, Block], ...]
    else_block: Block | None


@dataclass(frozen=True, slots=True)
class While(Statement):
    condition: Expression
    body: Block


@dataclass(frozen=True, slots=True)
class For(Statement):
    target: NameTarget
    iterable: Expression
    body: Block


@dataclass(frozen=True, slots=True)
class Return(Statement):
    value: Expression | None


@dataclass(frozen=True, slots=True)
class ExprStmt(Statement):
    expression: Expression


@dataclass(frozen=True, slots=True)
class Literal(Expression):
    value: int | float | str | bool


@dataclass(frozen=True, slots=True)
class Name(Expression):
    identifier: str


@dataclass(frozen=True, slots=True)
class Unary(Expression):
    operator: str
    operand: Expression


@dataclass(frozen=True, slots=True)
class Binary(Expression):
    left: Expression
    operator: str
    right: Expression


@dataclass(frozen=True, slots=True)
class Logical(Expression):
    left: Expression
    operator: str
    right: Expression


@dataclass(frozen=True, slots=True)
class CompareChain(Expression):
    operands: tuple[Expression, ...]
    operators: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Call(Expression):
    callee: Name
    arguments: tuple[Expression, ...]


@dataclass(frozen=True, slots=True)
class ListLiteral(Expression):
    elements: tuple[Expression, ...]


@dataclass(frozen=True, slots=True)
class Index(Expression):
    container: Expression
    index: Expression


@dataclass(frozen=True, slots=True)
class NameTarget(AssignmentTarget):
    identifier: str


@dataclass(frozen=True, slots=True)
class IndexTarget(AssignmentTarget):
    container: Expression
    index: Expression


def iter_ast_nodes(root: Node) -> Iterator[Node]:
    """Yield nodes in the preorder used for cross-phase AST node IDs."""
    pending: list[object] = [root]
    while pending:
        item = pending.pop()
        if isinstance(item, Node):
            yield item
            pending.extend(getattr(item, member.name) for member in reversed(fields(item)))
        elif isinstance(item, tuple):
            pending.extend(reversed(item))
