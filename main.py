#!/usr/bin/env python3
"""
RISC-V RV32I Interactive IC Datapath & EDA Visual Simulator
===========================================================
Single-file, zero-dependency EDA simulator written strictly with Python's
standard library (`tkinter`, `tkinter.ttk`, `dataclasses`, `typing`, `re`,
`struct`, `argparse`, `json`, `sys`, `pathlib`).

Architecture:
  1. RV32I ISA Decoder, Two-Pass Assembler & Hardware Memory/MMIO Model
  2. `DatapathState`  — Pure microarchitectural signal & bus state container
  3. `DatapathCanvas` — Vivado-style Dark EDA Schematic (`itemconfig` updates,
                        Pan/Zoom, Hover Signal Probe, Block Inspector, 8 LEDs & 8 DIP Switches)
  4. `MainWindow`     — 3-Column IDE (Line-Click Breakpoint Editor, IC Canvas, Live-Edit Inspector)
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import struct
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Callable, Final

# =============================================================================
# 1. RV32I ISA CONSTANTS & BIT-LEVEL HELPERS
# =============================================================================

MASK32: Final[int] = 0xFFFFFFFF
SIGN_BIT32: Final[int] = 0x80000000

OPCODE_LUI: Final[int] = 0b0110111
OPCODE_AUIPC: Final[int] = 0b0010111
OPCODE_JAL: Final[int] = 0b1101111
OPCODE_JALR: Final[int] = 0b1100111
OPCODE_BRANCH: Final[int] = 0b1100011
OPCODE_LOAD: Final[int] = 0b0000011
OPCODE_STORE: Final[int] = 0b0100011
OPCODE_OP_IMM: Final[int] = 0b0010011
OPCODE_OP: Final[int] = 0b0110011
OPCODE_MISC_MEM: Final[int] = 0b0001111
OPCODE_SYSTEM: Final[int] = 0b1110011

MMIO_UART_TX: Final[int] = 0x10000000
MMIO_GPIO_LEDS: Final[int] = 0x10000004
MMIO_DIP_SWITCHES: Final[int] = 0x10000008

MMIO_UART_TX_ALT: Final[int] = 0xFFFF0000
MMIO_GPIO_LEDS_ALT: Final[int] = 0xFFFF0004
MMIO_DIP_SWITCHES_ALT: Final[int] = 0xFFFF0008

ABI_NAMES: Final[tuple[str, ...]] = (
    "zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2",
    "s0", "s1", "a0", "a1", "a2", "a3", "a4", "a5",
    "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7",
    "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6",
)

REGISTER_MAP: Final[dict[str, int]] = {
    **{f"x{i}": i for i in range(32)},
    **{abi: i for i, abi in enumerate(ABI_NAMES)},
    "fp": 8,
}


def to_unsigned32(val: int) -> int:
    """Masks an integer to 32-bit unsigned [0, 2^32 - 1]."""
    return val & MASK32


def to_signed32(val: int) -> int:
    """Converts lower 32 bits to signed two's-complement [-2^31, 2^31 - 1]."""
    u = val & MASK32
    return u - 0x100000000 if (u & SIGN_BIT32) else u


def sign_extend(val: int, bits: int) -> int:
    """Sign-extends a `bits`-wide two's-complement value into a Python signed int."""
    sign_bit = 1 << (bits - 1)
    masked = val & ((1 << bits) - 1)
    return (masked ^ sign_bit) - sign_bit


def format_bin32(val: int) -> str:
    """Formats a 32-bit value into nibble-grouped binary (e.g. 0000_0000_..._1010)."""
    bits = f"{val & MASK32:032b}"
    return "_".join(bits[i : i + 4] for i in range(0, 32, 4))


def format_value_triplet(val: int) -> str:
    """Formats Hex + Signed Decimal + 32-bit Binary for EDA signal tooltips."""
    u = val & MASK32
    s = to_signed32(u)
    return f"Hex: 0x{u:08X}  |  Signed: {s}  |  Unsigned: {u}\nBin: {format_bin32(u)}"


def format_scalar(val: int, mode: str) -> str:
    """Formats a 32-bit value according to the global Inspector display mode."""
    u = val & MASK32
    if mode == "Signed Int":
        return str(to_signed32(u))
    if mode == "Unsigned Int":
        return str(u)
    return f"0x{u:08X}"


# =============================================================================
# 2. DECODER & TWO-PASS RV32I ASSEMBLER
# =============================================================================

class SimulatorError(Exception):
    """Base exception for assembler and hardware traps."""


class AssemblerError(SimulatorError):
    """Raised when assembly source contains invalid syntax or out-of-range immediates."""

    def __init__(self, line_no: int, message: str) -> None:
        super().__init__(f"Line {line_no}: {message}")
        self.line_no = line_no


class MisalignedAccessError(SimulatorError):
    """Raised on misaligned halfword/word memory or PC accesses."""


@dataclass(frozen=True)
class DecodedInst:
    """Bit-sliced representation of one 32-bit RV32I machine instruction."""

    raw: int
    fmt: str
    mnemonic: str
    opcode: int
    rd: int = 0
    rs1: int = 0
    rs2: int = 0
    funct3: int = 0
    funct7: int = 0
    imm: int = 0

    def disassemble(self) -> str:
        rd_s = ABI_NAMES[self.rd]
        rs1_s = ABI_NAMES[self.rs1]
        rs2_s = ABI_NAMES[self.rs2]
        if self.fmt == "R":
            return f"{self.mnemonic} {rd_s}, {rs1_s}, {rs2_s}"
        if self.opcode == OPCODE_LOAD:
            return f"{self.mnemonic} {rd_s}, {self.imm}({rs1_s})"
        if self.opcode == OPCODE_JALR:
            return f"jalr {rd_s}, {self.imm}({rs1_s})"
        if self.opcode == OPCODE_OP_IMM:
            if self.mnemonic in ("slli", "srli", "srai"):
                return f"{self.mnemonic} {rd_s}, {rs1_s}, {self.imm & 0x1F}"
            return f"{self.mnemonic} {rd_s}, {rs1_s}, {self.imm}"
        if self.fmt == "S":
            return f"{self.mnemonic} {rs2_s}, {self.imm}({rs1_s})"
        if self.fmt == "B":
            return f"{self.mnemonic} {rs1_s}, {rs2_s}, {self.imm:+d}"
        if self.fmt == "U":
            return f"{self.mnemonic} {rd_s}, 0x{(self.imm >> 12) & 0xFFFFF:X}"
        if self.fmt == "J":
            return f"jal {rd_s}, {self.imm:+d}"
        return self.mnemonic


_R_DEC_MAP: Final[dict[tuple[int, int], str]] = {
    (0b000, 0x00): "add",
    (0b000, 0x20): "sub",
    (0b001, 0x00): "sll",
    (0b010, 0x00): "slt",
    (0b011, 0x00): "sltu",
    (0b100, 0x00): "xor",
    (0b101, 0x00): "srl",
    (0b101, 0x20): "sra",
    (0b110, 0x00): "or",
    (0b111, 0x00): "and",
}

_B_DEC_MAP: Final[dict[int, str]] = {
    0b000: "beq", 0b001: "bne", 0b100: "blt",
    0b101: "bge", 0b110: "bltu", 0b111: "bgeu",
}

_L_DEC_MAP: Final[dict[int, str]] = {
    0b000: "lb", 0b001: "lh", 0b010: "lw", 0b100: "lbu", 0b101: "lhu",
}

_S_DEC_MAP: Final[dict[int, str]] = {0b000: "sb", 0b001: "sh", 0b010: "sw"}


def decode_word(word: int) -> DecodedInst:
    """Decodes a 32-bit machine word into its RV32I format and fields."""
    inst = word & MASK32
    opcode = inst & 0x7F
    rd = (inst >> 7) & 0x1F
    funct3 = (inst >> 12) & 0x07
    rs1 = (inst >> 15) & 0x1F
    rs2 = (inst >> 20) & 0x1F
    funct7 = (inst >> 25) & 0x7F

    if opcode == OPCODE_OP:
        mnem = _R_DEC_MAP.get((funct3, funct7))
        if not mnem:
            raise SimulatorError(f"Illegal R-type instruction: 0x{inst:08X}")
        return DecodedInst(inst, "R", mnem, opcode, rd, rs1, rs2, funct3, funct7, 0)

    if opcode == OPCODE_OP_IMM:
        imm = sign_extend(inst >> 20, 12)
        if funct3 == 0b001:
            if funct7 != 0x00:
                raise SimulatorError(f"Illegal SLLI: 0x{inst:08X}")
            return DecodedInst(inst, "I", "slli", opcode, rd, rs1, rs2, funct3, funct7, rs2)
        if funct3 == 0b101:
            if funct7 not in (0x00, 0x20):
                raise SimulatorError(f"Illegal shift immediate: 0x{inst:08X}")
            mnem = "srli" if funct7 == 0x00 else "srai"
            return DecodedInst(inst, "I", mnem, opcode, rd, rs1, rs2, funct3, funct7, rs2)
        i_map = {0b000: "addi", 0b010: "slti", 0b011: "sltiu", 0b100: "xori", 0b110: "ori", 0b111: "andi"}
        return DecodedInst(inst, "I", i_map[funct3], opcode, rd, rs1, 0, funct3, 0, imm)

    if opcode == OPCODE_LOAD:
        mnem = _L_DEC_MAP.get(funct3)
        if not mnem:
            raise SimulatorError(f"Illegal LOAD funct3={funct3}: 0x{inst:08X}")
        return DecodedInst(inst, "I", mnem, opcode, rd, rs1, 0, funct3, 0, sign_extend(inst >> 20, 12))

    if opcode == OPCODE_JALR:
        return DecodedInst(inst, "I", "jalr", opcode, rd, rs1, 0, funct3, 0, sign_extend(inst >> 20, 12))

    if opcode == OPCODE_MISC_MEM:
        return DecodedInst(inst, "I", "fence", opcode, funct3=funct3)

    if opcode == OPCODE_SYSTEM:
        imm12 = (inst >> 20) & 0xFFF
        mnem = "ebreak" if imm12 == 1 else "ecall"
        return DecodedInst(inst, "I", mnem, opcode, imm=imm12)

    if opcode == OPCODE_STORE:
        mnem = _S_DEC_MAP.get(funct3)
        if not mnem:
            raise SimulatorError(f"Illegal STORE funct3={funct3}: 0x{inst:08X}")
        raw_s = (((inst >> 25) & 0x7F) << 5) | ((inst >> 7) & 0x1F)
        return DecodedInst(inst, "S", mnem, opcode, 0, rs1, rs2, funct3, 0, sign_extend(raw_s, 12))

    if opcode == OPCODE_BRANCH:
        mnem = _B_DEC_MAP.get(funct3)
        if not mnem:
            raise SimulatorError(f"Illegal BRANCH funct3={funct3}: 0x{inst:08X}")
        raw_b = (
            (((inst >> 31) & 1) << 12)
            | (((inst >> 7) & 1) << 11)
            | (((inst >> 25) & 0x3F) << 5)
            | (((inst >> 8) & 0xF) << 1)
        )
        return DecodedInst(inst, "B", mnem, opcode, 0, rs1, rs2, funct3, 0, sign_extend(raw_b, 13))

    if opcode in (OPCODE_LUI, OPCODE_AUIPC):
        mnem = "lui" if opcode == OPCODE_LUI else "auipc"
        return DecodedInst(inst, "U", mnem, opcode, rd=rd, imm=to_signed32(inst & 0xFFFFF000))

    if opcode == OPCODE_JAL:
        raw_j = (
            (((inst >> 31) & 1) << 20)
            | (((inst >> 12) & 0xFF) << 12)
            | (((inst >> 20) & 1) << 11)
            | (((inst >> 21) & 0x3FF) << 1)
        )
        return DecodedInst(inst, "J", "jal", opcode, rd=rd, imm=sign_extend(raw_j, 21))

    raise SimulatorError(f"Unknown RV32I opcode 0b{opcode:07b} in 0x{inst:08X}")


def execute_alu(op: str, a: int, b: int) -> int:
    """32-bit two's-complement RV32I ALU."""
    ua = a & MASK32
    ub = b & MASK32
    shamt = ub & 0x1F
    if op == "ADD":
        return (ua + ub) & MASK32
    if op == "SUB":
        return (ua - ub) & MASK32
    if op == "SLL":
        return (ua << shamt) & MASK32
    if op == "SLT":
        return 1 if to_signed32(ua) < to_signed32(ub) else 0
    if op == "SLTU":
        return 1 if ua < ub else 0
    if op == "XOR":
        return (ua ^ ub) & MASK32
    if op == "SRL":
        return (ua >> shamt) & MASK32
    if op == "SRA":
        return to_unsigned32(to_signed32(ua) >> shamt)
    if op == "OR":
        return (ua | ub) & MASK32
    if op == "AND":
        return (ua & ub) & MASK32
    return 0


@dataclass
class AssembledImage:
    """Assembled program image with PC <-> Source Line mapping for Breakpoints."""

    words: list[int]
    symbols: dict[str, int]
    pc_to_line: dict[int, int]
    line_to_pcs: dict[int, list[int]]
    base_addr: int = 0

    def to_hex(self) -> str:
        return "\n".join(f"{w & MASK32:08X}" for w in self.words) + ("\n" if self.words else "")

    def to_bytes(self) -> bytes:
        return b"".join(struct.pack("<I", w & MASK32) for w in self.words)


_LABEL_PATTERN = re.compile(r"^([A-Za-z_.$][A-Za-z0-9_.$]*)\s*:(.*)$")
_MEM_OP_PATTERN = re.compile(r"^([+-]?[A-Za-z0-9_.$']*)\(\s*([A-Za-z0-9]+)\s*\)$")
_ESCAPES: Final[dict[str, int]] = {r"\n": 10, r"\r": 13, r"\t": 9, r"\0": 0, r"\\": 92, r"\'": 39}


