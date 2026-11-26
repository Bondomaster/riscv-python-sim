"""Little-Endian Byte-Addressable RAM + Memory-Mapped I/O (UART Console & 8-Bit LED GPIO)."""

import struct
from collections.abc import Callable

from src.isa.constants import (
    MASK32,
    MMIO_DIP_SWITCHES,
    MMIO_DIP_SWITCHES_ALT,
    MMIO_GPIO_LEDS,
    MMIO_GPIO_LEDS_ALT,
    MMIO_UART_TX,
    MMIO_UART_TX_ALT,
)
from src.isa.decoder import sign_extend


class MemoryAccessError(Exception):
    """Base exception for invalid or out-of-bounds memory operations."""


class MisalignedAccessError(MemoryAccessError):
    """Raised when a halfword or word access violates natural alignment."""


class OutOfBoundsAccessError(MemoryAccessError):
    """Raised when an address falls outside physical RAM and mapped MMIO regions."""


UART_ADDRESSES = frozenset({MMIO_UART_TX, MMIO_UART_TX_ALT})
LED_ADDRESSES = frozenset({MMIO_GPIO_LEDS, MMIO_GPIO_LEDS_ALT})
DIP_ADDRESSES = frozenset({MMIO_DIP_SWITCHES, MMIO_DIP_SWITCHES_ALT})


