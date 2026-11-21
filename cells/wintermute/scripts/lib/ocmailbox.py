"""The CPU's overclocking mailbox (MSR 0x150) on the live board: a voltage offset per plane.

A command is a write of MSR 0x150 with bit 63 set, plane at bits 47:40 and
command at 39:32; the CPU clears bit 63 and leaves a status at 39:32 and the
data in the low word. The offset is the signed 11-bit field at bits 31:21,
1/1.024 mV a step. Skylake to Comet Lake.

Imported by uv-probe and uv-set; no command line. Reads the DMI product name
and MSR 0x194 of CPU 0. Writes MSR 0x150: reading an offset is a command too.
Loads the msr module when the device node is missing.
"""
import contextlib
import os
import struct
import subprocess
import sys
import time

import board

DEV = "/dev/cpu/0/msr"
OC, FLEX = 0x150, 0x194
READ, WRITE = 0x10, 0x11
PLANES = ("core", "gpu", "cache", "sa", "aio")
RAIL = (0, 2)  # core and cache share a rail on these CPUs and get the same offset
KEEP = 0x1FFFFF
POLLS = 1000


class Stopped(Exception):
    """A failure after the session began; the session reports it."""


class Msr:
    def __init__(self):
        if not os.path.exists(DEV):
            subprocess.run(["modprobe", "msr"])
        self.fd = os.open(DEV, os.O_RDWR)

    def rd(self, msr):
        return struct.unpack("<Q", os.pread(self.fd, 8, msr))[0]

    def wr(self, msr, v):
        os.pwrite(self.fd, struct.pack("<Q", v), msr)

    def close(self):
        os.close(self.fd)


class Oc:
    def __init__(self, msr):
        self.msr = msr

    def locked(self):
        return bool(self.msr.rd(FLEX) >> 20 & 1)

    def call(self, plane, cmd, data=0):
        """One mailbox command; returns (status, the low word)."""
        self.msr.wr(OC, 1 << 63 | plane << 40 | cmd << 32 | data)
        for _ in range(POLLS):
            v = self.msr.rd(OC)
            if not v >> 63:
                return v >> 32 & 0xFF, v & 0xFFFFFFFF
            time.sleep(0.001)
        raise Stopped(f"{PLANES[plane]}: OC mailbox busy after {POLLS} polls")


def enc(mv):
    return (round(mv * 1.024) & 0x7FF) << 21


def dec(word):
    raw = word >> 21 & 0x7FF
    return (raw - 0x800 if raw & 0x400 else raw) / 1.024


@contextlib.contextmanager
def session(tool, b):
    """Yields an Oc once root and the DMI product are checked; a Stopped ends in the tool's STOPPED line."""
    if os.geteuid():
        sys.exit(f"{tool}: not started, MSRs need root; run it under sudo --preserve-env=BOARD,WINTERMUTE_ROOT")
    board.dmi_ok(tool, b)
    try:
        msr = Msr()
    except OSError as e:
        sys.exit(f"{tool}: not started, {DEV}: {e.strerror}")
    try:
        yield Oc(msr)
    except (Stopped, OSError) as e:
        print(f"{tool}: STOPPED: {e}", flush=True)
        sys.exit(1)
    finally:
        msr.close()
