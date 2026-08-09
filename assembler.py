"""Line assembler / disassembler for the ET-8086LCD Expanded Monitor.

Two things live here:

  * `encode_instruction(text)` -- assemble one line of 8086 into bytes. It is
    the exact inverse of cpu.py's `disassemble_one`, and covers the
    instructions cpu.py can actually execute. Anything cpu.py only
    disassembles (shifts, MUL/DIV) is refused, so the assembler can never
    write code the CPU would choke on.

  * `ExpandedMonitor` -- the Ex_Mon session of 2.3.5 and Chapter 4: a
    line-oriented shell where "A" starts assembling, each typed instruction is
    placed immediately and the next address becomes the prompt, a bare <CR>
    drops back to "-", and "U" disassembles.

Sources, both describing the same feature:

  2.3.5   the keyboard-mode walkthrough -- E, <CR>, "A1000:1000", then
          MOV AX,1234 / MOV BX,AAAA / ADD AX,BX / MOV CX,AX / INT A5, with the
          prompt stepping 1000:1000 -> 1003 -> 1006 -> 1008 -> 100A -> 100C
  4.2     the same session over the serial line, plus the default address for
          a bare "A" (1000:0100) and the U output format
  4.3.7   "Q" leaves the Expanded Mode and prints Cmd_Wrd=

All numbers are hex, with no suffix, exactly as the manual writes them:
"MOV AX,1234" assembles to B8 34 12.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

import mapping
from mapping import AddressSpace
from cpu import CPU

__all__ = [
    "AssemblyError",
    "encode_instruction",
    "ExpandedMonitor",
    "ENTER_PROMPT",
    "IDLE_PROMPT",
    "EXIT_PROMPT",
]


class AssemblyError(Exception):
    """A line the assembler cannot turn into bytes."""


#: 2.3.5 / 4.2: pressing E asks "Ex_Mon?" before <CR> opens the session.
#: (2.3.5's table prints "Ex-Mon?" with a hyphen; 4.2 and the 2.2 command list
#: both use the underscore, so that is what is used here.)
ENTER_PROMPT = "Ex_Mon?"
#: The line assembler's own prompt, "a '-' in the next line" (4.2).
IDLE_PROMPT = "-"
#: 4.3.7: Q brings you out of the Expanded Mode.
EXIT_PROMPT = "Cmd_Wrd="

_REG16 = ("AX", "CX", "DX", "BX", "SP", "BP", "SI", "DI")
_REG8 = ("AL", "CL", "DL", "BL", "AH", "CH", "DH", "BH")
_SEG = ("ES", "CS", "SS", "DS")

_ALU_OPS = {
    "ADD": 0, "OR": 1, "ADC": 2, "SBB": 3,
    "AND": 4, "SUB": 5, "XOR": 6, "CMP": 7,
}

_CONDITIONS = {
    "JO": 0x0, "JNO": 0x1,
    "JB": 0x2, "JNAE": 0x2, "JC": 0x2,
    "JNB": 0x3, "JAE": 0x3, "JNC": 0x3,
    "JZ": 0x4, "JE": 0x4,
    "JNZ": 0x5, "JNE": 0x5,
    "JBE": 0x6, "JNA": 0x6,
    "JNBE": 0x7, "JA": 0x7,
    "JS": 0x8, "JNS": 0x9,
    "JPE": 0xA, "JP": 0xA, "JPO": 0xB, "JNP": 0xB,
    "JL": 0xC, "JNGE": 0xC, "JNL": 0xD, "JGE": 0xD,
    "JLE": 0xE, "JNG": 0xE, "JNLE": 0xF, "JG": 0xF,
}

_NO_OPERAND = {
    "NOP": b"\x90", "HLT": b"\xF4", "XLAT": b"\xD7",
    "CLC": b"\xF8", "STC": b"\xF9", "CLI": b"\xFA",
    "STI": b"\xFB", "CLD": b"\xFC", "STD": b"\xFD", "CMC": b"\xF5",
    "MOVSB": b"\xA4", "MOVSW": b"\xA5", "CMPSB": b"\xA6", "CMPSW": b"\xA7",
    "STOSB": b"\xAA", "STOSW": b"\xAB", "LODSB": b"\xAC", "LODSW": b"\xAD",
    "SCASB": b"\xAE", "SCASW": b"\xAF",
    "RET": b"\xC3", "RETN": b"\xC3", "RETF": b"\xCB", "IRET": b"\xCF",
    "INT3": b"\xCC",
}

_PREFIXES = {
    "REP": 0xF3, "REPE": 0xF3, "REPZ": 0xF3,
    "REPNE": 0xF2, "REPNZ": 0xF2,
}

_SEGMENT_PREFIXES = {"ES": 0x26, "CS": 0x2E, "SS": 0x36, "DS": 0x3E}

#: Decoded by cpu.py's disassembler but not executed by it. Refusing these
#: keeps the assembler from writing code the CPU would reject at run time.
_NOT_EXECUTED = {
    "ROL", "ROR", "RCL", "RCR", "SHL", "SHR", "SAL", "SAR",
    "MUL", "IMUL", "DIV", "IDIV",
}


# --- operands -------------------------------------------------------------


class _Operand:
    """One parsed operand: a register, a memory reference or an immediate."""

    __slots__ = ("kind", "value", "digits", "mod", "rm", "disp", "disp_size", "text")

    def __init__(self, kind, value=0, digits=0, mod=0, rm=0, disp=0, disp_size=0,
                 text=""):
        self.kind = kind          # reg8 | reg16 | seg | mem | imm | far
        self.value = value
        self.digits = digits      # how many hex digits were written
        self.mod = mod
        self.rm = rm
        self.disp = disp
        self.disp_size = disp_size
        self.text = text

    @property
    def is_reg(self) -> bool:
        return self.kind in ("reg8", "reg16")

    @property
    def wide(self) -> bool:
        return self.kind == "reg16"


_RM_COMBOS = {
    ("BX", "SI"): 0, ("BX", "DI"): 1, ("BP", "SI"): 2, ("BP", "DI"): 3,
    ("SI",): 4, ("DI",): 5, ("BP",): 6, ("BX",): 7,
}


def _parse_hex(text: str) -> Tuple[int, int]:
    """A hex literal the manual's way. Returns (value, digits written)."""
    body = text[:-1] if text.endswith("H") else text
    if not body or any(character not in "0123456789ABCDEF" for character in body):
        raise AssemblyError(f"{text!r} is not a hex number")
    return int(body, 16), len(body)


