#!/usr/bin/env python3
"""Set the core and cache voltage offset through the CPU's overclocking mailbox. Writes MSR 0x150. Root.

    uv-set <mV>                 both planes to <mV>, 0 or negative; read back
    uv-set <mV> check           the same, after the VID under a one-thread
                                load at 0 mV; then the VID at <mV>
    uv-set raw <core> <cache>   the two words as `uv-probe rail` printed them

The offset lasts until the next reset. `raw` puts back exactly what was read:
an integer mV does not always encode to the word the firmware set. `check`
pins a busy loop to CPU 0 and reads the VID (MSR 0x198 bits 47:32, 1/8192 V)
at both offsets; it leaves the offset at 0 if interrupted before the second.
Nothing is written when MSR 0x194 bit 20 (OC lock) is set, or for an offset
below the board file's floor. A failure names what both planes read after it.

Reads the board file, MSRs 0x194 and 0x198, with `check` the cpufreq and
power-supply sysfs. Writes MSR 0x150: the offsets of planes 0 and 2.
The last line is "uv-set: OK ..." or "uv-set: STOPPED: ...".
"""
import contextlib
import glob
import os
import signal
import sys
import time

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import ocmailbox  # noqa: E402

TOOL = "uv-set"
PERF = 0x198
SETTLE_S, SAMPLES, GAP_S = 3, 30, 0.1
BUSY_MAX_S = 30
MHZ = "/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq"
SUPPLY = "/sys/class/power_supply"
BIOS = "/sys/class/dmi/id/bios_version"


def text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return "?"


def write(oc, plane, word, shown, mv=None):
    """Write and read back: the whole word has to return, or with mv an offset within 1 mV of it."""
    name = ocmailbox.PLANES[plane]
    st = oc.call(plane, ocmailbox.WRITE, word)[0]
    rst, back = oc.call(plane, ocmailbox.READ)
    print(f"{name:5} set {shown} status {st}  readback {ocmailbox.dec(back):+.1f} mV")
    landed = back == word if mv is None else abs(ocmailbox.dec(back) - mv) <= 1
    if st or rst or not landed:
        raise ocmailbox.Stopped(f"{name}: write not accepted")


def apply(oc, mv):
    for plane in ocmailbox.RAIL:
        st, cur = oc.call(plane, ocmailbox.READ)
        if st:
            raise ocmailbox.Stopped(f"{ocmailbox.PLANES[plane]}: read status {st}")
        write(oc, plane, cur & ocmailbox.KEEP | ocmailbox.enc(mv), f"{mv:+d} mV", mv)


def now(oc):
    got = []
    for plane in ocmailbox.RAIL:
        try:
            st, cur = oc.call(plane, ocmailbox.READ)
        except (ocmailbox.Stopped, OSError):
            st, cur = "?", 0
        got.append(f"{ocmailbox.PLANES[plane]} " + (f"read status {st}" if st else f"{ocmailbox.dec(cur):+.1f} mV"))
    return ", ".join(got) + " now"


@contextlib.contextmanager
def busy():
    """A busy loop on CPU 0 for the body; this process waits on CPU 1."""
    mine = os.sched_getaffinity(0)
    pid = os.fork()
    if pid == 0:
        os.sched_setaffinity(0, {0})
        end = time.monotonic() + BUSY_MAX_S
        while time.monotonic() < end:
            pass
        os._exit(0)
    try:
        os.sched_setaffinity(0, {1})
        yield
    finally:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        os.sched_setaffinity(0, mine)


def vid(oc):
    """Median VID in mV over 3 s of the load, and the MHz it ran at."""
    with busy():
        time.sleep(SETTLE_S)
        s = []
        for _ in range(SAMPLES):
            s.append((oc.msr.rd(PERF) >> 32 & 0xFFFF) / 8192 * 1000)
            time.sleep(GAP_S)
        mhz = text(MHZ)
    return sorted(s)[len(s) // 2], int(mhz) // 1000 if mhz.isdigit() else "?"


def main():
    a = sys.argv[1:]
    mv, words = 0, []
    try:
        if a[:1] == ["raw"] and len(a) == 3:
            words = [int(x, 0) for x in a[1:]]
            ok = all(0 <= w < 1 << 32 for w in words)
        else:
            mv = int(a[0])
            ok = len(a) == 1 or a[1:] == ["check"]
    except (ValueError, IndexError):
        ok = False
    if not ok:
        board.usage(__doc__)
    b = board.load(TOOL)
    floor = b["cpu"]["undervolt_floor_mv"]
    for got in [ocmailbox.dec(w) for w in words] or [mv]:
        if not floor <= got <= 0:
            sys.exit(f"{TOOL}: not started, {got:+g} mV is outside {floor}..0")

    with ocmailbox.session(TOOL, b) as oc:
        if oc.locked():
            sys.exit(f"{TOOL}: not started, MSR 0x194 bit 20 is set: the OC mailbox is locked until the next reset")
        try:
            if words:
                for plane, word in zip(ocmailbox.RAIL, words):
                    write(oc, plane, word, f"raw {word:#010x}")
                said = ", ".join(f"{ocmailbox.PLANES[p]} {ocmailbox.dec(w):+.1f} mV" for p, w in zip(ocmailbox.RAIL, words))
            elif len(a) == 2:
                apply(oc, 0)
                v0, f0 = vid(oc)
                print(f"offset    0: VID {v0:.0f} mV @ {f0} MHz")
                apply(oc, mv)
                v1, f1 = vid(oc)
                print(f"offset {mv:+4d}: VID {v1:.0f} mV @ {f1} MHz  delta {v1 - v0:+.0f} mV")
                ac = any(text(p) == "1" for p in glob.glob(os.path.join(SUPPLY, "AC*", "online")))
                said = (f"core and cache at {mv:+d} mV, VID {v1 - v0:+.0f} mV at {f1} MHz, "
                        f"{'on AC' if ac else 'on battery'}, bios {text(BIOS)}")
            else:
                apply(oc, mv)
                said = f"core and cache at {mv:+d} mV"
        except (ocmailbox.Stopped, OSError) as e:
            raise ocmailbox.Stopped(f"{e}; {now(oc)}") from None
        except KeyboardInterrupt:
            print(f"{TOOL}: {now(oc)}", file=sys.stderr)
            raise
    print(f"{TOOL}: OK {said}; until the next reset")


if __name__ == "__main__":
    main()
