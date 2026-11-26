"""Integration & architectural compliance tests for RV32I CPU, Memory/MMIO, and .asm programs."""

import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import main as cli_main
from src.assembler.assembler import Assembler
from src.core.cpu import CPU
from src.core.memory import MisalignedAccessError
from src.isa.decoder import to_signed32


PROGRAMS_DIR = Path(__file__).resolve().parents[1] / "programs"


class TestCpuRv32iAndPrograms(unittest.TestCase):
    def setUp(self) -> None:
        self.asm = Assembler()

    def test_x0_always_zero_invariant(self) -> None:
        prog = self.asm.assemble(
            """
            addi zero, zero, 123
            lui  zero, 0xABCDE
            lw   zero, 0(zero)
            addi a0, zero, 42
            ebreak
            """
        )
        cpu = CPU()
        cpu.load_program(prog.words)
        cpu.run()
        self.assertEqual(cpu.regs.read(0), 0)
        self.assertEqual(cpu.regs.read(10), 42)

    def test_little_endian_load_store_and_sign_extension(self) -> None:
        prog = self.asm.assemble(
            """
            li  t0, 0x00000200
            li  t1, 0x807F81FF
            sw  t1, 0(t0)
            lb  a0, 0(t0)     # 0xFF -> -1
            lbu a1, 0(t0)     # 0xFF -> 255
            lb  a2, 2(t0)     # 0x7F -> +127
            lh  a3, 2(t0)     # 0x807F -> -32641
            lhu a4, 2(t0)     # 0x807F -> 32895
            ebreak
            """
        )
        cpu = CPU()
        cpu.load_program(prog.words)
        cpu.run()

        self.assertEqual(cpu.regs.read_signed(10), -1)
        self.assertEqual(cpu.regs.read(11), 255)
        self.assertEqual(cpu.regs.read_signed(12), 127)
        self.assertEqual(cpu.regs.read_signed(13), -32641)
        self.assertEqual(cpu.regs.read(14), 0x807F)

    def test_misaligned_memory_access_raises_trap(self) -> None:
        prog = self.asm.assemble("li t0, 0x101\nlw a0, 0(t0)\nebreak\n")
        cpu = CPU()
        cpu.load_program(prog.words)
        with self.assertRaises(MisalignedAccessError):
            cpu.run()

    def test_jalr_same_rd_and_rs1_uses_original_base(self) -> None:
        prog = self.asm.assemble(
            """
            la   ra, target
            jalr ra, 0(ra)
            addi a0, zero, 999
            ebreak
        target:
            addi a0, zero, 77
            ebreak
            """
        )
        cpu = CPU()
        cpu.load_program(prog.words)
        cpu.run()
        self.assertEqual(cpu.regs.read(10), 77)
        self.assertEqual(cpu.regs.read(1), 12)  # return address right after jalr (PC=8 + 4)

    def test_breakpoints_pause_and_resume_execution(self) -> None:
        prog = self.asm.assemble(
            """
            addi a0, zero, 1
            addi a0, a0, 2
            addi a0, a0, 4
            ebreak
            """
        )
        cpu = CPU()
        cpu.load_program(prog.words)
        cpu.breakpoints.add(4)  # Pause before second instruction

        cpu.run(stop_on_breakpoint=True)
        self.assertFalse(cpu.halted)
        self.assertEqual(cpu.pc, 4)
        self.assertEqual(cpu.regs.read(10), 1)

        cpu.run(stop_on_breakpoint=True)
        self.assertTrue(cpu.halted)
        self.assertEqual(cpu.regs.read(10), 7)

    def test_all_four_sample_programs_execute_correctly(self) -> None:
        # 1. Fibonacci
        fib_prog = self.asm.assemble_file(PROGRAMS_DIR / "fibonacci.asm")
        cpu = CPU()
        cpu.load_program(fib_prog.words)
        cpu.run()
        self.assertEqual(cpu.regs.read(10), 55)
        self.assertEqual(cpu.regs.read(11), 89)
        self.assertEqual(cpu.memory.led_register, 55)
        self.assertEqual(cpu.memory.uart_output(), "F10=55\n")

        # 2. Recursive Factorial (6! = 720, sp restored to 0x10000)
        fact_prog = self.asm.assemble_file(PROGRAMS_DIR / "factorial.asm")
        cpu.load_program(fact_prog.words)
        cpu.run()
        self.assertEqual(cpu.regs.read(10), 720)
        self.assertEqual(cpu.memory.read_word(0x100), 720)
        self.assertEqual(cpu.regs.read(2), cpu.memory.size)
        self.assertEqual(cpu.memory.uart_output(), "6!=720\n")

        # 3. Bubble Sort on signed array in RAM
        sort_prog = self.asm.assemble_file(PROGRAMS_DIR / "bubble_sort.asm")
        cpu.load_program(sort_prog.words)
        cpu.run()
        sorted_vals = [to_signed32(cpu.memory.read_word(0x100 + i * 4)) for i in range(8)]
        self.assertEqual(sorted_vals, [-25, -7, 0, 3, 19, 19, 42, 88])
        self.assertEqual(cpu.memory.uart_output(), "SORT OK\n")

        # 4. MMIO UART & 8-LED Chaser
        led_prog = self.asm.assemble_file(PROGRAMS_DIR / "mmio_led.asm")
        cpu.load_program(led_prog.words)
        cpu.run()
        self.assertEqual(cpu.memory.uart_output(), "RISC-V LED!\n")
        self.assertEqual(cpu.memory.led_register, 0xFF)

    def test_cli_json_autograder_mode(self) -> None:
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            rc = cli_main.main([str(PROGRAMS_DIR / "factorial.asm"), "--json"])
        self.assertEqual(rc, 0)
        report = json.loads(buf.getvalue())
        self.assertEqual(report["uart_output"], "6!=720\n")
        self.assertEqual(report["registers"]["x10 (a0)"]["signed"], 720)


if __name__ == "__main__":
    unittest.main()
