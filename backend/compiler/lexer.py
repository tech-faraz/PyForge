"""Scan PyForge source into positioned tokens using the Stage 1 grammar."""

import math
import re
from dataclasses import dataclass
from enum import StrEnum

from .diagnostics import Diagnostic, PhaseResult, Position, Span

MAX_SOURCE_LENGTH = 256_000
MAX_TOKENS = 50_000
MAX_INTEGER_DIGITS = 512
INDENT_WIDTH = 4


class TokenKind(StrEnum):
    NAME = "NAME"
    INTEGER = "INTEGER"
    FLOAT = "FLOAT"
    STRING = "STRING"
    TRUE = "TRUE"
    FALSE = "FALSE"

    DEF = "DEF"
    RETURN = "RETURN"
    IF = "IF"
    ELIF = "ELIF"
    ELSE = "ELSE"
    WHILE = "WHILE"
    FOR = "FOR"
    IN = "IN"
    AND = "AND"
    OR = "OR"
    NOT = "NOT"

    PLUS = "PLUS"
    MINUS = "MINUS"
    STAR = "STAR"
    SLASH = "SLASH"
    FLOOR_DIV = "FLOOR_DIV"
    MOD = "MOD"
    ASSIGN = "ASSIGN"
    EQ = "EQ"
    NE = "NE"
    LT = "LT"
    LE = "LE"
    GT = "GT"
    GE = "GE"
    LPAREN = "LPAREN"
    RPAREN = "RPAREN"
    LBRACKET = "LBRACKET"
    RBRACKET = "RBRACKET"
    COLON = "COLON"
    COMMA = "COMMA"

    NEWLINE = "NEWLINE"
    INDENT = "INDENT"
    DEDENT = "DEDENT"
    EOF = "EOF"


@dataclass(frozen=True, slots=True)
class Token:
    kind: TokenKind
    lexeme: str
    span: Span
    value: int | float | str | bool | None = None


TokenStream = tuple[Token, ...]

_KEYWORDS = {
    "def": TokenKind.DEF,
    "return": TokenKind.RETURN,
    "if": TokenKind.IF,
    "elif": TokenKind.ELIF,
    "else": TokenKind.ELSE,
    "while": TokenKind.WHILE,
    "for": TokenKind.FOR,
    "in": TokenKind.IN,
    "and": TokenKind.AND,
    "or": TokenKind.OR,
    "not": TokenKind.NOT,
    "True": TokenKind.TRUE,
    "False": TokenKind.FALSE,
}
_BOOLEAN_VALUES = {"True": True, "False": False}
_RESERVED = frozenset(
    "as assert async await break class continue del except finally from "
    "global import is lambda None nonlocal pass raise try with yield".split()
)
_SYMBOLS = {
    "+": TokenKind.PLUS,
    "-": TokenKind.MINUS,
    "*": TokenKind.STAR,
    "/": TokenKind.SLASH,
    "//": TokenKind.FLOOR_DIV,
    "%": TokenKind.MOD,
    "=": TokenKind.ASSIGN,
    "==": TokenKind.EQ,
    "!=": TokenKind.NE,
    "<": TokenKind.LT,
    "<=": TokenKind.LE,
    ">": TokenKind.GT,
    ">=": TokenKind.GE,
    "(": TokenKind.LPAREN,
    ")": TokenKind.RPAREN,
    "[": TokenKind.LBRACKET,
    "]": TokenKind.RBRACKET,
    ":": TokenKind.COLON,
    ",": TokenKind.COMMA,
}
_ESCAPES = {"\\": "\\", "'": "'", '"': '"', "n": "\n", "r": "\r", "t": "\t"}

_LINE_BREAK = re.compile(r"\r\n|\r|\n")
_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_EXPONENT = r"[eE][+-]?[0-9]+"
_NUMBER = re.compile(
    rf"(?P<float>(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:{_EXPONENT})?|[0-9]+{_EXPONENT})"
    r"|[0-9]+"
)


class _LexError(Exception):
    def __init__(self, code: str, message: str, span: Span | None) -> None:
        super().__init__(message)
        self.diagnostic = Diagnostic("lexer", "error", code, message, span)


def lex(source: str) -> PhaseResult[TokenStream]:
    """Return a complete token stream or the diagnostic for a lexical error."""
    if len(source) > MAX_SOURCE_LENGTH:
        message = f"Source exceeds the limit of {MAX_SOURCE_LENGTH:,} code points."
        return PhaseResult(None, (Diagnostic("lexer", "error", "LEX_SOURCE_LIMIT", message, None),))

    try:
        return PhaseResult(_Lexer().scan(source))
    except _LexError as error:
        return PhaseResult(None, (error.diagnostic,))


def _line_span(line: int, start: int, end: int) -> Span:
    return Span(Position(line, start + 1), Position(line, end + 1))