def _parse_memory(text: str) -> _Operand:
    """"[SI]", "[BX+DI]", "[SI+04]", "[BX+SI+1234]", "[1234]"."""
    inner = text[1:-1].strip()
    if not inner:
        raise AssemblyError(f"empty memory operand {text!r}")

    pieces: List[str] = []
    sign = 1
    signs: List[int] = []
    current = ""
    for character in inner:
        if character in "+-":
            pieces.append(current.strip())
            signs.append(sign)
            sign = 1 if character == "+" else -1
            current = ""
        else:
            current += character
    pieces.append(current.strip())
    signs.append(sign)

    registers: List[str] = []
    disp = 0
    disp_digits = 0
    for piece, piece_sign in zip(pieces, signs):
        if piece in ("BX", "BP", "SI", "DI"):
            registers.append(piece)
        else:
            value, digits = _parse_hex(piece)
            disp += piece_sign * value
            disp_digits = max(disp_digits, digits)

    if not registers:
        # mod 00, rm 110: a direct address, always a 16-bit displacement.
        return _Operand("mem", mod=0, rm=6, disp=disp & 0xFFFF, disp_size=2, text=text)

    key = tuple(registers)
    if key not in _RM_COMBOS:
        key = tuple(reversed(registers))
    if key not in _RM_COMBOS:
        raise AssemblyError(f"{text!r} is not an 8086 addressing mode")
    rm = _RM_COMBOS[key]

    if disp == 0 and disp_digits == 0 and rm != 6:
        return _Operand("mem", mod=0, rm=rm, disp=0, disp_size=0, text=text)
    # Follow how the displacement was written: two digits means the one-byte
    # form, so re-assembling cpu.py's own output gives back the same bytes.
    if disp_digits <= 2 and -0x80 <= disp <= 0x7F:
        return _Operand("mem", mod=1, rm=rm, disp=disp & 0xFF, disp_size=1, text=text)
    return _Operand("mem", mod=2, rm=rm, disp=disp & 0xFFFF, disp_size=2, text=text)


