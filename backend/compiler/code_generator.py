"""Translate PyForge three-address code to verified PFVM bytecode."""

from backend.vm.bytecode import (
    BytecodeInstruction,
    BytecodeOperand,
    BytecodeProgram,
    CodeUnit,
    Opcode,
    validate_bytecode,
)

from .diagnostics import Diagnostic, PhaseResult, Span
from .ir import (
    TERMINATORS,
    Binding,
    Callee,
    CodeUnit as IRUnit,
    Constant,
    Instruction,
    InstructionOrigin,
    IRProgram,
    Label,
    MeterEvent,
    Op,
    Operand,
    Temporary,
)
from .scalar_ops import SCALAR_OPERATIONS


class _LoweringError(Exception):
    def __init__(self, message: str, span: Span | None = None) -> None:
        super().__init__(message)
        self.diagnostic = Diagnostic("codegen", "error", "CODEGEN_INVALID_IR", message, span)


def generate_bytecode(program: IRProgram) -> PhaseResult[BytecodeProgram]:
    """Lower either flavor of IR without altering it."""
    constants: dict[Constant, int] = {}
    globals_ = {binding: slot for slot, binding in enumerate(program.global_bindings)}
    try:
        entry = _lower_unit(program.entry, globals_, constants)
        functions = tuple(_lower_unit(unit, globals_, constants) for unit in program.functions)
    except _LoweringError as error:
        return PhaseResult(None, (error.diagnostic,))
    bytecode = BytecodeProgram(
        entry, functions, tuple(constants), tuple(binding.name for binding in program.global_bindings),
    )
    diagnostics = validate_bytecode(bytecode)
    return PhaseResult(None, diagnostics) if diagnostics else PhaseResult(bytecode)


_InstructionDraft = tuple[Opcode, tuple[BytecodeOperand | Label, ...], Span, InstructionOrigin]


def _lower_unit(
    unit: IRUnit, globals_: dict[Binding, int], constants: dict[Constant, int],
) -> CodeUnit:
    bindings = dict.fromkeys((*unit.parameters, *unit.local_bindings))
    locals_ = {binding: index for index, binding in enumerate(bindings)}
    temporaries: dict[Temporary, int] = {}
    addresses: dict[Label, int] = {}
    drafts: list[_InstructionDraft] = []

    for block in unit.blocks:
        if (
            block.label in addresses or not block.instructions
            or block.instructions[-1].op not in TERMINATORS
            or any(instruction.op in TERMINATORS for instruction in block.instructions[:-1])
        ):
            raise _LoweringError(f"Invalid basic block {block.label.name!r}.")
        addresses[block.label] = len(drafts)
        for index, instruction in enumerate(block.instructions):
            origin = instruction.origin or InstructionOrigin(block.label, index)
            try:
                _lower_instruction(instruction, origin, drafts, locals_, globals_, temporaries, constants)
            except (KeyError, IndexError, TypeError, ValueError) as error:
                raise _LoweringError(f"Invalid operands for IR instruction {instruction.op}.", instruction.span) from error

    if unit.entry not in addresses:
        raise _LoweringError(f"Missing entry block in {unit.name!r}.")
    output = []
    for opcode, operands, span, origin in drafts:
        try:
            resolved = tuple(addresses[value] if isinstance(value, Label) else value for value in operands)
        except KeyError as error:
            raise _LoweringError(f"Unknown branch target in {unit.name!r}.", span) from error
        output.append(BytecodeInstruction(opcode, resolved, span, origin))
    return CodeUnit(
        -1 if unit.symbol_id is None else unit.symbol_id, unit.name, len(unit.parameters),
        len(locals_) + len(temporaries), addresses[unit.entry], tuple(output),
        tuple((label.name, address) for label, address in addresses.items()),
    )


def _lower_instruction(
    instruction: Instruction, origin: InstructionOrigin, drafts: list[_InstructionDraft],
    locals_: dict[Binding, int], globals_: dict[Binding, int],
    temporaries: dict[Temporary, int], constants: dict[Constant, int],
) -> None:
    def emit(opcode: Opcode, *operands: BytecodeOperand | Label) -> None:
        drafts.append((opcode, operands, instruction.span, origin))

    def temp_slot(value: Operand | None) -> int:
        if not isinstance(value, Temporary):
            raise TypeError("Expected a temporary.")
        return temporaries.setdefault(value, len(locals_) + len(temporaries))

    def push(value: Operand) -> None:
        if isinstance(value, Constant):
            emit(Opcode.PUSH_CONST, constants.setdefault(value, len(constants)))
        else:
            emit(Opcode.LOAD_LOCAL, temp_slot(value))

    def save() -> None:
        emit(Opcode.STORE_LOCAL, temp_slot(instruction.destination))

    op, operands = instruction.op, instruction.operands
    if instruction.meter is not None:
        emit(Opcode.CHARGE, instruction.meter)
    elif op == Op.CONST:
        literal, = operands
        if not isinstance(literal, Constant):
            raise TypeError("Expected a literal.")
        emit(Opcode.CHARGE, MeterEvent(Op.CONST, (literal,), literal))
    else:
        emit(Opcode.CHARGE, op)

    if op == Op.CHARGE:
        return
    if op in (Op.CONST, Op.COPY):
        value, = operands
        push(value)
        save()
    elif op in (Op.LOAD_GLOBAL, Op.LOAD_LOCAL):
        binding, = operands
        slots = globals_ if op == Op.LOAD_GLOBAL else locals_
        emit(Opcode[op.name], slots[binding])
        save()
    elif op in (Op.STORE_GLOBAL, Op.STORE_LOCAL):
        binding, value = operands
        slots = globals_ if op == Op.STORE_GLOBAL else locals_
        push(value)
        emit(Opcode[op.name], slots[binding])
    elif op in (Op.CALL, Op.CALL_BUILTIN):
        callee, *args = operands
        if not isinstance(callee, Callee):
            raise TypeError("Expected a callee.")
        for value in args:
            push(value)
        target = callee.symbol_id if op == Op.CALL else callee.name
        emit(Opcode[op.name], target, len(args))
        save()
    elif op == Op.BRANCH:
        test, true_label, false_label = operands
        push(test)
        emit(Opcode.JUMP_IF_FALSE, false_label)
        emit(Opcode.JUMP, true_label)
    elif op == Op.ITER_NEXT:
        iterator, body, exhausted = operands
        emit(Opcode.ITER_NEXT, temp_slot(iterator), exhausted)
        save()
        emit(Opcode.JUMP, body)
    elif op == Op.JUMP:
        label, = operands
        emit(Opcode.JUMP, label)
    elif op in SCALAR_OPERATIONS or op in (Op.BUILD_LIST, Op.GET_ITEM, Op.GET_ITER, Op.SET_ITEM, Op.RETURN, Op.HALT):
        for value in operands:
            push(value)
        bytecode_args = (len(operands),) if op == Op.BUILD_LIST else ()
        emit(Opcode[op.name], *bytecode_args)
        if op not in (Op.SET_ITEM, Op.RETURN, Op.HALT):
            save()
    else:
        raise _LoweringError(f"Unsupported IR instruction {op!r}.", instruction.span)
