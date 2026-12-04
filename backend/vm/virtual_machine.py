"""Execute verified stack bytecode in an isolated PyForge virtual machine."""

import math
from collections.abc import Iterator
from dataclasses import dataclass, field, fields
from typing import Literal

from backend.compiler.diagnostics import Diagnostic
from backend.compiler.ir import MeterEvent, Op
from backend.compiler.scalar_ops import scalar_operation

from .bytecode import (
    SCALAR_OPCODES,
    UNARY_OPCODES,
    BytecodeInstruction,
    BytecodeProgram,
    CodeUnit,
    Opcode,
    validate_bytecode,
)


@dataclass(frozen=True, slots=True)
class ExecutionLimits:
    instruction_budget: int = 100_000
    call_depth: int = 128
    output_bytes: int = 64_000
    work_budget: int = 1_000_000
    max_integer_bits: int = 4096
    max_string_length: int = 256_000
    max_list_length: int = 10_000
    max_value_depth: int = 128

    def __post_init__(self) -> None:
        for member in fields(self):
            value = getattr(self, member.name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{member.name} must be a nonnegative integer.")


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    status: Literal["completed", "failed"]
    stdout: str
    diagnostics: tuple[Diagnostic, ...]
    instructions_executed: int
    work_used: int
    return_value: None = None  # The module entry finishes with HALT.


class _Fault(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class _Iterator:
    values: Iterator
    work: int


@dataclass(slots=True)
class _Frame:
    unit: CodeUnit
    slots: dict[int, object] = field(default_factory=dict)
    stack: list = field(default_factory=list)
    ip: int = field(init=False)

    def __post_init__(self) -> None:
        self.ip = self.unit.entry


_QUOTES = str.maketrans({"\\": "\\\\", "'": "\\'", "\t": "\\t", "\r": "\\r", "\n": "\\n"})
_MUL_DIV = frozenset({Op.MUL, Op.DIV, Op.FLOOR_DIV, Op.MOD})


def execute(program: BytecodeProgram, limits: ExecutionLimits | None = None) -> ExecutionResult:
    """Verify and run a program with fresh frames, globals, and output."""
    errors = validate_bytecode(program)
    if errors:
        first = errors[0]
        diagnostic = Diagnostic("runtime", "error", "RUN_INVALID_BYTECODE", first.message, first.span)
        return ExecutionResult("failed", "", (diagnostic,), 0, 0)
    return _Run(program, limits if limits is not None else ExecutionLimits()).run()


def _range_length(value: range) -> int:
    distance = value.stop - value.start if value.step > 0 else value.start - value.stop
    return 0 if distance <= 0 else 1 + (distance - 1) // abs(value.step)


def _weight(value: object) -> int:
    if type(value) is int:
        return 1 + value.bit_length() // 32
    if isinstance(value, str):
        return 1 + len(value)
    if isinstance(value, range):
        return _weight(value.start) + _weight(value.stop) + _weight(value.step)
    return 1


def _pop_arguments(stack: list, count: int) -> list:
    if not count:
        return []
    arguments = stack[-count:]
    del stack[-count:]
    return arguments


class _Run:
    def __init__(self, program: BytecodeProgram, limits: ExecutionLimits) -> None:
        self.program = program
        self.limits = limits
        self.functions = {function.id: function for function in program.functions}
        self.frames = [_Frame(program.entry)]
        self.globals: dict[int, object] = {}
        self.output: list[str] = []
        self.output_bytes = 0
        self.instructions = 0
        self.work = 0

    def run(self) -> ExecutionResult:
        try:
            while self.frames:
                frame = self.frames[-1]
                instruction = frame.unit.instructions[frame.ip]
                frame.ip += 1
                self.dispatch(frame, instruction)
        except _Fault as error:
            diagnostic = Diagnostic("runtime", "error", error.code, str(error), instruction.span)
            return ExecutionResult("failed", "".join(self.output), (diagnostic,), self.instructions, self.work)
        return ExecutionResult("completed", "".join(self.output), (), self.instructions, self.work)

    def charge(self, event: Op | MeterEvent) -> None:
        if self.instructions >= self.limits.instruction_budget:
            raise _Fault("RUN_BUDGET_EXCEEDED", "Instruction budget exceeded.")
        self.instructions += 1
        if isinstance(event, MeterEvent):
            if event.op not in (Op.CONST, Op.COPY, Op.BRANCH):
                self.scalar_work(event.op, tuple(value.value for value in event.operands))
            if event.result is not None:
                self.check_value(event.result.value)

    def spend(self, units: int) -> None:
        if self.work + units > self.limits.work_budget:
            raise _Fault("RUN_WORK_LIMIT", "Work budget exceeded.")
        self.work += units

    def scalar_work(self, op: Op, operands: tuple) -> None:
        if op == Op.NOT:
            return
        weights = tuple(map(_weight, operands))
        if op in _MUL_DIV and all(type(value) is int for value in operands):
            self.spend(weights[0] * weights[1])
        else:
            self.spend(sum(weights))

    def check_length(self, length: int, maximum: int, kind: str) -> None:
        if length > maximum:
            raise _Fault("RUN_VALUE_LIMIT", f"{kind} exceeds the limit of {maximum}.")

    def check_value(self, value: object) -> None:
        if type(value) is int:
            self.check_length(value.bit_length(), self.limits.max_integer_bits, "Integer bit length")
        elif isinstance(value, float) and not math.isfinite(value):
            raise _Fault("RUN_NONFINITE_FLOAT", "Numeric operation produced a nonfinite float.")
        elif isinstance(value, str):
            self.check_length(len(value), self.limits.max_string_length, "String length")
        elif isinstance(value, list):
            self.check_length(len(value), self.limits.max_list_length, "List length")

    def allocate_list(self, length: int) -> None:
        self.check_length(length, self.limits.max_list_length, "List length")
        self.spend(1 + length)

    def dispatch(self, frame: _Frame, instruction: BytecodeInstruction) -> None:
        op, operands, stack = instruction.opcode, instruction.operands, frame.stack
        if op in SCALAR_OPCODES:
            count = 1 if op in UNARY_OPCODES else 2
            stack.append(self.operation(SCALAR_OPCODES[op], tuple(_pop_arguments(stack, count))))
            return
        match op:
            case Opcode.CHARGE:
                self.charge(operands[0])
            case Opcode.PUSH_CONST:
                value = self.program.constants[operands[0]].value
                self.check_value(value)
                stack.append(value)
            case Opcode.LOAD_LOCAL | Opcode.LOAD_GLOBAL:
                slots = frame.slots if op == Opcode.LOAD_LOCAL else self.globals
                slot = operands[0]
                if slot not in slots:
                    if op == Opcode.LOAD_GLOBAL:
                        name = self.program.global_names[slot]
                        raise _Fault("RUN_UNINITIALIZED_GLOBAL", f"Global {name!r} has not been initialized.")
                    raise _Fault("RUN_UNINITIALIZED_LOCAL", "Local slot has not been initialized.")
                stack.append(slots[slot])
            case Opcode.STORE_LOCAL | Opcode.STORE_GLOBAL:
                slots = frame.slots if op == Opcode.STORE_LOCAL else self.globals
                slots[operands[0]] = stack.pop()
            case Opcode.POP:
                stack.pop()
            case Opcode.JUMP:
                frame.ip = operands[0]
            case Opcode.JUMP_IF_FALSE | Opcode.JUMP_IF_TRUE:
                if bool(stack.pop()) == (op == Opcode.JUMP_IF_TRUE):
                    frame.ip = operands[0]
            case Opcode.CALL:
                if len(self.frames) - 1 >= self.limits.call_depth:
                    raise _Fault("RUN_CALL_DEPTH", "Call depth limit exceeded.")
                function, count = operands
                self.spend(1 + count)
                arguments = _pop_arguments(stack, count)
                self.frames.append(_Frame(self.functions[function], dict(enumerate(arguments))))
            case Opcode.CALL_BUILTIN:
                name, count = operands
                self.spend(1 + count)
                stack.append(self.builtin(name, _pop_arguments(stack, count)))
            case Opcode.RETURN:
                result = stack.pop()
                self.frames.pop()
                self.frames[-1].stack.append(result)
            case Opcode.HALT:
                self.frames.pop()
            case Opcode.BUILD_LIST:
                count = operands[0]
                self.allocate_list(count)
                stack.append(_pop_arguments(stack, count))
            case Opcode.GET_ITEM:
                index, container = stack.pop(), stack.pop()
                index = self.index(container, index)
                stack.append(container[index])
            case Opcode.SET_ITEM:
                value, index, container = stack.pop(), stack.pop(), stack.pop()
                if not isinstance(container, list):
                    raise _Fault("RUN_INDEX_ASSIGNMENT", "Indexed assignment requires a list.")
                container[self.index(container, index)] = value
            case Opcode.GET_ITER:
                value = stack.pop()
                if not isinstance(value, (list, str, range)):
                    raise _Fault("RUN_NOT_ITERABLE", "For requires a list, string, or range.")
                work = _weight(value) if isinstance(value, range) else 1
                self.spend(work)
                stack.append(_Iterator(iter(value), work))
            case Opcode.ITER_NEXT:
                iterator = frame.slots.get(operands[0])
                if not isinstance(iterator, _Iterator):
                    raise _Fault("RUN_INVALID_BYTECODE", "Iterator slot has not been initialized.")
                self.spend(iterator.work)
                try:
                    stack.append(next(iterator.values))
                except StopIteration:
                    frame.ip = operands[1]

    def operation(self, op: Op, operands: tuple) -> object:
        if op == Op.ADD and all(isinstance(value, list) for value in operands):
            left, right = operands
            self.allocate_list(len(left) + len(right))
            return left + right
        if op in (Op.EQ, Op.NE) and any(isinstance(value, (list, range)) for value in operands):
            equal = self.equal(*operands)
            return equal if op == Op.EQ else not equal

        self.scalar_work(op, operands)
        if op == Op.ADD and all(isinstance(value, str) for value in operands):
            self.check_length(sum(map(len, operands)), self.limits.max_string_length, "String length")
        try:
            result = scalar_operation(op, operands)
        except ZeroDivisionError:
            raise _Fault("RUN_DIVISION_BY_ZERO", "Division by zero.") from None
        except OverflowError:
            raise _Fault("RUN_NONFINITE_FLOAT", "Numeric operation produced a nonfinite float.") from None
        except TypeError as error:
            raise _Fault("RUN_OPERAND_TYPE", str(error)) from None
        self.check_value(result)
        return result

    def index(self, container: object, index: object) -> int:
        if not isinstance(container, (list, str, range)):
            raise _Fault("RUN_NOT_INDEXABLE", "Indexing requires a list, string, or range.")
        if type(index) is not int:
            raise _Fault("RUN_INDEX_TYPE", "An index must be an integer. Booleans are excluded.")
        if isinstance(container, range):
            self.spend(_weight(container) * _weight(index))
            length = _range_length(container)
        else:
            length = len(container)
        if not 0 <= index < length:
            raise _Fault("RUN_INDEX_BOUNDS", "Index is outside the sequence bounds.")
        return index

    def builtin(self, name: str, arguments: list) -> object:
        if name == "print":
            self.print_line(arguments)
            return None
        if name == "range":
            if any(type(argument) is not int for argument in arguments):
                raise _Fault("RUN_ARGUMENT_TYPE", "range() arguments must be integers. Booleans are excluded.")
            if len(arguments) == 3 and arguments[2] == 0:
                raise _Fault("RUN_RANGE_STEP", "range() step cannot be zero.")
            self.spend(sum(map(_weight, arguments)))
            return range(*arguments)

        value = arguments[0]
        if isinstance(value, range):
            self.spend(_weight(value))
            length = _range_length(value)
            self.check_value(length)
            return length
        if isinstance(value, (str, list)):
            length = len(value)
            self.check_value(length)
            return length
        raise _Fault("RUN_ARGUMENT_TYPE", "len() requires a list, string, or range.")

    def equal(self, left: object, right: object) -> bool:
        # Cursors visit one pair at a time and track only the active ancestry.
        active: set[tuple[int, int]] = set()
        cursors = [(None, iter(((left, right),)))]
        while cursors:
            pair, cursor = cursors[-1]
            try:
                first, second = next(cursor)
            except StopIteration:
                cursors.pop()
                if pair is not None:
                    active.remove(pair)
                continue
            self.spend(1)
            if isinstance(first, list) and isinstance(second, list):
                if len(first) != len(second):
                    return False
                current = (id(first), id(second))
                if current not in active:
                    self.check_length(len(active) + 1, self.limits.max_value_depth, "List traversal depth")
                    active.add(current)
                    cursors.append((current, iter(zip(first, second))))
            elif isinstance(first, list) or isinstance(second, list):
                return False
            else:
                self.scalar_work(Op.EQ, (first, second))
                if not scalar_operation(Op.EQ, (first, second)):
                    return False
        return True

    def print_line(self, arguments: list) -> None:
        parts = []
        size = self.output_bytes

        def append(piece: str) -> None:
            nonlocal size
            size += len(piece.encode("utf-8", errors="surrogatepass"))
            if size > self.limits.output_bytes:
                raise _Fault("RUN_OUTPUT_LIMIT", "Output byte limit exceeded.")
            parts.append(piece)

        for index, value in enumerate(arguments):
            if index:
                append(" ")
            for piece in self.format_value(value):
                append(piece)
        append("\n")
        self.output.append("".join(parts))
        self.output_bytes = size

    def format_value(self, value: object) -> Iterator[str]:
        # Walk lists with explicit frames so cyclic and deeply nested values
        # never use Python recursion. The list itself stays live in each frame.
        frames: list[tuple[list, Iterator]] = []
        active: set[int] = set()
        while True:
            self.spend(_weight(value))
            if isinstance(value, list):
                identity = id(value)
                if identity in active:
                    yield "[...]"
                else:
                    self.check_length(len(frames) + 1, self.limits.max_value_depth, "List traversal depth")
                    yield "["
                    if value:
                        active.add(identity)
                        cursor = iter(value)
                        frames.append((value, cursor))
                        value = next(cursor)
                        continue
                    yield "]"
            elif isinstance(value, str) and frames:
                yield "'" + value.translate(_QUOTES) + "'"
            elif isinstance(value, range):
                yield f"range({self.decimal(value.start)}, {self.decimal(value.stop)}, {self.decimal(value.step)})"
            elif type(value) is int:
                yield self.decimal(value)
            else:
                yield str(value)

            while frames:
                parent, cursor = frames[-1]
                try:
                    value = next(cursor)
                except StopIteration:
                    frames.pop()
                    active.remove(id(parent))
                    yield "]"
                else:
                    yield ", "
                    break
            else:
                return

    def decimal(self, value: int) -> str:
        try:
            return str(value)
        except ValueError:
            # A caller can configure a value limit above the host's default
            # decimal conversion threshold. Convert without changing it.
            magnitude = abs(value)
            parts = []
            while magnitude:
                self.spend(_weight(magnitude))
                magnitude, chunk = divmod(magnitude, 1_000_000_000)
                parts.append(f"{chunk:09d}")
            digits = parts.pop().lstrip("0") + "".join(reversed(parts))
            return ("-" if value < 0 else "") + digits
