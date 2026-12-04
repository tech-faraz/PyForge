from dataclasses import replace
from pathlib import Path

import pytest

from backend.compiler.code_generator import generate_bytecode
from backend.compiler.diagnostics import Position, Span
from backend.compiler.ir_generator import generate_ir
from backend.compiler.lexer import lex
from backend.compiler.optimizer import optimize
from backend.compiler.parser import parse
from backend.compiler.semantic import analyze
from backend.vm.virtual_machine import ExecutionLimits, execute

ROOT = Path(__file__).resolve().parents[2]


def artifact(result):
    assert not result.diagnostics, result.diagnostics
    assert result.artifact is not None
    return result.artifact


def bytecode_pair(source):
    module = artifact(parse(artifact(lex(source))))
    original = artifact(generate_ir(module, artifact(analyze(module))))
    optimized = artifact(optimize(original))
    return artifact(generate_bytecode(original)), artifact(generate_bytecode(optimized))


def across_modes(programs, limits=None):
    original, optimized = (execute(program, limits) for program in programs)
    assert original == optimized
    return original


def documented_example(path, fence):
    text = (ROOT / path).read_text(encoding="utf-8")
    return text.split(fence + "python\n", 1)[1].split(fence, 1)[0]


@pytest.mark.parametrize(
    ("source", "output"),
    [
        (documented_example("README.md", chr(96) * 3), "6\n24\n120\n"),
        (
            documented_example("docs/language-specification.md", "~~~"),
            "None [None] True fallback\n",
        ),
    ],
)
def test_documented_acceptance_programs_in_both_modes(source, output):
    result = across_modes(bytecode_pair(source))
    assert result.status == "completed" and result.stdout == output
    assert result.diagnostics == () and result.return_value is None


@pytest.mark.parametrize(
    ("source", "output"),
    [
        ("", ""),
        (
            "print(2 + 3, 7 - 2, 6 * 2, 7 / 2, -7 // 2, 7 % -2, -0.0, +True, False + True)",
            "5 5 12 3.5 -4 -1 -0.0 1 1\n",
        ),
        (
            "print(1 == True, 1 != '1', 'a' < 'b', 'b' <= 'b', 3 > 2, 3 >= 3, [1] != 1)",
            "True True True True True True True\n",
        ),
        (
            "print('' or 'fallback', 'next' and 4, not [], not '', not 9, not range(0), not range(1))",
            "fallback 4 True True False True False\n",
        ),
        (
            "x = 0\nfor a in range(3):\n    b = 0\n    while b < 2:\n        x = x + a + b\n        b = b + 1\nprint(x)",
            "9\n",
        ),
        (
            "def f(x):\n    if x < 0:\n        return 'low'\n    elif x == 0:\n        return 'zero'\n    else:\n        return 'high'\nprint(f(-1), f(0), f(1))",
            "low zero high\n",
        ),
        (
            "def f(n):\n    if n <= 0:\n        return 0\n    return f(n - 1) + 1\nprint(f(100))",
            "100\n",
        ),
        (
            "x = 40\ndef f(x, y):\n    x = x - y\n    return x\nprint(f(9, 2), x)",
            "7 40\n",
        ),
        (
            "def a():\n    return\ndef b():\n    print('inside')\nprint(a(), b(), print())",
            "inside\n\nNone None None\n",
        ),
        (
            "x = 5\nfor x in range(0):\n    print(0)\nprint(x)\nch = ''\nfor ch in 'x😺':\n    print(ch)\nprint(ch)",
            "5\nx\n😺\n😺\n",
        ),
        (
            "print(range(5), len(range(7, 1, -2)), range(7, 1, -2)[2], len('x😺'), 'x😺'[1])",
            "range(0, 5, 1) 3 3 2 😺\n",
        ),
        (
            "print(range(0) == range(5, 5, 2), range(1, 2, 2) == range(1, 2), range(3) != range(4))",
            "True True True\n",
        ),
        (
            "print(len(range(100000000000000000000)), range(100000000000000000000)[99999999999999999999])",
            "100000000000000000000 99999999999999999999\n",
        ),
        (
            "xs = [0, 1, 2]\nalias = xs\nfor n in xs:\n    print(n)\n    if n == 0:\n        alias[1] = 9\nprint(xs)",
            "0\n9\n2\n[0, 9, 2]\n",
        ),
        (
            "items = [[1]]\ndef mutate(p):\n    p[0][0] = 8\ncopy = items + []\nmutate(copy)\ncopy[0] = [9]\nprint(items, copy)",
            "[[8]] [[9]]\n",
        ),
        (
            "xs = [2]\ndef f():\n    xs[0] = 9\n    return 1\nprint(xs[0] + f(), xs)",
            "3 [9]\n",
        ),
        (
            "def show(x):\n    print(x)\n    return x\nprint(show(1) < show(2) < show(3))\nprint(show(3) < show(2) < show(1))",
            "1\n2\n3\nTrue\n3\n2\nFalse\n",
        ),
        (
            "def set_value():\n    print('value')\n    return 9\ndef index(x):\n    print(x)\n    return 0\nxs = [[0]]\nxs[index('outer')][index('inner')] = set_value()\nprint(xs)",
            "value\nouter\ninner\n[[9]]\n",
        ),
        (
            "print(False and (1 / 0), True or [0][7], 4 < 1 < 1 / 0)\nif False:\n    range(1, 4, 0)\nprint(8)",
            "False True False\n8\n",
        ),
        (
            "a = [0, 1]\nb = [0, 1]\nc = [0, 2]\na[0] = a\nb[0] = b\nc[0] = c\nprint(a, a == b, a == c, a != c)",
            "[[...], 1] True False True\n",
        ),
        (
            r"""print(["a'b", "slash\\", "line\n", "tab\t", "carriage\r", 'quote"'])""",
            "['a\\'b', 'slash\\\\', 'line\\n', 'tab\\t', 'carriage\\r', 'quote\"']\n",
        ),
        (
            "x = 'module'\ndef f():\n    local = 'function'\n    print(x, local)\nf()\nprint(x)",
            "module function\nmodule\n",
        ),
        (
            "def left():\n    return right(4)\ndef right(x):\n    return x + 1\nprint(left())",
            "5\n",
        ),
    ],
)
def test_language_behavior_is_identical_in_both_modes(source, output):
    result = across_modes(bytecode_pair(source))
    assert result.status == "completed"
    assert result.stdout == output
    assert result.return_value is None


