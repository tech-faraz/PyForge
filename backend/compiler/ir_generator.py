"""Lower a parsed and semantically checked PyForge program to three-address IR."""

from __future__ import annotations

from collections.abc import Generator, Iterable

from . import ast_nodes as ast
from .diagnostics import Diagnostic, PhaseResult, Span
from .ir import (
    TERMINATORS,
    BasicBlock,
    Binding,
    Callee,
    CodeUnit,
    Constant,
    Instruction,
    IRProgram,
    Label,
    Op,
    Operand,
    Temporary,
)
from .symbol_table import Access, Scope, SemanticModel, Symbol

_UNARY_OPS = {"+": Op.POS, "-": Op.NEG, "not": Op.NOT}
_BINARY_OPS = {
    "+": Op.ADD, "-": Op.SUB, "*": Op.MUL, "/": Op.DIV, "//": Op.FLOOR_DIV, "%": Op.MOD,
}
_COMPARE_OPS = {
    "==": Op.EQ, "!=": Op.NE, "<": Op.LT, "<=": Op.LE, ">": Op.GT, ">=": Op.GE,
}


class _ModelError(Exception):
    def __init__(self, message: str, span: Span) -> None:
        super().__init__(message)
        self.diagnostic = Diagnostic("ir", "error", "IR_INVALID_MODEL", message, span)


def generate_ir(module: ast.Module, model: SemanticModel) -> PhaseResult[IRProgram]:
    """Generate IR using the semantic model for this AST."""
    try:
        return PhaseResult(_Generator(module, model).generate())
    except _ModelError as error:
        return PhaseResult(None, (error.diagnostic,))


def _binding(symbol: Symbol) -> Binding:
    return Binding(symbol.id, symbol.name)


def _end(span: Span) -> Span:
    return Span(span.end, span.end)


class _Generator:
    def __init__(self, module: ast.Module, model: SemanticModel) -> None:
        self.module = module
        self.module_scope = model.module_scope
        self.function_scopes = {scope.owner_symbol_id: scope for scope in model.function_scopes}
        self.symbols = {
            symbol.id: symbol
            for scope in (model.module_scope, *model.function_scopes)
            for symbol in scope.symbols
        }
        self.references = {reference.node_id: reference for reference in model.references}
        self.node_ids = {id(node): node_id for node_id, node in enumerate(ast.iter_ast_nodes(module))}
        self.next_temporary = 0
        self.next_label = 0

    def temporary(self) -> Temporary:
        result = Temporary(self.next_temporary)
        self.next_temporary += 1
        return result

    def label(self, hint: str) -> Label:
        result = Label(self.next_label, hint)
        self.next_label += 1
        return result

    def resolve(self, node: ast.Node, name: str, access: Access) -> Symbol:
        reference = self.references.get(self.node_ids[id(node)])
        if reference is not None and reference.access == access:
            symbol = self.symbols.get(reference.symbol_id)
            if symbol is not None and symbol.name == name:
                return symbol
        raise _ModelError(f"Missing or mismatched semantic {access} reference for {name!r}.", node.span)

    def generate(self) -> IRProgram:
        globals_ = tuple(_binding(symbol) for symbol in self.module_scope.symbols if symbol.kind == "variable")
        entry = _UnitBuilder(self, self.module_scope)
        entry.statements(item for item in self.module.items if isinstance(item, ast.Statement))
        entry.emit(Op.HALT, _end(self.module.span))

        functions = tuple(
            self.function(item) for item in self.module.items if isinstance(item, ast.FunctionDef)
        )
        return IRProgram(entry.finish(), functions, globals_)

    def function(self, node: ast.FunctionDef) -> CodeUnit:
        symbol = self.resolve(node, node.name, "declare")
        scope = self.function_scopes.get(symbol.id)
        if symbol.kind != "function" or scope is None:
            raise _ModelError(f"Missing semantic scope for function {node.name!r}.", node.name_span)
        parameters = tuple(
            _binding(self.resolve(parameter, parameter.name, "declare")) for parameter in node.parameters
        )
        unit = _UnitBuilder(self, scope, parameters)
        unit.statements(node.body.statements)
        if unit.is_open:
            span = _end(node.body.span)
            unit.emit(Op.RETURN, span, unit.value(Op.CONST, span, Constant(None)))
        return unit.finish()


