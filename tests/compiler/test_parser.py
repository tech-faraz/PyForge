from pathlib import Path

import pytest

from backend.compiler import ast_nodes as ast
from backend.compiler.diagnostics import Position, Span
from backend.compiler.lexer import lex
from backend.compiler.parser import MAX_PARSE_NESTING, parse


def token_stream(source):
    result = lex(source)
    assert result.artifact is not None, result.diagnostics
    return result.artifact


def syntax_tree(source):
    result = parse(token_stream(source))
    assert result.artifact is not None, result.diagnostics
    assert not result.diagnostics
    return result.artifact


def expression(source):
    statement, = syntax_tree(source).items
    assert isinstance(statement, ast.ExprStmt)
    return statement.expression


def span(start_line, start_column, end_line, end_column):
    return Span(Position(start_line, start_column), Position(end_line, end_column))


@pytest.mark.parametrize(("source", "eof"), [("", (1, 1)), ("# comment\r\n", (2, 1))])
def test_empty_module_has_eof_span(source, eof):
    tree = syntax_tree(source)
    assert tree.items == ()
    assert tree.span == span(*eof, *eof)


def test_arithmetic_precedence_and_left_associativity():
    root = expression("10 - 4 - 2 * 3 // +2 % 5 / 8")
    assert isinstance(root, ast.Binary) and root.operator == "-"
    assert root.left.operator == "-"
    assert (root.left.left.value, root.left.right.value) == (10, 4)
    division = root.right
    assert division.operator == "/" and division.right.value == 8
    remainder = division.left
    assert remainder.operator == "%" and remainder.right.value == 5
    floor = remainder.left
    assert floor.operator == "//"
    assert isinstance(floor.right, ast.Unary) and floor.right.operator == "+"
    assert floor.right.operand.value == 2
    assert floor.left.operator == "*"
    assert (floor.left.left.value, floor.left.right.value) == (2, 3)


def test_logical_precedence_and_comparison_chain():
    root = expression("not not a < f(1) <= 8 != 9 and b or c or d")
    assert isinstance(root, ast.Logical) and root.operator == "or"
    assert root.right.identifier == "d"
    first_or = root.left
    assert first_or.operator == "or" and first_or.right.identifier == "c"
    conjunction = first_or.left
    assert conjunction.operator == "and" and conjunction.right.identifier == "b"
    first_not = conjunction.left
    assert first_not.operator == first_not.operand.operator == "not"
    chain = first_not.operand.operand
    assert isinstance(chain, ast.CompareChain)
    assert chain.operators == ("<", "<=", "!=")
    first, middle, third, fourth = chain.operands
    assert first.identifier == "a" and middle.callee.identifier == "f"
    assert middle.arguments[0].value == 1
    assert (third.value, fourth.value) == (8, 9)


@pytest.mark.parametrize("operator", ["==", "!=", "<", "<=", ">", ">="])
def test_each_comparison_operator(operator):
    result = expression(f"a {operator} b")
    assert isinstance(result, ast.CompareChain)
    assert result.operators == (operator,)
    assert [item.identifier for item in result.operands] == ["a", "b"]


def test_parentheses_override_precedence_and_are_included_in_expression_span():
    root = expression("(2 + 3) * --4")
    assert root.operator == "*"
    assert root.left.operator == "+" and root.left.span == span(1, 1, 1, 8)
    assert root.left.left.span == span(1, 2, 1, 3)
    assert root.right.operator == root.right.operand.operator == "-"
    assert root.right.operand.operand.value == 4


def test_literals_have_decoded_values_and_unicode_spans():
    source = "[True, False, 007, .5e1, '😺']"
    root = expression(source)
    assert isinstance(root, ast.ListLiteral)
    assert [value.value for value in root.elements] == [True, False, 7, 5.0, "😺"]
    assert [type(value.value) for value in root.elements] == [bool, bool, int, float, str]
    start = source.index("'") + 1
    assert root.elements[-1].span == span(1, start, 1, start + 3)


