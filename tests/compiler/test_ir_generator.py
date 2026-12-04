from dataclasses import replace
from pathlib import Path

import pytest

from backend.compiler.diagnostics import Position, Span
from backend.compiler.ir import (
    TERMINATORS,
    Binding,
    Callee,
    Constant,
    Label,
    Op,
    Temporary,
    format_ir,
)
from backend.compiler.ir_generator import generate_ir
from backend.compiler.lexer import lex
from backend.compiler.parser import parse
from backend.compiler.semantic import analyze


def checked(source):
    scanned = lex(source)
    assert scanned.artifact is not None, scanned.diagnostics
    parsed = parse(scanned.artifact)
    assert parsed.artifact is not None, parsed.diagnostics
    semantic = analyze(parsed.artifact)
    assert semantic.artifact is not None, semantic.diagnostics
    return parsed.artifact, semantic.artifact


def generate(source):
    result = generate_ir(*checked(source))
    assert not result.diagnostics
    assert result.artifact is not None
    return result.artifact


def instructions(unit):
    return [instruction for block in unit.blocks for instruction in block.instructions]


def block_by_label(unit, label):
    return next(block for block in unit.blocks if block.label == label)


def ops(unit):
    return [instruction.op for instruction in instructions(unit)]


def span(line, start, end):
    return Span(Position(line, start), Position(line, end))


def test_empty_module_has_entry_and_halt():
    program = generate("")
    assert program.functions == program.global_bindings == ()
    unit = program.entry
    block, = unit.blocks
    assert block.label == unit.entry
    assert unit.parameters == unit.local_bindings == ()
    halt, = block.instructions
    assert halt.op == Op.HALT and halt.operands == ()
    assert halt.span == span(1, 1, 1)


def test_arithmetic_uses_temporaries_in_precedence_order_and_preserves_spans():
    program = generate("x = 2 + 3 * 4")
    first, second, third, mul, add, store, _ = instructions(program.entry)
    assert [(item.op, item.operands) for item in (first, second, third)] == [
        (Op.CONST, (Constant(2),)), (Op.CONST, (Constant(3),)), (Op.CONST, (Constant(4),)),
    ]
    assert mul.op == Op.MUL and mul.operands == (second.destination, third.destination)
    assert mul.span == span(1, 9, 14)
    assert add.op == Op.ADD and add.operands == (first.destination, mul.destination)
    assert add.span == span(1, 5, 14)
    assert store.op == Op.STORE_GLOBAL and store.operands == (
        program.global_bindings[0], add.destination,
    )
    assert store.span == span(1, 1, 2)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("+1", Op.POS), ("-1", Op.NEG), ("not 1", Op.NOT),
        ("4 + 2", Op.ADD), ("4 - 2", Op.SUB), ("4 * 2", Op.MUL),
        ("4 / 2", Op.DIV), ("4 // 2", Op.FLOOR_DIV), ("4 % 2", Op.MOD),
        ("4 == 2", Op.EQ), ("4 != 2", Op.NE), ("4 < 2", Op.LT),
        ("4 <= 2", Op.LE), ("4 > 2", Op.GT), ("4 >= 2", Op.GE),
    ],
)
def test_source_operators_have_explicit_instructions(source, expected):
    assert ops(generate(source).entry)[-2:] == [expected, Op.HALT]


def test_constants_are_typed_and_preserve_signed_zero_identity():
    assert len({Constant(1), Constant(1.0), Constant(True), Constant("1"), Constant(None)}) == 5
    assert Constant(0.0) != Constant(-0.0)
    assert Constant(-0.0) == Constant(-0.0)
    assert hash(Constant(-0.0)) == hash(Constant(-0.0))


def test_function_scope_uses_semantic_parameter_local_and_global_bindings():
    program = generate("global_value = 3\ndef f(argument):\n    local_value = argument\n    return local_value + global_value")
    function, = program.functions
    argument, local = function.local_bindings
    global_, = program.global_bindings
    assert [binding.name for binding in (argument, local, global_)] == [
        "argument", "local_value", "global_value",
    ]
    assert function.parameters == (argument,)
    assert len({binding.symbol_id for binding in (argument, local, global_)}) == 3
    argument_load, local_store, local_load, global_load, addition, returned = instructions(function)
    assert argument_load.op == Op.LOAD_LOCAL and argument_load.operands == (argument,)
    assert local_store.op == Op.STORE_LOCAL and local_store.operands == (
        local, argument_load.destination,
    )
    assert local_load.op == Op.LOAD_LOCAL and local_load.operands == (local,)
    assert global_load.op == Op.LOAD_GLOBAL and global_load.operands == (global_,)
    assert global_load.span == span(4, 26, 38)
    assert addition.operands == (local_load.destination, global_load.destination)
    assert returned.op == Op.RETURN and returned.operands == (addition.destination,)


