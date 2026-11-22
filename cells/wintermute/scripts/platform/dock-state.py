#!/usr/bin/env python3
"""What a Thunderbolt dock looks like from the host: the USB and Thunderbolt trees, the PCI devices below the controller's root port, the kernel's bus lines. Writes nothing.

    dock-state.py show [<since>]

    show            the kernel log of this boot, its lines on Thunderbolt,
                    xHCI, USB devices, PCIe ports and AER
    show <since>    instead every kernel line since that time, as
                    journalctl --since takes it, up to 200; for a replug:
                    note the time, replug, run

Per PCI device: id, class, driver, config header; for a bridge its bus
range, link, the three windows and the AER counters that are not 0. The
ports are found from the Thunderbolt domains in sysfs: the root port above a
discrete controller, or the root ports the kernel links to a controller
inside the CPU. So the probe runs on any machine, the one a dock is compared
against included. Takes nothing from the board file and has no machine gate.

The kernel's `SerialNumber:` lines are left out. The manufacturer and product
strings are printed as the devices give them, and some hold a unit's own
number: read the output before it is published.

Reads sysfs and the kernel log through journalctl.
"""
import glob
import os
import re
import shutil
import subprocess
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402

TOOL = "dock-state"
SYS = "/sys"
PROC = "/proc"
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-9a-f]")
BUS_LINES = re.compile(r"thunderbolt|xhci|usb [0-9]|pcieport|pciehp|AER", re.I)
TBT_ATTRS = ("vendor_name", "device_name", "authorized", "boot", "generation", "rx_speed", "rx_lanes", "tx_speed",
             "tx_lanes", "nvm_version", "security")
SINCE_LINES = 200
WINDOWS = ("io", "mem", "pref")


def text(*path):
    try:
        with open(os.path.join(*path)) as f:
            return f.read().strip()
    except OSError:
        return ""


def usb():
    root = os.path.join(SYS, "bus", "usb", "devices")
    devs = [n for n in os.listdir(root) if ":" not in n] if os.path.isdir(root) else []

    def key(n):
        bus, _, ports = n.removeprefix("usb").partition("-")
        return int(bus), [int(p) for p in ports.split(".") if p]

    for n in sorted(devs, key=key):
        d = os.path.join(root, n)
        drivers = sorted({os.path.basename(os.path.realpath(os.path.join(i, "driver")))
                          for i in glob.glob(os.path.join(d, "*:*")) if os.path.exists(os.path.join(i, "driver"))})
        where = f" on {os.path.basename(os.path.dirname(os.path.realpath(d)))}" if n.startswith("usb") else ""
        name = " ".join(x for x in (text(d, "manufacturer"), text(d, "product")) if x)
        print(f"{'  ' * len(key(n)[1])}{n}{where} {text(d, 'idVendor')}:{text(d, 'idProduct')} {text(d, 'speed')} Mb/s"
              f" {name!r} [{', '.join(drivers)}]")
    return len(devs)


def thunderbolt():
    """Prints the Thunderbolt devices; returns the PCI ports their tunnels come out of."""
    root = os.path.join(SYS, "bus", "thunderbolt", "devices")
    pci_devs = os.path.join(SYS, "bus", "pci", "devices")
    roots = []
    for n in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        d = os.path.join(root, n)
        print(n + "".join(f" {a}={text(d, a)}" for a in TBT_ATTRS if os.path.exists(os.path.join(d, a))))
        if not n.startswith("domain"):
            continue
        chain = [p for p in os.path.realpath(d).split(os.sep) if BDF.fullmatch(p)]
        if not chain:
            continue
        # A controller inside the CPU sits on bus 0 beside its root ports; the kernel links them as its consumers.
        nhi = os.path.join(pci_devs, chain[-1])
        linked = sorted(c.rpartition(":pci:")[2] for c in os.listdir(nhi) if c.startswith("consumer:pci:"))
        for r in ([chain[0]] if len(chain) > 1 else linked or chain):
            if r not in roots:
                roots.append(r)
    if not roots:
        print("no Thunderbolt domain")
    return roots


