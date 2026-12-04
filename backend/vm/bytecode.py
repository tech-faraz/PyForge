"""PFVM bytecode, listings, and structural verification."""

from collections import deque
from dataclasses import dataclass
from enum import StrEnum

from backend.compiler.diagnostics import Diagnostic, Span
from backend.compiler.ir import Constant, InstructionOrigin, MeterEvent, Op
from backend.compiler.scalar_ops import NUMERIC_UNARY, SCALAR_OPERATIONS


class Opcode(StrEnum):
    CHARGE = "CHARGE"
    PUSH_CONST = "PUSH_CONST"
    LOAD_LOCAL = "LOAD_LOCAL"
    STORE_LOCAL = "STORE_LOCAL"
    LOAD_GLOBAL = "LOAD_GLOBAL"
    STORE_GLOBAL = "STORE_GLOBAL"
    POP = "POP"
    POS = "POS"
    NEG = "NEG"
    NOT = "NOT"
    ADD = "ADD"
    SUB = "SUB"
    MUL = "MUL"
    DIV = "DIV"
    FLOOR_DIV = "FLOOR_DIV"
    MOD = "MOD"
    EQ = "EQ"
    NE = "NE"
    LT = "LT"
    LE = "LE"
    GT = "GT"
    GE = "GE"
    JUMP = "JUMP"
    JUMP_IF_FALSE = "JUMP_IF_FALSE"
    JUMP_IF_TRUE = "JUMP_IF_TRUE"
    BUILD_LIST = "BUILD_LIST"
    GET_ITEM = "GET_ITEM"
    SET_ITEM = "SET_ITEM"
    GET_ITER = "GET_ITER"
    ITER_NEXT = "ITER_NEXT"
    CALL = "CALL"
    CALL_BUILTIN = "CALL_BUILTIN"
    RETURN = "RETURN"
    HALT = "HALT"


SCALAR_OPCODES = {Opcode[op.name]: op for op in SCALAR_OPERATIONS}
UNARY_OPCODES = frozenset(Opcode[op.name] for op in (*NUMERIC_UNARY, Op.NOT))
BUILTIN_ARITIES = {"print": (0, None), "range": (1, 3), "len": (1, 1)}
BytecodeOperand = int | str | Op | MeterEvent


@dataclass(frozen=True, slots=True)
class BytecodeInstruction:
    opcode: Opcode
    operands: tuple[BytecodeOperand, ...]
    span: Span
    origin: InstructionOrigin


@dataclass(frozen=True, slots=True)
class CodeUnit:
    id: int
    name: str
    arity: int
    local_count: int
    entry: int
    instructions: tuple[BytecodeInstruction, ...]
    blocks: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class BytecodeProgram:
    entry: CodeUnit
    functions: tuple[CodeUnit, ...]
    constants: tuple[Constant, ...]
    global_names: tuple[str, ...]


def format_bytecode(program: BytecodeProgram) -> str:
    """Show instructions with resolved addresses and IR provenance."""
    lines = ["constants"]
    lines.extend(f"  {index:04d}  {value.value!r}" for index, value in enumerate(program.constants))
    for unit in (program.entry, *program.functions):
        lines.extend(("", f"{unit.name} (id {unit.id}, arity {unit.arity}, locals {unit.local_count})"))
        labels = {address: name for name, address in unit.blocks}
        for address, instruction in enumerate(unit.instructions):
            if address in labels:
                lines.append(f"{labels[address]}:")
            operands = ", ".join(
                f"{item.op} [retained]" if isinstance(item, MeterEvent) else str(item)
                for item in instruction.operands
            )
            source = instruction.span.start
            origin = instruction.origin
            lines.append(
                f"  {address:04d}  {instruction.opcode:16} {operands:22}"
                f" {source.line}:{source.column}  {origin.block.name}.{origin.index}"
            )
    return "\n".join(lines)


def _index(value: object, limit: int) -> bool:
    return type(value) is int and 0 <= value < limit


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def _target(unit: CodeUnit, address: object) -> bool:
    return _index(address, len(unit.instructions)) and unit.instructions[address].opcode == Opcode.CHARGE


def _valid_charge(event: object) -> bool:
    if isinstance(event, Op):
        return event not in (Op.CHARGE, Op.CONST)
    if not isinstance(event, MeterEvent):
        return False
    if (
        not isinstance(event.op, Op) or not isinstance(event.operands, tuple)
        or not all(isinstance(value, Constant) for value in event.operands)
    ):
        return False
    if event.op == Op.CONST:
        return len(event.operands) == 1 and event.result == event.operands[0]
    if event.op == Op.BRANCH:
        return len(event.operands) == 1 and event.result is None
    if event.op == Op.COPY:
        return not event.operands and event.result is None
    if event.op in SCALAR_OPERATIONS:
        arity = 1 if Opcode[event.op.name] in UNARY_OPCODES else 2
        return len(event.operands) == arity and isinstance(event.result, Constant)
    return False


