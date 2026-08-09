"""8086 CPU core for the ET-8086LCD simulator.

Pure Python, no UI imports, memory and I/O reached only through mapping.py so
the decode rules live in exactly one place.

Scope: the instructions the manual's own sample programs use (Chapter 5,
Programs 1-12), plus the rest of each opcode family once the family had to be
decoded anyway -- if 75 (JNZ) and 73 (JNB) are decoded then all of 70-7F is one
table, and the U/D commands need the whole table to disassemble arbitrary
memory. Anything genuinely not implemented raises UnimplementedInstruction on
execute and disassembles as "DB xx", so the U command can walk over data
without crashing.

The monitor's INT calls (Chapter 7) are NOT opcodes -- INT itself is decoded
here, but what INT AC does is the monitor's business. Attach `int_handler` to
service them.

Single-stepping a REP prefix executes one element and leaves IP on the prefix,
which is what the real chip does and what the kit's single-step shows.
"""

from __future__ import annotations

from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

import mapping
from mapping import AddressSpace

__all__ = [
    "CPUError",
    "UnimplementedInstruction",
    "Halted",
    "CF", "PF", "AF", "ZF", "SF", "TF", "IF", "DF", "OF",
    "REG16", "REG8", "SEG",
    "Instruction",
    "CPU",
]


class CPUError(Exception):
    """Something the CPU cannot do."""


class UnimplementedInstruction(CPUError):
    """An opcode this core does not execute."""


class Halted(CPUError):
    """Raised by step() when the CPU is already halted."""


# --- flags ----------------------------------------------------------------

CF = 0x0001
PF = 0x0004
AF = 0x0010
ZF = 0x0040
SF = 0x0080
TF = 0x0100
IF = 0x0200
DF = 0x0400
OF = 0x0800

#: Bit 1 reads back as 1 on the 8086; bits 12-15 read back as 1 too.
FLAGS_ALWAYS_SET = 0x0002 | 0xF000

REG16 = ("AX", "CX", "DX", "BX", "SP", "BP", "SI", "DI")
REG8 = ("AL", "CL", "DL", "BL", "AH", "CH", "DH", "BH")
SEG = ("ES", "CS", "SS", "DS")

# Index into CPU.regs
AX, CX, DX, BX, SP, BP, SI, DI = range(8)
ES, CS_, SS, DS = range(4)

_RM_TEXT = (
    "[BX+SI]", "[BX+DI]", "[BP+SI]", "[BP+DI]", "[SI]", "[DI]", "[BP]", "[BX]",
)
#: rm forms that default to SS rather than DS (anything based on BP).
_RM_USES_SS = (False, False, True, True, False, False, True, False)

_ALU_NAMES = ("ADD", "OR", "ADC", "SBB", "AND", "SUB", "XOR", "CMP")
_SHIFT_NAMES = ("ROL", "ROR", "RCL", "RCR", "SHL", "SHR", "SAL", "SAR")
_COND_NAMES = (
    "JO", "JNO", "JB", "JNB", "JZ", "JNZ", "JBE", "JNBE",
    "JS", "JNS", "JPE", "JPO", "JL", "JNL", "JLE", "JNLE",
)


def _sign8(v: int) -> int:
    return v - 0x100 if v & 0x80 else v


def _hex(value: int, digits: int) -> str:
    return f"{value:0{digits}X}"


def _disp_text(disp: int) -> str:
    """Signed displacement inside a [] operand: '+04' / '-04'."""
    return f"-{-disp:02X}" if disp < 0 else f"+{disp:02X}"


# --- decoded instruction --------------------------------------------------


class Instruction(NamedTuple):
    """One decoded instruction. Produced once, used by both step and U/D."""

    addr: int          # physical address it was fetched from
    length: int        # total bytes, prefixes included
    text: str          # disassembly, in the manual's own notation
    opcode: int
    mod: int = 0
    reg: int = 0
    rm: int = 0
    has_modrm: bool = False
    disp: int = 0
    imm: int = 0
    rep: int = 0       # 0, 0xF2 (REPNZ) or 0xF3 (REP/REPZ)
    seg_override: Optional[int] = None


