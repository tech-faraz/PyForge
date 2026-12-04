import json
from dataclasses import asdict
from pathlib import Path

import pytest

from backend.compiler.diagnostics import Position, Span
from backend.compiler.lexer import lex
from backend.compiler.parser import parse
from backend.compiler.semantic import analyze
from backend.compiler.symbol_table import Arity, ValueType


def parsed(source):
    scanned = lex(source)
    assert scanned.artifact is not None, scanned.diagnostics
    parsed_result = parse(scanned.artifact)
    assert parsed_result.artifact is not None, parsed_result.diagnostics
    return parsed_result.artifact


def analyze_source(source):
    return analyze(parsed(source))


def model_for(source):
    result = analyze_source(source)
    assert not result.diagnostics
    assert result.artifact is not None
    return result.artifact


def symbols(scope):
    return {symbol.name: symbol for symbol in scope.symbols}


def span(line, start, end):
    return Span(Position(line, start), Position(line, end))


def test_symbol_tables_include_declarations_arity_scopes_and_references():
    model = model_for(
        "out = twice(4)\n"
        "def twice(n):\n"
        "    local = n + n\n"
        "    return local\n"
        "print(out)\n"
    )
    module = model.module_scope
    local, = model.function_scopes
    module_entries = symbols(module)
    local_entries = symbols(local)

    assert (module.id, module.kind, module.parent_id, module.owner_symbol_id) == (
        0, "module", None, None,
    )
    assert set(module_entries) == {"print", "range", "len", "out", "twice"}
    assert (local.name, local.kind, local.parent_id, local.owner_symbol_id) == (
        "twice", "function", module.id, module_entries["twice"].id,
    )
    assert {name: entry.kind for name, entry in local_entries.items()} == {
        "n": "parameter", "local": "variable",
    }
    assert set(entry.scope_id for entry in local_entries.values()) == {local.id}
    assert local_entries["n"].declaration_span == span(2, 11, 12)
    assert local_entries["local"].declaration_span == span(3, 5, 10)
    assert module_entries["out"].declaration_span == span(1, 1, 4)
    assert module_entries["twice"].parameter_names == ("n",)
    assert module_entries["twice"].arity == Arity(1, 1)
    assert module_entries["twice"].declaration_span == span(2, 5, 10)
    assert module_entries["print"].arity == Arity(0, None)
    assert module_entries["range"].arity == Arity(1, 3)
    assert module_entries["len"].arity == Arity(1, 1)
    assert module_entries["print"].declaration_span is None

    assert len({symbol.id for symbol in (*module.symbols, *local.symbols)}) == 7
    twice_refs = [ref for ref in model.references if ref.symbol_id == module_entries["twice"].id]
    assert [(ref.access, ref.span) for ref in twice_refs] == [("call", span(1, 7, 12)), (
        "declare", span(2, 5, 10),
    )]
    assert len({ref.node_id for ref in model.references}) == len(model.references)
    assert any(fact.possible_types == (ValueType.NO_VALUE,) for fact in model.type_facts)


def test_inspection_artifact_ids_are_deterministic_and_json_compatible():
    source = "x = 1\nprint(x)\ndef f(p):\n    return x + p"
    first = model_for(source)
    second = model_for(source)
    assert first == second
    encoded = json.loads(json.dumps(asdict(first)))
    assert encoded["module_scope"]["kind"] == "module"
    assert encoded["function_scopes"][0]["parent_id"] == first.module_scope.id
    assert encoded["references"][0]["access"] == "write"
    assert {"node_id": 3, "possible_types": ["integer"]} in encoded["type_facts"]


def test_factorial_example_resolves_the_recursive_call_and_for_target():
    readme = Path(__file__).resolve().parents[2] / "README.md"
    text = readme.read_text(encoding="utf-8")
    fence = chr(96) * 3
    source = text.split(fence + "python\n", 1)[1].split(fence, 1)[0]
    model = model_for(source)
    module_entries = symbols(model.module_scope)
    factorial = module_entries["factorial"]
    calls = [ref for ref in model.references if ref.access == "call" and ref.symbol_id == factorial.id]
    assert [ref.span for ref in calls] == [span(4, 16, 25), span(9, 11, 20)]
    assert module_entries["num"].kind == "variable"
    local, = model.function_scopes
    assert tuple(symbols(local)) == ("n",)


