"""ET-8086LCD simulator -- the window.

One window, no popups, no code editor. It is a picture of the kit: an LCD you
type at, a log of what the monitor has written to memory, a place for the
documentation, and the registers along the bottom.

    +-----------------------------------------------+
    |                +-------------+                |
    |                |  Sub_MIR?   |   <- the LCD,  |
    |                |             |      2 lines   |
    |                +-------------+                |
    +----------------------------+------------------+
    | 1000:1000  B8   MOV AX,...  |   documentation |
    | 1000:1001  34   ...         |   (next step)   |
    +----------------------------+------------------+
    | AX 0000  BX 0000  ...  IP 0000  FLAGS ....    |
    +-----------------------------------------------+

Everything the user does is a keystroke, exactly as on the real kit: the
command letters of the manual's 2.2 table (S M C J E G B T P U I), <Space> to
cycle a sub-command, <CR> to confirm, Esc to abort. There is deliberately no
input box and no Go/Step buttons -- G is a key, not a button.

All the behaviour lives in monitor.py, cpu.py and mapping.py; this file only
draws.
"""

from __future__ import annotations

import sys
from typing import List, Optional

from PySide6.QtCore import Qt, QRectF, QSize
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import mapping
from mapping import AddressSpace
from cpu import CPU
from monitor import Monitor
from docs_index import Card, load_cards, search

# --- palette --------------------------------------------------------------

PANEL_BG = "#15181c"
PANEL_EDGE = "#2a2f36"
TEXT_DIM = "#7e8894"
TEXT_BRIGHT = "#d6dde6"

LCD_BEZEL = QColor("#1d2b1f")
LCD_GLASS = QColor("#0d2a12")
LCD_UNLIT = QColor(90, 255, 130, 22)     # the pixels that are off
LCD_TEXT = QColor(150, 255, 170)
LCD_GLOW = QColor(90, 255, 130, 70)


def _mono(size: int, bold: bool = False) -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    for family in ("Cascadia Mono", "Consolas", "DejaVu Sans Mono"):
        if family in QFontDatabase.families():
            font = QFont(family)
            break
    font.setPointSize(size)
    font.setBold(bold)
    font.setStyleHint(QFont.Monospace)
    return font


# --- the LCD --------------------------------------------------------------


