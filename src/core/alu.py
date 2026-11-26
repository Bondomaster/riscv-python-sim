"""RV32I 32-bit Arithmetic Logic Unit (ALU) with exact two's-complement semantics."""

from src.isa.constants import (
    ALU_ADD,
    ALU_AND,
    ALU_OR,
    ALU_SLL,
    ALU_SLT,
    ALU_SLTU,
    ALU_SRA,
    ALU_SRL,
    ALU_SUB,
    ALU_XOR,
    MASK32,
)
from src.isa.decoder import to_signed32, to_unsigned32


def execute_alu(op: str, a: int, b: int) -> int:
    """Computes a 32-bit RV32I ALU operation and returns an unsigned 32-bit bit pattern."""
    ua = to_unsigned32(a)
    ub = to_unsigned32(b)
    shamt = ub & 0x1F  # RV32I uses only the lowest 5 bits for shift amounts

    if op == ALU_ADD:
        return (ua + ub) & MASK32
    if op == ALU_SUB:
        return (ua - ub) & MASK32
    if op == ALU_SLL:
        return (ua << shamt) & MASK32
    if op == ALU_SLT:
        return 1 if to_signed32(ua) < to_signed32(ub) else 0
    if op == ALU_SLTU:
        return 1 if ua < ub else 0
    if op == ALU_XOR:
        return (ua ^ ub) & MASK32
    if op == ALU_SRL:
        # Logical right shift: `ua` is non-negative [0, 2^32 - 1], so `>>` inserts 0 bits!
        return (ua >> shamt) & MASK32
    if op == ALU_SRA:
        # Arithmetic right shift: `to_signed32(ua)` preserves the sign bit across `>>` in Python!
        return to_unsigned32(to_signed32(ua) >> shamt)
    if op == ALU_OR:
        return (ua | ub) & MASK32
    if op == ALU_AND:
        return (ua & ub) & MASK32

    raise ValueError(f"Unsupported ALU operation: '{op}'")