class CPU:
    """The kit's 8086, wired to an :class:`~mapping.AddressSpace`."""

    #: Instructions run before run() gives up on a program that never halts.
    RUN_LIMIT = 2_000_000

    def __init__(self, space: Optional[AddressSpace] = None) -> None:
        self.space = space if space is not None else mapping.default_space
        #: Called as fn(cpu, vector) -> bool for INT. Return True if serviced.
        self.int_handler: Optional[Callable[["CPU", int], bool]] = None
        self.reset()

    # -- state -------------------------------------------------------------

    def reset(self) -> None:
        self.regs: List[int] = [0] * 8
        self.segs: List[int] = [0, 0xFFFF, 0, 0]  # ES, CS, SS, DS
        self.ip = 0x0000
        self.flags = FLAGS_ALWAYS_SET
        self.halted = False
        self.halt_reason: Optional[str] = None
        self.cycles = 0

    # 16-bit registers
    def _mk16(index):  # noqa: N805 - descriptor factory
        return property(
            lambda self: self.regs[index],
            lambda self, v: self.regs.__setitem__(index, v & 0xFFFF),
        )

    ax = _mk16(AX); cx = _mk16(CX); dx = _mk16(DX); bx = _mk16(BX)
    sp = _mk16(SP); bp = _mk16(BP); si = _mk16(SI); di = _mk16(DI)

    def _mk8(index, high):  # noqa: N805
        shift = 8 if high else 0
        keep = 0x00FF if high else 0xFF00
        return property(
            lambda self: (self.regs[index] >> shift) & 0xFF,
            lambda self, v: self.regs.__setitem__(
                index, (self.regs[index] & keep) | ((v & 0xFF) << shift)
            ),
        )

    al = _mk8(AX, False); ah = _mk8(AX, True)
    cl = _mk8(CX, False); ch = _mk8(CX, True)
    dl = _mk8(DX, False); dh = _mk8(DX, True)
    bl = _mk8(BX, False); bh = _mk8(BX, True)

    def _mkseg(index):  # noqa: N805
        return property(
            lambda self: self.segs[index],
            lambda self, v: self.segs.__setitem__(index, v & 0xFFFF),
        )

    es = _mkseg(ES); cs = _mkseg(CS_); ss = _mkseg(SS); ds = _mkseg(DS)

    del _mk16, _mk8, _mkseg

    def get_flag(self, mask: int) -> bool:
        return bool(self.flags & mask)

    def set_flag(self, mask: int, value: bool) -> None:
        self.flags = (self.flags | mask) if value else (self.flags & ~mask)

    def set_cs_ip(self, segment: int, offset: int) -> None:
        """What the monitor's Go To command does."""
        self.cs = segment
        self.ip = offset & 0xFFFF
        self.halted = False
        self.halt_reason = None

    @property
    def pc(self) -> int:
        """Physical address of the next instruction."""
        return mapping.physical(self.cs, self.ip)

    def registers(self) -> Dict[str, int]:
        """Flat snapshot, for the register panel and for tests."""
        state = {name: self.regs[i] for i, name in enumerate(REG16)}
        state.update({name: self.segs[i] for i, name in enumerate(SEG)})
        state["IP"] = self.ip
        state["FLAGS"] = self.flags
        return state

    def flags_text(self) -> str:
        """The flag letters that are set, in the usual O D I T S Z A P C order."""
        pairs = ((OF, "O"), (DF, "D"), (IF, "I"), (TF, "T"),
                 (SF, "S"), (ZF, "Z"), (AF, "A"), (PF, "P"), (CF, "C"))
        return "".join(letter for mask, letter in pairs if self.flags & mask)

    # -- 8/16-bit register file access by encoded number -------------------

    def _get_reg(self, num: int, wide: bool) -> int:
        if wide:
            return self.regs[num]
        return (self.regs[num & 3] >> (8 if num & 4 else 0)) & 0xFF

    def _set_reg(self, num: int, value: int, wide: bool) -> None:
        if wide:
            self.regs[num] = value & 0xFFFF
            return
        index = num & 3
        if num & 4:
            self.regs[index] = (self.regs[index] & 0x00FF) | ((value & 0xFF) << 8)
        else:
            self.regs[index] = (self.regs[index] & 0xFF00) | (value & 0xFF)

    # -- memory ------------------------------------------------------------

    def read_code(self, addr: int) -> int:
        return self.space.read_byte(addr & 0xFFFFF)

    def _seg_value(self, default: int, inst: Instruction) -> int:
        if inst.seg_override is not None:
            return self.segs[inst.seg_override]
        return self.segs[default]

    def _ea(self, inst: Instruction) -> int:
        """Effective address of a memory operand, as a physical address."""
        mod, rm = inst.mod, inst.rm
        if mod == 0 and rm == 6:
            offset = inst.disp & 0xFFFF
            default = DS
        else:
            base = {
                0: self.bx + self.si,
                1: self.bx + self.di,
                2: self.bp + self.si,
                3: self.bp + self.di,
                4: self.si,
                5: self.di,
                6: self.bp,
                7: self.bx,
            }[rm]
            offset = (base + inst.disp) & 0xFFFF
            default = SS if _RM_USES_SS[rm] else DS
        return mapping.physical(self._seg_value(default, inst), offset)

    def _read_rm(self, inst: Instruction, wide: bool) -> int:
        if inst.mod == 3:
            return self._get_reg(inst.rm, wide)
        addr = self._ea(inst)
        return self.space.read_word(addr) if wide else self.space.read_byte(addr)

    def _write_rm(self, inst: Instruction, value: int, wide: bool) -> None:
        if inst.mod == 3:
            self._set_reg(inst.rm, value, wide)
            return
        addr = self._ea(inst)
        if wide:
            self.space.write_word(addr, value & 0xFFFF)
        else:
            self.space.write_byte(addr, value & 0xFF)

    def push(self, value: int) -> None:
        self.sp = self.sp - 2
        self.space.write_word(mapping.physical(self.ss, self.sp), value & 0xFFFF)

    def pop(self) -> int:
        value = self.space.read_word(mapping.physical(self.ss, self.sp))
        self.sp = self.sp + 2
        return value

    # -- ALU ---------------------------------------------------------------

    def _set_szp(self, result: int, wide: bool) -> None:
        mask = 0xFFFF if wide else 0xFF
        sign = 0x8000 if wide else 0x80
        self.set_flag(ZF, (result & mask) == 0)
        self.set_flag(SF, bool(result & sign))
        low = result & 0xFF
        self.set_flag(PF, bin(low).count("1") % 2 == 0)

    def _alu(self, op: int, a: int, b: int, wide: bool, carry: int = 0) -> Optional[int]:
        """Run one ALU operation, set the flags, return the result.

        `op` is the 3-bit encoding shared by the 00-3F block and the 80/81/83
        group: 0 ADD, 1 OR, 2 ADC, 3 SBB, 4 AND, 5 SUB, 6 XOR, 7 CMP. CMP
        returns None because it discards its result.
        """
        mask = 0xFFFF if wide else 0xFF
        sign = 0x8000 if wide else 0x80
        a &= mask
        b &= mask

        if op in (0, 2):  # ADD, ADC
            total = a + b + carry
            result = total & mask
            self.set_flag(CF, total > mask)
            self.set_flag(AF, ((a ^ b ^ result) & 0x10) != 0)
            self.set_flag(OF, bool((~(a ^ b) & (a ^ result)) & sign))
            self._set_szp(result, wide)
            return result

        if op in (3, 5, 7):  # SBB, SUB, CMP
            total = a - b - carry
            result = total & mask
            self.set_flag(CF, total < 0)
            self.set_flag(AF, ((a ^ b ^ result) & 0x10) != 0)
            self.set_flag(OF, bool(((a ^ b) & (a ^ result)) & sign))
            self._set_szp(result, wide)
            return None if op == 7 else result

        # OR, AND, XOR: CF and OF clear, AF undefined (left alone)
        result = {1: a | b, 4: a & b, 6: a ^ b}[op]
        self.set_flag(CF, False)
        self.set_flag(OF, False)
        self._set_szp(result, wide)
        return result

    def _inc(self, value: int, wide: bool, delta: int) -> int:
        """INC/DEC: every arithmetic flag except CF, which is preserved."""
        carry = self.get_flag(CF)
        result = self._alu(0 if delta > 0 else 5, value, abs(delta), wide)
        self.set_flag(CF, carry)
        return result

    # -- decode ------------------------------------------------------------

    def decode(self, addr: int) -> Instruction:
        """Decode the instruction at physical address `addr`."""
        return _decode(self.read_code, addr, self._offset_in_cs(addr))

    def _offset_in_cs(self, addr: int) -> Optional[int]:
        """`addr` as an offset from CS, when it falls inside the code segment."""
        offset = (addr & 0xFFFFF) - (self.cs << 4)
        return offset if 0 <= offset <= 0xFFFF else None

    def disassemble_one(self, addr: int) -> Tuple[str, int]:
        """(text, length) for the instruction at `addr`. Never raises.

        Jump targets print as offsets within CS, the way the manual's listings
        show them. Bytes this core does not decode come back as ``DB xx`` with
        length 1, so the U/D commands can walk over data.
        """
        inst = _decode(self.read_code, addr, self._offset_in_cs(addr))
        return inst.text, inst.length

    # -- execute -----------------------------------------------------------

    def step(self) -> Instruction:
        """Execute one instruction (or one element of a repeated string op)."""
        if self.halted:
            raise Halted(self.halt_reason or "CPU is halted")
        inst = self.decode(self.pc)
        self._execute(inst)
        self.cycles += 1
        return inst

    def run(self, max_steps: Optional[int] = None) -> int:
        """Run until HLT. Returns the number of instructions executed."""
        limit = self.RUN_LIMIT if max_steps is None else max_steps
        executed = 0
        while not self.halted:
            if executed >= limit:
                raise CPUError(
                    f"program did not halt within {limit} instructions "
                    f"(stopped at {self.cs:04X}:{self.ip:04X})"
                )
            self.step()
            executed += 1
        return executed

    def halt(self, reason: str = "HLT") -> None:
        self.halted = True
        self.halt_reason = reason

    def _next(self, inst: Instruction) -> None:
        self.ip = (self.ip + inst.length) & 0xFFFF

    def _jump_short(self, inst: Instruction) -> None:
        self.ip = (self.ip + inst.length + inst.imm) & 0xFFFF

    def _execute(self, inst: Instruction) -> None:
        op = inst.opcode

        if inst.rep and op in _STRING_OPS:
            self._exec_rep(inst)
            return

        handler = _EXEC.get(op)
        if handler is None:
            raise UnimplementedInstruction(
                f"opcode {op:02X}H at {self.cs:04X}:{self.ip:04X} "
                f"is not implemented"
            )
        handler(self, inst)

    # -- string operations -------------------------------------------------

    def _delta(self, size: int) -> int:
        return -size if self.get_flag(DF) else size

    def _string_once(self, inst: Instruction) -> None:
        op = inst.opcode
        wide = bool(op & 1)
        size = 2 if wide else 1
        step = self._delta(size)
        src_seg = self._seg_value(DS, inst)  # overridable
        src = mapping.physical(src_seg, self.si)
        dst = mapping.physical(self.es, self.di)  # ES:DI is never overridable

        if op in (0xA4, 0xA5):    # MOVSB / MOVSW
            value = self.space.read_word(src) if wide else self.space.read_byte(src)
            if wide:
                self.space.write_word(dst, value)
            else:
                self.space.write_byte(dst, value)
            self.si = self.si + step
            self.di = self.di + step
        elif op in (0xA6, 0xA7):  # CMPSB / CMPSW
            a = self.space.read_word(src) if wide else self.space.read_byte(src)
            b = self.space.read_word(dst) if wide else self.space.read_byte(dst)
            self._alu(7, a, b, wide)
            self.si = self.si + step
            self.di = self.di + step
        elif op in (0xAA, 0xAB):  # STOSB / STOSW
            value = self.ax if wide else self.al
            if wide:
                self.space.write_word(dst, value)
            else:
                self.space.write_byte(dst, value)
            self.di = self.di + step
        elif op in (0xAC, 0xAD):  # LODSB / LODSW
            value = self.space.read_word(src) if wide else self.space.read_byte(src)
            if wide:
                self.ax = value
            else:
                self.al = value
            self.si = self.si + step
        elif op in (0xAE, 0xAF):  # SCASB / SCASW
            b = self.space.read_word(dst) if wide else self.space.read_byte(dst)
            self._alu(7, self.ax if wide else self.al, b, wide)
            self.di = self.di + step
        else:  # pragma: no cover - _STRING_OPS keeps us out of here
            raise UnimplementedInstruction(f"string opcode {op:02X}H")

    def _exec_rep(self, inst: Instruction) -> None:
        """One element of a repeated string op.

        IP stays on the prefix until the repeat ends, so single-stepping walks
        the block one element at a time -- the real chip re-fetches the prefix
        after every element, and the kit's single step shows exactly that.
        """
        if self.cx == 0:
            self._next(inst)
            return
        self._string_once(inst)
        self.cx = self.cx - 1
        if inst.opcode in _STRING_COMPARES:
            want_zero = inst.rep == 0xF3  # REPZ waits for ZF=0 to stop
            if self.get_flag(ZF) != want_zero:
                self._next(inst)
                return
        if self.cx == 0:
            self._next(inst)