def pci(d, depth=0):
    """One device and everything below it; returns the count."""
    pad = "  " * depth
    driver = os.path.basename(os.path.realpath(os.path.join(d, "driver"))) if os.path.exists(
        os.path.join(d, "driver")) else "-"
    print(f"{pad}{os.path.basename(d)[5:]} {text(d, 'vendor')[2:]}:{text(d, 'device')[2:]} class {text(d, 'class')}"
          f" driver {driver}")
    if text(d, "secondary_bus_number"):
        print(f"{pad}  buses {int(text(d, 'secondary_bus_number')):02x}..{int(text(d, 'subordinate_bus_number')):02x}"
              f" link {text(d, 'current_link_speed')} x{text(d, 'current_link_width')}"
              f" (max {text(d, 'max_link_speed')})")
        # A bridge's windows are lines 13..15 of its resource file, after the BARs, the ROM and the IOV BARs.
        for name, line in zip(WINDOWS, text(d, "resource").splitlines()[13:16]):
            start, end, _ = (int(x, 16) for x in line.split())
            if end:
                print(f"{pad}  {name} {start:#x}..{end:#x}")
        for kind in ("correctable", "nonfatal", "fatal"):
            hits = [ln for ln in text(d, "aer_dev_" + kind).splitlines() if ln.split()[-1:] != ["0"]]
            if hits:
                print(f"{pad}  AER {kind}: {', '.join(hits)}")
    try:
        with open(os.path.join(d, "config"), "rb") as f:
            head = f.read(64)
        print(f"{pad}  config {head.hex()}")
    except OSError as e:
        print(f"{pad}  config: {e.strerror}")
    n = 1
    for sub in sorted(glob.glob(os.path.join(d, "*:*:*.*"))):
        if BDF.fullmatch(os.path.basename(sub)):
            n += pci(sub, depth + 1)
    return n


def journal(since):
    argv = ["journalctl", "-k", "-b", "--no-hostname", "--no-pager", "-o", "short-precise" if since else "short-monotonic"]
    r = subprocess.run(argv + (["--since", since] if since else []), capture_output=True, text=True)
    if r.returncode:
        return None, (r.stderr.strip().splitlines() or ["no output"])[0]
    lines = r.stdout.splitlines()
    if since:
        lines = [ln for ln in lines if "FIFO underrun" not in ln]
    else:
        lines = [ln for ln in lines if BUS_LINES.search(ln)]
    lines = [ln for ln in lines if "SerialNumber:" not in ln]
    if since:
        if len(lines) > SINCE_LINES:
            print(f"the first {SINCE_LINES} of {len(lines)} lines:")
        lines = lines[:SINCE_LINES]
    print("\n".join(lines))
    return len(lines), None


def main():
    a = sys.argv[1:]
    if a[:1] != ["show"] or len(a) > 2:
        board.usage(__doc__)
    since = a[1] if len(a) == 2 else None
    if not shutil.which("journalctl"):
        sys.exit(f"{TOOL}: not started, no journalctl on PATH")

    dmi = os.path.join(SYS, "class", "dmi", "id")
    print(f"firmware {text(dmi, 'bios_vendor')} {text(dmi, 'bios_version')} {text(dmi, 'bios_date')},"
          f" product {text(dmi, 'product_name')!r}")
    print(f"boot {text(PROC, 'sys', 'kernel', 'random', 'boot_id')}, up {text(PROC, 'uptime').split()[0]} s")
    print("usb:")
    n_usb = usb()
    print("thunderbolt:")
    roots = thunderbolt()
    n_pci = 0
    for r in roots:
        print(f"pci below {r[5:]}:")
        n_pci += pci(os.path.realpath(os.path.join(SYS, "bus", "pci", "devices", r)))
    print(f"kernel log{' since ' + since if since else ', bus lines of this boot'}:")
    n_log, why = journal(since)
    if why:
        print(f"{TOOL}: STOPPED: journalctl: {why}")
        sys.exit(1)
    print(f"{TOOL}: done, {n_usb} USB devices, {n_pci} PCI devices, {n_log} log lines")


if __name__ == "__main__":
    main()
