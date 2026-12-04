"""Conservative optimizations for PyForge three-address code."""

from collections import Counter, defaultdict, deque
from dataclasses import replace
import math

from .diagnostics import PhaseResult
from .ir import (
    BasicBlock,
    CodeUnit,
    Constant,
    Instruction,
    InstructionOrigin,
    IRProgram,
    Label,
    MeterEvent,
    Op,
    OptimizationSummary,
    Temporary,
)
from .scalar_ops import SCALAR_OPERATIONS, scalar_operation

# These are compiler work limits, independent of the PFVM's per-run limits.
MAX_FOLD_INTEGER_BITS = 2048
MAX_FOLD_STRING_LENGTH = 4096

def optimize(program: IRProgram, *, enabled: bool = True) -> PhaseResult[IRProgram]:
    """Return a separate IR artifact and its optimization summary."""
    if not enabled:
        return PhaseResult(replace(program, optimization=OptimizationSummary(enabled=False)))

    changes: Counter[str] = Counter()
    entry = _optimize_unit(program.entry, changes)
    functions = tuple(_optimize_unit(unit, changes) for unit in program.functions)
    summary = OptimizationSummary(enabled=True, **changes)
    return PhaseResult(replace(program, entry=entry, functions=functions, optimization=summary))


def format_optimization_summary(summary: OptimizationSummary) -> str:
    """Explain the transformations in display order."""
    if not summary.enabled:
        return "Optimization disabled."
    return "\n".join((
        f"Constant operations folded: {summary.constants_folded}",
        f"Constant operands propagated: {summary.operands_propagated}",
        f"Branches simplified: {summary.branches_simplified}",
        f"Dead computations removed: {summary.dead_instructions_removed}",
        f"Unreachable blocks removed: {summary.unreachable_blocks_removed}",
        f"Instructions in unreachable blocks removed: {summary.unreachable_instructions_removed}",
    ))


def _within_fold_limit(value: object) -> bool:
    if isinstance(value, int):
        return value.bit_length() <= MAX_FOLD_INTEGER_BITS
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        return len(value) <= MAX_FOLD_STRING_LENGTH
    return value is None


def _fold(op: Op, operands: tuple[Constant, ...]) -> Constant | None:
    values = tuple(operand.value for operand in operands)
    if not all(_within_fold_limit(value) for value in values):
        return None

    if op == Op.ADD and all(isinstance(value, str) for value in values):
        if sum(map(len, values)) > MAX_FOLD_STRING_LENGTH:
            return None
    try:
        result = scalar_operation(op, values)
    except (ArithmeticError, TypeError):
        return None

    return Constant(result) if _within_fold_limit(result) else None


def _optimize_block(block: BasicBlock, changes: Counter[str]) -> BasicBlock:
    known: dict[Temporary, Constant] = {}
    rewritten = []
    for index, original in enumerate(block.instructions):
        operands = tuple(
            known.get(operand, operand) if isinstance(operand, Temporary) else operand
            for operand in original.operands
        )
        propagated = sum(new != old for new, old in zip(operands, original.operands))
        if propagated:
            changes["operands_propagated"] += propagated
        instruction = replace(
            original, operands=operands, origin=original.origin or InstructionOrigin(block.label, index)
        )
        if instruction.op in SCALAR_OPERATIONS and all(isinstance(value, Constant) for value in operands):
            value = _fold(instruction.op, operands)
            if value is not None:
                meter = instruction.meter or MeterEvent(instruction.op, operands, value)
                instruction = replace(instruction, op=Op.CONST, operands=(value,), meter=meter)
                changes["constants_folded"] += 1
        elif instruction.op == Op.BRANCH and isinstance(operands[0], Constant):
            test, true_label, false_label = operands
            meter = instruction.meter or MeterEvent(Op.BRANCH, (test,))
            target = true_label if bool(test.value) else false_label
            instruction = replace(instruction, op=Op.JUMP, operands=(target,), meter=meter)
            changes["branches_simplified"] += 1

        target = instruction.destination
        if target is not None:
            if instruction.op in (Op.CONST, Op.COPY) and isinstance(instruction.operands[0], Constant):
                known[target] = instruction.operands[0]
            else:
                known.pop(target, None)
        rewritten.append(instruction)
    return replace(block, instructions=tuple(rewritten))


def _optimize_unit(unit: CodeUnit, changes: Counter[str]) -> CodeUnit:
    original = {block.label: block for block in unit.blocks}
    reachable: dict[Label, BasicBlock] = {}
    pending = [unit.entry]
    while pending:
        label = pending.pop()
        if label in reachable:
            continue
        block = _optimize_block(original[label], changes)
        reachable[label] = block
        pending.extend(operand for operand in block.instructions[-1].operands if isinstance(operand, Label))

    kept = []
    for block in unit.blocks:
        if block.label in reachable:
            kept.append(reachable[block.label])
        else:
            changes["unreachable_blocks_removed"] += 1
            changes["unreachable_instructions_removed"] += len(block.instructions)
    return replace(unit, blocks=_remove_unused(tuple(kept), changes))


def _remove_unused(
    blocks: tuple[BasicBlock, ...], changes: Counter[str],
) -> tuple[BasicBlock, ...]:
    # The IR is not SSA. Count uses across the entire reachable unit so a
    # definition is only discarded if none of that temporary's writes are used.
    uses: Counter[Temporary] = Counter()
    candidates: dict[Temporary, list[tuple[int, int]]] = defaultdict(list)
    for block_index, block in enumerate(blocks):
        for index, instruction in enumerate(block.instructions):
            uses.update(operand for operand in instruction.operands if isinstance(operand, Temporary))
            if instruction.op in (Op.CONST, Op.COPY) and instruction.destination is not None:
                candidates[instruction.destination].append((block_index, index))

    unused = deque(temporary for temporary in candidates if not uses[temporary])
    removed: set[tuple[int, int]] = set()
    while unused:
        for location in candidates[unused.popleft()]:
            block_index, index = location
            removed.add(location)
            for operand in blocks[block_index].instructions[index].operands:
                if isinstance(operand, Temporary):
                    uses[operand] -= 1
                    if uses[operand] == 0 and operand in candidates:
                        unused.append(operand)

    if removed:
        changes["dead_instructions_removed"] += len(removed)
    return tuple(
        replace(
            block,
            instructions=tuple(
                _charge_only(instruction) if (block_index, index) in removed else instruction
                for index, instruction in enumerate(block.instructions)
            ),
        )
        for block_index, block in enumerate(blocks)
    )


def _charge_only(instruction: Instruction) -> Instruction:
    meter = instruction.meter
    if meter is None:
        if instruction.op == Op.CONST:
            value, = instruction.operands
            assert isinstance(value, Constant)
            meter = MeterEvent(Op.CONST, (value,), value)
        else:
            # COPY moves an initialized value or reference without allocation.
            meter = MeterEvent(Op.COPY)
    return replace(instruction, op=Op.CHARGE, destination=None, operands=(), meter=meter)
