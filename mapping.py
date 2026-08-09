"""Address decode for the ET-8086LCD trainer kit.

Single source of truth for both the memory map and the I/O map. Everything here
comes from Chapter 5 of the lab manual:

  * 5.1 Port Address (manual p.38) -- the peripheral table reproduced in PORTS
  * 5.3 Memory Mapping (manual p.48-49) -- the chip table and the IMPORTANT NOTE
    that the monitor uses 00000-00FFF for its temporary storage

Memory map, exactly as the manual's table gives it:

  00000-0FFFF   62256 scratch pad RAM, 64K. Contents are lost on power down.
                00000-00FFF inside it is the monitor's temporary storage -- the
                manual advises the user not to write programs there, and we
                enforce that: user writes are refused.
  10000-2FFFF   62256 battery backed up RAM, 64K+64K. This is user program
                space; the manual's examples load at 1000:1000.
  E0000-FFFFF   27512 EPROM pair, 128K. Monitor + assembler/disassembler. ROM,
                so writes are refused.

Everything else (30000-DFFFF) is not populated on the board. Reads there float
high and return FF -- that is what an unloaded bus does, and a runaway program
should see junk rather than a Python traceback. Writes there are refused,
because a write to nothing is always a bug worth reporting.

This module has no UI dependencies and no CPU dependencies; cpu.py imports it,
not the other way round.
"""

from __future__ import annotations

from typing import Callable, Dict, NamedTuple, Optional

__all__ = [
    "MemoryAccessError",
    "IOAccessError",
    "Region",
    "PortSpec",
    "ADDRESS_BITS",
    "MEM_SIZE",
    "SCRATCH_RAM",
    "MONITOR_RESERVED",
    "USER_RAM",
    "ROM",
    "REGIONS",
    "PORTS",
    "physical",
    "region_of",
    "is_writable",
    "AddressSpace",
    "default_space",
    "read_byte",
    "write_byte",
    "read_word",
    "write_word",
    "read_port",
    "write_port",
]


class MemoryAccessError(Exception):
    """A memory access the board cannot perform (ROM, monitor area, unmapped)."""


class IOAccessError(Exception):
    """An access to a port address that no peripheral on the board decodes."""


ADDRESS_BITS = 20
MEM_SIZE = 1 << ADDRESS_BITS  # 8086 physical address space: 00000-FFFFF


class Region(NamedTuple):
    """One decoded block of the physical address space. Both ends inclusive."""

    name: str
    start: int
    end: int
    writable: bool
    description: str

    def contains(self, addr: int) -> bool:
        return self.start <= addr <= self.end

    @property
    def size(self) -> int:
        return self.end - self.start + 1


# --- 5.3 Memory Mapping (manual p.49 table) -------------------------------

MONITOR_RESERVED = Region(
    "monitor",
    0x00000,
    0x00FFF,
    False,
    "monitor temporary storage (4K) -- manual p.49: do not write programs here",
)
SCRATCH_RAM = Region(
    "scratch",
    0x00000,
    0x0FFFF,
    True,
    "62256 scratch pad RAM (64K), volatile",
)
USER_RAM = Region(
    "user",
    0x10000,
    0x2FFFF,
    True,
    "62256 battery backed up RAM (128K) -- user program space",
)
ROM = Region(
    "rom",
    0xE0000,
    0xFFFFF,
    False,
    "27512 EPROM pair (128K) -- monitor firmware",
)

# Order matters: the monitor block sits inside the scratch block and has to be
# decoded first, so region_of() reports the more specific one.
REGIONS = (MONITOR_RESERVED, SCRATCH_RAM, USER_RAM, ROM)


# --- 5.1 Port Address (manual p.38 table) ---------------------------------


class PortSpec(NamedTuple):
    """One I/O address the board decodes."""

    address: int
    chip: str
    register: str
    half: str  # "high" = D8-D15 (H_Byte), "low" = D0-D7 (L_Byte)

    @property
    def name(self) -> str:
        return f"{self.chip}.{self.register}"


def _ports(*specs: PortSpec) -> Dict[int, PortSpec]:
    table: Dict[int, PortSpec] = {}
    for spec in specs:
        if spec.address in table:  # pragma: no cover - guards the table itself
            raise ValueError(f"duplicate port {spec.address:04X}")
        table[spec.address] = spec
    return table


