"""The ET-8086LCD monitor program: command state machines.

Chapter 2 of the lab manual is the specification. Every prompt string below is
the manual's own text, copied character for character ("Segm_Adr", "Ofst",
"Strt", "Dst_Segm", "Dstn", "Sub_MIR?", "GoTo?", "Cmd_Wrd="), and every state
transition matches a row of a "Key Pressed / Display on LCD Screen" table.
Where the manual is silent, the choice is marked INFERRED in a comment.

Structure: one generator per command, which is the command's state graph
written out in the order the manual describes it. `feed_key` drives the active
generator one keystroke at a time; `current_display` returns what the two-line
LCD would be showing.

The LCD is not a scrolling terminal. Most prompts replace the whole display,
but some transitions keep the previous line -- pressing <Space> to cycle
sub-commands shows the old option above the new one (2.3.1.2), and the
byte-half choice keeps its line when Port_Adr appears. The tables say which is
which, and `_show` is called accordingly at each step.

Keys: hex digits and letters as single characters, plus <CR>, <Space> and Esc.
`feed` accepts the manual's own notation, so a test can replay a table row as
`mon.feed("1000<CR>")`.
"""

from __future__ import annotations

from typing import Callable, Generator, List, Optional, Sequence, Tuple

import mapping
from mapping import AddressSpace, IOAccessError, MemoryAccessError
from cpu import CPU, CPUError
from assembler import ENTER_PROMPT, ExpandedMonitor
import kit_interrupts as kit

__all__ = ["Monitor", "Console", "CR", "SPACE", "ESC", "BACKSPACE",
           "IDLE_PROMPT", "BOOT_PROMPT"]


CR = "<CR>"
SPACE = "<Space>"
ESC = "Esc"
#: Rubs out the last character typed into any field.
BACKSPACE = "<BS>"

#: What the LCD shows when the monitor is waiting for a command letter.
IDLE_PROMPT = "Cmd_Wrd="

#: What the kit shows at power on, before anything has been typed. Every
#: "Key Pressed / Display on LCD Screen" table in Chapter 2 is headed
#: "ET-86LCD_", and 4.1 says the same banner appears once the kit is
#: connected: "you will get a message 'ET-86LCD'". "Cmd_Wrd=" replaces it only
#: once a command has been through the monitor and come back -- after Esc, or
#: after a command sequence finishes.
BOOT_PROMPT = "ET-86LCD"

_HEX_DIGITS = "0123456789ABCDEF"

#: The registers the Sub_MIR Register sub-mode can examine. The manual's
#: example (2.3.1.4) uses AX and BX; the rest are the same two-letter names.
_REGISTER_NAMES = (
    "AX", "CX", "DX", "BX", "SP", "BP", "SI", "DI",
    "CS", "DS", "SS", "ES", "IP",
)


def _normalise(key: str) -> str:
    """Fold the several spellings of a keystroke into one."""
    if key in ("\r", "\n"):
        return CR
    if key == "\x1b":
        return ESC
    if key == " ":
        return SPACE
    if key in ("", ""):
        return BACKSPACE
    folded = key.strip().upper()
    if folded in ("CR", "<CR>", "ENTER", "RETURN"):
        return CR
    if folded in ("SPACE", "<SPACE>", "SPC", "SPACE BAR"):
        return SPACE
    if folded in ("ESC", "<ESC>", "ESCAPE"):
        return ESC
    if folded in ("BS", "<BS>", "BACKSPACE", "DEL", "DELETE", "RUBOUT"):
        return BACKSPACE
    return folded


def _tokenise(text: str) -> List[str]:
    """Split the manual's own keystroke notation into single keys.

    "1000<CR>" -> ["1", "0", "0", "0", "<CR>"]
    """
    keys: List[str] = []
    index = 0
    while index < len(text):
        rest = text[index:]
        if rest.startswith("<"):
            close = rest.find(">")
            if close == -1:
                raise ValueError(f"unterminated key token in {text!r}")
            keys.append(_normalise(rest[: close + 1]))
            index += close + 1
            continue
        for word in ("Esc", "Space", "CR", "BS"):
            if rest[: len(word)].lower() == word.lower():
                keys.append(_normalise(word))
                index += len(word)
                break
        else:
            if not rest[0].isspace():
                keys.append(_normalise(rest[0]))
            index += 1
    return keys


