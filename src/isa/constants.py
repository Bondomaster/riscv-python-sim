"""RV32I Base Integer Instruction Set Architecture constants and ABI register tables."""

from typing import Final

MASK32: Final[int] = 0xFFFFFFFF
SIGN_BIT32: Final[int] = 0x80000000

# 7-bit Major Opcodes (inst[6:0])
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

# ALU Operations (internal control signals between Decoder/CPU and ALU)
ALU_ADD: Final[str] = "ADD"
ALU_SUB: Final[str] = "SUB"
ALU_SLL: Final[str] = "SLL"
ALU_SLT: Final[str] = "SLT"
ALU_SLTU: Final[str] = "SLTU"
ALU_XOR: Final[str] = "XOR"
ALU_SRL: Final[str] = "SRL"
ALU_SRA: Final[str] = "SRA"
ALU_OR: Final[str] = "OR"
ALU_AND: Final[str] = "AND"

# funct3 codes for BRANCH (1100011)
F3_BEQ: Final[int] = 0b000
F3_BNE: Final[int] = 0b001
F3_BLT: Final[int] = 0b100
F3_BGE: Final[int] = 0b101
F3_BLTU: Final[int] = 0b110
F3_BGEU: Final[int] = 0b111

# funct3 codes for LOAD (0000011) and STORE (0100011)
F3_LB: Final[int] = 0b000
F3_LH: Final[int] = 0b001
F3_LW: Final[int] = 0b010
F3_LBU: Final[int] = 0b100
F3_LHU: Final[int] = 0b101

F3_SB: Final[int] = 0b000
F3_SH: Final[int] = 0b001
F3_SW: Final[int] = 0b010

# funct3 & funct7 codes for OP-IMM (0010011) and OP (0110011)
F3_ADD_SUB: Final[int] = 0b000
F3_SLL: Final[int] = 0b001
F3_SLT: Final[int] = 0b010
F3_SLTU: Final[int] = 0b011
F3_XOR: Final[int] = 0b100
F3_SRL_SRA: Final[int] = 0b101
F3_OR: Final[int] = 0b110
F3_AND: Final[int] = 0b111

F7_DEFAULT: Final[int] = 0b0000000
F7_ALT: Final[int] = 0b0100000  # SUB and SRA / SRAI

# Memory-Mapped I/O Addresses (supports both 0x10000000 MCU GPIO range and 0xFFFF0000 UART alias)
MMIO_UART_TX: Final[int] = 0x10000000
MMIO_GPIO_LEDS: Final[int] = 0x10000004
MMIO_DIP_SWITCHES: Final[int] = 0x10000008
MMIO_UART_TX_ALT: Final[int] = 0xFFFF0000
MMIO_GPIO_LEDS_ALT: Final[int] = 0xFFFF0004
MMIO_DIP_SWITCHES_ALT: Final[int] = 0xFFFF0008

# Canonical ABI Register Names (x0 .. x31)
ABI_NAMES: Final[tuple[str, ...]] = (
    "zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2",
    "s0", "s1", "a0", "a1", "a2", "a3", "a4", "a5",
    "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7",
    "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6",
)

ABI_ROLES: Final[tuple[str, ...]] = (
    "Hardwired zero",
    "Return address",
    "Stack pointer",
    "Global pointer",
    "Thread pointer",
    "Temporary 0",
    "Temporary 1",
    "Temporary 2",
    "Saved 0 / Frame ptr",
    "Saved 1",
    "Arg 0 / Return val 0",
    "Arg 1 / Return val 1",
    "Arg 2",
    "Arg 3",
    "Arg 4",
    "Arg 5",
    "Arg 6",
    "Arg 7 / Syscall ID",
    "Saved 2",
    "Saved 3",
    "Saved 4",
    "Saved 5",
    "Saved 6",
    "Saved 7",
    "Saved 8",
    "Saved 9",
    "Saved 10",
    "Saved 11",
    "Temporary 3",
    "Temporary 4",
    "Temporary 5",
    "Temporary 6",
)

REGISTER_MAP: Final[dict[str, int]] = {
    **{f"x{i}": i for i in range(32)},
    **{abi: i for i, abi in enumerate(ABI_NAMES)},
    "fp": 8,  # fp is an alias for s0 (x8)
}


def parse_register(token: str) -> int:
    """Resolves a register name (x0..x31, zero, sp, fp, a0..) to index 0..31."""
    key = token.strip().lower()
    if key not in REGISTER_MAP:
        raise ValueError(f"Unknown RISC-V register: '{token}'")
    return REGISTER_MAP[key]