def _parse_operand(text: str) -> _Operand:
    text = text.strip().upper()
    if not text:
        raise AssemblyError("empty operand")
    if text in _REG16:
        return _Operand("reg16", _REG16.index(text), text=text)
    if text in _REG8:
        return _Operand("reg8", _REG8.index(text), text=text)
    if text in _SEG:
        return _Operand("seg", _SEG.index(text), text=text)
    if text.startswith("[") and text.endswith("]"):
        return _parse_memory(text)
    if ":" in text:
        segment, _, offset = text.partition(":")
        seg_value, _ = _parse_hex(segment)
        off_value, _ = _parse_hex(offset)
        return _Operand("far", (seg_value, off_value), text=text)
    value, digits = _parse_hex(text)
    return _Operand("imm", value, digits, text=text)


def _modrm(mod: int, reg: int, rm: int) -> int:
    return ((mod & 3) << 6) | ((reg & 7) << 3) | (rm & 7)


def _rm_bytes(operand: _Operand, reg: int) -> bytes:
    """The mod/rm byte plus displacement for one r/m operand."""
    if operand.is_reg:
        return bytes([_modrm(3, reg, operand.value)])
    out = bytes([_modrm(operand.mod, reg, operand.rm)])
    if operand.disp_size == 1:
        out += bytes([operand.disp & 0xFF])
    elif operand.disp_size == 2:
        out += bytes([operand.disp & 0xFF, (operand.disp >> 8) & 0xFF])
    return out


def _word(value: int) -> bytes:
    return bytes([value & 0xFF, (value >> 8) & 0xFF])


def _width(destination: _Operand, source: _Operand) -> bool:
    """Is this a word operation? One side has to say so."""
    for operand in (destination, source):
        if operand.kind == "reg16":
            return True
        if operand.kind == "reg8":
            return False
    raise AssemblyError(
        "cannot tell a byte from a word here -- name a register, "
        "e.g. MOV AX,[1234] rather than MOV [1234],1234"
    )


# --- the encoder ----------------------------------------------------------