# --- instruction handlers -------------------------------------------------
#
# Each takes (cpu, inst) and is responsible for advancing IP.


def _h_alu_rm_r(cpu: CPU, inst: Instruction) -> None:
    """00-3B: the ADD/OR/ADC/SBB/AND/SUB/XOR/CMP block, /r forms."""
    op = (inst.opcode >> 3) & 7
    wide = bool(inst.opcode & 1)
    to_reg = bool(inst.opcode & 2)
    carry = cpu.get_flag(CF) if op in (2, 3) else 0
    rm_value = cpu._read_rm(inst, wide)
    reg_value = cpu._get_reg(inst.reg, wide)
    if to_reg:
        result = cpu._alu(op, reg_value, rm_value, wide, carry)
        if result is not None:
            cpu._set_reg(inst.reg, result, wide)
    else:
        result = cpu._alu(op, rm_value, reg_value, wide, carry)
        if result is not None:
            cpu._write_rm(inst, result, wide)
    cpu._next(inst)


def _h_alu_acc_imm(cpu: CPU, inst: Instruction) -> None:
    """04/05/0C.../3C/3D: accumulator forms."""
    op = (inst.opcode >> 3) & 7
    wide = bool(inst.opcode & 1)
    carry = cpu.get_flag(CF) if op in (2, 3) else 0
    acc = cpu.ax if wide else cpu.al
    result = cpu._alu(op, acc, inst.imm, wide, carry)
    if result is not None:
        if wide:
            cpu.ax = result
        else:
            cpu.al = result
    cpu._next(inst)


