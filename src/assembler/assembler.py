"""Two-pass RV32I Assembler with Pseudo-Instruction expansion and .hex / .bin export."""

from dataclasses import dataclass
from pathlib import Path
import struct

from src.assembler.lexer import (
    AssemblerSyntaxError,
    parse_immediate,
    parse_mem_operand,
    tokenize_source,
)
from src.isa.constants import (
    F3_ADD_SUB,
    F3_AND,
    F3_BEQ,
    F3_BGE,
    F3_BGEU,
    F3_BLT,
    F3_BLTU,
    F3_BNE,
    F3_LB,
    F3_LBU,
    F3_LH,
    F3_LHU,
    F3_LW,
    F3_OR,
    F3_SB,
    F3_SH,
    F3_SLL,
    F3_SLT,
    F3_SLTU,
    F3_SRL_SRA,
    F3_SW,
    F3_XOR,
    F7_ALT,
    F7_DEFAULT,
    MASK32,
    OPCODE_AUIPC,
    OPCODE_BRANCH,
    OPCODE_JAL,
    OPCODE_JALR,
    OPCODE_LOAD,
    OPCODE_LUI,
    OPCODE_MISC_MEM,
    OPCODE_OP,
    OPCODE_OP_IMM,
    OPCODE_STORE,
    OPCODE_SYSTEM,
    parse_register,
)
from src.isa.decoder import sign_extend


@dataclass(frozen=True, slots=True)
class ExpandedInstruction:
    """One base RV32I instruction positioned at `pc` during Pass 1."""

    pc: int
    line_no: int
    mnemonic: str
    operands: tuple[str, ...]


@dataclass
class AssembledProgram:
    """Output bundle produced by the Two-Pass RV32I Assembler."""

    words: list[int]
    symbols: dict[str, int]
    pc_to_line: dict[int, int]
    line_to_pcs: dict[int, list[int]]
    base_addr: int = 0

    def to_hex(self) -> str:
        """Formats 32-bit words as 8-character uppercase hex lines (Vivado/ModelSim `$readmemh`)."""
        return "\n".join(f"{w & MASK32:08X}" for w in self.words) + ("\n" if self.words else "")

    def to_bytes(self) -> bytes:
        """Packs 32-bit words into a Little-Endian binary image."""
        return b"".join(struct.pack("<I", w & MASK32) for w in self.words)

    def save_hex(self, path: str | Path) -> None:
        Path(path).write_text(self.to_hex(), encoding="utf-8")

    def save_bin(self, path: str | Path) -> None:
        Path(path).write_bytes(self.to_bytes())


# --- Bit-level instruction encoders ------------------------------------------

def encode_r(opcode: int, rd: int, funct3: int, rs1: int, rs2: int, funct7: int) -> int:
    return (
        ((funct7 & 0x7F) << 25)
        | ((rs2 & 0x1F) << 20)
        | ((rs1 & 0x1F) << 15)
        | ((funct3 & 0x07) << 12)
        | ((rd & 0x1F) << 7)
        | (opcode & 0x7F)
    ) & MASK32


def encode_i(opcode: int, rd: int, funct3: int, rs1: int, imm12: int, line_no: int) -> int:
    if not -2048 <= imm12 <= 2047:
        raise AssemblerSyntaxError(line_no, f"12-bit signed immediate out of range [-2048, 2047]: {imm12}")
    return (
        (((imm12 & 0xFFF)) << 20)
        | ((rs1 & 0x1F) << 15)
        | ((funct3 & 0x07) << 12)
        | ((rd & 0x1F) << 7)
        | (opcode & 0x7F)
    ) & MASK32


def encode_s(opcode: int, funct3: int, rs1: int, rs2: int, imm12: int, line_no: int) -> int:
    if not -2048 <= imm12 <= 2047:
        raise AssemblerSyntaxError(line_no, f"S-type offset out of range [-2048, 2047]: {imm12}")
    u = imm12 & 0xFFF
    imm_11_5 = (u >> 5) & 0x7F
    imm_4_0 = u & 0x1F
    return (
        (imm_11_5 << 25)
        | ((rs2 & 0x1F) << 20)
        | ((rs1 & 0x1F) << 15)
        | ((funct3 & 0x07) << 12)
        | (imm_4_0 << 7)
        | (opcode & 0x7F)
    ) & MASK32