def test_function_global_reads_keep_the_runtime_initialization_check():
    model = model_for(
        "f()\n"
        "def f():\n"
        "    g()\n"
        "    return later\n"
        "def g():\n"
        "    return f()\n"
        "later = 1\n"
    )
    entries = symbols(model.module_scope)
    global_read, = [ref for ref in model.references if ref.requires_initialization_check]
    assert global_read.symbol_id == entries["later"].id
    assert global_read.span == span(4, 12, 17)
    assert global_read.access == "read"
    assert [scope.name for scope in model.function_scopes] == ["f", "g"]


def test_local_rebinding_and_global_list_mutation_resolve_different_names():
    model = model_for(
        "items = [1]\n"
        "x = 1\n"
        "def f(x):\n"
        "    items[0] = x\n"
        "    x = 2\n"
        "    return x\n"
    )
    local, = model.function_scopes
    assert tuple(symbols(local)) == ("x",)
    assert symbols(local)["x"].kind == "parameter"
    items_id = symbols(model.module_scope)["items"].id
    assert [(ref.access, ref.requires_initialization_check) for ref in model.references if ref.symbol_id == items_id] == [
        ("write", False), ("read", True),
    ]


@pytest.mark.parametrize(
    "source",
    [
        "def f(flag):\n    if flag:\n        x = 1\n    else:\n        x = 2\n    return x",
        "def f(flag):\n    if flag:\n        return\n    else:\n        x = 2\n    return x",
        "def f(a, b):\n    if a:\n        return\n    elif b:\n        x = 1\n    else:\n        x = 2\n    return x",
        "def f(a, b):\n    if a:\n        if b:\n            return\n        x = 1\n    else:\n        x = 2\n    return x",
        "def f(flag):\n    if flag:\n        return\n    else:\n        return\n    print(x)\n    x = 1",
        "def f(item):\n    for item in range(2):\n        print(item)\n    return item",
        "def f():\n    x = 0\n    while x < 3:\n        x = x + 1\n    return x",
        "if True:\n    x = 1\nelse:\n    x = 2\nprint(x)",
        "def f(items):\n    for item in items:\n        x = item\n        print(x)",
        "def f():\n    for item in range(3):\n        print(item + 1)",
        "def f():\n    for item in 'abc':\n        print(item + 'x')",
        "def f():\n    if True:\n        x = 1\n    else:\n        x = 'a'\n    return x + 1",
        "def f(flag):\n    x = 'start'\n    while flag:\n        x = 1\n    return x + 1",
        "def f(flag):\n    x = 0\n    while flag:\n        print(x + 1)\n        x = 'later'",
        "def f(x):\n    return x[0] + 1",
        "def f(x):\n    x[0] = 1\n    print(len(x), range(x), -x)",
        "def f(x):\n    return [] + x",
        "def f(x):\n    return 'a' < x",
        "print()\nprint(1, 2, 3, 4)\nrange(1)\nrange(1, 3)\nrange(3, 0, -1)",
        "print(True + 2, 3.0 - False, True * False, 2 / True, 5 // True, 5 % True)",
        "print('s' + 't', [1] + [2], True >= 0, 'a' < 'b', [] == 0, [] != 0)",
        "print('ab'[0], [1][0], range(5)[0], len('a'), len([]), len(range(4)))",
        "x = print()\nprint(x, [x], x == print(), x or 'fallback', not x)\nif x:\n    print(x)",
        "def finish():\n    return\nprint(finish())",
        "def get(x):\n    return x\nprint(get(1) + 2)",
        "print(1 / 0)\nrange(1, 2, 0)\nprint([0][-1], [1][20])",
        "print(False and (1 / 0))\nprint(True or [1][99])\nprint(5 < 1 < 1 / 0)",
    ],
)
def test_valid_semantics_and_runtime_deferred_checks(source):
    assert model_for(source)