def _h_group1(cpu: CPU, inst: Instruction) -> None:
    """80/81/83: ALU with an immediate against r/m."""
    wide = inst.opcode != 0x80
    op = inst.reg
    carry = cpu.get_flag(CF) if op in (2, 3) else 0
    result = cpu._alu(op, cpu._read_rm(inst, wide), inst.imm, wide, carry)
    if result is not None:
        cpu._write_rm(inst, result, wide)
    cpu._next(inst)


def _h_mov_rm_r(cpu: CPU, inst: Instruction) -> None:
    """88/89/8A/8B."""
    wide = bool(inst.opcode & 1)
    if inst.opcode & 2:
        cpu._set_reg(inst.reg, cpu._read_rm(inst, wide), wide)
    else:
        cpu._write_rm(inst, cpu._get_reg(inst.reg, wide), wide)
    cpu._next(inst)


def _h_mov_reg_imm(cpu: CPU, inst: Instruction) -> None:
    """B0+r / B8+r."""
    wide = bool(inst.opcode & 8)
    cpu._set_reg(inst.opcode & 7, inst.imm, wide)
    cpu._next(inst)


def _h_mov_rm_imm(cpu: CPU, inst: Instruction) -> None:
    """C6 /0, C7 /0."""
    wide = inst.opcode == 0xC7
    cpu._write_rm(inst, inst.imm, wide)
    cpu._next(inst)


def _h_mov_seg(cpu: CPU, inst: Instruction) -> None:
    """8C (seg <- rm) / 8E (rm <- seg)."""
    if inst.opcode == 0x8E:
        cpu.segs[inst.reg & 3] = cpu._read_rm(inst, True)
    else:
        cpu._write_rm(inst, cpu.segs[inst.reg & 3], True)
    cpu._next(inst)


def _h_mov_acc_mem(cpu: CPU, inst: Instruction) -> None:
    """A0-A3: accumulator to/from a direct address."""
    addr = mapping.physical(cpu._seg_value(DS, inst), inst.disp & 0xFFFF)
    wide = bool(inst.opcode & 1)
    if inst.opcode & 2:  # A2/A3: store
        if wide:
            cpu.space.write_word(addr, cpu.ax)
        else:
            cpu.space.write_byte(addr, cpu.al)
    else:
        if wide:
            cpu.ax = cpu.space.read_word(addr)
        else:
            cpu.al = cpu.space.read_byte(addr)
    cpu._next(inst)


def _h_inc_reg(cpu: CPU, inst: Instruction) -> None:
    reg = inst.opcode & 7
    delta = 1 if inst.opcode < 0x48 else -1
    cpu.regs[reg] = cpu._inc(cpu.regs[reg], True, delta)
    cpu._next(inst)


def _h_group4(cpu: CPU, inst: Instruction) -> None:
    """FE/FF: INC/DEC r/m, plus the FF push/call/jump forms."""
    wide = inst.opcode == 0xFF
    if inst.reg in (0, 1):
        value = cpu._read_rm(inst, wide)
        cpu._write_rm(inst, cpu._inc(value, wide, 1 if inst.reg == 0 else -1), wide)
        cpu._next(inst)
        return
    if wide and inst.reg == 6:  # PUSH r/m16
        cpu.push(cpu._read_rm(inst, True))
        cpu._next(inst)
        return
    if wide and inst.reg == 4:  # JMP near, indirect
        cpu.ip = cpu._read_rm(inst, True)
        return
    if wide and inst.reg == 2:  # CALL near, indirect
        target = cpu._read_rm(inst, True)
        cpu._next(inst)
        cpu.push(cpu.ip)
        cpu.ip = target
        return
    raise UnimplementedInstruction(
        f"opcode {inst.opcode:02X}H /{inst.reg} is not implemented"
    )


