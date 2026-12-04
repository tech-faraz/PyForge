"""Three-address instructions, code units, and a readable listing for PyForge."""

from dataclasses import dataclass, field
from enum import StrEnum

from .diagnostics import Span
from .symbol_table import ValueType


class Op(StrEnum):
    CONST = "const"
    COPY = "copy"
    CHARGE = "charge"
    LOAD_GLOBAL = "load_global"
    LOAD_LOCAL = "load_local"
    STORE_GLOBAL = "store_global"
    STORE_LOCAL = "store_local"
    POS = "pos"
    NEG = "neg"
    NOT = "not"
    ADD = "add"
    SUB = "sub"
    MUL = "mul"
    DIV = "div"
    FLOOR_DIV = "floor_div"
    MOD = "mod"
    EQ = "eq"
    NE = "ne"
    LT = "lt"
    LE = "le"
    GT = "gt"
    GE = "ge"
    BUILD_LIST = "build_list"
    GET_ITEM = "get_item"
    SET_ITEM = "set_item"
    GET_ITER = "get_iter"
    CALL = "call"
    CALL_BUILTIN = "call_builtin"
    JUMP = "jump"
    BRANCH = "branch"
    ITER_NEXT = "iter_next"
    RETURN = "return"
    HALT = "halt"


TERMINATORS = frozenset({Op.JUMP, Op.BRANCH, Op.ITER_NEXT, Op.RETURN, Op.HALT})
_CONSTANT_TYPES = {
    int: ValueType.INTEGER,
    float: ValueType.FLOAT,
    bool: ValueType.BOOLEAN,
    str: ValueType.STRING,
    type(None): ValueType.NO_VALUE,
}


@dataclass(frozen=True, slots=True, eq=False)
class Constant:
    value: int | float | bool | str | None
    value_type: ValueType = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "value_type", _CONSTANT_TYPES[type(self.value)])

    def _identity(self) -> tuple[ValueType, int | bool | str | None]:
        # The type distinguishes numbers from booleans. Float hex also retains
        # the sign of zero, which is observable when a value is printed.
        value = self.value.hex() if isinstance(self.value, float) else self.value
        return self.value_type, value

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Constant):
            return NotImplemented
        return self._identity() == other._identity()

    def __hash__(self) -> int:
        return hash(self._identity())


@dataclass(frozen=True, slots=True)
class Temporary:
    id: int


@dataclass(frozen=True, slots=True)
class Label:
    id: int
    hint: str

    @property
    def name(self) -> str:
        return f"{self.hint}_{self.id}"


@dataclass(frozen=True, slots=True)
class Binding:
    symbol_id: int
    name: str


@dataclass(frozen=True, slots=True)
class Callee:
    symbol_id: int
    name: str


Operand = Constant | Temporary | Label | Binding | Callee


@dataclass(frozen=True, slots=True)
class InstructionOrigin:
    block: Label
    index: int


@dataclass(frozen=True, slots=True)
class MeterEvent:
    """Original operation whose checks precede the replacement instruction."""

    op: Op
    operands: tuple[Constant, ...] = ()
    result: Constant | None = None


@dataclass(frozen=True, slots=True)
class Instruction:
    op: Op
    destination: Temporary | None
    operands: tuple[Operand, ...]
    span: Span
    origin: InstructionOrigin | None = None
    meter: MeterEvent | None = None


@dataclass(frozen=True, slots=True)
class BasicBlock:
    label: Label
    instructions: tuple[Instruction, ...]


@dataclass(frozen=True, slots=True)
class CodeUnit:
    name: str
    symbol_id: int | None
    parameters: tuple[Binding, ...]
    local_bindings: tuple[Binding, ...]
    entry: Label
    blocks: tuple[BasicBlock, ...]


@dataclass(frozen=True, slots=True)
class OptimizationSummary:
    enabled: bool
    constants_folded: int = 0
    operands_propagated: int = 0
    branches_simplified: int = 0
    dead_instructions_removed: int = 0
    unreachable_blocks_removed: int = 0
    unreachable_instructions_removed: int = 0


@dataclass(frozen=True, slots=True)
class IRProgram:
    entry: CodeUnit
    functions: tuple[CodeUnit, ...]
    global_bindings: tuple[Binding, ...]
    optimization: OptimizationSummary | None = None


def _format_operand(operand: Operand) -> str:
    match operand:
        case Constant(value=value):
            return repr(value)
        case Temporary(id=number):
            return f"t{number}"
        case Label(name=name) | Binding(name=name) | Callee(name=name):
            return name


def _format_instruction(instruction: Instruction, show_metering: bool) -> str:
    if instruction.op == Op.CHARGE:
        assert instruction.meter is not None
        return f"charge {instruction.meter.op}"
    operands = [_format_operand(operand) for operand in instruction.operands]
    args = ", ".join(operands)
    if instruction.op in (Op.CALL, Op.CALL_BUILTIN):
        args = f"{operands[0]}({', '.join(operands[1:])})"
    elif instruction.op == Op.BUILD_LIST:
        args = f"[{args}]"
    text = f"{instruction.op} {args}" if args else str(instruction.op)
    if instruction.destination is not None:
        text = f"{_format_operand(instruction.destination)} = {text}"
    if show_metering and instruction.meter is not None:
        text += f"  # charge {instruction.meter.op}"
    return text


def format_ir(program: IRProgram, *, show_metering: bool = False) -> str:
    """Render three-address code, optionally showing retained budget charges."""
    listings = []
    for unit in (program.entry, *program.functions):
        if unit.symbol_id is None:
            lines = [f"module {unit.name}"]
        else:
            parameters = ", ".join(binding.name for binding in unit.parameters)
            lines = [f"function {unit.name}({parameters})"]
        for block in unit.blocks:
            lines.append(f"{block.label.name}:")
            lines.extend(
                f"    {_format_instruction(instruction, show_metering)}"
                for instruction in block.instructions
                if show_metering or instruction.op != Op.CHARGE
            )
        listings.append("\n".join(lines))
    return "\n\n".join(listings)
