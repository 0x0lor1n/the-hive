#!/usr/bin/env python3
"""An EC image opened for reading its code: the body at its load address, a Thumb decoder, the tables.

    img = ecimage.Image("<tool>", "<image>")    an EC region slice or a full dump

Imported by the tools of this directory and by one-off queries; no command
line. Every address is a VA; the landmarks come from [ec.re] of the board file.

Reads the image and the board file. Writes nothing.
"""
import bisect
import os
import struct
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "lib"))
import board  # noqa: E402

try:
    from capstone import CS_ARCH_ARM, CS_MODE_MCLASS, CS_MODE_THUMB, Cs
except ImportError:
    Cs = None

FULL = 16 << 20


class Image:
    def __init__(self, tool, path):
        self.tool, self.board = tool, board.load(tool)
        ec = self.board["ec"]
        if Cs is None:
            sys.exit(f"{tool}: not started, this python3 has no capstone module; the devshell's has")
        try:
            with open(path, "rb") as f:
                d = f.read()
        except OSError as e:
            sys.exit(f"{tool}: not started, {path}: {e.strerror}")
        if len(d) not in (FULL, ec["size"]):
            sys.exit(f"{tool}: not started, {path} is {len(d):#x} bytes, "
                     f"neither a full dump nor an EC region slice ({ec['size']:#x})")
        o = ec["region"] if len(d) == FULL else 0
        board.header_ok(tool, self.board, d, o, path)
        self.off, self.base, self.re = ec["body"][0], ec["load_va"], ec["re"]
        # Up to the last programmed byte: the digested body, what follows it, and the EC's own banks.
        self.b = d[o + self.off:o + ec["size"]].rstrip(b"\xff")
        self.end = self.base + len(self.b)
        self.body_end = self.base + ec["body"][1] - self.off
        self._ins = self._starts = None

    def u16(self, va):
        return struct.unpack_from("<H", self.b, va - self.base)[0]

    def u32(self, va):
        return struct.unpack_from("<I", self.b, va - self.base)[0]

    def need(self, va):
        if not self.base <= va < self.end:
            sys.exit(f"{self.tool}: not started, {va:#x} is outside the image's {self.base:#x}..{self.end:#x}")
        return va

    def md(self, mclass=False):
        """A Thumb decoder; with mclass it knows mrs / msr, which otherwise come out as data."""
        m = Cs(CS_ARCH_ARM, CS_MODE_THUMB | (CS_MODE_MCLASS if mclass else 0))
        m.skipdata = True
        return m

    def literal(self, ins):
        """The word a pc-relative operand of ins addresses, or None."""
        if "[pc" not in ins.op_str:
            return None
        d = int(ins.op_str.split("#")[-1].rstrip("]"), 0) if "#" in ins.op_str else 0
        a = ((ins.address + 4) & ~3) + d - self.base
        return struct.unpack_from("<I", self.b, a)[0] if 0 <= a <= len(self.b) - 4 else None

    def lits(self, value):
        """VAs of every word equal to value."""
        return [o + self.base for o in range(0, len(self.b) - 3, 2) if struct.unpack_from("<I", self.b, o)[0] == value]

    def lit_users(self, va):
        """VAs of the 16-bit `ldr rX, [pc, #imm]` that load the literal at va."""
        out = []
        for a in range(max(self.base, va - 1024) & ~1, va, 2):
            w = self.u16(a)
            if w & 0xF800 == 0x4800 and ((a + 4) & ~3) + (w & 0xFF) * 4 == va:
                out.append(a)
        return out

    def func_start(self, va):
        """The nearest push {.., lr} at or before va, read off the bytes."""
        for a in range(va & ~1, self.base, -2):
            w = self.u16(a)
            if w & 0xFF00 == 0xB500 or (w == 0xE92D and self.u16(a + 2) & 0x4000):
                return a
        return None

    def listing(self):
        """(va, mnemonic, operands) of the whole image, decoded linearly once."""
        if self._ins is None:
            self._ins = [(i.address, i.mnemonic, i.op_str) for i in self.md(mclass=True).disasm(self.b, self.base)]
        return self._ins

    def starts(self):
        """VAs of every push of the listing, sorted."""
        if self._starts is None:
            self._starts = sorted({a for a, mn, _ in self.listing() if mn.startswith("push")})
        return self._starts

    def fn(self, va):
        """The last push of the listing at or before va."""
        s = self.starts()
        return s[max(bisect.bisect_right(s, va) - 1, 0)]

    def events(self):
        """{event number: (walker, table)} from the event table."""
        out, t = {}, self.re["event_table"]
        for ev in range(0x100):
            w = self.u32(t + 8 * ev)
            if not self.base <= w < self.re["code_end"]:
                break
            out[ev] = (w & ~1, self.u32(t + 8 * ev + 4))
        return out

    def event_of(self, slot):
        """(event number, walker, table) of the event whose handler list holds the word at slot, or None."""
        for ev, (w, t) in self.events().items():
            a = t
            for _ in range(64):
                if not self.base <= a < self.body_end:
                    break
                if a == slot:
                    return ev, w, t
                if self.u32(a) == 0:
                    break
                a += 4
        return None

    def commands(self):
        """(command, handler, flags) per entry of the host-command table, in table order."""
        out, a = [], self.re["cmd_table"]
        while True:
            h, flags, cmd = struct.unpack_from("<IHH", self.b, a - self.base)
            if not h:
                return out
            if not (self.base < h <= self.body_end and h & 1):
                sys.exit(f"{self.tool}: not started, the entry at {a:#x} is not a Thumb pointer: "
                         "the command table is not where the board file has it")
            out.append((cmd, h & ~1, flags))
            a += 8
