from dataclasses import asdict

import pytest

from backend.compiler.diagnostics import Position, Span
from backend.compiler.lexer import (
    MAX_INTEGER_DIGITS,
    MAX_SOURCE_LENGTH,
    MAX_TOKENS,
    TokenKind,
    lex,
)


def scan(source):
    result = lex(source)
    assert not result.diagnostics
    assert result.artifact is not None
    return result.artifact


@pytest.mark.parametrize(
    ("word", "kind", "value"),
    [
        ("def", "DEF", None), ("return", "RETURN", None), ("if", "IF", None),
        ("elif", "ELIF", None), ("else", "ELSE", None), ("while", "WHILE", None),
        ("for", "FOR", None), ("in", "IN", None), ("and", "AND", None),
        ("or", "OR", None), ("not", "NOT", None), ("True", "TRUE", True),
        ("False", "FALSE", False),
    ],
)
def test_keywords_and_boolean_payloads(word, kind, value):
    token = scan(word)[0]
    assert (token.kind, token.lexeme, token.value) == (kind, word, value)


def test_identifiers_use_whole_words_and_keep_builtin_names():
    words = "if_else Trueish breakable NoneType _x2 X2 print range len match case type".split()
    tokens = scan(" ".join(words))[:-2]
    assert [token.lexeme for token in tokens] == words
    assert all(token.kind == TokenKind.NAME and token.value is None for token in tokens)


@pytest.mark.parametrize(
    "word",
    (
        "as assert async await break class continue del except finally from global "
        "import is lambda None nonlocal pass raise try with yield"
    ).split(),
)
def test_unsupported_reserved_words_have_positioned_errors(word):
    result = lex(f"  # comment\n{word}")
    assert result.artifact is None
    diagnostic, = result.diagnostics
    assert (diagnostic.phase, diagnostic.severity, diagnostic.code) == (
        "lexer", "error", "LEX_RESERVED_WORD",
    )
    assert word in diagnostic.message
    assert diagnostic.span == Span(Position(2, 1), Position(2, len(word) + 1))


def test_operators_and_punctuation_prefer_longest_valid_tokens():
    tokens = scan("+-*/ //% = == != < <= > >= ()[]:,")[:-2]
    assert [(token.lexeme, token.kind) for token in tokens] == [
        ("+", "PLUS"), ("-", "MINUS"), ("*", "STAR"), ("/", "SLASH"),
        ("//", "FLOOR_DIV"), ("%", "MOD"), ("=", "ASSIGN"), ("==", "EQ"),
        ("!=", "NE"), ("<", "LT"), ("<=", "LE"), (">", "GT"), (">=", "GE"),
        ("(", "LPAREN"), (")", "RPAREN"), ("[", "LBRACKET"), ("]", "RBRACKET"),
        (":", "COLON"), (",", "COMMA"),
    ]


@pytest.mark.parametrize(
    ("source", "kind", "value"),
    [
        ("0", "INTEGER", 0),
        ("000", "INTEGER", 0),
        ("0038", "INTEGER", 38),
        ("42", "INTEGER", 42),
        ("3.25", "FLOAT", 3.25),
        ("1.", "FLOAT", 1.0),
        (".5", "FLOAT", 0.5),
        (".125e+2", "FLOAT", 12.5),
        ("10.e-1", "FLOAT", 1.0),
        ("1e2", "FLOAT", 100.0),
        ("2E-2", "FLOAT", 0.02),
        ("1e-400", "FLOAT", 0.0),
    ],
)
def test_number_forms(source, kind, value):
    token = scan(source)[0]
    assert (token.kind, token.lexeme, token.value) == (kind, source, value)
    assert type(token.value) is type(value)


def test_signs_are_separate_except_in_exponents():
    assert [token.lexeme for token in scan("-12 +.5 -2e-3")[:-2]] == [
        "-", "12", "+", ".5", "-", "2e-3",
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("1e", [("INTEGER", "1"), ("NAME", "e")]),
        ("1e+", [("INTEGER", "1"), ("NAME", "e"), ("PLUS", "+")]),
        (".5E-", [("FLOAT", ".5"), ("NAME", "E"), ("MINUS", "-")]),
    ],
)
def test_incomplete_exponents_scan_as_longest_valid_tokens(source, expected):
    tokens = scan(source)
    assert [(token.kind, token.lexeme) for token in tokens[:-2]] == expected


