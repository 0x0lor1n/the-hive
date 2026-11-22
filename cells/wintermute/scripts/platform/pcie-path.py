#!/usr/bin/env python3
"""Link, slot and power registers from the Thunderbolt root port down through the controller's bridges; `gen2` / `gen3` retrain the root port's link. Root.

    pcie-path.py show
    pcie-path.py gen2 | gen3

    show          the root port, the controller's upstream port and its
                  downstream ports: PMCSR, DevSta, LnkCap, LnkCtl, LnkSta,
                  LnkCtl2, LnkSta2, and the slot and root registers where
                  the port has them
    gen2 | gen3   target link speed 5 or 8 GT/s in the root port's LnkCtl2,
                  retrain, the root port and the upstream port again after 1 s

A downstream port whose slot reads PresDet 0 and DLActive 0 has no device
tunnelled to it, whatever the Thunderbolt driver reports. The target speed
lasts until the next reset.

Reads the board file and config space through sysfs. `gen2` / `gen3` write
LnkCtl2 bits 3:0 and the retrain bit of LnkCtl on the root port.
"""
import os
import sys
import time

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import pcibus  # noqa: E402

TOOL = "pcie-path"
GT = {2: "5 GT/s", 3: "8 GT/s"}
SETTLE_S = 1
RETRAIN = 1 << 5


def show(bdf):
    c = pcibus.Config(bdf)
    try:
        print(f"{bdf} {pcibus.ident(bdf)}")
        pm, e = c.cap(pcibus.PM), c.cap(pcibus.EXP)
        if pm is not None:
            v = c.rd(pm + 4, 2)
            print(f"  PMCSR {v:#06x} (D{v & 3}, PME_En {v >> 8 & 1}, PME_St {v >> 15 & 1})")
        if e is None:
            print("  no PCIe capability")
            return None
        flags = c.rd(e + 2, 2)
        kind, slot = flags >> 4 & 0xF, flags >> 8 & 1
        cap, lc, ls = c.rd(e + 0x0C, 4), c.rd(e + 0x10, 2), c.rd(e + 0x12, 2)
        lc2, ls2 = c.rd(e + 0x30, 2), c.rd(e + 0x32, 2)
        print(f"  type {kind} slot {slot} DevSta {c.rd(e + 0x0A, 2):#06x}")
        print(f"  LnkCap {cap:#010x} (max speed {cap & 0xF}, width {cap >> 4 & 0x3F})")
        print(f"  LnkCtl {lc:#06x} (ASPM {lc & 3}, LinkDis {lc >> 4 & 1}, CommClk {lc >> 6 & 1})")
        print(f"  LnkSta {ls:#06x} (speed {ls & 0xF}, width {ls >> 4 & 0x3F}, train {ls >> 11 & 1},"
              f" DLActive {ls >> 13 & 1})")
        print(f"  LnkCtl2 {lc2:#06x} (target speed {lc2 & 0xF}) LnkSta2 {ls2:#06x}"
              f" (de-emphasis {'-3.5' if ls2 & 1 else '-6'} dB, EQ complete {ls2 >> 1 & 1},"
              f" phases {ls2 >> 2 & 1}{ls2 >> 3 & 1}{ls2 >> 4 & 1}, request {ls2 >> 5 & 1})")
        if slot:
            sc, sct, sst = c.rd(e + 0x14, 4), c.rd(e + 0x18, 2), c.rd(e + 0x1A, 2)
            print(f"  SltCap {sc:#010x} SltCtl {sct:#06x} (HPIE {sct >> 5 & 1}, DLLSCE {sct >> 12 & 1},"
                  f" PDCE {sct >> 3 & 1}, PCC {sct >> 10 & 1})")
            print(f"  SltSta {sst:#06x} (PresDet {sst >> 6 & 1}, PDC {sst >> 3 & 1}, DLLSC {sst >> 8 & 1})")
        if kind == 4:
            print(f"  RootCtl {c.rd(e + 0x1C, 2):#06x} RootSta {c.rd(e + 0x20, 4):#010x}")
        return ls
    finally:
        c.close()


def retrain(bdf, speed):
    c = pcibus.Config(bdf, write=True)
    try:
        e = c.cap(pcibus.EXP)
        if e is None:
            sys.exit(f"{TOOL}: not started, {bdf} has no PCIe capability")
        top = c.rd(e + 0x0C, 4) & 0xF
        if speed > top:
            sys.exit(f"{TOOL}: not started, {bdf} has max speed {top} in LnkCap, {GT[speed]} is speed {speed}")
        c.wr(e + 0x30, 2, c.rd(e + 0x30, 2) & ~0xF | speed)
        c.wr(e + 0x10, 2, c.rd(e + 0x10, 2) | RETRAIN)
    finally:
        c.close()


def main():
    a = sys.argv[1:]
    if len(a) != 1 or a[0] not in ("show", "gen2", "gen3"):
        board.usage(__doc__)
    b = board.load(TOOL)

    with pcibus.session(TOOL, b, "config space past 0x40"):
        ports = pcibus.tbt_ports(TOOL, b["platform"])
        if a[0] == "show":
            for bdf in ports:
                show(bdf)
            return
        speed = int(a[0][3])
        retrain(ports[0], speed)
        time.sleep(SETTLE_S)
        ls = [show(bdf) for bdf in ports[:2]][0]
        if ls is None or ls & 0xF != speed or ls >> 11 & 1 or not ls >> 13 & 1:
            raise pcibus.Stopped(f"{ports[0]} is not at {GT[speed]} with the link up; LnkCtl2 keeps target speed {speed}")
    print(f"{TOOL}: OK {ports[0]} at {GT[speed]}")


if __name__ == "__main__":
    main()