@pytest.mark.parametrize(
    ("source", "code", "line", "col"),
    [
        ("print(2 + 3)\nprint(8 / 0)", "RUN_DIVISION_BY_ZERO", 2, 7),
        ("print(8 // 0)", "RUN_DIVISION_BY_ZERO", 1, 7),
        ("print(8 % -0.0)", "RUN_DIVISION_BY_ZERO", 1, 7),
        ("print(1e308 * 1e308)", "RUN_NONFINITE_FLOAT", 1, 7),
        ("print([1][2])", "RUN_INDEX_BOUNDS", 1, 7),
        ("print('a'[-1])", "RUN_INDEX_BOUNDS", 1, 7),
        ("print(range(2)[3])", "RUN_INDEX_BOUNDS", 1, 7),
        ("x = []\nx[0] = 2", "RUN_INDEX_BOUNDS", 2, 1),
        ("x = [0]\ndef f(i):\n    x[i] = 1\nf(True)", "RUN_INDEX_TYPE", 3, 5),
        ("def f(v):\n    v[0] = 1\nf('a')", "RUN_INDEX_ASSIGNMENT", 2, 5),
        ("def f(v):\n    return v[0]\nf(1)", "RUN_NOT_INDEXABLE", 2, 12),
        ("def f(v):\n    for item in v:\n        print(item)\nf(5)", "RUN_NOT_ITERABLE", 2, 17),
        ("def f(x):\n    return x + 1\nf([])", "RUN_OPERAND_TYPE", 2, 12),
        ("def f(x):\n    return x < 1\nf([])", "RUN_OPERAND_TYPE", 2, 12),
        ("def f(x):\n    return +x\nf([])", "RUN_OPERAND_TYPE", 2, 12),
        ("def f(x):\n    return len(x)\nf(1)", "RUN_ARGUMENT_TYPE", 2, 12),
        ("def f(x):\n    return range(x)\nf(True)", "RUN_ARGUMENT_TYPE", 2, 12),
        ("range(1, 4, 0)", "RUN_RANGE_STEP", 1, 1),
        ("f()\nx = 1\ndef f():\n    print(x)", "RUN_UNINITIALIZED_GLOBAL", 4, 11),
    ],
)
def test_runtime_errors_retain_the_same_position_and_result_in_both_modes(source, code, line, col):
    result = across_modes(bytecode_pair(source))
    assert result.status == "failed"
    error, = result.diagnostics
    assert (error.phase, error.severity, error.code) == ("runtime", "error", code)
    assert error.span.start == Position(line, col)


def test_runtime_error_preserves_prior_lines_and_whole_expression_span():
    result = across_modes(bytecode_pair("print(3+4)\nprint(8 / 0)\nprint(5)"))
    assert result.stdout == "7\n"
    assert result.diagnostics[0].span == Span(Position(2, 7), Position(2, 12))