@pytest.mark.parametrize(
    ("source", "value"),
    [
        ("''", ""),
        ('""', ""),
        ("'a#b'", "a#b"),
        ('"a\'b"', "a'b"),
        (r'''"\\\'\"\n\r\t"''', "\\'\"\n\r\t"),
        ("'café 😺'", "café 😺"),
    ],
)
def test_strings_keep_source_spelling_and_decode_values(source, value):
    token = scan(f"{source} # ignored")[0]
    assert (token.kind, token.lexeme, token.value) == ("STRING", source, value)


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_physical_newline_lexeme_and_half_open_span(ending):
    source = f"x = 1 # note{ending}y"
    tokens = scan(source)
    first_newline, name, synthetic_newline, eof = tokens[-4:]
    assert (first_newline.kind, first_newline.lexeme, first_newline.span) == (
        "NEWLINE", ending, Span(Position(1, 13), Position(2, 1)),
    )
    assert name.span == Span(Position(2, 1), Position(2, 2))
    assert synthetic_newline.kind == "NEWLINE"
    assert synthetic_newline.lexeme == ""
    assert synthetic_newline.span == eof.span == Span(Position(2, 2), Position(2, 2))


def test_columns_count_code_points():
    string, plus, integer, *_ = scan("'😺' + 1")
    assert string.span == Span(Position(1, 1), Position(1, 4))
    assert plus.span == Span(Position(1, 5), Position(1, 6))
    assert integer.span == Span(Position(1, 7), Position(1, 8))


def test_nested_indents_dedents_and_blank_lines():
    tokens = scan("if True:\n    if False:\n # comment\n \n        x\n  # next\nz\n")
    assert [token.kind for token in tokens] == [
        "IF", "TRUE", "COLON", "NEWLINE", "INDENT",
        "IF", "FALSE", "COLON", "NEWLINE", "INDENT", "NAME", "NEWLINE",
        "DEDENT", "DEDENT", "NAME", "NEWLINE", "EOF",
    ]
    layout = [token for token in tokens if token.kind in ("INDENT", "DEDENT")]
    assert all(token.lexeme == "" and token.span.start == token.span.end for token in layout)
    assert [token.span.start for token in layout] == [
        Position(2, 5), Position(5, 9), Position(7, 1), Position(7, 1),
    ]


def test_partial_dedent_keeps_the_outer_level():
    tokens = scan("if True:\n    if True:\n        x\n    y\n    z")
    layout = [token for token in tokens if token.kind in ("INDENT", "DEDENT")]
    assert [(token.kind, token.span.start) for token in layout] == [
        ("INDENT", Position(2, 5)), ("INDENT", Position(3, 9)),
        ("DEDENT", Position(4, 5)), ("DEDENT", Position(5, 6)),
    ]


@pytest.mark.parametrize(
    ("tail", "end"),
    [("", Position(3, 10)), ("\n", Position(4, 1)), ("\r\n   # tail", Position(4, 10))],
)
def test_flushes_all_open_levels_at_actual_eof(tail, end):
    tokens = scan("if True:\n    if True:\n        x" + tail)
    assert [token.kind for token in tokens[-3:]] == ["DEDENT", "DEDENT", "EOF"]
    assert all(token.lexeme == "" and token.span == Span(end, end) for token in tokens[-3:])


@pytest.mark.parametrize(
    ("source", "position"),
    [("", Position(1, 1)), ("   ", Position(1, 4)), ("# text\r\n \r  ", Position(3, 3))],
)
def test_empty_or_comment_only_source_emits_only_eof(source, position):
    eof, = scan(source)
    assert (eof.kind, eof.lexeme, eof.span) == ("EOF", "", Span(position, position))


def test_parentheses_do_not_suppress_physical_newlines():
    tokens = scan("print(\n1)\n")
    assert [token.kind for token in tokens] == [
        "NAME", "LPAREN", "NEWLINE", "INTEGER", "RPAREN", "NEWLINE", "EOF",
    ]


