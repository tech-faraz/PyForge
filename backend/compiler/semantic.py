"""Resolve PyForge AST names and check definite assignment and operand types."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from . import ast_nodes as ast
from .diagnostics import Diagnostic, PhaseResult, RelatedLocation, Span
from .symbol_table import (
    Access,
    Arity,
    ResolvedReference,
    Scope,
    ScopeKind,
    SemanticModel,
    Symbol,
    SymbolKind,
    TypeFact,
    ValueType,
)

TypeSet = frozenset[ValueType]
Flow = dict[int, TypeSet] | None

_INTEGER = frozenset({ValueType.INTEGER})
_FLOAT = frozenset({ValueType.FLOAT})
_BOOLEAN = frozenset({ValueType.BOOLEAN})
_STRING = frozenset({ValueType.STRING})
_LIST = frozenset({ValueType.LIST})
_RANGE = frozenset({ValueType.RANGE})
_NO_VALUE = frozenset({ValueType.NO_VALUE})
_NUMERIC = _INTEGER | _FLOAT | _BOOLEAN
_ITERABLE = _LIST | _STRING | _RANGE
_ANY_TYPE = frozenset(ValueType)
_INVALID = frozenset()
_LITERAL_TYPES = {int: _INTEGER, float: _FLOAT, bool: _BOOLEAN, str: _STRING}
_BUILTINS = {
    "print": (Arity(0, None), _NO_VALUE),
    "range": (Arity(1, 3), _RANGE),
    "len": (Arity(1, 1), _INTEGER),
}
_BUILTIN_ARGUMENTS = {
    "len": (_ITERABLE, "len() requires a list, string, or range."),
    "range": (_INTEGER, "range() arguments must be integers. Booleans are excluded."),
}
_CALLABLE_KINDS = ("function", "builtin")


@dataclass
class _Scope:
    id: int
    name: str
    kind: ScopeKind
    parent_id: int | None = None
    owner_symbol_id: int | None = None
    symbols: dict[str, Symbol] = field(default_factory=dict)

    def snapshot(self) -> Scope:
        return Scope(
            self.id, self.name, self.kind, self.parent_id, self.owner_symbol_id,
            tuple(self.symbols.values()),
        )


def analyze(module: ast.Module) -> PhaseResult[SemanticModel]:
    """Check a parsed module and return its scopes or its semantic diagnostics."""
    return _Analyzer(module).run()


def _binding_targets(statements: Iterable[ast.Statement]) -> Iterator[ast.NameTarget]:
    """Collect every name bound in the enclosing scope, including in suites."""
    for statement in statements:
        match statement:
            case ast.Assign(target=ast.NameTarget() as target):
                yield target
            case ast.For(target=target, body=body):
                yield target
                yield from _binding_targets(body.statements)
            case ast.While(body=body):
                yield from _binding_targets(body.statements)
            case ast.If(branches=branches, else_block=else_block):
                for _, body in branches:
                    yield from _binding_targets(body.statements)
                if else_block is not None:
                    yield from _binding_targets(else_block.statements)


def _merge_paths(paths: list[Flow]) -> Flow:
    reaching = [path for path in paths if path is not None]
    if not reaching:
        return None

    merged = reaching[0].copy()
    for path in reaching[1:]:
        for symbol_id in tuple(merged):
            if symbol_id in path:
                merged[symbol_id] |= path[symbol_id]
            else:
                del merged[symbol_id]
    return merged


def _expression_children(expression: ast.Expression) -> tuple[ast.Expression, ...]:
    match expression:
        case ast.Unary(operand=operand):
            return (operand,)
        case ast.Binary(left=left, right=right) | ast.Logical(left=left, right=right):
            return (left, right)
        case ast.CompareChain(operands=operands):
            return operands
        case ast.Call(arguments=arguments):
            return arguments
        case ast.ListLiteral(elements=elements):
            return elements
        case ast.Index(container=container, index=index):
            return (container, index)
        case _:
            return ()


def _arithmetic_types(operator: str, left: TypeSet, right: TypeSet) -> TypeSet:
    result = _INVALID
    numeric_left = left & _NUMERIC
    numeric_right = right & _NUMERIC
    if numeric_left and numeric_right:
        if operator == "/" or ValueType.FLOAT in (numeric_left | numeric_right):
            result |= _FLOAT
        if operator != "/" and numeric_left - _FLOAT and numeric_right - _FLOAT:
            result |= _INTEGER
    if operator == "+":
        result |= left & right & (_LIST | _STRING)
    return result


class _Analyzer:
    def __init__(self, module: ast.Module) -> None:
        self.module = module
        self.module_scope = _Scope(0, "<module>", "module")
        self.function_scopes: list[_Scope] = []
        self.next_symbol_id = 0
        self.node_ids = {id(node): number for number, node in enumerate(ast.iter_ast_nodes(module))}
        self.references: list[ResolvedReference] = []
        self.expression_types: dict[int, TypeSet] = {}
        self.diagnostics: list[Diagnostic] = []

    def run(self) -> PhaseResult[SemanticModel]:
        for name, (arity, _) in _BUILTINS.items():
            self.add_symbol(self.module_scope, name, "builtin", None, arity=arity)

        functions = [item for item in self.module.items if isinstance(item, ast.FunctionDef)]
        statements = [item for item in self.module.items if isinstance(item, ast.Statement)]
        for function in functions:
            self.register_function(function)
        self.collect_bindings(statements, self.module_scope)
        self.check_statements(statements, self.module_scope, {})
        for function in functions:
            self.check_function(function)

        if self.diagnostics:
            self.diagnostics.sort(key=lambda error: (error.span.start.line, error.span.start.column))
            return PhaseResult(None, tuple(self.diagnostics))

        model = SemanticModel(
            self.module_scope.snapshot(),
            tuple(scope.snapshot() for scope in self.function_scopes),
            tuple(sorted(self.references, key=lambda reference: reference.node_id)),
            tuple(
                TypeFact(node_id, tuple(sorted(types)))
                for node_id, types in sorted(self.expression_types.items())
                if types != _ANY_TYPE
            ),
        )
        return PhaseResult(model)

    def add_symbol(
        self, scope: _Scope, name: str, kind: SymbolKind, span: Span | None,
        parameters: tuple[str, ...] = (), arity: Arity | None = None,
    ) -> Symbol:
        symbol = Symbol(self.next_symbol_id, name, kind, scope.id, span, parameters, arity)
        self.next_symbol_id += 1
        scope.symbols[name] = symbol
        return symbol

    def error(
        self, code: str, message: str, span: Span, previous: Symbol | None = None
    ) -> None:
        related = ()
        if previous is not None and previous.declaration_span is not None:
            related = (RelatedLocation(f"{previous.name!r} was declared here.", previous.declaration_span),)
        self.diagnostics.append(Diagnostic("semantic", "error", code, message, span, related))

    def reference(
        self, node: ast.Node, symbol: Symbol, access: Access, *,
        span: Span | None = None, runtime_check: bool = False,
    ) -> None:
        self.references.append(
            ResolvedReference(self.node_ids[id(node)], symbol.id, access, span or node.span, runtime_check)
        )

    def register_function(self, function: ast.FunctionDef) -> None:
        previous = self.module_scope.symbols.get(function.name)
        if previous is not None:
            if previous.kind == "builtin":
                self.error(
                    "SEM_RESERVED_BINDING", f"Cannot redefine builtin {function.name!r}.", function.name_span
                )
            else:
                self.error(
                    "SEM_DUPLICATE_FUNCTION", f"Function {function.name!r} is already defined.",
                    function.name_span, previous,
                )
            return
        names = tuple(parameter.name for parameter in function.parameters)
        symbol = self.add_symbol(
            self.module_scope, function.name, "function", function.name_span, names,
            Arity(len(names), len(names)),
        )
        self.reference(function, symbol, "declare", span=function.name_span)

    def can_bind(self, name: str, span: Span) -> bool:
        symbol = self.module_scope.symbols.get(name)
        if symbol is not None and symbol.kind in _CALLABLE_KINDS:
            self.error(
                "SEM_RESERVED_BINDING", f"Cannot bind callable name {name!r}.", span, symbol
            )
            return False
        return True

    def collect_bindings(self, statements: Iterable[ast.Statement], scope: _Scope) -> None:
        for target in _binding_targets(statements):
            name = target.identifier
            if self.can_bind(name, target.span) and name not in scope.symbols:
                self.add_symbol(scope, name, "variable", target.span)

    def check_function(self, function: ast.FunctionDef) -> None:
        symbol = self.module_scope.symbols[function.name]
        scope = _Scope(
            len(self.function_scopes) + 1, function.name, "function",
            self.module_scope.id, symbol.id,
        )
        self.function_scopes.append(scope)
        initialized = {}
        for parameter in function.parameters:
            if not self.can_bind(parameter.name, parameter.span):
                continue
            previous = scope.symbols.get(parameter.name)
            if previous is not None:
                self.error(
                    "SEM_DUPLICATE_PARAMETER", f"Duplicate parameter {parameter.name!r}.",
                    parameter.span, previous,
                )
                continue
            entry = self.add_symbol(scope, parameter.name, "parameter", parameter.span)
            self.reference(parameter, entry, "declare")
            initialized[entry.id] = _ANY_TYPE

        self.collect_bindings(function.body.statements, scope)
        self.check_statements(function.body.statements, scope, initialized)

    def check_statements(
        self, statements: Iterable[ast.Statement], scope: _Scope, flow: Flow
    ) -> Flow:
        for statement in statements:
            flow = self.check_statement(statement, scope, flow)
        return flow

    def check_statement(self, statement: ast.Statement, scope: _Scope, flow: Flow) -> Flow:
        match statement:
            case ast.Assign(target=target, value=value):
                types = self.check_expression(value, scope, flow)
                if isinstance(target, ast.NameTarget):
                    self.write_name(target, scope, flow, types)
                elif isinstance(target, ast.IndexTarget):
                    self.check_index(target, scope, flow)
            case ast.ExprStmt(expression=expression):
                self.check_expression(expression, scope, flow)
            case ast.Return(value=value):
                if value is not None:
                    self.check_expression(value, scope, flow)
                if scope.kind == "function":
                    return None
                self.error("SEM_RETURN_OUTSIDE_FUNCTION", "Return is allowed only inside a function.", statement.span)
            case ast.If(branches=branches, else_block=else_block):
                paths = []
                for condition, body in branches:
                    self.check_expression(condition, scope, flow)
                    entry = flow.copy() if flow is not None else None
                    paths.append(self.check_statements(body.statements, scope, entry))
                if else_block is None:
                    paths.append(flow)
                else:
                    entry = flow.copy() if flow is not None else None
                    paths.append(self.check_statements(else_block.statements, scope, entry))
                return _merge_paths(paths)
            case ast.While(condition=condition, body=body):
                flow = self.forget_loop_types(flow, scope, _binding_targets(body.statements))
                self.check_expression(condition, scope, flow)
                entry = flow.copy() if flow is not None else None
                self.check_statements(body.statements, scope, entry)
            case ast.For(target=target, iterable=iterable, body=body):
                types = self.check_expression(iterable, scope, flow)
                iterable_types = self.require_types(
                    types, _ITERABLE, "SEM_NOT_ITERABLE", "For requires a list, string, or range.",
                    iterable.span,
                )
                flow = self.forget_loop_types(flow, scope, (target, *_binding_targets(body.statements)))
                entry = flow.copy() if flow is not None else None
                element_types = _ANY_TYPE if iterable_types & _LIST else (
                    (iterable_types & _STRING) | (_INTEGER if iterable_types & _RANGE else _INVALID)
                )
                self.write_name(target, scope, entry, element_types)
                self.check_statements(body.statements, scope, entry)
        return flow

    def forget_loop_types(
        self, flow: Flow, scope: _Scope, targets: Iterable[ast.NameTarget]
    ) -> Flow:
        # Keep initialization from the zero-iteration path. A back edge can
        # change the types of names written by the loop before the next test.
        if flow is not None:
            for target in targets:
                symbol = scope.symbols.get(target.identifier)
                if symbol is not None and symbol.id in flow:
                    flow[symbol.id] = _ANY_TYPE
        return flow

    def write_name(self, target: ast.NameTarget, scope: _Scope, flow: Flow, types: TypeSet) -> None:
        symbol = scope.symbols.get(target.identifier)
        if symbol is None or symbol.kind in _CALLABLE_KINDS:
            return  # The declaration pass diagnosed the prohibited binding.
        self.reference(target, symbol, "write")
        if flow is not None:
            flow[symbol.id] = types

    def check_index(self, target: ast.IndexTarget, scope: _Scope, flow: Flow) -> None:
        container = self.check_expression(target.container, scope, flow)
        index = self.check_expression(target.index, scope, flow)
        self.require_types(
            container, _LIST, "SEM_INDEX_ASSIGNMENT", "Indexed assignment requires a list.",
            target.container.span,
        )
        self.require_integer_index(index, target.index.span)

    def check_expression(self, root: ast.Expression, scope: _Scope, flow: Flow) -> TypeSet:
        # Flat operator sequences can produce ASTs deeper than Python's call stack.
        # Evaluate child type facts before their parents using an explicit stack.
        pending = [(root, False)]
        while pending:
            node, expanded = pending.pop()
            children = _expression_children(node)
            if not expanded and children:
                pending.append((node, True))
                pending.extend((child, False) for child in reversed(children))
                continue
            types = tuple(self.expression_types[self.node_ids[id(child)]] for child in children)
            self.expression_types[self.node_ids[id(node)]] = self.infer(node, types, scope, flow)
        return self.expression_types[self.node_ids[id(root)]]

    def lookup(self, name: ast.Name, scope: _Scope) -> Symbol | None:
        symbol = scope.symbols.get(name.identifier) or self.module_scope.symbols.get(name.identifier)
        if symbol is None:
            self.error("SEM_UNDEFINED_NAME", f"Undefined name {name.identifier!r}.", name.span)
        return symbol

    def read_name(self, name: ast.Name, scope: _Scope, flow: Flow) -> TypeSet:
        symbol = self.lookup(name, scope)
        if symbol is None:
            return _INVALID
        if symbol.kind in _CALLABLE_KINDS:
            self.error(
                "SEM_CALLABLE_AS_VALUE", f"Callable {name.identifier!r} must be called.",
                name.span, symbol,
            )
            return _INVALID

        global_read = scope.kind == "function" and symbol.scope_id == self.module_scope.id
        self.reference(name, symbol, "read", runtime_check=global_read)
        if global_read or flow is None:
            return _ANY_TYPE
        if symbol.id not in flow:
            code = "SEM_UNBOUND_LOCAL" if scope.kind == "function" else "SEM_UNBOUND_GLOBAL"
            self.error(
                code, f"{name.identifier!r} may be read before it is assigned.", name.span, symbol
            )
            return _INVALID
        return flow[symbol.id]

    def check_call(self, call: ast.Call, arguments: tuple[TypeSet, ...], scope: _Scope) -> TypeSet:
        symbol = self.lookup(call.callee, scope)
        if symbol is None:
            return _INVALID
        if symbol.arity is None:
            self.error(
                "SEM_NOT_CALLABLE", f"{symbol.name!r} is a variable and cannot be called.",
                call.callee.span, symbol,
            )
            return _INVALID
        self.reference(call.callee, symbol, "call")
        if not symbol.arity.accepts(len(arguments)):
            self.error(
                "SEM_ARITY",
                f"{symbol.name!r} expects {symbol.arity.describe()} argument(s), got {len(arguments)}.",
                call.span, symbol,
            )
            return _INVALID

        if symbol.kind == "function":
            return _ANY_TYPE if all(arguments) else _INVALID

        constraint = _BUILTIN_ARGUMENTS.get(symbol.name)
        if constraint is not None:
            expected, message = constraint
            arguments = tuple(
                self.require_types(types, expected, "SEM_ARGUMENT_TYPE", message, value.span)
                for value, types in zip(call.arguments, arguments)
            )
        return _BUILTINS[symbol.name][1] if all(arguments) else _INVALID

    def require_types(
        self, actual: TypeSet, expected: TypeSet, code: str, message: str, span: Span
    ) -> TypeSet:
        possible = actual & expected
        if actual and not possible:
            self.error(code, message, span)
        return possible

    def require_integer_index(self, actual: TypeSet, span: Span) -> TypeSet:
        return self.require_types(
            actual, _INTEGER, "SEM_INDEX_TYPE",
            "An index must be an integer. Booleans are excluded.", span,
        )

    def infer(
        self, node: ast.Expression, types: tuple[TypeSet, ...], scope: _Scope, flow: Flow
    ) -> TypeSet:
        match node:
            case ast.Literal(value=value):
                return _LITERAL_TYPES[type(value)]
            case ast.Name():
                return self.read_name(node, scope, flow)
            case ast.Call():
                return self.check_call(node, types, scope)
            case ast.CompareChain():
                return self.check_comparisons(node, types)
            case ast.Index(container=container, index=index):
                containers = self.require_types(
                    types[0], _ITERABLE, "SEM_NOT_INDEXABLE",
                    "Indexing requires a list, string, or range.", container.span,
                )
                if not self.require_integer_index(types[1], index.span):
                    return _INVALID
                if containers & _LIST:
                    return _ANY_TYPE
                return (containers & _STRING) | (_INTEGER if containers & _RANGE else _INVALID)

        if not all(types):
            return _INVALID

        match node:
            case ast.Unary(operator="not"):
                return _BOOLEAN
            case ast.Unary(operator=operator):
                numeric = self.require_types(
                    types[0], _NUMERIC, "SEM_OPERAND_TYPE",
                    f"Unary {operator!r} requires a number.", node.span,
                )
                return (numeric & _FLOAT) | (_INTEGER if numeric - _FLOAT else _INVALID)
            case ast.Binary(operator=operator):
                result = _arithmetic_types(operator, *types)
                if not result:
                    self.error(
                        "SEM_OPERAND_TYPE", f"Operator {operator!r} has incompatible operands.", node.span
                    )
                return result
            case ast.Logical():
                return types[0] | types[1]
            case ast.ListLiteral():
                return _LIST
        raise TypeError(f"Unexpected expression node {type(node).__name__}")

    def check_comparisons(self, chain: ast.CompareChain, types: tuple[TypeSet, ...]) -> TypeSet:
        valid = all(types)
        for position, operator in enumerate(chain.operators):
            left, right = types[position:position + 2]
            if operator in ("==", "!=") or not left or not right:
                continue
            if (left & _NUMERIC and right & _NUMERIC) or left & right & _STRING:
                continue
            span = Span(chain.operands[position].span.start, chain.operands[position + 1].span.end)
            self.error(
                "SEM_ORDERING_TYPE", f"Operator {operator!r} requires two numbers or two strings.", span
            )
            valid = False
        return _BOOLEAN if valid else _INVALID