@pytest.mark.parametrize(
    ("source", "code", "line", "column"),
    [
        ("print(missing)", "SEM_UNDEFINED_NAME", 1, 7),
        ("missing()", "SEM_UNDEFINED_NAME", 1, 1),
        ("x = 1\nx()", "SEM_NOT_CALLABLE", 2, 1),
        ("def f(x):\n    return x()", "SEM_NOT_CALLABLE", 2, 12),
        ("x = len", "SEM_CALLABLE_AS_VALUE", 1, 5),
        ("def f():\n    return f", "SEM_CALLABLE_AS_VALUE", 2, 12),
        ("print = 1", "SEM_RESERVED_BINDING", 1, 1),
        ("for range in []:\n    print()", "SEM_RESERVED_BINDING", 1, 5),
        ("def f(len):\n    return 0", "SEM_RESERVED_BINDING", 1, 7),
        ("def len():\n    return 0", "SEM_RESERVED_BINDING", 1, 5),
        ("f = 2\ndef f():\n    return 0", "SEM_RESERVED_BINDING", 1, 1),
        ("def f():\n    f = 0", "SEM_RESERVED_BINDING", 2, 5),
        ("def f():\n    return 1\ndef g(f):\n    return 2", "SEM_RESERVED_BINDING", 3, 7),
        ("def f():\n    return 1\ndef g():\n    for f in []:\n        print()", "SEM_RESERVED_BINDING", 4, 9),
        ("def f():\n    return 1\ndef f(a):\n    return a", "SEM_DUPLICATE_FUNCTION", 3, 5),
        ("def f(a, a):\n    return a", "SEM_DUPLICATE_PARAMETER", 1, 10),
        ("def f(n):\n    return f()", "SEM_ARITY", 2, 12),
        ("f(1, 2)\ndef f(n):\n    return n", "SEM_ARITY", 1, 1),
        ("len()", "SEM_ARITY", 1, 1),
        ("len([], [])", "SEM_ARITY", 1, 1),
        ("range()", "SEM_ARITY", 1, 1),
        ("range(1, 2, 3, 4)", "SEM_ARITY", 1, 1),
        ("return 1", "SEM_RETURN_OUTSIDE_FUNCTION", 1, 1),
        ("if True:\n    return", "SEM_RETURN_OUTSIDE_FUNCTION", 2, 5),
        ("x = x + 1", "SEM_UNBOUND_GLOBAL", 1, 5),
        ("print(x)\nx = 1", "SEM_UNBOUND_GLOBAL", 1, 7),
        ("if True:\n    x = 1\nprint(x)", "SEM_UNBOUND_GLOBAL", 3, 7),
        ("for item in range(3):\n    print(item)\nprint(item)", "SEM_UNBOUND_GLOBAL", 3, 7),
        ("def f(a):\n    if a:\n        x = 1\n    return x", "SEM_UNBOUND_LOCAL", 4, 12),
        ("def f(a):\n    if a:\n        return\n    return x\n    x = 1", "SEM_UNBOUND_LOCAL", 4, 12),
        ("def f(a):\n    while a:\n        x = 1\n    return x", "SEM_UNBOUND_LOCAL", 4, 12),
        ("def f():\n    for x in range(1):\n        print(x)\n    return x", "SEM_UNBOUND_LOCAL", 4, 12),
        ("def f():\n    for x in x:\n        print(x)", "SEM_UNBOUND_LOCAL", 2, 14),
        ("def f():\n    while x:\n        x = 1", "SEM_UNBOUND_LOCAL", 2, 11),
        ("x = 1\ndef f():\n    print(x)\n    x = 2", "SEM_UNBOUND_LOCAL", 3, 11),
        ("def f():\n    x[0] = 1", "SEM_UNDEFINED_NAME", 2, 5),
        ("def f():\n    return\n    print(unknown)", "SEM_UNDEFINED_NAME", 3, 11),
        ("text = 'abc'\ntext[0] = 8", "SEM_INDEX_ASSIGNMENT", 2, 1),
        ("r = range(3)\nr[0] = 1", "SEM_INDEX_ASSIGNMENT", 2, 1),
        ("x = []\nx[False] = 1", "SEM_INDEX_TYPE", 2, 3),
        ("1[0]", "SEM_NOT_INDEXABLE", 1, 1),
        ("[][1.0]", "SEM_INDEX_TYPE", 1, 4),
        ("print()[0]", "SEM_NOT_INDEXABLE", 1, 1),
        ("[0][print()]", "SEM_INDEX_TYPE", 1, 5),
        ("for x in 1:\n    print(x)", "SEM_NOT_ITERABLE", 1, 10),
        ("for x in print():\n    print(x)", "SEM_NOT_ITERABLE", 1, 10),
        ("for x in 'abc':\n    print(x - 1)", "SEM_OPERAND_TYPE", 2, 11),
        ("len(1)", "SEM_ARGUMENT_TYPE", 1, 5),
        ("len(print())", "SEM_ARGUMENT_TYPE", 1, 5),
        ("range(True)", "SEM_ARGUMENT_TYPE", 1, 7),
        ("range(0, 1.0)", "SEM_ARGUMENT_TYPE", 1, 10),
        ("range(print())", "SEM_ARGUMENT_TYPE", 1, 7),
        ("x = 's'\nprint(x + 2)", "SEM_OPERAND_TYPE", 2, 7),
        ("print(1 - 's')", "SEM_OPERAND_TYPE", 1, 7),
        ("print(+[])", "SEM_OPERAND_TYPE", 1, 7),
        ("print('abc' * 2)", "SEM_OPERAND_TYPE", 1, 7),
        ("x = print()\nprint(x / 2)", "SEM_OPERAND_TYPE", 2, 7),
        ("print([] < [])", "SEM_ORDERING_TYPE", 1, 7),
        ("1 < 2 < 'a'", "SEM_ORDERING_TYPE", 1, 5),
        ("print() >= 1", "SEM_ORDERING_TYPE", 1, 1),
        ("def f(x):\n    return x - []", "SEM_OPERAND_TYPE", 2, 12),
        ("def f(a):\n    if a:\n        x = 's'\n    else:\n        x = []\n    return x * 2", "SEM_OPERAND_TYPE", 6, 12),
    ],
)
def test_invalid_semantics_have_positioned_diagnostics(source, code, line, column):
    result = analyze_source(source)
    assert result.artifact is None
    diagnostic, = result.diagnostics
    assert (diagnostic.phase, diagnostic.severity, diagnostic.code) == ("semantic", "error", code)
    assert diagnostic.span.start == Position(line, column)
    assert diagnostic.message


def test_related_locations_point_to_the_original_declaration():
    result = analyze_source("def f():\n    return 1\ndef f(a):\n    return a")
    diagnostic, = result.diagnostics
    assert diagnostic.span == span(3, 5, 6)
    assert diagnostic.related[0].span == span(1, 5, 6)


def test_errors_are_sorted_in_source_order_and_do_not_cascade_from_unknown_values():
    result = analyze_source(
        "def f():\n"
        "    return unknown + 1\n"
        "def f():\n"
        "    return 2\n"
        "missing[0] = 1\n"
    )
    assert result.artifact is None
    assert [(error.code, error.span.start.line) for error in result.diagnostics] == [
        ("SEM_UNDEFINED_NAME", 2), ("SEM_DUPLICATE_FUNCTION", 3), ("SEM_UNDEFINED_NAME", 5),
    ]


def test_long_flat_expression_is_checked_without_native_recursion():
    assert model_for("x = " + "-" * 1200 + "1" + "+1" * 1200)


def test_empty_module_has_a_symbol_table_with_builtins_only():
    model = model_for("")
    assert set(symbols(model.module_scope)) == {"print", "range", "len"}
    assert model.function_scopes == model.references == model.type_facts == ()