class Console:
    """The 16x2 LCD as a running program sees it.

    Chapter 7's display calls all write "at the present cursor position", so
    something has to hold that position. The monitor's own prompts bypass this
    and set the two lines outright; a program's output builds up here.
    """

    WIDTH = 16
    ROWS = 2

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.rows = [[" "] * self.WIDTH for _ in range(self.ROWS)]
        self.row = 0
        self.column = 0

    def write_char(self, code: int) -> None:
        """One ASCII code at the cursor. CR and LF move it instead."""
        if code == 0x0D:
            self.carriage_return()
            return
        if code == 0x0A:
            self.line_feed()
            return
        if code < 0x20 or code > 0x7E:
            return                      # "If invalid code is sent ... ignored"
        if self.column >= self.WIDTH:
            self.line_feed()
        self.rows[self.row][self.column] = chr(code)
        self.column += 1

    def write(self, text: str) -> None:
        for character in text:
            self.write_char(ord(character))

    def carriage_return(self) -> None:
        """INT ABH: "Sends only CR", i.e. cursor to the left position."""
        self.column = 0

    def line_feed(self) -> None:
        self.row += 1
        self.column = 0
        if self.row >= self.ROWS:
            self.rows.append([" "] * self.WIDTH)
            self.rows.pop(0)
            self.row = self.ROWS - 1

    def set_cursor(self, position: int) -> None:
        """INT B5H's linear cursor position, counting across both lines."""
        position = max(0, position) % (self.WIDTH * self.ROWS)
        self.row, self.column = divmod(position, self.WIDTH)

    def lines(self) -> Tuple[str, str]:
        return tuple("".join(row).rstrip() for row in self.rows[:self.ROWS])

    def load(self, line1: str, line2: str) -> None:
        """Point the console at what the LCD is already showing."""
        self.clear()
        for index, text in enumerate((line1, line2)):
            for column, character in enumerate(text[:self.WIDTH]):
                self.rows[index][column] = character
        self.row = 1 if line2 else 0
        self.column = min(len(line2 if line2 else line1), self.WIDTH)