def test_named_slots_shadow_without_aliasing_symbol_ids():
    program = generate("x = 1\ndef f(x):\n    x = x + 1\n    return x")
    global_, = program.global_bindings
    local, = program.functions[0].local_bindings
    assert global_.name == local.name == "x" and global_ != local
    assert Op.LOAD_GLOBAL not in ops(program.functions[0])
    assert Op.STORE_GLOBAL not in ops(program.functions[0])


def test_calls_and_list_elements_lower_left_to_right_and_use_resolved_callees():
    program = generate(
        "result = combine(first(), second())\n"
        "items = [second(), first()]\n"
        "print(result, items)\n"
        "def combine(a, b):\n    return a\n"
        "def first():\n    return 1\n"
        "def second():\n    return 2"
    )
    first, second, combine, store, second_list, first_list, build, *_ = instructions(program.entry)
    assert first.operands == (Callee(program.functions[1].symbol_id, "first"),)
    assert second.operands == (Callee(program.functions[2].symbol_id, "second"),)
    assert combine.op == Op.CALL and combine.operands == (
        Callee(program.functions[0].symbol_id, "combine"), first.destination, second.destination,
    )
    assert store.operands[1] == combine.destination
    assert [call.operands[0].name for call in (second_list, first_list)] == ["second", "first"]
    assert build.op == Op.BUILD_LIST and build.operands == (
        second_list.destination, first_list.destination,
    )
    printed, = [item for item in instructions(program.entry) if item.op == Op.CALL_BUILTIN]
    assert printed.operands[0].name == "print"


@pytest.mark.parametrize(("operator", "rhs_index", "join_index"), [("and", 1, 2), ("or", 2, 1)])
def test_logical_operators_branch_around_rhs_and_return_selected_operand(operator, rhs_index, join_index):
    program = generate(
        f"answer = left() {operator} right()\n"
        "def left():\n    return [1]\n"
        "def right():\n    return [2]"
    )
    unit = program.entry
    start = block_by_label(unit, unit.entry)
    left, initial, branch = start.instructions
    assert left.op == Op.CALL and left.operands[0].name == "left"
    assert initial.op == Op.COPY and initial.operands == (left.destination,)
    assert branch.op == Op.BRANCH and branch.operands[0] == left.destination

    rhs = block_by_label(unit, branch.operands[rhs_index])
    right, overwrite, jump = rhs.instructions
    assert right.op == Op.CALL and right.operands[0].name == "right"
    assert overwrite.op == Op.COPY and overwrite.destination == initial.destination
    assert overwrite.operands == (right.destination,)
    assert jump.op == Op.JUMP and jump.operands == (branch.operands[join_index],)
    join = block_by_label(unit, branch.operands[join_index])
    assert join.instructions[0].op == Op.STORE_GLOBAL
    assert join.instructions[0].operands[1] == initial.destination


def test_chained_comparison_reuses_middle_value_and_skips_remaining_calls_on_false():
    program = generate(
        "answer = a() < b() <= c() != d()\n"
        "def a():\n    return 1\n"
        "def b():\n    return 2\n"
        "def c():\n    return 3\n"
        "def d():\n    return 4"
    )
    unit = program.entry
    first = block_by_label(unit, unit.entry)
    a, b, less, copy_first, branch_first = first.instructions
    assert [item.operands[0].name for item in (a, b)] == ["a", "b"]
    assert less.op == Op.LT and less.operands == (a.destination, b.destination)

    second = block_by_label(unit, branch_first.operands[1])
    c, less_equal, copy_second, branch_second = second.instructions
    assert c.operands[0].name == "c"
    assert less_equal.op == Op.LE and less_equal.operands == (b.destination, c.destination)
    assert branch_first.operands[2] == branch_second.operands[2]
    assert less_equal.span == span(1, 16, 26)

    third = block_by_label(unit, branch_second.operands[1])
    d, different, copy_third, jump = third.instructions
    assert d.operands[0].name == "d"
    assert different.op == Op.NE and different.operands == (c.destination, d.destination)
    assert copy_first.destination == copy_second.destination == copy_third.destination
    assert jump.operands == (branch_first.operands[2],)
    join = block_by_label(unit, branch_first.operands[2])
    assert join.instructions[0].operands[1] == copy_first.destination