@pytest.mark.parametrize(
    ("source", "limits", "code"),
    [
        ("while True:\n    1 + 2", ExecutionLimits(instruction_budget=23), "RUN_BUDGET_EXCEEDED"),
        ("def f():\n    return f()\nf()", ExecutionLimits(call_depth=3), "RUN_CALL_DEPTH"),
        ("print(1)", ExecutionLimits(instruction_budget=0), "RUN_BUDGET_EXCEEDED"),
        ("print(2 + 3 * 4)", ExecutionLimits(work_budget=1), "RUN_WORK_LIMIT"),
        ("2 + 3 * 4\nprint(1)", ExecutionLimits(work_budget=1), "RUN_WORK_LIMIT"),
        ("print(7 * 7)", ExecutionLimits(max_integer_bits=4), "RUN_VALUE_LIMIT"),
        ("7 * 7\nprint(1)", ExecutionLimits(max_integer_bits=4), "RUN_VALUE_LIMIT"),
        ("128\nprint(1)", ExecutionLimits(max_integer_bits=4), "RUN_VALUE_LIMIT"),
        ("print('ab' + 'cd')", ExecutionLimits(max_string_length=3), "RUN_VALUE_LIMIT"),
        ("print([1,2,3])", ExecutionLimits(max_list_length=2), "RUN_VALUE_LIMIT"),
        ("print([1] + [2])", ExecutionLimits(max_list_length=1), "RUN_VALUE_LIMIT"),
        ("print([[[]]])", ExecutionLimits(max_value_depth=2), "RUN_VALUE_LIMIT"),
        ("print([[[]]] == [[[]]])", ExecutionLimits(max_value_depth=2), "RUN_VALUE_LIMIT"),
        ("print(len(range(-7, 7)))", ExecutionLimits(max_integer_bits=3), "RUN_VALUE_LIMIT"),
        ("print('é')", ExecutionLimits(output_bytes=2), "RUN_OUTPUT_LIMIT"),
        ("for i in range(999999999999999999999):\n    i", ExecutionLimits(instruction_budget=20), "RUN_BUDGET_EXCEEDED"),
    ],
)
def test_optimization_cannot_bypass_runtime_limits(source, limits, code):
    result = across_modes(bytecode_pair(source), limits)
    assert result.status == "failed" and result.diagnostics[0].code == code


def test_output_limit_commits_only_complete_lines_and_counts_utf8_bytes():
    result = across_modes(bytecode_pair("print('ok')\nprint('😺')\nprint(3)"), ExecutionLimits(output_bytes=7))
    assert result.status == "failed" and result.stdout == "ok\n"
    assert result.diagnostics[0].code == "RUN_OUTPUT_LIMIT"
    assert result.diagnostics[0].span.start == Position(2, 1)


def test_recursive_frames_do_not_use_python_recursion():
    source = "def f(n):\n    if n == 0:\n        return 0\n    return 1 + f(n - 1)\nprint(f(1100))"
    result = across_modes(bytecode_pair(source), ExecutionLimits(call_depth=1200))
    assert result.status == "completed" and result.stdout == "1100\n"


@pytest.mark.parametrize(
    "source",
    [
        "print(2 + 3 * 4)\nif False:\n    print(1 / 0)\nelse:\n    print('ok')",
        "for x in range(3):\n    if x:\n        print(x + 1)",
        "print(1 < 2 < 3, True and 'y', False or 3)\nprint(3 / 0)",
        "def f(x):\n    return x\nprint(f(1) + 2)",
    ],
)
def test_every_instruction_and_work_budget_boundary_matches(source):
    programs = bytecode_pair(source)
    default = across_modes(programs)
    for count in range(default.instructions_executed + 2):
        across_modes(programs, ExecutionLimits(instruction_budget=count))
    for count in range(default.work_used + 2):
        across_modes(programs, ExecutionLimits(work_budget=count))


def test_executions_isolate_globals_lists_and_output_even_after_failure():
    programs = bytecode_pair("xs = [1]\nxs[0] = xs[0] + 1\nprint(xs[0])")
    failed = across_modes(programs, ExecutionLimits(output_bytes=0))
    assert failed.status == "failed"
    first = across_modes(programs)
    second = across_modes(programs)
    assert first == second and first.stdout == "2\n"


@pytest.mark.parametrize("value", [-1, 0.5, True])
def test_invalid_configuration_is_rejected(value):
    with pytest.raises(ValueError, match="instruction_budget"):
        replace(ExecutionLimits(), instruction_budget=value)