def encode_instruction(
    text: str,
    address: Optional[int] = None,
    segment: Optional[int] = None,
) -> bytes:
    """Assemble one instruction into bytes.

    `address` is the offset the instruction will sit at, needed only by the
    relative branches (JMP/Jcc/LOOP/CALL) so their displacement can be worked
    out. `$` means "this instruction's own address", the usual idiom for a
    parking loop.
    """
    line = text.strip()
    if not line:
        raise AssemblyError("nothing to assemble")
    line = line.split(";", 1)[0].strip()   # drop a trailing comment
    if not line:
        raise AssemblyError("nothing to assemble")

    # The mnemonic is the run of letters at the front. Splitting on whitespace
    # instead would make "MOV[0050],AX" parse as a mnemonic of "MOV[0050],",
    # and 8086 assembly does not require a space before a bracket. Every
    # mnemonic this kit runs is letters only, so the first non-letter ends it.
    cut = 0
    while cut < len(line) and line[cut].isalpha():
        cut += 1
    mnemonic = line[:cut].upper()
    rest = line[cut:].strip()
    if not mnemonic:
        raise AssemblyError(f"{text.strip()!r} does not start with an instruction")

    # REP / REPNZ and segment overrides sit in front of another instruction.
    if mnemonic in _PREFIXES:
        if not rest:
            return bytes([_PREFIXES[mnemonic]])
        return bytes([_PREFIXES[mnemonic]]) + encode_instruction(rest, address, segment)
    if mnemonic in _SEGMENT_PREFIXES and rest.startswith(":"):
        return bytes([_SEGMENT_PREFIXES[mnemonic]]) + encode_instruction(
            rest[1:].strip(), address, segment
        )

    if mnemonic in _NOT_EXECUTED:
        raise AssemblyError(
            f"{mnemonic} is decoded by the disassembler but not executed by "
            f"this CPU core, so the assembler will not place it"
        )

    if mnemonic == "DB":
        return _encode_db(rest)

    if mnemonic in _NO_OPERAND and not rest:
        return _NO_OPERAND[mnemonic]

    parts = [part for part in rest.split(",")] if rest else []

    handler = _ENCODERS.get(mnemonic)
    if handler is None:
        if mnemonic in _ALU_OPS:
            handler = _encode_alu
        elif mnemonic in _CONDITIONS:
            handler = _encode_jcc
        else:
            raise AssemblyError(f"{mnemonic} is not an instruction this kit runs")
    return handler(mnemonic, parts, address)


def _encode_db(operand_text: str) -> bytes:
    """DB, so a byte the disassembler could not name can be put back."""
    out = bytearray()
    for piece in operand_text.replace(",", " ").split():
        value, _ = _parse_hex(piece.upper())
        out.append(value & 0xFF)
    if not out:
        raise AssemblyError("DB needs at least one byte")
    return bytes(out)


def _need(parts: Sequence[str], count: int, mnemonic: str) -> List[_Operand]:
    if len(parts) != count:
        raise AssemblyError(
            f"{mnemonic} takes {count} operand{'s' if count != 1 else ''}, "
            f"got {len(parts)}"
        )
    return [_parse_operand(part) for part in parts]


def _encode_alu(mnemonic: str, parts, address) -> bytes:
    operation = _ALU_OPS[mnemonic]
    destination, source = _need(parts, 2, mnemonic)

    if source.kind == "imm":
        wide = destination.kind != "reg8" if destination.is_reg else source.digits > 2
        if destination.is_reg:
            wide = destination.wide
        # Accumulator short form: 04+op*8 / 05+op*8.
        if destination.is_reg and destination.value == 0:
            opcode = 0x04 + operation * 8 + (1 if wide else 0)
            return bytes([opcode]) + (_word(source.value) if wide
                                      else bytes([source.value & 0xFF]))
        if not wide:
            return bytes([0x80]) + _rm_bytes(destination, operation) + \
                bytes([source.value & 0xFF])
        # 83 /op sign-extends a byte, which is a byte shorter when it fits.
        if -0x80 <= _signed(source.value) <= 0x7F:
            return bytes([0x83]) + _rm_bytes(destination, operation) + \
                bytes([source.value & 0xFF])
        return bytes([0x81]) + _rm_bytes(destination, operation) + _word(source.value)

    wide = _width(destination, source)
    base = operation * 8
    if source.is_reg:      # r/m, reg
        return bytes([base + (1 if wide else 0)]) + _rm_bytes(destination, source.value)
    if destination.is_reg:  # reg, r/m
        return bytes([base + 2 + (1 if wide else 0)]) + \
            _rm_bytes(source, destination.value)
    raise AssemblyError(f"{mnemonic} cannot have two memory operands")


def _signed(value: int) -> int:
    return value - 0x10000 if value & 0x8000 else value