def _h_group3(cpu: CPU, inst: Instruction) -> None:
    """F6/F7: TEST/NOT/NEG and the multiply/divide family."""
    wide = inst.opcode == 0xF7
    mask = 0xFFFF if wide else 0xFF
    if inst.reg == 0:  # TEST r/m,imm
        cpu._alu(4, cpu._read_rm(inst, wide), inst.imm, wide)
        cpu._next(inst)
        return
    if inst.reg == 2:  # NOT -- no flags touched
        cpu._write_rm(inst, (~cpu._read_rm(inst, wide)) & mask, wide)
        cpu._next(inst)
        return
    if inst.reg == 3:  # NEG
        value = cpu._read_rm(inst, wide)
        result = cpu._alu(5, 0, value, wide)
        cpu.set_flag(CF, (value & mask) != 0)
        cpu._write_rm(inst, result, wide)
        cpu._next(inst)
        return
    raise UnimplementedInstruction(
        f"opcode {inst.opcode:02X}H /{inst.reg} is not implemented"
    )


def _h_jcc(cpu: CPU, inst: Instruction) -> None:
    """70-7F."""
    if _cond(cpu, inst.opcode & 0x0F):
        cpu._jump_short(inst)
    else:
        cpu._next(inst)


def _cond(cpu: CPU, code: int) -> bool:
    f = cpu.flags
    tests = {
        0x0: bool(f & OF),
        0x2: bool(f & CF),
        0x4: bool(f & ZF),
        0x6: bool(f & (CF | ZF)),
        0x8: bool(f & SF),
        0xA: bool(f & PF),
        0xC: bool(f & SF) != bool(f & OF),
        0xE: bool(f & ZF) or (bool(f & SF) != bool(f & OF)),
    }
    result = tests[code & 0x0E]
    return (not result) if (code & 1) else result


def _h_jmp_short(cpu: CPU, inst: Instruction) -> None:
    cpu._jump_short(inst)


def _h_jmp_far(cpu: CPU, inst: Instruction) -> None:
    cpu.ip = inst.imm & 0xFFFF
    cpu.cs = inst.disp & 0xFFFF


def _h_loop(cpu: CPU, inst: Instruction) -> None:
    """E0 LOOPNZ / E1 LOOPZ / E2 LOOP -- CX is decremented before the test."""
    cpu.cx = cpu.cx - 1
    taken = cpu.cx != 0
    if inst.opcode == 0xE0:
        taken = taken and not cpu.get_flag(ZF)
    elif inst.opcode == 0xE1:
        taken = taken and cpu.get_flag(ZF)
    if taken:
        cpu._jump_short(inst)
    else:
        cpu._next(inst)


def _h_jcxz(cpu: CPU, inst: Instruction) -> None:
    if cpu.cx == 0:
        cpu._jump_short(inst)
    else:
        cpu._next(inst)


def _h_call_near(cpu: CPU, inst: Instruction) -> None:
    cpu._next(inst)
    cpu.push(cpu.ip)
    cpu.ip = (cpu.ip + inst.imm) & 0xFFFF


def _h_ret(cpu: CPU, inst: Instruction) -> None:
    cpu.ip = cpu.pop()
    if inst.opcode == 0xC2:
        cpu.sp = cpu.sp + inst.imm


def _h_retf(cpu: CPU, inst: Instruction) -> None:
    cpu.ip = cpu.pop()
    cpu.cs = cpu.pop()
    if inst.opcode == 0xCA:
        cpu.sp = cpu.sp + inst.imm


def _h_push_reg(cpu: CPU, inst: Instruction) -> None:
    cpu.push(cpu.regs[inst.opcode & 7])
    cpu._next(inst)


def _h_pop_reg(cpu: CPU, inst: Instruction) -> None:
    cpu.regs[inst.opcode & 7] = cpu.pop()
    cpu._next(inst)


def _h_push_seg(cpu: CPU, inst: Instruction) -> None:
    cpu.push(cpu.segs[(inst.opcode >> 3) & 3])
    cpu._next(inst)


def _h_pop_seg(cpu: CPU, inst: Instruction) -> None:
    cpu.segs[(inst.opcode >> 3) & 3] = cpu.pop()
    cpu._next(inst)


def _h_in(cpu: CPU, inst: Instruction) -> None:
    """E4/E5 immediate port, EC/ED port in DX."""
    port = inst.imm if inst.opcode in (0xE4, 0xE5) else cpu.dx
    wide = bool(inst.opcode & 1)
    if wide:
        cpu.ax = cpu.space.read_port(port) | (cpu.space.read_port(port + 2) << 8)
    else:
        cpu.al = cpu.space.read_port(port)
    cpu._next(inst)


def _h_out(cpu: CPU, inst: Instruction) -> None:
    port = inst.imm if inst.opcode in (0xE6, 0xE7) else cpu.dx
    wide = bool(inst.opcode & 1)
    if wide:
        cpu.space.write_port(port, cpu.ax & 0xFF)
        cpu.space.write_port(port + 2, cpu.ax >> 8)
    else:
        cpu.space.write_port(port, cpu.al)
    cpu._next(inst)


def _h_int(cpu: CPU, inst: Instruction) -> None:
    """CC / CD ib.

    The kit's monitor calls (Chapter 7) are INTs, not opcodes. If an
    `int_handler` is attached and claims the vector, it services the call and
    execution carries on after the INT. Otherwise we take the real vector; a
    vector that is still 0000:0000 halts the CPU and says so, which stands in
    for handing control back to the monitor.
    """
    vector = 3 if inst.opcode == 0xCC else inst.imm
    cpu._next(inst)
    if cpu.int_handler is not None and cpu.int_handler(cpu, vector):
        return
    table = vector * 4
    offset = cpu.space.read_word(table)
    segment = cpu.space.read_word(table + 2)
    if offset == 0 and segment == 0:
        cpu.halt(f"INT {vector:02X}H: vector at 0000:{table:04X} is empty")
        return
    cpu.push(cpu.flags)
    cpu.push(cpu.cs)
    cpu.push(cpu.ip)
    cpu.set_flag(IF, False)
    cpu.set_flag(TF, False)
    cpu.cs = segment
    cpu.ip = offset


