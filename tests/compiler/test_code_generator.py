from dataclasses import replace

import pytest

from backend.compiler.code_generator import generate_bytecode
from backend.compiler.ir import InstructionOrigin, Label, MeterEvent, Op
from backend.compiler.ir_generator import generate_ir
from backend.compiler.lexer import lex
from backend.compiler.optimizer import optimize
from backend.compiler.parser import parse
from backend.compiler.semantic import analyze
from backend.vm.bytecode import Opcode, format_bytecode, validate_bytecode
from backend.vm.virtual_machine import execute


def artifact(result):
    assert not result.diagnostics, result.diagnostics
    assert result.artifact is not None
    return result.artifact


def ir_for(source):
    tree = artifact(parse(artifact(lex(source))))
    return artifact(generate_ir(tree, artifact(analyze(tree))))


def code_for(source):
    return artifact(generate_bytecode(ir_for(source)))


def test_global_and_local_slots_differ_and_parameters_start_at_zero():
    code = code_for("x = 1\nprint(f(8, 3))\ndef f(x, y):\n    x = x - y\n    return x")
    function, = code.functions
    assert code.global_names == ("x",) and code.entry.id != function.id
    assert function.arity == 2
    assert function.instructions[1].opcode == Opcode.LOAD_LOCAL
    assert function.instructions[1].operands == (0,)
    local_slots = [
        item.operands[0] for item in function.instructions
        if item.opcode in (Opcode.LOAD_LOCAL, Opcode.STORE_LOCAL)
    ]
    assert 1 in local_slots
    assert max(local_slots) < function.local_count
    assert not any(item.opcode == Opcode.LOAD_GLOBAL for item in function.instructions)
    call, = [item for item in code.entry.instructions if item.opcode == Opcode.CALL]
    assert call.operands == (function.id, 2)


def test_pool_preserves_constant_types_and_signed_zero():
    source = "print(True, 1, 1.0, 0.0, -0.0, True)"
    code = artifact(generate_bytecode(artifact(optimize(ir_for(source)))))
    assert [(type(value.value), repr(value.value)) for value in code.constants] == [
        (bool, "True"), (int, "1"), (float, "1.0"), (float, "0.0"), (float, "-0.0"),
    ]


def test_every_ir_instruction_has_a_source_mapped_charge_and_bytecode_provenance():
    original = ir_for("print(2 + 3)\nif False:\n    print(0)")
    optimized = artifact(optimize(original))
    for program in (original, optimized):
        result = artifact(generate_bytecode(program))
        original_instructions = {
            InstructionOrigin(block.label, index): item
            for block in original.entry.blocks for index, item in enumerate(block.instructions)
        }
        targets = tuple((item.origin, item.span) for item in result.entry.instructions if item.opcode == Opcode.CHARGE)
        rewritten = [
            item.origin or InstructionOrigin(block.label, index)
            for block in program.entry.blocks for index, item in enumerate(block.instructions)
        ]
        assert [origin for origin, span in targets] == rewritten
        for instruction in result.entry.instructions:
            assert original_instructions[instruction.origin].span == instruction.span
    assert original.optimization is None
    assert any(item.op == Op.ADD for block in original.entry.blocks for item in block.instructions)


@pytest.mark.parametrize("enabled", [False, True])
def test_forward_jumps_and_iterator_exhaustion_resolve_to_charged_unit_addresses(enabled):
    program = ir_for("for x in range(3):\n    if x:\n        print(x)\nprint(0)")
    code = artifact(generate_bytecode(artifact(optimize(program, enabled=enabled))))
    unit = code.entry
    labels = dict(unit.blocks)
    advance_address, = [address for address, item in enumerate(unit.instructions) if item.opcode == Opcode.ITER_NEXT]
    advance = unit.instructions[advance_address]
    assert advance.operands[1] == next(address for name, address in labels.items() if name.startswith("for_end"))
    assert unit.instructions[advance_address + 1].opcode == Opcode.STORE_LOCAL
    jump = unit.instructions[advance_address + 2]
    assert jump.opcode == Opcode.JUMP
    assert jump.operands[0] == next(address for name, address in labels.items() if name.startswith("for_body"))
    assert validate_bytecode(code) == ()


