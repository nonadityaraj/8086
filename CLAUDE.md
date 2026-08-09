# ET-8086LCD Simulator

## Goal
Desktop simulator of the Excel Technologies ET-8086LCD trainer kit — NOT a generic
8086 emulator, NOT a code editor. Must replicate the exact monitor program behavior
described in 8086_Lab_Manual_compressed.pdf: single-letter command keys, LCD-style
two-line prompt/response display, state-machine-driven data entry.

## Stack
Python 3.11+, PySide6. Single window, no popups.

## Ground truth
8086_Lab_Manual_compressed.pdf is authoritative. Chapter 2 = command state machines
(follow prompt sequences EXACTLY, including exact prompt text like "Segm_Adr", "Ofst",
"Strt", "End", "Dst_Segm", "Dstn"). Chapter 5 = memory/IO map. Chapter 7 = monitor
interrupts (these are kit OS calls, NOT real 8086 opcodes — don't put them in the
CPU decoder). Annexure-A = real 8086 instruction set for docs.md and the assembler.

## Memory map (authoritative)
- 00000-0FFFF: scratch RAM. Monitor uses 0000-0FFF internally — refuse user writes there.
- 10000-2FFFF: battery-backed RAM — user program space. Manual's examples default to 1000:1000.
- E0000-FFFFF: ROM (monitor + assembler/disassembler)

## Conventions
- cpu.py: zero UI dependencies, pure Python, pytest-testable
- mapping.py: single source of truth for memory + I/O address decode
- Every state machine transition matches a literal example in the manual — use those
  examples (e.g. section 2.3.1.1, 2.3.2.1, 2.3.6.1) as test cases, not invented ones.