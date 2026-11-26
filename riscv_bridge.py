"""
Pure-Python WebAssembly (Pyodide) Bridge for the RV32I IC Datapath Simulator.

Uses ONLY Python standard libraries (`dataclasses`, `json`, `typing`) and exposes
clean JSON-serializable endpoints:
  - assemble(source_code: str) -> str
  - step() -> str
  - reset() -> str
  - toggle_switch(index: int, state: bool | int | None = None) -> str
  - write_reg(reg_id: int | str, value: int | str) -> str
  - set_dmem_base(base_addr: int | str) -> str

Automatically links `./src/...` when mounted in `pyodide.FS`, while containing a
complete standalone RV32I Assembler + Single-Cycle RTL Core so the web demo runs
standalone immediately.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from typing import Any, Final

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
MMIO_LEDS: Final[int] = 0x10000004
MMIO_SWITCHES: Final[int] = 0x10000008

ABI_NAMES: Final[tuple[str, ...]] = (
    "zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2",
    "s0", "s1", "a0", "a1", "a2", "a3", "a4", "a5",
    "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7",
    "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6",
)

REG_LOOKUP: Final[dict[str, int]] = {
    **{f"x{i}": i for i in range(32)},
    **{abi: i for i, abi in enumerate(ABI_NAMES)},
    "fp": 8,
}

ALL_WIRE_IDS: Final[tuple[str, ...]] = (
    "muxpc_pc", "pc_out", "pc_imem", "pc_add4", "add4_muxpc", "pc4_wb",
    "imem_inst", "inst_rs1", "inst_rs2", "inst_rd", "inst_imm",
    "rd1_alu", "rd2_mux", "rd2_dmem", "imm_mux", "mux_alu",
    "pc_addbr", "imm_addbr", "addbr_muxpc", "alu_zero",
    "alu_dmem", "alu_wb", "dmem_wb", "wb_reg", "mmio_io",
)

ALL_BLOCK_IDS: Final[tuple[str, ...]] = (
    "MUX_PC", "PC", "ADD_PC4", "IMEM", "CTRL", "REGFILE", "IMMGEN",
    "MUX_ALUSRC", "ADD_BR", "ALU", "DMEM", "MUX_WB", "MMIO",
)

# Link external `./src` simulator package when mounted into `pyodide.FS`
try:
    from src.assembler.assembler import Assembler as _ExternalAssembler  # type: ignore
    HAS_EXTERNAL_SRC = True
except Exception:
    _ExternalAssembler = None
    HAS_EXTERNAL_SRC = False


def u32(val: int) -> int:
    return val & MASK32


def s32(val: int) -> int:
    u = val & MASK32
    return u - 0x100000000 if (u & SIGN_BIT32) else u


def sext(val: int, bits: int) -> int:
    sign_bit = 1 << (bits - 1)
    masked = val & ((1 << bits) - 1)
    return (masked ^ sign_bit) - sign_bit


def _read_u32_le(buf: bytearray, offset: int) -> int:
    return int.from_bytes(buf[offset : offset + 4], "little")


def _write_u32_le(buf: bytearray, offset: int, value: int) -> None:
    buf[offset : offset + 4] = u32(value).to_bytes(4, "little")


def _split_leading_label(text: str) -> tuple[str, str] | None:
    colon = text.find(":")
    if colon <= 0:
        return None
    candidate = text[:colon].strip()
    if not candidate:
        return None
    first = candidate[0]
    if not (first.isalpha() or first in "_.$"):
        return None
    for ch in candidate[1:]:
        if not (ch.isalnum() or ch in "_.$"):
            return None
    return candidate, text[colon + 1 :].strip()


# -----------------------------------------------------------------------------
# Built-in Standalone Two-Pass RV32I Assembler (used if `./src` is absent)
# -----------------------------------------------------------------------------

_ESC_MAP: Final[dict[str, int]] = {
    r"\n": 10,
    r"\r": 13,
    r"\t": 9,
    r"\0": 0,
    r"\\": 92,
    r"\'": 39,
}


class BridgeAssemblerError(Exception):
    def __init__(self, line_no: int, msg: str) -> None:
        super().__init__(f"Line {line_no}: {msg}")
        self.line_no = line_no


class StandaloneAssembler:
    """Complete Two-Pass RV32I Assembler written with zero external imports."""

    @staticmethod
    def _strip(line: str) -> str:
        in_q = False
        esc = False
        for i, ch in enumerate(line):
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if ch == "'":
                in_q = not in_q
                continue
            if not in_q:
                if ch == "#":
                    return line[:i]
                if ch == "/" and i + 1 < len(line) and line[i + 1] == "/":
                    return line[:i]
        return line

    @staticmethod
    def _ops(raw: str, ln: int) -> tuple[str, ...]:
        s = raw.strip()
        if not s:
            return ()
        out: list[str] = []
        buf: list[str] = []
        in_q = False
        depth = 0
        esc = False
        for ch in s:
            if esc:
                buf.append(ch)
                esc = False
                continue
            if ch == "\\":
                buf.append(ch)
                esc = True
                continue
            if ch == "'":
                in_q = not in_q
                buf.append(ch)
                continue
            if not in_q:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                elif ch == "," and depth == 0:
                    tok = "".join(buf).strip()
                    if not tok:
                        raise BridgeAssemblerError(ln, "Empty operand before ','")
                    out.append(tok)
                    buf.clear()
                    continue
            buf.append(ch)
        tail = "".join(buf).strip()
        if not tail:
            raise BridgeAssemblerError(ln, "Trailing ','")
        out.append(tail)
        return tuple(out)

    @staticmethod
    def _imm(tok: str, ln: int, consts: dict[str, int]) -> int:
        t = tok.strip()
        if t in consts:
            return consts[t]
        if len(t) >= 2 and t[0] == "'" and t[-1] == "'":
            inner = t[1:-1]
            if inner in _ESC_MAP:
                return _ESC_MAP[inner]
            if len(inner) == 1:
                return ord(inner)
            raise BridgeAssemblerError(ln, f"Invalid char literal {t}")
        try:
            return int(t, 0)
        except ValueError as exc:
            raise BridgeAssemblerError(ln, f"Invalid immediate or undefined label '{t}'") from exc

    @staticmethod
    def _reg(tok: str, ln: int) -> int:
        k = tok.strip().lower()
        if k not in REG_LOOKUP:
            raise BridgeAssemblerError(ln, f"Unknown register '{tok}'")
        return REG_LOOKUP[k]

    @classmethod
    def _expand(
        cls, m: str, ops: tuple[str, ...], ln: int, consts: dict[str, int]
    ) -> list[tuple[str, tuple[str, ...]]]:
        if m == "nop":
            return [("addi", ("zero", "zero", "0"))]
        if m == "ret":
            return [("jalr", ("zero", "0(ra)"))]
        if m == "mv" and len(ops) == 2:
            return [("addi", (ops[0], ops[1], "0"))]
        if m == "not" and len(ops) == 2:
            return [("xori", (ops[0], ops[1], "-1"))]
        if m == "neg" and len(ops) == 2:
            return [("sub", (ops[0], "zero", ops[1]))]
        if m == "seqz" and len(ops) == 2:
            return [("sltiu", (ops[0], ops[1], "1"))]
        if m == "snez" and len(ops) == 2:
            return [("sltu", (ops[0], "zero", ops[1]))]
        if m == "sltz" and len(ops) == 2:
            return [("slt", (ops[0], ops[1], "zero"))]
        if m == "sgtz" and len(ops) == 2:
            return [("slt", (ops[0], "zero", ops[1]))]
        if m == "li" and len(ops) == 2:
            imm = cls._imm(ops[1], ln, consts)
            if -2048 <= imm <= 2047:
                return [("addi", (ops[0], "zero", str(imm)))]
            u = u32(imm)
            lo12 = sext(u & 0xFFF, 12)
            hi20 = ((u + 0x800) >> 12) & 0xFFFFF
            return [("lui", (ops[0], hex(hi20)))] if lo12 == 0 else [
                ("lui", (ops[0], hex(hi20))),
                ("addi", (ops[0], ops[0], str(lo12))),
            ]
        if m == "la" and len(ops) == 2:
            return [("__la_hi", (ops[0], ops[1])), ("__la_lo", (ops[0], ops[1]))]
        if m == "j" and len(ops) == 1:
            return [("jal", ("zero", ops[0]))]
        if m in ("call", "jal") and len(ops) == 1:
            return [("jal", ("ra", ops[0]))]
        if m == "jr" and len(ops) == 1:
            return [("jalr", ("zero", f"0({ops[0]})"))]
        if m == "jalr" and len(ops) == 1:
            return [("jalr", ("ra", f"0({ops[0]})"))]
        if m == "beqz" and len(ops) == 2:
            return [("beq", (ops[0], "zero", ops[1]))]
        if m == "bnez" and len(ops) == 2:
            return [("bne", (ops[0], "zero", ops[1]))]
        if m == "blez" and len(ops) == 2:
            return [("bge", ("zero", ops[0], ops[1]))]
        if m == "bgez" and len(ops) == 2:
            return [("bge", (ops[0], "zero", ops[1]))]
        if m == "bltz" and len(ops) == 2:
            return [("blt", (ops[0], "zero", ops[1]))]
        if m == "bgtz" and len(ops) == 2:
            return [("blt", ("zero", ops[0], ops[1]))]
        if m == "bgt" and len(ops) == 3:
            return [("blt", (ops[1], ops[0], ops[2]))]
        if m == "ble" and len(ops) == 3:
            return [("bge", (ops[1], ops[0], ops[2]))]
        if m == "bgtu" and len(ops) == 3:
            return [("bltu", (ops[1], ops[0], ops[2]))]
        if m == "bleu" and len(ops) == 3:
            return [("bgeu", (ops[1], ops[0], ops[2]))]
        return [(m, ops)]

    def assemble(
        self, source: str
    ) -> tuple[list[int], dict[int, int], dict[int, list[int]], dict[str, int]]:
        consts: dict[str, int] = {}
        symbols: dict[str, int] = {}
        ir: list[tuple[int, int, str, tuple[str, ...]]] = []
        pc_to_line: dict[int, int] = {}
        line_to_pcs: dict[int, list[int]] = {}
        pc = 0

        for ln, raw in enumerate(source.splitlines(), start=1):
            s = self._strip(raw).strip()
            if not s:
                continue
            while True:
                split_lbl = _split_leading_label(s)
                if split_lbl is None:
                    break
                lbl, rest = split_lbl
                if lbl in symbols:
                    raise BridgeAssemblerError(ln, f"Duplicate label '{lbl}'")
                symbols[lbl] = pc
                s = rest
            if not s:
                continue
            parts = s.split(None, 1)
            mnem = parts[0].lower()
            ops = self._ops(parts[1] if len(parts) > 1 else "", ln)
            if mnem in (".text", ".globl", ".global"):
                continue
            if mnem in (".equ", ".set"):
                if len(ops) != 2:
                    raise BridgeAssemblerError(ln, f"{mnem} expects NAME, VALUE")
                consts[ops[0]] = self._imm(ops[1], ln, consts)
                continue
            if mnem == ".word":
                for op in ops:
                    ir.append((pc, ln, ".word", (op,)))
                    pc_to_line[pc] = ln
                    line_to_pcs.setdefault(ln, []).append(pc)
                    pc += 4
                continue
            for sm, sops in self._expand(mnem, ops, ln, consts):
                ir.append((pc, ln, sm, sops))
                pc_to_line[pc] = ln
                line_to_pcs.setdefault(ln, []).append(pc)
                pc += 4

        words = [self._encode(c_pc, ln, m, ops, symbols, consts) for c_pc, ln, m, ops in ir]
        return words, pc_to_line, line_to_pcs, symbols

    def _encode(
        self,
        pc: int,
        ln: int,
        m: str,
        ops: tuple[str, ...],
        sym: dict[str, int],
        consts: dict[str, int],
    ) -> int:
        if m == ".word":
            return u32(sym[ops[0]] if ops[0] in sym else self._imm(ops[0], ln, consts))
        if m == "__la_hi":
            if ops[1] not in sym:
                raise BridgeAssemblerError(ln, f"Undefined label '{ops[1]}'")
            delta = u32(sym[ops[1]] - pc)
            hi20 = ((delta + 0x800) >> 12) & 0xFFFFF
            return u32((hi20 << 12) | (self._reg(ops[0], ln) << 7) | OPCODE_AUIPC)
        if m == "__la_lo":
            if ops[1] not in sym:
                raise BridgeAssemblerError(ln, f"Undefined label '{ops[1]}'")
            delta = u32(sym[ops[1]] - (pc - 4))
            lo12 = sext(delta & 0xFFF, 12) & 0xFFF
            rd = self._reg(ops[0], ln)
            return u32((lo12 << 20) | (rd << 15) | (rd << 7) | OPCODE_OP_IMM)

        r_tbl = {
            "add": (0, 0x00), "sub": (0, 0x20), "sll": (1, 0x00), "slt": (2, 0x00),
            "sltu": (3, 0x00), "xor": (4, 0x00), "srl": (5, 0x00), "sra": (5, 0x20),
            "or": (6, 0x00), "and": (7, 0x00),
        }
        if m in r_tbl:
            if len(ops) != 3:
                raise BridgeAssemblerError(ln, f"'{m}' expects 3 operands")
            f3, f7 = r_tbl[m]
            return u32(
                (f7 << 25)
                | (self._reg(ops[2], ln) << 20)
                | (self._reg(ops[1], ln) << 15)
                | (f3 << 12)
                | (self._reg(ops[0], ln) << 7)
                | OPCODE_OP
            )

        i_tbl = {"addi": 0, "slti": 2, "sltiu": 3, "xori": 4, "ori": 6, "andi": 7}
        if m in i_tbl:
            if len(ops) != 3:
                raise BridgeAssemblerError(ln, f"'{m}' expects 3 operands")
            imm = self._imm(ops[2], ln, consts)
            if not -2048 <= imm <= 2047:
                raise BridgeAssemblerError(ln, f"Immediate {imm} out of [-2048, 2047]")
            return u32(
                ((imm & 0xFFF) << 20)
                | (self._reg(ops[1], ln) << 15)
                | (i_tbl[m] << 12)
                | (self._reg(ops[0], ln) << 7)
                | OPCODE_OP_IMM
            )

        sh_tbl = {"slli": (1, 0x00), "srli": (5, 0x00), "srai": (5, 0x20)}
        if m in sh_tbl:
            if len(ops) != 3:
                raise BridgeAssemblerError(ln, f"'{m}' expects 3 operands")
            sh = self._imm(ops[2], ln, consts)
            if not 0 <= sh <= 31:
                raise BridgeAssemblerError(ln, f"Shift amount {sh} out of [0, 31]")
            f3, f7 = sh_tbl[m]
            return u32(
                (f7 << 25)
                | ((sh & 0x1F) << 20)
                | (self._reg(ops[1], ln) << 15)
                | (f3 << 12)
                | (self._reg(ops[0], ln) << 7)
                | OPCODE_OP_IMM
            )

        ld_tbl = {"lb": 0, "lh": 1, "lw": 2, "lbu": 4, "lhu": 5}
        if m in ld_tbl:
            off_s, b_s = self._mem(ops, ln)
            imm = self._imm(off_s, ln, consts)
            if not -2048 <= imm <= 2047:
                raise BridgeAssemblerError(ln, f"Offset {imm} out of [-2048, 2047]")
            return u32(
                ((imm & 0xFFF) << 20)
                | (self._reg(b_s, ln) << 15)
                | (ld_tbl[m] << 12)
                | (self._reg(ops[0], ln) << 7)
                | OPCODE_LOAD
            )

        st_tbl = {"sb": 0, "sh": 1, "sw": 2}
        if m in st_tbl:
            off_s, b_s = self._mem(ops, ln)
            imm = self._imm(off_s, ln, consts)
            if not -2048 <= imm <= 2047:
                raise BridgeAssemblerError(ln, f"Offset {imm} out of [-2048, 2047]")
            u_imm = imm & 0xFFF
            return u32(
                ((u_imm >> 5) << 25)
                | (self._reg(ops[0], ln) << 20)
                | (self._reg(b_s, ln) << 15)
                | (st_tbl[m] << 12)
                | ((u_imm & 0x1F) << 7)
                | OPCODE_STORE
            )

        br_tbl = {"beq": 0, "bne": 1, "blt": 4, "bge": 5, "bltu": 6, "bgeu": 7}
        if m in br_tbl:
            if len(ops) != 3:
                raise BridgeAssemblerError(ln, f"'{m}' expects 3 operands")
            off = (sym[ops[2]] - pc) if ops[2] in sym else self._imm(ops[2], ln, consts)
            if off % 2 != 0 or not -4096 <= off <= 4094:
                raise BridgeAssemblerError(ln, f"Branch offset {off} out of range or misaligned")
            u = off & 0x1FFF
            return u32(
                (((u >> 12) & 1) << 31)
                | (((u >> 5) & 0x3F) << 25)
                | (self._reg(ops[1], ln) << 20)
                | (self._reg(ops[0], ln) << 15)
                | (br_tbl[m] << 12)
                | (((u >> 1) & 0xF) << 8)
                | (((u >> 11) & 1) << 7)
                | OPCODE_BRANCH
            )

        if m == "jal":
            if len(ops) != 2:
                raise BridgeAssemblerError(ln, "'jal' expects rd, target")
            off = (sym[ops[1]] - pc) if ops[1] in sym else self._imm(ops[1], ln, consts)
            u = off & 0x1FFFFF
            return u32(
                (((u >> 20) & 1) << 31)
                | (((u >> 1) & 0x3FF) << 21)
                | (((u >> 11) & 1) << 20)
                | (((u >> 12) & 0xFF) << 12)
                | (self._reg(ops[0], ln) << 7)
                | OPCODE_JAL
            )

        if m == "jalr":
            if len(ops) == 3:
                rd_tok, base_tok, off_tok = ops[0], ops[1], ops[2]
            else:
                off_tok, base_tok = self._mem(ops, ln)
                rd_tok = ops[0]
            imm = self._imm(off_tok, ln, consts) & 0xFFF
            return u32((imm << 20) | (self._reg(base_tok, ln) << 15) | (self._reg(rd_tok, ln) << 7) | OPCODE_JALR)

        if m in ("lui", "auipc"):
            if len(ops) != 2:
                raise BridgeAssemblerError(ln, f"'{m}' expects rd, imm20")
            imm20 = self._imm(ops[1], ln, consts) & 0xFFFFF
            return u32(
                (imm20 << 12)
                | (self._reg(ops[0], ln) << 7)
                | (OPCODE_LUI if m == "lui" else OPCODE_AUIPC)
            )

        if m == "ecall":
            return OPCODE_SYSTEM
        if m == "ebreak":
            return (1 << 20) | OPCODE_SYSTEM
        if m == "fence":
            return (0x0FF << 20) | OPCODE_MISC_MEM
        raise BridgeAssemblerError(ln, f"Unknown mnemonic '{m}'")

    @staticmethod
    def _mem(ops: tuple[str, ...], ln: int) -> tuple[str, str]:
        if len(ops) == 2:
            s = ops[1].strip()
            lp = s.find("(")
            if lp == -1 or not s.endswith(")"):
                raise BridgeAssemblerError(ln, f"Expected offset(rs1), got '{ops[1]}'")
            off = s[:lp].strip() or "0"
            base = s[lp + 1 : -1].strip()
            if not base or "(" in base or ")" in base:
                raise BridgeAssemblerError(ln, f"Expected offset(rs1), got '{ops[1]}'")
            return off, base
        if len(ops) == 3:
            return ops[2], ops[1]
        raise BridgeAssemblerError(ln, "Malformed memory operand")


# -----------------------------------------------------------------------------
# RTL Datapath Snapshot & Pure-Python Silicon Bridge Controller
# -----------------------------------------------------------------------------

@dataclass
class BridgeCycleSnapshot:
    cycle: int
    halted: bool
    halt_reason: str
    pc_current: int
    pc_executed: int
    pc_plus4: int
    pc_branch_target: int
    pc_next: int
    active_line: int | None
    instruction_word: int
    asm_text: str
    next_asm_text: str
    inst_format: str
    mnemonic: str
    alu_op: str
    alu_in_a: int
    alu_in_b: int
    alu_result: int
    alu_zero: bool
    imm_ext: int
    mem_addr: int
    mem_write_data: int
    mem_read_data: int
    wb_data: int
    modified_reg: int | None
    led_mask: int
    dip_mask: int
    uart_output: str
    ctrl: dict[str, int]
    active_wires: list[str]
    active_blocks: list[str]
    wire_values: dict[str, int]
    block_probes: dict[str, dict[str, Any]]
    registers: list[int]
    dmem_base: int
    dmem_words: list[dict[str, int]]
    perf: dict[str, int | float]


def _alu_eval(op: str, a: int, b: int) -> int:
    ua, ub = u32(a), u32(b)
    sh = ub & 0x1F
    if op == "ADD":
        return u32(ua + ub)
    if op == "SUB":
        return u32(ua - ub)
    if op == "SLL":
        return u32(ua << sh)
    if op == "SLT":
        return 1 if s32(ua) < s32(ub) else 0
    if op == "SLTU":
        return 1 if ua < ub else 0
    if op == "XOR":
        return u32(ua ^ ub)
    if op == "SRL":
        return u32(ua >> sh)
    if op == "SRA":
        return u32(s32(ua) >> sh)
    if op == "OR":
        return u32(ua | ub)
    if op == "AND":
        return u32(ua & ub)
    return 0


def _decode_word(word: int) -> tuple[str, str, int, int, int, int, int, int, int, str]:
    """Returns (fmt, mnemonic, opcode, rd, rs1, rs2, funct3, funct7, imm_signed, disasm)."""
    w = u32(word)
    opc = w & 0x7F
    rd = (w >> 7) & 0x1F
    f3 = (w >> 12) & 0x07
    r1 = (w >> 15) & 0x1F
    r2 = (w >> 20) & 0x1F
    f7 = (w >> 25) & 0x7F

    if opc == OPCODE_OP:
        rmap = {
            (0, 0x00): "add", (0, 0x20): "sub", (1, 0x00): "sll", (2, 0x00): "slt",
            (3, 0x00): "sltu", (4, 0x00): "xor", (5, 0x00): "srl", (5, 0x20): "sra",
            (6, 0x00): "or", (7, 0x00): "and",
        }
        mn = rmap.get((f3, f7), "illegal")
        return "R", mn, opc, rd, r1, r2, f3, f7, 0, f"{mn} {ABI_NAMES[rd]}, {ABI_NAMES[r1]}, {ABI_NAMES[r2]}"

    if opc == OPCODE_OP_IMM:
        imm = sext(w >> 20, 12)
        if f3 in (1, 5):
            mn = "slli" if f3 == 1 else ("srai" if f7 == 0x20 else "srli")
            return "I", mn, opc, rd, r1, r2, f3, f7, r2, f"{mn} {ABI_NAMES[rd]}, {ABI_NAMES[r1]}, {r2}"
        imap = {0: "addi", 2: "slti", 3: "sltiu", 4: "xori", 6: "ori", 7: "andi"}
        mn = imap.get(f3, "addi")
        return "I", mn, opc, rd, r1, 0, f3, 0, imm, f"{mn} {ABI_NAMES[rd]}, {ABI_NAMES[r1]}, {imm}"

    if opc == OPCODE_LOAD:
        lmap = {0: "lb", 1: "lh", 2: "lw", 4: "lbu", 5: "lhu"}
        mn = lmap.get(f3, "lw")
        imm = sext(w >> 20, 12)
        return "I", mn, opc, rd, r1, 0, f3, 0, imm, f"{mn} {ABI_NAMES[rd]}, {imm}({ABI_NAMES[r1]})"

    if opc == OPCODE_STORE:
        smap = {0: "sb", 1: "sh", 2: "sw"}
        mn = smap.get(f3, "sw")
        imm = sext((((w >> 25) & 0x7F) << 5) | ((w >> 7) & 0x1F), 12)
        return "S", mn, opc, 0, r1, r2, f3, 0, imm, f"{mn} {ABI_NAMES[r2]}, {imm}({ABI_NAMES[r1]})"

    if opc == OPCODE_BRANCH:
        bmap = {0: "beq", 1: "bne", 4: "blt", 5: "bge", 6: "bltu", 7: "bgeu"}
        mn = bmap.get(f3, "beq")
        raw_b = (
            (((w >> 31) & 1) << 12)
            | (((w >> 7) & 1) << 11)
            | (((w >> 25) & 0x3F) << 5)
            | (((w >> 8) & 0xF) << 1)
        )
        imm = sext(raw_b, 13)
        return "B", mn, opc, 0, r1, r2, f3, 0, imm, f"{mn} {ABI_NAMES[r1]}, {ABI_NAMES[r2]}, {imm:+d}"

    if opc in (OPCODE_LUI, OPCODE_AUIPC):
        mn = "lui" if opc == OPCODE_LUI else "auipc"
        imm = s32(w & 0xFFFFF000)
        return "U", mn, opc, rd, 0, 0, 0, 0, imm, f"{mn} {ABI_NAMES[rd]}, 0x{(w >> 12) & 0xFFFFF:X}"

    if opc == OPCODE_JAL:
        raw_j = (
            (((w >> 31) & 1) << 20)
            | (((w >> 12) & 0xFF) << 12)
            | (((w >> 20) & 1) << 11)
            | (((w >> 21) & 0x3FF) << 1)
        )
        imm = sext(raw_j, 21)
        return "J", "jal", opc, rd, 0, 0, 0, 0, imm, f"jal {ABI_NAMES[rd]}, {imm:+d}"

    if opc == OPCODE_JALR:
        imm = sext(w >> 20, 12)
        return "I", "jalr", opc, rd, r1, 0, f3, 0, imm, f"jalr {ABI_NAMES[rd]}, {imm}({ABI_NAMES[r1]})"

    if opc == OPCODE_SYSTEM:
        mn = "ebreak" if ((w >> 20) & 0xFFF) == 1 else "ecall"
        return "I", mn, opc, 0, 0, 0, 0, 0, 0, mn

    return "I", "nop", opc, 0, 0, 0, 0, 0, 0, "nop"


class RiscVWebBridge:
    """Stateful RV32I Silicon Bridge backing the Pyodide WebAssembly Frontend."""

    def __init__(self, ram_size: int = 65536) -> None:
        self.ram_size = ram_size
        self.ram = bytearray(ram_size)
        self.regs = [0] * 32
        self.pc = 0
        self.program_words: list[int] = []
        self.pc_to_line: dict[int, int] = {}
        self.line_to_pcs: dict[int, list[int]] = {}
        self.symbols: dict[str, int] = {}
        self.cycle = 0
        self.halted = False
        self.halt_reason = ""
        self.led_mask = 0x00
        self.dip_mask = 0b00000101  # Pre-enabled SW2=1, SW0=1 (0x05)
        self.uart_buf: list[str] = []
        self.dmem_base = 0x00000100

        self.cnt_alu = 0
        self.cnt_mem = 0
        self.cnt_br = 0
        self.cnt_taken = 0

        self._standalone_asm = StandaloneAssembler()
        self._ext_asm = _ExternalAssembler() if _ExternalAssembler is not None else None
        self._last_snapshot: BridgeCycleSnapshot = self._idle_snapshot()

    def assemble(self, source_code: str) -> dict[str, Any]:
        try:
            if self._ext_asm is not None:
                prog = self._ext_asm.assemble(source_code, base_addr=0)
                self.program_words = list(prog.words)
                self.pc_to_line = dict(prog.pc_to_line)
                self.line_to_pcs = {k: list(v) for k, v in prog.line_to_pcs.items()}
                self.symbols = dict(prog.symbols)
            else:
                w, p2l, l2p, sym = self._standalone_asm.assemble(source_code)
                self.program_words = w
                self.pc_to_line = p2l
                self.line_to_pcs = l2p
                self.symbols = sym
        except Exception as exc:
            ln = getattr(exc, "line_no", 1)
            return {"ok": False, "error": str(exc), "error_line": ln}

        self._reload_program_into_ram()
        return {
            "ok": True,
            "engine_backend": "src_package" if self._ext_asm is not None else "standalone_bridge",
            "word_count": len(self.program_words),
            "pc_to_line": {str(k): v for k, v in self.pc_to_line.items()},
            "line_to_pc": {str(k): v[0] for k, v in self.line_to_pcs.items() if v},
            "symbols": self.symbols,
            "state": asdict(self._last_snapshot),
        }

    def reset(self) -> dict[str, Any]:
        self._reload_program_into_ram()
        return {"ok": True, "state": asdict(self._last_snapshot)}

    def toggle_switch(self, index: int, state: bool | int | None = None) -> dict[str, Any]:
        bit = int(index) & 7
        if state is None:
            self.dip_mask ^= 1 << bit
        elif bool(state):
            self.dip_mask |= 1 << bit
        else:
            self.dip_mask &= ~(1 << bit)
        self.dip_mask &= 0xFF
        self._last_snapshot.dip_mask = self.dip_mask
        self._last_snapshot.wire_values["mmio_io"] = self.dip_mask
        self._last_snapshot.block_probes["MMIO"] = {
            "LEDs (0x10000004)": self.led_mask,
            "DIP_Switches (0x10000008)": self.dip_mask,
        }
        return {"ok": True, "dip_mask": self.dip_mask, "state": asdict(self._last_snapshot)}

    def write_reg(self, reg_id: int | str, value: int | str) -> dict[str, Any]:
        if isinstance(reg_id, str):
            idx = REG_LOOKUP.get(reg_id.strip().lower(), -1)
        else:
            idx = int(reg_id)
        if not 0 <= idx < 32:
            return {"ok": False, "error": f"Invalid register '{reg_id}'"}
        if idx == 0:
            return {"ok": False, "error": "x0 (zero) is hardwired to 0x00000000 in RISC-V"}

        try:
            parsed_val = int(value.strip(), 0) if isinstance(value, str) else int(value)
        except ValueError:
            return {"ok": False, "error": f"Invalid integer literal '{value}'"}

        self.regs[idx] = u32(parsed_val)
        self._last_snapshot.registers = list(self.regs)
        self._last_snapshot.modified_reg = idx
        return {
            "ok": True,
            "reg_id": idx,
            "value": self.regs[idx],
            "state": asdict(self._last_snapshot),
        }

    def set_dmem_base(self, base_addr: int | str) -> dict[str, Any]:
        try:
            addr = int(base_addr.strip(), 0) if isinstance(base_addr, str) else int(base_addr)
        except ValueError:
            addr = 0x100
        self.dmem_base = max(0, min(self.ram_size - 64, addr & ~0x3))
        self._last_snapshot.dmem_base = self.dmem_base
        self._last_snapshot.dmem_words = self._dump_dmem()
        return {"ok": True, "state": asdict(self._last_snapshot)}

    def _reload_program_into_ram(self) -> None:
        self.ram[:] = b"\x00" * self.ram_size
        for i, w in enumerate(self.program_words):
            _write_u32_le(self.ram, i * 4, w)
        for i in range(32):
            self.regs[i] = 0
        self.regs[2] = self.ram_size
        self.pc = 0
        self.cycle = 0
        self.halted = False
        self.halt_reason = ""
        self.led_mask = 0
        self.uart_buf.clear()
        self.cnt_alu = 0
        self.cnt_mem = 0
        self.cnt_br = 0
        self.cnt_taken = 0
        self._last_snapshot = self._idle_snapshot()

    def _peek_disasm(self, pc_addr: int) -> str:
        if 0 <= pc_addr <= self.ram_size - 4 and pc_addr < len(self.program_words) * 4:
            w = _read_u32_le(self.ram, pc_addr)
            if w != 0:
                return _decode_word(w)[9]
        return "halt / end"

    def _dump_dmem(self, count: int = 24) -> list[dict[str, int]]:
        rows: list[dict[str, int]] = []
        for i in range(count):
            a = self.dmem_base + i * 4
            if a + 4 > self.ram_size:
                break
            w = _read_u32_le(self.ram, a)
            rows.append({"addr": a, "unsigned": u32(w), "signed": s32(w)})
        return rows

    def _read_bus(self, addr: int, width: int, signed: bool) -> tuple[int, bool]:
        ua = u32(addr)
        if ua in (MMIO_SWITCHES, 0xFFFF0008):
            v = self.dip_mask & 0xFF
            return (u32(sext(v, 8)) if (width == 1 and signed) else v), True
        if ua in (MMIO_LEDS, 0xFFFF0004):
            v = self.led_mask & 0xFF
            return (u32(sext(v, 8)) if (width == 1 and signed) else v), True
        if ua in (MMIO_UART_TX, 0xFFFF0000):
            return 0, True
        if ua + width > self.ram_size:
            raise RuntimeError(f"Load address out of bounds: 0x{ua:08X}")
        if width == 1:
            b = self.ram[ua]
            return (u32(sext(b, 8)) if signed else b), False
        if width == 2:
            if ua % 2 != 0:
                raise RuntimeError(f"Misaligned halfword load at 0x{ua:08X}")
            h = int.from_bytes(self.ram[ua : ua + 2], "little")
            return (u32(sext(h, 16)) if signed else h), False
        if ua % 4 != 0:
            raise RuntimeError(f"Misaligned word load at 0x{ua:08X}")
        return _read_u32_le(self.ram, ua), False

    def _write_bus(self, addr: int, width: int, val: int) -> bool:
        ua = u32(addr)
        if ua in (MMIO_UART_TX, 0xFFFF0000):
            self.uart_buf.append(chr(val & 0xFF))
            return True
        if ua in (MMIO_LEDS, 0xFFFF0004):
            self.led_mask = val & 0xFF
            return True
        if ua in (MMIO_SWITCHES, 0xFFFF0008):
            return True
        if ua + width > self.ram_size:
            raise RuntimeError(f"Store address out of bounds: 0x{ua:08X}")
        if width == 1:
            self.ram[ua] = val & 0xFF
        elif width == 2:
            if ua % 2 != 0:
                raise RuntimeError(f"Misaligned halfword store at 0x{ua:08X}")
            self.ram[ua : ua + 2] = (val & 0xFFFF).to_bytes(2, "little")
        else:
            if ua % 4 != 0:
                raise RuntimeError(f"Misaligned word store at 0x{ua:08X}")
            _write_u32_le(self.ram, ua, val)
        return False

    def step(self) -> dict[str, Any]:
        if self.halted:
            return {"ok": True, "state": asdict(self._last_snapshot)}

        prog_end = len(self.program_words) * 4
        if prog_end == 0 or self.pc >= prog_end:
            self.halted = True
            self.halt_reason = "Reached end of program"
            self._last_snapshot.halted = True
            self._last_snapshot.halt_reason = self.halt_reason
            return {"ok": True, "state": asdict(self._last_snapshot)}

        pc_exec = u32(self.pc)
        raw = _read_u32_le(self.ram, pc_exec)
        if raw == 0:
            self.halted = True
            self.halt_reason = f"Zero instruction at 0x{pc_exec:08X}"
            self._last_snapshot.halted = True
            self._last_snapshot.halt_reason = self.halt_reason
            return {"ok": True, "state": asdict(self._last_snapshot)}

        fmt, mn, opc, rd, r1, r2, _f3, _f7, imm_s, disasm = _decode_word(raw)
        pc_p4 = u32(pc_exec + 4)
        rs1_v = 0 if r1 == 0 else u32(self.regs[r1])
        rs2_v = 0 if r2 == 0 else u32(self.regs[r2])
        imm_u = u32(imm_s)

        ctrl = {"RegWrite": 0, "ALUSrc": 0, "MemRead": 0, "MemWrite": 0, "MemToReg": 0, "PCSrc": 0}
        wires: set[str] = {"pc_out", "pc_imem", "pc_add4", "imem_inst"}
        blocks: set[str] = {"MUX_PC", "PC", "ADD_PC4", "IMEM", "CTRL"}

        alu_a, alu_b, alu_op = rs1_v, rs2_v, "ADD"
        alu_res = 0
        mem_addr = 0
        mem_rd = 0
        wb_v = 0
        mmio_hit = False
        br_tgt = u32(pc_exec + imm_s)
        pc_nxt = pc_p4
        mod_reg: int | None = None

        try:
            if opc == OPCODE_OP:
                ctrl["RegWrite"] = 1
                alu_op = mn.upper()
                alu_res = _alu_eval(alu_op, alu_a, alu_b)
                wb_v = alu_res
                self.cnt_alu += 1
                wires |= {
                    "inst_rs1", "inst_rs2", "inst_rd", "rd1_alu", "rd2_mux",
                    "mux_alu", "alu_wb", "wb_reg", "add4_muxpc", "muxpc_pc",
                }
                blocks |= {"REGFILE", "MUX_ALUSRC", "ALU", "MUX_WB"}

            elif opc == OPCODE_OP_IMM:
                ctrl["RegWrite"] = 1
                ctrl["ALUSrc"] = 1
                alu_b = imm_u
                op_map = {
                    "addi": "ADD", "slti": "SLT", "sltiu": "SLTU",
                    "xori": "XOR", "ori": "OR", "andi": "AND",
                    "slli": "SLL", "srli": "SRL", "srai": "SRA",
                }
                alu_op = op_map[mn]
                alu_res = _alu_eval(alu_op, alu_a, alu_b)
                wb_v = alu_res
                self.cnt_alu += 1
                wires |= {
                    "inst_rs1", "inst_rd", "inst_imm", "rd1_alu", "imm_mux",
                    "mux_alu", "alu_wb", "wb_reg", "add4_muxpc", "muxpc_pc",
                }
                blocks |= {"REGFILE", "IMMGEN", "MUX_ALUSRC", "ALU", "MUX_WB"}

            elif opc == OPCODE_LOAD:
                ctrl["RegWrite"] = 1
                ctrl["ALUSrc"] = 1
                ctrl["MemRead"] = 1
                ctrl["MemToReg"] = 1
                alu_b = imm_u
                alu_res = _alu_eval("ADD", alu_a, alu_b)
                mem_addr = alu_res
                w_cfg = {"lb": (1, True), "lbu": (1, False), "lh": (2, True), "lhu": (2, False), "lw": (4, True)}[mn]
                mem_rd, mmio_hit = self._read_bus(mem_addr, w_cfg[0], w_cfg[1])
                wb_v = mem_rd
                self.cnt_mem += 1
                wires |= {
                    "inst_rs1", "inst_rd", "inst_imm", "rd1_alu", "imm_mux",
                    "mux_alu", "alu_dmem", "dmem_wb", "wb_reg", "add4_muxpc", "muxpc_pc",
                }
                blocks |= {"REGFILE", "IMMGEN", "MUX_ALUSRC", "ALU", "DMEM", "MUX_WB"}
                if mmio_hit:
                    wires.add("mmio_io")
                    blocks.add("MMIO")

            elif opc == OPCODE_STORE:
                ctrl["ALUSrc"] = 1
                ctrl["MemWrite"] = 1
                alu_b = imm_u
                alu_res = _alu_eval("ADD", alu_a, alu_b)
                mem_addr = alu_res
                w_sz = {"sb": 1, "sh": 2, "sw": 4}[mn]
                mmio_hit = self._write_bus(mem_addr, w_sz, rs2_v)
                self.cnt_mem += 1
                wires |= {
                    "inst_rs1", "inst_rs2", "inst_imm", "rd1_alu", "imm_mux",
                    "mux_alu", "rd2_dmem", "alu_dmem", "add4_muxpc", "muxpc_pc",
                }
                blocks |= {"REGFILE", "IMMGEN", "MUX_ALUSRC", "ALU", "DMEM"}
                if mmio_hit:
                    wires.add("mmio_io")
                    blocks.add("MMIO")

            elif opc == OPCODE_BRANCH:
                alu_op = "SUB"
                alu_res = _alu_eval("SUB", alu_a, alu_b)
                take = {
                    "beq": rs1_v == rs2_v,
                    "bne": rs1_v != rs2_v,
                    "blt": s32(rs1_v) < s32(rs2_v),
                    "bge": s32(rs1_v) >= s32(rs2_v),
                    "bltu": rs1_v < rs2_v,
                    "bgeu": rs1_v >= rs2_v,
                }[mn]
                self.cnt_br += 1
                wires |= {
                    "inst_rs1", "inst_rs2", "inst_imm", "rd1_alu", "rd2_mux",
                    "mux_alu", "pc_addbr", "imm_addbr", "alu_zero",
                }
                blocks |= {"REGFILE", "IMMGEN", "MUX_ALUSRC", "ALU", "ADD_BR"}
                if take:
                    ctrl["PCSrc"] = 1
                    pc_nxt = br_tgt
                    self.cnt_taken += 1
                    wires |= {"addbr_muxpc", "muxpc_pc"}
                else:
                    wires |= {"add4_muxpc", "muxpc_pc"}

            elif opc in (OPCODE_LUI, OPCODE_AUIPC):
                ctrl["RegWrite"] = 1
                ctrl["ALUSrc"] = 1
                alu_a = 0 if opc == OPCODE_LUI else pc_exec
                alu_b = imm_u
                alu_res = imm_u if opc == OPCODE_LUI else u32(pc_exec + imm_u)
                wb_v = alu_res
                self.cnt_alu += 1
                wires |= {
                    "inst_rd", "inst_imm", "imm_mux", "mux_alu",
                    "alu_wb", "wb_reg", "add4_muxpc", "muxpc_pc",
                }
                blocks |= {"REGFILE", "IMMGEN", "MUX_ALUSRC", "ALU", "MUX_WB"}

            elif opc in (OPCODE_JAL, OPCODE_JALR):
                ctrl["RegWrite"] = 1
                ctrl["PCSrc"] = 1
                wires |= {"inst_rd", "inst_imm", "pc4_wb", "wb_reg", "addbr_muxpc", "muxpc_pc"}
                blocks |= {"REGFILE", "IMMGEN", "ADD_BR", "MUX_WB"}
                if opc == OPCODE_JALR:
                    ctrl["ALUSrc"] = 1
                    alu_b = imm_u
                    br_tgt = u32((rs1_v + imm_s) & ~1)
                    alu_res = br_tgt
                    wires |= {"inst_rs1", "rd1_alu", "imm_mux", "mux_alu"}
                    blocks |= {"MUX_ALUSRC", "ALU"}
                else:
                    wires |= {"pc_addbr", "imm_addbr"}
                wb_v = pc_p4
                pc_nxt = br_tgt
                self.cnt_br += 1
                self.cnt_taken += 1

            elif opc == OPCODE_SYSTEM:
                if mn == "ebreak":
                    self.halted = True
                    self.halt_reason = f"EBREAK hit at PC=0x{pc_exec:08X}"
                else:
                    sys_id = self.regs[17] & MASK32
                    if sys_id == 1:
                        self.uart_buf.append(str(s32(self.regs[10])))
                    elif sys_id == 11:
                        self.uart_buf.append(chr(self.regs[10] & 0xFF))
                    else:
                        self.halted = True
                        self.halt_reason = f"ECALL exit at PC=0x{pc_exec:08X}"
        except RuntimeError as exc:
            self.halted = True
            self.halt_reason = str(exc)

        if ctrl["RegWrite"] and rd != 0 and not (self.halted and "Misaligned" in self.halt_reason):
            self.regs[rd] = u32(wb_v)
            mod_reg = rd
        self.regs[0] = 0

        if not self.halted:
            self.pc = pc_nxt
        self.cycle += 1
        alu_z = alu_res == 0

        wire_vals = {
            "muxpc_pc": pc_nxt,
            "pc_out": pc_exec,
            "pc_imem": pc_exec,
            "pc_add4": pc_exec,
            "add4_muxpc": pc_p4,
            "pc4_wb": pc_p4,
            "imem_inst": raw,
            "inst_rs1": r1,
            "inst_rs2": r2,
            "inst_rd": rd,
            "inst_imm": imm_u,
            "rd1_alu": alu_a,
            "rd2_mux": rs2_v,
            "rd2_dmem": rs2_v,
            "imm_mux": imm_u,
            "mux_alu": alu_b,
            "pc_addbr": pc_exec,
            "imm_addbr": imm_u,
            "addbr_muxpc": br_tgt,
            "alu_zero": int(alu_z),
            "alu_dmem": alu_res,
            "alu_wb": alu_res,
            "dmem_wb": mem_rd,
            "wb_reg": wb_v,
            "mmio_io": self.led_mask if ctrl["MemWrite"] else self.dip_mask,
        }

        probes: dict[str, dict[str, Any]] = {
            "MUX_PC": {"In0 (PC+4)": pc_p4, "In1 (Target)": br_tgt, "PCSrc": ctrl["PCSrc"], "Out (PC_Next)": pc_nxt},
            "PC": {"PC_Executed": pc_exec, "PC_Next": self.pc},
            "ADD_PC4": {"A (PC)": pc_exec, "B (4)": 4, "Sum (PC+4)": pc_p4},
            "IMEM": {"Addr": pc_exec, "InstWord": raw, "ASM": disasm},
            "CTRL": {"Format": f"{fmt}-Type ({mn.upper()})", **ctrl},
            "REGFILE": {
                f"RD1 ({ABI_NAMES[r1]})": rs1_v,
                f"RD2 ({ABI_NAMES[r2]})": rs2_v,
                f"WD3 ({ABI_NAMES[rd]})": wb_v,
                "RegWrite": ctrl["RegWrite"],
            },
            "IMMGEN": {"Imm32_Out": imm_u},
            "MUX_ALUSRC": {"In0 (RD2)": rs2_v, "In1 (Imm32)": imm_u, "ALUSrc": ctrl["ALUSrc"], "Out (SrcB)": alu_b},
            "ADD_BR": {"A (PC)": pc_exec, "B (Imm32)": imm_u, "BranchTarget": br_tgt},
            "ALU": {"Op": alu_op, "SrcA": alu_a, "SrcB": alu_b, "Result": alu_res, "Zero": int(alu_z)},
            "DMEM": {
                "Addr": mem_addr,
                "WriteData": rs2_v,
                "ReadData": mem_rd,
                "MemRead": ctrl["MemRead"],
                "MemWrite": ctrl["MemWrite"],
            },
            "MUX_WB": {
                "In0 (ALU)": alu_res,
                "In1 (DMEM)": mem_rd,
                "In2 (PC+4)": pc_p4,
                "MemToReg": ctrl["MemToReg"],
                "WB_Out": wb_v,
            },
            "MMIO": {
                "LEDs (0x10000004)": self.led_mask,
                "DIP_Switches (0x10000008)": self.dip_mask,
            },
        }

        tot = max(1, self.cycle)
        self._last_snapshot = BridgeCycleSnapshot(
            cycle=self.cycle,
            halted=self.halted,
            halt_reason=self.halt_reason,
            pc_current=self.pc,
            pc_executed=pc_exec,
            pc_plus4=pc_p4,
            pc_branch_target=br_tgt,
            pc_next=pc_nxt,
            active_line=self.pc_to_line.get(self.pc),
            instruction_word=raw,
            asm_text=disasm,
            next_asm_text="HALTED" if self.halted else self._peek_disasm(self.pc),
            inst_format=fmt,
            mnemonic=mn,
            alu_op=alu_op,
            alu_in_a=alu_a,
            alu_in_b=alu_b,
            alu_result=alu_res,
            alu_zero=alu_z,
            imm_ext=imm_u,
            mem_addr=mem_addr,
            mem_write_data=rs2_v,
            mem_read_data=mem_rd,
            wb_data=wb_v,
            modified_reg=mod_reg,
            led_mask=self.led_mask,
            dip_mask=self.dip_mask,
            uart_output="".join(self.uart_buf),
            ctrl=ctrl,
            active_wires=sorted(wires),
            active_blocks=sorted(blocks),
            wire_values=wire_vals,
            block_probes=probes,
            registers=list(self.regs),
            dmem_base=self.dmem_base,
            dmem_words=self._dump_dmem(),
            perf={
                "cycles": self.cycle,
                "alu_pct": round(self.cnt_alu * 100.0 / tot, 1),
                "mem_pct": round(self.cnt_mem * 100.0 / tot, 1),
                "branch_pct": round(self.cnt_br * 100.0 / tot, 1),
            },
        )
        return {"ok": True, "state": asdict(self._last_snapshot)}

    def _idle_snapshot(self) -> BridgeCycleSnapshot:
        first_word = self.program_words[0] if self.program_words else 0x00000013
        init_wires = {wid: 0 for wid in ALL_WIRE_IDS}
        init_wires["pc_out"] = self.pc
        init_wires["pc_imem"] = self.pc
        init_wires["pc_add4"] = self.pc
        init_wires["add4_muxpc"] = u32(self.pc + 4)
        init_wires["pc4_wb"] = u32(self.pc + 4)
        init_wires["imem_inst"] = u32(first_word)
        init_wires["mmio_io"] = self.dip_mask

        init_probes: dict[str, dict[str, Any]] = {
            b: {"Status": "Ready — Click Step Clock or Run"}
            for b in ALL_BLOCK_IDS
        }
        init_probes["PC"] = {"PC_Current": self.pc, "PC_Plus4": u32(self.pc + 4)}
        init_probes["IMEM"] = {"Addr": self.pc, "InstWord": u32(first_word), "NextASM": self._peek_disasm(self.pc)}
        init_probes["MMIO"] = {
            "LEDs (0x10000004)": self.led_mask,
            "DIP_Switches (0x10000008)": self.dip_mask,
        }

        return BridgeCycleSnapshot(
            cycle=0,
            halted=False,
            halt_reason="",
            pc_current=self.pc,
            pc_executed=0,
            pc_plus4=4,
            pc_branch_target=0,
            pc_next=0,
            active_line=self.pc_to_line.get(self.pc),
            instruction_word=u32(first_word),
            asm_text="reset (ready)",
            next_asm_text=self._peek_disasm(self.pc),
            inst_format="I",
            mnemonic="nop",
            alu_op="IDLE",
            alu_in_a=0,
            alu_in_b=0,
            alu_result=0,
            alu_zero=True,
            imm_ext=0,
            mem_addr=0,
            mem_write_data=0,
            mem_read_data=0,
            wb_data=0,
            modified_reg=None,
            led_mask=self.led_mask,
            dip_mask=self.dip_mask,
            uart_output="",
            ctrl={"RegWrite": 0, "ALUSrc": 0, "MemRead": 0, "MemWrite": 0, "MemToReg": 0, "PCSrc": 0},
            active_wires=[],
            active_blocks=[],
            wire_values=init_wires,
            block_probes=init_probes,
            registers=list(self.regs),
            dmem_base=self.dmem_base,
            dmem_words=self._dump_dmem(),
            perf={"cycles": 0, "alu_pct": 0.0, "mem_pct": 0.0, "branch_pct": 0.0},
        )


# Singleton instance + JSON-serializable module-level endpoints for Pyodide JS
BRIDGE = RiscVWebBridge()


def assemble(source_code: str) -> str:
    """Compiles RV32I assembly and loads RAM; returns JSON string."""
    return json.dumps(BRIDGE.assemble(source_code))


def step() -> str:
    """Executes one RV32I clock cycle; returns JSON string."""
    return json.dumps(BRIDGE.step())


def reset() -> str:
    """Resets CPU registers, PC, and RAM to initial loaded program; returns JSON string."""
    return json.dumps(BRIDGE.reset())


def toggle_switch(index: int, state: bool | int | None = None) -> str:
    """Sets or toggles DIP switch `index` (0..7) mapped to `0x10000008`; returns JSON string."""
    return json.dumps(BRIDGE.toggle_switch(index, state))


def write_reg(reg_id: int | str, value: int | str) -> str:
    """Live-edits architectural register `x1..x31`; returns JSON string."""
    return json.dumps(BRIDGE.write_reg(reg_id, value))


def set_dmem_base(base_addr: int | str) -> str:
    """Changes the base address window of the Data Memory inspector; returns JSON string."""
    return json.dumps(BRIDGE.set_dmem_base(base_addr))
