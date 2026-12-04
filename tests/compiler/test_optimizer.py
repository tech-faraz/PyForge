from dataclasses import replace
from pathlib import Path

import pytest

from backend.compiler.ir import (
    BasicBlock,
    Constant,
    Instruction,
    InstructionOrigin,
    Label,
    MeterEvent,
    Op,
    OptimizationSummary,
    Temporary,
    format_ir,
)
from backend.compiler.ir_generator import generate_ir
from backend.compiler.lexer import lex
from backend.compiler.optimizer import format_optimization_summary, optimize
from backend.compiler.parser import parse
from backend.compiler.semantic import analyze


def build(source):
    scanned = lex(source)
    assert not scanned.diagnostics
    parsed = parse(scanned.artifact)
    assert not parsed.diagnostics
    semantic = analyze(parsed.artifact)
    assert not semantic.diagnostics
    generated = generate_ir(parsed.artifact, semantic.artifact)
    assert not generated.diagnostics
    return generated.artifact


def optimized(program, *, enabled=True):
    result = optimize(program, enabled=enabled)
    assert not result.diagnostics
    assert result.artifact is not program
    assert result.artifact is not None
    return result.artifact


def instructions(unit):
    return [instruction for block in unit.blocks for instruction in block.instructions]


def operations(unit):
    return [instruction.op for instruction in instructions(unit)]


def projected_site(instruction):
    op = instruction.meter.op if instruction.meter is not None else instruction.op
    return op, instruction.span


def strip_metadata(instruction):
    return replace(instruction, origin=None)


@pytest.mark.parametrize(
    ("expression", "expected", "op"),
    [
        ("2 + 3", Constant(5), Op.ADD),
        ("8 - 3", Constant(5), Op.SUB),
        ("3 * 4", Constant(12), Op.MUL),
        ("9 / 2", Constant(4.5), Op.DIV),
        ("-7 // 2", Constant(-4), Op.FLOOR_DIV),
        ("7 % -2", Constant(-1), Op.MOD),
        ("+True", Constant(1), Op.POS),
        ("-True", Constant(-1), Op.NEG),
        ("True + 2", Constant(3), Op.ADD),
        ("True / 2", Constant(0.5), Op.DIV),
        ("1.5 + 2", Constant(3.5), Op.ADD),
        ("-0.0", Constant(-0.0), Op.NEG),
        ("'ab' + 'c'", Constant("abc"), Op.ADD),
        ("1 == True", Constant(True), Op.EQ),
        ("1 != '1'", Constant(True), Op.NE),
        ("'a' < 'b'", Constant(True), Op.LT),
        ("2 <= 1.0", Constant(False), Op.LE),
        ("2 > 1", Constant(True), Op.GT),
        ("'a' >= 'a'", Constant(True), Op.GE),
        ("not 0", Constant(True), Op.NOT),
        ("not ''", Constant(True), Op.NOT),
        ("not '0'", Constant(False), Op.NOT),
    ],
)
def test_immutable_constant_operations_fold_with_original_operation_and_result(expression, expected, op):
    original = build(f"print({expression})")
    unit = optimized(original).entry
    call, = [instruction for instruction in instructions(unit) if instruction.op == Op.CALL_BUILTIN]
    assert call.operands[1] == expected
    charge, = [item for item in instructions(unit) if item.meter and item.meter.op == op]
    original_operation, = [item for item in instructions(original.entry) if item.op == op]
    assert charge.op == Op.CHARGE
    assert charge.meter.result == expected
    assert charge.span == original_operation.span


def test_before_and_after_listing_and_statistics_keep_original_ir_unchanged():
    original = build("print(2 + 3 * 4)")
    before = format_ir(original)
    after = optimized(original)
    assert format_ir(original) == before
    assert original.optimization is None
    assert "t3 = mul t1, t2" in before
    assert "t4 = add t0, t3" in before
    assert format_ir(after) == "module <module>\nentry_0:\n    t5 = call_builtin print(14)\n    halt"
    assert "charge mul" in format_ir(after, show_metering=True)
    assert "charge add" in format_ir(after, show_metering=True)
    assert after.optimization == OptimizationSummary(
        enabled=True, constants_folded=2, operands_propagated=5, dead_instructions_removed=5,
    )
    assert "Constant operations folded: 2" in format_optimization_summary(after.optimization)


def test_disabled_result_keeps_original_ir_and_has_explicit_status():
    original = build("print(2 + 3)")
    result = optimized(original, enabled=False)
    assert (result.entry, result.functions, result.global_bindings) == (
        original.entry, original.functions, original.global_bindings,
    )
    assert format_ir(result, show_metering=True) == format_ir(original, show_metering=True)
    assert result.optimization == OptimizationSummary(enabled=False)
    assert format_optimization_summary(result.optimization) == "Optimization disabled."


