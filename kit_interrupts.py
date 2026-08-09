"""Chapter 7: the monitor's software interrupts, A0H-BFH.

These are kit OS calls, not 8086 opcodes. cpu.py decodes the INT instruction
itself -- that is silicon -- but what INT A5H *does* is the monitor's business,
so it lives here and is reached through cpu.int_handler. Nothing in this file
is in the CPU's opcode tables.

Chapter 7's own framing (manual p.54):

    "Our monitor program defines the software interrupt, which can be used by
    user using INT XX instruction where XX is type of the interrupt. To use
    these interrupts in user's programs, user may need some input parameters
    (I-P) in registers / memory locations. Interrupts may output (O-P) some
    value in registers and while doing so many destroy (D) previous contents
    of these registers."

    "For the proper working of INT's they assume that ES = 0000H."

The table below is transcribed from p.54-58: the interrupt number, the manual's
own name for it, and its operation. Which ones this simulator can actually
service is a separate question, answered by SERVICED -- the calls that poll a
live keyboard cannot be honoured inside a synchronous run, and say so rather
than pretending.
"""

from __future__ import annotations

from typing import Dict, NamedTuple

__all__ = [
    "KitCall",
    "CALLS",
    "FIRST",
    "LAST",
    "is_kit_call",
    "COMMAND_MODE",
    "SAVE_REGISTERS",
    "BREAKPOINT",
]

#: The range Chapter 7 reserves. Anything outside it is a real vector.
FIRST = 0xA0
LAST = 0xBF

#: Vectors with behaviour the monitor implements by name elsewhere.
COMMAND_MODE = 0xA3
SAVE_REGISTERS = 0xA5
#: Not a Chapter 7 call: INT 3 is the 8086's own breakpoint, and the manual's
#: sample programs use it to hand control back to the monitor.
BREAKPOINT = 0x03


class KitCall(NamedTuple):
    vector: int
    name: str            # the manual's "Operation" column, verbatim
    operation: str       # the manual's "Description" column, condensed
    serviced: bool       # can this simulator actually perform it?
    why_not: str = ""    # if not, the honest reason


def _call(vector, name, operation, serviced=True, why_not="") -> KitCall:
    return KitCall(vector, name, operation, serviced, why_not)


#: Reasons a call cannot be honoured here.
_NEEDS_KEYS = (
    "reads the keyboard while the program runs; this simulator executes a "
    "program to completion between keystrokes, so there is nobody to type"
)
_NEEDS_HARDWARE = (
    "drives hardware this kit image does not have"
)

