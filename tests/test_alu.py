"""Unit tests for 32-bit two's-complement math, sign-extension, and RV32I ALU."""

import unittest

from src.core.alu import execute_alu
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
)
from src.isa.decoder import sign_extend, to_signed32, to_unsigned32


class TestAluAndBitMath(unittest.TestCase):
    def test_sign_extension_boundaries(self) -> None:
        self.assertEqual(sign_extend(0x7FF, 12), 2047)
        self.assertEqual(sign_extend(0x800, 12), -2048)
        self.assertEqual(sign_extend(0xFFF, 12), -1)
        self.assertEqual(sign_extend(0xFF, 8), -1)
        self.assertEqual(sign_extend(0x80, 8), -128)
        self.assertEqual(to_signed32(0x80000000), -2147483648)
        self.assertEqual(to_unsigned32(-1), 0xFFFFFFFF)

    def test_add_sub_32bit_wraparound(self) -> None:
        # Signed positive overflow: INT32_MAX + 1 -> 0x80000000 (-2147483648)
        res = execute_alu(ALU_ADD, 0x7FFFFFFF, 1)
        self.assertEqual(res, 0x80000000)
        self.assertEqual(to_signed32(res), -2147483648)

        # Unsigned wrap-around: 0xFFFFFFFF + 1 -> 0
        self.assertEqual(execute_alu(ALU_ADD, 0xFFFFFFFF, 1), 0)

        # Subtraction underflow: 0 - 1 -> 0xFFFFFFFF (-1)
        self.assertEqual(execute_alu(ALU_SUB, 0, 1), 0xFFFFFFFF)

    def test_slt_signed_vs_sltu_unsigned(self) -> None:
        # -1 (0xFFFFFFFF) < +1 in signed comparison, but 0xFFFFFFFF > 1 in unsigned!
        self.assertEqual(execute_alu(ALU_SLT, 0xFFFFFFFF, 1), 1)
        self.assertEqual(execute_alu(ALU_SLTU, 0xFFFFFFFF, 1), 0)
        self.assertEqual(execute_alu(ALU_SLTU, 1, 0xFFFFFFFF), 1)

    def test_srl_logical_vs_sra_arithmetic_shift(self) -> None:
        neg_val = 0x80000000  # -2147483648 (MSB = 1)
        # SRL inserts zeros into upper bits
        self.assertEqual(execute_alu(ALU_SRL, neg_val, 4), 0x08000000)
        # SRA replicates the sign bit (MSB = 1)
        self.assertEqual(execute_alu(ALU_SRA, neg_val, 4), 0xF8000000)

        # Shift amount uses only lower 5 bits (36 & 0x1F == 4)
        self.assertEqual(execute_alu(ALU_SLL, 1, 36), 16)

    def test_bitwise_logic_ops(self) -> None:
        self.assertEqual(execute_alu(ALU_AND, 0xF0F0F0F0, 0x0FF00FF0), 0x00F000F0)
        self.assertEqual(execute_alu(ALU_OR, 0xF0000000, 0x0000000F), 0xF000000F)
        self.assertEqual(execute_alu(ALU_XOR, 0xAAAAAAAA, 0x55555555), 0xFFFFFFFF)


if __name__ == "__main__":
    unittest.main()