class TwoPassAssembler:
    """Self-contained Two-Pass RV32I Assembler supporting base + pseudo instructions."""

    @staticmethod
    def _strip_comment(line: str) -> str:
        in_quote = False
        esc = False
        for i, ch in enumerate(line):
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if ch == "'":
                in_quote = not in_quote
                continue
            if not in_quote:
                if ch == "#":
                    return line[:i]
                if ch == "/" and i + 1 < len(line) and line[i + 1] == "/":
                    return line[:i]
        return line

    @staticmethod
    def _split_ops(text: str, line_no: int) -> tuple[str, ...]:
        s = text.strip()
        if not s:
            return ()
        out: list[str] = []
        cur: list[str] = []
        in_q = False
        depth = 0
        esc = False
        for ch in s:
            if esc:
                cur.append(ch)
                esc = False
                continue
            if ch == "\\":
                cur.append(ch)
                esc = True
                continue
            if ch == "'":
                in_q = not in_q
                cur.append(ch)
                continue
            if not in_q:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                elif ch == "," and depth == 0:
                    tok = "".join(cur).strip()
                    if not tok:
                        raise AssemblerError(line_no, "Empty operand before ','")
                    out.append(tok)
                    cur.clear()
                    continue
            cur.append(ch)
        tail = "".join(cur).strip()
        if not tail:
            raise AssemblerError(line_no, "Trailing ',' in instruction")
        out.append(tail)
        return tuple(out)

    @staticmethod
    def _parse_imm(tok: str, line_no: int, consts: dict[str, int]) -> int:
        t = tok.strip()
        if t in consts:
            return consts[t]
        if len(t) >= 2 and t[0] == "'" and t[-1] == "'":
            body = t[1:-1]
            if body in _ESCAPES:
                return _ESCAPES[body]
            if len(body) == 1:
                return ord(body)
            raise AssemblerError(line_no, f"Invalid char literal {t}")
        try:
            return int(t, 0)
        except ValueError as exc:
            raise AssemblerError(line_no, f"Invalid immediate or undefined symbol '{t}'") from exc

    @staticmethod
    def _reg(tok: str, line_no: int) -> int:
        k = tok.strip().lower()
        if k not in REGISTER_MAP:
            raise AssemblerError(line_no, f"Unknown register '{tok}'")
        return REGISTER_MAP[k]

    @classmethod
    def _expand_pseudo(
        cls, mnem: str, ops: tuple[str, ...], ln: int, consts: dict[str, int]
    ) -> list[tuple[str, tuple[str, ...]]]:
        if mnem == "nop":
            return [("addi", ("zero", "zero", "0"))]
        if mnem == "ret":
            return [("jalr", ("zero", "0(ra)"))]
        if mnem == "mv" and len(ops) == 2:
            return [("addi", (ops[0], ops[1], "0"))]
        if mnem == "not" and len(ops) == 2:
            return [("xori", (ops[0], ops[1], "-1"))]
        if mnem == "neg" and len(ops) == 2:
            return [("sub", (ops[0], "zero", ops[1]))]
        if mnem == "seqz" and len(ops) == 2:
            return [("sltiu", (ops[0], ops[1], "1"))]
        if mnem == "snez" and len(ops) == 2:
            return [("sltu", (ops[0], "zero", ops[1]))]
        if mnem == "li" and len(ops) == 2:
            imm = cls._parse_imm(ops[1], ln, consts)
            if -2048 <= imm <= 2047:
                return [("addi", (ops[0], "zero", str(imm)))]
            u = imm & MASK32
            lo12 = sign_extend(u & 0xFFF, 12)
            hi20 = ((u + 0x800) >> 12) & 0xFFFFF
            if lo12 == 0:
                return [("lui", (ops[0], hex(hi20)))]
            return [("lui", (ops[0], hex(hi20))), ("addi", (ops[0], ops[0], str(lo12)))]
        if mnem == "la" and len(ops) == 2:
            return [("__la_hi", (ops[0], ops[1])), ("__la_lo", (ops[0], ops[1]))]
        if mnem == "j" and len(ops) == 1:
            return [("jal", ("zero", ops[0]))]
        if mnem == "call" and len(ops) == 1:
            return [("jal", ("ra", ops[0]))]
        if mnem == "jal" and len(ops) == 1:
            return [("jal", ("ra", ops[0]))]
        if mnem == "jr" and len(ops) == 1:
            return [("jalr", ("zero", f"0({ops[0]})"))]
        if mnem == "jalr" and len(ops) == 1:
            return [("jalr", ("ra", f"0({ops[0]})"))]
        if mnem == "beqz" and len(ops) == 2:
            return [("beq", (ops[0], "zero", ops[1]))]
        if mnem == "bnez" and len(ops) == 2:
            return [("bne", (ops[0], "zero", ops[1]))]
        if mnem == "blez" and len(ops) == 2:
            return [("bge", ("zero", ops[0], ops[1]))]
        if mnem == "bgez" and len(ops) == 2:
            return [("bge", (ops[0], "zero", ops[1]))]
        if mnem == "bltz" and len(ops) == 2:
            return [("blt", (ops[0], "zero", ops[1]))]
        if mnem == "bgtz" and len(ops) == 2:
            return [("blt", ("zero", ops[0], ops[1]))]
        if mnem == "bgt" and len(ops) == 3:
            return [("blt", (ops[1], ops[0], ops[2]))]
        if mnem == "ble" and len(ops) == 3:
            return [("bge", (ops[1], ops[0], ops[2]))]
        if mnem == "bgtu" and len(ops) == 3:
            return [("bltu", (ops[1], ops[0], ops[2]))]
        if mnem == "bleu" and len(ops) == 3:
            return [("bgeu", (ops[1], ops[0], ops[2]))]
        return [(mnem, ops)]

    def assemble(self, source: str, base_addr: int = 0) -> AssembledImage:
        consts: dict[str, int] = {}
        symbols: dict[str, int] = {}
        ir: list[tuple[int, int, str, tuple[str, ...]]] = []
        pc_to_line: dict[int, int] = {}
        line_to_pcs: dict[int, list[int]] = {}
        pc = base_addr

        # Pass 1: Tokenize, collect constants/labels, and expand pseudo-instructions
        for ln, raw in enumerate(source.splitlines(), start=1):
            clean = self._strip_comment(raw).strip()
            if not clean:
                continue
            while True:
                m = _LABEL_PATTERN.match(clean)
                if not m:
                    break
                lbl = m.group(1)
                if lbl in symbols:
                    raise AssemblerError(ln, f"Duplicate label '{lbl}'")
                symbols[lbl] = pc
                clean = m.group(2).strip()
            if not clean:
                continue
            parts = clean.split(None, 1)
            mnem = parts[0].lower()
            ops = self._split_ops(parts[1] if len(parts) > 1 else "", ln)

            if mnem in (".text", ".globl", ".global"):
                continue
            if mnem in (".equ", ".set"):
                if len(ops) != 2:
                    raise AssemblerError(ln, f"{mnem} expects NAME, VALUE")
                consts[ops[0]] = self._parse_imm(ops[1], ln, consts)
                continue
            if mnem == ".word":
                for op in ops:
                    ir.append((pc, ln, ".word", (op,)))
                    pc_to_line[pc] = ln
                    line_to_pcs.setdefault(ln, []).append(pc)
                    pc += 4
                continue

            for sub_m, sub_ops in self._expand_pseudo(mnem, ops, ln, consts):
                ir.append((pc, ln, sub_m, sub_ops))
                pc_to_line[pc] = ln
                line_to_pcs.setdefault(ln, []).append(pc)
                pc += 4

        # Pass 2: Pack 32-bit machine instructions
        words = [self._encode(curr_pc, ln, m, ops, symbols, consts) for curr_pc, ln, m, ops in ir]
        return AssembledImage(words, symbols, pc_to_line, line_to_pcs, base_addr)

    def _encode(
        self,
        pc: int,
        ln: int,
        m: str,
        ops: tuple[str, ...],
        symbols: dict[str, int],
        consts: dict[str, int],
    ) -> int:
        if m == ".word":
            v = symbols[ops[0]] if ops[0] in symbols else self._parse_imm(ops[0], ln, consts)
            return v & MASK32

        if m == "__la_hi":
            if ops[1] not in symbols:
                raise AssemblerError(ln, f"Undefined label '{ops[1]}'")
            delta = (symbols[ops[1]] - pc) & MASK32
            hi20 = ((delta + 0x800) >> 12) & 0xFFFFF
            return ((hi20 << 12) | (self._reg(ops[0], ln) << 7) | OPCODE_AUIPC) & MASK32

        if m == "__la_lo":
            delta = (symbols[ops[1]] - (pc - 4)) & MASK32
            lo12 = sign_extend(delta & 0xFFF, 12) & 0xFFF
            rd = self._reg(ops[0], ln)
            return ((lo12 << 20) | (rd << 15) | (rd << 7) | OPCODE_OP_IMM) & MASK32

        r_ops = {
            "add": (0, 0x00), "sub": (0, 0x20), "sll": (1, 0x00), "slt": (2, 0x00),
            "sltu": (3, 0x00), "xor": (4, 0x00), "srl": (5, 0x00), "sra": (5, 0x20),
            "or": (6, 0x00), "and": (7, 0x00),
        }
        if m in r_ops:
            if len(ops) != 3:
                raise AssemblerError(ln, f"'{m}' expects rd, rs1, rs2")
            f3, f7 = r_ops[m]
            rd, r1, r2 = self._reg(ops[0], ln), self._reg(ops[1], ln), self._reg(ops[2], ln)
            return ((f7 << 25) | (r2 << 20) | (r1 << 15) | (f3 << 12) | (rd << 7) | OPCODE_OP) & MASK32

        i_ops = {"addi": 0, "slti": 2, "sltiu": 3, "xori": 4, "ori": 6, "andi": 7}
        if m in i_ops:
            if len(ops) != 3:
                raise AssemblerError(ln, f"'{m}' expects rd, rs1, imm")
            imm = self._parse_imm(ops[2], ln, consts)
            if not -2048 <= imm <= 2047:
                raise AssemblerError(ln, f"Immediate {imm} out of 12-bit range [-2048, 2047]")
            rd, r1 = self._reg(ops[0], ln), self._reg(ops[1], ln)
            return (((imm & 0xFFF) << 20) | (r1 << 15) | (i_ops[m] << 12) | (rd << 7) | OPCODE_OP_IMM) & MASK32

        sh_ops = {"slli": (1, 0x00), "srli": (5, 0x00), "srai": (5, 0x20)}
        if m in sh_ops:
            sh = self._parse_imm(ops[2], ln, consts)
            if not 0 <= sh <= 31:
                raise AssemblerError(ln, f"Shift amount {sh} out of range 0..31")
            f3, f7 = sh_ops[m]
            rd, r1 = self._reg(ops[0], ln), self._reg(ops[1], ln)
            return ((f7 << 25) | (sh << 20) | (r1 << 15) | (f3 << 12) | (rd << 7) | OPCODE_OP_IMM) & MASK32

        ld_ops = {"lb": 0, "lh": 1, "lw": 2, "lbu": 4, "lhu": 5}
        if m in ld_ops:
            off_s, base_s = self._mem_pair(ops, ln)
            imm = self._parse_imm(off_s, ln, consts)
            if not -2048 <= imm <= 2047:
                raise AssemblerError(ln, f"Load offset {imm} out of range [-2048, 2047]")
            rd, r1 = self._reg(ops[0], ln), self._reg(base_s, ln)
            return (((imm & 0xFFF) << 20) | (r1 << 15) | (ld_ops[m] << 12) | (rd << 7) | OPCODE_LOAD) & MASK32

        st_ops = {"sb": 0, "sh": 1, "sw": 2}
        if m in st_ops:
            off_s, base_s = self._mem_pair(ops, ln)
            imm = self._parse_imm(off_s, ln, consts)
            if not -2048 <= imm <= 2047:
                raise AssemblerError(ln, f"Store offset {imm} out of range [-2048, 2047]")
            u = imm & 0xFFF
            r2, r1 = self._reg(ops[0], ln), self._reg(base_s, ln)
            return (((u >> 5) << 25) | (r2 << 20) | (r1 << 15) | (st_ops[m] << 12) | ((u & 0x1F) << 7) | OPCODE_STORE) & MASK32

        br_ops = {"beq": 0, "bne": 1, "blt": 4, "bge": 5, "bltu": 6, "bgeu": 7}
        if m in br_ops:
            off = (symbols[ops[2]] - pc) if ops[2] in symbols else self._parse_imm(ops[2], ln, consts)
            if (off % 2) != 0 or not -4096 <= off <= 4094:
                raise AssemblerError(ln, f"Branch offset {off} invalid or out of range")
            u = off & 0x1FFF
            r1, r2 = self._reg(ops[0], ln), self._reg(ops[1], ln)
            return (
                (((u >> 12) & 1) << 31)
                | (((u >> 5) & 0x3F) << 25)
                | (r2 << 20)
                | (r1 << 15)
                | (br_ops[m] << 12)
                | (((u >> 1) & 0xF) << 8)
                | (((u >> 11) & 1) << 7)
                | OPCODE_BRANCH
            ) & MASK32

        if m == "jal":
            off = (symbols[ops[1]] - pc) if ops[1] in symbols else self._parse_imm(ops[1], ln, consts)
            if (off % 2) != 0 or not -1048576 <= off <= 1048574:
                raise AssemblerError(ln, f"JAL offset {off} invalid or out of range")
            u = off & 0x1FFFFF
            rd = self._reg(ops[0], ln)
            return (
                (((u >> 20) & 1) << 31)
                | (((u >> 1) & 0x3FF) << 21)
                | (((u >> 11) & 1) << 20)
                | (((u >> 12) & 0xFF) << 12)
                | (rd << 7)
                | OPCODE_JAL
            ) & MASK32

        if m == "jalr":
            if len(ops) == 2:
                off_s, base_s = self._mem_pair(ops, ln)
            else:
                base_s, off_s = ops[1], ops[2]
            imm = self._parse_imm(off_s, ln, consts)
            rd, r1 = self._reg(ops[0], ln), self._reg(base_s, ln)
            return (((imm & 0xFFF) << 20) | (r1 << 15) | (rd << 7) | OPCODE_JALR) & MASK32

        if m in ("lui", "auipc"):
            imm20 = self._parse_imm(ops[1], ln, consts)
            if not 0 <= imm20 <= 0xFFFFF:
                raise AssemblerError(ln, f"U-type immediate {imm20:#x} out of range 0..0xFFFFF")
            opc = OPCODE_LUI if m == "lui" else OPCODE_AUIPC
            return ((imm20 << 12) | (self._reg(ops[0], ln) << 7) | opc) & MASK32

        if m == "ecall":
            return OPCODE_SYSTEM
        if m == "ebreak":
            return (1 << 20) | OPCODE_SYSTEM
        if m == "fence":
            return (0x0FF << 20) | OPCODE_MISC_MEM

        raise AssemblerError(ln, f"Unknown mnemonic '{m}'")

    @staticmethod
    def _mem_pair(ops: tuple[str, ...], ln: int) -> tuple[str, str]:
        if len(ops) == 2:
            mm = _MEM_OP_PATTERN.match(ops[1].strip())
            if not mm:
                raise AssemblerError(ln, f"Expected offset(rs1), got '{ops[1]}'")
            return (mm.group(1) or "0"), mm.group(2)
        if len(ops) == 3:
            return ops[2], ops[1]
        raise AssemblerError(ln, "Invalid memory operand count")


