"""RV32I 32x32-bit Architectural Register File (x0 hardwired to zero)."""

from dataclasses import dataclass, field

from src.isa.constants import ABI_NAMES, MASK32
from src.isa.decoder import to_signed32


@dataclass
class RegisterFile:
    """Models the 32 general-purpose 32-bit registers (x0..x31) of an RV32I hart."""

    _regs: list[int] = field(default_factory=lambda: [0] * 32)
    last_written: int | None = None

    def reset(self, sp_init: int = 0x00010000) -> None:
        """Clears all registers to 0 and initializes sp (x2) to the top of RAM."""
        for i in range(32):
            self._regs[i] = 0
        self._regs[2] = sp_init & MASK32
        self.last_written = None

    def clear_modified_flag(self) -> None:
        """Clears the per-cycle write highlight tracker before executing a new step."""
        self.last_written = None

    def read(self, index: int) -> int:
        """Reads unsigned 32-bit value from `x[index]`. `x0` always returns 0."""
        if not 0 <= index < 32:
            raise IndexError(f"Register index out of range 0..31: {index}")
        if index == 0:
            return 0
        return self._regs[index] & MASK32

    def read_signed(self, index: int) -> int:
        """Reads two's-complement signed 32-bit value [-2^31, 2^31 - 1] from `x[index]`."""
        return to_signed32(self.read(index))

    def write(self, index: int, value: int) -> None:
        """Writes lower 32 bits of `value` into `x[index]`. Writes to `x0` are discarded."""
        if not 0 <= index < 32:
            raise IndexError(f"Register index out of range 0..31: {index}")
        if index == 0:
            return
        masked = value & MASK32
        self._regs[index] = masked
        self.last_written = index

    def snapshot(self) -> dict[str, int]:
        """Returns a dictionary keyed by ABI name (`zero`, `ra`, `sp`, ...) with unsigned values."""
        return {ABI_NAMES[i]: self.read(i) for i in range(32)}

    def raw_values(self) -> list[int]:
        """Returns a copy of all 32 unsigned register values."""
        return [self.read(i) for i in range(32)]
