"""Unit tests for the RV32I Lexer, Two-Pass Assembler, Pseudo-Instructions, and .hex export."""

from pathlib import Path
import tempfile
import unittest

from src.assembler.assembler import Assembler
from src.assembler.lexer import AssemblerSyntaxError
from src.core.cpu import CPU
from src.isa.decoder import decode


class TestTwoPassAssembler(unittest.TestCase):
    def setUp(self) -> None:
        self.asm = Assembler()

    def test_all_six_formats_encode_and_decode_roundtrip(self) -> None:
        source = """
            lui   t0, 0x12345
            auipc t1, 0x00010
            addi  a0, zero, -42
            srai  a1, a0, 3
            add   a2, a0, a1
            sub   a3, a2, a0
            sw    a3, -8(sp)
            lw    a4, -8(sp)
        loop:
            beq   a4, a3, forward
            jal   ra, loop
        forward:
            jalr  zero, 0(ra)
        """
        prog = self.asm.assemble(source)
        self.assertEqual(len(prog.words), 11)
        self.assertEqual(prog.symbols["loop"], 32)
        self.assertEqual(prog.symbols["forward"], 40)

        mnemonics = [decode(w).mnemonic for w in prog.words]
        self.assertEqual(
            mnemonics,
            ["lui", "auipc", "addi", "srai", "add", "sub", "sw", "lw", "beq", "jal", "jalr"],
        )
        # Forward branch offset: 40 - 32 = +8; backward JAL offset: 32 - 36 = -4
        self.assertEqual(decode(prog.words[8]).imm, 8)
        self.assertEqual(decode(prog.words[9]).imm, -4)

    def test_li_32bit_sign_compensation_executes_exact_constant(self) -> None:
        # 0xDEADBEEF has bit 11 == 1 (0xEEF is negative when sign-extended as 12-bit!)
        # Assembler must add +1 to hi20 so `lui + addi` reconstructs 0xDEADBEEF exactly.
        source = """
            li a0, 0xDEADBEEF
            li a1, 0x10000000
            li a2, -123
            addi a3, zero, '#'   # '#' inside quotes must not be stripped as a comment!
            ebreak
        """
        prog = self.asm.assemble(source)
        cpu = CPU()
        cpu.load_program(prog.words)
        cpu.run()

        self.assertEqual(cpu.regs.read(10), 0xDEADBEEF)
        self.assertEqual(cpu.regs.read(11), 0x10000000)
        self.assertEqual(cpu.regs.read_signed(12), -123)
        self.assertEqual(cpu.regs.read(13), ord("#"))

    def test_hex_and_bin_export(self) -> None:
        prog = self.asm.assemble("nop\naddi a0, zero, 7\nebreak\n")
        with tempfile.TemporaryDirectory() as tmp:
            hex_path = Path(tmp) / "out.hex"
            bin_path = Path(tmp) / "out.bin"
            prog.save_hex(hex_path)
            prog.save_bin(bin_path)

            lines = hex_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(lines[0], "00000013")  # nop == addi x0, x0, 0
            self.assertEqual(len(lines), 3)
            self.assertEqual(len(bin_path.read_bytes()), 12)

    def test_duplicate_label_and_range_errors(self) -> None:
        with self.assertRaises(AssemblerSyntaxError):
            self.asm.assemble("dup:\n nop\ndup:\n nop\n")
        with self.assertRaises(AssemblerSyntaxError):
            self.asm.assemble("addi a0, zero, 5000\n")


if __name__ == "__main__":
    unittest.main()