class _Lexer:
    def __init__(self) -> None:
        self.tokens: list[Token] = []
        self.indents = [0]

    def scan(self, source: str) -> TokenStream:
        line_number = 1
        line_start = 0
        for line_break in _LINE_BREAK.finditer(source):
            self.scan_line(source[line_start:line_break.start()], line_number, line_break[0])
            line_number += 1
            line_start = line_break.end()

        final_line = source[line_start:]
        self.scan_line(final_line, line_number, "")
        eof = _line_span(line_number, len(final_line), len(final_line))
        for _ in self.indents[1:]:
            self.emit(Token(TokenKind.DEDENT, "", eof))
        self.emit(Token(TokenKind.EOF, "", eof))
        return tuple(self.tokens)

    def emit(self, token: Token) -> None:
        if len(self.tokens) >= MAX_TOKENS:
            raise _LexError(
                "LEX_TOKEN_LIMIT", f"Source exceeds the limit of {MAX_TOKENS:,} tokens.", token.span
            )
        self.tokens.append(token)

    def scan_line(self, line: str, line_number: int, ending: str) -> None:
        tab = line.find("\t")
        if tab != -1:
            raise _LexError(
                "LEX_TAB", "Literal tabs are forbidden. Inside strings, use the \\t escape.",
                _line_span(line_number, tab, tab + 1),
            )

        code = line.lstrip(" ")
        if not code or code.startswith("#"):
            return

        start = len(line) - len(code)
        self.scan_indent(start, line_number)
        while start < len(line):
            if line[start] == "#":
                break
            if line[start] == " ":
                start += 1
                continue
            token = self.scan_token(line, line_number, start)
            self.emit(token)
            start += len(token.lexeme)

        newline_start = Position(line_number, len(line) + 1)
        newline_end = Position(line_number + 1, 1) if ending else newline_start
        self.emit(Token(TokenKind.NEWLINE, ending, Span(newline_start, newline_end)))

    def scan_indent(self, width: int, line_number: int) -> None:
        anchor = _line_span(line_number, width, width)
        previous = self.indents[-1]
        if width > previous:
            if width != previous + INDENT_WIDTH:
                raise _LexError(
                    "LEX_INDENT_WIDTH", "Indent one level using exactly four additional spaces.",
                    _line_span(line_number, 0, width),
                )
            self.indents.append(width)
            self.emit(Token(TokenKind.INDENT, "", anchor))
        elif width < previous:
            if width not in self.indents:
                raise _LexError(
                    "LEX_INVALID_DEDENT", "Dedent to a previous indentation level.",
                    _line_span(line_number, 0, width),
                )
            while self.indents[-1] > width:
                self.indents.pop()
                self.emit(Token(TokenKind.DEDENT, "", anchor))

    def scan_token(self, line: str, line_number: int, start: int) -> Token:
        character = line[start]
        if character in ("'", '"'):
            return self.scan_string(line, line_number, start)

        name = _NAME.match(line, start)
        if name:
            lexeme = name[0]
            span = _line_span(line_number, start, name.end())
            if lexeme in _RESERVED:
                raise _LexError(
                    "LEX_RESERVED_WORD", f"{lexeme!r} is reserved and unsupported in PyForge.", span
                )
            return Token(
                _KEYWORDS.get(lexeme, TokenKind.NAME), lexeme, span, _BOOLEAN_VALUES.get(lexeme)
            )

        number = _NUMBER.match(line, start)
        if number:
            return self.scan_number(number, line_number)

        for width in (2, 1):
            lexeme = line[start:start + width]
            if len(lexeme) == width and lexeme in _SYMBOLS:
                return Token(_SYMBOLS[lexeme], lexeme, _line_span(line_number, start, start + width))
        raise _LexError(
            "LEX_UNEXPECTED_CHARACTER", f"Unexpected character {character!r}.",
            _line_span(line_number, start, start + 1),
        )

    def scan_number(self, number: re.Match[str], line_number: int) -> Token:
        lexeme = number[0]
        span = _line_span(line_number, number.start(), number.end())
        if number["float"] is not None:
            value = float(lexeme)
            if not math.isfinite(value):
                raise _LexError("LEX_NONFINITE_FLOAT", "Float literal must be finite.", span)
            return Token(TokenKind.FLOAT, lexeme, span, value)

        digits = lexeme.lstrip("0")
        if len(digits) > MAX_INTEGER_DIGITS:
            raise _LexError(
                "LEX_INTEGER_LIMIT",
                f"Integer literal exceeds {MAX_INTEGER_DIGITS} significant decimal digits.",
                span,
            )
        return Token(TokenKind.INTEGER, lexeme, span, int(digits or "0", 10))

    def scan_string(self, line: str, line_number: int, start: int) -> Token:
        quote = line[start]
        parts: list[str] = []
        cursor = start + 1
        while cursor < len(line):
            character = line[cursor]
            if character == quote:
                end = cursor + 1
                return Token(
                    TokenKind.STRING, line[start:end], _line_span(line_number, start, end),
                    "".join(parts),
                )
            if character == "\\":
                escape_start = cursor
                cursor += 1
                if cursor == len(line):
                    break
                escape = line[cursor]
                if escape not in _ESCAPES:
                    sequence = line[escape_start:cursor + 1]
                    raise _LexError(
                        "LEX_INVALID_ESCAPE", f"Unsupported string escape {sequence!r}.",
                        _line_span(line_number, escape_start, cursor + 1),
                    )
                character = _ESCAPES[escape]
            parts.append(character)
            cursor += 1
        raise _LexError(
            "LEX_UNTERMINATED_STRING", "String must close on the same line it starts.",
            _line_span(line_number, start, len(line)),
        )