class Memory:
    """64 KiB Little-Endian RAM (`bytearray`) with STM32/ESP32-style Memory-Mapped I/O."""

    def __init__(
        self,
        size: int = 65536,
        on_uart_tx: Callable[[str], None] | None = None,
        on_leds_change: Callable[[int], None] | None = None,
    ) -> None:
        if size <= 0 or (size % 4) != 0:
            raise ValueError("Memory size must be a positive multiple of 4 bytes")
        self.size: int = size
        self._ram: bytearray = bytearray(size)
        self.uart_buffer: list[str] = []
        self.led_register: int = 0
        self.dip_register: int = 0b00000101
        self.on_uart_tx = on_uart_tx
        self.on_leds_change = on_leds_change

    def reset(self) -> None:
        """Zeros all RAM cells, clears UART output history, and turns off all 8 LEDs."""
        self._ram[:] = b"\x00" * self.size
        self.uart_buffer.clear()
        self.led_register = 0
        if self.on_leds_change is not None:
            self.on_leds_change(0)

    def uart_output(self) -> str:
        """Returns accumulated ASCII output written to the Memory-Mapped UART TX register."""
        return "".join(self.uart_buffer)

    def load_program(self, words: list[int], base_addr: int = 0) -> None:
        """Writes 32-bit machine words sequentially into Little-Endian RAM starting at `base_addr`."""
        for idx, word in enumerate(words):
            addr = base_addr + idx * 4
            self.write_word(addr, word)

    def load_bytes(self, data: bytes | bytearray, base_addr: int = 0) -> None:
        """Copies raw bytes into RAM starting at `base_addr`."""
        end = base_addr + len(data)
        if base_addr < 0 or end > self.size:
            raise OutOfBoundsAccessError(
                f"Program of {len(data)} bytes at 0x{base_addr:08X} exceeds {self.size}-byte RAM"
            )
        self._ram[base_addr:end] = data

    # --- Internal validation & MMIO routing ----------------------------------

    def _check_alignment(self, addr: int, width: int) -> int:
        uaddr = addr & MASK32
        if (uaddr % width) != 0:
            raise MisalignedAccessError(
                f"Misaligned {width}-byte memory access at address 0x{uaddr:08X}"
            )
        return uaddr

    def _check_ram_bounds(self, uaddr: int, width: int) -> None:
        if uaddr < 0 or (uaddr + width) > self.size:
            raise OutOfBoundsAccessError(
                f"Memory access out of bounds: 0x{uaddr:08X} (width={width}, RAM=0..0x{self.size - 1:08X})"
            )

    def _emit_uart_byte(self, byte_val: int) -> None:
        ch = chr(byte_val & 0xFF)
        self.uart_buffer.append(ch)
        if self.on_uart_tx is not None:
            self.on_uart_tx(ch)

    def _write_leds(self, val: int) -> None:
        self.led_register = val & 0xFF
        if self.on_leds_change is not None:
            self.on_leds_change(self.led_register)

    # --- Byte (8-bit) --------------------------------------------------------

    def read_byte(self, addr: int, signed: bool = True) -> int:
        """Reads 1 byte (`LB` when signed=True, `LBU` when signed=False) and returns 32-bit pattern."""
        uaddr = addr & MASK32
        if uaddr in UART_ADDRESSES:
            return 0
        if uaddr in LED_ADDRESSES:
            val = self.led_register & 0xFF
            return (sign_extend(val, 8) & MASK32) if signed else val
        if uaddr in DIP_ADDRESSES:
            val = self.dip_register & 0xFF
            return (sign_extend(val, 8) & MASK32) if signed else val
        self._check_ram_bounds(uaddr, 1)
        (raw,) = struct.unpack_from("<B", self._ram, uaddr)
        return (sign_extend(raw, 8) & MASK32) if signed else raw

    def write_byte(self, addr: int, value: int) -> None:
        """Writes lowest 8 bits (`SB`) into Little-Endian RAM or MMIO UART/LED peripheral."""
        uaddr = addr & MASK32
        bval = value & 0xFF
        if uaddr in UART_ADDRESSES:
            self._emit_uart_byte(bval)
            return
        if uaddr in LED_ADDRESSES:
            self._write_leds(bval)
            return
        self._check_ram_bounds(uaddr, 1)
        struct.pack_into("<B", self._ram, uaddr, bval)

    # --- Halfword (16-bit Little-Endian) -------------------------------------

    def read_halfword(self, addr: int, signed: bool = True) -> int:
        """Reads aligned 16-bit Little-Endian halfword (`LH` / `LHU`)."""
        uaddr = self._check_alignment(addr, 2)
        if uaddr in LED_ADDRESSES:
            val = self.led_register & 0xFFFF
            return (sign_extend(val, 16) & MASK32) if signed else val
        self._check_ram_bounds(uaddr, 2)
        (raw,) = struct.unpack_from("<H", self._ram, uaddr)
        return (sign_extend(raw, 16) & MASK32) if signed else raw

    def write_halfword(self, addr: int, value: int) -> None:
        """Writes aligned 16-bit Little-Endian halfword (`SH`)."""
        uaddr = self._check_alignment(addr, 2)
        hval = value & 0xFFFF
        if uaddr in UART_ADDRESSES:
            self._emit_uart_byte(hval & 0xFF)
            return
        if uaddr in LED_ADDRESSES:
            self._write_leds(hval)
            return
        self._check_ram_bounds(uaddr, 2)
        struct.pack_into("<H", self._ram, uaddr, hval)

    # --- Word (32-bit Little-Endian) -----------------------------------------

    def read_word(self, addr: int) -> int:
        """Reads aligned 32-bit Little-Endian word (`LW` and instruction Fetch)."""
        uaddr = self._check_alignment(addr, 4)
        if uaddr in UART_ADDRESSES:
            return 0
        if uaddr in LED_ADDRESSES:
            return self.led_register & 0xFF
        if uaddr in DIP_ADDRESSES:
            return self.dip_register & 0xFF
        self._check_ram_bounds(uaddr, 4)
        (raw,) = struct.unpack_from("<I", self._ram, uaddr)
        return raw & MASK32

    def write_word(self, addr: int, value: int) -> None:
        """Writes aligned 32-bit Little-Endian word (`SW`)."""
        uaddr = self._check_alignment(addr, 4)
        wval = value & MASK32
        if uaddr in UART_ADDRESSES:
            self._emit_uart_byte(wval & 0xFF)
            return
        if uaddr in LED_ADDRESSES:
            self._write_leds(wval)
            return
        self._check_ram_bounds(uaddr, 4)
        struct.pack_into("<I", self._ram, uaddr, wval)

    def dump_words(self, start_addr: int = 0, word_count: int = 64) -> list[tuple[int, int, bytes]]:
        """Returns `(address, word_uint32, raw_4_bytes)` tuples for the GUI RAM inspector."""
        base = start_addr & ~0x3
        rows: list[tuple[int, int, bytes]] = []
        for i in range(word_count):
            addr = base + i * 4
            if addr + 4 > self.size:
                break
            word = self.read_word(addr)
            chunk = bytes(self._ram[addr : addr + 4])
            rows.append((addr, word, chunk))
        return rows