def encode_b(opcode: int, funct3: int, rs1: int, rs2: int, offset: int, line_no: int) -> int:
    if (offset % 2) != 0:
        raise AssemblerSyntaxError(line_no, f"Branch offset must be 2-byte aligned, got {offset}")
    if not -4096 <= offset <= 4094:
        raise AssemblerSyntaxError(line_no, f"Branch offset out of range [-4096, 4094]: {offset}")
    u = offset & 0x1FFF
    b12 = (u >> 12) & 0x1
    b11 = (u >> 11) & 0x1
    b10_5 = (u >> 5) & 0x3F
    b4_1 = (u >> 1) & 0xF
    return (
        (b12 << 31)
        | (b10_5 << 25)
        | ((rs2 & 0x1F) << 20)
        | ((rs1 & 0x1F) << 15)
        | ((funct3 & 0x07) << 12)
        | (b4_1 << 8)
        | (b11 << 7)
        | (opcode & 0x7F)
    ) & MASK32


def encode_u(opcode: int, rd: int, imm20: int, line_no: int) -> int:
    if not 0 <= imm20 <= 0xFFFFF:
        raise AssemblerSyntaxError(line_no, f"U-type 20-bit immediate out of range [0, 0xFFFFF]: {imm20:#x}")
    return (((imm20 & 0xFFFFF) << 12) | ((rd & 0x1F) << 7) | (opcode & 0x7F)) & MASK32


def encode_j(opcode: int, rd: int, offset: int, line_no: int) -> int:
    if (offset % 2) != 0:
        raise AssemblerSyntaxError(line_no, f"JAL offset must be 2-byte aligned, got {offset}")
    if not -1048576 <= offset <= 1048574:
        raise AssemblerSyntaxError(line_no, f"JAL offset out of range [-1048576, 1048574]: {offset}")
    u = offset & 0x1FFFFF
    j20 = (u >> 20) & 0x1
    j19_12 = (u >> 12) & 0xFF
    j11 = (u >> 11) & 0x1
    j10_1 = (u >> 1) & 0x3FF
    return (
        (j20 << 31)
        | (j10_1 << 21)
        | (j11 << 20)
        | (j19_12 << 12)
        | ((rd & 0x1F) << 7)
        | (opcode & 0x7F)
    ) & MASK32


# --- Lookup tables for Base RV32I instructions -------------------------------

_R_SPECS: dict[str, tuple[int, int]] = {
    "add": (F3_ADD_SUB, F7_DEFAULT),
    "sub": (F3_ADD_SUB, F7_ALT),
    "sll": (F3_SLL, F7_DEFAULT),
    "slt": (F3_SLT, F7_DEFAULT),
    "sltu": (F3_SLTU, F7_DEFAULT),
    "xor": (F3_XOR, F7_DEFAULT),
    "srl": (F3_SRL_SRA, F7_DEFAULT),
    "sra": (F3_SRL_SRA, F7_ALT),
    "or": (F3_OR, F7_DEFAULT),
    "and": (F3_AND, F7_DEFAULT),
}

_I_ALU_SPECS: dict[str, int] = {
    "addi": F3_ADD_SUB,
    "slti": F3_SLT,
    "sltiu": F3_SLTU,
    "xori": F3_XOR,
    "ori": F3_OR,
    "andi": F3_AND,
}

_SHIFT_IMM_SPECS: dict[str, tuple[int, int]] = {
    "slli": (F3_SLL, F7_DEFAULT),
    "srli": (F3_SRL_SRA, F7_DEFAULT),
    "srai": (F3_SRL_SRA, F7_ALT),
}

_LOAD_SPECS: dict[str, int] = {
    "lb": F3_LB,
    "lh": F3_LH,
    "lw": F3_LW,
    "lbu": F3_LBU,
    "lhu": F3_LHU,
}

_STORE_SPECS: dict[str, int] = {
    "sb": F3_SB,
    "sh": F3_SH,
    "sw": F3_SW,
}

_BRANCH_SPECS: dict[str, int] = {
    "beq": F3_BEQ,
    "bne": F3_BNE,
    "blt": F3_BLT,
    "bge": F3_BGE,
    "bltu": F3_BLTU,
    "bgeu": F3_BGEU,
}