# =============================================================================
# 3. DATAPATH STATE & RV32I MICROARCHITECTURAL HARDWARE MODEL
# =============================================================================

@dataclass
class DatapathState:
    """Complete electrical & microarchitectural signal snapshot of one RV32I clock cycle."""

    cycle: int = 0
    halted: bool = False
    halt_reason: str = ""

    pc_current: int = 0
    pc_plus4: int = 4
    pc_branch_target: int = 0
    pc_next: int = 0

    instruction_word: int = 0x00000013
    asm_text: str = "nop"
    inst_format: str = "I"
    mnemonic: str = "addi"

    opcode: int = OPCODE_OP_IMM
    rd: int = 0
    rs1: int = 0
    rs2: int = 0
    rs1_data: int = 0
    rs2_data: int = 0
    imm_ext: int = 0

    alu_in_a: int = 0
    alu_in_b: int = 0
    alu_op: str = "ADD"
    alu_result: int = 0
    alu_zero: bool = True

    mem_addr: int = 0
    mem_write_data: int = 0
    mem_read_data: int = 0
    mmio_accessed: bool = False

    wb_data: int = 0
    modified_reg: int | None = None

    led_mask: int = 0
    dip_switch_mask: int = 0

    # 1-bit / 2-bit Control Signals
    ctrl: dict[str, int] = field(
        default_factory=lambda: {
            "RegWrite": 0,
            "ALUSrc": 0,
            "MemRead": 0,
            "MemWrite": 0,
            "MemToReg": 0,
            "Branch": 0,
            "Jump": 0,
            "PCSrc": 0,
        }
    )

    active_wires: set[str] = field(default_factory=set)
    wire_values: dict[str, int] = field(default_factory=dict)
    block_details: dict[str, dict[str, int | str]] = field(default_factory=dict)


class RV32IDatapathEngine:
    """Cycle-accurate single-cycle RV32I hardware model producing `DatapathState` per clock."""

    def __init__(self, ram_size: int = 65536) -> None:
        self.ram_size: int = ram_size
        self.ram: bytearray = bytearray(ram_size)
        self.regs: list[int] = [0] * 32
        self.pc: int = 0
        self.program_end: int = 0
        self.cycle_count: int = 0
        self.halted: bool = False
        self.halt_reason: str = ""
        self.breakpoints: set[int] = set()

        # Memory-Mapped I/O Peripheral Registers
        self.led_mask: int = 0x00
        self.dip_switch_mask: int = 0b00000101  # Default DIP switches SW2=1, SW0=1 (value = 5)
        self.uart_chars: list[str] = []

        # Performance counters (compatible with CLI grading reports)
        self.alu_DynamicCount: int = 0
        self.mem_DynamicCount: int = 0
        self.br_DynamicCount: int = 0
        self.br_TakenCount: int = 0

        self.state: DatapathState = DatapathState(dip_switch_mask=self.dip_switch_mask)
        self.reset(clear_ram=True)

    def reset(self, clear_ram: bool = False) -> None:
        if clear_ram:
            self.ram[:] = b"\x00" * self.ram_size
        for i in range(32):
            self.regs[i] = 0
        self.regs[2] = self.ram_size & MASK32  # sp = 0x00010000
        self.pc = 0
        self.cycle_count = 0
        self.halted = False
        self.halt_reason = ""
        self.led_mask = 0
        self.uart_chars.clear()
        self.alu_DynamicCount = 0
        self.mem_DynamicCount = 0
        self.br_DynamicCount = 0
        self.br_TakenCount = 0
        self.state = self._build_idle_state()

    def load_image(self, image: AssembledImage) -> None:
        self.ram[:] = b"\x00" * self.ram_size
        for idx, word in enumerate(image.words):
            struct.pack_into("<I", self.ram, image.base_addr + idx * 4, word & MASK32)
        self.program_end = image.base_addr + len(image.words) * 4
        self.reset(clear_ram=False)
        self.pc = image.base_addr

    def toggle_dip_bit(self, bit: int) -> int:
        """Flips bit `0..7` of the MMIO DIP Switch input peripheral (`0x10000008`)."""
        self.dip_switch_mask ^= 1 << (bit & 7)
        self.state.dip_switch_mask = self.dip_switch_mask
        if "MMIO" in self.state.block_details:
            self.state.block_details["MMIO"]["DIP_Switches_In (0x10000008)"] = self.dip_switch_mask
        return self.dip_switch_mask

    def write_register_live(self, reg_idx: int, value: int) -> None:
        """Live-edits register `x1..x31` during debugging (`x0` remains hardwired to 0)."""
        if reg_idx <= 0 or reg_idx >= 32:
            return
        self.regs[reg_idx] = value & MASK32
        self.state.modified_reg = reg_idx

    # --- Memory & MMIO Bus Helpers -------------------------------------------

    def _is_mmio(self, uaddr: int) -> bool:
        return uaddr in (
            MMIO_UART_TX, MMIO_GPIO_LEDS, MMIO_DIP_SWITCHES,
            MMIO_UART_TX_ALT, MMIO_GPIO_LEDS_ALT, MMIO_DIP_SWITCHES_ALT,
        )

    def read_mem(self, addr: int, width: int, signed: bool) -> tuple[int, bool]:
        uaddr = addr & MASK32
        if width > 1 and (uaddr % width) != 0:
            raise MisalignedAccessError(f"Misaligned {width}-byte load at 0x{uaddr:08X}")

        if uaddr in (MMIO_DIP_SWITCHES, MMIO_DIP_SWITCHES_ALT):
            val = self.dip_switch_mask & 0xFF
            return ((sign_extend(val, 8) & MASK32) if (width == 1 and signed) else val), True
        if uaddr in (MMIO_GPIO_LEDS, MMIO_GPIO_LEDS_ALT):
            val = self.led_mask & 0xFF
            return ((sign_extend(val, 8) & MASK32) if (width == 1 and signed) else val), True
        if uaddr in (MMIO_UART_TX, MMIO_UART_TX_ALT):
            return 0, True

        if uaddr + width > self.ram_size:
            raise SimulatorError(f"RAM read out of bounds at 0x{uaddr:08X}")

        if width == 1:
            (raw,) = struct.unpack_from("<B", self.ram, uaddr)
            return ((sign_extend(raw, 8) & MASK32) if signed else raw), False
        if width == 2:
            (raw,) = struct.unpack_from("<H", self.ram, uaddr)
            return ((sign_extend(raw, 16) & MASK32) if signed else raw), False
        (raw,) = struct.unpack_from("<I", self.ram, uaddr)
        return (raw & MASK32), False

    def write_mem(self, addr: int, width: int, value: int) -> bool:
        uaddr = addr & MASK32
        if width > 1 and (uaddr % width) != 0:
            raise MisalignedAccessError(f"Misaligned {width}-byte store at 0x{uaddr:08X}")

        if uaddr in (MMIO_UART_TX, MMIO_UART_TX_ALT):
            self.uart_chars.append(chr(value & 0xFF))
            return True
        if uaddr in (MMIO_GPIO_LEDS, MMIO_GPIO_LEDS_ALT):
            self.led_mask = value & 0xFF
            return True
        if uaddr in (MMIO_DIP_SWITCHES, MMIO_DIP_SWITCHES_ALT):
            return True

        if uaddr + width > self.ram_size:
            raise SimulatorError(f"RAM write out of bounds at 0x{uaddr:08X}")

        if width == 1:
            struct.pack_into("<B", self.ram, uaddr, value & 0xFF)
        elif width == 2:
            struct.pack_into("<H", self.ram, uaddr, value & 0xFFFF)
        else:
            struct.pack_into("<I", self.ram, uaddr, value & MASK32)
        return False

    def dump_ram_words(self, start_addr: int = 0, count: int = 64) -> list[tuple[int, int]]:
        base = start_addr & ~0x3
        out: list[tuple[int, int]] = []
        for i in range(count):
            a = base + i * 4
            if a + 4 > self.ram_size:
                break
            (w,) = struct.unpack_from("<I", self.ram, a)
            out.append((a, w & MASK32))
        return out

    # --- Single-Cycle Datapath Step ------------------------------------------

    def step_clock(self) -> DatapathState:
        """Executes 1 clock cycle and populates every bus, MUX, and control wire in `DatapathState`."""
        if self.halted:
            return self.state

        if self.program_end > 0 and self.pc >= self.program_end:
            self.halted = True
            self.halt_reason = "End of program reached"
            self.state.halted = True
            self.state.halt_reason = self.halt_reason
            return self.state

        pc_curr = self.pc & MASK32
        if (pc_curr % 4) != 0:
            raise MisalignedAccessError(f"Misaligned PC fetch at 0x{pc_curr:08X}")

        (raw_word,) = struct.unpack_from("<I", self.ram, pc_curr)
        if raw_word == 0:
            self.halted = True
            self.halt_reason = f"Fetched 0x00000000 at PC=0x{pc_curr:08X}"
            self.state.halted = True
            self.state.halt_reason = self.halt_reason
            return self.state

        inst = decode_word(raw_word)
        pc_plus4 = (pc_curr + 4) & MASK32

        rs1_val = 0 if inst.rs1 == 0 else (self.regs[inst.rs1] & MASK32)
        rs2_val = 0 if inst.rs2 == 0 else (self.regs[inst.rs2] & MASK32)
        imm_u32 = inst.imm & MASK32

        ctrl = {
            "RegWrite": 0,
            "ALUSrc": 0,
            "MemRead": 0,
            "MemWrite": 0,
            "MemToReg": 0,
            "Branch": 0,
            "Jump": 0,
            "PCSrc": 0,
        }
        active: set[str] = {"w_pc_out", "w_pc_to_imem", "w_pc_to_add4", "w_imem_inst"}

        alu_in_a = rs1_val
        alu_in_b = rs2_val
        alu_op = "ADD"
        alu_res = 0
        mem_addr = 0
        mem_read_val = 0
        mmio_hit = False
        wb_val = 0
        br_target = (pc_curr + inst.imm) & MASK32
        pc_next = pc_plus4
        mod_reg: int | None = None

        opc = inst.opcode

        if opc == OPCODE_OP:
            ctrl["RegWrite"] = 1
            alu_map = {
                "add": "ADD", "sub": "SUB", "sll": "SLL", "slt": "SLT", "sltu": "SLTU",
                "xor": "XOR", "srl": "SRL", "sra": "SRA", "or": "OR", "and": "AND",
            }
            alu_op = alu_map[inst.mnemonic]
            alu_res = execute_alu(alu_op, alu_in_a, alu_in_b)
            wb_val = alu_res
            self.alu_DynamicCount += 1
            active |= {
                "w_inst_rs1", "w_inst_rs2", "w_inst_rd",
                "w_rd1_to_alu", "w_rd2_to_mux", "w_mux_to_alu",
                "w_alu_to_wb", "w_wb_to_reg", "w_add4_to_muxpc", "w_muxpc_to_pc",
            }

        elif opc == OPCODE_OP_IMM:
            ctrl["RegWrite"] = 1
            ctrl["ALUSrc"] = 1
            alu_in_b = imm_u32
            imm_map = {
                "addi": "ADD", "slti": "SLT", "sltiu": "SLTU", "xori": "XOR",
                "ori": "OR", "andi": "AND", "slli": "SLL", "srli": "SRL", "srai": "SRA",
            }
            alu_op = imm_map[inst.mnemonic]
            alu_res = execute_alu(alu_op, alu_in_a, alu_in_b)
            wb_val = alu_res
            self.alu_DynamicCount += 1
            active |= {
                "w_inst_rs1", "w_inst_rd", "w_inst_imm",
                "w_rd1_to_alu", "w_imm_to_mux", "w_mux_to_alu",
                "w_alu_to_wb", "w_wb_to_reg", "w_add4_to_muxpc", "w_muxpc_to_pc",
            }

        elif opc == OPCODE_LOAD:
            ctrl["RegWrite"] = 1
            ctrl["ALUSrc"] = 1
            ctrl["MemRead"] = 1
            ctrl["MemToReg"] = 1
            alu_in_b = imm_u32
            alu_res = execute_alu("ADD", alu_in_a, alu_in_b)
            mem_addr = alu_res
            width_map = {"lb": (1, True), "lbu": (1, False), "lh": (2, True), "lhu": (2, False), "lw": (4, True)}
            w_bytes, is_signed = width_map[inst.mnemonic]
            mem_read_val, mmio_hit = self.read_mem(mem_addr, w_bytes, is_signed)
            wb_val = mem_read_val
            self.mem_DynamicCount += 1
            active |= {
                "w_inst_rs1", "w_inst_rd", "w_inst_imm",
                "w_rd1_to_alu", "w_imm_to_mux", "w_mux_to_alu",
                "w_alu_to_dmem", "w_dmem_to_wb", "w_wb_to_reg",
                "w_add4_to_muxpc", "w_muxpc_to_pc",
            }
            if mmio_hit:
                active.add("w_mmio_bus")

        elif opc == OPCODE_STORE:
            ctrl["ALUSrc"] = 1
            ctrl["MemWrite"] = 1
            alu_in_b = imm_u32
            alu_res = execute_alu("ADD", alu_in_a, alu_in_b)
            mem_addr = alu_res
            w_bytes = {"sb": 1, "sh": 2, "sw": 4}[inst.mnemonic]
            mmio_hit = self.write_mem(mem_addr, w_bytes, rs2_val)
            self.mem_DynamicCount += 1
            active |= {
                "w_inst_rs1", "w_inst_rs2", "w_inst_imm",
                "w_rd1_to_alu", "w_imm_to_mux", "w_mux_to_alu",
                "w_rd2_to_dmem", "w_alu_to_dmem",
                "w_add4_to_muxpc", "w_muxpc_to_pc",
            }
            if mmio_hit:
                active.add("w_mmio_bus")

        elif opc == OPCODE_BRANCH:
            ctrl["Branch"] = 1
            alu_op = "SUB"
            alu_res = execute_alu("SUB", alu_in_a, alu_in_b)
            s1, s2 = to_signed32(rs1_val), to_signed32(rs2_val)
            cond = {
                "beq": rs1_val == rs2_val,
                "bne": rs1_val != rs2_val,
                "blt": s1 < s2,
                "bge": s1 >= s2,
                "bltu": rs1_val < rs2_val,
                "bgeu": rs1_val >= rs2_val,
            }[inst.mnemonic]
            self.br_DynamicCount += 1
            active |= {
                "w_inst_rs1", "w_inst_rs2", "w_inst_imm",
                "w_rd1_to_alu", "w_rd2_to_mux", "w_mux_to_alu",
                "w_pc_to_addbr", "w_imm_to_addbr", "w_alu_zero",
            }
            if cond:
                ctrl["PCSrc"] = 1
                pc_next = br_target
                self.br_TakenCount += 1
                active |= {"w_addbr_to_muxpc", "w_muxpc_to_pc"}
            else:
                active |= {"w_add4_to_muxpc", "w_muxpc_to_pc"}

        elif opc == OPCODE_LUI:
            ctrl["RegWrite"] = 1
            ctrl["ALUSrc"] = 1
            alu_in_a = 0
            alu_in_b = imm_u32
            alu_res = imm_u32
            wb_val = alu_res
            self.alu_DynamicCount += 1
            active |= {
                "w_inst_rd", "w_inst_imm", "w_imm_to_mux", "w_mux_to_alu",
                "w_alu_to_wb", "w_wb_to_reg", "w_add4_to_muxpc", "w_muxpc_to_pc",
            }

        elif opc == OPCODE_AUIPC:
            ctrl["RegWrite"] = 1
            ctrl["ALUSrc"] = 1
            alu_in_a = pc_curr
            alu_in_b = imm_u32
            alu_res = (pc_curr + imm_u32) & MASK32
            wb_val = alu_res
            self.alu_DynamicCount += 1
            active |= {
                "w_inst_rd", "w_inst_imm", "w_pc_to_addbr", "w_imm_to_addbr",
                "w_alu_to_wb", "w_wb_to_reg", "w_add4_to_muxpc", "w_muxpc_to_pc",
            }

        elif opc == OPCODE_JAL:
            ctrl["RegWrite"] = 1
            ctrl["Jump"] = 1
            ctrl["PCSrc"] = 1
            wb_val = pc_plus4
            pc_next = br_target
            self.br_DynamicCount += 1
            self.br_TakenCount += 1
            active |= {
                "w_inst_rd", "w_inst_imm", "w_pc_to_addbr", "w_imm_to_addbr",
                "w_addbr_to_muxpc", "w_muxpc_to_pc", "w_pc4_to_wb", "w_wb_to_reg",
            }

        elif opc == OPCODE_JALR:
            ctrl["RegWrite"] = 1
            ctrl["ALUSrc"] = 1
            ctrl["Jump"] = 1
            ctrl["PCSrc"] = 1
            alu_in_b = imm_u32
            alu_res = ((rs1_val + inst.imm) & ~1) & MASK32
            br_target = alu_res
            wb_val = pc_plus4
            pc_next = br_target
            self.br_DynamicCount += 1
            self.br_TakenCount += 1
            active |= {
                "w_inst_rs1", "w_inst_rd", "w_inst_imm",
                "w_rd1_to_alu", "w_imm_to_mux", "w_mux_to_alu",
                "w_addbr_to_muxpc", "w_muxpc_to_pc", "w_pc4_to_wb", "w_wb_to_reg",
            }

        elif opc == OPCODE_SYSTEM:
            if inst.mnemonic == "ebreak":
                self.halted = True
                self.halt_reason = f"EBREAK at PC=0x{pc_curr:08X}"
            else:
                sys_id = self.regs[17] & MASK32
                a0_v = self.regs[10] & MASK32
                if sys_id == 1:
                    for ch in str(to_signed32(a0_v)):
                        self.uart_chars.append(ch)
                elif sys_id == 11:
                    self.uart_chars.append(chr(a0_v & 0xFF))
                else:
                    self.halted = True
                    self.halt_reason = f"ECALL halt at PC=0x{pc_curr:08X}"

        # Commit Register Writeback (x0 hardwired to 0)
        if ctrl["RegWrite"] and inst.rd != 0:
            self.regs[inst.rd] = wb_val & MASK32
            mod_reg = inst.rd
        self.regs[0] = 0

        self.pc = pc_next if not self.halted else pc_curr
        self.cycle_count += 1
        alu_zero = alu_res == 0

        wire_values: dict[str, int] = {
            "w_muxpc_to_pc": pc_next,
            "w_pc_out": pc_curr,
            "w_pc_to_imem": pc_curr,
            "w_pc_to_add4": pc_curr,
            "w_add4_to_muxpc": pc_plus4,
            "w_pc4_to_wb": pc_plus4,
            "w_imem_inst": raw_word,
            "w_inst_rs1": inst.rs1,
            "w_inst_rs2": inst.rs2,
            "w_inst_rd": inst.rd,
            "w_inst_imm": imm_u32,
            "w_rd1_to_alu": alu_in_a,
            "w_rd2_to_mux": rs2_val,
            "w_rd2_to_dmem": rs2_val,
            "w_imm_to_mux": imm_u32,
            "w_mux_to_alu": alu_in_b,
            "w_pc_to_addbr": pc_curr,
            "w_imm_to_addbr": imm_u32,
            "w_addbr_to_muxpc": br_target,
            "w_alu_zero": int(alu_zero),
            "w_alu_to_dmem": alu_res,
            "w_alu_to_wb": alu_res,
            "w_dmem_to_wb": mem_read_val,
            "w_wb_to_reg": wb_val,
            "w_mmio_bus": self.led_mask if ctrl["MemWrite"] else self.dip_switch_mask,
        }

        block_details: dict[str, dict[str, int | str]] = {
            "MUX_PC": {
                "In0 (PC + 4)": pc_plus4,
                "In1 (Branch/Jump Target)": br_target,
                "Select (PCSrc)": ctrl["PCSrc"],
                "Output (PC_Next)": pc_next,
            },
            "PC": {
                "Input_D (PC_Next)": pc_next,
                "Output_Q (PC_Current)": pc_curr,
            },
            "ADD_PC4": {
                "Operand_A (PC)": pc_curr,
                "Operand_B (Const 4)": 4,
                "Sum (PC + 4)": pc_plus4,
            },
            "IMEM": {
                "Address_In (PC)": pc_curr,
                "Instruction_Out": raw_word,
                "Disassembly": inst.disassemble(),
            },
            "CTRL": {
                "Opcode_In [6:0]": f"0b{opc:07b}",
                "Format / Mnemonic": f"{inst.fmt}-Type ({inst.mnemonic.upper()})",
                **ctrl,
            },
            "REGFILE": {
                f"Read_Reg1 (x{inst.rs1}/{ABI_NAMES[inst.rs1]})": rs1_val,
                f"Read_Reg2 (x{inst.rs2}/{ABI_NAMES[inst.rs2]})": rs2_val,
                f"Write_Reg (x{inst.rd}/{ABI_NAMES[inst.rd]})": wb_val,
                "RegWrite_Enable": ctrl["RegWrite"],
            },
            "IMMGEN": {
                "Instruction_Slice [31:7]": raw_word >> 7,
                "Imm32_SignExtended": imm_u32,
            },
            "MUX_ALUSRC": {
                "In0 (RD2 / rs2)": rs2_val,
                "In1 (Imm32)": imm_u32,
                "Select (ALUSrc)": ctrl["ALUSrc"],
                "Output (ALU_In_B)": alu_in_b,
            },
            "ADD_BR": {
                "Operand_A (PC)": pc_curr,
                "Operand_B (Imm32)": imm_u32,
                "Target_Out": br_target,
            },
            "ALU": {
                "ALU_Control_Op": alu_op,
                "Input_A": alu_in_a,
                "Input_B": alu_in_b,
                "ALU_Result": alu_res,
                "Zero_Flag": int(alu_zero),
            },
            "DMEM": {
                "Address_In": mem_addr,
                "Write_Data (rs2)": rs2_val,
                "MemRead / MemWrite": f"R={ctrl['MemRead']} / W={ctrl['MemWrite']}",
                "Read_Data_Out": mem_read_val,
            },
            "MUX_WB": {
                "In0 (ALU_Result)": alu_res,
                "In1 (DMEM_ReadData)": mem_read_val,
                "In2 (PC + 4 Link)": pc_plus4,
                "Select (MemToReg/Jump)": f"M2R={ctrl['MemToReg']}, J={ctrl['Jump']}",
                "Output (WB_Data)": wb_val,
            },
            "MMIO": {
                "LED_Out (0x10000004)": self.led_mask,
                "DIP_Switches_In (0x10000008)": self.dip_switch_mask,
            },
        }

        self.state = DatapathState(
            cycle=self.cycle_count,
            halted=self.halted,
            halt_reason=self.halt_reason,
            pc_current=pc_curr,
            pc_plus4=pc_plus4,
            pc_branch_target=br_target,
            pc_next=pc_next,
            instruction_word=raw_word,
            asm_text=inst.disassemble(),
            inst_format=inst.fmt,
            mnemonic=inst.mnemonic,
            opcode=opc,
            rd=inst.rd,
            rs1=inst.rs1,
            rs2=inst.rs2,
            rs1_data=rs1_val,
            rs2_data=rs2_val,
            imm_ext=imm_u32,
            alu_in_a=alu_in_a,
            alu_in_b=alu_in_b,
            alu_op=alu_op,
            alu_result=alu_res,
            alu_zero=alu_zero,
            mem_addr=mem_addr,
            mem_write_data=rs2_val,
            mem_read_data=mem_read_val,
            mmio_accessed=mmio_hit,
            wb_data=wb_val,
            modified_reg=mod_reg,
            led_mask=self.led_mask,
            dip_switch_mask=self.dip_switch_mask,
            ctrl=ctrl,
            active_wires=active,
            wire_values=wire_values,
            block_details=block_details,
        )
        return self.state

    def _build_idle_state(self) -> DatapathState:
        st = DatapathState(
            pc_current=self.pc,
            pc_plus4=(self.pc + 4) & MASK32,
            led_mask=self.led_mask,
            dip_switch_mask=self.dip_switch_mask,
        )
        st.block_details = {
            name: {"Status": "Idle (Reset) — Step Clock (F10) to drive signals"}
            for name in (
                "MUX_PC", "PC", "ADD_PC4", "IMEM", "CTRL", "REGFILE",
                "IMMGEN", "MUX_ALUSRC", "ADD_BR", "ALU", "DMEM", "MUX_WB", "MMIO",
            )
        }
        return st