def test_provenance_preserves_address_span_and_original_budget_order():
    original = build("print(2 + 3 * 4)")
    result = optimized(original)
    old, = original.entry.blocks
    new, = result.entry.blocks
    assert [projected_site(item) for item in new.instructions] == [
        (item.op, item.span) for item in old.instructions
    ]
    for index, instruction in enumerate(new.instructions):
        assert instruction.origin == InstructionOrigin(old.label, index)
    charges = [item.meter for item in new.instructions if item.op == Op.CHARGE]
    assert charges[-2:] == [
        MeterEvent(Op.MUL, (Constant(3), Constant(4)), Constant(12)),
        MeterEvent(Op.ADD, (Constant(2), Constant(12)), Constant(14)),
    ]


def test_optimization_can_run_again_without_losing_budget_events():
    original = build("if True:\n    print(2 + 3)\nelse:\n    print(0)")
    once = optimized(original)
    twice = optimized(once)
    assert twice.entry == once.entry
    assert twice.functions == once.functions
    assert twice.optimization == OptimizationSummary(enabled=True)


@pytest.mark.parametrize(
    ("expression", "op"),
    [
        ("8 / 0", Op.DIV),
        ("8 // 0", Op.FLOOR_DIV),
        ("8 % 0", Op.MOD),
        ("8 / -0.0", Op.DIV),
        ("1e308 * 1e308", Op.MUL),
        ("1e308 / 1e-308", Op.DIV),
        ("1e308 + 1e308", Op.ADD),
        (f"{'9' * 400} + 1.0", Op.ADD),
        (f"{'9' * 400} * {'9' * 400}", Op.MUL),
        (f"'{'a' * 3000}' + '{'b' * 3000}'", Op.ADD),
        (f"'{'a' * 5000}' == 'a'", Op.EQ),
    ],
)
def test_overflow_zero_divisors_and_compile_time_work_limits_keep_operations(expression, op):
    original = build(expression)
    result = optimized(original)
    old, = [item for item in instructions(original.entry) if item.op == op]
    kept, = [item for item in instructions(result.entry) if item.op == op]
    assert kept.span == old.span
    assert kept.meter is None
    assert all(isinstance(operand, Constant) for operand in kept.operands)


def test_reachable_traps_and_effects_remain_in_source_order_even_if_results_unused():
    original = build(
        "print(1)\n"
        "f()\n"
        "x = 2\n"
        "8 / 0\n"
        "[1][20]\n"
        "a = [1]\n"
        "a[20] = 2\n"
        "range(1, 3, 0)\n"
        "def f():\n"
        "    x"
    )
    result = optimized(original)
    order = (Op.CALL_BUILTIN, Op.CALL, Op.DIV, Op.GET_ITEM, Op.SET_ITEM)
    before = [item for item in instructions(original.entry) if item.op in order]
    after = [item for item in instructions(result.entry) if item.op in order]
    assert [item.op for item in after] == [
        Op.CALL_BUILTIN, Op.CALL, Op.DIV, Op.GET_ITEM, Op.SET_ITEM, Op.CALL_BUILTIN,
    ]
    assert [item.span for item in after] == [item.span for item in before]
    assert after[-1].operands[-1] == Constant(0)
    assert operations(result.functions[0])[0] == Op.LOAD_GLOBAL


def test_dynamic_operations_are_kept_even_when_unused_and_no_algebraic_rewrite_is_assumed():
    original = build("def f(x):\n    x * 0\n    x / 1\n    x + 0\n    [] + []")
    result = optimized(original)
    ops = operations(result.functions[0])
    assert [op for op in ops if op in (Op.MUL, Op.DIV, Op.ADD)] == [
        Op.MUL, Op.DIV, Op.ADD, Op.ADD,
    ]
    assert ops.count(Op.BUILD_LIST) == 2
    assert ops.count(Op.LOAD_LOCAL) == 3


def test_global_load_does_not_inherit_constant_from_slot_store_or_cross_call():
    original = build("x = 3\nprint(f(), x)\ndef f():\n    return x")
    result = optimized(original)
    function_load, return_, = instructions(result.functions[0])
    assert function_load.op == Op.LOAD_GLOBAL
    assert return_.operands == (function_load.destination,)
    module_load, = [item for item in instructions(result.entry) if item.op == Op.LOAD_GLOBAL]
    printed, = [item for item in instructions(result.entry) if item.op == Op.CALL_BUILTIN]
    assert printed.operands[-1] == module_load.destination