def _expand_pseudo(
    mnem: str,
    ops: tuple[str, ...],
    line_no: int,
    constants: dict[str, int],
) -> list[tuple[str, tuple[str, ...]]]:
    """Expands RV32I pseudo-instructions into exact 1- or 2-instruction sequences."""
    if mnem == "nop":
        if ops:
            raise AssemblerSyntaxError(line_no, "'nop' takes no operands")
        return [("addi", ("zero", "zero", "0"))]

    if mnem == "ret":
        if ops:
            raise AssemblerSyntaxError(line_no, "'ret' takes no operands")
        return [("jalr", ("zero", "0(ra)"))]

    if mnem == "mv":
        if len(ops) != 2:
            raise AssemblerSyntaxError(line_no, "'mv' expects: mv rd, rs")
        return [("addi", (ops[0], ops[1], "0"))]

    if mnem == "not":
        if len(ops) != 2:
            raise AssemblerSyntaxError(line_no, "'not' expects: not rd, rs")
        return [("xori", (ops[0], ops[1], "-1"))]

    if mnem == "neg":
        if len(ops) != 2:
            raise AssemblerSyntaxError(line_no, "'neg' expects: neg rd, rs")
        return [("sub", (ops[0], "zero", ops[1]))]

    if mnem == "seqz":
        if len(ops) != 2:
            raise AssemblerSyntaxError(line_no, "'seqz' expects: seqz rd, rs")
        return [("sltiu", (ops[0], ops[1], "1"))]

    if mnem == "snez":
        if len(ops) != 2:
            raise AssemblerSyntaxError(line_no, "'snez' expects: snez rd, rs")
        return [("sltu", (ops[0], "zero", ops[1]))]

    if mnem == "sltz":
        if len(ops) != 2:
            raise AssemblerSyntaxError(line_no, "'sltz' expects: sltz rd, rs")
        return [("slt", (ops[0], ops[1], "zero"))]

    if mnem == "sgtz":
        if len(ops) != 2:
            raise AssemblerSyntaxError(line_no, "'sgtz' expects: sgtz rd, rs")
        return [("slt", (ops[0], "zero", ops[1]))]

    if mnem == "li":
        if len(ops) != 2:
            raise AssemblerSyntaxError(line_no, "'li' expects: li rd, imm")
        rd_tok, imm_tok = ops
        imm = parse_immediate(imm_tok, line_no, constants)
        if -2048 <= imm <= 2047:
            return [("addi", (rd_tok, "zero", str(imm)))]
        u = imm & MASK32
        lo12 = sign_extend(u & 0xFFF, 12)
        hi20 = ((u + 0x800) >> 12) & 0xFFFFF
        if lo12 == 0:
            return [("lui", (rd_tok, hex(hi20)))]
        return [
            ("lui", (rd_tok, hex(hi20))),
            ("addi", (rd_tok, rd_tok, str(lo12))),
        ]

    if mnem == "la":
        if len(ops) != 2:
            raise AssemblerSyntaxError(line_no, "'la' expects: la rd, label")
        # Uses internal pseudo-markers resolved in Pass 2 from PC-relative symbol address
        return [
            ("__la_hi", (ops[0], ops[1])),
            ("__la_lo", (ops[0], ops[1])),
        ]

    if mnem == "j":
        if len(ops) != 1:
            raise AssemblerSyntaxError(line_no, "'j' expects: j label")
        return [("jal", ("zero", ops[0]))]

    if mnem == "call":
        if len(ops) != 1:
            raise AssemblerSyntaxError(line_no, "'call' expects: call label")
        return [("jal", ("ra", ops[0]))]

    if mnem == "jal" and len(ops) == 1:
        return [("jal", ("ra", ops[0]))]

    if mnem == "jr":
        if len(ops) != 1:
            raise AssemblerSyntaxError(line_no, "'jr' expects: jr rs")
        return [("jalr", ("zero", f"0({ops[0]})"))]

    if mnem == "jalr" and len(ops) == 1:
        return [("jalr", ("ra", f"0({ops[0]})"))]

    # Branch pseudos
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


