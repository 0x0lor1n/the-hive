#!/usr/bin/env python3
"""Keyboard illumination state in the EC and the two bits in front of it. `gate` and `token` write them. Root.

    ec-kbdlight.py [--lock <file>] [--timer <unit>] show
    ec-kbdlight.py [--lock <file>] [--timer <unit>] gate <0|1>
    ec-kbdlight.py [--lock <file>] [--timer <unit>] token <0|1>

    show    the gate bit, the token, the level and the state block
    gate    write the gate bit, then show
    token   set the token, then show

The gate is bit 1 of register 0x001 of the keyboard's ECE1117, behind the
EC's BC-Link. While it reads 1 the EC ignores the illumination key and
answers every illumination command with status 0xFF; such a command also
puts the EC's illumination state in RAM back to its defaults, level 0, so
`show` is not free of effect then. On the one board tried the bit read 1,
and read 1 again right after a write of 0. A BC-Link that does not answer
reads the same: gate 1 and token 0, as that board showed.

The token is property 0x676. A set stores the value in VBAT RAM and writes
bit 4 of ECE1117 register 0x006; a get answers the inverse of that bit, not
the stored value. It is not the gate.

Reads the board file and the mailbox. Writes the mailbox; `gate` the
register bit, `token` the VBAT field and its register bit.
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "lib"))
import board  # noqa: E402
import ecmailbox  # noqa: E402

TOOL = "ec-kbdlight"
REPLY = range(ecmailbox.STATUS, ecmailbox.STATUS + 15)
UNITS = {0x00: "s", 0x40: "min", 0x80: "h"}


def gate(mb, k):
    g = k["gate"]
    return mb.command(g["cmd"], [g["sub"], g["read"]], [ecmailbox.STATUS])[0]


def token(mb, k, op, val):
    """One property command with length 1; returns (status, data byte)."""
    pid = k["token"]["pid"]
    return mb.command(k["token"]["cmd"], [op, pid & 0xFF, pid >> 8, 0, 0, 1, val],
                      [ecmailbox.STATUS, ecmailbox.ARGS + 6])


def timeout(v):
    """A timeout byte as the EC decodes it: a count in the low six bits, the unit in the top two."""
    unit = UNITS.get(v & 0xC0)
    return f"{v & 0x3F} {unit}" if unit else "?"


def show(mb, k):
    """Prints the four reads; returns the gate bit and the token's value."""
    bit = gate(mb, k)
    print(f"gate: {bit:#04x} (1 = illumination commands and the key refused)")
    st, tok = token(mb, k, 0, 0)
    print(f"token {k['token']['pid']:#06x}: status {st:#04x} value {tok:#04x}")
    # A refused command answers zeros behind its status: they are no level and no state.
    r = mb.command(k["cmd"], [k["level"]], REPLY)
    print(f"level: status {r[0]:#04x}" + ("" if r[0] else f" level {r[2]}"))
    r = mb.command(k["cmd"], [k["state"]], REPLY)
    decoded = ""
    if not r[0]:
        word = r[2] | r[3] << 8
        level = k["mode_words"].index(word) if word in k["mode_words"] else "?"
        decoded = (f" mode word {word:#06x} (level {level}) triggers {r[4]:#04x} "
                   f"timeouts {timeout(r[5])} / {timeout(r[9])} stored byte {r[14]:#04x}")
    print(f"state: status {r[0]:#04x}{decoded}")
    print("state raw 0x11..0x1f: " + bytes(r).hex(" "))
    return bit, tok


def main():
    lock, timer, a = ecmailbox.options(__doc__, sys.argv[1:])
    if a != ["show"] and not (len(a) == 2 and a[0] in ("gate", "token") and a[1] in ("0", "1")):
        board.usage(__doc__)
    b = board.load(TOOL)
    k = b["ec"]["kbd"]
    want = int(a[1]) if len(a) == 2 else None

    with ecmailbox.session(TOOL, b, lock, timer) as mb:
        st = 0
        if a[0] == "gate":
            mb.command(k["gate"]["cmd"], [k["gate"]["sub"], want], [])
            print(f"gate written: {want}")
        elif a[0] == "token":
            st, _ = token(mb, k, 1, want)
            print(f"token set to {want}: status {st:#04x}")
        bit, tok = show(mb, k)
        if a[0] == "gate" and bit != want:
            raise ecmailbox.Stopped(f"the gate reads {bit:#04x} after the write of {want}")
        if a[0] == "token" and (st or tok != want):
            raise ecmailbox.Stopped(f"the set of {want} got status {st:#04x} and the token reads {tok:#04x}")
        if want is not None:
            print(f"{TOOL}: OK {a[0]} reads {want}")


if __name__ == "__main__":
    main()