def _encode_mov(mnemonic: str, parts, address) -> bytes:
    destination, source = _need(parts, 2, "MOV")

    if destination.kind == "seg":
        return bytes([0x8E]) + _rm_bytes(source, destination.value)
    if source.kind == "seg":
        return bytes([0x8C]) + _rm_bytes(destination, source.value)

    if source.kind == "imm":
        if destination.is_reg:
            wide = destination.wide
            opcode = (0xB8 if wide else 0xB0) + destination.value
            return bytes([opcode]) + (_word(source.value) if wide
                                      else bytes([source.value & 0xFF]))
        wide = source.digits > 2
        opcode = 0xC7 if wide else 0xC6
        return bytes([opcode]) + _rm_bytes(destination, 0) + \
            (_word(source.value) if wide else bytes([source.value & 0xFF]))

    wide = _width(destination, source)

    # A0-A3: accumulator to or from a direct address, a byte shorter than the
    # mod/rm form, and what cpu.py's disassembler prints as MOV AX,[1234].
    if (destination.is_reg and destination.value == 0
            and source.kind == "mem" and source.rm == 6 and source.mod == 0):
        return bytes([0xA1 if wide else 0xA0]) + _word(source.disp)
    if (source.is_reg and source.value == 0
            and destination.kind == "mem" and destination.rm == 6
            and destination.mod == 0):
        return bytes([0xA3 if wide else 0xA2]) + _word(destination.disp)

    if source.is_reg:
        return bytes([0x88 + (1 if wide else 0)]) + _rm_bytes(destination, source.value)
    if destination.is_reg:
        return bytes([0x8A + (1 if wide else 0)]) + _rm_bytes(source, destination.value)
    raise AssemblyError("MOV cannot copy memory to memory")


def _encode_inc_dec(mnemonic: str, parts, address) -> bytes:
    (target,) = _need(parts, 1, mnemonic)
    base = 0 if mnemonic == "INC" else 1
    if target.kind == "reg16":
        return bytes([(0x40 if base == 0 else 0x48) + target.value])
    if target.kind == "reg8":
        return bytes([0xFE]) + _rm_bytes(target, base)
    raise AssemblyError(
        f"{mnemonic} on memory needs a size -- this kit's programs use "
        f"{mnemonic} on a register"
    )


def _encode_not_neg(mnemonic: str, parts, address) -> bytes:
    (target,) = _need(parts, 1, mnemonic)
    reg = 2 if mnemonic == "NOT" else 3
    if target.kind == "reg8":
        return bytes([0xF6]) + _rm_bytes(target, reg)
    if target.kind == "reg16":
        return bytes([0xF7]) + _rm_bytes(target, reg)
    raise AssemblyError(f"{mnemonic} on memory needs a size")


def _encode_push_pop(mnemonic: str, parts, address) -> bytes:
    (target,) = _need(parts, 1, mnemonic)
    push = mnemonic == "PUSH"
    if target.kind == "seg":
        return bytes([(0x06 if push else 0x07) + target.value * 8])
    if target.kind == "reg16":
        return bytes([(0x50 if push else 0x58) + target.value])
    if target.kind == "mem" and push:
        return bytes([0xFF]) + _rm_bytes(target, 6)
    raise AssemblyError(f"{mnemonic} {target.text} is not encodable")


def _relative(mnemonic: str, target: _Operand, address, length: int) -> int:
    if target.kind != "imm":
        raise AssemblyError(f"{mnemonic} needs an address to jump to")
    if address is None:
        raise AssemblyError(
            f"{mnemonic} is relative, so the assembler needs to know the "
            f"address it is being placed at"
        )
    return (target.value - (address + length)) & 0xFFFF


def _encode_jcc(mnemonic: str, parts, address) -> bytes:
    (target,) = _need(parts, 1, mnemonic)
    offset = _signed(_relative(mnemonic, target, address, 2))
    if not -0x80 <= offset <= 0x7F:
        raise AssemblyError(
            f"{mnemonic} to {target.text} is {offset} bytes away; conditional "
            f"jumps on the 8086 reach -128..+127 only"
        )
    return bytes([0x70 + _CONDITIONS[mnemonic], offset & 0xFF])