def test_if_elif_else_places_tests_in_successive_false_blocks():
    unit = generate(
        "if first():\n    print(1)\n"
        "elif second():\n    print(2)\n"
        "else:\n    print(3)\n"
        "print(4)\n"
        "def first():\n    return True\n"
        "def second():\n    return False"
    ).entry
    entry = block_by_label(unit, unit.entry)
    assert entry.instructions[0].operands[0].name == "first"
    branch = entry.instructions[-1]
    assert branch.op == Op.BRANCH
    if_body = block_by_label(unit, branch.operands[1])
    elif_test = block_by_label(unit, branch.operands[2])
    assert elif_test.instructions[0].operands[0].name == "second"
    elif_branch = elif_test.instructions[-1]
    elif_body = block_by_label(unit, elif_branch.operands[1])
    else_body = block_by_label(unit, elif_branch.operands[2])

    joins = {block.instructions[-1].operands[0] for block in (if_body, elif_body, else_body)}
    join, = joins
    assert all(block.instructions[-1].op == Op.JUMP for block in (if_body, elif_body, else_body))
    assert block_by_label(unit, join).instructions[0].operands == (Constant(4),)


def test_while_reloads_its_condition_and_returns_to_test():
    unit = generate("x = 3\nwhile x > 0:\n    x = x - 1\nprint(x)").entry
    entry = block_by_label(unit, unit.entry)
    assert entry.instructions[-1].op == Op.JUMP
    test = block_by_label(unit, entry.instructions[-1].operands[0])
    assert [item.op for item in test.instructions] == [
        Op.LOAD_GLOBAL, Op.CONST, Op.GT, Op.BRANCH,
    ]
    branch = test.instructions[-1]
    while_body = block_by_label(unit, branch.operands[1])
    assert [item.op for item in while_body.instructions] == [
        Op.LOAD_GLOBAL, Op.CONST, Op.SUB, Op.STORE_GLOBAL, Op.JUMP,
    ]
    assert while_body.instructions[-1].operands == (test.label,)
    assert block_by_label(unit, branch.operands[2]).instructions[-1].op == Op.HALT


def test_for_evaluates_iterable_once_and_only_stores_target_on_success():
    unit = generate("for x in items():\n    print(x)\ndef items():\n    return [1, 2]").entry
    entry = block_by_label(unit, unit.entry)
    call, iterator, jump = entry.instructions
    assert call.op == Op.CALL and call.operands[0].name == "items"
    assert iterator.op == Op.GET_ITER and iterator.operands == (call.destination,)
    next_block = block_by_label(unit, jump.operands[0])
    advance, = next_block.instructions
    assert advance.op == Op.ITER_NEXT and advance.operands[0] == iterator.destination
    body = block_by_label(unit, advance.operands[1])
    assert body.instructions[0].op == Op.STORE_GLOBAL
    assert body.instructions[0].operands[1] == advance.destination
    assert body.instructions[-1].operands == (next_block.label,)
    exhausted = block_by_label(unit, advance.operands[2])
    assert [item.op for item in exhausted.instructions] == [Op.HALT]


def test_list_aliases_share_loaded_value_and_indexed_store_orders_rhs_first():
    program = generate(
        "original = [[7]]\n"
        "alias = original\n"
        "alias[first()][second()] = replacement()\n"
        "print(original[0][0])\n"
        "def first():\n    return 0\n"
        "def second():\n    return 0\n"
        "def replacement():\n    return 3"
    )
    original, alias = program.global_bindings
    listing = instructions(program.entry)
    assert [item.op for item in listing[:6]] == [
        Op.CONST, Op.BUILD_LIST, Op.BUILD_LIST, Op.STORE_GLOBAL, Op.LOAD_GLOBAL, Op.STORE_GLOBAL,
    ]
    assert listing[3].operands == (original, listing[2].destination)
    assert listing[4].operands == (original,)
    assert listing[5].operands == (alias, listing[4].destination)
    rhs, load_alias, first, inner, second, write = listing[6:12]
    assert [item.operands[0].name for item in (rhs, first, second)] == ["replacement", "first", "second"]
    assert load_alias.op == Op.LOAD_GLOBAL and load_alias.operands == (alias,)
    assert inner.op == Op.GET_ITEM and inner.operands == (load_alias.destination, first.destination)
    assert write.op == Op.SET_ITEM and write.operands == (
        inner.destination, second.destination, rhs.destination,
    )
    assert write.span == span(3, 1, 25)
    assert listing[12].op == Op.LOAD_GLOBAL and listing[12].operands == (original,)