@pytest.mark.parametrize(
    ("source", "code", "span"),
    [
        ("\tx", "LEX_TAB", Span(Position(1, 1), Position(1, 2))),
        (" \t", "LEX_TAB", Span(Position(1, 2), Position(1, 3))),
        ("x\t=1", "LEX_TAB", Span(Position(1, 2), Position(1, 3))),
        ("# comment\t", "LEX_TAB", Span(Position(1, 10), Position(1, 11))),
        ("'😺\t'", "LEX_TAB", Span(Position(1, 3), Position(1, 4))),
        ("if 1:\n  x", "LEX_INDENT_WIDTH", Span(Position(2, 1), Position(2, 3))),
        ("if 1:\n        x", "LEX_INDENT_WIDTH", Span(Position(2, 1), Position(2, 9))),
        (
            "if 1:\n    x\n  y", "LEX_INVALID_DEDENT", Span(Position(3, 1), Position(3, 3)),
        ),
        ("x = @", "LEX_UNEXPECTED_CHARACTER", Span(Position(1, 5), Position(1, 6))),
        ("é = 1", "LEX_UNEXPECTED_CHARACTER", Span(Position(1, 1), Position(1, 2))),
        ("x = ٢", "LEX_UNEXPECTED_CHARACTER", Span(Position(1, 5), Position(1, 6))),
        ("!", "LEX_UNEXPECTED_CHARACTER", Span(Position(1, 1), Position(1, 2))),
        ("x; y", "LEX_UNEXPECTED_CHARACTER", Span(Position(1, 2), Position(1, 3))),
        (r"x = '\q'", "LEX_INVALID_ESCAPE", Span(Position(1, 6), Position(1, 8))),
        ("'abc\r\n'", "LEX_UNTERMINATED_STRING", Span(Position(1, 1), Position(1, 5))),
        ("'abc\\", "LEX_UNTERMINATED_STRING", Span(Position(1, 1), Position(1, 6))),
        ("x = 1e309", "LEX_NONFINITE_FLOAT", Span(Position(1, 5), Position(1, 10))),
    ],
)
def test_lexical_errors_report_exact_spans_without_partial_artifacts(source, code, span):
    result = lex(source)
    assert result.artifact is None
    diagnostic, = result.diagnostics
    assert (diagnostic.phase, diagnostic.severity, diagnostic.code, diagnostic.span) == (
        "lexer", "error", code, span,
    )
    assert diagnostic.message


def test_diagnostic_has_the_documented_fields():
    diagnostic, = lex("@").diagnostics
    assert asdict(diagnostic) == {
        "phase": "lexer",
        "severity": "error",
        "code": "LEX_UNEXPECTED_CHARACTER",
        "message": "Unexpected character '@'.",
        "span": {"start": {"line": 1, "column": 1}, "end": {"line": 1, "column": 2}},
        "related": (),
    }


def test_integer_limit_counts_significant_digits_only():
    digits = "9" * MAX_INTEGER_DIGITS
    assert scan("0" * 5000 + digits)[0].value == int(digits)
    result = lex(digits + "9")
    assert result.artifact is None
    diagnostic, = result.diagnostics
    assert diagnostic.code == "LEX_INTEGER_LIMIT"
    assert diagnostic.span == Span(Position(1, 1), Position(1, MAX_INTEGER_DIGITS + 2))


def test_source_length_limit():
    assert len(scan(" " * MAX_SOURCE_LENGTH)) == 1
    result = lex(" " * (MAX_SOURCE_LENGTH + 1))
    assert result.artifact is None
    diagnostic, = result.diagnostics
    assert diagnostic.code == "LEX_SOURCE_LIMIT"
    assert diagnostic.span is None


def test_token_limit_counts_layout_and_eof():
    assert len(scan("+" * (MAX_TOKENS - 2))) == MAX_TOKENS
    result = lex("+" * (MAX_TOKENS - 1))
    assert result.artifact is None
    diagnostic, = result.diagnostics
    assert diagnostic.code == "LEX_TOKEN_LIMIT"
    assert diagnostic.span == Span(Position(1, MAX_TOKENS), Position(1, MAX_TOKENS))


def test_factorial_example_scans_with_three_indented_blocks():
    source = (
        "def factorial(n):\n"
        "    if n <= 1:\n"
        "        return 1\n"
        "    return n * factorial(n - 1)\n"
        "\n"
        "numbers = [3, 4, 5]\n"
        "\n"
        "for num in numbers:\n"
        "    print(factorial(num))\n"
    )
    tokens = scan(source)
    assert [(token.kind, token.span.start) for token in tokens if token.kind == "INDENT"] == [
        ("INDENT", Position(2, 5)), ("INDENT", Position(3, 9)), ("INDENT", Position(9, 5)),
    ]
    assert [token.span.start for token in tokens if token.kind == "DEDENT"] == [
        Position(4, 5), Position(6, 1), Position(10, 1),
    ]
    assert tokens[-1].kind == "EOF"
