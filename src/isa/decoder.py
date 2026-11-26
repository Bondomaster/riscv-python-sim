"""Bit-slicing instruction decoder and two's-complement sign-extension for RV32I."""

from dataclasses import dataclass

from src.isa.constants import (
    ABI_NAMES,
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
    SIGN_BIT32,
)


class IllegalInstructionError(Exception):
    """Raised when a 32-bit word does not match any valid RV32I encoding."""


def to_unsigned32(value: int) -> int:
    """Masks an arbitrary Python integer into an unsigned 32-bit integer [0, 2^32 - 1]."""
    return value & MASK32


def to_signed32(value: int) -> int:
    """Interprets the lower 32 bits of `value` as a signed two's-complement integer [-2^31, 2^31 - 1]."""
    u = value & MASK32
    return u - 0x100000000 if (u & SIGN_BIT32) else u


def sign_extend(value: int, bits: int) -> int:
    """Sign-extends a `bits`-wide two's-complement integer into a signed Python int."""
    if bits <= 0 or bits > 32:
        raise ValueError(f"Bit width must be in 1..32, got {bits}")
    sign_bit = 1 << (bits - 1)
    masked = value & ((1 << bits) - 1)
    return (masked ^ sign_bit) - sign_bit


@dataclass(frozen=True, slots=True)
class DecodedInstruction:
    """Structured representation of a decoded 32-bit RV32I machine word."""

    raw: int
    fmt: str          # "R", "I", "S", "B", "U", "J"
    mnemonic: str     # e.g. "add", "lw", "beq", "jal"
    opcode: int
    rd: int = 0
    rs1: int = 0
    rs2: int = 0
    funct3: int = 0
    funct7: int = 0
    imm: int = 0      # Signed Python int (already shifted for B, J, and U types)

    def disassemble(self) -> str:
        """Formats a human-readable RV32I assembly string using ABI register names."""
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
            return f"{self.mnemonic} {rs1_s}, {rs2_s}, {self.imm}"
        if self.fmt == "U":
            return f"{self.mnemonic} {rd_s}, 0x{(self.imm >> 12) & 0xFFFFF:x}"
        if self.fmt == "J":
            return f"jal {rd_s}, {self.imm}"
        return self.mnemonic


_R_MNEMONICS: dict[tuple[int, int], str] = {
    (F3_ADD_SUB, F7_DEFAULT): "add",
    (F3_ADD_SUB, F7_ALT): "sub",
    (F3_SLL, F7_DEFAULT): "sll",
    (F3_SLT, F7_DEFAULT): "slt",
    (F3_SLTU, F7_DEFAULT): "sltu",
    (F3_XOR, F7_DEFAULT): "xor",
    (F3_SRL_SRA, F7_DEFAULT): "srl",
    (F3_SRL_SRA, F7_ALT): "sra",
    (F3_OR, F7_DEFAULT): "or",
    (F3_AND, F7_DEFAULT): "and",
}

_BRANCH_MNEMONICS: dict[int, str] = {
    F3_BEQ: "beq",
    F3_BNE: "bne",
    F3_BLT: "blt",
    F3_BGE: "bge",
    F3_BLTU: "bltu",
    F3_BGEU: "bgeu",
}

_LOAD_MNEMONICS: dict[int, str] = {
    F3_LB: "lb",
    F3_LH: "lh",
    F3_LW: "lw",
    F3_LBU: "lbu",
    F3_LHU: "lhu",
}

_STORE_MNEMONICS: dict[int, str] = {
    F3_SB: "sb",
    F3_SH: "sh",
    F3_SW: "sw",
}


