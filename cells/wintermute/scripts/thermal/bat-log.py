#!/usr/bin/env python3
"""Where the battery pack's temperature may sit in EC RAM: every word that reads as one. Writes the EC's battery select byte. Root.

    bat-log.py once
    bat-log.py log <file> [seconds]

    once   the battery block and every candidate word, on stdout
    log    all 256 bytes of EC RAM every 10 s into <file>, until Ctrl-C or
           for [seconds] (default 900); <file> must not exist

A candidate is a little-endian word of 2900..3400 at any offset: the range a
smart battery's temperature (0.1 K) has between 17 and 67 degrees C. Which
offset holds it, if any, is not known: the one that follows the pack as it
warms is the answer, and this tool has no run on record.

A log line is the seconds since the start and the 256 bytes in hex.

Reads the board file and EC RAM through ec_sys. Writes the battery select
byte before every read, as the ACPI battery methods do, and <file>; loads
ec_sys with write_support=1 and reloads it if it was loaded without.
"""
import os
import sys
import time

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import ecmailbox  # noqa: E402
import ecram  # noqa: E402

TOOL = "bat-log"
STEP_S = 10
DEFAULT_S = 900
SETTLE_S = 0.1
DECI_K = (2900, 3400)


def read(ram, bat):
    ram.wr(bat["select"], bat["pack"])
    time.sleep(SETTLE_S)
    return ram.dump()


def candidates(d):
    out = []
    for o in range(len(d) - 1):
        w = d[o] | d[o + 1] << 8
        if DECI_K[0] <= w <= DECI_K[1]:
            out.append(f"{o:#04x} = {w} ({(w - 2731) / 10:.1f} C)")
    return out


def log(ram, bat, path, secs):
    n, t0 = 0, time.monotonic()
    with open(path, "x") as f:
        if "SUDO_UID" in os.environ:
            os.chown(path, int(os.environ["SUDO_UID"]), int(os.environ.get("SUDO_GID", -1)))
        try:
            while True:
                f.write(f"{int(time.monotonic() - t0)} {read(ram, bat).hex()}\n")
                f.flush()
                n += 1
                if n * STEP_S > secs:
                    break
                time.sleep(max(0.0, t0 + n * STEP_S - time.monotonic()))
        except KeyboardInterrupt:
            pass
        except OSError as e:
            raise ecmailbox.Stopped(f"{e}; {n} samples stay in {path}") from None
    return n


def main():
    a = sys.argv[1:]
    out, secs = None, DEFAULT_S
    if a[:1] == ["log"] and len(a) in (2, 3):
        out = a[1]
        if len(a) == 3:
            if not a[2].isdigit() or not int(a[2]):
                board.usage(__doc__)
            secs = int(a[2])
    elif a != ["once"]:
        board.usage(__doc__)
    b = board.load(TOOL)
    bat = b["ec"]["battery"]
    if os.geteuid():
        sys.exit(f"{TOOL}: not started, EC RAM through ec_sys needs root; run it under sudo --preserve-env=BOARD")
    board.dmi_ok(TOOL, b)
    if out and (os.path.exists(out) or not os.path.isdir(os.path.dirname(os.path.abspath(out)))):
        sys.exit(f"{TOOL}: not started, {out} exists or its directory does not")

    try:
        ecram.writable()
        ram = ecram.Ram()
        if out:
            n = log(ram, bat, out, secs)
            print(f"{TOOL}: done, {n} samples in {out}")
            return
        d = read(ram, bat)
        lo, hi = bat["block"]
        print(f"block {lo:#04x}..{hi - 1:#04x}: {d[lo:hi].hex(' ')}")
        print("candidates: " + (", ".join(candidates(d)) or "none"))
    except (ecmailbox.Stopped, OSError) as e:
        print(f"{TOOL}: STOPPED: {e}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
