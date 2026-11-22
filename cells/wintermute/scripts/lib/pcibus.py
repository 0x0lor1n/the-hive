"""PCI devices of the live board through sysfs: config space, the bridges below a root port, a register window;
and the session the platform probes share.

Imported by the platform probes; no command line. Reads the DMI product name
and sysfs. Writes what the caller writes: config space through a device's
`config` file, registers through `Mmio`.
"""
import contextlib
import mmap
import os
import sys

import board

SYSFS = "/sys/bus/pci/devices"
DEVMEM = "/dev/mem"
PM, EXP = 0x01, 0x10
AER, ACS, L1SS = 0x0001, 0x000D, 0x001E


class Stopped(Exception):
    """A failure after the session began; the session reports it."""


def path(bdf, leaf=""):
    return os.path.join(SYSFS, "0000:" + bdf, leaf)


def text(bdf, leaf):
    try:
        with open(path(bdf, leaf)) as f:
            return f.read().strip()
    except OSError:
        return ""


def ident(bdf):
    """`vvvv:dddd` as sysfs has it, empty when the device is not there."""
    v, d = text(bdf, "vendor"), text(bdf, "device")
    return f"{v[2:]}:{d[2:]}" if v and d else ""


def expect(tool, bdf, want):
    got = ident(bdf)
    if got != want:
        sys.exit(f"{tool}: not started, {bdf} is {got or 'not there'}, the board file has {want}")


def below(bdf):
    """The devices on a bridge's secondary bus."""
    sec = text(bdf, "secondary_bus_number")
    if not sec:
        return []
    bus = f"0000:{int(sec):02x}:"
    return sorted(n[5:] for n in os.listdir(SYSFS) if n.startswith(bus))


def tbt_ports(tool, p):
    """The root port, then the Thunderbolt controller's upstream and downstream ports as far as they are on the bus."""
    root, bridge = p["tbt_root_port"], p["tbt_bridge"]
    expect(tool, root["bdf"], root["id"])
    ports = [root["bdf"]]
    for up in below(root["bdf"])[:1]:
        expect(tool, up, bridge)
        ports += [up] + [d for d in below(up) if ident(d) == bridge]
    return ports


class Config:
    """A device's config space. Without root sysfs gives the first 0x40 bytes only."""

    def __init__(self, bdf, write=False):
        self.bdf = bdf
        self.fd = os.open(path(bdf, "config"), os.O_RDWR if write else os.O_RDONLY)
        self.size = os.fstat(self.fd).st_size

    def rd(self, off, n):
        b = os.pread(self.fd, n, off)
        if len(b) != n:
            raise Stopped(f"{self.bdf}: {len(b)} of {n} bytes of config space at {off:#x}")
        return int.from_bytes(b, "little")

    def wr(self, off, n, v):
        os.pwrite(self.fd, v.to_bytes(n, "little"), off)

    def cap(self, want):
        if not self.rd(0x06, 2) & 0x10:
            return None
        p = self.rd(0x34, 1) & 0xFC
        for _ in range(48):
            if not p:
                break
            if self.rd(p, 1) == want:
                return p
            p = self.rd(p + 1, 1) & 0xFC
        return None

    def ecap(self, want):
        off = 0x100
        for _ in range(64):
            if not 0x100 <= off < self.size:
                break
            h = self.rd(off, 4)
            if h in (0, 0xFFFFFFFF):
                break
            if h & 0xFFFF == want:
                return off
            off = h >> 20 & 0xFFC
        return None

    def close(self):
        os.close(self.fd)


class Mmio:
    """A window of a BAR or of /dev/mem. Each access is one aligned dword: a bytewise copy can be dropped by a register."""

    def __init__(self, file, offset, size, write=False):
        fd = os.open(file, (os.O_RDWR if write else os.O_RDONLY) | os.O_SYNC)
        try:
            self.map = mmap.mmap(fd, size, prot=mmap.PROT_READ | (mmap.PROT_WRITE if write else 0), offset=offset)
        finally:
            os.close(fd)
        self.words = memoryview(self.map).cast("I")

    def rd(self, off):
        return self.words[off // 4]

    def wr(self, off, v):
        self.words[off // 4] = v


@contextlib.contextmanager
def session(tool, b, what):
    """Root and the DMI product are checked; a Stopped or an OSError in the body ends in the tool's STOPPED line."""
    if os.geteuid():
        sys.exit(f"{tool}: not started, {what} needs root; run it under sudo --preserve-env=BOARD")
    board.dmi_ok(tool, b)
    try:
        yield
    except (Stopped, OSError) as e:
        print(f"{tool}: STOPPED: {e}", flush=True)
        sys.exit(1)