class _UnitBuilder:
    def __init__(self, generator: _Generator, scope: Scope, parameters: tuple[Binding, ...] = ()) -> None:
        self.generator = generator
        self.scope = scope
        self.parameters = parameters
        self.entry = generator.label("entry")
        self.current: Label | None = self.entry
        self.instructions: list[Instruction] = []
        self.blocks: list[BasicBlock] = []

    @property
    def is_open(self) -> bool:
        return self.current is not None

    def begin(self, label: Label) -> None:
        assert not self.is_open
        self.current = label

    def emit(
        self, op: Op, span: Span, *operands: Operand, destination: Temporary | None = None
    ) -> None:
        assert self.current is not None
        self.instructions.append(Instruction(op, destination, operands, span))
        if op in TERMINATORS:
            self.blocks.append(BasicBlock(self.current, tuple(self.instructions)))
            self.instructions.clear()
            self.current = None

    def value(self, op: Op, span: Span, *operands: Operand) -> Temporary:
        result = self.generator.temporary()
        self.emit(op, span, *operands, destination=result)
        return result

    def finish(self) -> CodeUnit:
        assert not self.is_open
        locals_ = (
            tuple(_binding(symbol) for symbol in self.scope.symbols)
            if self.scope.kind == "function"
            else ()
        )
        return CodeUnit(
            self.scope.name, self.scope.owner_symbol_id, self.parameters, locals_, self.entry,
            tuple(self.blocks),
        )

    def statements(self, statements: Iterable[ast.Statement]) -> None:
        for statement in statements:
            if not self.is_open:
                self.begin(self.generator.label("unreachable"))
            self.statement(statement)

    def statement(self, statement: ast.Statement) -> None:
        match statement:
            case ast.Assign(target=target, value=expression):
                value = self.expression(expression)
                if isinstance(target, ast.NameTarget):
                    self.store(target, value)
                elif isinstance(target, ast.IndexTarget):
                    container = self.expression(target.container)
                    index = self.expression(target.index)
                    self.emit(Op.SET_ITEM, target.span, container, index, value)
            case ast.ExprStmt(expression=expression):
                self.expression(expression)
            case ast.Return(value=expression):
                if expression is None:
                    value = self.value(Op.CONST, statement.span, Constant(None))
                else:
                    value = self.expression(expression)
                self.emit(Op.RETURN, statement.span, value)
            case ast.If():
                self.conditional(statement)
            case ast.While():
                self.while_loop(statement)
            case ast.For():
                self.for_loop(statement)

    def store(self, target: ast.NameTarget, value: Temporary) -> None:
        symbol = self.generator.resolve(target, target.identifier, "write")
        if symbol.scope_id != self.scope.id or symbol.kind not in ("variable", "parameter"):
            raise _ModelError(f"Invalid slot for write to {target.identifier!r}.", target.span)
        op = Op.STORE_GLOBAL if self.scope.kind == "module" else Op.STORE_LOCAL
        self.emit(op, target.span, _binding(symbol), value)

    def conditional(self, node: ast.If) -> None:
        join = self.generator.label("if_end")
        join_needed = node.else_block is None
        for index, (condition, body) in enumerate(node.branches):
            taken = self.generator.label("if_body")
            if index + 1 < len(node.branches):
                otherwise = self.generator.label("elif_test")
            elif node.else_block is not None:
                otherwise = self.generator.label("else_body")
            else:
                otherwise = join

            test = self.expression(condition)
            self.emit(Op.BRANCH, condition.span, test, taken, otherwise)
            self.begin(taken)
            self.statements(body.statements)
            if self.is_open:
                self.emit(Op.JUMP, _end(body.span), join)
                join_needed = True
            if otherwise != join:
                self.begin(otherwise)

        if node.else_block is not None:
            self.statements(node.else_block.statements)
            if self.is_open:
                self.emit(Op.JUMP, _end(node.else_block.span), join)
                join_needed = True
        if join_needed:
            self.begin(join)

    def while_loop(self, node: ast.While) -> None:
        test = self.generator.label("while_test")
        body = self.generator.label("while_body")
        end = self.generator.label("while_end")
        self.emit(Op.JUMP, node.span, test)
        self.begin(test)
        condition = self.expression(node.condition)
        self.emit(Op.BRANCH, node.condition.span, condition, body, end)
        self.begin(body)
        self.statements(node.body.statements)
        if self.is_open:
            self.emit(Op.JUMP, _end(node.body.span), test)
        self.begin(end)

    def for_loop(self, node: ast.For) -> None:
        iterable = self.expression(node.iterable)
        iterator = self.value(Op.GET_ITER, node.iterable.span, iterable)
        test = self.generator.label("for_next")
        body = self.generator.label("for_body")
        end = self.generator.label("for_end")

        self.emit(Op.JUMP, node.span, test)
        self.begin(test)
        item = self.value(Op.ITER_NEXT, node.iterable.span, iterator, body, end)
        self.begin(body)
        self.store(node.target, item)
        self.statements(node.body.statements)
        if self.is_open:
            self.emit(Op.JUMP, _end(node.body.span), test)
        self.begin(end)

    def expression(self, root: ast.Expression) -> Temporary:
        # Each lowering routine yields a child to visit and resumes with its
        # temporary. An explicit stack also handles deep, flat operator chains.
        stack = [self.lower_expression(root)]
        completed = None
        while stack:
            frame = stack[-1]
            try:
                child = next(frame) if completed is None else frame.send(completed)
            except StopIteration as finished:
                completed = finished.value
                stack.pop()
            else:
                stack.append(self.lower_expression(child))
                completed = None
        assert completed is not None
        return completed

    def lower_expression(self, node: ast.Expression) -> Generator[ast.Expression, Temporary, Temporary]:
        match node:
            case ast.Literal(value=value):
                return self.value(Op.CONST, node.span, Constant(value))
            case ast.Name(identifier=name):
                symbol = self.generator.resolve(node, name, "read")
                global_scope = self.generator.module_scope.id
                if symbol.kind not in ("variable", "parameter") or symbol.scope_id not in (
                    self.scope.id, global_scope,
                ):
                    raise _ModelError(f"Invalid slot for read of {name!r}.", node.span)
                op = Op.LOAD_GLOBAL if symbol.scope_id == global_scope else Op.LOAD_LOCAL
                return self.value(op, node.span, _binding(symbol))
            case ast.Unary(operator=operator, operand=operand):
                value = yield operand
                return self.value(_UNARY_OPS[operator], node.span, value)
            case ast.Binary(left=left, operator=operator, right=right):
                left_value = yield left
                right_value = yield right
                return self.value(_BINARY_OPS[operator], node.span, left_value, right_value)
            case ast.Logical():
                return (yield from self.logical(node))
            case ast.CompareChain():
                return (yield from self.comparison(node))
            case ast.Call(callee=callee, arguments=arguments):
                symbol = self.generator.resolve(callee, callee.identifier, "call")
                if symbol.kind not in ("function", "builtin"):
                    raise _ModelError(f"Invalid callee {callee.identifier!r}.", callee.span)
                values = []
                for argument in arguments:
                    values.append((yield argument))
                op = Op.CALL_BUILTIN if symbol.kind == "builtin" else Op.CALL
                return self.value(op, node.span, Callee(symbol.id, symbol.name), *values)
            case ast.ListLiteral(elements=elements):
                values = []
                for element in elements:
                    values.append((yield element))
                return self.value(Op.BUILD_LIST, node.span, *values)
            case ast.Index(container=container, index=index):
                container_value = yield container
                index_value = yield index
                return self.value(Op.GET_ITEM, node.span, container_value, index_value)
        raise TypeError(f"Unexpected expression node {type(node).__name__}")

    def logical(self, node: ast.Logical) -> Generator[ast.Expression, Temporary, Temporary]:
        left = yield node.left
        result = self.generator.temporary()
        rhs = self.generator.label("logical_rhs")
        join = self.generator.label("logical_end")
        self.emit(Op.COPY, node.left.span, left, destination=result)
        true_label, false_label = (rhs, join) if node.operator == "and" else (join, rhs)
        self.emit(Op.BRANCH, node.left.span, left, true_label, false_label)

        self.begin(rhs)
        right = yield node.right
        self.emit(Op.COPY, node.right.span, right, destination=result)
        self.emit(Op.JUMP, _end(node.span), join)
        self.begin(join)
        return result

    def comparison(self, node: ast.CompareChain) -> Generator[ast.Expression, Temporary, Temporary]:
        left = yield node.operands[0]
        if len(node.operators) == 1:
            right = yield node.operands[1]
            return self.value(_COMPARE_OPS[node.operators[0]], node.span, left, right)

        result = self.generator.temporary()
        join = self.generator.label("compare_end")
        for index, operator in enumerate(node.operators):
            right_node = node.operands[index + 1]
            right = yield right_node
            span = Span(node.operands[index].span.start, right_node.span.end)
            test = self.value(_COMPARE_OPS[operator], span, left, right)
            self.emit(Op.COPY, span, test, destination=result)
            if index + 1 < len(node.operators):
                continuation = self.generator.label("compare_next")
                self.emit(Op.BRANCH, span, test, continuation, join)
                self.begin(continuation)
            left = right
        self.emit(Op.JUMP, _end(node.span), join)
        self.begin(join)
        return result