def test_assignment_targets_and_postfix_indexing():
    first, second = syntax_tree("items = []\nitems[(0)][1] = f(items[2],)[0]").items
    assert isinstance(first, ast.Assign) and isinstance(first.target, ast.NameTarget)
    assert first.target.identifier == "items" and first.value.elements == ()
    assert isinstance(second.target, ast.IndexTarget)
    assert (second.target.container.index.value, second.target.index.value) == (0, 1)
    assert second.target.container.container.identifier == "items"
    assert second.target.span == span(2, 1, 2, 14)
    assert isinstance(second.value, ast.Index) and second.value.index.value == 0
    call = second.value.container
    assert isinstance(call, ast.Call) and call.callee.identifier == "f"
    assert isinstance(call.arguments[0], ast.Index)


def test_postfix_indexing_accepts_grouped_values_and_list_literals():
    root = expression("-(a + b)[0] + [1, [2,],][1][0]")
    assert root.left.operator == "-" and isinstance(root.left.operand, ast.Index)
    assert root.left.operand.container.operator == "+"
    assert root.right.index.value == 0 and root.right.container.index.value == 1
    assert root.right.container.container.elements[1].elements[0].value == 2


def test_while_and_for_suites_with_crlf():
    tree = syntax_tree("while go:\r\n    for item in range(3):\r\n        print(item)\r\nx = 0\r\n")
    loop, assignment = tree.items
    assert isinstance(loop, ast.While) and loop.condition.identifier == "go"
    nested, = loop.body.statements
    assert isinstance(nested, ast.For)
    assert nested.target.identifier == "item" and nested.target.span == span(2, 9, 2, 13)
    assert nested.iterable.callee.identifier == "range"
    stmt, = nested.body.statements
    assert stmt.expression.callee.identifier == "print"
    assert loop.span == span(1, 1, 3, 20)
    assert assignment.span == span(4, 1, 4, 6)
    assert tree.span == span(1, 1, 5, 1)


def test_nested_if_attaches_elif_and_else_at_their_own_indentation():
    outer, = syntax_tree(
        "if a:\n"
        "    if b:\n"
        "        f()\n"
        "    # inner branch\n"
        "    else:\n"
        "        g()\n"
        "elif c:\n"
        "    h()\n"
        "elif d:\n"
        "    j()\n"
        "else:\n"
        "    k()"
    ).items
    assert isinstance(outer, ast.If)
    assert [condition.identifier for condition, _ in outer.branches] == ["a", "c", "d"]
    inner, = outer.branches[0][1].statements
    assert isinstance(inner, ast.If) and len(inner.branches) == 1
    assert inner.else_block.statements[0].expression.callee.identifier == "g"
    assert outer.else_block.statements[0].expression.callee.identifier == "k"
    assert outer.span == span(1, 1, 12, 8)


def test_parameter_spans_trailing_comma_and_bare_return():
    with_parameter, without_parameters = syntax_tree(
        "def f(a, b,):\n    return a\n"
        "def g():\n    return"
    ).items
    assert isinstance(with_parameter, ast.FunctionDef)
    assert with_parameter.name_span == span(1, 5, 1, 6)
    assert [parameter.name for parameter in with_parameter.parameters] == ["a", "b"]
    assert with_parameter.parameters[1].span == span(1, 10, 1, 11)
    assert with_parameter.body.statements[0].value.identifier == "a"
    assert without_parameters.parameters == ()
    assert without_parameters.body.statements[0].value is None


def test_semantic_rules_are_left_for_the_next_phase():
    function, module_return, call, assignment = syntax_tree(
        "def f(x, x):\n    return missing\nreturn 1\nunknown()\nprint = 2"
    ).items
    assert [parameter.name for parameter in function.parameters] == ["x", "x"]
    assert function.body.statements[0].value.identifier == "missing"
    assert isinstance(module_return, ast.Return)
    assert call.expression.callee.identifier == "unknown"
    assert assignment.target.identifier == "print"