def _encode_loop(mnemonic: str, parts, address) -> bytes:
    (target,) = _need(parts, 1, mnemonic)
    opcode = {
        "LOOPNZ": 0xE0, "LOOPNE": 0xE0, "LOOPZ": 0xE1, "LOOPE": 0xE1,
        "LOOP": 0xE2, "JCXZ": 0xE3,
    }[mnemonic]
    offset = _signed(_relative(mnemonic, target, address, 2))
    if not -0x80 <= offset <= 0x7F:
        raise AssemblyError(f"{mnemonic} reaches -128..+127 only")
    return bytes([opcode, offset & 0xFF])


def _encode_jmp(mnemonic: str, parts, address) -> bytes:
    if len(parts) == 1 and parts[0].strip() == "$":
        return b"\xEB\xFE"
    (target,) = _need(parts, 1, "JMP")
    if target.kind == "far":
        segment_value, offset_value = target.value
        return bytes([0xEA]) + _word(offset_value) + _word(segment_value)
    if target.kind == "reg16":
        return bytes([0xFF]) + _rm_bytes(target, 4)
    if target.kind == "mem":
        return bytes([0xFF]) + _rm_bytes(target, 4)
    short = _signed(_relative("JMP", target, address, 2))
    if -0x80 <= short <= 0x7F:
        return bytes([0xEB, short & 0xFF])
    return bytes([0xE9]) + _word(_relative("JMP", target, address, 3))


def _encode_call(mnemonic: str, parts, address) -> bytes:
    (target,) = _need(parts, 1, "CALL")
    if target.kind in ("reg16", "mem"):
        return bytes([0xFF]) + _rm_bytes(target, 2)
    return bytes([0xE8]) + _word(_relative("CALL", target, address, 3))


def _encode_int(mnemonic: str, parts, address) -> bytes:
    (vector,) = _need(parts, 1, "INT")
    if vector.kind != "imm":
        raise AssemblyError("INT needs a vector number")
    if vector.value == 3 and vector.digits == 1:
        return b"\xCC"          # the one-byte breakpoint form
    return bytes([0xCD, vector.value & 0xFF])


def _encode_in_out(mnemonic: str, parts, address) -> bytes:
    first, second = _need(parts, 2, mnemonic)
    if mnemonic == "IN":
        accumulator, port = first, second
    else:
        port, accumulator = first, second
    if not accumulator.is_reg or accumulator.value != 0:
        raise AssemblyError(f"{mnemonic} works on AL or AX only")
    wide = accumulator.wide
    if port.kind == "reg16" and port.text == "DX":
        return bytes([(0xEC if mnemonic == "IN" else 0xEE) + (1 if wide else 0)])
    if port.kind != "imm":
        raise AssemblyError(f"{mnemonic} port must be a number or DX")
    if port.value > 0xFF:
        raise AssemblyError(
            f"port {port.text} is above FF; load it into DX first "
            f"(MOV DX,{port.text} then {mnemonic} "
            f"{'AL,DX' if mnemonic == 'IN' else 'DX,AL'})"
        )
    opcode = (0xE4 if mnemonic == "IN" else 0xE6) + (1 if wide else 0)
    return bytes([opcode, port.value & 0xFF])


def _encode_ret(mnemonic: str, parts, address) -> bytes:
    if not parts:
        return _NO_OPERAND[mnemonic]
    (count,) = _need(parts, 1, mnemonic)
    opcode = 0xC2 if mnemonic in ("RET", "RETN") else 0xCA
    return bytes([opcode]) + _word(count.value)


def _encode_test(mnemonic: str, parts, address) -> bytes:
    destination, source = _need(parts, 2, "TEST")
    if source.kind == "imm":
        wide = destination.wide if destination.is_reg else source.digits > 2
        opcode = 0xF7 if wide else 0xF6
        return bytes([opcode]) + _rm_bytes(destination, 0) + \
            (_word(source.value) if wide else bytes([source.value & 0xFF]))
    wide = _width(destination, source)
    return bytes([0x84 + (1 if wide else 0)]) + _rm_bytes(destination, source.value)