def decode(word: int) -> DecodedInstruction:
    """Slices a 32-bit machine instruction into one of the 6 RV32I formats (R, I, S, B, U, J)."""
    inst = word & MASK32
    opcode = inst & 0x7F
    rd = (inst >> 7) & 0x1F
    funct3 = (inst >> 12) & 0x07
    rs1 = (inst >> 15) & 0x1F
    rs2 = (inst >> 20) & 0x1F
    funct7 = (inst >> 25) & 0x7F

    # 1. R-Type (Register-Register ALU)
    if opcode == OPCODE_OP:
        mnem = _R_MNEMONICS.get((funct3, funct7))
        if mnem is None:
            raise IllegalInstructionError(
                f"Illegal R-type funct3={funct3:#x} funct7={funct7:#x} (0x{inst:08X})"
            )
        return DecodedInstruction(
            raw=inst, fmt="R", mnemonic=mnem, opcode=opcode,
            rd=rd, rs1=rs1, rs2=rs2, funct3=funct3, funct7=funct7,
        )

    # 2. I-Type (ALU Immediate, Load, JALR, SYSTEM, FENCE)
    if opcode == OPCODE_OP_IMM:
        imm_i = sign_extend(inst >> 20, 12)
        if funct3 == F3_SLL:
            if funct7 != F7_DEFAULT:
                raise IllegalInstructionError(f"Illegal SLLI funct7={funct7:#x} (0x{inst:08X})")
            mnem = "slli"
            imm_i = rs2  # shamt[4:0]
        elif funct3 == F3_SRL_SRA:
            if funct7 == F7_DEFAULT:
                mnem = "srli"
            elif funct7 == F7_ALT:
                mnem = "srai"
            else:
                raise IllegalInstructionError(f"Illegal shift funct7={funct7:#x} (0x{inst:08X})")
            imm_i = rs2  # shamt[4:0]
        else:
            op_imm_map = {
                F3_ADD_SUB: "addi",
                F3_SLT: "slti",
                F3_SLTU: "sltiu",
                F3_XOR: "xori",
                F3_OR: "ori",
                F3_AND: "andi",
            }
            mnem = op_imm_map[funct3]
        return DecodedInstruction(
            raw=inst, fmt="I", mnemonic=mnem, opcode=opcode,
            rd=rd, rs1=rs1, funct3=funct3, funct7=funct7, imm=imm_i,
        )

    if opcode == OPCODE_LOAD:
        mnem = _LOAD_MNEMONICS.get(funct3)
        if mnem is None:
            raise IllegalInstructionError(f"Illegal LOAD funct3={funct3:#x} (0x{inst:08X})")
        imm_i = sign_extend(inst >> 20, 12)
        return DecodedInstruction(
            raw=inst, fmt="I", mnemonic=mnem, opcode=opcode,
            rd=rd, rs1=rs1, funct3=funct3, imm=imm_i,
        )

    if opcode == OPCODE_JALR:
        if funct3 != 0:
            raise IllegalInstructionError(f"Illegal JALR funct3={funct3:#x} (0x{inst:08X})")
        imm_i = sign_extend(inst >> 20, 12)
        return DecodedInstruction(
            raw=inst, fmt="I", mnemonic="jalr", opcode=opcode,
            rd=rd, rs1=rs1, funct3=funct3, imm=imm_i,
        )

    if opcode == OPCODE_MISC_MEM:
        return DecodedInstruction(raw=inst, fmt="I", mnemonic="fence", opcode=opcode, funct3=funct3)

    if opcode == OPCODE_SYSTEM:
        imm12 = (inst >> 20) & 0xFFF
        if funct3 == 0 and rd == 0 and rs1 == 0 and imm12 == 0:
            return DecodedInstruction(raw=inst, fmt="I", mnemonic="ecall", opcode=opcode)
        if funct3 == 0 and rd == 0 and rs1 == 0 and imm12 == 1:
            return DecodedInstruction(raw=inst, fmt="I", mnemonic="ebreak", opcode=opcode, imm=1)
        raise IllegalInstructionError(f"Unsupported SYSTEM instruction: 0x{inst:08X}")

    # 3. S-Type (Stores: imm[11:5]=inst[31:25], imm[4:0]=inst[11:7])
    if opcode == OPCODE_STORE:
        mnem = _STORE_MNEMONICS.get(funct3)
        if mnem is None:
            raise IllegalInstructionError(f"Illegal STORE funct3={funct3:#x} (0x{inst:08X})")
        raw_s = (((inst >> 25) & 0x7F) << 5) | ((inst >> 7) & 0x1F)
        imm_s = sign_extend(raw_s, 12)
        return DecodedInstruction(
            raw=inst, fmt="S", mnemonic=mnem, opcode=opcode,
            rs1=rs1, rs2=rs2, funct3=funct3, imm=imm_s,
        )

    # 4. B-Type (Conditional Branches: imm[12|10:5|4:1|11], LSB always 0)
    if opcode == OPCODE_BRANCH:
        mnem = _BRANCH_MNEMONICS.get(funct3)
        if mnem is None:
            raise IllegalInstructionError(f"Illegal BRANCH funct3={funct3:#x} (0x{inst:08X})")
        raw_b = (
            (((inst >> 31) & 0x1) << 12)
            | (((inst >> 7) & 0x1) << 11)
            | (((inst >> 25) & 0x3F) << 5)
            | (((inst >> 8) & 0xF) << 1)
        )
        imm_b = sign_extend(raw_b, 13)
        return DecodedInstruction(
            raw=inst, fmt="B", mnemonic=mnem, opcode=opcode,
            rs1=rs1, rs2=rs2, funct3=funct3, imm=imm_b,
        )

    # 5. U-Type (LUI, AUIPC: upper 20 bits placed at [31:12])
    if opcode in (OPCODE_LUI, OPCODE_AUIPC):
        mnem = "lui" if opcode == OPCODE_LUI else "auipc"
        imm_u = to_signed32(inst & 0xFFFFF000)
        return DecodedInstruction(
            raw=inst, fmt="U", mnemonic=mnem, opcode=opcode, rd=rd, imm=imm_u,
        )

    # 6. J-Type (JAL: imm[20|10:1|11|19:12], LSB always 0)
    if opcode == OPCODE_JAL:
        raw_j = (
            (((inst >> 31) & 0x1) << 20)
            | (((inst >> 12) & 0xFF) << 12)
            | (((inst >> 20) & 0x1) << 11)
            | (((inst >> 21) & 0x3FF) << 1)
        )
        imm_j = sign_extend(raw_j, 21)
        return DecodedInstruction(
            raw=inst, fmt="J", mnemonic="jal", opcode=opcode, rd=rd, imm=imm_j,
        )

    raise IllegalInstructionError(f"Unknown RV32I opcode 0b{opcode:07b} in word 0x{inst:08X}")