class Monitor:
    """The kit's monitor program, driven one keystroke at a time."""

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
        #: Set when an operation is refused (write-protected memory, undecoded
        #: port). The manual never shows an error screen, so the UI reads this.
        self.last_error: Optional[str] = None
        #: The segment last typed at a Segm_Adr / Dst_Segm prompt. The UI reads
        #: it so a logged write reads back the way the user entered it.
        self.segment = 0x0000
        # Power on shows the kit's banner, not the command prompt.
        self._line1 = BOOT_PROMPT
        self._line2 = ""
        self._task: Optional[Generator] = None
        self._command: Optional[str] = None
        #: True only inside Sub_MIR memory entry, where Esc keeps the address
        #: line above "Cmd_Wrd=" (2.3.1.1's last two rows).
        self._abort_keeps_line = False
        #: What a running program has written to the LCD through the Chapter 7
        #: console calls, and where its cursor is.
        self.console = Console()
        #: Set by INT A5H (SAVE REGISTERS) so the registers can be examined
        #: after the program stopped.
        self.saved_registers: Optional[dict] = None
        #: INT AAH records the delay it would have taken rather than waiting.
        self.last_delay_states = 0
        #: INT BBH / INT BCH, the battery backed RAM write protect (8255L PC7).
        self.write_protected = False
        #: Chapter 7's calls are the monitor's, not the CPU's, so the CPU asks
        #: us. Anything outside A0H-BFH falls through to the real vector table.
        self.cpu.int_handler = self.service_interrupt

    # -- display -----------------------------------------------------------

    def _show(self, line1: str, line2: str = "") -> None:
        self._line1, self._line2 = line1, line2

    def display_lines(self) -> Tuple[str, str]:
        """The two LCD lines. The second is "" when only one is in use."""
        return self._line1, self._line2

    def current_display(self) -> str:
        """The exact LCD text, the two lines separated by a newline."""
        return f"{self._line1}\n{self._line2}" if self._line2 else self._line1

    @property
    def command(self) -> Optional[str]:
        """The command letter currently running, or None at Cmd_Wrd=."""
        return self._command

    @property
    def idle(self) -> bool:
        return self._task is None

    # -- driving -----------------------------------------------------------

    def feed_key(self, key: str) -> str:
        """Take one keystroke. Returns the display afterwards."""
        pressed = _normalise(key)

        if pressed == ESC:
            self._abort()
            return self.current_display()

        if self._task is None:
            self._start(pressed)
            return self.current_display()

        try:
            self._task.send(pressed)
        except StopIteration:
            self._finish()
        except (MemoryAccessError, IOAccessError) as error:
            self.last_error = str(error)
            self._finish_with_prompt()
        return self.current_display()

    def feed(self, text: str) -> str:
        """Take a run of keystrokes written the manual's way, e.g. "1000<CR>"."""
        for key in _tokenise(text):
            self.feed_key(key)
        return self.current_display()

    def _start(self, key: str) -> None:
        builder = _COMMANDS.get(key)
        if builder is None:
            return  # not a command letter; the kit ignores it
        self.last_error = None
        self._command = key
        self._abort_keeps_line = False
        task = builder(self)
        self._task = task
        try:
            next(task)  # run up to the first prompt
        except StopIteration:
            self._finish()

    def _finish(self) -> None:
        """The command ran to its end and left its own final message up."""
        self._task = None
        self._command = None
        self._abort_keeps_line = False

    def _finish_with_prompt(self) -> None:
        self._finish()
        self._show(IDLE_PROMPT)

    def reset(self) -> None:
        """The kit's RESET key.

        Stops whatever is running and abandons whatever command was half
        typed, putting the LCD back to its power-on banner. What it does NOT
        do is wipe anything: memory keeps every byte, so a program already
        assembled is still there to be run again, and the registers keep the
        values the last program left in them. Only the monitor's own state --
        the command in progress, the console, the last error -- is discarded.
        """
        if self._task is not None:
            self._task.close()
        self._finish()
        self.last_error = None
        self.console.clear()
        # The CPU is no longer executing anything, but its registers stand.
        self.cpu.halted = False
        self.cpu.halt_reason = None
        self._show(BOOT_PROMPT)

    def _abort(self) -> None:
        """Esc: back to Cmd_Wrd= (2.1, "Pressing of ESC key at any time")."""
        keep = self._abort_keeps_line
        last = self._line2 or self._line1
        if self._task is not None:
            self._task.close()
        self._finish()
        # 2.3.1.1 ends "1007 XX / Cmd_Wrd=" -- inside memory entry the address
        # line stays up. Everywhere else (2.3.1.4, 2.3.3.2) Esc clears first.
        self._show(last, IDLE_PROMPT) if keep else self._show(IDLE_PROMPT)

    # -- reusable prompt steps ---------------------------------------------
    #
    # Each is a generator: it puts a prompt up, then `yield`s once per key.

    def _confirm(self, prompt: str) -> Generator:
        """Show a "XXXX?" message and wait for the <CR> that confirms it."""
        self._show(prompt)
        while True:
            key = yield
            if key == CR:
                return

    def _choice(self, options: Sequence[str], keep: bool = False) -> Generator:
        """Cycle sub-commands with <Space>, select with <CR>.

        2.1: "Sub Commands ... can be selected by pressing <space Bar> key.
        Pressing of <space> key each time will change the sub command ... If
        you keep pressing the <Space> key, the display of the name of sub
        Command is repeated in a loop."

        `keep` reflects a difference between the tables that is consistent
        within each command. Sub_MIR's lists scroll -- 2.3.1.2 and 2.3.1.4 show
        "Memory / IO" and "IO / Register" on both lines. Move, Compare and
        Go To replace the line instead: 2.3.2.2, 2.3.3.2 and 2.3.6.2/3 show
        "Constant", "Sing_Stp" and "Break_Pt" each on their own.
        """
        index = 0
        self._show(options[0])
        while True:
            key = yield
            if key == SPACE:
                previous = options[index]
                index = (index + 1) % len(options)
                if keep:
                    self._show(previous, options[index])
                else:
                    self._show(options[index])
            elif key == CR:
                return index

    def _hex(self, prompt: str, digits: int, keep_line: str = "") -> Generator:
        """Prompt for a hex number and collect it until <CR>.

        Digits are echoed after the prompt as they are typed, so "Segm_Adr"
        becomes "Segm_Adr 1000" before <CR> confirms it. The manual's tables
        do not show this, but they only record the display once per row --
        after the <CR> that ends it -- so they never show any mid-entry state.
        That the kit echoes is visible in 2.3.1.1 all the same: the byte typed
        at a memory location appears on the address line ("1000 XX B8"), which
        is the same echo, caught by a row that happens to end there.

        The longest prompt is eight characters, so a prompt plus four digits
        still fits the 16-column display.
        """
        buffer = ""

        def draw() -> None:
            line = f"{prompt} {buffer}" if buffer else prompt
            self._show(keep_line, line) if keep_line else self._show(line)

        draw()
        while True:
            key = yield
            if key == CR:
                return int(buffer, 16) if buffer else None
            if key == BACKSPACE:
                buffer = buffer[:-1]
                draw()
            elif len(key) == 1 and key in _HEX_DIGITS and len(buffer) < digits:
                buffer += key
                draw()

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _mem_line(address: int, data: int, entered: Optional[int] = None) -> str:
        """"1000 XX" before a byte is typed, "1000 XX B8" after (2.3.1.1)."""
        text = f"{address:04X} {data:02X}"
        return text if entered is None else f"{text} {entered:02X}"

    def _read(self, segment: int, offset: int) -> int:
        return self.space.read_byte(mapping.physical(segment, offset))

    def _write(self, segment: int, offset: int, value: int) -> None:
        self.space.write_byte(mapping.physical(segment, offset), value)

    # =====================================================================
    # S -- Sub_MIR: Substitute Memory, I/O, Register (2.3.1)
    # =====================================================================

    def _cmd_sub_mir(self) -> Generator:
        yield from self._confirm("Sub_MIR?")
        which = yield from self._choice(("Memory", "IO", "Register"), keep=True)
        if which == 0:
            yield from self._sub_mir_memory()
        elif which == 1:
            yield from self._sub_mir_io()
        else:
            yield from self._sub_mir_register()

    def _sub_mir_memory(self) -> Generator:
        """2.3.1.1 Enter a Program / Data in the Memory Area."""
        segment = yield from self._hex("Segm_Adr", 4)
        offset = yield from self._hex("Ofst", 4)
        segment = self.segment = segment or 0
        offset = offset or 0

        data = self._read(segment, offset)
        above = ""
        self._show(self._mem_line(offset, data))
        self._abort_keeps_line = True

        while True:
            entered = yield from self._collect_byte(
                above, self._mem_line(offset, data)
            )
            if entered is None:
                # "In case at any point you do not want to change the content
                # of a memory location, then just press <CR> key." The manual
                # does not print this screen; showing the next location the
                # same way it was first shown is INFERRED.
                offset = (offset + 1) & 0xFFFF
                data = self._read(segment, offset)
                above = ""
                self._show(self._mem_line(offset, data))
                continue
            self._write(segment, offset, entered)
            old, written_at = data, offset
            offset = (offset + 1) & 0xFFFF
            data = self._read(segment, offset)
            above = self._mem_line(written_at, old, entered)
            self._show(above, self._mem_line(offset, data))

    def _collect_byte(self, above: str, current: str) -> Generator:
        """Gather up to two hex digits for a memory location, ending at <CR>.

        The digits are echoed onto the address line as they are typed, so
        "1000 XX" grows into "1000 XX B8" -- which is exactly the line 2.3.1.1
        prints once the <CR> lands. `above` is the line already sitting on top,
        if any, so a byte typed at the second address echoes on the second row.
        """
        buffer = ""

        def draw() -> None:
            line = f"{current} {buffer}" if buffer else current
            self._show(above, line) if above else self._show(line)

        while True:
            key = yield
            if key == CR:
                return int(buffer, 16) if buffer else None
            if key == BACKSPACE:
                buffer = buffer[:-1]
                draw()
            elif len(key) == 1 and key in _HEX_DIGITS and len(buffer) < 2:
                buffer += key
                draw()

    def _sub_mir_io(self) -> Generator:
        """2.3.1.2 Output a Byte on a Port Address / 2.3.1.3 Input From a Port."""
        direction = yield from self._choice(("Input", "Output"), keep=True)
        half = yield from self._choice(("L_Byte", "H_Byte"), keep=True)
        self.io_half = ("L_Byte", "H_Byte")[half]

        # 2.3.1.2 and 2.3.1.3 both show "H_Byte / Port_Adr": the byte-half
        # stays on the top line when Port_Adr appears.
        port = yield from self._hex("Port_Adr", 4, keep_line=self.io_half)
        port = port or 0

        if direction == 0:  # Input
            value = self.space.read_port(port)
            self._show(f"{port:04X}IN{value:02X}")
            while True:  # sit on the result until Esc, as the table does
                yield
        else:
            value = yield from self._hex("Data", 2)
            value = value or 0
            self.space.write_port(port, value)
            self._show(f"{value:02X}", f"{port:04X}OP{value:02X}")
            while True:
                yield

    def _sub_mir_register(self) -> Generator:
        """2.3.1.4 Examine / Modify a Register of 8086."""
        while True:
            name = yield from self._collect_register_name()
            shown = f"{name} {self._register(name):04X}"
            self._show(shown)
            value = yield from self._collect_word(shown)
            if value is not None:
                self._set_register(name, value)
            # "The system will again prompt with a message 'Name'."

    def _collect_register_name(self) -> Generator:
        """Two letters, no <CR> -- the manual shows "AX" producing the value."""
        self._show("Name")
        buffer = ""
        while True:
            key = yield
            if key == BACKSPACE:
                buffer = buffer[:-1]
                continue
            if len(key) != 1 or not key.isalpha():
                continue
            buffer = (buffer + key)[-2:]
            if buffer in _REGISTER_NAMES:
                return buffer

    def _collect_word(self, current: str = "") -> Generator:
        """A register value, echoed after the register's present contents."""
        buffer = ""

        def draw() -> None:
            if current:
                self._show(f"{current} {buffer}" if buffer else current)

        while True:
            key = yield
            if key == CR:
                return int(buffer, 16) if buffer else None
            if key == BACKSPACE:
                buffer = buffer[:-1]
                draw()
            elif len(key) == 1 and key in _HEX_DIGITS and len(buffer) < 4:
                buffer += key
                draw()

    def _register(self, name: str) -> int:
        from cpu import REG16, SEG

        if name == "IP":
            return self.cpu.ip
        if name in REG16:
            return self.cpu.regs[REG16.index(name)]
        return self.cpu.segs[SEG.index(name)]

    def _set_register(self, name: str, value: int) -> None:
        from cpu import REG16, SEG

        if name == "IP":
            self.cpu.ip = value & 0xFFFF
        elif name in REG16:
            self.cpu.regs[REG16.index(name)] = value & 0xFFFF
        else:
            self.cpu.segs[SEG.index(name)] = value & 0xFFFF

    # =====================================================================
    # M -- Move: Block, Constant (2.3.2)
    # =====================================================================

    def _cmd_move(self) -> Generator:
        yield from self._confirm("Move?")
        which = yield from self._choice(("Block", "Constant"))
        if which == 0:
            yield from self._move_block()
        else:
            yield from self._move_constant()

    def _move_block(self) -> Generator:
        """2.3.2.1 Move a Block of memory from one location to another."""
        segment = yield from self._hex("Segm_Adr", 4)
        start = yield from self._hex("Strt", 4)
        end = yield from self._hex("End", 4)
        dst_segment = yield from self._hex("Dst_Segm", 4)
        destination = yield from self._hex("Dstn", 4)
        mode = yield from self._choice(("Even", "Odd", "Normal"))

        self.segment = dst_segment or 0
        self._show("Wait")
        for step, offset in enumerate(range(start or 0, (end or 0) + 1)):
            if mode == 0 and offset % 2:      # Even
                continue
            if mode == 1 and not offset % 2:  # Odd
                continue
            value = self._read(segment or 0, offset)
            self._write(dst_segment or 0, (destination or 0) + step, value)
        self._show("Wait", "Done")

    def _move_constant(self) -> Generator:
        """2.3.2.2 Move a Constant Data Byte in a Block of memory."""
        byte = yield from self._hex("Byte", 2)
        segment = yield from self._hex("Segm_Adr", 4)
        start = yield from self._hex("Strt", 4)
        end = yield from self._hex("End", 4)

        self.segment = segment or 0
        self._show("Wait")
        for offset in range(start or 0, (end or 0) + 1):
            self._write(segment or 0, offset, byte or 0)
        self._show("Wait", "Done")

    # =====================================================================
    # C -- Compare: Block, Constant, Master (2.3.3)
    # =====================================================================

    def _cmd_compare(self) -> Generator:
        yield from self._confirm("Compare?")
        which = yield from self._choice(("Block", "Constant", "Master"))
        if which == 0:
            yield from self._compare_block()
        elif which == 1:
            yield from self._compare_constant()
        else:
            # 2.3.3 item 3: "This command is use full for Optional Eprom
            # Programmer". No programmer is fitted, and the manual prints no
            # example, so there is nothing to imitate.
            self.last_error = (
                "Compare Master needs the optional EPROM programmer, "
                "which this kit does not have"
            )
            self._show(IDLE_PROMPT)
            return

    def _compare_block(self) -> Generator:
        """2.3.3.1 Compare two Blocks of Memory."""
        segment = yield from self._hex("Segm_Adr", 4)
        start = yield from self._hex("Strt", 4)
        end = yield from self._hex("End", 4)
        dst_segment = yield from self._hex("Dst_Segm", 4)
        destination = yield from self._hex("Dstn", 4)

        self._show("Wait")
        mismatches = []
        for step, offset in enumerate(range(start or 0, (end or 0) + 1)):
            here = self._read(segment or 0, offset)
            there_offset = (destination or 0) + step
            there = self._read(dst_segment or 0, there_offset)
            if here != there:
                mismatches.append((there_offset, there))
        yield from self._report(mismatches)

    def _compare_constant(self) -> Generator:
        """2.3.3.2 Compare a Block of memory with a constant Data Byte."""
        byte = yield from self._hex("Byte", 2)
        segment = yield from self._hex("Segm_Adr", 4)
        start = yield from self._hex("Strt", 4)
        end = yield from self._hex("End", 4)

        self._show("Wait")
        mismatches = [
            (offset, self._read(segment or 0, offset))
            for offset in range(start or 0, (end or 0) + 1)
            if self._read(segment or 0, offset) != (byte or 0)
        ]
        yield from self._report(mismatches)

    def _report(self, mismatches) -> Generator:
        """Walk the discrepancies, one per <CR>, then "Done".

        2.3.3.1: "the address where they are not same is displayed with the
        content of the second Block at that location. On Pressing <CR> again,
        the next location ... if there is no other location of discrepancy,
        then the system displays a message 'Done'." The top line stays "Wait"
        throughout, as 2.3.3.2's second example shows.
        """
        for address, value in mismatches:
            self._show("Wait", f"{address:04X} {value:02X}")
            while True:
                key = yield
                if key == CR:
                    break
        self._show("Wait", "Done")

    # =====================================================================
    # J -- Mem_Tst: Memory Test (2.3.4)
    # =====================================================================

    def _cmd_mem_tst(self) -> Generator:
        """2.3.4. "The test is destructive in nature in the sense that it
        overwrites on the existing data."""
        yield from self._confirm("Mem_Tst?")
        yield from self._confirm("Sure?")
        segment = yield from self._hex("Segm_Adr", 4)
        start = yield from self._hex("Strt", 4)
        end = yield from self._hex("End", 4)

        self.segment = segment or 0
        for offset in range(start or 0, (end or 0) + 1):
            if not self._test_location(segment or 0, offset):
                # The manual only ever prints "Done"; showing the location
                # that failed, in the same form Sub_MIR uses, is INFERRED.
                self._show(f"{offset:04X} {self._read(segment or 0, offset):02X}")
                return
        self._show("Done")

    def _test_location(self, segment: int, offset: int) -> bool:
        """Write a pattern and read it back, then put the byte back."""
        original = self._read(segment, offset)
        try:
            for pattern in (0xAA, 0x55, 0x00, 0xFF):
                self._write(segment, offset, pattern)
                if self._read(segment, offset) != pattern:
                    return False
            self._write(segment, offset, original)
        except MemoryAccessError:
            return False
        return True

    # =====================================================================
    # G -- Go To: Burst, Sing_Stp, Break_Pt (2.3.6)
    # =====================================================================

    # =====================================================================
    # E -- Ex_Mon: Expand Monitor (2.3.5, Chapter 4)
    # =====================================================================

    def _cmd_ex_mon(self) -> Generator:
        """The line assembler, driven from the LCD instead of a serial line.

        2.3.5: press E, the kit asks "Ex_Mon?", and <CR> opens the session
        with "a '-' ... in the next line". From there whole lines are typed --
        "A1000:1000" to start assembling, then one instruction per line -- so
        this is the one place the kit takes text rather than single keys.
        Characters accumulate on the bottom row of the LCD until <CR> submits
        the line; assembler.py does the rest and hands back the next address,
        which becomes the prompt.

        Leaving: a blank <CR> ends the assembly and returns to "-", a second
        blank <CR> at "-" leaves Ex_Mon, and "Q" does the same from anywhere
        at the "-" prompt (4.3.7).
        """
        yield from self._confirm(ENTER_PROMPT)

        session = ExpandedMonitor(self.cpu)
        session.feed_line("E")
        session.feed_line("")            # <CR> -- "a '-' is displayed"
        self._show(session.prompt)

        typed = ""
        blank_lines = 0
        while True:
            key = yield

            if key == CR:
                line, typed = typed, ""
                if not line and not session.assembling:
                    # At "-" a bare <CR> does nothing the first time; a second
                    # one leaves the Expanded Monitor.
                    blank_lines += 1
                    if blank_lines >= 2:
                        self._show(IDLE_PROMPT)
                        return
                    self._show(session.prompt)
                    continue
                blank_lines = 0
                session.feed_line(line)
                if not session.open:      # Q
                    self._show(IDLE_PROMPT)
                    return
                self._show(session.prompt)
                continue

            if key == BACKSPACE:
                typed = typed[:-1]
                self._show(session.prompt, typed)
                continue
            if key == SPACE:
                character = " "
            elif len(key) == 1 and key.isprintable():
                character = key
            else:
                continue
            if len(typed) < Console.WIDTH:
                typed += character
            self._show(session.prompt, typed)

    def _cmd_go_to(self) -> Generator:
        yield from self._confirm("GoTo?")
        which = yield from self._choice(("Burst", "Sing_Stp", "Break_Pt"))
        if which == 0:
            yield from self._go_burst()
        elif which == 1:
            yield from self._go_single_step()
        else:
            yield from self._go_break_point()

    def _go_burst(self) -> Generator:
        """2.3.6.1 Go To - Burst: execute a program in full speed mode.

        Runs until the program stops itself: HLT, INT 3 (the manual's own
        breakpoint), or one of Chapter 7's return-to-command-mode calls.
        """
        segment = yield from self._hex("Segm_Adr", 4)
        offset = yield from self._hex("Ofst", 4)
        self.cpu.set_cs_ip(segment or 0, offset or 0)
        self._show("Wait")
        self._execute()
        self._show("Wait", IDLE_PROMPT)

    def _execute(self, limit: Optional[int] = None) -> None:
        """Run to a stop, turning a runaway program into a message.

        The manual has nothing to say about a program that never halts; the
        alternative to catching it here is hanging the window, so this is
        INFERRED.
        """
        try:
            self.cpu.run(max_steps=limit)
        except CPUError as error:
            self.last_error = str(error)
            self.cpu.halt(str(error))

    def _go_single_step(self) -> Generator:
        """2.3.6.2 Go To - Step.

        "The program will execute one instruction and stop at the address of
        the 2nd instruction with the OP code of the instruction displayed."
        """
        segment = yield from self._hex("Segm_Adr", 4)
        offset = yield from self._hex("Ofst", 4)
        self.cpu.set_cs_ip(segment or 0, offset or 0)

        while True:
            self.cpu.step()
            if self.cpu.halted:
                self._show(IDLE_PROMPT)
                return
            self._show(self._mem_line(self.cpu.ip, self._read(self.cpu.cs, self.cpu.ip)))
            while True:
                key = yield
                if key == CR:
                    break

    def _go_break_point(self) -> Generator:
        """2.3.6.3 Go To - Break_Pt.

        "Count ie number of times the program should come across the break
        address before it stops." The program stops at the break address with
        the count on the top line and "wait" below.
        """
        segment = yield from self._hex("Segm_Adr", 4)
        start = yield from self._hex("Strt", 4)
        end = yield from self._hex("End", 4)
        count = yield from self._hex("Count", 4)

        self.cpu.set_cs_ip(segment or 0, start or 0)
        remaining = count if count else 1
        self._show(f"{count or 1:04X}")
        steps = 0
        while not self.cpu.halted:
            if steps >= self.cpu.RUN_LIMIT:
                self.last_error = (
                    f"break point {end or 0:04X} was not reached in "
                    f"{steps} instructions"
                )
                break
            self.cpu.step()
            steps += 1
            if self.cpu.ip == (end or 0):
                remaining -= 1
                if remaining == 0:
                    break
        self._show(f"{count or 1:04X}", "Wait")

    # =====================================================================
    # Chapter 7 -- the monitor's own software interrupts, A0H-BFH
    # =====================================================================

    def service_interrupt(self, cpu: CPU, vector: int) -> bool:
        """cpu.int_handler: perform a kit OS call.

        Returns True when this call was the monitor's business. Returning
        False sends the CPU back to the real vector table, which is what
        should happen for a genuine hardware interrupt.

        These are not opcodes. cpu.py decodes the INT instruction and then
        asks here; the A0H-BFH block never reaches the CPU's execute tables.
        """
        if vector == kit.BREAKPOINT:
            # The manual's programs end with INT 3 to hand control back.
            cpu.halt("INT 3 breakpoint")
            return True
        if not kit.is_kit_call(vector):
            return False

        call = kit.CALLS.get(vector)
        if call is None:
            cpu.halt(f"INT {vector:02X}H is not a monitor call this kit defines")
            return True
        if not call.serviced:
            cpu.halt(f"INT {vector:02X}H ({call.name}) {call.why_not}")
            return True

        handler = getattr(self, f"_int_{vector:02X}")
        handler(cpu)
        return True

    def _sync_console(self) -> None:
        """Push the console's contents onto the LCD."""
        line1, line2 = self.console.lines()
        self._show(line1, line2)

    def _to_command_mode(self, cpu: CPU, keep_display: bool) -> None:
        """INT A3H / A4H: stop the program and go back to the command prompt.

        Chapter 7 words A3H as "displaying 'command='". The prompt the rest of
        the manual shows, and that monitor.py uses everywhere else, is
        "Cmd_Wrd=", so that is what appears.
        """
        if not keep_display:
            self.console.clear()
        self._sync_console()
        cpu.halt("INT A3H: returned to command mode")

    # -- console output ---------------------------------------------------

    def _int_A2(self, cpu: CPU) -> None:
        """DISPLAY ASCII CHARACTER: "Content of register DL is displayed"."""
        self.console.write_char(cpu.dl)
        self._sync_console()

    _int_A7 = _int_A2      # same call, driven at the K/D controller directly

    def _int_A9(self, cpu: CPU) -> None:
        """WRITE / WARD USART: the same byte, out of the 8251 instead."""
        self.space.write_port(0x9000, cpu.dl)

    def _int_AB(self, cpu: CPU) -> None:
        """CARRIAGE RETURN: "Sends only CR"."""
        self.console.carriage_return()
        self._sync_console()

    def _int_AC(self, cpu: CPU) -> None:
        """CARRIAGE RETURN WITH LINE FEED."""
        self.console.carriage_return()
        self.console.line_feed()
        self._sync_console()

    def _int_AE(self, cpu: CPU) -> None:
        """OUT HEX CODE: "Number in CX-DX ... AL = no. of digits to be output".

        CX is the high half and DX the low half of a 32-bit number; AL says
        how many of its hex digits to print, up to eight.
        """
        digits = max(1, min(8, cpu.al))
        number = (cpu.cx << 16) | cpu.dx
        self.console.write(f"{number:08X}"[-digits:])
        self._sync_console()

    def _int_AF(self, cpu: CPU) -> None:
        """DISPLAY STRING: DS:BX, ASCII, terminated by 03H."""
        self.console.write(self._string_at(cpu.ds, cpu.bx))
        self._sync_console()

    def _int_BA(self, cpu: CPU) -> None:
        """WRITE CHARACTER: "ASCII character in AL"."""
        self.console.write_char(cpu.al)
        self._sync_console()

    def _int_BD(self, cpu: CPU) -> None:
        """DISPLAY: CR and LF first, then the string at DS:BX."""
        self.console.carriage_return()
        self.console.line_feed()
        self.console.write(self._string_at(cpu.ds, cpu.bx))
        self._sync_console()

    def _int_B5(self, cpu: CPU) -> None:
        """SET CURSOR: the linear cursor position, from AL."""
        self.console.set_cursor(cpu.al)

    def _string_at(self, segment: int, offset: int) -> str:
        """An ASCII string ending in 03H, as INT AFH and INT BDH expect."""
        out = []
        for step in range(self.console.WIDTH * self.console.ROWS):
            code = self._read(segment, (offset + step) & 0xFFFF)
            if code == 0x03:
                break
            out.append(chr(code))
        return "".join(out)

    # -- control ----------------------------------------------------------

    def _int_A3(self, cpu: CPU) -> None:
        self._to_command_mode(cpu, keep_display=False)

    def _int_A4(self, cpu: CPU) -> None:
        self._to_command_mode(cpu, keep_display=True)

    def _int_A5(self, cpu: CPU) -> None:
        """SAVE REGISTERS: "Saves all registers and execute INT A3H
        internally"."""
        self.saved_registers = cpu.registers()
        self._to_command_mode(cpu, keep_display=False)

    def _int_AA(self, cpu: CPU) -> None:
        """DELAY: "CX * 17 + 144 states".

        Nothing here is clocked, so the delay is counted and skipped rather
        than waited out; the state count is recorded for anyone who cares.
        """
        self.last_delay_states = cpu.cx * 17 + 144

    # -- memory helpers the monitor offers programs -----------------------

    def _int_B0(self, cpu: CPU) -> None:
        """WRITE PROTECT: store AL at CX:SI, honouring the write protect bit."""
        if self.write_protected:
            return
        self._write(cpu.cx, cpu.si, cpu.al)

    def _int_B1(self, cpu: CPU) -> None:
        """MOVE DATA: fill DS:SI to DS:CX with the byte in AL.

        "It does not take care of write protect bit of Battery Back Up RAM."
        """
        for offset in range(cpu.si, cpu.cx + 1):
            self._write(cpu.ds, offset & 0xFFFF, cpu.al)

    def _int_BB(self, cpu: CPU) -> None:
        """WRITE ENABLE: "Sets PC7 bit of 8255 low"."""
        self.write_protected = False
        self.space.write_port(0x8004, self.space.read_port(0x8004) & 0x7F)

    def _int_BC(self, cpu: CPU) -> None:
        """WRITE DISABLE: "Sets PC7 bit of 8255 high again"."""
        self.write_protected = True
        self.space.write_port(0x8004, self.space.read_port(0x8004) | 0x80)

    def _int_BE(self, cpu: CPU) -> None:
        """STORE INTERRUPT: put CX:SI in the vector table for INT AL.

        "Stores in interrupt area in Scratch Pad RAM at 00000 onwards" -- that
        area is inside the monitor's own 4K, so this writes as the monitor.
        """
        table = (cpu.al & 0xFF) * 4
        self.space.write_word(table, cpu.si, monitor=True)
        self.space.write_word(table + 2, cpu.cx, monitor=True)

    def _int_BF(self, cpu: CPU) -> None:
        """READ BYTE: fetch the byte at CX:SI into AL."""
        cpu.al = self._read(cpu.cx, cpu.si)


#: The command letters of 2.2, and the state graph each one runs.
_COMMANDS: dict = {
    "S": Monitor._cmd_sub_mir,
    "M": Monitor._cmd_move,
    "C": Monitor._cmd_compare,
    "J": Monitor._cmd_mem_tst,
    "E": Monitor._cmd_ex_mon,
    "G": Monitor._cmd_go_to,
}
