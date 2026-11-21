"""The EC's fan block over the mailbox: the calls ec-fan and fan-log share.

Imported by the live tools; no command line. Sub-codes come from [ec.fan] of
the board file. Writes the mailbox only.
"""
import ecmailbox

REPLY = [ecmailbox.ARGS, ecmailbox.ARGS + 1]


def block(mb, f, sub, *more):
    """One fan block call: sub at 0x12, 0 at 0x13, then the caller's bytes; returns the two reply bytes."""
    return mb.command(f["cmd"], [sub, 0, *more], REPLY)


def tach(mb, f):
    lo, hi = block(mb, f, f["tach"])
    return lo | hi << 8


def rpm_line(mb, f):
    """Tach, fan state and the two raw registers, in the form the log readers parse."""
    now, state, raw = tach(mb, f), block(mb, f, f["state"])[0], block(mb, f, f["raw"])
    return f"rpm {now}  state {state}  raw ({raw[0]}, {raw[1]})"


def mode_line(mb, f):
    """The thermal mode by name, `?` for a mask that is not exactly one known mode."""
    m = mb.command(f["mode"]["cmd"], [f["mode"]["get"]], [ecmailbox.STATUS])[0]
    known = m and m & m - 1 == 0 and m.bit_length() <= len(f["modes"])
    return f"mode {f['modes'][m.bit_length() - 1] if known else '?'} (raw {m:#04x})"
