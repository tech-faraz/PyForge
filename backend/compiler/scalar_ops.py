"""Scalar operations shared by constant folding and PFVM execution."""

import operator

from .ir import Op

NUMERIC_BINARY = {
    Op.ADD: operator.add, Op.SUB: operator.sub, Op.MUL: operator.mul,
    Op.DIV: operator.truediv, Op.FLOOR_DIV: operator.floordiv, Op.MOD: operator.mod,
}
NUMERIC_UNARY = {Op.POS: operator.pos, Op.NEG: operator.neg}
EQUALITY = {Op.EQ: operator.eq, Op.NE: operator.ne}
ORDERING = {Op.LT: operator.lt, Op.LE: operator.le, Op.GT: operator.gt, Op.GE: operator.ge}
SCALAR_OPERATIONS = frozenset(NUMERIC_BINARY | NUMERIC_UNARY | EQUALITY | ORDERING) | {Op.NOT}


def scalar_operation(op: Op, operands: tuple) -> int | float | str | bool:
    """Apply a PyForge operation to immutable scalar operands."""
    if op == Op.NOT:
        return not operands[0]
    if op in NUMERIC_UNARY:
        value, = operands
        if isinstance(value, (int, float)):
            return NUMERIC_UNARY[op](value)
        raise TypeError(f"Unary {op} requires a number.")

    left, right = operands
    numeric = isinstance(left, (int, float)) and isinstance(right, (int, float))
    strings = isinstance(left, str) and isinstance(right, str)
    if op in EQUALITY:
        return EQUALITY[op](left, right)
    if op in ORDERING and (numeric or strings):
        return ORDERING[op](left, right)
    if op in NUMERIC_BINARY and numeric:
        return NUMERIC_BINARY[op](left, right)
    if op == Op.ADD and strings:
        return left + right
    raise TypeError(f"Operator {op} has incompatible operands.")