def test_listing_displays_resolved_addresses_spans_constants_and_origins():
    code = code_for("print(7)")
    lines = format_bytecode(code).splitlines()
    assert lines[:2] == ["constants", "  0000  7"]
    assert any("0000  CHARGE" in line and "1:7" in line and "entry_0.0" in line for line in lines)
    assert any("CALL_BUILTIN" in line and "print, 1" in line for line in lines)


def test_optimizer_meter_becomes_charge_without_double_charging_the_replacement():
    result = artifact(generate_bytecode(artifact(optimize(ir_for("print(3 + 4)")))))
    charges = [item.operands[0] for item in result.entry.instructions if item.opcode == Opcode.CHARGE]
    adds = [charge for charge in charges if isinstance(charge, MeterEvent) and charge.op == Op.ADD]
    assert len(adds) == 1
    assert adds[0].result.value == 7
    assert not any(item.opcode == Opcode.ADD for item in result.entry.instructions)
    assert len(charges) == 5


def test_codegen_reports_a_missing_label_at_its_source_span():
    ir = ir_for("while 1:\n    print(2)")
    entry = ir.entry
    first, *other = entry.blocks
    jump = replace(first.instructions[-1], operands=(Label(999, "unknown"),))
    altered = replace(ir, entry=replace(entry, blocks=(replace(first, instructions=(jump,)), *other)))
    result = generate_bytecode(altered)
    assert result.artifact is None
    error, = result.diagnostics
    assert error.code == "CODEGEN_INVALID_IR" and error.span == jump.span


@pytest.mark.parametrize(
    ("op", "args", "message"),
    [
        (Opcode.POP, (), "underflow"),
        (Opcode.JUMP, (99,), "Invalid operands"),
        (Opcode.JUMP, (1,), "Invalid operands"),
        (Opcode.CALL, (123, 0), "Invalid operands"),
        (Opcode.CALL_BUILTIN, ("range", 0), "Invalid operands"),
        (Opcode.CHARGE, (Op.CONST,), "Invalid operands"),
        (Opcode.CHARGE, (MeterEvent("add"),), "Invalid operands"),
        (Opcode.LOAD_GLOBAL, (0,), "Invalid operands"),
        (Opcode.PUSH_CONST, (99,), "Invalid operands"),
        (Opcode.LOAD_LOCAL, (99,), "Invalid operands"),
        (Opcode.PUSH_CONST, (0,), "falls past"),
    ],
)
def test_invalid_bytecode_is_rejected_before_execution(op, args, message):
    original = code_for("3")
    unit = original.entry
    charge, push, *_ = unit.instructions
    mutated = replace(original, entry=replace(unit, instructions=(charge, replace(push, opcode=op, operands=args))))
    error, = validate_bytecode(mutated)
    assert message in error.message
    runtime_error, = execute(mutated).diagnostics
    assert runtime_error.code == "RUN_INVALID_BYTECODE"
    assert runtime_error.span == error.span


def test_verifier_rejects_invalid_stack_height_at_block_entry():
    original = code_for("if 1:\n    print(2)")
    unit = original.entry
    target = unit.blocks[1][1]
    charge, push, *_ = unit.instructions
    altered = (
        charge,
        push,
        replace(push, opcode=Opcode.JUMP, operands=(3,)),
        unit.instructions[target],
        replace(push, opcode=Opcode.HALT, operands=()),
    )
    program = replace(original, entry=replace(unit, instructions=altered, blocks=(("entry", 0), ("next", 3))))
    error, = validate_bytecode(program)
    assert "Inconsistent stack height" in error.message or "requires stack height" in error.message


def test_verifier_rejects_duplicate_function_ids():
    original = code_for("def f():\n    return 1")
    function, = original.functions
    error, = validate_bytecode(replace(original, functions=(function, function)))
    assert "duplicate" in error.message