def _h_iret(cpu: CPU, inst: Instruction) -> None:
    cpu.ip = cpu.pop()
    cpu.cs = cpu.pop()
    cpu.flags = cpu.pop() | FLAGS_ALWAYS_SET


def _h_string(cpu: CPU, inst: Instruction) -> None:
    """An unprefixed string instruction: one element, then move on."""
    cpu._string_once(inst)
    cpu._next(inst)


def _h_xlat(cpu: CPU, inst: Instruction) -> None:
    addr = mapping.physical(cpu._seg_value(DS, inst), (cpu.bx + cpu.al) & 0xFFFF)
    cpu.al = cpu.space.read_byte(addr)
    cpu._next(inst)


def _h_hlt(cpu: CPU, inst: Instruction) -> None:
    cpu._next(inst)
    cpu.halt("HLT")


def _h_nop(cpu: CPU, inst: Instruction) -> None:
    cpu._next(inst)


def _h_flag(cpu: CPU, inst: Instruction) -> None:
    mask, value = {
        0xF8: (CF, False), 0xF9: (CF, True),
        0xFA: (IF, False), 0xFB: (IF, True),
        0xFC: (DF, False), 0xFD: (DF, True),
    }[inst.opcode]
    cpu.set_flag(mask, value)
    cpu._next(inst)


def _h_cmc(cpu: CPU, inst: Instruction) -> None:
    cpu.set_flag(CF, not cpu.get_flag(CF))
    cpu._next(inst)


def _h_xchg_acc(cpu: CPU, inst: Instruction) -> None:
    reg = inst.opcode & 7
    cpu.ax, cpu.regs[reg] = cpu.regs[reg], cpu.ax
    cpu._next(inst)


def _h_test_rm_r(cpu: CPU, inst: Instruction) -> None:
    wide = bool(inst.opcode & 1)
    cpu._alu(4, cpu._read_rm(inst, wide), cpu._get_reg(inst.reg, wide), wide)
    cpu._next(inst)


def _h_lea(cpu: CPU, inst: Instruction) -> None:
    if inst.mod == 3:
        raise UnimplementedInstruction("LEA with a register source is invalid")
    # _ea() folds in the segment; LEA wants the offset only.
    cpu._set_reg(inst.reg, cpu._ea(inst) - (cpu._seg_value(DS, inst) << 4), True)
    cpu._next(inst)


_STRING_OPS = frozenset({0xA4, 0xA5, 0xA6, 0xA7, 0xAA, 0xAB, 0xAC, 0xAD, 0xAE, 0xAF})
_STRING_COMPARES = frozenset({0xA6, 0xA7, 0xAE, 0xAF})

_EXEC: Dict[int, Callable[[CPU, Instruction], None]] = {
    0x84: _h_test_rm_r, 0x85: _h_test_rm_r,
    0x88: _h_mov_rm_r, 0x89: _h_mov_rm_r, 0x8A: _h_mov_rm_r, 0x8B: _h_mov_rm_r,
    0x8C: _h_mov_seg, 0x8E: _h_mov_seg,
    0x8D: _h_lea,
    0x90: _h_nop,
    0xA0: _h_mov_acc_mem, 0xA1: _h_mov_acc_mem,
    0xA2: _h_mov_acc_mem, 0xA3: _h_mov_acc_mem,
    0xC2: _h_ret, 0xC3: _h_ret,
    0xC6: _h_mov_rm_imm, 0xC7: _h_mov_rm_imm,
    0xCA: _h_retf, 0xCB: _h_retf,
    0xCC: _h_int, 0xCD: _h_int,
    0xCF: _h_iret,
    0xD7: _h_xlat,
    0xE0: _h_loop, 0xE1: _h_loop, 0xE2: _h_loop, 0xE3: _h_jcxz,
    0xE4: _h_in, 0xE5: _h_in, 0xEC: _h_in, 0xED: _h_in,
    0xE6: _h_out, 0xE7: _h_out, 0xEE: _h_out, 0xEF: _h_out,
    0xE8: _h_call_near,
    0xE9: _h_jmp_short, 0xEB: _h_jmp_short,
    0xEA: _h_jmp_far,
    0xF4: _h_hlt,
    0xF5: _h_cmc,
    0xF6: _h_group3, 0xF7: _h_group3,
    0xF8: _h_flag, 0xF9: _h_flag, 0xFA: _h_flag,
    0xFB: _h_flag, 0xFC: _h_flag, 0xFD: _h_flag,
    0xFE: _h_group4, 0xFF: _h_group4,
    0x80: _h_group1, 0x81: _h_group1, 0x83: _h_group1,
}
for _op in _STRING_OPS:
    _EXEC[_op] = _h_string
for _op in (0x06, 0x0E, 0x16, 0x1E):
    _EXEC[_op] = _h_push_seg
for _op in (0x07, 0x0F, 0x17, 0x1F):
    _EXEC[_op] = _h_pop_seg
for _op in range(0x91, 0x98):
    _EXEC[_op] = _h_xchg_acc
for _op in range(0x00, 0x40):
    if (_op & 7) < 4:
        _EXEC[_op] = _h_alu_rm_r
    elif (_op & 7) < 6:
        _EXEC[_op] = _h_alu_acc_imm
for _op in range(0x40, 0x50):
    _EXEC[_op] = _h_inc_reg
for _op in range(0x50, 0x58):
    _EXEC[_op] = _h_push_reg