PORTS: Dict[int, PortSpec] = _ports(
    # 8255 Upper -- connected to upper data bus D8-D15 (H_Byte)
    PortSpec(0x8801, "8255U", "A", "high"),
    PortSpec(0x8803, "8255U", "B", "high"),
    PortSpec(0x8805, "8255U", "C", "high"),
    PortSpec(0x8807, "8255U", "CONTROL", "high"),
    # 8255 Lower -- connected to lower data bus D0-D7 (L_Byte)
    PortSpec(0x8000, "8255L", "A", "low"),
    PortSpec(0x8002, "8255L", "B", "low"),
    PortSpec(0x8004, "8255L", "C", "low"),
    PortSpec(0x8006, "8255L", "CONTROL", "low"),
    # 58167 real time clock -- upper data bus
    PortSpec(0xA005, "58167", "SECOND", "high"),
    PortSpec(0xA007, "58167", "MINUTE", "high"),
    PortSpec(0xA009, "58167", "HOURS", "high"),
    PortSpec(0xA00B, "58167", "WEEKDAY", "high"),
    PortSpec(0xA00D, "58167", "DATE", "high"),
    PortSpec(0xA00F, "58167", "MONTH", "high"),
    PortSpec(0xA021, "58167", "INT_STATUS", "high"),
    PortSpec(0xA023, "58167", "INT_CONTROL", "high"),
    # 8253 programmable timer / counter -- upper data bus
    PortSpec(0x8C01, "8253", "TIMER0", "high"),
    PortSpec(0x8C03, "8253", "TIMER1", "high"),
    PortSpec(0x8C05, "8253", "TIMER2", "high"),
    PortSpec(0x8C07, "8253", "CONTROL", "high"),
    # 8251 USART -- lower data bus
    PortSpec(0x9000, "8251", "DATA", "low"),
    PortSpec(0x9002, "8251", "CONTROL", "low"),
    # 8259 interrupt controller -- lower data bus
    PortSpec(0x9400, "8259", "ICW", "low"),
    PortSpec(0x9402, "8259", "OCW", "low"),
)


# --- helpers --------------------------------------------------------------


def physical(segment: int, offset: int) -> int:
    """segment:offset -> 20-bit physical address, wrapping like the 8086 does."""
    return ((segment << 4) + offset) & (MEM_SIZE - 1)


def region_of(addr: int) -> Optional[Region]:
    """The region decoding `addr`, or None if nothing on the board answers."""
    _check_addr(addr)
    for region in REGIONS:
        if region.contains(addr):
            return region
    return None


def is_writable(addr: int) -> bool:
    """True when a user program may store to `addr`."""
    region = region_of(addr)
    return region is not None and region.writable


def _check_addr(addr: int) -> None:
    if not isinstance(addr, int) or isinstance(addr, bool):
        raise TypeError(f"address must be an int, got {type(addr).__name__}")
    if not 0 <= addr < MEM_SIZE:
        raise MemoryAccessError(
            f"address {addr:X}H is outside the 8086 address space "
            f"(00000-{MEM_SIZE - 1:05X})"
        )


def _check_value(value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"value must be an int, got {type(value).__name__}")
    if not 0 <= value <= 0xFF:
        raise ValueError(f"byte value {value} is out of range (00-FF)")


def _check_port(addr: int) -> PortSpec:
    if not isinstance(addr, int) or isinstance(addr, bool):
        raise TypeError(f"port must be an int, got {type(addr).__name__}")
    if not 0 <= addr <= 0xFFFF:
        raise IOAccessError(
            f"port {addr:X}H is outside the 16-bit I/O space (0000-FFFF)"
        )
    spec = PORTS.get(addr)
    if spec is None:
        raise IOAccessError(
            f"no peripheral at port {addr:04X}H -- this kit decodes only "
            f"{_port_summary()}"
        )
    return spec


def _port_summary() -> str:
    chips: Dict[str, list] = {}
    for spec in PORTS.values():
        chips.setdefault(spec.chip, []).append(spec.address)
    return ", ".join(
        f"{chip} {'/'.join(f'{a:04X}' for a in sorted(addrs))}"
        for chip, addrs in chips.items()
    )


# --- the address space ----------------------------------------------------


