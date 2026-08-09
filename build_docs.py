"""Generate docs.md. Run `python build_docs.py`; do not edit docs.md by hand.

Two sources, both transcribed from 8086 Lab Manual_compressed.pdf:

  * Annexure-A, "INSTRUCTION SET OF 8086 MICROPROCESSOR" (manual p.59-60) --
    every row of the table, in the manual's own order, with the manual's own
    category headings and its own wording. Errata are recorded alongside the
    verbatim text rather than silently corrected.
  * 2.2 "LIST OF COMMANDS" (manual p.7-8) -- the eleven monitor command
    letters with their sub-commands.

Annexure-A is a bare two-column table, so a handful of instructions cpu.py
executes are not fully described by it. Those descriptions come from an
outside reference and carry a SOURCE comment naming it.

Which instructions are marked implemented is not typed in here: it is read out
of assembler.py's encoder tables at build time, so docs.md cannot drift away
from what the simulator can actually assemble and run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, NamedTuple, Sequence

import assembler

DOCS = Path(__file__).with_name("docs.md")


class Entry(NamedTuple):
    mnemonic: str        # exactly as the manual prints it, aliases included
    category: str        # the manual's own sub-heading
    description: str     # the manual's own wording, verbatim
    note: str = ""       # errata or a sourced addition; not from the manual


# =========================================================================
# Annexure-A, manual p.59-60, transcribed row by row
# =========================================================================
#
# The table runs in two columns per page. The order below follows the manual:
# page 59 left column, page 59 right column, page 60 left, page 60 right.

ANNEXURE_A: Sequence[Entry] = (
    # -- p.59, left column ------------------------------------------------
    Entry("MOV", "General", "Move byte or word"),
    Entry("PUSH", "General", "Push word onto stack"),
    Entry("POP", "General", "Pop word off to stack"),
    Entry("PUSH A", "General", "Push all registers on stack",
          "Printed as 'PUSH A'. The instruction is PUSHA, and it is an 80186 "
          "addition -- the 8086 has no such opcode."),
    Entry("POPA", "General", "Pop all register from stack",
          "80186 only; the 8086 has no POPA."),
    Entry("XCHG", "General", "Exchange byte or Word"),
    Entry("XLAT", "General", "Translate byte"),

    Entry("IN", "Input / Output", "Input byte or word"),
    Entry("OUT", "Input / Output", "Output byte or word"),

    Entry("LEA", "Address Object", "Load effective address"),
    Entry("LDS", "Address Object", "Load pointer using DS"),
    Entry("LES", "Address Object", "Load pointer using ES"),

    Entry("LAHF", "Flag Transfer", "Load AH register from flag"),
    Entry("SAHF", "Flag Transfer", "Store AH register in flag"),
    Entry("PUSHF", "Flag Transfer", "Push flags onto stack"),
    Entry("POPA", "Flag Transfer", "Pop flags off stack",
          "The manual prints POPA here, but the instruction that pops the "
          "flags is POPF. POPA already appears above under General."),

    Entry("ADD", "Addition", "Add byte or word"),
    Entry("ADC", "Addition", "Add byte or word with carry"),
    Entry("INC", "Addition", "Increment byte or word with 1"),
    Entry("AAA", "Addition", "ASCII adjust for addition"),
    Entry("DAA", "Addition", "Decimal adjust for addition"),

    Entry("REP", "Repeat", "Repeat"),
    Entry("REPE/REPZ", "Repeat", "Repeat while equal / zero"),
    Entry("REPNE/REPNZ", "Repeat", "Repeat not while equal/zero"),

    Entry("SHL/SAL", "Shifts", "Shift logical/ arithmetic left byte or word"),
    Entry("SHR", "Shifts", "Shift logical right byte or word"),
    Entry("SAR", "Shifts", "Shift arithmetic right byte or word"),

    Entry("ROL", "Rotates", "Rotate left byte or word"),
    Entry("ROR", "Rotates", "Rotate right byte or word"),

    # -- p.59, right column -----------------------------------------------
    Entry("SUB", "Subtraction", "Subtract byte or word"),
    Entry("SBB", "Subtraction", "Subtract byte or word with borrow"),
    Entry("DEC", "Subtraction", "Decrement byte or word"),
    Entry("NEG", "Subtraction", "Negate byte or word"),
    Entry("CMP", "Subtraction", "Compare byte or word"),
    Entry("AAS", "Subtraction", "ASCII adjust for subtraction"),
    Entry("DAS", "Subtraction", "Decimal adjust for subtraction"),

    Entry("MUL", "Multiplication", "Multiply byte or word unsigned"),
    Entry("IMUL", "Multiplication", "Integer multiply byte or word"),
    Entry("AAM", "Multiplication", "ASCII adjust for multiply"),

    Entry("DIV", "Division", "Divide byte or word unsigned"),
    Entry("IDIV", "Division", "Integer divide byte or word"),
    Entry("AAD", "Division", "ASCII adjust for divide"),
    Entry("CBW", "Division", "Convert byte to word",
          "Listed under Division, though CBW and CWD are conversions used to "
          "set up a signed divide rather than divides themselves."),
    Entry("CWD", "Division", "Convert word to double word"),

    Entry("MOVS", "String", "Move byte or word string"),
    Entry("OUTS", "String", "Input byte or word string",
          "The manual's descriptions for OUTS and INS are swapped: OUTS "
          "outputs a string and INS inputs one. Both are 80186 additions."),
    Entry("INS", "String", "Output byte or word string",
          "See the note on OUTS: the two descriptions are the wrong way "
          "round."),
    Entry("COMPS", "String", "Compare byte or word string",
          "Printed as COMPS. The mnemonic is CMPS (CMPSB / CMPSW). "
          "SOURCE: felixcloutier.com/x86/cmps:cmpsb:cmpsw:cmpsd:cmpsq, "
          "'CMPS/CMPSB/CMPSW/CMPSD/CMPSQ - Compare String Operands'."),
    Entry("SCAS", "String", "Scan byte or word string"),
    Entry("LODS", "String", "Load byte or word string"),
    Entry("STOS", "String", "Store byte or word string"),

    Entry("NOT", "Logicals", '"Not" byte or word'),
    Entry("AND", "Logicals", '"And" byte or word.'),
    Entry("OR", "Logicals", '"Inclusive or" byte or word'),
    Entry("XOR", "Logicals", '"Exclusive or" byte or word'),
    Entry("TEST", "Logicals", '"Test" byte or word.'),

    Entry("STC", "Flag Operators", "Set carry flag."),
    Entry("CLC", "Flag Operators", "Clear carry flag."),

    # -- p.60, left column ------------------------------------------------
    Entry("RCL", "Rotates", "Rotate through carry left byte or word"),
    Entry("RCR", "Rotates", "Rotate through carry right byte or word"),

    Entry("HLT", "External Synchronisation", "Halt until interrupt or reset."),
    Entry("WAIT", "External Synchronisation", "Wait for Test/pin active."),
    Entry("ESC", "External Synchronisation", "Escape to extension processor."),
    Entry("LOCK", "External Synchronisation",
          "Lock bus during next instruction."),

    Entry("NOP", "No Operation", "No operation."),

    Entry("ENTER", "High level instruction (80186/188 Only)",
          "Format stack for procedure entry"),
    Entry("LEAVE", "High level instruction (80186/188 Only)",
          "Restore stack for procedure exit"),
    Entry("BOUND", "High level instruction (80186/188 Only)",
          "Detects values outside prescribed range"),

    Entry("JA/JNBE", "Conditional Transfers",
          "Jump if above/not below not equal."),
    Entry("JAE/JNB", "Conditional Transfers",
          "Jump if above or equal/not below."),
    Entry("JB/JNAE", "Conditional Transfers",
          "Jump if below/not above nor equal"),
    Entry("JBE/JNA", "Conditional Transfers",
          "Jump if below or equal/not above"),
    Entry("JC", "Conditional Transfers", "Jump if carry"),
    Entry("JE/JZ", "Conditional Transfers", "Jump if equal/zero"),
    Entry("JG/JNLE", "Conditional Transfers",
          "Jump if greater/not less nor equal."),
    Entry("JGE/JNL", "Conditional Transfers",
          "Jump if greater or equal/not less."),
    Entry("JL/JNGE", "Conditional Transfers",
          "Jump if less/not greater nor equal"),
    Entry("JLE/JNG", "Conditional Transfers",
          "Jump if less or equal/not greater"),

    # -- p.60, right column -----------------------------------------------
    Entry("CMC", "Flag Operators", "Compliment carry flag."),
    Entry("STD", "Flag Operators", "Set direction flag."),
    Entry("CLD", "Flag Operators", "Clear direction flag."),
    Entry("STI", "Flag Operators", "Set in crrupt enable flag",
          "Printed 'in crrupt'; it sets the interrupt enable flag."),
    Entry("CLI", "Flag Operators", "Clear interrupt enable flag"),

    Entry("JNC", "Conditional Transfers", "Jump if not carry."),
    Entry("JNE/JNZ", "Conditional Transfers", "Jump if not equal not zero."),
    Entry("JNO", "Conditional Transfers", "Jump if not overflow."),
    Entry("JNP/JPO", "Conditional Transfers",
          "Jump if not parity/parity odd."),
    Entry("JNS", "Conditional Transfers", "Jump if not sign"),
    Entry("JO", "Conditional Transfers", "Jump if overflow"),
    Entry("JP/JPE", "Conditional Transfers", "Jump if parity/parity even"),
    Entry("JS", "Conditional Transfers", "Jump if sign"),

    Entry("CALL", "Unconditional Transfers", "Call procedure"),
    Entry("RET", "Unconditional Transfers", "Return from procedure"),
    Entry("JMP", "Unconditional Transfers", "Jump"),

    Entry("LOOP", "Iteration Controls", "Loop"),
    Entry("LOOPE/LOOPZ", "Iteration Controls", "Loop if equal/zero"),
    Entry("LOOPNE/LOOPNZ", "Iteration Controls",
          "Loop if not equal/not zero"),
    Entry("JCXZ", "Iteration Controls", "Jump if register CX= 0"),

    Entry("INT", "Interrupt", "Interrupt"),
    Entry("INTO", "Interrupt", "Interrupt if overflow"),
    Entry("IRET", "Interrupt", "Interrupt return"),
)


# =========================================================================
# Instructions cpu.py runs that Annexure-A does not fully describe
# =========================================================================
#
# Annexure-A is a one-line-per-mnemonic table, so it does not distinguish the
# near and far forms of RET, and it does not mention INT 3's one-byte
# encoding. Both matter here: RETF and INT 3 are separate opcodes in cpu.py,
# and the manual's own sample programs end with INT 3 to hand control back to
# the monitor. Descriptions below are from an outside reference, named in the
# SOURCE line of each entry, because the manual does not supply them.

FROM_ELSEWHERE: Sequence[Entry] = (
    Entry(
        "RETF", "Unconditional Transfers",
        "Far return: pops the instruction pointer and then the code segment, "
        "resuming in the segment the far CALL came from. A near RET pops one "
        "value, a far return pops two.",
        "Not in Annexure-A, which lists only RET, 'Return from procedure', "
        "without separating the near and far forms. "
        "SOURCE: felixcloutier.com/x86/ret, 'RET - Return From Procedure'.",
    ),
    Entry(
        "INT 3", "Interrupt",
        "Breakpoint. A one-byte opcode (CC) intended for calling the debug "
        "exception handler; the single byte can replace the first byte of any "
        "instruction, including other one-byte instructions, without "
        "overwriting the instruction after it.",
        "Not in Annexure-A, which lists only INT, 'Interrupt'. The manual's "
        "own sample programs use INT 3 as the monitor breakpoint. "
        "SOURCE: felixcloutier.com/x86/intn:into:int3:int1, "
        "'INT n/INTO/INT3/INT1 - Call to Interrupt Procedure'.",
    ),
)


# =========================================================================
# 2.2 LIST OF COMMANDS, manual p.7-8, transcribed row by row
# =========================================================================


class Command(NamedTuple):
    key: str             # "Key Pressed"
    name: str            # "Command Name"
    description: str     # "Command Description with list of Sub Command Options"
    subs: Sequence[str]  # "Sub Commands Available"


COMMANDS: Sequence[Command] = (
    Command("S", "Sub_MIR", "Substitute - Memory / I/O / Register", (
        "Read / Write into / from Memory",
        "Read / Write into / from Port Address",
        "Read / Write into / from Register",
    )),
    Command("M", "Move", "Move - Block / Constant", (
        "Move a Block of memory to another Destination address",
        "Fill a constant data Byte in a Memory Block",
    )),
    Command("C", "Compare", "Compare - Block / Constant / Master", (
        "Compare two Blocks of Memory for being equal",
        "Compare the contents of a Memory Block with a Constant",
        "Compare the Contents of the Master Socket with the EPROM placed in "
        "the ZIF ( this Command is only for optional EPROM programmer )",
    )),
    Command("J", "Mem_Tst", "Memory Test", (
        "Test a Block of RAM Memory for being OK",
    )),
    Command("E", "Ex_Mon", "Expand Monitor", (
        "Expands the Monitor Command Set for working in Assembler Mode",
    )),
    Command("G", "Go To", "Execute in - Burst / Sing_Stp / Break_Pt", (
        "Execute a Program in Full Speed Mode",
        "Execute a Program in Single Step Mode",
        "Execute a Program with Break Point",
    )),
    Command("B", "Blank", "Blank Check", (
        "Blank Check an EPROM in the ZIF Socket for being Blank",
    )),
    Command("T", "List", "List", (
        "List the contents of the EPROM in the Master or ZIF Socket of the "
        "Programmer into the desired RAM area. ( This Command is only meant "
        "for the optional EPROM programmer )",
    )),
    Command("P", "Program", "Program", (
        "Program the EPROM in the ZIF Socket with the data from the RAM or "
        "the Master EPROM or the constant Byte. ( This command is only valid "
        "for the Optional EPROM programmer )",
    )),
    Command("U", "Ser_Out", "Serial Out", (
        "Up Loads a Program / data to the PC/XT/AT in Hex or Binary Format",
    )),
    Command("I", "Ser_In", "Serial Input", (
        "Down Loads a Program / Data in to the RAM Area from the PC/XT/AT",
    )),
)

#: Which command letters monitor.py runs. The rest are either optional EPROM
#: programmer hardware or the serial link, neither of which this kit has.
IMPLEMENTED_COMMANDS = {"S", "M", "C", "J", "G"}
#: E is implemented, but in assembler.py rather than monitor.py.
PARTIAL_COMMANDS = {"E": "assembler.py provides it; not yet on the LCD"}


# =========================================================================
# What the simulator can actually run, read out of assembler.py
# =========================================================================

#: Annexure-A names the string operations without their byte/word suffix.
_ALSO_KNOWN_AS: Dict[str, Sequence[str]] = {
    "MOVS": ("MOVSB", "MOVSW"),
    "COMPS": ("CMPSB", "CMPSW"),
    "SCAS": ("SCASB", "SCASW"),
    "LODS": ("LODSB", "LODSW"),
    "STOS": ("STOSB", "STOSW"),
    "RET": ("RET", "RETN"),
    "INT 3": ("INT3",),
}


def runnable_mnemonics() -> set:
    """Every mnemonic assembler.py will encode, i.e. every one cpu.py runs."""
    names = set(assembler._ENCODERS)
    names |= set(assembler._ALU_OPS)
    names |= set(assembler._CONDITIONS)
    names |= set(assembler._NO_OPERAND)
    names |= set(assembler._PREFIXES)
    return names - set(assembler._NOT_EXECUTED)


def status_of(entry: Entry, runnable: set) -> str:
    """implemented / not implemented, decided by what assembler.py accepts."""
    aliases = [part.strip() for part in entry.mnemonic.split("/")]
    aliases += list(_ALSO_KNOWN_AS.get(entry.mnemonic, ()))
    aliases = [alias.replace(" ", "") for alias in aliases]
    return "implemented" if any(a in runnable for a in aliases) else \
        "not implemented"


# =========================================================================
# Rendering
# =========================================================================

HEADER = """# ET-8086LCD Reference