def test_global_list_mutation_in_function_uses_global_reference_and_no_rebinding():
    program = generate("items = [0]\ndef change(value):\n    items[0] = value")
    function, = program.functions
    value, collection, index, assignment, no_value, returned = instructions(function)
    assert value.op == Op.LOAD_LOCAL and value.operands == function.parameters
    assert collection.op == Op.LOAD_GLOBAL and collection.operands == program.global_bindings
    assert assignment.op == Op.SET_ITEM and assignment.operands == (
        collection.destination, index.destination, value.destination,
    )
    assert no_value.operands == (Constant(None),)
    assert returned.op == Op.RETURN and returned.operands == (no_value.destination,)


def test_index_read_is_captured_before_call_that_can_mutate_its_list():
    program = generate(
        "items = [10]\n"
        "answer = items[0] + change(items)\n"
        "def change(alias):\n"
        "    alias[0] = 20\n"
        "    return 1"
    )
    read, argument, call, addition = instructions(program.entry)[5:9]
    assert read.op == Op.GET_ITEM
    assert argument.op == Op.LOAD_GLOBAL and argument.operands[0] == program.global_bindings[0]
    assert call.op == Op.CALL and call.operands[1] == argument.destination
    assert addition.op == Op.ADD and addition.operands == (read.destination, call.destination)
    assert Op.SET_ITEM in ops(program.functions[0])


def test_list_iterator_uses_original_reference_and_repeats_after_mutation():
    unit = generate("items = [1, 2]\nfor item in items:\n    items[1] = 3").entry
    entry = block_by_label(unit, unit.entry)
    collection, iterator, jump = entry.instructions[-3:]
    assert collection.op == Op.LOAD_GLOBAL
    assert iterator.op == Op.GET_ITER and iterator.operands == (collection.destination,)
    test = block_by_label(unit, jump.operands[0])
    advance, = test.instructions
    assert advance.op == Op.ITER_NEXT and advance.operands[0] == iterator.destination
    body = block_by_label(unit, advance.operands[1])
    stored, write = body.instructions[2], body.instructions[-2]
    assert stored.op == Op.LOAD_GLOBAL and stored.operands == collection.operands
    assert write.op == Op.SET_ITEM and write.operands[0] == stored.destination
    assert body.instructions[-1].operands == (test.label,)


def test_runtime_check_sites_are_present_with_source_spans():
    program = generate(
        "f()\n"
        "x = 1\n"
        "print(8 / 0, 8 // 0, 8 % 0)\n"
        "print([1][20], 'a'[-1])\n"
        "range(1, 3, 0)\n"
        "def f():\n"
        "    return x"
    )
    global_load, _ = instructions(program.functions[0])
    assert global_load.op == Op.LOAD_GLOBAL and global_load.span == span(7, 12, 13)
    body = instructions(program.entry)
    div, floor, mod = [item for item in body if item.op in (Op.DIV, Op.FLOOR_DIV, Op.MOD)]
    assert [item.span for item in (div, floor, mod)] == [
        span(3, 7, 12), span(3, 14, 20), span(3, 22, 27),
    ]
    reads = [item for item in body if item.op == Op.GET_ITEM]
    assert [item.span for item in reads] == [span(4, 7, 14), span(4, 16, 23)]
    range_call = [item for item in body if item.op == Op.CALL_BUILTIN and item.operands[0].name == "range"]
    assert len(range_call) == 1 and range_call[0].span == span(5, 1, 15)


def test_bare_and_implicit_returns_produce_no_value_and_have_spans():
    program = generate("def bare():\n    return\ndef implicit():\n    print()")
    for function, line in zip(program.functions, (2, 4)):
        constant, returned = instructions(function)[-2:]
        assert constant.operands == (Constant(None),)
        assert returned.op == Op.RETURN and returned.operands == (constant.destination,)
        assert returned.span.start.line == line
    assert instructions(program.functions[0])[-1].span == span(2, 5, 11)
    assert instructions(program.functions[1])[-1].span == span(4, 12, 12)