# =============================================================================
# 4. INTERACTIVE IC DATAPATH CANVAS (EDA SCHEMATIC — ITEMCONFIG UPDATES ONLY)
# =============================================================================

EDA_BG: Final[str] = "#1E1E1E"
EDA_PANEL: Final[str] = "#252526"
EDA_BORDER: Final[str] = "#3E3E42"
EDA_TEXT: Final[str] = "#E5E7EB"
EDA_MUTED: Final[str] = "#9CA3AF"
WIRE_ACTIVE: Final[str] = "#00FF88"
WIRE_INACTIVE: Final[str] = "#3A3A3A"
CTRL_ACTIVE: Final[str] = "#38BDF8"
BLOCK_FILL: Final[str] = "#262932"
BLOCK_ACTIVE_BORDER: Final[str] = "#00FF88"
BLOCK_IDLE_BORDER: Final[str] = "#525866"


DEFAULT_DEMO_ASM: Final[str] = """\
# =========================================================================
# Demo Vi Mach RV32I: ADDI, ADD, LW, SW, BEQ + Cong tac DIP & Den LED MMIO
# - Dia chi 0x10000008: Doc 8 cong tac gat DIP Switches (click goc duoi!)
# - Dia chi 0x10000004: Xuat ra day 8 den LED tron tren ban mach
# - Dia chi 0x00000100: Bo nho Data Memory (RAM) luu bien tich luy
# =========================================================================

    .equ RAM_COUNTER,  0x00000100
    .equ MMIO_LEDS,    0x10000004
    .equ MMIO_SWITCH,  0x10000008

init:
    li   s0, RAM_COUNTER       # s0 = 0x00000100 (con tro Data Memory)
    li   s1, MMIO_LEDS         # s1 = 0x10000004 (dia chi 8 den LED)
    li   s2, MMIO_SWITCH       # s2 = 0x10000008 (dia chi 8 DIP Switches)
    addi t0, zero, 0           # t0 = 0 (gia tri khoi tao)
    addi t3, zero, 30          # t3 = nguong xoay vong (30)
    sw   t0, 0(s0)             # SW: Ghi 0 xuong RAM[0x100]

hardware_loop:
    lw   t0, 0(s0)             # LW: Doc gia tri tich luy hien tai tu RAM
    lw   t1, 0(s2)             # LW: Doc trang thai 8 cong tac DIP Switches
    addi t1, t1, 1             # ADDI: Tang buoc nhay them +1 (tranh dung yen khi SW=0)
    add  t2, t0, t1            # ADD: Tinh tong t2 = RAM_counter + (DIP + 1)
    sw   t2, 0(s0)             # SW: Luu ket qua moi xuong Data Memory
    sw   t2, 0(s1)             # SW: Xuat 8 bit thap ra day 8 bong den LED!
    beq  t2, t3, reset_counter # BEQ: Neu cham nguong 30 -> dat lai ve 0
    beq  zero, zero, hardware_loop

reset_counter:
    sw   zero, 0(s0)           # Xoa bo dem RAM ve 0
    beq  zero, zero, hardware_loop
"""