def _encode_xchg(mnemonic: str, parts, address) -> bytes:
    first, second = _need(parts, 2, "XCHG")
    for one, other in ((first, second), (second, first)):
        if one.kind == "reg16" and one.value == 0 and other.kind == "reg16":
            return bytes([0x90 + other.value])
    raise AssemblyError("this kit encodes XCHG with AX only")


def _encode_lea(mnemonic: str, parts, address) -> bytes:
    destination, source = _need(parts, 2, "LEA")
    if destination.kind != "reg16" or source.kind != "mem":
        raise AssemblyError("LEA needs a 16-bit register and a memory operand")
    return bytes([0x8D]) + _rm_bytes(source, destination.value)


_ENCODERS: Dict[str, object] = {
    "MOV": _encode_mov,
    "INC": _encode_inc_dec, "DEC": _encode_inc_dec,
    "NOT": _encode_not_neg, "NEG": _encode_not_neg,
    "PUSH": _encode_push_pop, "POP": _encode_push_pop,
    "JMP": _encode_jmp,
    "CALL": _encode_call,
    "LOOP": _encode_loop, "LOOPZ": _encode_loop, "LOOPE": _encode_loop,
    "LOOPNZ": _encode_loop, "LOOPNE": _encode_loop, "JCXZ": _encode_loop,
    "INT": _encode_int,
    "IN": _encode_in_out, "OUT": _encode_in_out,
    "RET": _encode_ret, "RETN": _encode_ret, "RETF": _encode_ret,
    "TEST": _encode_test,
    "XCHG": _encode_xchg,
    "LEA": _encode_lea,
}


# --- the Ex_Mon session ---------------------------------------------------