def test_terminating_branches_have_no_jump_or_implicit_return():
    program = generate("def f(x):\n    if x:\n        return 1\n    else:\n        return 2")
    blocks = program.functions[0].blocks
    assert [block.instructions[-1].op for block in blocks] == [Op.BRANCH, Op.RETURN, Op.RETURN]
    assert ops(program.functions[0]).count(Op.JUMP) == 0


def test_code_after_return_is_in_a_disconnected_block():
    program = generate("def f():\n    return 1\n    print(2)")
    entry, unreachable = program.functions[0].blocks
    assert entry.instructions[-1].op == Op.RETURN
    assert unreachable.label.hint == "unreachable"
    assert Op.CALL_BUILTIN in [item.op for item in unreachable.instructions]


def test_nested_control_flow_has_closed_blocks_and_in_unit_targets():
    program = generate(
        "def loop(x):\n"
        "    while x and x > 1:\n"
        "        for n in range(x):\n"
        "            if n < x < 50:\n"
        "                print(n)\n"
        "            else:\n"
        "                return n\n"
        "        x = x - 1\n"
        "    return x\n"
        "print(loop(2))"
    )
    seen_labels = set()
    temporary_units = {}
    for unit in (program.entry, *program.functions):
        labels = {block.label for block in unit.blocks}
        assert len(labels) == len(unit.blocks)
        assert unit.entry in labels and labels.isdisjoint(seen_labels)
        seen_labels.update(labels)
        for block in unit.blocks:
            *body, last = block.instructions
            assert last.op in TERMINATORS
            assert all(item.op not in TERMINATORS for item in body)
            for instruction in (*body, last):
                for operand in instruction.operands:
                    if isinstance(operand, Label):
                        assert operand in labels
                if instruction.destination is not None:
                    temporary_units.setdefault(instruction.destination, unit.name)
                    assert temporary_units[instruction.destination] == unit.name
    assert len({label.id for label in seen_labels}) == len(seen_labels)


def test_factorial_example_lowers_into_module_and_recursive_function():
    readme = Path(__file__).resolve().parents[2] / "README.md"
    fence = chr(96) * 3
    source = readme.read_text(encoding="utf-8").split(fence + "python\n", 1)[1].split(fence, 1)[0]
    program = generate(source)
    function, = program.functions
    assert function.name == "factorial" and [slot.name for slot in function.parameters] == ["n"]
    assert [binding.name for binding in program.global_bindings] == ["numbers", "num"]
    assert Op.BUILD_LIST in ops(program.entry) and Op.ITER_NEXT in ops(program.entry)
    module_call, = [item for item in instructions(program.entry) if item.op == Op.CALL]
    recursive, = [item for item in instructions(function) if item.op == Op.CALL]
    assert module_call.operands[0] == recursive.operands[0] == Callee(function.symbol_id, "factorial")
    assert [item.op for item in instructions(function)[-4:]] == [Op.SUB, Op.CALL, Op.MUL, Op.RETURN]
    assert recursive.span == span(4, 16, 32)


def test_ir_listing_is_readable_and_stable_across_runs():
    source = "numbers = []\nprint(numbers)\ndef f(a):\n    return a"
    program = generate(source)
    assert format_ir(program) == format_ir(generate(source))
    assert format_ir(program) == (
        "module <module>\n"
        "entry_0:\n"
        "    t0 = build_list []\n"
        "    store_global numbers, t0\n"
        "    t1 = load_global numbers\n"
        "    t2 = call_builtin print(t1)\n"
        "    halt\n"
        "\n"
        "function f(a)\n"
        "entry_1:\n"
        "    t3 = load_local a\n"
        "    return t3"
    )


def test_missing_semantic_reference_reports_ir_diagnostic():
    module, model = checked("x = 1")
    result = generate_ir(module, replace(model, references=()))
    assert result.artifact is None
    diagnostic, = result.diagnostics
    assert (diagnostic.phase, diagnostic.code, diagnostic.span) == (
        "ir", "IR_INVALID_MODEL", span(1, 1, 2),
    )


def test_long_flat_expression_does_not_recurse_using_python_call_frames():
    program = generate("x = " + "-" * 1200 + "1" + "+1" * 1200)
    operations = ops(program.entry)
    assert operations.count(Op.NEG) == operations.count(Op.ADD) == 1200


def test_lowered_operands_keep_bindings_and_temporaries_distinct():
    program = generate("x = 1\nx = x + 1")
    load, = [item for item in instructions(program.entry) if item.op == Op.LOAD_GLOBAL]
    assert isinstance(load.destination, Temporary)
    assert isinstance(load.operands[0], Binding)
