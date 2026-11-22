#!/usr/bin/env python3
"""The Thunderbolt controller's PCIE2TBT mailbox on its upstream port; `osup` sends OS_UP. Root.

    tbt-osup.py show
    tbt-osup.py osup

    show    the port's id, TBT2PCIE and PCIE2TBT
    osup    OS_UP with the valid bit to PCIE2TBT, up to 5 s for an answer
            in TBT2PCIE, then PCIE2TBT back to 0

The vendor firmware sends OS_UP from ACPI at every boot and wake. Without it
the controller's connection manager stays in its pre-boot mode: a dock
plugged in later is listed by the Thunderbolt driver as authorised and gets
no PCIe tunnel. This cell's dtbt patch sends it from ACPI too; the probe is
the same send for a build without the patch.

An answer is the done bit, or the command echoed in bits 7:1 of TBT2PCIE.
On the one recorded run on an Alpine Ridge no done bit came in 5 s, the echo
was read after PCIE2TBT went back to 0, and a dock plugged in afterwards got
its tunnel.

Reads the board file and the upstream port's config space. `osup` writes
PCIE2TBT twice: the command, then 0.
"""
import os
import sys
import time

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import pcibus  # noqa: E402

TOOL = "tbt-osup"
TBT2PCIE, PCIE2TBT = 0x548, 0x54C
DONE, VALID, OS_UP = 1, 1, 6
POLLS, POLL_S = 100, 0.05
CLEAR_S = 0.2


def answer(s):
    if s & DONE:
        return "done bit set"
    return "command echoed, no done bit" if s >> 1 & 0x7F == OS_UP else None


def send(c):
    """Returns the answer; PCIE2TBT is 0 again on every way out."""
    how = None
    try:
        c.wr(PCIE2TBT, 4, OS_UP << 1 | VALID)
        t0 = time.monotonic()
        for _ in range(POLLS):
            s = c.rd(TBT2PCIE, 4)
            if s == 0xFFFFFFFF:
                raise pcibus.Stopped("TBT2PCIE reads 0xffffffff: the controller is gone; PCIE2TBT written 0")
            how = answer(s)
            if how:
                print(f"answer after {time.monotonic() - t0:.2f} s: TBT2PCIE {s:#010x}, error field {s >> 12 & 0xF}")
                break
            time.sleep(POLL_S)
        else:
            print(f"no answer in {POLLS * POLL_S:g} s: TBT2PCIE {c.rd(TBT2PCIE, 4):#010x}")
    finally:
        c.wr(PCIE2TBT, 4, 0)
    time.sleep(CLEAR_S)
    s = c.rd(TBT2PCIE, 4)
    print(f"cleared: TBT2PCIE {s:#010x} PCIE2TBT {c.rd(PCIE2TBT, 4):#010x}")
    how = how or answer(s)
    if not how:
        raise pcibus.Stopped("TBT2PCIE shows neither the done bit nor the command; PCIE2TBT is 0 again")
    return how


def main():
    a = sys.argv[1:]
    if a not in (["show"], ["osup"]):
        board.usage(__doc__)
    b = board.load(TOOL)

    how = None
    with pcibus.session(TOOL, b, "config space past 0x40"):
        ports = pcibus.tbt_ports(TOOL, b["platform"])
        if len(ports) < 2:
            sys.exit(f"{TOOL}: not started, nothing below {ports[0]}: the controller is off or still masked")
        c = pcibus.Config(ports[1], a == ["osup"])
        print(f"{ports[1]} {pcibus.ident(ports[1])} TBT2PCIE {c.rd(TBT2PCIE, 4):#010x} "
              f"PCIE2TBT {c.rd(PCIE2TBT, 4):#010x}")
        if a == ["show"]:
            return
        how = send(c)
    print(f"{TOOL}: OK OS_UP sent, {how}")


if __name__ == "__main__":
    main()
