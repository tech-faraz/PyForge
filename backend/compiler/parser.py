"""Recursive-descent parser for an existing PyForge lexer token stream."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import NoReturn, TypeVar

from . import ast_nodes as ast
from .diagnostics import Diagnostic, PhaseResult, Span
from .lexer import Token, TokenKind, TokenStream

MAX_PARSE_NESTING = 40

_LITERAL_KINDS = (
    TokenKind.INTEGER, TokenKind.FLOAT, TokenKind.STRING, TokenKind.TRUE, TokenKind.FALSE,
)
_COMPARISONS = (
    TokenKind.EQ, TokenKind.NE, TokenKind.LT, TokenKind.LE, TokenKind.GT, TokenKind.GE,
)
Item = TypeVar("Item")


class _ParseError(Exception):
    def __init__(self, code: str, message: str, span: Span | None) -> None:
        super().__init__(message)
        self.diagnostic = Diagnostic("parser", "error", code, message, span)


def parse(tokens: TokenStream) -> PhaseResult[ast.Module]:
    """Return the AST or a syntax diagnostic, using the tokens emitted by lex."""
    if not tokens or tokens[-1].kind != TokenKind.EOF:
        span = Span(tokens[-1].span.end, tokens[-1].span.end) if tokens else None
        diagnostic = Diagnostic("parser", "error", "SYN_MISSING_EOF", "Expected an EOF token.", span)
        return PhaseResult(None, (diagnostic,))

    try:
        return PhaseResult(_Parser(tokens).module())
    except _ParseError as error:
        return PhaseResult(None, (error.diagnostic,))


def _cover(first: Token | ast.Node, last: Token | ast.Node) -> Span:
    return Span(first.span.start, last.span.end)


def _describe(token: Token) -> str:
    layout_names = {
        TokenKind.NEWLINE: "end of line",
        TokenKind.INDENT: "an indent",
        TokenKind.DEDENT: "a dedent",
        TokenKind.EOF: "end of input",
    }
    return layout_names.get(token.kind, repr(token.lexeme))


class _Parser:
    def __init__(self, tokens: TokenStream) -> None:
        self.tokens = tokens
        self.cursor = 0
        self.depth = 0

    @property
    def current(self) -> Token:
        return self.tokens[self.cursor]

    def match(self, *kinds: TokenKind) -> Token | None:
        token = self.current
        if token.kind in kinds:
            self.cursor += 1
            return token
        return None

    def expect(self, kind: TokenKind, expected: str) -> Token:
        token = self.match(kind)
        if token is None:
            self.error("SYN_EXPECTED_TOKEN", f"Expected {expected}, found {_describe(self.current)}.")
        return token

    def error(self, code: str, message: str) -> NoReturn:
        raise _ParseError(code, message, self.current.span)

    @contextmanager
    def nested(self) -> Iterator[None]:
        if self.depth >= MAX_PARSE_NESTING:
            self.error("SYN_NESTING_LIMIT", f"Syntax nesting exceeds {MAX_PARSE_NESTING} levels.")
        self.depth += 1
        try:
            yield
        finally:
            self.depth -= 1

    def module(self) -> ast.Module:
        first = self.current
        items: list[ast.FunctionDef | ast.Statement] = []
        while self.current.kind != TokenKind.EOF:
            definition = self.match(TokenKind.DEF)
            items.append(self.function(definition) if definition else self.statement())
        eof = self.expect(TokenKind.EOF, "end of input")
        if self.cursor != len(self.tokens):
            self.error("SYN_TRAILING_TOKENS", "Unexpected token after EOF.")
        return ast.Module(_cover(first, eof), tuple(items))

    def function(self, start: Token) -> ast.FunctionDef:
        name = self.expect(TokenKind.NAME, "a function name")
        self.expect(TokenKind.LPAREN, "'(' after the function name")
        parameters = self.comma_list(self.parameter, TokenKind.RPAREN)
        self.expect(TokenKind.RPAREN, "')' after the parameter list")
        self.expect(TokenKind.COLON, "':' after the function header")
        body = self.suite()
        return ast.FunctionDef(_cover(start, body), name.lexeme, name.span, parameters, body)

    def parameter(self) -> ast.Parameter:
        name = self.expect(TokenKind.NAME, "a parameter name")
        return ast.Parameter(name.span, name.lexeme)

    def comma_list(self, parse_item: Callable[[], Item], closing: TokenKind) -> tuple[Item, ...]:
        items: list[Item] = []
        while self.current.kind != closing:
            items.append(parse_item())
            if self.match(TokenKind.COMMA) is None:
                break
        return tuple(items)

    def suite(self) -> ast.Block:
        self.expect(TokenKind.NEWLINE, "a line break before the block")
        if self.match(TokenKind.INDENT) is None:
            self.error("SYN_EXPECTED_INDENT", "Expected an indented block.")
        with self.nested():
            if self.current.kind in (TokenKind.DEDENT, TokenKind.EOF):
                self.error("SYN_EXPECTED_STATEMENT", "Expected a statement inside the block.")
            statements = [self.statement()]
            while self.current.kind not in (TokenKind.DEDENT, TokenKind.EOF):
                statements.append(self.statement())
            self.expect(TokenKind.DEDENT, "the end of the indented block")
        return ast.Block(_cover(statements[0], statements[-1]), tuple(statements))

    def statement(self) -> ast.Statement:
        if start := self.match(TokenKind.IF):
            return self.if_statement(start)
        if start := self.match(TokenKind.WHILE):
            condition = self.expression()
            self.expect(TokenKind.COLON, "':' after the while condition")
            body = self.suite()
            return ast.While(_cover(start, body), condition, body)
        if start := self.match(TokenKind.FOR):
            name = self.expect(TokenKind.NAME, "a loop variable name")
            self.expect(TokenKind.IN, "'in' after the loop variable")
            iterable = self.expression()
            self.expect(TokenKind.COLON, "':' after the for header")
            body = self.suite()
            return ast.For(_cover(start, body), ast.NameTarget(name.span, name.lexeme), iterable, body)

        if self.current.kind == TokenKind.DEF:
            self.error("SYN_NESTED_FUNCTION", "Function definitions are allowed only at module level.")
        if self.current.kind == TokenKind.INDENT:
            self.error("SYN_UNEXPECTED_INDENT", "Unexpected indent. A block must follow a header.")
        if self.current.kind in (TokenKind.ELIF, TokenKind.ELSE):
            self.error(
                "SYN_UNEXPECTED_CLAUSE", f"Unexpected {self.current.lexeme!r} without a matching 'if'."
            )

        statement = self.simple_statement()
        self.expect(TokenKind.NEWLINE, "the end of the statement")
        return statement

    def if_statement(self, start: Token) -> ast.If:
        condition = self.expression()
        self.expect(TokenKind.COLON, "':' after the if condition")
        branches = [(condition, self.suite())]
        while self.match(TokenKind.ELIF):
            condition = self.expression()
            self.expect(TokenKind.COLON, "':' after the elif condition")
            branches.append((condition, self.suite()))
        else_block = None
        if self.match(TokenKind.ELSE):
            self.expect(TokenKind.COLON, "':' after 'else'")
            else_block = self.suite()
        return ast.If(_cover(start, else_block or branches[-1][1]), tuple(branches), else_block)

    def simple_statement(self) -> ast.Statement:
        if start := self.match(TokenKind.RETURN):
            if self.current.kind == TokenKind.NEWLINE:
                return ast.Return(start.span, None)
            value = self.expression()
            return ast.Return(_cover(start, value), value)

        first = self.current
        expression = self.expression()
        if self.match(TokenKind.ASSIGN):
            target = self.assignment_target(first, expression)
            value = self.expression()
            return ast.Assign(_cover(target, value), target, value)
        return ast.ExprStmt(expression.span, expression)

    def assignment_target(self, first: Token, expression: ast.Expression) -> ast.AssignmentTarget:
        # The AST discards grouping nodes. Check the initial token as well as the shape
        # to distinguish an allowed name or index from a grouped assignment target.
        if first.kind == TokenKind.NAME:
            if isinstance(expression, ast.Name):
                return ast.NameTarget(expression.span, expression.identifier)
            if isinstance(expression, ast.Index):
                root = expression.container
                while isinstance(root, ast.Index):
                    root = root.container
                if isinstance(root, ast.Name):
                    return ast.IndexTarget(expression.span, expression.container, expression.index)
        raise _ParseError(
            "SYN_INVALID_TARGET", "Assignment target must be a name with optional indexes.",
            expression.span,
        )

    def expression(self) -> ast.Expression:
        with self.nested():
            return self.disjunction()

    def disjunction(self) -> ast.Expression:
        return self.left_associative(self.conjunction, (TokenKind.OR,), ast.Logical)

    def conjunction(self) -> ast.Expression:
        return self.left_associative(self.negation, (TokenKind.AND,), ast.Logical)

    def negation(self) -> ast.Expression:
        return self.prefix(self.comparison, (TokenKind.NOT,))

    def comparison(self) -> ast.Expression:
        first = self.additive()
        operands = [first]
        operators = []
        while operator := self.match(*_COMPARISONS):
            operators.append(operator.lexeme)
            operands.append(self.additive())
        if not operators:
            return first
        return ast.CompareChain(_cover(first, operands[-1]), tuple(operands), tuple(operators))

    def additive(self) -> ast.Expression:
        return self.left_associative(
            self.multiplicative, (TokenKind.PLUS, TokenKind.MINUS), ast.Binary
        )

    def multiplicative(self) -> ast.Expression:
        return self.left_associative(
            self.unary, (TokenKind.STAR, TokenKind.SLASH, TokenKind.FLOOR_DIV, TokenKind.MOD),
            ast.Binary,
        )

    def left_associative(
        self,
        parse_operand: Callable[[], ast.Expression],
        operators: tuple[TokenKind, ...],
        node: type[ast.Binary] | type[ast.Logical],
    ) -> ast.Expression:
        left = parse_operand()
        while operator := self.match(*operators):
            right = parse_operand()
            left = node(_cover(left, right), left, operator.lexeme, right)
        return left

    def unary(self) -> ast.Expression:
        return self.prefix(self.postfix, (TokenKind.PLUS, TokenKind.MINUS))

    def prefix(
        self, parse_operand: Callable[[], ast.Expression], kinds: tuple[TokenKind, ...]
    ) -> ast.Expression:
        operators = []
        while operator := self.match(*kinds):
            operators.append(operator)
        operand = parse_operand()
        for operator in reversed(operators):
            operand = ast.Unary(_cover(operator, operand), operator.lexeme, operand)
        return operand

    def postfix(self) -> ast.Expression:
        expression = self.primary()
        while self.match(TokenKind.LBRACKET):
            index = self.expression()
            end = self.expect(TokenKind.RBRACKET, "']' after the index")
            expression = ast.Index(_cover(expression, end), expression, index)
        return expression

    def primary(self) -> ast.Expression:
        if name := self.match(TokenKind.NAME):
            callee_or_name = ast.Name(name.span, name.lexeme)
            if self.match(TokenKind.LPAREN):
                arguments = self.comma_list(self.expression, TokenKind.RPAREN)
                end = self.expect(TokenKind.RPAREN, "')' after the arguments")
                return ast.Call(_cover(name, end), callee_or_name, arguments)
            return callee_or_name
        if literal := self.match(*_LITERAL_KINDS):
            assert literal.value is not None  # Literal tokens always carry a lexer payload.
            return ast.Literal(literal.span, literal.value)
        if start := self.match(TokenKind.LBRACKET):
            elements = self.comma_list(self.expression, TokenKind.RBRACKET)
            end = self.expect(TokenKind.RBRACKET, "']' after the list elements")
            return ast.ListLiteral(_cover(start, end), elements)
        if start := self.match(TokenKind.LPAREN):
            expression = self.expression()
            end = self.expect(TokenKind.RPAREN, "')' after the expression")
            return replace(expression, span=_cover(start, end))

        self.error("SYN_EXPECTED_EXPRESSION", f"Expected an expression, found {_describe(self.current)}.")