def test_readme_factorial_builds_expected_ast():
    readme = Path(__file__).resolve().parents[2] / "README.md"
    fence = "```"
    source = readme.read_text(encoding="utf-8").split(fence + "python\n", 1)[1].split(fence, 1)[0]
    factorial, numbers, printing_loop = syntax_tree(source).items
    assert isinstance(factorial, ast.FunctionDef) and factorial.name == "factorial"
    assert [parameter.name for parameter in factorial.parameters] == ["n"]
    base_case, recursive_return = factorial.body.statements
    assert isinstance(base_case, ast.If) and base_case.else_block is None
    (condition, body), = base_case.branches
    assert isinstance(condition, ast.CompareChain) and condition.operators == ("<=",)
    assert condition.operands[0].identifier == "n" and condition.operands[1].value == 1
    assert isinstance(body.statements[0], ast.Return) and body.statements[0].value.value == 1
    product = recursive_return.value
    assert product.operator == "*" and product.left.identifier == "n"
    recursive_call = product.right
    assert isinstance(recursive_call, ast.Call) and recursive_call.callee.identifier == "factorial"
    subtraction, = recursive_call.arguments
    assert (subtraction.left.identifier, subtraction.operator, subtraction.right.value) == ("n", "-", 1)
    assert recursive_call.span == span(4, 16, 4, 32)
    assert numbers.target.identifier == "numbers"
    assert [element.value for element in numbers.value.elements] == [3, 4, 5]
    assert isinstance(printing_loop, ast.For) and printing_loop.target.identifier == "num"
    assert printing_loop.iterable.identifier == "numbers"
    print_call = printing_loop.body.statements[0].expression
    assert print_call.callee.identifier == "print"
    assert print_call.arguments[0].callee.identifier == "factorial"
    assert print_call.arguments[0].arguments[0].identifier == "num"


@pytest.mark.parametrize(
    ("source", "code", "position", "message_part"),
    [
        ("x =", "SYN_EXPECTED_EXPRESSION", (1, 4), "expression"),
        ("x = 4 +", "SYN_EXPECTED_EXPRESSION", (1, 8), "end of line"),
        ("x = 1e", "SYN_EXPECTED_TOKEN", (1, 6), "'e'"),
        ("x = 1e+", "SYN_EXPECTED_TOKEN", (1, 6), "'e'"),
        ("x = .5E-", "SYN_EXPECTED_TOKEN", (1, 7), "'E'"),
        ("x = 2**3", "SYN_EXPECTED_EXPRESSION", (1, 7), "'*'"),
        ("x = a < not b", "SYN_EXPECTED_EXPRESSION", (1, 9), "'not'"),
        ("return 1 2", "SYN_EXPECTED_TOKEN", (1, 10), "end of the statement"),
        ("if True\n    f()", "SYN_EXPECTED_TOKEN", (1, 8), "after the if condition"),
        ("if True: f()", "SYN_EXPECTED_TOKEN", (1, 10), "line break"),
        ("if True:\n# comment\nf()", "SYN_EXPECTED_INDENT", (3, 1), "indented block"),
        ("if True:\n", "SYN_EXPECTED_INDENT", (2, 1), "indented block"),
        ("x = 0\n    y = 1", "SYN_UNEXPECTED_INDENT", (2, 5), "Unexpected indent"),
        ("else:\n    f()", "SYN_UNEXPECTED_CLAUSE", (1, 1), "'else'"),
        ("elif x:\n    f()", "SYN_UNEXPECTED_CLAUSE", (1, 1), "'elif'"),
        ("while x:\n    f()\nelse:\n    g()", "SYN_UNEXPECTED_CLAUSE", (3, 1), "'else'"),
        ("while x\n    f()", "SYN_EXPECTED_TOKEN", (1, 8), "while condition"),
        ("for x range(2):\n    f()", "SYN_EXPECTED_TOKEN", (1, 7), "'in'"),
        ("for x, y in items:\n    f()", "SYN_EXPECTED_TOKEN", (1, 6), "'in'"),
        ("if True:\n    def f():\n        return", "SYN_NESTED_FUNCTION", (2, 5), "module level"),
        ("def f(a=1):\n    return", "SYN_EXPECTED_TOKEN", (1, 8), "parameter list"),
        ("def f(a b):\n    return", "SYN_EXPECTED_TOKEN", (1, 9), "parameter list"),
        ("f(a=1)", "SYN_EXPECTED_TOKEN", (1, 4), "arguments"),
        ("f(1, 2", "SYN_EXPECTED_TOKEN", (1, 7), "arguments"),
        ("f(1 2)", "SYN_EXPECTED_TOKEN", (1, 5), "arguments"),
        ("f(,)", "SYN_EXPECTED_EXPRESSION", (1, 3), "','"),
        ("(f)(1)", "SYN_EXPECTED_TOKEN", (1, 4), "end of the statement"),
        ("f()()", "SYN_EXPECTED_TOKEN", (1, 4), "end of the statement"),
        ("[1 2]", "SYN_EXPECTED_TOKEN", (1, 4), "list elements"),
        ("[1,,]", "SYN_EXPECTED_EXPRESSION", (1, 4), "','"),
        ("x[]", "SYN_EXPECTED_EXPRESSION", (1, 3), "']'"),
        ("x[0:2]", "SYN_EXPECTED_TOKEN", (1, 4), "after the index"),
        ("f(\n1)", "SYN_EXPECTED_EXPRESSION", (1, 3), "end of line"),
        ("a = b = c", "SYN_EXPECTED_TOKEN", (1, 7), "end of the statement"),
        ("a += b", "SYN_EXPECTED_EXPRESSION", (1, 4), "'='"),
        ("(a) = 1", "SYN_INVALID_TARGET", (1, 1), "Assignment target"),
        ("(a)[0] = 1", "SYN_INVALID_TARGET", (1, 1), "Assignment target"),
        ("f()[0] = 1", "SYN_INVALID_TARGET", (1, 1), "Assignment target"),
        ("a + b = 1", "SYN_INVALID_TARGET", (1, 1), "Assignment target"),
        ("[1][0] = 1", "SYN_INVALID_TARGET", (1, 1), "Assignment target"),
    ],
)
def test_invalid_syntax_reports_positioned_diagnostics(source, code, position, message_part):
    result = parse(token_stream(source))
    assert result.artifact is None
    diagnostic, = result.diagnostics
    assert (diagnostic.phase, diagnostic.severity, diagnostic.code) == ("parser", "error", code)
    assert diagnostic.span.start == Position(*position)
    assert message_part in diagnostic.message


