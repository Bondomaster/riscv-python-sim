"""Single-cycle RV32I CPU Golden Reference Model (Fetch - Decode - Execute + Perf Counters)."""

from dataclasses import dataclass

from src.core.alu import execute_alu
from src.core.memory import Memory, MisalignedAccessError
from src.core.regfile import RegisterFile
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
)
from src.isa.decoder import DecodedInstruction, decode, to_signed32, to_unsigned32


@dataclass
class PerformanceCounters:
    """Tracks cycle counts and dynamic instruction mix percentages."""

    cycles: int = 0
    alu_instructions: int = 0
    mem_instructions: int = 0
    branch_jump_instructions: int = 0
    branches_taken: int = 0
    system_instructions: int = 0

    def reset(self) -> None:
        self.cycles = 0
        self.alu_instructions = 0
        self.mem_instructions = 0
        self.branch_jump_instructions = 0
        self.branches_taken = 0
        self.system_instructions = 0

    def summary(self) -> dict[str, float | int]:
        total = max(1, self.cycles)
        return {
            "cycles": self.cycles,
            "alu_count": self.alu_instructions,
            "alu_pct": round(self.alu_instructions * 100.0 / total, 1),
            "mem_count": self.mem_instructions,
            "mem_pct": round(self.mem_instructions * 100.0 / total, 1),
            "branch_count": self.branch_jump_instructions,
            "branch_pct": round(self.branch_jump_instructions * 100.0 / total, 1),
            "branches_taken": self.branches_taken,
            "system_count": self.system_instructions,
        }


@dataclass(frozen=True, slots=True)
class StepResult:
    """Diagnostic record emitted after executing one CPU cycle."""

    pc_before: int
    pc_after: int
    decoded: DecodedInstruction
    halted: bool
    modified_reg: int | None


_ALU_F3_MAP: dict[int, str] = {
    F3_ADD_SUB: ALU_ADD,
    F3_SLL: ALU_SLL,
    F3_SLT: ALU_SLT,
    F3_SLTU: ALU_SLTU,
    F3_XOR: ALU_XOR,
    F3_SRL_SRA: ALU_SRL,
    F3_OR: ALU_OR,
    F3_AND: ALU_AND,
}