def _valid_operands(
    program: BytecodeProgram, unit: CodeUnit, functions: dict[int, CodeUnit],
    instruction: BytecodeInstruction,
) -> bool:
    op, args = instruction.opcode, instruction.operands
    if not isinstance(op, Opcode) or not isinstance(args, tuple):
        return False
    match op:
        case Opcode.CHARGE:
            return len(args) == 1 and _valid_charge(args[0])
        case Opcode.PUSH_CONST:
            return len(args) == 1 and _index(args[0], len(program.constants))
        case Opcode.LOAD_LOCAL | Opcode.STORE_LOCAL:
            return len(args) == 1 and _index(args[0], unit.local_count)
        case Opcode.LOAD_GLOBAL | Opcode.STORE_GLOBAL:
            return len(args) == 1 and _index(args[0], len(program.global_names))
        case Opcode.JUMP | Opcode.JUMP_IF_FALSE | Opcode.JUMP_IF_TRUE:
            return len(args) == 1 and _target(unit, args[0])
        case Opcode.ITER_NEXT:
            return len(args) == 2 and _index(args[0], unit.local_count) and _target(unit, args[1])
        case Opcode.BUILD_LIST:
            return len(args) == 1 and _count(args[0])
        case Opcode.CALL:
            return (
                len(args) == 2 and type(args[0]) is int and args[0] in functions
                and _count(args[1]) and args[1] == functions[args[0]].arity
            )
        case Opcode.CALL_BUILTIN:
            if len(args) != 2 or type(args[0]) is not str or args[0] not in BUILTIN_ARITIES or not _count(args[1]):
                return False
            minimum, maximum = BUILTIN_ARITIES[args[0]]
            return args[1] >= minimum and (maximum is None or args[1] <= maximum)
        case Opcode.RETURN:
            return not args and unit is not program.entry
        case Opcode.HALT:
            return not args and unit is program.entry
        case _:
            return not args


def _stack_edges(instruction: BytecodeInstruction, address: int, height: int) -> tuple:
    op, operands = instruction.opcode, instruction.operands
    next_address = address + 1
    if op == Opcode.ITER_NEXT:
        return ((next_address, height + 1), (operands[1], height))
    if op == Opcode.JUMP:
        return ((operands[0], height),)
    if op in (Opcode.JUMP_IF_FALSE, Opcode.JUMP_IF_TRUE):
        return ((next_address, height - 1), (operands[0], height - 1))
    if op in (Opcode.RETURN, Opcode.HALT):
        expected = 1 if op == Opcode.RETURN else 0
        if height != expected:
            raise ValueError(f"{op} requires stack height {expected}, found {height}.")
        return ()

    pops, pushes = 0, 0
    if op in UNARY_OPCODES or op == Opcode.GET_ITER:
        pops, pushes = 1, 1
    elif op in SCALAR_OPCODES or op == Opcode.GET_ITEM:
        pops, pushes = 2, 1
    elif op == Opcode.SET_ITEM:
        pops = 3
    elif op in (Opcode.PUSH_CONST, Opcode.LOAD_LOCAL, Opcode.LOAD_GLOBAL):
        pushes = 1
    elif op in (Opcode.STORE_LOCAL, Opcode.STORE_GLOBAL, Opcode.POP):
        pops = 1
    elif op == Opcode.BUILD_LIST:
        pops, pushes = operands[0], 1
    elif op in (Opcode.CALL, Opcode.CALL_BUILTIN):
        pops, pushes = operands[1], 1
    if height < pops:
        raise ValueError(f"Operand stack underflow at {op}.")
    return ((next_address, height - pops + pushes),)


def validate_bytecode(program: BytecodeProgram) -> tuple[Diagnostic, ...]:
    """Check units, operands, branch targets, and reachable stack heights."""
    def invalid(message: str, span: Span | None = None) -> tuple[Diagnostic, ...]:
        return (Diagnostic("codegen", "error", "CODEGEN_INVALID_BYTECODE", message, span),)

    functions = {function.id: function for function in program.functions}
    if (
        len(functions) != len(program.functions) or not all(_count(key) for key in functions)
        or program.entry.id != -1 or program.entry.arity != 0
    ):
        return invalid("Invalid or duplicate code unit ID, or invalid module signature.")
    if not all(isinstance(value, Constant) for value in program.constants):
        return invalid("The constant pool contains an invalid value.")
    for unit in (program.entry, *program.functions):
        starts = (unit.entry, *(address for _, address in unit.blocks))
        if not _count(unit.arity) or not _count(unit.local_count) or unit.arity > unit.local_count:
            return invalid(f"Invalid local slots or arity in {unit.name}.")
        if not all(_target(unit, address) for address in starts):
            return invalid(f"An entry or block target in {unit.name} is not a charged instruction.")
        for address, instruction in enumerate(unit.instructions):
            if not _valid_operands(program, unit, functions, instruction):
                return invalid(f"Invalid operands for {instruction.opcode} at {unit.name}@{address}.", instruction.span)

        pending = deque((address, 0) for address in starts)
        heights: dict[int, int] = {}
        while pending:
            address, height = pending.popleft()
            if address in heights:
                if height != heights[address]:
                    return invalid(f"Inconsistent stack height at {unit.name}@{address}.", unit.instructions[address].span)
                continue
            heights[address] = height
            instruction = unit.instructions[address]
            try:
                edges = _stack_edges(instruction, address, height)
            except ValueError as error:
                return invalid(str(error), instruction.span)
            for target, next_height in edges:
                if next_height < 0:
                    return invalid(f"Operand stack underflow at {instruction.opcode}.", instruction.span)
                if not _index(target, len(unit.instructions)):
                    return invalid(f"Control flow falls past {unit.name}@{address}.", instruction.span)
                pending.append((target, next_height))
    return ()