CALLS: Dict[int, KitCall] = {
    call.vector: call for call in (
        _call(0xA0, "READ USER KEY", "User defined function (User Key)",
              False, _NEEDS_KEYS),
        _call(0xA1, "READ KEYBOARD",
              "Test or read the console in device; AL = FFH if a character "
              "exists, 00H if none pending, or the ASCII of the character read",
              False, _NEEDS_KEYS),
        _call(0xA2, "DISPLAY ASCII CHARACTER",
              "Content of register DL is displayed at the present cursor "
              "position treating it as ASCII code"),
        _call(0xA3, "COMMAND MODE",
              "Returns to command mode of the kit Monitor displaying "
              "'command='"),
        _call(0xA4, "COMMODESAVEDISPLAY",
              "Returns to command mode of kit Monitor without disturbing "
              "present display/cursor position"),
        _call(0xA5, "SAVE REGISTERS",
              "Register saving interrupt equivalent to RST5 in 8085 (warm "
              "start). Saves all registers and executes INT A3H internally"),
        _call(0xA6, "READ/EXAMINE KEYBOARD AND DISPLAY CONTROLLER",
              "Same as INT A1H but the physical keyboard and display "
              "controller is used as read device", False, _NEEDS_KEYS),
        _call(0xA7, "WRITE / WARD K / D CONTROLLER",
              "Same as INT A2H but the physical keyboard and display "
              "controller is used as write device"),
        _call(0xA8, "READ / EXAMINE USART",
              "Same as INT A1H but the 8251 is used as read device",
              False, _NEEDS_KEYS),
        _call(0xA9, "WRITE / WARD USART",
              "Same as INT A2H but the 8251 is used as write device"),
        _call(0xAA, "DELAY",
              "Generates software delay by equation = CX * 17 + 144 states"),
        _call(0xAB, "CARRIAGE RETURN",
              "Sends only CR to present Console Output device"),
        _call(0xAC, "CARRIAGE RETURN WITH LINE FEED",
              "Sends CR followed by LF to present Console output device, "
              "bringing cursor to new line beginning"),
        _call(0xAD, "NUMERICAL CHARACTER",
              "Receives a string of numerical characters till CTRL+CR / CR "
              "is pressed; collects the last 8 numbers in CX/DX",
              False, _NEEDS_KEYS),
        _call(0xAE, "OUT HEX CODE",
              "Number in CX-DX is output at the present cursor position; "
              "AL = number of digits to output, maximum 8 characters"),
        _call(0xAF, "DISPLAY STRING",
              "BX (DS:BX) points to a string of ASCII characters ending in "
              "03H; it is output at the present cursor position"),
        _call(0xB0, "WRITE PROTECT",
              "Given a pointer CX:SI into Battery Backed Up RAM and a byte in "
              "AL, stores it taking care of the write protect bit (8255L PC7)"),
        _call(0xB1, "MOVE DATA",
              "DS:SI start address, DS:CX end address, AL constant byte; the "
              "byte is stored throughout that memory block"),
        _call(0xB2, "PRINTER ON/OFF",
              "AL = 'P' enables the Centronics printer, anything else "
              "disables it", False, _NEEDS_HARDWARE),
        _call(0xB3, "FOR RS232 COMMUNICATION",
              "Sets the 8253/8251 baud rate from CX and the parity from AL",
              False, _NEEDS_HARDWARE),
        _call(0xB5, "SET CURSOR",
              "Sets the linear cursor position on the keyboard and display "
              "controller (referred to by INT A7H and INT AFH)"),
        _call(0xB6, "JUMP TO OTHER ROUTINE",
              "Jumps to a different program depending on the key code in AL, "
              "using a key code table at DS:SI and a jump table at CS:BX",
              False, _NEEDS_KEYS),
        _call(0xB7, "SHOW CMMUNICATION (M/(I/0))",
              "Displays a group of messages at DS:BX and returns the number "
              "of the one selected", False, _NEEDS_KEYS),
        _call(0xB8, "READ&RES",
              "Polls the console in continuously till a key is pressed",
              False, _NEEDS_KEYS),
        _call(0xB9, "RECEIVE NUMBER",
              "Receives a titled numeric string till CR / Ctrl+CR / Esc",
              False, _NEEDS_KEYS),
        _call(0xBA, "WRITE CHARACTER",
              "ASCII character in AL is written at the present cursor "
              "position"),
        _call(0xBB, "WRITE ENABLE",
              "Sets PC7 of the 8255 low so the WR pulse can reach pin 27 of "
              "the battery backed up RAM"),
        _call(0xBC, "WRITE DISABLE",
              "Sets PC7 of the 8255 high again, installing write protect"),
        _call(0xBD, "DISPLAY",
              "DS:BX points to a string of ASCII characters ending in 03H; it "
              "is displayed after feeding CR and LF to the console"),
        _call(0xBE, "STORE INTERRUPT",
              "Stores a vector in the interrupt area of Scratch Pad RAM at "
              "00000 onward; CX:SI is the handler, AL the INT number"),
        _call(0xBF, "READ BYTE",
              "Given an address in CX:SI, its byte contents are fetched "
              "into AL"),
    )
}


def is_kit_call(vector: int) -> bool:
    """True for the A0H-BFH block Chapter 7 reserves for the monitor."""
    return FIRST <= vector <= LAST