class Assembler:
    """Two-pass RV32I Assembler translating `.asm` text into 32-bit machine code."""

    def assemble(self, source: str, base_addr: int = 0) -> AssembledProgram:
        parsed_lines, constants = tokenize_source(source)

        # --- PASS 1: Build Symbol Table & Expand Pseudo-Instructions ---------
        symbols: dict[str, int] = {}
        expanded: list[ExpandedInstruction] = []
        pc_to_line: dict[int, int] = {}
        line_to_pcs: dict[int, list[int]] = {}
        pc = base_addr

        for item in parsed_lines:
            for label in item.labels:
                if label in symbols:
                    raise AssemblerSyntaxError(item.line_no, f"Duplicate label '{label}'")
                symbols[label] = pc

            if item.mnemonic is None:
                continue

            if item.mnemonic == ".word":
                for op in item.operands:
                    expanded.append(ExpandedInstruction(pc, item.line_no, ".word", (op,)))
                    pc_to_line[pc] = item.line_no
                    line_to_pcs.setdefault(item.line_no, []).append(pc)
                    pc += 4
                continue

            seq = _expand_pseudo(item.mnemonic, item.operands, item.line_no, constants)
            for sub_mnem, sub_ops in seq:
                expanded.append(ExpandedInstruction(pc, item.line_no, sub_mnem, sub_ops))
                pc_to_line[pc] = item.line_no
                line_to_pcs.setdefault(item.line_no, []).append(pc)
                pc += 4

        # --- PASS 2: Resolve Labels & Pack 32-bit Machine Words --------------
        words: list[int] = []
        for ins in expanded:
            word = self._encode_one(ins, symbols, constants)
            words.append(word)

        return AssembledProgram(
            words=words,
            symbols=symbols,
            pc_to_line=pc_to_line,
            line_to_pcs=line_to_pcs,
            base_addr=base_addr,
        )

    def assemble_file(self, path: str | Path, base_addr: int = 0) -> AssembledProgram:
        text = Path(path).read_text(encoding="utf-8")
        return self.assemble(text, base_addr=base_addr)

    @staticmethod
    def _reg(token: str, line_no: int) -> int:
        try:
            return parse_register(token)
        except ValueError as exc:
            raise AssemblerSyntaxError(line_no, str(exc)) from exc

    @staticmethod
    def _resolve_target_offset(
        token: str,
        curr_pc: int,
        line_no: int,
        symbols: dict[str, int],
        constants: dict[str, int],
    ) -> int:
        s = token.strip()
        if s in symbols:
            return symbols[s] - curr_pc
        return parse_immediate(s, line_no, constants)

    def _encode_one(
        self,
        ins: ExpandedInstruction,
        symbols: dict[str, int],
        constants: dict[str, int],
    ) -> int:
        m = ins.mnemonic
        ops = ins.operands
        ln = ins.line_no

        if m == ".word":
            val = symbols[ops[0]] if ops[0] in symbols else parse_immediate(ops[0], ln, constants)
            return val & MASK32

        if m == "__la_hi":
            rd = self._reg(ops[0], ln)
            if ops[1] not in symbols:
                raise AssemblerSyntaxError(ln, f"Undefined label '{ops[1]}' in 'la'")
            delta = (symbols[ops[1]] - ins.pc) & MASK32
            hi20 = ((delta + 0x800) >> 12) & 0xFFFFF
            return encode_u(OPCODE_AUIPC, rd, hi20, ln)

        if m == "__la_lo":
            rd = self._reg(ops[0], ln)
            auipc_pc = ins.pc - 4
            delta = (symbols[ops[1]] - auipc_pc) & MASK32
            lo12 = sign_extend(delta & 0xFFF, 12)
            return encode_i(OPCODE_OP_IMM, rd, F3_ADD_SUB, rd, lo12, ln)

        # 1. R-type
        if m in _R_SPECS:
            if len(ops) != 3:
                raise AssemblerSyntaxError(ln, f"'{m}' expects 3 operands: {m} rd, rs1, rs2")
            f3, f7 = _R_SPECS[m]
            return encode_r(
                OPCODE_OP,
                self._reg(ops[0], ln),
                f3,
                self._reg(ops[1], ln),
                self._reg(ops[2], ln),
                f7,
            )

        # 2. Immediate ALU
        if m in _I_ALU_SPECS:
            if len(ops) != 3:
                raise AssemblerSyntaxError(ln, f"'{m}' expects 3 operands: {m} rd, rs1, imm")
            imm = parse_immediate(ops[2], ln, constants)
            return encode_i(
                OPCODE_OP_IMM,
                self._reg(ops[0], ln),
                _I_ALU_SPECS[m],
                self._reg(ops[1], ln),
                imm,
                ln,
            )

        if m in _SHIFT_IMM_SPECS:
            if len(ops) != 3:
                raise AssemblerSyntaxError(ln, f"'{m}' expects 3 operands: {m} rd, rs1, shamt")
            shamt = parse_immediate(ops[2], ln, constants)
            if not 0 <= shamt <= 31:
                raise AssemblerSyntaxError(ln, f"Shift amount out of range 0..31: {shamt}")
            f3, f7 = _SHIFT_IMM_SPECS[m]
            imm12 = ((f7 & 0x7F) << 5) | (shamt & 0x1F)
            return encode_i(
                OPCODE_OP_IMM,
                self._reg(ops[0], ln),
                f3,
                self._reg(ops[1], ln),
                sign_extend(imm12, 12),
                ln,
            )

        # 3. Loads
        if m in _LOAD_SPECS:
            if len(ops) == 2:
                off_tok, base_tok = parse_mem_operand(ops[1], ln)
            elif len(ops) == 3:
                base_tok, off_tok = ops[1], ops[2]
            else:
                raise AssemblerSyntaxError(ln, f"'{m}' expects: {m} rd, offset(rs1)")
            imm = parse_immediate(off_tok, ln, constants)
            return encode_i(
                OPCODE_LOAD,
                self._reg(ops[0], ln),
                _LOAD_SPECS[m],
                self._reg(base_tok, ln),
                imm,
                ln,
            )

        # 4. Stores
        if m in _STORE_SPECS:
            if len(ops) == 2:
                off_tok, base_tok = parse_mem_operand(ops[1], ln)
            elif len(ops) == 3:
                base_tok, off_tok = ops[1], ops[2]
            else:
                raise AssemblerSyntaxError(ln, f"'{m}' expects: {m} rs2, offset(rs1)")
            imm = parse_immediate(off_tok, ln, constants)
            return encode_s(
                OPCODE_STORE,
                _STORE_SPECS[m],
                self._reg(base_tok, ln),
                self._reg(ops[0], ln),
                imm,
                ln,
            )

        # 5. Branches
        if m in _BRANCH_SPECS:
            if len(ops) != 3:
                raise AssemblerSyntaxError(ln, f"'{m}' expects: {m} rs1, rs2, label")
            offset = self._resolve_target_offset(ops[2], ins.pc, ln, symbols, constants)
            return encode_b(
                OPCODE_BRANCH,
                _BRANCH_SPECS[m],
                self._reg(ops[0], ln),
                self._reg(ops[1], ln),
                offset,
                ln,
            )

        # 6. Jumps (JAL, JALR)
        if m == "jal":
            if len(ops) != 2:
                raise AssemblerSyntaxError(ln, "'jal' expects: jal rd, label")
            offset = self._resolve_target_offset(ops[1], ins.pc, ln, symbols, constants)
            return encode_j(OPCODE_JAL, self._reg(ops[0], ln), offset, ln)

        if m == "jalr":
            if len(ops) == 2:
                off_tok, base_tok = parse_mem_operand(ops[1], ln)
            elif len(ops) == 3:
                base_tok, off_tok = ops[1], ops[2]
            else:
                raise AssemblerSyntaxError(ln, "'jalr' expects: jalr rd, offset(rs1) or jalr rd, rs1, imm")
            imm = parse_immediate(off_tok, ln, constants)
            return encode_i(
                OPCODE_JALR,
                self._reg(ops[0], ln),
                0,
                self._reg(base_tok, ln),
                imm,
                ln,
            )

        # 7. U-type (LUI, AUIPC)
        if m in ("lui", "auipc"):
            if len(ops) != 2:
                raise AssemblerSyntaxError(ln, f"'{m}' expects: {m} rd, imm20")
            imm20 = parse_immediate(ops[1], ln, constants)
            opcode = OPCODE_LUI if m == "lui" else OPCODE_AUIPC
            return encode_u(opcode, self._reg(ops[0], ln), imm20, ln)

        # 8. System & Fence
        if m == "ecall":
            if ops:
                raise AssemblerSyntaxError(ln, "'ecall' takes no operands")
            return encode_i(OPCODE_SYSTEM, 0, 0, 0, 0, ln)

        if m == "ebreak":
            if ops:
                raise AssemblerSyntaxError(ln, "'ebreak' takes no operands")
            return encode_i(OPCODE_SYSTEM, 0, 0, 0, 1, ln)

        if m == "fence":
            return encode_i(OPCODE_MISC_MEM, 0, 0, 0, 0x0FF, ln)

        raise AssemblerSyntaxError(ln, f"Unknown instruction mnemonic: '{m}'")