class ExpandedMonitor:
    """The Ex_Mon line assembler / disassembler (2.3.5, Chapter 4).

    Driven a line at a time. `feed_line` returns everything the terminal would
    print in response, the last line of which is the new prompt.
    """

    #: 4.2: "the system will prompt with a default address of 1000:0100".
    DEFAULT_SEGMENT = 0x1000
    DEFAULT_OFFSET = 0x0100
    #: 4.2: a U with no end address shows "till 16 instructions are displayed".
    DISASSEMBLY_LINES = 16

    def __init__(
        self,
        cpu: Optional[CPU] = None,
        space: Optional[AddressSpace] = None,
    ) -> None:
        if cpu is not None:
            self.cpu = cpu
            self.space = cpu.space
        else:
            self.space = space if space is not None else AddressSpace()
            self.cpu = CPU(self.space)
        self.segment = self.DEFAULT_SEGMENT
        self.offset = self.DEFAULT_OFFSET
        self._state = "closed"
        self.prompt = ""
        self.last_error: Optional[str] = None

    # -- driving -----------------------------------------------------------

    @property
    def assembling(self) -> bool:
        return self._state == "assembling"

    @property
    def open(self) -> bool:
        """True once <CR> after Ex_Mon? has opened the session."""
        return self._state in ("idle", "assembling")

    def feed_line(self, line: str) -> str:
        """Take one typed line. Returns what the terminal prints back."""
        text = line.strip()
        self.last_error = None

        if self._state == "closed":
            if text.upper() == "E":
                self._state = "asking"
                return self._print(ENTER_PROMPT)
            return self._print(self.prompt)

        if self._state == "asking":
            # "Press <CR> and you get a message for line assembler with a '-'".
            if not text:
                self._state = "idle"
                return self._print(IDLE_PROMPT)
            self._state = "closed"
            return self._print(EXIT_PROMPT)

        if self._state == "assembling":
            return self._assemble_line(text)

        return self._command(text)

    def _print(self, prompt: str, *lines: str) -> str:
        self.prompt = prompt
        return "\n".join([*lines, prompt])

    # -- the "-" prompt ----------------------------------------------------

    def _command(self, text: str) -> str:
        if not text:
            return self._print(IDLE_PROMPT)
        letter = text[0].upper()
        argument = text[1:].strip()

        if letter == "Q":
            self._state = "closed"
            return self._print(EXIT_PROMPT)
        if letter == "A":
            return self._start_assembly(argument)
        if letter == "U":
            return self._disassemble(argument)
        return self._error(f"{letter} is not a command of the Expanded Monitor")

    def _error(self, message: str) -> str:
        self.last_error = message
        # The manual shows no error screen; printing the reason above the
        # prompt is INFERRED, and is what a serial monitor would do.
        return self._print(self.prompt or IDLE_PROMPT, f"? {message}")

    # -- A: the line assembler --------------------------------------------

    def _start_assembly(self, argument: str) -> str:
        """"A" with no address starts at the default, "A1000:1000" at that."""
        if argument:
            try:
                self.segment, self.offset = self._parse_address(argument)
            except AssemblyError as error:
                return self._error(str(error))
        else:
            self.offset = self.DEFAULT_OFFSET
        self._state = "assembling"
        return self._print(self._address_prompt())

    def _address_prompt(self) -> str:
        return f"{self.segment:04X}:{self.offset:04X}"

    def _assemble_line(self, text: str) -> str:
        """One instruction. "Entering a <CR> without giving any command will
        terminate the Assembly Command and a '-' is displayed" (4.2)."""
        if not text:
            self._state = "idle"
            return self._print(IDLE_PROMPT)
        try:
            code = encode_instruction(text, address=self.offset, segment=self.segment)
            self.space.load(mapping.physical(self.segment, self.offset), code)
        except (AssemblyError, MemoryRefused) as error:
            return self._error(str(error))
        self.offset = (self.offset + len(code)) & 0xFFFF
        return self._print(self._address_prompt())

    # -- U: the disassembler ----------------------------------------------

    def _disassemble(self, argument: str) -> str:
        """U1000:1000 -- 16 instructions; U1000:1000,1005 -- up to an end."""
        start_text, _, end_text = argument.replace(",", " ").partition(" ")
        segment, offset = self.segment, self.offset
        if start_text.strip():
            try:
                segment, offset = self._parse_address(start_text.strip())
            except AssemblyError as error:
                return self._error(str(error))
        end: Optional[int] = None
        if end_text.strip():
            try:
                end = _parse_hex(end_text.strip().upper())[0]
            except AssemblyError as error:
                return self._error(str(error))

        lines: List[str] = []
        while len(lines) < self.DISASSEMBLY_LINES:
            if end is not None and offset > end:
                break
            text, length = self.cpu.disassemble_one(mapping.physical(segment, offset))
            raw = "".join(
                f"{self.space.read_byte(mapping.physical(segment, offset + i)):02X}"
                for i in range(length)
            )
            lines.append(f"{segment:04X}:{offset:04X} {raw:<10}{text}")
            offset = (offset + length) & 0xFFFF
            if end is None and len(lines) >= self.DISASSEMBLY_LINES:
                break
        self.segment, self.offset = segment, offset
        self._state = "idle"
        return self._print(IDLE_PROMPT, *lines)

    # -- helpers -----------------------------------------------------------

    def _parse_address(self, text: str) -> Tuple[int, int]:
        """"1000:1000", or a bare offset "in the currently selected memory
        segment" (4.3.1's wording for the same shorthand)."""
        text = text.strip().upper()
        if ":" in text:
            segment_text, _, offset_text = text.partition(":")
            return _parse_hex(segment_text)[0], _parse_hex(offset_text)[0]
        return self.segment, _parse_hex(text)[0]


#: mapping.py's refusal, re-exported so _assemble_line can name it in one place.
MemoryRefused = mapping.MemoryAccessError