<!-- Generated by build_docs.py from 8086 Lab Manual_compressed.pdf.
     Do not edit by hand -- run `python build_docs.py` instead. -->

The sidebar reads this file. Two sections: how to drive the monitor, and what
each opcode does. Cards are `###` headings; the `**Field:**` lines above the
body are shown as labels.
"""


def render() -> str:
    runnable = runnable_mnemonics()
    out: List[str] = [HEADER, "", "## Monitor Commands", ""]

    for command in COMMANDS:
        if command.key in IMPLEMENTED_COMMANDS:
            status = "implemented"
        elif command.key in PARTIAL_COMMANDS:
            status = f"partial -- {PARTIAL_COMMANDS[command.key]}"
        else:
            status = "not implemented"
        out.append(f"### {command.key} -- {command.name}")
        out.append(f"**Key:** {command.key}")
        out.append("**Category:** Monitor command")
        out.append(f"**Status:** {status}")
        out.append(f"**Source:** manual 2.2, List of Commands")
        out.append(command.description)
        for sub in command.subs:
            out.append(f"- {sub}")
        out.append("")

    out += ["## 8086 Instruction Set", ""]
    for entry in list(ANNEXURE_A) + list(FROM_ELSEWHERE):
        source = ("manual Annexure-A" if entry in ANNEXURE_A
                  else "outside reference -- see Note")
        out.append(f"### {entry.mnemonic}")
        out.append(f"**Category:** {entry.category}")
        out.append(f"**Status:** {status_of(entry, runnable)}")
        out.append(f"**Source:** {source}")
        out.append(entry.description)
        if entry.note:
            out.append(f"**Note:** {entry.note}")
        out.append("")

    return "\n".join(out).rstrip() + "\n"


def main() -> None:
    DOCS.write_text(render(), encoding="utf-8")
    entries = len(ANNEXURE_A) + len(FROM_ELSEWHERE)
    print(f"wrote {DOCS} -- {len(COMMANDS)} commands, {entries} instructions")


if __name__ == "__main__":
    main()