@pytest.mark.parametrize(
    ("expression", "rhs_reachable", "choice"),
    [
        ("'' and rhs()", False, Constant("")),
        ("0 or rhs()", True, Constant(0)),
        ("3 or rhs()", False, Constant(3)),
        ("'left' and rhs()", True, Constant("left")),
    ],
)
def test_short_circuit_prunes_only_the_unreachable_rhs_and_preserves_selected_operands(
    expression, rhs_reachable, choice,
):
    result = optimized(build(f"print({expression})\ndef rhs():\n    return 1 / 0"))
    module = instructions(result.entry)
    rhs_calls = [item for item in module if item.op == Op.CALL]
    assert bool(rhs_calls) == rhs_reachable
    assert result.optimization.branches_simplified == 1
    branch, = [item for item in module if item.meter and item.meter.op == Op.BRANCH]
    assert branch.op == Op.JUMP and branch.meter.operands == (choice,)
    copies = [item for item in module if item.op == Op.COPY]
    assert copies[0].operands == (choice,)
    print_call = next(item for item in module if item.op == Op.CALL_BUILTIN)
    assert print_call.operands[1] == copies[0].destination
    if rhs_reachable:
        assert copies[1].destination == copies[0].destination
        assert copies[1].operands == (rhs_calls[0].destination,)


def test_chained_comparison_skips_known_unreachable_comparisons_and_reuses_middle_value():
    early_false = optimized(build("print(3 < 2 < f())\ndef f():\n    return 1 / 0"))
    assert Op.CALL not in operations(early_false.entry)
    early_true = optimized(build("print(1 < 2 < f())\ndef f():\n    return 3"))
    call, = [item for item in instructions(early_true.entry) if item.op == Op.CALL]
    last_compare, = [item for item in instructions(early_true.entry) if item.op == Op.LT]
    assert last_compare.operands[1] == call.destination
    assert isinstance(last_compare.operands[0], Temporary)
    middle, = [
        item for item in instructions(early_true.entry)
        if item.op == Op.CONST and item.destination == last_compare.operands[0]
    ]
    assert middle.operands == (Constant(2),)


@pytest.mark.parametrize("condition", ["False", "0", "''", "not 5"])
def test_while_false_prunes_body_and_preserves_following_code(condition):
    result = optimized(build(f"while {condition}:\n    print(7)\nprint(9)"))
    printed, = [item for item in instructions(result.entry) if item.op == Op.CALL_BUILTIN]
    assert printed.operands[1] == Constant(9)
    assert result.optimization.unreachable_blocks_removed == 1


def test_while_true_keeps_back_edge_and_drops_code_after_infinite_loop():
    result = optimized(build("while True:\n    print(7)\nprint(9)"))
    entry, test, body = result.entry.blocks
    assert entry.instructions[-1].operands == (test.label,)
    assert test.instructions[-1].operands == (body.label,)
    assert test.instructions[-1].meter == MeterEvent(Op.BRANCH, (Constant(True),))
    assert body.instructions[-1].operands == (test.label,)
    assert Op.HALT not in operations(result.entry)
    assert result.optimization.unreachable_blocks_removed == 1


def test_nested_branches_remove_only_unreachable_targets_and_keep_recursion():
    result = optimized(build(
        "print(f(2))\n"
        "def f(n):\n"
        "    if n == 0:\n"
        "        return 1\n"
        "    if True:\n"
        "        return n * f(n - 1)\n"
        "    else:\n"
        "        print(99)"
    ))
    function, = result.functions
    module_call, = [item for item in instructions(result.entry) if item.op == Op.CALL]
    recursive, = [item for item in instructions(function) if item.op == Op.CALL]
    assert module_call.operands[0] == recursive.operands[0]
    assert recursive.operands[0].symbol_id == function.symbol_id
    assert Op.CALL_BUILTIN not in operations(function)
    assert Op.BRANCH in operations(function)
    assert all(
        target in {block.label for block in function.blocks}
        for item in instructions(function)
        for target in item.operands if isinstance(target, Label)
    )


def test_iterator_edges_mutations_and_list_references_remain_intact():
    original = build(
        "items = [1, 2]\n"
        "alias = items\n"
        "for item in items:\n"
        "    alias[1] = item\n"
        "    print(items[1])"
    )
    result = optimized(original)
    preserved_ops = {
        Op.BUILD_LIST, Op.LOAD_GLOBAL, Op.STORE_GLOBAL, Op.GET_ITER, Op.ITER_NEXT,
        Op.GET_ITEM, Op.SET_ITEM, Op.CALL_BUILTIN,
    }
    before = [item for item in instructions(original.entry) if item.op in preserved_ops]
    after = [item for item in instructions(result.entry) if item.op in preserved_ops]
    assert [item.op for item in after] == [item.op for item in before]
    assert [item.span for item in after] == [item.span for item in before]
    iterator, = [item for item in after if item.op == Op.ITER_NEXT]
    labels = {block.label for block in result.entry.blocks}
    assert set(iterator.operands[1:]) <= labels
    build_list, = [item for item in after if item.op == Op.BUILD_LIST]
    assert build_list.operands == (Constant(1), Constant(2))
    original_store, alias_store, *_ = [item for item in after if item.op == Op.STORE_GLOBAL]
    assert original_store.operands[1] == build_list.destination
    alias_load = next(item for item in after if item.destination == alias_store.operands[1])
    assert alias_load.op == Op.LOAD_GLOBAL and alias_load.operands[0] == original_store.operands[0]


