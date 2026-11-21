#!/usr/bin/env python3
"""Harness for thermal/uv-probe.py and thermal/uv-set.py on a fake of MSR 0x150, 0x194 and 0x198.

    python3 scripts/tests/test-uv.py

Each tool runs through its own main(). Also holds the lines of
tests/fakebin/uv-probe and uv-set against the real tools'. Reads the board
file. Writes a fake DMI file, fake sysfs files and the fakes' state in a temp
dir it removes. Opens no device and loads no module.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import board  # noqa: E402
import ocmailbox  # noqa: E402

TOOL = "test-uv"
B = board.load(TOOL)
FLOOR = B["cpu"]["undervolt_floor_mv"]
OC, FLEX, PERF = 0x150, 0x194, 0x198
READ, WRITE = 0x10, 0x11
# -90 mV with low bits set: a write has to carry them back.
W90 = 0xF4800123
passed = failed = 0


class FakeMsr:
    """rd(msr) / wr(msr, value) / close() with the signatures of lib/ocmailbox.py's Msr.

    words   the low word of each plane
    reject  {plane: status} a write to that plane is answered with, nothing stored
    deaf    planes whose writes return status 0 and store nothing
    unread  {plane: status} a read of that plane is answered with
    busy    polls of 0x150 that still read bit 63 after a command
    never   bit 63 never clears
    """

    def __init__(self, words=None, reject=None, deaf=(), unread=None, busy=0, never=False, locked=False):
        self.words = [W90, 0, W90, 0, 0] if words is None else list(words)
        self.reject, self.deaf, self.unread = reject or {}, deaf, unread or {}
        self.busy, self.never, self.locked = busy, never, locked
        self.reply = self.pending = 0
        self.closed = False
        self.trace = []  # ("w", msr, value) / ("r", msr)
        self.sent = []   # (plane, command, data)

    def wr(self, msr, v):
        self.trace.append(("w", msr, v))
        assert msr == OC and v >> 63, hex(msr)
        plane, cmd, data = v >> 40 & 0xFF, v >> 32 & 0xFF, v & 0xFFFFFFFF
        assert cmd in (READ, WRITE) and plane < 5, (plane, cmd)
        self.sent.append((plane, cmd, data))
        status = 0
        if cmd == READ:
            status = self.unread.get(plane, 0)
        elif plane in self.reject:
            status = self.reject[plane]
        elif plane not in self.deaf:
            self.words[plane] = data
        self.reply = status << 32 | self.words[plane]
        self.pending = self.busy

    def rd(self, msr):
        self.trace.append(("r", msr))
        if msr == FLEX:
            return 0x10000 | self.locked << 20
        if msr == PERF:
            return round((1000 + ocmailbox.dec(self.words[0])) * 8.192) << 32
        assert msr == OC, hex(msr)
        if self.never or self.pending:
            self.pending -= 1
            return 1 << 63
        return self.reply

    def close(self):
        self.closed = True

    def writes(self):
        return [(p, d) for p, c, d in self.sent if c == WRITE]


def load(name):
    path = os.path.join(HERE, "..", "thermal", name + ".py")
    spec = importlib.util.spec_from_loader(name, importlib.machinery.SourceFileLoader(name, path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def check(name, cond, detail=None):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(detail)}")


class Run:
    """One main() of a tool on a fake MSR: exit code, stdout, stderr."""

    def __init__(self, tmp, mod, argv, f, euid=0, dmi=None, env=None, sleep=None, nodev=False):
        def msr():
            if nodev:
                raise PermissionError(1, "Operation not permitted")
            return f

        with open(os.path.join(tmp, "dmi"), "w") as d:
            d.write((B["dmi_product"] if dmi is None else dmi) + "\n")
        board.DMI = d.name
        ocmailbox.Msr = msr
        ocmailbox.os.geteuid = lambda: euid
        ocmailbox.time = types.SimpleNamespace(sleep=lambda s: None)
        if hasattr(mod, "time"):
            mod.time = types.SimpleNamespace(sleep=sleep or (lambda s: None), monotonic=time.monotonic)
            mod.busy = contextlib.nullcontext
        sys.argv = [mod.TOOL, *argv]
        out, err, self.rc, self.raised = io.StringIO(), io.StringIO(), None, None
        keep = dict(os.environ)
        os.environ.update(env or {})
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    mod.main()
                except SystemExit as e:
                    self.rc = e.code
                    if isinstance(self.rc, str):
                        print(self.rc, file=sys.stderr)
                        self.rc = 1
                except KeyboardInterrupt:
                    self.raised = "KeyboardInterrupt"
        finally:
            os.environ.clear()
            os.environ.update(keep)
        self.out, self.err, self.f = out.getvalue(), err.getvalue(), f
        self.lines = self.out.splitlines()


def common(tmp, mod, good):
    name = mod.TOOL
    for argv, what in (([], "no arguments"), (["nosuch"], "unknown argument"), (good + ["extra"], "one argument too many")):
        r = Run(tmp, mod, argv, FakeMsr())
        check(f"{name}: {what}: usage on stderr, exit 2, no MSR access",
              r.rc == 2 and f"{name} " in r.err and not r.out and not r.f.trace, (r.rc, r.err))
    r = Run(tmp, mod, good, FakeMsr(), euid=1000)
    check(f"{name}: not root: not started, no MSR access",
          r.rc == 1 and r.err.startswith(f"{name}: not started, MSRs need root") and not r.f.trace, (r.rc, r.err))
    r = Run(tmp, mod, good, FakeMsr(), dmi="Latitude 5580")
    check(f"{name}: another machine: not started, no MSR access",
          r.rc == 1 and r.err.startswith(f"{name}: not started, this machine is") and not r.f.trace, (r.rc, r.err))
    r = Run(tmp, mod, good, FakeMsr(), env={"BOARD": "nosuchboard"})
    check(f"{name}: BOARD without a file: not started, no MSR access",
          r.rc == 1 and "no board file" in r.err and not r.f.trace, (r.rc, r.err))
    r = Run(tmp, mod, good, FakeMsr(), nodev=True)
    check(f"{name}: the MSR device does not open: not started",
          r.rc == 1 and r.err == f"{name}: not started, /dev/cpu/0/msr: Operation not permitted\n" and not r.out,
          (r.rc, r.err))
    ocmailbox.POLLS = 5
    r = Run(tmp, mod, good, FakeMsr(never=True))
    ocmailbox.POLLS = 1000
    check(f"{name}: the mailbox never answers: STOPPED last, exit 1, device closed",
          r.rc == 1 and r.lines[-1].startswith(f"{name}: STOPPED: core: OC mailbox busy after 5 polls") and r.f.closed,
          (r.rc, r.lines))
    r = Run(tmp, mod, good, FakeMsr(busy=3))
    check(f"{name}: the mailbox busy for three polls: runs", r.rc is None and r.f.closed, (r.rc, r.out, r.err))


def test_probe(tmp):
    pr = load("uv-probe")
    pr.UCODE = os.path.join(tmp, "ucode")
    with open(pr.UCODE, "w") as f:
        f.write("0xf8\n")
    common(tmp, pr, ["show"])

    r = Run(tmp, pr, ["show"], FakeMsr())
    check("uv-probe show: lock bit, microcode, five planes, no verdict line, exit 0",
          r.rc is None and not r.err and r.lines == [
              "MSR 0x194 = 0x10000  OC lock (bit 20) = 0", "microcode 0xf8",
              "core  raw 0xf4800123 offset   -89.8 mV", "gpu   raw 0x00000000 offset    +0.0 mV",
              "cache raw 0xf4800123 offset   -89.8 mV", "sa    raw 0x00000000 offset    +0.0 mV",
              "aio   raw 0x00000000 offset    +0.0 mV"], (r.rc, r.lines, r.err))
    check("uv-probe show: five read commands, no write command, device closed",
          r.f.sent == [(p, READ, 0) for p in range(5)] and r.f.closed, r.f.sent)
    r = Run(tmp, pr, ["show"], FakeMsr(locked=True, unread={1: 2}))
    check("uv-probe show: the lock bit set and a plane that does not read: said, the rest still printed",
          r.rc is None and r.lines[0] == "MSR 0x194 = 0x110000  OC lock (bit 20) = 1"
          and r.lines[3] == "gpu   read status 2  raw 0x00000000" and len(r.lines) == 7, r.lines)
    os.remove(pr.UCODE)
    r = Run(tmp, pr, ["show"], FakeMsr())
    check("uv-probe show: no microcode file: a question mark", r.lines[1] == "microcode ?", r.lines)

    r = Run(tmp, pr, ["rail"], FakeMsr())
    check("uv-probe rail: one line, core and cache, exit 0",
          r.rc is None and not r.err and r.lines == ["core 0xf4800123 -89.8 mV cache 0xf4800123 -89.8 mV"],
          (r.rc, r.lines, r.err))
    check("uv-probe rail: two read commands, MSR 0x194 not read",
          r.f.sent == [(0, READ, 0), (2, READ, 0)] and ("r", FLEX) not in r.f.trace, r.f.sent)
    r = Run(tmp, pr, ["rail"], FakeMsr(unread={2: 3}))
    check("uv-probe rail: cache does not read: STOPPED, no rail line, exit 1",
          r.rc == 1 and r.lines == ["uv-probe: STOPPED: cache: read status 3"], (r.rc, r.lines))

    f = FakeMsr(words=[W90, 0x00000007, W90, 0, 0])
    r = Run(tmp, pr, ["accept"], f)
    check("uv-probe accept: every plane takes the write-back: OK last, exit 0",
          r.rc is None and r.lines[-1] == "uv-probe: OK core, gpu, cache, sa, aio took back the word read"
          and r.lines[2] == "core  raw 0xf4800123 offset   -89.8 mV  write-same status 0  readback   -89.8 mV  takes writes",
          (r.rc, r.lines))
    check("uv-probe accept: each write carries the whole word read, no word changed",
          f.writes() == [(0, W90), (1, 7), (2, W90), (3, 0), (4, 0)] and f.words == [W90, 7, W90, 0, 0], f.writes())
    check("uv-probe accept: read, write, read per plane",
          [c for _, c, _ in f.sent] == [READ, WRITE, READ] * 5, f.sent)
    r = Run(tmp, pr, ["accept"], FakeMsr(reject={1: 7}))
    check("uv-probe accept: gpu rejects: OK names it, exit 0",
          r.rc is None and r.lines[-1] == "uv-probe: OK core, cache, sa, aio took back the word read; rejected: gpu"
          and r.lines[3].endswith("write-same status 7  readback    +0.0 mV  rejected"), (r.rc, r.lines))
    r = Run(tmp, pr, ["accept"], FakeMsr(reject={2: 7}))
    check("uv-probe accept: cache rejects: STOPPED last, exit 1, every plane still printed",
          r.rc == 1 and r.lines[-1] == "uv-probe: STOPPED: cache did not take the write-back" and len(r.lines) == 8,
          (r.rc, r.lines))
    r = Run(tmp, pr, ["accept"], FakeMsr(unread={0: 2}))
    check("uv-probe accept: core does not read: STOPPED, no write to it",
          r.rc == 1 and r.lines[-1] == "uv-probe: STOPPED: core did not take the write-back"
          and 0 not in [p for p, _ in r.f.writes()], (r.rc, r.lines))
    return pr


def test_set(tmp):
    us = load("uv-set")
    us.MHZ, us.BIOS, us.SUPPLY = os.path.join(tmp, "mhz"), os.path.join(tmp, "bios"), os.path.join(tmp, "ps")
    os.makedirs(os.path.join(us.SUPPLY, "AC"))
    for path, text in ((us.MHZ, "3600000"), (us.BIOS, "CBET4000 25.12"), (os.path.join(us.SUPPLY, "AC", "online"), "1")):
        with open(path, "w") as f:
            f.write(text + "\n")
    common(tmp, us, ["-50"])
    for argv in (["x"], ["-50", "chek"], ["-50", "check", "more"], ["raw", "0x1"], ["raw", "zz", "0x0"],
                 ["raw", "0x100000000", "0x0"], ["raw", "-1", "0x0"]):
        r = Run(tmp, us, argv, FakeMsr())
        check(f"uv-set {' '.join(argv)}: usage, exit 2, no MSR access", r.rc == 2 and not r.f.trace, (r.rc, r.err))
    for argv, said in ((["10"], "+10"), ([str(FLOOR - 10)], f"{FLOOR - 10:+d}"),
                       (["raw", "0xe0000000", "0xf4800000"], "-250"), (["raw", "0xf4800000", "0x01400000"], "+9.76562")):
        r = Run(tmp, us, argv, FakeMsr())
        check(f"uv-set {' '.join(argv)}: not started, outside the board file's range, no MSR access",
              r.rc == 1 and r.err == f"uv-set: not started, {said} mV is outside {FLOOR}..0\n" and not r.f.trace,
              (r.rc, r.err))
    r = Run(tmp, us, ["-50"], FakeMsr(locked=True))
    check("uv-set, the OC lock bit set: not started, no mailbox command, device closed",
          r.rc == 1 and "MSR 0x194 bit 20 is set" in r.err and not r.f.sent and not r.out and r.f.closed, (r.rc, r.err))

    w50 = 0xF9A00123
    f = FakeMsr()
    r = Run(tmp, us, ["-50"], f)
    check("uv-set -50: both set lines, OK last, exit 0",
          r.rc is None and not r.err and r.lines == [
              "core  set -50 mV status 0  readback -49.8 mV", "cache set -50 mV status 0  readback -49.8 mV",
              "uv-set: OK core and cache at -50 mV; until the next reset"], (r.rc, r.lines, r.err))
    check("uv-set -50: per plane read, write, read; the low 21 bits of the word are kept",
          f.sent == [(0, READ, 0), (0, WRITE, w50), (0, READ, 0), (2, READ, 0), (2, WRITE, w50), (2, READ, 0)]
          and f.words[0] == f.words[2] == w50 and f.closed, [(p, c, hex(d)) for p, c, d in f.sent])
    f = FakeMsr()
    r = Run(tmp, us, ["0"], f)
    check("uv-set 0: offset field cleared, low bits kept",
          r.rc is None and f.words[0] == f.words[2] == 0x123 and r.lines[-1] == "uv-set: OK core and cache at +0 mV; until the next reset",
          (r.rc, r.lines, hex(f.words[0])))
    f = FakeMsr(reject={2: 5})
    r = Run(tmp, us, ["-50"], f)
    check("uv-set -50, cache rejects: STOPPED names what both planes read now, exit 1",
          r.rc == 1 and r.lines == [
              "core  set -50 mV status 0  readback -49.8 mV", "cache set -50 mV status 5  readback -89.8 mV",
              "uv-set: STOPPED: cache: write not accepted; core -49.8 mV, cache -89.8 mV now"] and f.closed,
          (r.rc, r.lines))
    r = Run(tmp, us, ["-50"], FakeMsr(deaf=(0,)))
    check("uv-set -50, core answers status 0 and keeps its offset: STOPPED, cache never written",
          r.rc == 1 and r.lines[-1] == "uv-set: STOPPED: core: write not accepted; core -89.8 mV, cache -89.8 mV now"
          and [p for p, _ in r.f.writes()] == [0], (r.rc, r.lines))
    r = Run(tmp, us, ["-50"], FakeMsr(unread={2: 3}))
    check("uv-set -50, cache does not read: STOPPED, cache never written",
          r.rc == 1 and r.lines[-1] == "uv-set: STOPPED: cache: read status 3; core -49.8 mV, cache read status 3 now"
          and [p for p, _ in r.f.writes()] == [0], (r.rc, r.lines))

    f = FakeMsr(words=[w50, 0, w50, 0, 0])
    r = Run(tmp, us, ["raw", f"{W90:#010x}", f"{W90:#010x}"], f)
    check("uv-set raw: the two words written as given, OK last, exit 0",
          r.rc is None and f.writes() == [(0, W90), (2, W90)] and r.lines == [
              "core  set raw 0xf4800123 status 0  readback -89.8 mV", "cache set raw 0xf4800123 status 0  readback -89.8 mV",
              "uv-set: OK core -89.8 mV, cache -89.8 mV; until the next reset"], (r.rc, r.lines))
    check("uv-set raw: no read ahead of a write", [c for _, c, _ in f.sent] == [WRITE, READ, WRITE, READ], f.sent)
    f = FakeMsr(words=[w50, 0, w50, 0, 0], deaf=(2,))
    r = Run(tmp, us, ["raw", f"{W90:#010x}", f"{W90:#010x}"], f)
    check("uv-set raw, cache keeps its word: STOPPED, exit 1",
          r.rc == 1 and r.lines[-1] == "uv-set: STOPPED: cache: write not accepted; core -89.8 mV, cache -49.8 mV now",
          (r.rc, r.lines))
    gaps = sorted(set(range(round(FLOOR * 1.024), 1)) - {round(mv * 1.024) for mv in range(FLOOR, 1)})
    word = (gaps[-1] & 0x7FF) << 21
    f = FakeMsr()
    r = Run(tmp, us, ["raw", f"{word:#010x}", f"{word:#010x}"], f)
    check(f"uv-set raw: an offset no integer mV encodes to ({len(gaps)} of them down to the floor) is set as read",
          gaps and r.rc is None and f.words[0] == f.words[2] == word
          and r.lines[-1] == f"uv-set: OK core {ocmailbox.dec(word):+.1f} mV, cache {ocmailbox.dec(word):+.1f} mV; until the next reset",
          (gaps, r.rc, r.lines))

    f = FakeMsr()
    r = Run(tmp, us, ["-50", "check"], f)
    check("uv-set -50 check: 0 mV, its VID, -50 mV, its VID, OK with the conditions",
          r.rc is None and not r.err and r.lines == [
              "core  set +0 mV status 0  readback +0.0 mV", "cache set +0 mV status 0  readback +0.0 mV",
              "offset    0: VID 1000 mV @ 3600 MHz",
              "core  set -50 mV status 0  readback -49.8 mV", "cache set -50 mV status 0  readback -49.8 mV",
              "offset  -50: VID 950 mV @ 3600 MHz  delta -50 mV",
              "uv-set: OK core and cache at -50 mV, VID -50 mV at 3600 MHz, on AC, bios CBET4000 25.12; until the next reset"],
          (r.rc, r.lines, r.err))
    check("uv-set check: 30 VID reads per offset", r.f.trace.count(("r", PERF)) == 60, r.f.trace.count(("r", PERF)))
    with open(os.path.join(us.SUPPLY, "AC", "online"), "w") as f:
        f.write("0\n")
    r = Run(tmp, us, ["-50", "check"], FakeMsr())
    check("uv-set check on battery: the OK line says so", ", on battery, " in r.lines[-1], r.lines[-1])

    waits = []

    def ctrl_c(s):
        waits.append(s)
        if len(waits) == 3:
            raise KeyboardInterrupt

    f = FakeMsr()
    r = Run(tmp, us, ["-50", "check"], f, sleep=ctrl_c)
    check("uv-set check, Ctrl-C in the first VID read: stderr names the offsets left, the interrupt passes on",
          r.raised == "KeyboardInterrupt" and r.err == "uv-set: core +0.0 mV, cache +0.0 mV now\n"
          and not any(ln.startswith("uv-set:") for ln in r.lines) and f.closed, (r.raised, r.err, r.lines))

    us = load("uv-set")
    us.BUSY_MAX_S = 5
    mine = os.sched_getaffinity(0)
    if len(mine) > 1 and {0, 1} <= mine:
        with us.busy():
            inside = os.sched_getaffinity(0)
        with contextlib.suppress(ChildProcessError):
            os.waitpid(-1, os.WNOHANG)
            inside = None
        check("uv-set's busy loop: this process on CPU 1 inside, its affinity back and no child left after",
              inside == {1} and os.sched_getaffinity(0) == mine, (inside, os.sched_getaffinity(0)))
    else:
        print("skip uv-set's busy loop: CPUs 0 and 1 are not both allowed here")
    return us


def test_fakebin(tmp):
    """The shell harness's stand-ins print what the real tools print on the same mailbox."""
    d = os.path.join(tmp, "fake")
    os.mkdir(d)
    pr, us = load("uv-probe"), load("uv-set")

    def fakebin(name, argv, fail=""):
        with open(os.path.join(d, "rail"), "w") as f:
            f.write(f"{W90:#010x} {W90:#010x}\n")
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(d, "raws"))
        p = subprocess.run([sys.executable, "-B", os.path.join(HERE, "fakebin", name), *argv], capture_output=True,
                           text=True, env={**os.environ, "FAKE_DIR": d, "FAKE_FAIL": fail})
        with open(os.path.join(d, "rail")) as f:
            return p.returncode, p.stdout, [int(w, 16) for w in f.read().split()]

    for name, mod, argv, fail, fake in (
            ("uv-probe", pr, ["rail"], "", {}), ("uv-set", us, ["-50"], "", {}), ("uv-set", us, ["0"], "", {}),
            ("uv-set", us, ["raw", "0xf9a00123", "0xf9a00123"], "", {}),
            ("uv-set", us, ["-50"], "uv-set", {"reject": {2: 5}}),
            ("uv-set", us, ["raw", "0xf9a00123", "0xf9a00123"], "uv-raw", {"reject": {2: 5}})):
        f = FakeMsr(**fake)
        r = Run(tmp, mod, argv, f)
        rc, out, words = fakebin(name, argv, fail)
        check(f"fakebin/{name} {' '.join(argv)}{' failing' if fail else ''}: stdout, exit code and words left as the tool's",
              out == r.out and rc == (r.rc or 0) and words == [f.words[0], f.words[2]],
              (rc, out, r.rc, r.out, [hex(w) for w in words]))
    rc, out, _ = fakebin("uv-probe", ["rail"], "rail")
    f = FakeMsr(never=True)
    r = Run(tmp, pr, ["rail"], f)
    check("fakebin/uv-probe rail failing: the real tool's STOPPED line for a mailbox that never answers",
          rc == 1 and out == r.out, (rc, out, r.out))
    shutil.rmtree(d)


def main():
    if len(sys.argv) != 1:
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(2)
    tmp = tempfile.mkdtemp()
    try:
        test_probe(tmp)
        test_set(tmp)
        test_fakebin(tmp)
    finally:
        shutil.rmtree(tmp)
    print(f"{TOOL}: {'OK' if not failed else 'STOPPED:'} {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
