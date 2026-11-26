#!/usr/bin/env python3
"""Entry point for `riscv-python-sim` supporting both CLI auto-grading and Tkinter GUI."""

import argparse
import json
from pathlib import Path
import sys

from src.assembler.assembler import Assembler
from src.core.cpu import CPU
from src.isa.constants import ABI_NAMES
from src.isa.decoder import to_signed32


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="riscv-python-sim",
        description="RV32I Golden Reference Simulator, Two-Pass Assembler & Visual Debugger",
    )
    parser.add_argument(
        "program",
        nargs="?",
        help="Path to a RISC-V .asm source file (omit or combine with --gui for Tkinter UI)",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Launch the 3-column Tkinter Visual Debugger GUI",
    )
    parser.add_argument(
        "--max-cycles",
        type=int,
        default=200_000,
        help="Maximum CPU cycles to execute in CLI mode (default: 200000)",
    )
    parser.add_argument(
        "--trace",
        action="store_true",
        help="Print cycle-by-cycle instruction execution trace in CLI mode",
    )
    parser.add_argument(
        "--export-hex",
        metavar="FILE",
        help="Export assembled 32-bit machine code to a Vivado/ModelSim .hex file",
    )
    parser.add_argument(
        "--export-bin",
        metavar="FILE",
        help="Export assembled Little-Endian binary image (.bin)",
    )
    parser.add_argument(
        "--dump-ram",
        metavar="ADDR:WORDS",
        help="Inspect RAM words after execution, e.g. --dump-ram 0x100:10",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON execution report for automated grading",
    )
    return parser


def run_cli(args: argparse.Namespace) -> int:
    asm_path = Path(args.program)
    if not asm_path.exists():
        print(f"Error: Assembly file not found: '{asm_path}'", file=sys.stderr)
        return 1

    assembler = Assembler()
    assembled = assembler.assemble_file(asm_path)

    if args.export_hex:
        assembled.save_hex(args.export_hex)
    if args.export_bin:
        assembled.save_bin(args.export_bin)

    cpu = CPU()
    cpu.load_program(assembled.words, base_addr=assembled.base_addr)

    if args.trace:
        while not cpu.halted and cpu.perf.cycles < args.max_cycles:
            res = cpu.step()
            if res is None:
                break
            reg_info = ""
            if res.modified_reg is not None:
                ridx = res.modified_reg
                reg_info = f" -> {ABI_NAMES[ridx]}(x{ridx})=0x{cpu.regs.read(ridx):08X}"
            print(
                f"[{cpu.perf.cycles:05d}] PC=0x{res.pc_before:08X} | "
                f"0x{res.decoded.raw:08X} | {res.decoded.disassemble():<26}{reg_info}"
            )
    else:
        cpu.run(max_cycles=args.max_cycles, stop_on_breakpoint=False)

    ram_dump: list[dict[str, int | str]] = []
    if args.dump_ram:
        base_str, count_str = args.dump_ram.split(":", 1)
        base_addr = int(base_str, 0)
        word_count = int(count_str, 0)
        for addr, word, _chunk in cpu.memory.dump_words(base_addr, word_count):
            ram_dump.append(
                {
                    "address": f"0x{addr:08X}",
                    "hex": f"0x{word:08X}",
                    "signed": to_signed32(word),
                }
            )

    perf = cpu.perf.summary()
    non_zero_regs = {
        f"x{i} ({ABI_NAMES[i]})": {
            "hex": f"0x{cpu.regs.read(i):08X}",
            "signed": to_signed32(cpu.regs.read(i)),
        }
        for i in range(32)
        if cpu.regs.read(i) != 0
    }

    if args.json:
        print(
            json.dumps(
                {
                    "program": str(asm_path),
                    "assembled_words": len(assembled.words),
                    "final_pc": f"0x{cpu.pc:08X}",
                    "halt_reason": cpu.halt_reason,
                    "uart_output": cpu.memory.uart_output(),
                    "led_gpio_hex": f"0x{cpu.memory.led_register:02X}",
                    "led_gpio_bin": f"0b{cpu.memory.led_register:08b}",
                    "performance": perf,
                    "registers": non_zero_regs,
                    "ram_dump": ram_dump,
                },
                indent=2,
            )
        )
        return 0

    print("=" * 72)
    print(f"  RV32I Simulation Report — {asm_path.name}")
    print("=" * 72)
    print(f"  Assembled Size : {len(assembled.words)} instructions ({len(assembled.words) * 4} bytes)")
    print(f"  Final PC       : 0x{cpu.pc:08X} ({cpu.halt_reason})")
    print(f"  LED GPIO       : 0x{cpu.memory.led_register:02X} (0b{cpu.memory.led_register:08b})")
    uart_out = cpu.memory.uart_output()
    if uart_out:
        print(f"  UART Output    : {uart_out!r}")

    print("\n  Non-Zero Registers:")
    for name, vals in non_zero_regs.items():
        print(f"    {name:<12} = {vals['hex']}  (signed: {vals['signed']})")

    if ram_dump:
        print("\n  RAM Dump:")
        for row in ram_dump:
            print(f"    [{row['address']}] {row['hex']}  (signed: {row['signed']})")

    print("\n  Performance Counters:")
    print(f"    Total Cycles : {perf['cycles']}")
    print(f"    ALU Ops      : {perf['alu_count']} ({perf['alu_pct']}%)")
    print(f"    Memory Ops   : {perf['mem_count']} ({perf['mem_pct']}%)")
    print(
        f"    Branch/Jumps : {perf['branch_count']} ({perf['branch_pct']}%, Taken: {perf['branches_taken']})"
    )
    print("=" * 72)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.gui or args.program is None:
        from src.gui.debugger_app import launch_debugger

        init_path = Path(args.program) if args.program else None
        launch_debugger(initial_file=init_path)
        return 0

    return run_cli(args)


if __name__ == "__main__":
    sys.exit(main())