class LCDPanel(QWidget):
    """A 16x2 character LCD, drawn rather than composed of text widgets.

    It owns the keyboard: every key press goes straight to Monitor.feed_key,
    which is the only way anything happens in this program.

    Manual smoke test -- run `python main.py`, then:

      1. The LCD reads "ET-86LCD" and already has focus; no click needed.
      2. Click the LCD anyway (or the log, or anywhere in the window) -- focus
         returns here, so typing still reaches the monitor.
      3. Press S, <CR>, <CR>. The LCD reads "Segm_Adr".
      4. Type 1 2 3 4 slowly. The line grows one character per keystroke:

             Segm_Adr 1
             Segm_Adr 12
             Segm_Adr 123
             Segm_Adr 1234

         If the digits do not appear, the fault is in Monitor._hex's echo, not
         in this widget: keyPressEvent below calls self.update() after every
         key, and paintEvent re-reads monitor.display_lines() on every call,
         so anything the monitor changes is on screen by the next frame.
      5. Press <CR>; the line becomes "Ofst". Type 1000, <CR>; the LCD shows
         the location, e.g. "1000 00". Type B 8 -- it grows to "1000 00 B" then
         "1000 00 B8", which is the line 2.3.1.1 prints.
      6. Press Esc; the LCD reads "Cmd_Wrd=".
    """

    COLUMNS = 16
    ROWS = 2

    def __init__(self, monitor: Monitor, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.monitor = monitor
        self._on_key = None          # set by MainWindow to refresh the rest
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._font = _mono(24, bold=True)
        self._metrics_font = self._font

    # -- geometry ----------------------------------------------------------

    def _cell(self) -> tuple:
        metrics = self.fontMetrics()
        return metrics.horizontalAdvance("W") + 6, metrics.height() + 10

    def sizeHint(self) -> QSize:
        self.setFont(self._font)
        cell_w, cell_h = self._cell()
        return QSize(
            cell_w * self.COLUMNS + 56,
            cell_h * self.ROWS + 46,
        )

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    # -- keyboard ----------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Forward one keystroke to the monitor and redraw.

        Only the keys the kit has: the command letters and hex digits, plus
        <Space>, <CR> and Esc. Anything else is dropped, as it would be on a
        64-key membrane keyboard.
        """
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter):
            pressed = "<CR>"
        elif key == Qt.Key_Escape:
            pressed = "Esc"
        elif key == Qt.Key_Space:
            pressed = "<Space>"
        elif key in (Qt.Key_Backspace, Qt.Key_Delete):
            pressed = "<BS>"
        else:
            text = event.text().strip()
            if not text or len(text) != 1:
                super().keyPressEvent(event)
                return
            pressed = text.upper()

        self.monitor.feed_key(pressed)
        self.update()
        if self._on_key is not None:
            self._on_key()

    # -- painting ----------------------------------------------------------

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)

        # Bezel, then the glass inside it.
        bezel = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(bezel, 10, 10)
        painter.fillPath(path, LCD_BEZEL)
        painter.setPen(QPen(QColor("#31432f"), 1))
        painter.drawPath(path)

        glass = bezel.adjusted(14, 12, -14, -12)
        glass_path = QPainterPath()
        glass_path.addRoundedRect(glass, 4, 4)
        painter.fillPath(glass_path, LCD_GLASS)

        painter.setFont(self._font)
        cell_w, cell_h = self._cell()
        lines = list(self.monitor.display_lines())

        for row in range(self.ROWS):
            text = lines[row] if row < len(lines) else ""
            baseline = glass.top() + cell_h * row + cell_h * 0.75
            for column in range(self.COLUMNS):
                x = glass.left() + 6 + cell_w * column
                character = text[column] if column < len(text) else ""
                if not character or character == " ":
                    # An unlit cell still shows faintly, the way a real
                    # character LCD does.
                    painter.setPen(QPen(LCD_UNLIT, 1))
                    painter.drawText(x, baseline, "█")
                    continue
                painter.setPen(QPen(LCD_GLOW, 1))
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    painter.drawText(x + dx, baseline + dy, character)
                painter.setPen(QPen(LCD_TEXT, 1))
                painter.drawText(x, baseline, character)
        painter.end()


# --- the log --------------------------------------------------------------


class WriteLog(QTableWidget):
    """Every byte the monitor commits to memory, as it happens.

    Three columns, the way the manual writes an address: SEG:OFFSET, the byte,
    and what the disassembler makes of the instruction starting there.
    """

    MAX_ROWS = 5000

    def __init__(self, cpu: CPU, parent: Optional[QWidget] = None) -> None:
        super().__init__(0, 3, parent)
        self.cpu = cpu
        self.setHorizontalHeaderLabels(["Address", "Bytes", "Instruction"])
        self.verticalHeader().setVisible(False)
        self.setShowGrid(False)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setFocusPolicy(Qt.NoFocus)          # the LCD keeps the keyboard
        self.setFont(_mono(10))
        header = self.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.verticalHeader().setDefaultSectionSize(22)
        self._start: Optional[int] = None    # address the open row began at
        self._bytes: List[int] = []
        self._row: Optional[int] = None
        self.setStyleSheet(
            f"QTableWidget {{ background: {PANEL_BG}; color: {TEXT_BRIGHT};"
            f" border: 1px solid {PANEL_EDGE}; }}"
            f"QHeaderView::section {{ background: #1b1f25; color: {TEXT_DIM};"
            f" border: 0; border-bottom: 1px solid {PANEL_EDGE}; padding: 4px 8px; }}"
        )

    def mousePressEvent(self, event) -> None:
        """Clicking the log hands the keyboard back to the LCD.

        The table is NoFocus so a click cannot take focus, but the click may
        arrive while the docs search box holds it; this puts it back.
        """
        window = self.window()
        if hasattr(window, "lcd"):
            window.lcd.setFocus()
        super().mousePressEvent(event)

    def record(self, address: int, value: int, segment: int) -> None:
        """One committed byte.

        Bytes typed one at a time still belong to one instruction, so a write
        that continues the instruction the previous row started grows that row
        rather than adding another. Entering B8 34 12 at 1000:1000 leaves a
        single row, "1000:1000  B8 34 12  MOV AX,1234", filling in as it goes.
        """
        if self._continues_current(address):
            self._bytes.append(value)
        else:
            self._start = address
            self._bytes = [value]
            self._row = None

        text, length = self._disassemble(self._start)
        offset = (self._start - (segment << 4)) & 0xFFFF
        if mapping.physical(segment, offset) != self._start:
            segment, offset = 0x0000, self._start & 0xFFFF

        columns = (
            f"{segment:04X}:{offset:04X}",
            " ".join(f"{byte:02X}" for byte in self._bytes),
            text if len(self._bytes) >= length else "",
        )
        if self._row is None:
            self._row = self._append(*columns)
        else:
            self._update(self._row, *columns)

        if len(self._bytes) >= length:
            self._start = None      # instruction complete; the next byte starts a row

    def clear_rows(self) -> None:
        """Empty the log. Memory is untouched -- this is only the record."""
        self.setRowCount(0)
        self._start = None
        self._bytes = []
        self._row = None

    def _continues_current(self, address: int) -> bool:
        if self._start is None or self._row is None:
            return False
        if address != self._start + len(self._bytes):
            return False
        return len(self._bytes) < self._disassemble(self._start)[1]

    def _disassemble(self, address: int) -> tuple:
        try:
            return self.cpu.disassemble_one(address)
        except Exception:            # a log row must never take the app down
            return "", 1

    def _append(self, *columns: str) -> int:
        if self.rowCount() >= self.MAX_ROWS:
            self.removeRow(0)
        row = self.rowCount()
        self.insertRow(row)
        for index in range(3):
            self.setItem(row, index, QTableWidgetItem(""))
        self._update(row, *columns)
        self.scrollToBottom()
        return row

    def _update(self, row: int, *columns: str) -> None:
        for index, text in enumerate(columns):
            item = self.item(row, index)
            item.setText(text)
            if index < 2:
                item.setForeground(QColor("#8fd0ff"))


# --- the registers --------------------------------------------------------

REGISTER_ORDER = ("AX", "BX", "CX", "DX", "SP", "BP", "SI", "DI", "IP")
FLAG_LETTERS = ("O", "D", "I", "T", "S", "Z", "A", "P", "C")


class RegisterBar(QFrame):
    """The 8086's state along the bottom, refreshed after every keystroke."""

    def __init__(self, cpu: CPU, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.cpu = cpu
        self.setStyleSheet(
            f"QFrame {{ background: {PANEL_BG}; border-top: 1px solid {PANEL_EDGE}; }}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 7, 12, 7)
        layout.setSpacing(14)

        self._values = {}
        for name in REGISTER_ORDER:
            layout.addWidget(self._label(name, TEXT_DIM, bold=True))
            value = self._label("0000", TEXT_BRIGHT)
            self._values[name] = value
            layout.addWidget(value)

        layout.addSpacing(10)
        layout.addWidget(self._label("FLAGS", TEXT_DIM, bold=True))
        self._flags = {}
        for letter in FLAG_LETTERS:
            label = self._label(letter, "#3d444c", bold=True)
            self._flags[letter] = label
            layout.addWidget(label)
        layout.addStretch(1)

    def _label(self, text: str, colour: str, bold: bool = False) -> QLabel:
        label = QLabel(text)
        label.setFont(_mono(10, bold))
        label.setStyleSheet(f"color: {colour}; border: 0;")
        return label

    def refresh(self) -> None:
        state = self.cpu.registers()
        for name, label in self._values.items():
            label.setText(f"{state[name]:04X}")
        lit = set(self.cpu.flags_text())
        for letter, label in self._flags.items():
            on = letter in lit
            label.setStyleSheet(
                f"color: {'#7dff9c' if on else '#3d444c'}; border: 0;"
            )


# --- the window -----------------------------------------------------------


class SearchBox(QLineEdit):
    """The docs search field. Esc clears it and returns focus to the LCD."""

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key_Escape:
            self.clear()
            window = self.window()
            if hasattr(window, "lcd"):
                window.lcd.setFocus()
            return
        super().keyPressEvent(event)


class ResetKey(QPushButton):
    """The kit's RESET key.

    The only button in the window, and it is a button because it is one on the
    kit -- RESET is not a monitor command letter, it is a key wired to the
    8086. Everything in the manual's 2.2 table (S, M, C, J, E, G, ...) stays a
    keystroke.

    It stops whatever is running and returns the LCD to its banner. Memory and
    registers are left alone, so a program that has been assembled is still in
    RAM afterwards and can be run again with G.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("RESET", parent)
        self.setFocusPolicy(Qt.NoFocus)      # the LCD keeps the keyboard
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(78, 30)
        self.setFont(_mono(9, bold=True))
        self.setToolTip(
            "RESET -- stop the program and return to the banner.\n"
            "Memory and registers are left as they are."
        )
        self.setStyleSheet(
            "QPushButton {"
            "  background: #2a1b1b; color: #e0a0a0;"
            "  border: 1px solid #5a3030; border-radius: 4px;"
            "  padding: 5px 10px; }"
            "QPushButton:hover { background: #3a2323; color: #ffc0c0; }"
            "QPushButton:pressed { background: #1d1212; }"
        )


class DocsCard(QFrame):
    """One entry from docs.md: a monitor command or an instruction."""

    def __init__(self, card: Card, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.card = card
        self.setStyleSheet(
            f"QFrame {{ background: #191d23; border: 1px solid {PANEL_EDGE};"
            f" border-radius: 4px; }}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 9)
        layout.setSpacing(3)

        heading = QHBoxLayout()
        heading.setSpacing(8)
        title = QLabel(card.title)
        title.setFont(_mono(11, bold=True))
        title.setStyleSheet("color: #9fe6b5; border: 0;")
        heading.addWidget(title)
        heading.addStretch(1)
        if not card.implemented:
            # Say so plainly rather than listing something the kit cannot run.
            flag = QLabel("not implemented")
            flag.setFont(_mono(8))
            flag.setStyleSheet("color: #b8794a; border: 0;")
            heading.addWidget(flag)
        layout.addLayout(heading)

        if card.category:
            category = QLabel(card.category)
            category.setFont(_mono(8))
            category.setStyleSheet(f"color: {TEXT_DIM}; border: 0;")
            layout.addWidget(category)

        if card.body:
            body = QLabel(card.body)
            body.setFont(_mono(9))
            body.setWordWrap(True)
            body.setStyleSheet(f"color: {TEXT_BRIGHT}; border: 0;")
            layout.addWidget(body)

        for bullet in card.bullets:
            item = QLabel(f"• {bullet}")
            item.setFont(_mono(9))
            item.setWordWrap(True)
            item.setStyleSheet("color: #aab4c0; border: 0;")
            layout.addWidget(item)

        note = card.fields.get("Note")
        if note:
            label = QLabel(note)
            label.setFont(_mono(8))
            label.setWordWrap(True)
            label.setStyleSheet("color: #8b93a0; border: 0;")
            layout.addWidget(label)


class DocsSidebar(QFrame):
    """Search box on top, the cards of docs.md scrolling underneath.

    Filtering happens as the user types. This is the one place in the window
    with a text field: it is documentation, not kit input, and the LCD takes
    the keyboard straight back when the box is cleared or Esc is pressed.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(300)
        self.setStyleSheet(
            f"QFrame {{ background: {PANEL_BG};"
            f" border: 1px solid {PANEL_EDGE}; }}"
        )
        self.cards = load_cards()
        self._widgets: List[DocsCard] = []
        self._by_card: dict = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self.search = SearchBox()
        self.search.setPlaceholderText("Search  (MOV, jump, Sub_MIR)")
        self.search.setFont(_mono(10))
        self.search.setStyleSheet(
            f"QLineEdit {{ background: #0f1216; color: {TEXT_BRIGHT};"
            f" border: 1px solid {PANEL_EDGE}; border-radius: 3px;"
            f" padding: 5px 7px; }}"
        )
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)

        self.count = QLabel()
        self.count.setFont(_mono(8))
        self.count.setStyleSheet(f"color: {TEXT_DIM}; border: 0;")
        layout.addWidget(self.count)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("background: transparent; border: 0;")
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        self._list = QVBoxLayout(inner)
        self._list.setContentsMargins(0, 0, 6, 0)
        self._list.setSpacing(7)
        self._list.addStretch(1)
        self.scroll.setWidget(inner)
        layout.addWidget(self.scroll, 1)

        self._build()
        self._filter("")

    def _build(self) -> None:
        for card in self.cards:
            widget = DocsCard(card)
            self._widgets.append(widget)
            self._by_card[id(card)] = widget
            self._list.insertWidget(self._list.count() - 1, widget)

    def _filter(self, query: str) -> None:
        """Show the cards that match, best match first.

        Typing "mov" should put MOV at the top rather than the M (Move)
        command that merely contains the letters, so the matches are ordered
        by search()'s ranking and the widgets are moved to suit.
        """
        matches = search(self.cards, query)
        for position, card in enumerate(matches):
            self._list.insertWidget(position, self._by_card[id(card)])

        wanted = set(id(card) for card in matches)
        for widget in self._widgets:
            widget.setVisible(id(widget.card) in wanted)

        total = len(self.cards)
        shown = len(matches)
        self.count.setText(
            f"{total} entries" if shown == total else f"{shown} of {total}"
        )
        self.scroll.verticalScrollBar().setValue(0)


class MainWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("ET-8086LCD Simulator")
        self.setStyleSheet("background: #0f1114;")
        self.resize(1080, 720)

        self.space = AddressSpace()
        self.cpu = CPU(self.space)
        self.monitor = Monitor(self.cpu)

        self.lcd = LCDPanel(self.monitor)
        self.reset_key = ResetKey()
        self.log = WriteLog(self.cpu)
        self.registers = RegisterBar(self.cpu)
        self.docs = DocsSidebar()

        # Every committed byte lands in the log, wherever it came from --
        # a Sub_MIR entry, a Move, or a running program's own stores.
        self.space.on_write = self._on_memory_write

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # The LCD sits centred, with the RESET key beside it the way it sits
        # beside the display on the board.
        top = QHBoxLayout()
        top.setContentsMargins(0, 22, 0, 18)
        top.addStretch(1)
        top.addWidget(self.lcd)
        top.addSpacing(18)
        top.addWidget(self.reset_key, 0, Qt.AlignBottom)
        top.addStretch(1)
        outer.addLayout(top)

        middle = QHBoxLayout()
        middle.setContentsMargins(14, 0, 14, 12)
        middle.setSpacing(12)
        middle.addWidget(self.log, 1)
        middle.addWidget(self.docs)
        outer.addLayout(middle, 1)

        outer.addWidget(self.registers)

        self.lcd._on_key = self._after_key
        self.reset_key.clicked.connect(self._on_reset)
        self.registers.refresh()
        self.lcd.setFocus()

    def _on_memory_write(self, address: int, value: int) -> None:
        self.log.record(address, value, self._segment_for(address))

    def _segment_for(self, address: int) -> int:
        """Show a write under the segment it most likely belongs to.

        The segment the user typed at Segm_Adr comes first; failing that, a
        running program's DS and then CS. Whichever is chosen has to actually
        reach the address with a 16-bit offset.
        """
        for segment in (self.monitor.segment, self.cpu.ds, self.cpu.cs):
            offset = (address - (segment << 4))
            if 0 <= offset <= 0xFFFF:
                return segment
        return 0x0000

    def _on_reset(self) -> None:
        """RESET: stop, clear the log, keep memory and registers."""
        self.monitor.reset()
        self.log.clear_rows()
        self.lcd.update()
        self.registers.refresh()
        self.lcd.setFocus()      # the keyboard goes straight back to the LCD

    def _after_key(self) -> None:
        """Registers are live, so a Go To shows its result the moment it ends."""
        self.registers.refresh()

    def mousePressEvent(self, event) -> None:
        self.lcd.setFocus()      # the keyboard always belongs to the LCD
        super().mousePressEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("ET-8086LCD Simulator")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