class AddressSpace:
    """The kit's memory and I/O, decoded exactly as Chapter 5 describes it.

    Reads and writes go through :meth:`read_byte` / :meth:`write_byte` and
    :meth:`read_port` / :meth:`write_port`. Writes the board cannot perform
    raise :class:`MemoryAccessError` with a message naming the region, so the
    monitor UI can show the user why the store was refused.

    The monitor itself needs to use 00000-00FFF; it passes ``monitor=True``
    (or calls :meth:`load`) to get past the guard that stops user programs.
    """

    #: Value returned by a read from an address no chip decodes (floating bus).
    OPEN_BUS = 0xFF

    def __init__(self) -> None:
        self._mem = bytearray(MEM_SIZE)
        self._ports: Dict[int, int] = {addr: 0x00 for addr in PORTS}
        #: Optional callback, invoked as fn(spec, value) after every port write.
        self.on_port_write: Optional[Callable[[PortSpec, int], None]] = None
        #: Optional callback, invoked as fn(spec) -> int|None before a port read.
        self.on_port_read: Optional[Callable[[PortSpec], Optional[int]]] = None
        #: Optional callback, invoked as fn(addr, value) after every byte that
        #: is actually committed to memory. The UI's log panel hangs off this.
        self.on_write: Optional[Callable[[int, int], None]] = None

    # -- memory ------------------------------------------------------------

    def read_byte(self, addr: int) -> int:
        """Read one byte. Unmapped addresses read back as FF (open bus)."""
        _check_addr(addr)
        if region_of(addr) is None:
            return self.OPEN_BUS
        return self._mem[addr]

    def write_byte(self, addr: int, value: int, *, monitor: bool = False) -> None:
        """Store one byte, refusing anything the board would not accept.

        `monitor=True` lifts the guard on 00000-00FFF for the monitor program's
        own bookkeeping. It does not make ROM writable.
        """
        _check_addr(addr)
        _check_value(value)
        self._assert_writable(addr, value, monitor)
        self._mem[addr] = value
        if self.on_write is not None:
            self.on_write(addr, value)

    def read_word(self, addr: int) -> int:
        """Read a little-endian word. The high byte comes from addr+1."""
        return self.read_byte(addr) | (self.read_byte((addr + 1) % MEM_SIZE) << 8)

    def write_word(self, addr: int, value: int, *, monitor: bool = False) -> None:
        """Write a little-endian word, checking both bytes before storing either."""
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError(f"value must be an int, got {type(value).__name__}")
        if not 0 <= value <= 0xFFFF:
            raise ValueError(f"word value {value} is out of range (0000-FFFF)")
        _check_addr(addr)
        high_addr = (addr + 1) % MEM_SIZE
        # Check first, store second, so a half-completed word never lands.
        self._assert_writable(addr, value & 0xFF, monitor)
        self._assert_writable(high_addr, value >> 8, monitor)
        self._mem[addr] = value & 0xFF
        self._mem[high_addr] = value >> 8
        if self.on_write is not None:
            self.on_write(addr, value & 0xFF)
            self.on_write(high_addr, value >> 8)

    def _assert_writable(self, addr: int, value: int, monitor: bool) -> None:
        """Raise unless a store of `value` at `addr` is one the board allows."""
        region = region_of(addr)
        if region is None:
            raise MemoryAccessError(
                f"cannot write {value:02X}H to {addr:05X}H: nothing is mapped "
                f"there (board has 00000-2FFFF RAM and E0000-FFFFF ROM)"
            )
        if region is MONITOR_RESERVED and not monitor:
            raise MemoryAccessError(
                f"cannot write {value:02X}H to {addr:05X}H: "
                f"00000-00FFF is the monitor's own scratch area. "
                f"Use 10000-2FFFF (battery backed RAM) for your program."
            )
        if not region.writable and region is not MONITOR_RESERVED:
            raise MemoryAccessError(
                f"cannot write {value:02X}H to {addr:05X}H: "
                f"{region.start:05X}-{region.end:05X} is {region.description}"
            )

    def load(self, addr: int, data: bytes, *, monitor: bool = False) -> None:
        """Place a block of bytes, honouring the same rules as write_byte.

        This is how the monitor's L (list into RAM) command and the tests get
        code into memory.
        """
        for offset, byte in enumerate(data):
            self.write_byte((addr + offset) % MEM_SIZE, byte, monitor=monitor)

    def load_rom(self, addr: int, data: bytes) -> None:
        """Burn the EPROM image. Only E0000-FFFFF, and only at startup."""
        _check_addr(addr)
        end = addr + len(data) - 1
        if not (ROM.contains(addr) and ROM.contains(end)):
            raise MemoryAccessError(
                f"ROM image {addr:05X}-{end:05X} does not fit in "
                f"{ROM.start:05X}-{ROM.end:05X}"
            )
        self._mem[addr : end + 1] = data

    # -- I/O ---------------------------------------------------------------

    def read_port(self, addr: int) -> int:
        """Read a peripheral register. Unknown ports raise IOAccessError."""
        spec = _check_port(addr)
        if self.on_port_read is not None:
            supplied = self.on_port_read(spec)
            if supplied is not None:
                _check_value(supplied)
                return supplied
        return self._ports[addr]

    def write_port(self, addr: int, value: int) -> None:
        """Write a peripheral register, latching the value for later reads."""
        spec = _check_port(addr)
        _check_value(value)
        self._ports[addr] = value
        if self.on_port_write is not None:
            self.on_port_write(spec, value)

    # -- housekeeping ------------------------------------------------------

    def reset(self, *, keep_battery: bool = True, keep_rom: bool = True) -> None:
        """Power cycle. Scratch RAM is lost; battery RAM and ROM survive."""
        self._mem[SCRATCH_RAM.start : SCRATCH_RAM.end + 1] = bytes(SCRATCH_RAM.size)
        if not keep_battery:
            self._mem[USER_RAM.start : USER_RAM.end + 1] = bytes(USER_RAM.size)
        if not keep_rom:
            self._mem[ROM.start : ROM.end + 1] = bytes(ROM.size)
        for addr in self._ports:
            self._ports[addr] = 0x00


# --- module-level convenience over a shared board -------------------------

default_space = AddressSpace()


def read_byte(addr: int) -> int:
    return default_space.read_byte(addr)


def write_byte(addr: int, value: int, *, monitor: bool = False) -> None:
    default_space.write_byte(addr, value, monitor=monitor)


def read_word(addr: int) -> int:
    return default_space.read_word(addr)


def write_word(addr: int, value: int, *, monitor: bool = False) -> None:
    default_space.write_word(addr, value, monitor=monitor)


def read_port(addr: int) -> int:
    return default_space.read_port(addr)


def write_port(addr: int, value: int) -> None:
    default_space.write_port(addr, value)
