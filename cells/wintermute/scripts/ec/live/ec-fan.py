#!/usr/bin/env python3
"""Fan tach, a held rpm target and the EC thermal mode, over the EC host mailbox. Root.

    ec-fan [--lock <file>] [--timer <unit>] <what>

    rpm           tach, fan state and two raw registers of the fan block
    loop          whether the EC's own fan loop runs
    mode [name]   the thermal mode; with a name, set it first
    set <rpm>     EC fan loop off, hold <rpm> (0 stops the fan)
    auto          EC fan loop back on

After `set` nothing answers a rising temperature until `ec-fan auto`. A `set`
that fails turns the loop back on before it stops. The thermal mode lives in
the EC's VBAT RAM.

Reads the board file and the mailbox. Writes the mailbox: `set` and `auto` the
fan target and the loop switch, `mode <name>` the mode byte.
"""
import os
import sys
import time

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "lib"))
import board  # noqa: E402
import ecmailbox  # noqa: E402

TOOL = "ec-fan"
SETTLE_S = 3
REPLY = [ecmailbox.ARGS, ecmailbox.ARGS + 1]


def fan(mb, f, sub, *more):
    return mb.command(f["cmd"], [sub, 0, *more], REPLY)


def tach(mb, f):
    lo, hi = fan(mb, f, f["tach"])
    return lo | hi << 8


def loop(mb, f, on):
    mb.command(f["loop"]["cmd"], [f["loop"]["on" if on else "off"]], [])


def mode(mb, f):
    m = mb.command(f["mode"]["cmd"], [f["mode"]["get"]], [ecmailbox.STATUS])[0]
    known = m and m & m - 1 == 0 and m.bit_length() <= len(f["modes"])
    return f"mode {f['modes'][m.bit_length() - 1] if known else '?'} (raw {m:#04x})"


def hold(mb, f, rpm):
    """Loop off, target, tach after the settle; any failure asks for the loop back before it passes on."""
    try:
        loop(mb, f, False)
        if fan(mb, f, f["target"], f["explicit"], rpm & 0xFF, rpm >> 8) != [0, 0]:
            raise ecmailbox.Stopped(f"the EC refused the target {rpm}")
        time.sleep(SETTLE_S)
        return tach(mb, f)
    except BaseException as e:
        try:
            loop(mb, f, True)
            left = "EC fan loop back on"
        except (ecmailbox.Stopped, OSError):
            left = f"the EC did not take the loop-on either, run `{TOOL} auto`"
        if isinstance(e, ecmailbox.Stopped):
            raise ecmailbox.Stopped(f"{e}; {left}") from None
        print(f"{TOOL}: {left}", file=sys.stderr)
        raise


def main():
    lock, timer, a = ecmailbox.options(__doc__, sys.argv[1:])
    if not a:
        board.usage(__doc__)
    b = board.load(TOOL)
    f = b["ec"]["fan"]
    what, rest = a[0], a[1:]
    rpm = None
    if what in ("rpm", "loop", "auto"):
        ok = not rest
    elif what == "mode":
        ok = len(rest) <= 1 and all(r in f["modes"] for r in rest)
    elif what == "set" and len(rest) == 1:
        try:
            rpm = int(rest[0], 0)
        except ValueError:
            pass
        ok = rpm is not None
    else:
        ok = False
    if not ok:
        board.usage(__doc__)
    if rpm is not None:
        lo, hi = f["rpm"]
        if rpm and not lo <= rpm <= hi:
            sys.exit(f"{TOOL}: not started, {rpm} rpm is neither 0 nor {lo}..{hi}")

    with ecmailbox.session(TOOL, b, lock, timer) as mb:
        if what == "rpm":
            now, state, raw = tach(mb, f), fan(mb, f, f["state"])[0], fan(mb, f, f["raw"])
            print(f"rpm {now}  state {state}  raw ({raw[0]}, {raw[1]})")
        elif what == "loop":
            off = mb.command(f["loop"]["cmd"], [f["loop"]["state"]], [ecmailbox.STATUS])[0] & 2
            print(f"loop {'off' if off else 'on'}")
        elif what == "mode" and not rest:
            print(mode(mb, f))
        elif what == "mode":
            mb.command(f["mode"]["cmd"], [f["mode"]["set"], 1 << f["modes"].index(rest[0])], [])
            got = mode(mb, f)
            if not got.startswith(f"mode {rest[0]} "):
                raise ecmailbox.Stopped(f"asked for {rest[0]}, the EC reads back {got}")
            print(f"{TOOL}: OK {got}")
        elif what == "set":
            print(f"{TOOL}: OK target {rpm} rpm, tach {hold(mb, f, rpm)} after {SETTLE_S} s; "
                  f"the EC fan loop is off until `{TOOL} auto`")
        else:
            loop(mb, f, True)
            print(f"{TOOL}: OK EC fan loop on")


if __name__ == "__main__":
    main()