for _op in range(0x58, 0x60):
    _EXEC[_op] = _h_pop_reg
for _op in range(0x70, 0x80):
    _EXEC[_op] = _h_jcc
for _op in range(0xB0, 0xC0):
    _EXEC[_op] = _h_mov_reg_imm
del _op


# --- decoder --------------------------------------------------------------
#
# One decoder feeds both step() and disassemble_one(), so the two can never
# disagree about an instruction's length.


def _decode(
    read: Callable[[int], int], addr: int, offset_base: Optional[int] = None
) -> Instruction:
    start = addr & 0xFFFFF
    pos = start
    # Jump targets are printed as offsets within the code segment, the way the
    # manual's listings show them. Callers that know CS pass the matching IP;
    # otherwise fall back to the low 16 bits of the physical address.
    base = (start & 0xFFFF) if offset_base is None else (offset_base & 0xFFFF)
    rep = 0
    seg_override: Optional[int] = None
    prefix_text = ""

    def fetch() -> int:
        nonlocal pos
        byte = read(pos)
        pos = (pos + 1) & 0xFFFFF
        return byte

    def fetch_word() -> int:
        low = fetch()
        return low | (fetch() << 8)

    # prefixes
    while True:
        op = fetch()
        if op in (0xF2, 0xF3):
            rep = op
            continue
        if op in (0x26, 0x2E, 0x36, 0x3E):
            seg_override = (op >> 3) & 3
            prefix_text = f"{SEG[seg_override]}: "
            continue
        break

    mod = reg = rm = 0
    has_modrm = False
    disp = 0
    imm = 0

    def modrm() -> str:
        """Read the mod/rm byte and any displacement; return the r/m operand text."""
        nonlocal mod, reg, rm, has_modrm, disp
        byte = fetch()
        has_modrm = True
        mod, reg, rm = byte >> 6, (byte >> 3) & 7, byte & 7
        if mod == 3:
            return ""
        if mod == 0 and rm == 6:
            disp = fetch_word()
            return f"[{_hex(disp, 4)}]"
        if mod == 1:
            disp = _sign8(fetch())
            return f"{_RM_TEXT[rm][:-1]}{_disp_text(disp)}]"
        if mod == 2:
            disp = fetch_word()
            return f"{_RM_TEXT[rm][:-1]}+{_hex(disp, 4)}]"
        disp = 0
        return _RM_TEXT[rm]

    def rm_text(wide: bool, memory: str) -> str:
        return (REG16 if wide else REG8)[rm] if mod == 3 else memory

    def done(text: str) -> Instruction:
        return Instruction(
            addr=start,
            length=(pos - start) & 0xFFFFF,
            text=prefix_text + text,
            opcode=op,
            mod=mod, reg=reg, rm=rm, has_modrm=has_modrm,
            disp=disp, imm=imm, rep=rep, seg_override=seg_override,
        )

    def db() -> Instruction:
        """Unknown byte: one byte of data, so U/D can keep walking."""
        return Instruction(
            addr=start,
            length=1,
            text=f"DB {_hex(read(start), 2)}",
            opcode=read(start),
        )

    rep_text = {0xF2: "REPNZ ", 0xF3: "REP "}.get(rep, "")

    # --- string ops (the only place a REP prefix is meaningful) ----------
    if op in _STRING_OPS:
        names = {
            0xA4: "MOVSB", 0xA5: "MOVSW", 0xA6: "CMPSB", 0xA7: "CMPSW",
            0xAA: "STOSB", 0xAB: "STOSW", 0xAC: "LODSB", 0xAD: "LODSW",
            0xAE: "SCASB", 0xAF: "SCASW",
        }
        if rep and op in _STRING_COMPARES and rep == 0xF3:
            rep_text = "REPZ "
        return done(rep_text + names[op])

    if rep:  # a REP on anything else is not something this core runs
        return db()

    # --- ALU block 00-3F --------------------------------------------------
    if op < 0x40 and (op & 7) < 6:
        name = _ALU_NAMES[(op >> 3) & 7]
        wide = bool(op & 1)
        if (op & 7) < 4:
            memory = modrm()
            target = rm_text(wide, memory)
            register = (REG16 if wide else REG8)[reg]
            if op & 2:
                return done(f"{name} {register},{target}")
            return done(f"{name} {target},{register}")
        imm = fetch_word() if wide else fetch()
        acc = "AX" if wide else "AL"
        return done(f"{name} {acc},{_hex(imm, 4 if wide else 2)}")

    if op in (0x06, 0x0E, 0x16, 0x1E):
        return done(f"PUSH {SEG[(op >> 3) & 3]}")
    if op in (0x07, 0x0F, 0x17, 0x1F):
        return done(f"POP {SEG[(op >> 3) & 3]}")

    if 0x40 <= op <= 0x4F:
        return done(f"{'INC' if op < 0x48 else 'DEC'} {REG16[op & 7]}")
    if 0x50 <= op <= 0x57:
        return done(f"PUSH {REG16[op & 7]}")
    if 0x58 <= op <= 0x5F:
        return done(f"POP {REG16[op & 7]}")

    if 0x70 <= op <= 0x7F:
        imm = _sign8(fetch())
        target = (base + (pos - start) + imm) & 0xFFFF
        return done(f"{_COND_NAMES[op & 0x0F]} {_hex(target, 4)}")

    if op in (0x80, 0x81, 0x83):
        wide = op != 0x80
        memory = modrm()
        target = rm_text(wide, memory)
        if op == 0x81:
            imm = fetch_word()
        elif op == 0x83:
            imm = _sign8(fetch()) & 0xFFFF
        else:
            imm = fetch()
        return done(
            f"{_ALU_NAMES[reg]} {target},{_hex(imm, 4 if wide else 2)}"
        )

    if op in (0x84, 0x85):
        wide = bool(op & 1)
        memory = modrm()
        return done(f"TEST {rm_text(wide, memory)},{(REG16 if wide else REG8)[reg]}")

    if 0x88 <= op <= 0x8B:
        wide = bool(op & 1)
        memory = modrm()
        target = rm_text(wide, memory)
        register = (REG16 if wide else REG8)[reg]
        if op & 2:
            return done(f"MOV {register},{target}")
        return done(f"MOV {target},{register}")

    if op in (0x8C, 0x8E):
        memory = modrm()
        target = rm_text(True, memory)
        if op == 0x8E:
            return done(f"MOV {SEG[reg & 3]},{target}")
        return done(f"MOV {target},{SEG[reg & 3]}")

    if op == 0x8D:
        memory = modrm()
        return done(f"LEA {REG16[reg]},{memory}")

    if op == 0x90:
        return done("NOP")
    if 0x91 <= op <= 0x97:
        return done(f"XCHG AX,{REG16[op & 7]}")

    if 0xA0 <= op <= 0xA3:
        disp = fetch_word()
        acc = "AX" if op & 1 else "AL"
        location = f"[{_hex(disp, 4)}]"
        if op & 2:
            return done(f"MOV {location},{acc}")
        return done(f"MOV {acc},{location}")

    if 0xB0 <= op <= 0xBF:
        wide = bool(op & 8)
        imm = fetch_word() if wide else fetch()
        name = (REG16 if wide else REG8)[op & 7]
        return done(f"MOV {name},{_hex(imm, 4 if wide else 2)}")

    if op in (0xC2, 0xCA):
        imm = fetch_word()
        return done(f"{'RET' if op == 0xC2 else 'RETF'} {_hex(imm, 4)}")
    if op == 0xC3:
        return done("RET")
    if op == 0xCB:
        return done("RETF")

    if op in (0xC6, 0xC7):
        wide = op == 0xC7
        memory = modrm()
        target = rm_text(wide, memory)
        imm = fetch_word() if wide else fetch()
        return done(f"MOV {target},{_hex(imm, 4 if wide else 2)}")

    if op == 0xCC:
        return done("INT 3")
    if op == 0xCD:
        imm = fetch()
        return done(f"INT {_hex(imm, 2)}")
    if op == 0xCF:
        return done("IRET")

    if 0xD0 <= op <= 0xD3:
        wide = bool(op & 1)
        memory = modrm()
        target = rm_text(wide, memory)
        count = "CL" if op & 2 else "1"
        return done(f"{_SHIFT_NAMES[reg]} {target},{count}")

    if op == 0xD7:
        return done("XLAT")

    if 0xE0 <= op <= 0xE3:
        imm = _sign8(fetch())
        target = (base + (pos - start) + imm) & 0xFFFF
        name = {0xE0: "LOOPNZ", 0xE1: "LOOPZ", 0xE2: "LOOP", 0xE3: "JCXZ"}[op]
        return done(f"{name} {_hex(target, 4)}")

    if op in (0xE4, 0xE5, 0xE6, 0xE7):
        imm = fetch()
        acc = "AX" if op & 1 else "AL"
        port = _hex(imm, 2)
        return done(f"IN {acc},{port}" if op < 0xE6 else f"OUT {port},{acc}")
    if op in (0xEC, 0xED):
        return done(f"IN {'AX' if op & 1 else 'AL'},DX")
    if op in (0xEE, 0xEF):
        return done(f"OUT DX,{'AX' if op & 1 else 'AL'}")

    if op in (0xE8, 0xE9):
        imm = fetch_word()
        if imm & 0x8000:
            imm -= 0x10000
        target = (base + (pos - start) + imm) & 0xFFFF
        return done(f"{'CALL' if op == 0xE8 else 'JMP'} {_hex(target, 4)}")
    if op == 0xEB:
        imm = _sign8(fetch())
        target = (base + (pos - start) + imm) & 0xFFFF
        return done(f"JMP {_hex(target, 4)}")
    if op == 0xEA:
        imm = fetch_word()
        disp = fetch_word()
        return done(f"JMP {_hex(disp, 4)}:{_hex(imm, 4)}")

    if op == 0xF4:
        return done("HLT")
    if op == 0xF5:
        return done("CMC")

    if op in (0xF6, 0xF7):
        wide = op == 0xF7
        memory = modrm()
        target = rm_text(wide, memory)
        names = ("TEST", "TEST", "NOT", "NEG", "MUL", "IMUL", "DIV", "IDIV")
        if reg in (0, 1):
            imm = fetch_word() if wide else fetch()
            return done(f"TEST {target},{_hex(imm, 4 if wide else 2)}")
        return done(f"{names[reg]} {target}")

    if op in (0xF8, 0xF9, 0xFA, 0xFB, 0xFC, 0xFD):
        return done(
            {0xF8: "CLC", 0xF9: "STC", 0xFA: "CLI",
             0xFB: "STI", 0xFC: "CLD", 0xFD: "STD"}[op]
        )

    if op in (0xFE, 0xFF):
        wide = op == 0xFF
        memory = modrm()
        target = rm_text(wide, memory)
        names = ("INC", "DEC", "CALL", "CALL", "JMP", "JMP", "PUSH", "?")
        if reg == 7 or (op == 0xFE and reg > 1):
            return db()
        return done(f"{names[reg]} {target}")

    return db()


def disassemble_one(addr: int, space: Optional[AddressSpace] = None) -> Tuple[str, int]:
    """(text, length) for the instruction at physical `addr`.

    Module-level form, for callers that only have an address space. Byte
    sequences this core does not decode come back as ``DB xx``.
    """
    board = space if space is not None else mapping.default_space
    inst = _decode(board.read_byte, addr)
    return inst.text, inst.length