def test_temp_fact_is_killed_when_reassigned_to_an_unknown_result_in_same_block():
    program = build("print()")
    entry = program.entry
    block, = entry.blocks
    site = block.instructions[0].span
    sink = block.instructions[0].operands[0]
    temporary = Temporary(0)
    redefined = replace(block, instructions=(
        Instruction(Op.CONST, temporary, (Constant(False),), site),
        Instruction(Op.CALL_BUILTIN, temporary, (sink,), site),
        Instruction(Op.NOT, Temporary(1), (temporary,), site),
        Instruction(Op.CALL_BUILTIN, Temporary(2), (sink, Temporary(1)), site),
        block.instructions[-1],
    ))
    result = optimized(replace(program, entry=replace(entry, blocks=(redefined,))))
    assert operations(result.entry) == [Op.CONST, Op.CALL_BUILTIN, Op.NOT, Op.CALL_BUILTIN, Op.HALT]
    assert instructions(result.entry)[2].operands == (temporary,)


def test_unused_copy_and_its_input_are_removed_transitively_without_losing_charges():
    program = build("print()")
    block, = program.entry.blocks
    site = block.instructions[0].span
    printed = block.instructions[0]
    copy_chain = replace(block, instructions=(
        printed,
        Instruction(Op.COPY, Temporary(1), (printed.destination,), site),
        Instruction(Op.COPY, Temporary(2), (Temporary(1),), site),
        block.instructions[-1],
    ))
    result = optimized(replace(program, entry=replace(program.entry, blocks=(copy_chain,))))
    call, copy_one, copy_two, halt = instructions(result.entry)
    assert strip_metadata(call) == printed and halt.op == Op.HALT
    assert copy_one.op == copy_two.op == Op.CHARGE
    assert copy_one.meter == copy_two.meter == MeterEvent(Op.COPY)
    assert result.optimization.dead_instructions_removed == 2


def test_unreachable_blocks_after_return_are_removed_without_erasing_function_unit():
    result = optimized(build("def f():\n    return 1\n    print(2)"))
    function, = result.functions
    assert len(function.blocks) == 1
    assert function.blocks[0].label == function.entry
    assert Op.CALL_BUILTIN not in operations(function)
    assert result.optimization.unreachable_blocks_removed == 1


def test_factorial_program_optimizes_without_losing_recursive_call_loop_or_list_build():
    readme = Path(__file__).resolve().parents[2] / "README.md"
    fence = chr(96) * 3
    source = readme.read_text(encoding="utf-8").split(fence + "python\n", 1)[1].split(fence, 1)[0]
    original = build(source)
    result = optimized(original)
    assert "iter_next" in format_ir(result)
    assert "build_list [3, 4, 5]" in format_ir(result)
    assert Op.CALL in operations(result.functions[0])
    assert Op.MUL in operations(result.functions[0])
    assert "build_list [t0, t1, t2]" in format_ir(original)


def test_retained_folded_value_uses_its_original_charge_when_read_in_next_block():
    program = build("print()")
    entry = program.entry
    first, = entry.blocks
    site = first.instructions[0].span
    end = Label(1, "end")
    result = Temporary(2)
    blocks = (
        replace(first, instructions=(
            Instruction(Op.CONST, Temporary(0), (Constant(3),), site),
            Instruction(Op.CONST, Temporary(1), (Constant(4),), site),
            Instruction(Op.ADD, result, (Temporary(0), Temporary(1)), site),
            Instruction(Op.JUMP, None, (end,), site),
        )),
        BasicBlock(end, (
            replace(first.instructions[0], destination=Temporary(3), operands=(first.instructions[0].operands[0], result)),
            first.instructions[-1],
        )),
    )
    output = optimized(replace(program, entry=replace(entry, blocks=blocks)))
    folded = instructions(output.entry)[2]
    assert folded.op == Op.CONST
    assert folded.operands == (Constant(7),) and folded.destination == result
    assert folded.meter == MeterEvent(Op.ADD, (Constant(3), Constant(4)), Constant(7))
    assert instructions(output.entry)[-2].operands[1:] == (result,)
    assert "# charge add" in format_ir(output, show_metering=True)