class DatapathCanvas(ttk.Frame):
    """Interactive RV32I IC Datapath Schematic with Pan, Zoom, Hover Tooltip & MMIO Switches."""

    def __init__(
        self,
        parent: tk.Widget,
        engine: RV32IDatapathEngine,
        on_dip_changed: Callable[[], None],
        on_block_selected: Callable[[str, dict[str, int | str]], None],
    ) -> None:
        super().__init__(parent)
        self.engine = engine
        self.on_dip_changed = on_dip_changed
        self.on_block_selected = on_block_selected

        self.zoom_level: float = 1.0
        self._drag_start: tuple[int, int] = (0, 0)
        self._drag_moved: bool = False

        # Persistent Canvas Object ID registries (never deleted during clock ticks)
        self.block_shapes: dict[str, int] = {}
        self.block_subtexts: dict[str, int] = {}
        self.wire_lines: dict[str, int] = {}
        self.wire_labels: dict[str, int] = {}
        self.ctrl_lines: dict[str, int] = {}
        self.ctrl_labels: dict[str, int] = {}
        self.led_bulbs: list[int] = []
        self.led_halos: list[int] = []
        self.led_hex_text: int = 0
        self.dip_knobs: list[int] = []
        self.dip_tracks: list[int] = []
        self.dip_bit_texts: list[int] = []
        self.dip_hex_text: int = 0

        self.wire_titles: dict[str, str] = {}
        self.block_titles: dict[str, str] = {}

        self.canvas = tk.Canvas(
            self,
            bg=EDA_BG,
            highlightthickness=1,
            highlightbackground=EDA_BORDER,
            cursor="fleur",
        )
        self.canvas.pack(fill=tk.BOTH, expand=True)

        # Floating EDA Signal Probe Tooltip
        self.tooltip = tk.Toplevel(self)
        self.tooltip.withdraw()
        self.tooltip.overrideredirect(True)
        self.tooltip.attributes("-topmost", True)
        self.tooltip_lbl = tk.Label(
            self.tooltip,
            text="",
            justify=tk.LEFT,
            bg="#111318",
            fg="#E5E7EB",
            font=("Consolas", 9),
            padx=10,
            pady=6,
            relief=tk.SOLID,
            bd=1,
        )
        self.tooltip_lbl.pack()

        self._build_schematic_once()
        self._bind_interactions()
        self.update_from_state(self.engine.state)

    # --- One-time Schematic Construction -------------------------------------

    def _build_schematic_once(self) -> None:
        # Subtle EDA background grid lines
        for gx in range(0, 1450, 50):
            self.canvas.create_line(
                gx, 0, gx, 780, fill="#24262B", width=1, tags=("schematic", "grid")
            )
        for gy in range(0, 800, 50):
            self.canvas.create_line(
                0, gy, 1450, gy, fill="#24262B", width=1, tags=("schematic", "grid")
            )

        # Header title inside schematic
        self.canvas.create_text(
            32, 22,
            text="RV32I SINGLE-CYCLE IC DATAPATH  (Drag: Pan  |  Scroll: Zoom  |  Hover: Signal Probe  |  Click Block: Pin Inspector)",
            anchor=tk.W,
            fill="#6B7280",
            font=("Consolas", 9, "bold"),
            tags=("schematic", "sc_text"),
        )

        # 1. Draw Orthogonal Data Buses FIRST so blocks sit crisply above wire endpoints
        wires_spec: list[tuple[str, str, list[int], tuple[int, int] | None]] = [
            ("w_add4_to_muxpc", "PC + 4 Bus", [325, 158, 355, 158, 355, 72, 24, 72, 24, 332, 45, 332], (190, 62)),
            ("w_addbr_to_muxpc", "Branch/Jump Target Bus", [885, 185, 915, 185, 915, 48, 12, 48, 12, 368, 45, 368], (470, 38)),
            ("w_muxpc_to_pc", "PC_Next -> PC.D", [78, 350, 115, 350], None),
            ("w_pc_out", "PC Current Output", [185, 350, 215, 350], (200, 334)),
            ("w_pc_to_imem", "PC -> IMEM.Addr", [215, 350, 250, 350], None),
            ("w_pc_to_add4", "PC -> Adder(+4)", [215, 350, 215, 142, 265, 142], None),
            ("w_pc_to_addbr", "PC -> Branch Adder", [215, 242, 785, 242, 785, 165, 815, 165], (700, 231)),
            ("w_pc4_to_wb", "PC + 4 Link -> WB MUX", [355, 158, 355, 72, 1218, 72, 1218, 408, 1240, 408], None),
            ("w_imem_inst", "Instruction[31:0] Trunk", [385, 365, 425, 365], (405, 347)),
            ("w_inst_rs1", "Inst[19:15] rs1", [425, 365, 425, 315, 485, 315], (454, 304)),
            ("w_inst_rs2", "Inst[24:20] rs2", [425, 365, 425, 355, 485, 355], (454, 344)),
            ("w_inst_rd", "Inst[11:7] rd", [425, 365, 425, 395, 485, 395], (454, 384)),
            ("w_inst_imm", "Inst[31:7] -> ImmGen", [425, 365, 425, 545, 495, 545], None),
            ("w_rd1_to_alu", "RegFile.RD1 -> ALU.A", [655, 330, 825, 330], (738, 316)),
            ("w_rd2_to_mux", "RegFile.RD2 -> MUX_ALUSrc", [655, 405, 740, 405], (696, 392)),
            ("w_rd2_to_dmem", "RegFile.RD2 -> DMEM.WD", [695, 405, 695, 492, 980, 492, 980, 430, 1005, 430], (840, 480)),
            ("w_imm_to_mux", "Imm32 -> MUX_ALUSrc", [645, 545, 716, 545, 716, 445, 740, 445], (680, 532)),
            ("w_imm_to_addbr", "Imm32 -> Branch Adder", [716, 445, 716, 205, 815, 205], None),
            ("w_mux_to_alu", "ALU Operand B", [774, 425, 825, 425], (800, 410)),
            ("w_alu_zero", "ALU Zero Flag", [935, 352, 968, 352], None),
            ("w_alu_to_dmem", "ALU Result -> DMEM.Addr", [935, 390, 1005, 390], (968, 375)),
            ("w_alu_to_wb", "ALU Bypass -> WB MUX", [968, 390, 968, 525, 1205, 525, 1205, 355, 1240, 355], (1090, 513)),
            ("w_dmem_to_wb", "DMEM.ReadData -> WB MUX", [1175, 382, 1240, 382], (1206, 368)),
            ("w_wb_to_reg", "Writeback Bus -> RegFile.WD3", [1276, 382, 1308, 382, 1308, 598, 456, 598, 456, 435, 485, 435], (880, 585)),
            ("w_mmio_bus", "MMIO I/O Bus (LEDs & Switches)", [1090, 465, 1090, 635], (1142, 555)),
        ]

        for w_id, title, coords, lbl_pos in wires_spec:
            self.wire_titles[w_id] = title
            line_item = self.canvas.create_line(
                *coords,
                fill=WIRE_INACTIVE,
                width=1.8,
                capstyle=tk.ROUND,
                joinstyle=tk.MITER,
                arrow=tk.LAST,
                arrowshape=(7, 9, 3),
                tags=("schematic", "wire", f"wire:{w_id}"),
            )
            self.wire_lines[w_id] = line_item
            if lbl_pos is not None:
                txt_item = self.canvas.create_text(
                    lbl_pos[0],
                    lbl_pos[1],
                    text="0x00000000",
                    fill="#52525B",
                    font=("Consolas", 8),
                    tags=("schematic", "sc_text", f"wire:{w_id}"),
                )
                self.wire_labels[w_id] = txt_item

        # Opcode feed into Control Unit
        self.canvas.create_line(
            425, 315, 425, 150, 475, 150,
            fill="#6366F1", width=1.8, arrow=tk.LAST, tags=("schematic",)
        )
        self.canvas.create_text(
            448, 138, text="op[6:0]", fill="#818CF8", font=("Consolas", 8), tags=("schematic", "sc_text")
        )

        # 2. Dashed Control Unit Signals
        ctrl_specs: list[tuple[str, list[int], tuple[int, int]]] = [
            ("PCSrc", [475, 120, 61, 120, 61, 317], (255, 109)),
            ("RegWrite", [555, 208, 555, 285], (592, 258)),
            ("ALUSrc", [635, 175, 757, 175, 757, 392], (757, 275)),
            ("Branch", [635, 148, 968, 148, 968, 352], (968, 252)),
            ("MemRead", [635, 132, 1065, 132, 1065, 290], (1035, 120)),
            ("MemWrite", [635, 116, 1118, 116, 1118, 290], (1145, 120)),
            ("MemToReg", [635, 100, 1258, 100, 1258, 342], (1258, 220)),
        ]

        for sig, coords, lpos in ctrl_specs:
            cid = self.canvas.create_line(
                *coords,
                fill=WIRE_INACTIVE,
                width=1.4,
                dash=(5, 3),
                arrow=tk.LAST,
                tags=("schematic", "ctrl"),
            )
            tid = self.canvas.create_text(
                lpos[0], lpos[1],
                text=f"{sig}=0",
                fill="#6B7280",
                font=("Consolas", 8),
                tags=("schematic", "sc_text"),
            )
            self.ctrl_lines[sig] = cid
            self.ctrl_labels[sig] = tid

        # 3. Hardware IC Functional Blocks
        self._create_mux("MUX_PC", "MUX\nPC", 45, 310, 78, 390, ("0", "1"))
        self._create_rect_block("PC", "PC", "0x00000000", 115, 300, 185, 405, clocked=True)
        self._create_adder_polygon("ADD_PC4", "+4", 265, 122, 325, 194)
        self.canvas.create_text(
            245, 178, text="4", fill="#9CA3AF", font=("Consolas", 9, "bold"), tags=("schematic", "sc_text")
        )
        self.canvas.create_line(253, 178, 265, 178, fill="#6B7280", width=1.5, tags=("schematic",))

        self._create_rect_block("IMEM", "Instruction\nMemory (IMEM)", "nop", 250, 285, 385, 445)
        self._create_ctrl_unit("CTRL", 475, 92, 635, 208)
        self._create_rect_block(
            "REGFILE", "Register File\n(32 x 32-bit)", "x0 = 0", 485, 285, 655, 465, clocked=True
        )
        self._create_rect_block("IMMGEN", "Immediate Gen\n(Sign-Extend)", "0x00000000", 495, 510, 645, 582)
        self._create_mux("MUX_ALUSRC", "MUX\nALU", 740, 385, 774, 465, ("0", "1"))
        self._create_adder_polygon("ADD_BR", "Add\nBr", 815, 145, 885, 225)
        self._create_alu_polygon("ALU", 825, 295, 935, 465)
        self._create_rect_block(
            "DMEM", "Data Memory\n(DMEM + MMIO)", "64 KiB LE", 1005, 290, 1175, 465, clocked=True
        )
        self._create_mux("MUX_WB", "MUX\nWB", 1240, 336, 1276, 425, ("0", "1", "2"))

        # Pin annotations on RegFile & DMEM
        pin_labels = [
            (504, 315, "rs1"), (504, 355, "rs2"), (502, 395, "rd"), (507, 435, "WD3"),
            (635, 330, "RD1"), (635, 405, "RD2"),
            (1028, 390, "Addr"), (1025, 430, "WD"), (1152, 382, "RD"),
        ]
        for px, py, ptxt in pin_labels:
            self.canvas.create_text(
                px, py, text=ptxt, fill="#9CA3AF", font=("Consolas", 8), tags=("schematic", "sc_text")
            )

        # 4. Bottom Memory-Mapped I/O Hardware Dock (8 DIP Switches + 8 LEDs)
        self._build_mmio_peripherals()

    def _create_rect_block(
        self,
        block_id: str,
        title: str,
        subtitle: str,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        clocked: bool = False,
    ) -> None:
        self.block_titles[block_id] = title.replace("\n", " ")
        tags = ("schematic", "block", f"block:{block_id}")
        rect = self.canvas.create_rectangle(
            x1, y1, x2, y2, fill=BLOCK_FILL, outline=BLOCK_IDLE_BORDER, width=2, tags=tags
        )
        self.block_shapes[block_id] = rect
        cx = (x1 + x2) // 2
        self.canvas.create_text(
            cx, y1 + 26, text=title, fill=EDA_TEXT, justify=tk.CENTER,
            font=("Segoe UI", 9, "bold"), tags=tags + ("sc_text",),
        )
        sub = self.canvas.create_text(
            cx, y2 - 22, text=subtitle, fill="#38BDF8",
            font=("Consolas", 8, "bold"), tags=tags + ("sc_text",),
        )
        self.block_subtexts[block_id] = sub
        if clocked:
            self.canvas.create_polygon(
                cx - 7, y2, cx, y2 - 10, cx + 7, y2,
                fill="", outline="#9CA3AF", width=1.4, tags=tags,
            )

    def _create_ctrl_unit(self, block_id: str, x1: int, y1: int, x2: int, y2: int) -> None:
        self.block_titles[block_id] = "Main Control Unit"
        tags = ("schematic", "block", f"block:{block_id}")
        oval = self.canvas.create_oval(
            x1, y1, x2, y2, fill="#1E293B", outline="#38BDF8", width=2, tags=tags
        )
        self.block_shapes[block_id] = oval
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        self.canvas.create_text(
            cx, cy - 10, text="Control Unit", fill="#F8FAFC",
            font=("Segoe UI", 9, "bold"), tags=tags + ("sc_text",),
        )
        sub = self.canvas.create_text(
            cx, cy + 14, text="I-Type", fill="#38BDF8",
            font=("Consolas", 8, "bold"), tags=tags + ("sc_text",),
        )
        self.block_subtexts[block_id] = sub

    def _create_mux(
        self,
        block_id: str,
        label: str,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        ports: tuple[str, ...],
    ) -> None:
        self.block_titles[block_id] = label.replace("\n", " ")
        tags = ("schematic", "block", f"block:{block_id}")
        poly = self.canvas.create_polygon(
            x1, y1, x2, y1 + 14, x2, y2 - 14, x1, y2,
            fill="#2B303B", outline=BLOCK_IDLE_BORDER, width=2, tags=tags,
        )
        self.block_shapes[block_id] = poly
        step = (y2 - y1) / (len(ports) + 1)
        for i, p in enumerate(ports, start=1):
            self.canvas.create_text(
                x1 + 9, y1 + i * step, text=p, fill="#9CA3AF",
                font=("Consolas", 7, "bold"), tags=tags + ("sc_text",),
            )

    def _create_adder_polygon(self, block_id: str, title: str, x1: int, y1: int, x2: int, y2: int) -> None:
        self.block_titles[block_id] = f"Adder ({title.replace(chr(10), ' ')})"
        tags = ("schematic", "block", f"block:{block_id}")
        ym = (y1 + y2) // 2
        poly = self.canvas.create_polygon(
            x1, y1, x2, y1 + 18, x2, y2 - 18, x1, y2,
            x1, ym + 10, x1 + 12, ym, x1, ym - 10,
            fill="#262932", outline=BLOCK_IDLE_BORDER, width=2, tags=tags,
        )
        self.block_shapes[block_id] = poly
        self.canvas.create_text(
            (x1 + x2) // 2 + 4, ym, text=title, fill=EDA_TEXT, justify=tk.CENTER,
            font=("Consolas", 8, "bold"), tags=tags + ("sc_text",),
        )

    def _create_alu_polygon(self, block_id: str, x1: int, y1: int, x2: int, y2: int) -> None:
        """Draws the signature V-notched slanted trapezoid polygon of a hardware ALU."""
        self.block_titles[block_id] = "32-Bit Arithmetic Logic Unit (ALU)"
        tags = ("schematic", "block", f"block:{block_id}")
        ym = (y1 + y2) // 2
        poly = self.canvas.create_polygon(
            x1, y1,
            x2, y1 + 38,
            x2, y2 - 38,
            x1, y2,
            x1, ym + 20,
            x1 + 24, ym,
            x1, ym - 20,
            fill="#262932",
            outline=BLOCK_IDLE_BORDER,
            width=2.2,
            tags=tags,
        )
        self.block_shapes[block_id] = poly
        cx = (x1 + x2) // 2 + 8
        self.canvas.create_text(
            cx, ym - 14, text="ALU", fill="#F8FAFC",
            font=("Segoe UI", 11, "bold"), tags=tags + ("sc_text",),
        )
        sub = self.canvas.create_text(
            cx, ym + 12, text="ADD", fill=WIRE_ACTIVE,
            font=("Consolas", 9, "bold"), tags=tags + ("sc_text",),
        )
        self.block_subtexts[block_id] = sub
        self.canvas.create_text(
            x2 - 18, y1 + 57, text="Zero", fill="#9CA3AF",
            font=("Consolas", 7), tags=tags + ("sc_text",),
        )

    def _build_mmio_peripherals(self) -> None:
        """Draws 8 clickable DIP Switches (0x10000008) & 8 glowing Circular LEDs (0x10000004)."""
        self.block_titles["MMIO"] = "Memory-Mapped I/O Peripherals (DIP Switches & 8-LED Array)"

        # DIP Switch Bank (Left-Bottom)
        self.canvas.create_rectangle(
            115, 635, 675, 738,
            fill="#1B1E26", outline="#3E3E42", width=1.6,
            tags=("schematic", "block", "block:MMIO"),
        )
        self.canvas.create_text(
            130, 652,
            text="MMIO 8-DIP SWITCHES (0x10000008) — Click Switch to Toggle Input:",
            anchor=tk.W, fill="#9CA3AF", font=("Segoe UI", 8, "bold"),
            tags=("schematic", "sc_text"),
        )
        self.dip_hex_text = self.canvas.create_text(
            660, 652, text="0x05", anchor=tk.E, fill=WIRE_ACTIVE,
            font=("Consolas", 9, "bold"), tags=("schematic", "sc_text"),
        )

        self.dip_tracks.clear()
        self.dip_knobs.clear()
        self.dip_bit_texts.clear()

        for idx in range(8):
            bit = 7 - idx  # Display SW7 .. SW0 left-to-right
            sx = 148 + idx * 64
            sy = 672
            sw_tags = ("schematic", f"dip:{bit}")
            track = self.canvas.create_rectangle(
                sx, sy, sx + 28, sy + 42,
                fill="#111318", outline="#6B7280", width=1.4, tags=sw_tags,
            )
            knob = self.canvas.create_rectangle(
                sx + 3, sy + 22, sx + 25, sy + 39,
                fill="#4B5563", outline="#9CA3AF", width=1, tags=sw_tags,
            )
            btxt = self.canvas.create_text(
                sx + 14, sy + 53,
                text=f"SW{bit}:0", fill="#9CA3AF",
                font=("Consolas", 8, "bold"), tags=sw_tags + ("sc_text",),
            )
            self.dip_tracks.append(track)
            self.dip_knobs.append(knob)
            self.dip_bit_texts.append(btxt)

        # 8-LED Bank (Right-Bottom)
        self.canvas.create_rectangle(
            725, 635, 1285, 738,
            fill="#1B1E26", outline="#3E3E42", width=1.6,
            tags=("schematic", "block", "block:MMIO"),
        )
        self.canvas.create_text(
            740, 652,
            text="MMIO 8-LED OUTPUT ARRAY (0x10000004):",
            anchor=tk.W, fill="#9CA3AF", font=("Segoe UI", 8, "bold"),
            tags=("schematic", "sc_text"),
        )
        self.led_hex_text = self.canvas.create_text(
            1270, 652, text="0x00 (0b00000000)", anchor=tk.E, fill=WIRE_ACTIVE,
            font=("Consolas", 9, "bold"), tags=("schematic", "sc_text"),
        )

        self.led_halos.clear()
        self.led_bulbs.clear()
        for idx in range(8):
            bit = 7 - idx
            lx = 758 + idx * 64
            ly = 675
            halo = self.canvas.create_oval(
                lx - 4, ly - 4, lx + 32, ly + 32,
                fill="", outline="#272A30", width=2,
                tags=("schematic", "block:MMIO"),
            )
            bulb = self.canvas.create_oval(
                lx, ly, lx + 28, ly + 28,
                fill="#2D3139", outline="#525866", width=1.5,
                tags=("schematic", "block:MMIO"),
            )
            self.canvas.create_text(
                lx + 14, ly + 42,
                text=f"D{bit}", fill="#9CA3AF",
                font=("Consolas", 8, "bold"), tags=("schematic", "sc_text"),
            )
            self.led_halos.append(halo)
            self.led_bulbs.append(bulb)

    # --- Fast Differential Update via `itemconfig()` -------------------------

    def update_from_state(self, st: DatapathState) -> None:
        """Updates wire colors, labels, control lines, block badges, LEDs & DIP switches in place."""
        active_w = max(2.2, 3.0 * self.zoom_level)
        idle_w = max(1.1, 1.6 * self.zoom_level)

        for w_id, line_item in self.wire_lines.items():
            is_on = w_id in st.active_wires
            self.canvas.itemconfig(
                line_item,
                fill=WIRE_ACTIVE if is_on else WIRE_INACTIVE,
                width=active_w if is_on else idle_w,
            )
            lbl_item = self.wire_labels.get(w_id)
            if lbl_item is not None:
                val = st.wire_values.get(w_id, 0) & MASK32
                short_txt = f"x{val}" if w_id in ("w_inst_rs1", "w_inst_rs2", "w_inst_rd") else f"0x{val:08X}"
                self.canvas.itemconfig(
                    lbl_item,
                    text=short_txt,
                    fill="#A7F3D0" if is_on else "#52525B",
                )

        for sig, cid in self.ctrl_lines.items():
            bit_val = st.ctrl.get(sig, 0)
            self.canvas.itemconfig(cid, fill=CTRL_ACTIVE if bit_val else WIRE_INACTIVE)
            self.canvas.itemconfig(
                self.ctrl_labels[sig],
                text=f"{sig}={bit_val}",
                fill=CTRL_ACTIVE if bit_val else "#52525B",
            )

        # Update dynamic subtitles inside hardware blocks
        self.canvas.itemconfig(self.block_subtexts["PC"], text=f"0x{st.pc_current:08X}")
        self.canvas.itemconfig(self.block_subtexts["IMEM"], text=st.asm_text[:20])
        self.canvas.itemconfig(
            self.block_subtexts["CTRL"], text=f"{st.inst_format}: {st.mnemonic.upper()}"
        )
        reg_sub = (
            f"W: {ABI_NAMES[st.modified_reg]}=0x{st.wb_data:X}"
            if st.modified_reg is not None
            else f"rs1={ABI_NAMES[st.rs1]} rs2={ABI_NAMES[st.rs2]}"
        )
        self.canvas.itemconfig(self.block_subtexts["REGFILE"], text=reg_sub)
        self.canvas.itemconfig(self.block_subtexts["IMMGEN"], text=f"0x{st.imm_ext:08X}")
        self.canvas.itemconfig(self.block_subtexts["ALU"], text=f"{st.alu_op} -> 0x{st.alu_result:X}")

        # Highlight active blocks' outlines
        active_blocks = {"PC", "IMEM", "CTRL", "REGFILE", "ALU", "MUX_PC"}
        if st.ctrl.get("ALUSrc"):
            active_blocks |= {"IMMGEN", "MUX_ALUSRC"}
        if st.ctrl.get("MemRead") or st.ctrl.get("MemWrite"):
            active_blocks.add("DMEM")
        if st.ctrl.get("RegWrite"):
            active_blocks.add("MUX_WB")
        if st.ctrl.get("Branch") or st.ctrl.get("Jump"):
            active_blocks.add("ADD_BR")

        for b_id, shape_id in self.block_shapes.items():
            if b_id == "CTRL":
                continue
            self.canvas.itemconfig(
                shape_id,
                outline=BLOCK_ACTIVE_BORDER if (st.cycle > 0 and b_id in active_blocks) else BLOCK_IDLE_BORDER,
            )

        self._refresh_leds_and_switches(st.led_mask, st.dip_switch_mask)

    def _refresh_leds_and_switches(self, led_mask: int, dip_mask: int) -> None:
        self.canvas.itemconfig(
            self.led_hex_text, text=f"0x{led_mask:02X} (0b{led_mask:08b})"
        )
        for idx in range(8):
            bit = 7 - idx
            lit = bool((led_mask >> bit) & 1)
            self.canvas.itemconfig(
                self.led_bulbs[idx],
                fill=WIRE_ACTIVE if lit else "#2D3139",
                outline="#A7F3D0" if lit else "#525866",
            )
            self.canvas.itemconfig(
                self.led_halos[idx],
                outline="#059669" if lit else "#23262E",
            )

        self.canvas.itemconfig(self.dip_hex_text, text=f"0x{dip_mask:02X} ({dip_mask})")
        for idx in range(8):
            bit = 7 - idx
            on = bool((dip_mask >> bit) & 1)
            tx1, ty1, tx2, ty2 = self.canvas.coords(self.dip_tracks[idx])
            pad = (tx2 - tx1) * 0.11
            knob_h = (ty2 - ty1) * 0.42
            if on:
                ky1, ky2 = ty1 + pad, ty1 + pad + knob_h
            else:
                ky1, ky2 = ty2 - pad - knob_h, ty2 - pad
            self.canvas.coords(self.dip_knobs[idx], tx1 + pad, ky1, tx2 - pad, ky2)
            self.canvas.itemconfig(
                self.dip_knobs[idx],
                fill=WIRE_ACTIVE if on else "#4B5563",
                outline="#D1FAE5" if on else "#9CA3AF",
            )
            self.canvas.itemconfig(
                self.dip_bit_texts[idx],
                text=f"SW{bit}:{1 if on else 0}",
                fill=WIRE_ACTIVE if on else "#9CA3AF",
            )

    # --- Pan, Scroll Zoom, Hover Tooltip & Click-to-Inspect ------------------

    def _bind_interactions(self) -> None:
        self.canvas.bind("<ButtonPress-1>", self._on_left_press)
        self.canvas.bind("<B1-Motion>", self._on_left_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_left_release)

        self.canvas.bind("<ButtonPress-2>", self._on_pan_press)
        self.canvas.bind("<B2-Motion>", self._on_pan_motion)
        self.canvas.bind("<ButtonPress-3>", self._on_pan_press)
        self.canvas.bind("<B3-Motion>", self._on_pan_motion)

        self.canvas.bind("<MouseWheel>", self._on_mouse_wheel)
        self.canvas.bind("<Button-4>", lambda e: self._apply_zoom(e.x, e.y, 1.1))
        self.canvas.bind("<Button-5>", lambda e: self._apply_zoom(e.x, e.y, 1 / 1.1))

        self.canvas.bind("<Motion>", self._on_hover_motion)
        self.canvas.bind("<Leave>", lambda _e: self.tooltip.withdraw())

    def reset_view(self) -> None:
        if self.zoom_level != 1.0:
            inv = 1.0 / self.zoom_level
            self.canvas.scale("schematic", 0, 0, inv, inv)
            self.zoom_level = 1.0
        bbox = self.canvas.bbox("grid")
        if bbox:
            self.canvas.move("schematic", -bbox[0], -bbox[1])
        self.update_from_state(self.engine.state)

    def _on_left_press(self, event: tk.Event) -> None:
        self._drag_start = (event.x, event.y)
        self._drag_moved = False

    def _on_left_drag(self, event: tk.Event) -> None:
        dx = event.x - self._drag_start[0]
        dy = event.y - self._drag_start[1]
        if not self._drag_moved and (abs(dx) > 4 or abs(dy) > 4):
            self._drag_moved = True
        if self._drag_moved:
            self.tooltip.withdraw()
            self.canvas.move("schematic", dx, dy)
            self._drag_start = (event.x, event.y)

    def _on_left_release(self, event: tk.Event) -> None:
        if self._drag_moved:
            return
        tags = self._tags_under_pointer(event.x, event.y)
        for t in tags:
            if t.startswith("dip:"):
                bit = int(t.split(":")[1])
                self.engine.toggle_dip_bit(bit)
                self._refresh_leds_and_switches(
                    self.engine.led_mask, self.engine.dip_switch_mask
                )
                self.on_dip_changed()
                return
        for t in tags:
            if t.startswith("block:"):
                b_id = t.split(":")[1]
                details = self.engine.state.block_details.get(b_id, {})
                self.on_block_selected(self.block_titles.get(b_id, b_id), details)
                return

    def _on_pan_press(self, event: tk.Event) -> None:
        self._drag_start = (event.x, event.y)

    def _on_pan_motion(self, event: tk.Event) -> None:
        dx = event.x - self._drag_start[0]
        dy = event.y - self._drag_start[1]
        self.canvas.move("schematic", dx, dy)
        self._drag_start = (event.x, event.y)

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        factor = 1.12 if event.delta > 0 else (1.0 / 1.12)
        self._apply_zoom(event.x, event.y, factor)

    def _apply_zoom(self, cx: int, cy: int, factor: float) -> None:
        next_zoom = self.zoom_level * factor
        if not 0.48 <= next_zoom <= 2.4:
            return
        self.zoom_level = next_zoom
        self.canvas.scale("schematic", cx, cy, factor, factor)
        self.update_from_state(self.engine.state)

    def _tags_under_pointer(self, x: int, y: int) -> tuple[str, ...]:
        items = self.canvas.find_overlapping(x - 4, y - 4, x + 4, y + 4)
        collected: list[str] = []
        for item in reversed(items):
            collected.extend(self.canvas.gettags(item))
        return tuple(collected)

    def _on_hover_motion(self, event: tk.Event) -> None:
        tags = self._tags_under_pointer(event.x, event.y)
        st = self.engine.state

        for t in tags:
            if t.startswith("wire:"):
                w_id = t.split(":")[1]
                val = st.wire_values.get(w_id, 0)
                active_str = "ACTIVE (#00FF88)" if w_id in st.active_wires else "INACTIVE"
                title = self.wire_titles.get(w_id, w_id)
                text = f"[WIRE] {title}  ({active_str})\n{format_value_triplet(val)}"
                self._show_tooltip(event.x_root + 16, event.y_root + 14, text)
                return

        for t in tags:
            if t.startswith("block:"):
                b_id = t.split(":")[1]
                title = self.block_titles.get(b_id, b_id)
                details = st.block_details.get(b_id, {})
                lines = [f"[IC BLOCK] {title}  (Click for full pin table)"]
                for k, v in list(details.items())[:5]:
                    if isinstance(v, int):
                        lines.append(f"  {k}: 0x{v & MASK32:08X} ({to_signed32(v)})")
                    else:
                        lines.append(f"  {k}: {v}")
                self._show_tooltip(event.x_root + 16, event.y_root + 14, "\n".join(lines))
                return

        self.tooltip.withdraw()

    def _show_tooltip(self, screen_x: int, screen_y: int, text: str) -> None:
        self.tooltip_lbl.configure(text=text)
        self.tooltip.geometry(f"+{screen_x}+{screen_y}")
        self.tooltip.deiconify()