def test_invalid_target_diagnostic_covers_the_whole_target():
    diagnostic, = parse(token_stream("(x)[0] = 1")).diagnostics
    assert diagnostic.span == span(1, 1, 1, 7)


def test_parse_reports_missing_or_extra_eof():
    tokens = token_stream("x")
    assert parse(()).diagnostics[0].code == "SYN_MISSING_EOF"
    missing, = parse(tokens[:-1]).diagnostics
    assert missing.span == span(1, 2, 1, 2)
    assert parse(tokens + tokens).diagnostics[0].code == "SYN_TRAILING_TOKENS"


def test_nesting_budget_reports_error_before_host_recursion_limit():
    deepest = MAX_PARSE_NESTING - 1
    assert expression("(" * deepest + "x" + ")" * deepest).identifier == "x"
    nested = "(" * (deepest + 1) + "x" + ")" * (deepest + 1)
    diagnostic, = parse(token_stream(nested)).diagnostics
    assert diagnostic.code == "SYN_NESTING_LIMIT"
    assert diagnostic.span == span(1, deepest + 2, 1, deepest + 3)


def test_indented_suites_share_the_nesting_budget():
    lines = ["    " * level + "if True:" for level in range(MAX_PARSE_NESTING)]
    lines.append("    " * MAX_PARSE_NESTING + "x")
    diagnostic, = parse(token_stream("\n".join(lines))).diagnostics
    assert diagnostic.code == "SYN_NESTING_LIMIT"
    assert diagnostic.span.start == Position(MAX_PARSE_NESTING + 1, 4 * MAX_PARSE_NESTING + 1)


def test_long_flat_operators_do_not_consume_recursive_nesting():
    root = expression("-" * 1200 + "1" + "+1" * 1200)
    for _ in range(1200):
        assert root.operator == "+"
        root = root.left
    for _ in range(1200):
        assert root.operator == "-"
        root = root.operand
    assert root.value == 1