class CPU:
    """RV32I Golden Reference CPU executing Fetch -> Decode -> Execute -> Writeback."""

    def __init__(self, memory: Memory | None = None, regfile: RegisterFile | None = None) -> None:
        self.memory: Memory = memory if memory is not None else Memory()
        self.regs: RegisterFile = regfile if regfile is not None else RegisterFile()
        self.pc: int = 0
        self.program_end: int = 0
        self.halted: bool = False
        self.halt_reason: str = ""
        self.breakpoints: set[int] = set()
        self.perf: PerformanceCounters = PerformanceCounters()
        self.regs.reset(sp_init=self.memory.size)

    def reset(self, start_pc: int = 0, clear_memory: bool = False) -> None:
        """Resets PC, registers (with sp at top of RAM), halt state, and performance counters."""
        if clear_memory:
            self.memory.reset()
        self.regs.reset(sp_init=self.memory.size)
        self.pc = start_pc & MASK32
        self.halted = False
        self.halt_reason = ""
        self.perf.reset()

    def load_program(self, words: list[int], base_addr: int = 0) -> None:
        """Loads assembled 32-bit machine words into RAM and sets `program_end` boundary."""
        self.memory.reset()
        self.memory.load_program(words, base_addr=base_addr)
        self.program_end = base_addr + len(words) * 4
        self.reset(start_pc=base_addr, clear_memory=False)

    def step(self) -> StepResult | None:
        """Executes exactly one RV32I instruction at `self.pc`."""
        if self.halted:
            return None

        if self.program_end > 0 and self.pc >= self.program_end:
            self.halted = True
            self.halt_reason = "Reached end of loaded program"
            return None

        pc_curr = self.pc
        raw_word = self.memory.read_word(pc_curr)
        if raw_word == 0:
            self.halted = True
            self.halt_reason = f"Encountered zero word (0x00000000) at PC=0x{pc_curr:08X}"
            return None

        inst = decode(raw_word)
        self.regs.clear_modified_flag()
        next_pc = (pc_curr + 4) & MASK32

        op = inst.opcode

        # 1. LUI / AUIPC
        if op == OPCODE_LUI:
            self.regs.write(inst.rd, inst.imm)
            self.perf.alu_instructions += 1

        elif op == OPCODE_AUIPC:
            self.regs.write(inst.rd, (pc_curr + inst.imm) & MASK32)
            self.perf.alu_instructions += 1

        # 2. Unconditional Jumps (JAL, JALR)
        elif op == OPCODE_JAL:
            target = (pc_curr + inst.imm) & MASK32
            if (target % 4) != 0:
                raise MisalignedAccessError(f"JAL target misaligned: 0x{target:08X}")
            self.regs.write(inst.rd, next_pc)
            next_pc = target
            self.perf.branch_jump_instructions += 1
            self.perf.branches_taken += 1

        elif op == OPCODE_JALR:
            # Read rs1 BEFORE writing rd so `jalr ra, 0(ra)` uses original rs1!
            base = self.regs.read(inst.rs1)
            target = ((base + inst.imm) & ~1) & MASK32
            if (target % 4) != 0:
                raise MisalignedAccessError(f"JALR target misaligned: 0x{target:08X}")
            self.regs.write(inst.rd, next_pc)
            next_pc = target
            self.perf.branch_jump_instructions += 1
            self.perf.branches_taken += 1

        # 3. Conditional Branches
        elif op == OPCODE_BRANCH:
            u1 = self.regs.read(inst.rs1)
            u2 = self.regs.read(inst.rs2)
            s1 = to_signed32(u1)
            s2 = to_signed32(u2)

            take = False
            if inst.funct3 == F3_BEQ:
                take = u1 == u2
            elif inst.funct3 == F3_BNE:
                take = u1 != u2
            elif inst.funct3 == F3_BLT:
                take = s1 < s2
            elif inst.funct3 == F3_BGE:
                take = s1 >= s2
            elif inst.funct3 == F3_BLTU:
                take = u1 < u2
            elif inst.funct3 == F3_BGEU:
                take = u1 >= u2

            self.perf.branch_jump_instructions += 1
            if take:
                target = (pc_curr + inst.imm) & MASK32
                if (target % 4) != 0:
                    raise MisalignedAccessError(f"Branch target misaligned: 0x{target:08X}")
                next_pc = target
                self.perf.branches_taken += 1

        # 4. Loads
        elif op == OPCODE_LOAD:
            eff_addr = (self.regs.read(inst.rs1) + inst.imm) & MASK32
            if inst.funct3 == F3_LB:
                val = self.memory.read_byte(eff_addr, signed=True)
            elif inst.funct3 == F3_LBU:
                val = self.memory.read_byte(eff_addr, signed=False)
            elif inst.funct3 == F3_LH:
                val = self.memory.read_halfword(eff_addr, signed=True)
            elif inst.funct3 == F3_LHU:
                val = self.memory.read_halfword(eff_addr, signed=False)
            elif inst.funct3 == F3_LW:
                val = self.memory.read_word(eff_addr)
            else:
                raise AssertionError(f"Unhandled LOAD funct3: {inst.funct3}")
            self.regs.write(inst.rd, val)
            self.perf.mem_instructions += 1

        # 5. Stores
        elif op == OPCODE_STORE:
            eff_addr = (self.regs.read(inst.rs1) + inst.imm) & MASK32
            src_val = self.regs.read(inst.rs2)
            if inst.funct3 == F3_SB:
                self.memory.write_byte(eff_addr, src_val)
            elif inst.funct3 == F3_SH:
                self.memory.write_halfword(eff_addr, src_val)
            elif inst.funct3 == F3_SW:
                self.memory.write_word(eff_addr, src_val)
            else:
                raise AssertionError(f"Unhandled STORE funct3: {inst.funct3}")
            self.perf.mem_instructions += 1

        # 6. Register-Immediate ALU
        elif op == OPCODE_OP_IMM:
            a = self.regs.read(inst.rs1)
            b = to_unsigned32(inst.imm)
            alu_op = _ALU_F3_MAP[inst.funct3]
            if inst.funct3 == F3_SRL_SRA and inst.funct7 == F7_ALT:
                alu_op = ALU_SRA
            res = execute_alu(alu_op, a, b)
            self.regs.write(inst.rd, res)
            self.perf.alu_instructions += 1

        # 7. Register-Register ALU
        elif op == OPCODE_OP:
            a = self.regs.read(inst.rs1)
            b = self.regs.read(inst.rs2)
            alu_op = _ALU_F3_MAP[inst.funct3]
            if inst.funct3 == F3_ADD_SUB and inst.funct7 == F7_ALT:
                alu_op = ALU_SUB
            elif inst.funct3 == F3_SRL_SRA and inst.funct7 == F7_ALT:
                alu_op = ALU_SRA
            res = execute_alu(alu_op, a, b)
            self.regs.write(inst.rd, res)
            self.perf.alu_instructions += 1

        # 8. FENCE & SYSTEM (ECALL / EBREAK)
        elif op == OPCODE_MISC_MEM:
            self.perf.system_instructions += 1

        elif op == OPCODE_SYSTEM:
            self.perf.system_instructions += 1
            if inst.mnemonic == "ebreak":
                self.halted = True
                self.halt_reason = f"EBREAK hit at PC=0x{pc_curr:08X}"
            elif inst.mnemonic == "ecall":
                self._handle_ecall(pc_curr)

        self.pc = next_pc
        self.perf.cycles += 1

        return StepResult(
            pc_before=pc_curr,
            pc_after=self.pc,
            decoded=inst,
            halted=self.halted,
            modified_reg=self.regs.last_written,
        )

    def _handle_ecall(self, pc_curr: int) -> None:
        """Supports RARS/Venus educational syscalls in a7 (x17) or halts cleanly."""
        syscall_id = self.regs.read(17)  # a7
        a0 = self.regs.read(10)          # a0
        if syscall_id == 1:
            # print_int(a0)
            for ch in str(to_signed32(a0)):
                self.memory.write_byte(0x10000000, ord(ch))
        elif syscall_id == 11:
            # print_char(a0)
            self.memory.write_byte(0x10000000, a0 & 0xFF)
        elif syscall_id == 4:
            # print_string(null-terminated address in a0)
            addr = a0
            for _ in range(4096):
                b = self.memory.read_byte(addr, signed=False)
                if b == 0:
                    break
                self.memory.write_byte(0x10000000, b)
                addr += 1
        else:
            # syscall 10 (exit) or default ECALL -> halt simulation cleanly
            self.halted = True
            self.halt_reason = f"ECALL exit (a7={syscall_id}) at PC=0x{pc_curr:08X}"

    def run(self, max_cycles: int = 100_000, stop_on_breakpoint: bool = True) -> int:
        """Runs continuously until halted, breakpoint hit, or `max_cycles` exhausted."""
        executed = 0
        while not self.halted and executed < max_cycles:
            if stop_on_breakpoint and executed > 0 and self.pc in self.breakpoints:
                self.halt_reason = f"Breakpoint at PC=0x{self.pc:08X}"
                break
            res = self.step()
            if res is None:
                break
            executed += 1
        if executed >= max_cycles and not self.halted:
            self.halt_reason = f"Cycle limit ({max_cycles}) reached"
        return executed