# =============================================================================
# 5. MAIN EDA IDE WINDOW (TOOLBAR + CODE/BREAKPOINTS + IC CANVAS + INSPECTOR)
# =============================================================================

class MainWindow:
    """Complete Vivado-inspired Dark Theme RV32I IC Datapath Visual Simulator."""

    def __init__(self, root: tk.Tk, initial_asm_path: Path | None = None) -> None:
        self.root = root
        self.root.title("RISC-V RV32I Interactive IC Datapath Simulator — EDA Dark Edition")
        self.root.geometry("1600x920")
        self.root.minsize(1240, 740)
        self.root.configure(bg=EDA_BG)

        self.assembler = TwoPassAssembler()
        self.engine = RV32IDatapathEngine()
        self.image: AssembledImage | None = None

        self.auto_run_job: str | None = None
        self.freq_hz_var = tk.DoubleVar(value=4.0)
        self.num_fmt_var = tk.StringVar(value="Hexadecimal")
        self.ram_base_var = tk.StringVar(value="0x00000100")
        self.clock_readout_var = tk.StringVar(
            value="Cycle: 00000  |  PC: 0x00000000  |  Instruction: Ready"
        )
        self.status_var = tk.StringVar(value="EDA Ready — Click 'Step Clock (F10)' or 'Auto Run (F5)'")
        self.breakpoint_lines: set[int] = set()

        self._setup_dark_ttk_theme()
        self._build_toolbar()
        self._build_main_workspace()
        self._build_statusbar()
        self._bind_hotkeys()

        if initial_asm_path and initial_asm_path.exists():
            self.code_text.insert("1.0", initial_asm_path.read_text(encoding="utf-8"))
        else:
            self.code_text.insert("1.0", DEFAULT_DEMO_ASM)

        self.assemble_and_load()

    def _setup_dark_ttk_theme(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        style.configure(".", background=EDA_BG, foreground=EDA_TEXT, fieldbackground=EDA_PANEL)
        style.configure("TFrame", background=EDA_BG)
        style.configure("Panel.TFrame", background=EDA_PANEL)
        style.configure("TLabel", background=EDA_BG, foreground=EDA_TEXT, font=("Segoe UI", 9))
        style.configure(
            "Banner.TLabel",
            background="#14161B",
            foreground=WIRE_ACTIVE,
            font=("Consolas", 10, "bold"),
            padding=(10, 5),
        )
        style.configure(
            "Eda.TButton",
            background="#2D333B",
            foreground="#F3F4F6",
            bordercolor="#444C56",
            focusthickness=0,
            padding=(10, 5),
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "Eda.TButton",
            background=[("active", "#059669"), ("pressed", "#047857")],
            foreground=[("active", "#FFFFFF")],
        )
        style.configure(
            "Treeview",
            background="#181A20",
            fieldbackground="#181A20",
            foreground="#E5E7EB",
            bordercolor=EDA_BORDER,
            rowheight=22,
            font=("Consolas", 9),
        )
        style.configure(
            "Treeview.Heading",
            background="#252830",
            foreground="#93C5FD",
            font=("Segoe UI", 9, "bold"),
        )
        style.map("Treeview", background=[("selected", "#264F78")])

    # --- 1. Top Control Toolbar ----------------------------------------------

    def _build_toolbar(self) -> None:
        bar = ttk.Frame(self.root, padding=(10, 7))
        bar.pack(side=tk.TOP, fill=tk.X)

        ttk.Button(
            bar, text="Assemble / Load", style="Eda.TButton", command=self.assemble_and_load
        ).pack(side=tk.LEFT, padx=3)
        ttk.Button(
            bar, text="Step Clock (F10)", style="Eda.TButton", command=self.step_clock
        ).pack(side=tk.LEFT, padx=3)
        self.run_btn = ttk.Button(
            bar, text="Auto Run (F5)", style="Eda.TButton", command=self.toggle_auto_run
        )
        self.run_btn.pack(side=tk.LEFT, padx=3)
        ttk.Button(bar, text="Reset", style="Eda.TButton", command=self.reset_simulation).pack(
            side=tk.LEFT, padx=3
        )
        ttk.Button(bar, text="Open .asm", command=self.open_asm_file).pack(side=tk.LEFT, padx=(8, 2))
        ttk.Button(
            bar, text="Fit Circuit", command=lambda: self.datapath_canvas.reset_view()
        ).pack(side=tk.LEFT, padx=2)

        # Clock Frequency Scale (0.5 Hz .. 20 Hz)
        freq_frame = ttk.Frame(bar)
        freq_frame.pack(side=tk.LEFT, padx=(14, 6))
        ttk.Label(freq_frame, text="Clock (Hz):").pack(side=tk.LEFT, padx=(0, 4))
        self.freq_scale = tk.Scale(
            freq_frame,
            from_=0.5,
            to=20.0,
            resolution=0.5,
            orient=tk.HORIZONTAL,
            variable=self.freq_hz_var,
            length=145,
            bg=EDA_BG,
            fg=WIRE_ACTIVE,
            troughcolor="#2D333B",
            highlightthickness=0,
            font=("Consolas", 8),
        )
        self.freq_scale.pack(side=tk.LEFT)

        ttk.Label(bar, textvariable=self.clock_readout_var, style="Banner.TLabel").pack(
            side=tk.RIGHT, padx=4
        )

    # --- 2, 3, 4. Three-Column Workspace -------------------------------------

    def _build_main_workspace(self) -> None:
        paned = tk.PanedWindow(
            self.root,
            orient=tk.HORIZONTAL,
            bg=EDA_BORDER,
            sashwidth=5,
            sashrelief=tk.FLAT,
        )
        paned.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=4)

        # --- LEFT COLUMN: Assembly Editor & Line-Click Breakpoints -----------
        left_col = ttk.Frame(paned, padding=4)
        paned.add(left_col, width=360, minsize=270)

        ttk.Label(
            left_col,
            text="ASSEMBLY & BREAKPOINTS (Click Line # for ●)",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor=tk.W, pady=(0, 4))

        ed_container = tk.Frame(left_col, bg="#14161B", highlightbackground=EDA_BORDER, highlightthickness=1)
        ed_container.pack(fill=tk.BOTH, expand=True)

        self.gutter = tk.Canvas(
            ed_container, width=46, bg="#181A20", highlightthickness=0, cursor="hand2"
        )
        self.gutter.pack(side=tk.LEFT, fill=tk.Y)

        self.code_text = tk.Text(
            ed_container,
            wrap=tk.NONE,
            bg="#14161B",
            fg="#E2E8F0",
            insertbackground=WIRE_ACTIVE,
            selectbackground="#264F78",
            font=("Consolas", 10),
            undo=True,
            padx=6,
            pady=4,
            relief=tk.FLAT,
        )
        ed_scroll = ttk.Scrollbar(ed_container, orient=tk.VERTICAL, command=self._on_editor_scroll)
        self.code_text.configure(yscrollcommand=self._on_text_yscroll)
        self._ed_scrollbar = ed_scroll

        self.code_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ed_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.code_text.tag_configure("active_pc", background="#1E3A5F", foreground="#FFFFFF")
        self.code_text.tag_configure("bp_line", background="#3B181E")

        self.gutter.bind("<Button-1>", self._on_gutter_click)
        self.code_text.bind("<KeyRelease>", lambda _e: self._redraw_gutter())
        self.code_text.bind("<MouseWheel>", lambda _e: self.root.after_idle(self._redraw_gutter))

        # Selected Block Pin-Level Detail Readout at bottom of Left Column
        ttk.Label(
            left_col, text="IC BLOCK SIGNAL INSPECTOR", font=("Segoe UI", 9, "bold")
        ).pack(anchor=tk.W, pady=(8, 3))
        self.block_inspector_box = tk.Text(
            left_col,
            height=9,
            bg="#121418",
            fg="#A7F3D0",
            font=("Consolas", 8),
            state=tk.DISABLED,
            padx=6,
            pady=5,
            relief=tk.FLAT,
            highlightbackground=EDA_BORDER,
            highlightthickness=1,
        )
        self.block_inspector_box.pack(fill=tk.X)

        # --- CENTER COLUMN: Interactive IC Datapath Canvas -------------------
        center_col = ttk.Frame(paned, padding=2)
        paned.add(center_col, width=850, minsize=520)

        self.datapath_canvas = DatapathCanvas(
            center_col,
            engine=self.engine,
            on_dip_changed=self._on_dip_toggled,
            on_block_selected=self._show_block_pin_inspector,
        )
        self.datapath_canvas.pack(fill=tk.BOTH, expand=True)

        # --- RIGHT COLUMN: 32-Register Live-Edit & RAM Inspector -------------
        right_col = ttk.Frame(paned, padding=4)
        paned.add(right_col, width=370, minsize=290)

        fmt_bar = ttk.Frame(right_col)
        fmt_bar.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(fmt_bar, text="Format:", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
        for mode in ("Hexadecimal", "Signed Int", "Unsigned Int"):
            rb = tk.Radiobutton(
                fmt_bar,
                text=mode.split()[0],
                value=mode,
                variable=self.num_fmt_var,
                command=self._refresh_inspector_tables,
                bg=EDA_BG,
                fg=EDA_TEXT,
                selectcolor="#252830",
                activebackground=EDA_BG,
                activeforeground=WIRE_ACTIVE,
                font=("Segoe UI", 8, "bold"),
            )
            rb.pack(side=tk.LEFT, padx=4)

        ttk.Label(
            right_col,
            text="32 REGISTERS (Double-Click x1..x31 to Live-Edit)",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor=tk.W, pady=(2, 3))

        reg_box = ttk.Frame(right_col)
        reg_box.pack(fill=tk.BOTH, expand=True)

        self.reg_tree = ttk.Treeview(
            reg_box, columns=("reg", "abi", "val"), show="headings", height=18
        )
        self.reg_tree.heading("reg", text="Reg")
        self.reg_tree.heading("abi", text="ABI")
        self.reg_tree.heading("val", text="Value")
        self.reg_tree.column("reg", width=54, anchor=tk.CENTER, stretch=False)
        self.reg_tree.column("abi", width=62, anchor=tk.CENTER, stretch=False)
        self.reg_tree.column("val", width=210, anchor=tk.E)
        self.reg_tree.tag_configure("modified", background="#4A3B09", foreground="#FDE047")
        self.reg_tree.bind("<Double-1>", self._on_register_double_click)

        reg_scroll = ttk.Scrollbar(reg_box, orient=tk.VERTICAL, command=self.reg_tree.yview)
        self.reg_tree.configure(yscrollcommand=reg_scroll.set)
        self.reg_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        reg_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        for i in range(32):
            self.reg_tree.insert("", tk.END, iid=f"x{i}", values=(f"x{i}", ABI_NAMES[i], "0x00000000"))

        # Data Memory (RAM) Viewer
        ram_hdr = ttk.Frame(right_col)
        ram_hdr.pack(fill=tk.X, pady=(8, 3))
        ttk.Label(ram_hdr, text="DATA MEMORY (RAM)", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
        ram_sel = ttk.Combobox(
            ram_hdr,
            textvariable=self.ram_base_var,
            values=("0x00000100", "0x00000000", "0x00000200", "0x0000FFC0"),
            width=12,
            state="readonly",
        )
        ram_sel.pack(side=tk.RIGHT)
        ram_sel.bind("<<ComboboxSelected>>", lambda _e: self._refresh_ram_table())

        ram_box = ttk.Frame(right_col)
        ram_box.pack(fill=tk.BOTH, expand=False)

        self.ram_tree = ttk.Treeview(
            ram_box, columns=("addr", "val"), show="headings", height=8
        )
        self.ram_tree.heading("addr", text="Address")
        self.ram_tree.heading("val", text="Word Value")
        self.ram_tree.column("addr", width=116, anchor=tk.CENTER, stretch=False)
        self.ram_tree.column("val", width=210, anchor=tk.E)

        ram_scroll = ttk.Scrollbar(ram_box, orient=tk.VERTICAL, command=self.ram_tree.yview)
        self.ram_tree.configure(yscrollcommand=ram_scroll.set)
        self.ram_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ram_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    def _build_statusbar(self) -> None:
        bar = tk.Frame(self.root, bg="#14161B", pady=4, padx=10)
        bar.pack(side=tk.BOTTOM, fill=tk.X)
        tk.Label(
            bar, textvariable=self.status_var, bg="#14161B", fg="#93C5FD",
            font=("Consolas", 9), anchor=tk.W,
        ).pack(side=tk.LEFT)

    def _bind_hotkeys(self) -> None:
        self.root.bind("<F10>", lambda _e: self.step_clock())
        self.root.bind("<F5>", lambda _e: self.toggle_auto_run())

    # --- Editor Gutter & Breakpoint Handling ---------------------------------

    def _on_editor_scroll(self, *args: object) -> None:
        self.code_text.yview(*args)
        self._redraw_gutter()

    def _on_text_yscroll(self, first: str, last: str) -> None:
        self._ed_scrollbar.set(first, last)
        self._redraw_gutter()

    def _on_gutter_click(self, event: tk.Event) -> None:
        index = self.code_text.index(f"@0,{event.y}")
        line_no = int(index.split(".")[0])
        if self.image is None:
            return
        pcs = self.image.line_to_pcs.get(line_no)
        if not pcs:
            self.status_var.set(f"Line {line_no} has no executable instruction for a Breakpoint.")
            return
        bp_pc = pcs[0]
        if line_no in self.breakpoint_lines:
            self.breakpoint_lines.remove(line_no)
            self.engine.breakpoints.discard(bp_pc)
            self.status_var.set(f"Cleared Breakpoint on line {line_no} (PC=0x{bp_pc:08X})")
        else:
            self.breakpoint_lines.add(line_no)
            self.engine.breakpoints.add(bp_pc)
            self.status_var.set(f"Set Breakpoint ● on line {line_no} (PC=0x{bp_pc:08X})")
        self._refresh_code_highlights()

    def _redraw_gutter(self) -> None:
        self.gutter.delete("all")
        idx = self.code_text.index("@0,0")
        while True:
            dline = self.code_text.dlineinfo(idx)
            if dline is None:
                break
            y = dline[1]
            line_no = int(idx.split(".")[0])
            if line_no in self.breakpoint_lines:
                self.gutter.create_oval(5, y + 4, 15, y + 14, fill="#EF4444", outline="#FCA5A5")
            self.gutter.create_text(
                40, y + 9, text=str(line_no), anchor=tk.E, fill="#6B7280", font=("Consolas", 9)
            )
            idx = self.code_text.index(f"{idx}+1line")

    # --- Simulation Controls (Assemble, Step, Auto Run, Reset) ---------------

    def open_asm_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Open RV32I Assembly Program",
            filetypes=[("RISC-V Assembly", "*.asm *.s"), ("All Files", "*.*")],
        )
        if path:
            self._pause_auto_run()
            self.code_text.delete("1.0", tk.END)
            self.code_text.insert("1.0", Path(path).read_text(encoding="utf-8"))
            self.assemble_and_load()

    def assemble_and_load(self) -> bool:
        self._pause_auto_run()
        source = self.code_text.get("1.0", tk.END)
        try:
            self.image = self.assembler.assemble(source, base_addr=0)
        except AssemblerError as exc:
            self.status_var.set(f"Assembler Error — {exc}")
            messagebox.showerror("RV32I Assembler Error", str(exc))
            return False

        self.breakpoint_lines.clear()
        self.engine.breakpoints.clear()
        self.engine.load_image(self.image)
        self._refresh_all_views()
        self._show_block_pin_inspector("ALU (Ready)", self.engine.state.block_details["ALU"])
        self.status_var.set(
            f"Loaded {len(self.image.words)} RV32I machine words — Toggle DIP Switches or press F10 / F5"
        )
        return True

    def step_clock(self) -> None:
        if self.image is None and not self.assemble_and_load():
            return
        if self.engine.halted:
            self.status_var.set(f"CPU Halted ({self.engine.halt_reason}) — Click Reset to restart")
            return
        try:
            st = self.engine.step_clock()
            self._refresh_all_views()
            self._show_block_pin_inspector(
                f"Active Cycle #{st.cycle} — ALU & Control",
                {**st.block_details["ALU"], **st.ctrl},
            )
            if st.halted:
                self.status_var.set(f"HALTED: {st.halt_reason}")
            else:
                self.status_var.set(
                    f"Clock #{st.cycle}: Executed `{st.asm_text}` at PC=0x{st.pc_current:08X} -> Next PC=0x{st.pc_next:08X}"
                )
        except SimulatorError as exc:
            self.engine.halted = True
            self.engine.halt_reason = str(exc)
            self._pause_auto_run()
            self.status_var.set(f"HARDWARE TRAP: {exc}")
            messagebox.showerror("RV32I Hardware Trap", str(exc))

    def toggle_auto_run(self) -> None:
        if self.auto_run_job is not None:
            self._pause_auto_run()
            self.status_var.set(f"Auto Run paused at Cycle #{self.engine.cycle_count}, PC=0x{self.engine.pc:08X}")
            return
        if self.image is None and not self.assemble_and_load():
            return
        if self.engine.halted:
            self.reset_simulation()
        self.run_btn.configure(text="Pause (F5)")
        self._auto_run_tick(initial=True)

    def _auto_run_tick(self, initial: bool = False) -> None:
        self.auto_run_job = None
        if self.engine.halted:
            self._pause_auto_run()
            return

        if not initial and self.engine.pc in self.engine.breakpoints:
            self._pause_auto_run()
            ln = self.image.pc_to_line.get(self.engine.pc, "?") if self.image else "?"
            self.status_var.set(
                f"BREAKPOINT ● hit at Line {ln} (PC=0x{self.engine.pc:08X}) — Paused"
            )
            return

        self.step_clock()
        if self.engine.halted:
            self._pause_auto_run()
            return

        hz = max(0.5, min(20.0, float(self.freq_hz_var.get())))
        delay_ms = max(25, int(1000.0 / hz))
        self.auto_run_job = self.root.after(delay_ms, self._auto_run_tick)

    def _pause_auto_run(self) -> None:
        if self.auto_run_job is not None:
            self.root.after_cancel(self.auto_run_job)
            self.auto_run_job = None
        self.run_btn.configure(text="Auto Run (F5)")

    def reset_simulation(self) -> None:
        self._pause_auto_run()
        if self.image is not None:
            saved_bps = set(self.engine.breakpoints)
            self.engine.load_image(self.image)
            self.engine.breakpoints = saved_bps
        else:
            self.engine.reset(clear_ram=True)
        self._refresh_all_views()
        self.status_var.set("Simulation Reset — Cycle=0, PC=0x00000000, Registers cleared (sp=0x00010000)")

    # --- Inspector Callbacks & Live Register Editing -------------------------

    def _on_dip_toggled(self) -> None:
        mask = self.engine.dip_switch_mask
        self.status_var.set(
            f"MMIO DIP Switches updated -> 0x{mask:02X} (0b{mask:08b}, decimal={mask})"
        )

    def _show_block_pin_inspector(self, title: str, details: dict[str, int | str]) -> None:
        lines = [f"[{title}]", "─" * 42]
        for pin, val in details.items():
            if isinstance(val, int):
                u = val & MASK32
                lines.append(f"{pin}:")
                lines.append(f"  Hex: 0x{u:08X} | Dec: {to_signed32(u)}")
                lines.append(f"  Bin: {format_bin32(u)}")
            else:
                lines.append(f"{pin}: {val}")
        self.block_inspector_box.configure(state=tk.NORMAL)
        self.block_inspector_box.delete("1.0", tk.END)
        self.block_inspector_box.insert("1.0", "\n".join(lines))
        self.block_inspector_box.configure(state=tk.DISABLED)

    def _on_register_double_click(self, _event: object) -> None:
        sel = self.reg_tree.selection()
        if not sel:
            return
        iid = sel[0]
        reg_idx = int(iid[1:])
        if reg_idx == 0:
            messagebox.showinfo(
                "Hardwired Register x0",
                "Register x0 (zero) is hardwired to 0x00000000 in RISC-V hardware and cannot be modified.",
            )
            return

        cur_u = self.engine.regs[reg_idx] & MASK32
        raw_in = simpledialog.askstring(
            "Live-Edit Register",
            f"Enter new value for x{reg_idx} ({ABI_NAMES[reg_idx]})\n"
            f"(Supports Hex 0x..., Binary 0b..., or Signed/Unsigned Decimal):",
            initialvalue=f"0x{cur_u:08X}",
            parent=self.root,
        )
        if raw_in is None or not raw_in.strip():
            return
        try:
            new_val = int(raw_in.strip(), 0)
        except ValueError:
            messagebox.showerror("Invalid Value", f"Cannot parse '{raw_in}' as an integer.")
            return

        self.engine.write_register_live(reg_idx, new_val)
        self._refresh_inspector_tables()
        self.status_var.set(
            f"Live-edited x{reg_idx} ({ABI_NAMES[reg_idx]}) = 0x{new_val & MASK32:08X} ({to_signed32(new_val)})"
        )

    # --- Synchronized View Refresh -------------------------------------------

    def _refresh_all_views(self) -> None:
        st = self.engine.state
        next_inst_str = "HALTED"
        if not self.engine.halted and self.engine.pc + 4 <= self.engine.ram_size:
            (upcoming_word,) = struct.unpack_from("<I", self.engine.ram, self.engine.pc)
            if upcoming_word != 0:
                try:
                    next_inst_str = decode_word(upcoming_word).disassemble()
                except SimulatorError:
                    next_inst_str = f"0x{upcoming_word:08X}"
            else:
                next_inst_str = "0x00000000 (end)"

        self.clock_readout_var.set(
            f"Cycle: {self.engine.cycle_count:05d}  |  "
            f"PC: 0x{self.engine.pc:08X}  |  "
            f"Next Inst: {next_inst_str}"
        )
        self.datapath_canvas.update_from_state(st)
        self._refresh_code_highlights()
        self._refresh_inspector_tables()

    def _refresh_code_highlights(self) -> None:
        self.code_text.tag_remove("active_pc", "1.0", tk.END)
        self.code_text.tag_remove("bp_line", "1.0", tk.END)

        for bp_ln in self.breakpoint_lines:
            self.code_text.tag_add("bp_line", f"{bp_ln}.0", f"{bp_ln}.end+1c")

        if self.image is not None and not self.engine.halted:
            cur_ln = self.image.pc_to_line.get(self.engine.pc)
            if cur_ln is not None:
                self.code_text.tag_add("active_pc", f"{cur_ln}.0", f"{cur_ln}.end+1c")
                self.code_text.see(f"{cur_ln}.0")

        self.root.after_idle(self._redraw_gutter)

    def _refresh_inspector_tables(self) -> None:
        mode = self.num_fmt_var.get()
        mod_idx = self.engine.state.modified_reg
        for i in range(32):
            val = 0 if i == 0 else self.engine.regs[i]
            tags = ("modified",) if mod_idx == i else ()
            self.reg_tree.item(
                f"x{i}",
                values=(f"x{i}", ABI_NAMES[i], format_scalar(val, mode)),
                tags=tags,
            )
        self._refresh_ram_table()

    def _refresh_ram_table(self) -> None:
        mode = self.num_fmt_var.get()
        for item in self.ram_tree.get_children():
            self.ram_tree.delete(item)
        try:
            base = int(self.ram_base_var.get(), 0)
        except ValueError:
            base = 0x100
        for addr, word in self.engine.dump_ram_words(base, count=16):
            self.ram_tree.insert("", tk.END, values=(f"0x{addr:08X}", format_scalar(word, mode)))


# =============================================================================
# 6. CLI AUTO-GRADER & GUI ENTRYPOINT
# =============================================================================

def _run_headless_cli(args: argparse.Namespace) -> int:
    asm_path = Path(args.program)
    if not asm_path.exists():
        print(f"Error: File not found: {asm_path}", file=sys.stderr)
        return 1

    assembler = TwoPassAssembler()
    image = assembler.assemble(asm_path.read_text(encoding="utf-8"), base_addr=0)
    if args.export_hex:
        Path(args.export_hex).write_text(image.to_hex(), encoding="utf-8")
    if args.export_bin:
        Path(args.export_bin).write_bytes(image.to_bytes())

    engine = RV32IDatapathEngine()
    engine.load_image(image)

    while not engine.halted and engine.cycle_count < args.max_cycles:
        st = engine.step_clock()
        if args.trace:
            print(f"[{st.cycle:05d}] PC=0x{st.pc_current:08X} | 0x{st.instruction_word:08X} | {st.asm_text}")

    ram_dump: list[dict[str, int | str]] = []
    if args.dump_ram:
        b_str, c_str = args.dump_ram.split(":", 1)
        for addr, w in engine.dump_ram_words(int(b_str, 0), int(c_str, 0)):
            ram_dump.append({"address": f"0x{addr:08X}", "hex": f"0x{w:08X}", "signed": to_signed32(w)})

    non_zero = {
        f"x{i} ({ABI_NAMES[i]})": {"hex": f"0x{engine.regs[i]:08X}", "signed": to_signed32(engine.regs[i])}
        for i in range(1, 32)
        if engine.regs[i] != 0
    }
    total_c = max(1, engine.cycle_count)
    perf = {
        "cycles": engine.cycle_count,
        "alu_count": engine.alu_DynamicCount,
        "alu_pct": round(engine.alu_DynamicCount * 100.0 / total_c, 1),
        "mem_count": engine.mem_DynamicCount,
        "mem_pct": round(engine.mem_DynamicCount * 100.0 / total_c, 1),
        "branch_count": engine.br_DynamicCount,
        "branch_pct": round(engine.br_DynamicCount * 100.0 / total_c, 1),
        "branches_taken": engine.br_TakenCount,
    }

    if args.json:
        print(
            json.dumps(
                {
                    "program": str(asm_path),
                    "assembled_words": len(image.words),
                    "final_pc": f"0x{engine.pc:08X}",
                    "halt_reason": engine.halt_reason,
                    "uart_output": "".join(engine.uart_chars),
                    "led_gpio_hex": f"0x{engine.led_mask:02X}",
                    "performance": perf,
                    "registers": non_zero,
                    "ram_dump": ram_dump,
                },
                indent=2,
            )
        )
        return 0

    print(f"Executed {asm_path.name}: {engine.cycle_count} cycles | LED=0x{engine.led_mask:02X} | UART={''.join(engine.uart_chars)!r}")
    for row in ram_dump:
        print(f"  [{row['address']}] {row['hex']} (signed: {row['signed']})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="RISC-V RV32I Interactive IC Datapath EDA Simulator"
    )
    parser.add_argument("program", nargs="?", help="Optional .asm file path")
    parser.add_argument("--gui", action="store_true", help="Open Interactive IC Datapath GUI")
    parser.add_argument("--max-cycles", type=int, default=200_000)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--export-hex", metavar="FILE")
    parser.add_argument("--export-bin", metavar="FILE")
    parser.add_argument("--dump-ram", metavar="ADDR:WORDS")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.gui or args.program is None:
        root = tk.Tk()
        init_file = Path(args.program) if args.program else None
        MainWindow(root, initial_asm_path=init_file)
        root.mainloop()
        return 0

    return _run_headless_cli(args)


if __name__ == "__main__":
    sys.exit(main())
