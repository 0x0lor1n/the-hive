#!/usr/bin/env python3
"""Harness for the live EC tools on the fake EC: ec/live/ec-fan.py, ec-pl.py, ec-dockcfg.py, ec-kbdlight.py,
ec-docklist.py and thermal/fan-log.py, bat-log.py.

    python3 scripts/tests/test-ec-live.py

Each tool runs through its own main(). Reads the board file. Writes a lock
file, a fake DMI file, the fake sysfs trees and the logs in a temp dir it
removes. Opens no device and calls neither systemctl nor modprobe.
"""
import contextlib
import fcntl
import importlib.machinery
import importlib.util
import io
import os
import shutil
import signal
import sys
import tempfile
import time
import types

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "lib")]
import board  # noqa: E402
import ecmailbox  # noqa: E402
import ecram  # noqa: E402
import fakeec  # noqa: E402

TOOL = "test-ec-live"
B = board.load(TOOL)
EC = B["ec"]
FAN, PL, DOCK, SENSORS = EC["fan"], EC["pl"], EC["dock"], EC["sensors"]
KBD, LIST, BAT = EC["kbd"], DOCK["list"], EC["battery"]
PEEK, CANARY = EC["peek"], EC["canary"]
PIDS = [int(k, 16) for k in DOCK["pids"]]
RESTORE = ("w", EC["mailbox"]["idx"], 0)
CYCLE = [["is-active", "--quiet", "hold.timer"], ["stop", "hold.timer"], ["start", "hold.timer"]]
ROW = bytes(range(1, 13))
RECS = [[0] * 9, [0, 1, 0, 0, 0, 6, 0, 0, 0x21], [0xFF] * 9]
passed = failed = 0


def load(name, area=os.path.join("ec", "live")):
    path = os.path.join(HERE, "..", area, name + ".py")
    spec = importlib.util.spec_from_loader(name, importlib.machinery.SourceFileLoader(name, path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def check(name, cond, detail=None):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(detail)}")


def memory():
    mem = {CANARY["va"]: CANARY["value"], PL["power_state"]: 3, PL["adapter"]: 130 << 16,
           PL["reasons"]: 0x0300, PL["ramp"]: 0}
    for base in (PL["cached_row"], PL["table_row"]):
        for n in range(3):
            mem[base + 4 * n] = int.from_bytes(ROW[4 * n:4 * n + 4], "little")
    return mem


def lit(**kw):
    """Illumination state for the fake: gate open, level 1, the token reading 1."""
    return {"gate": 0, "level": 1, "triggers": 3, "timeouts": [10, 0x45], "stored": 0, "bit4": 0, **kw}


def fake(st=None, props=None, mem=None, flip=(), refuse=False, deaf=False, kb=None, stuck=False, tokdeaf=False,
         recs=None, **kw):
    """The fake EC with every handler the tools use; st, props and kb are the caller's to inspect."""
    st = {"rpm": 2290, "loop_off": False, "mode": 4, "raw": [92, 107]} if st is None else st
    props = {p: 0 for p in PIDS} if props is None else props
    return fakeec.FakeEC(EC, {PEEK["cmd"]: fakeec.memory(PEEK, mem or memory(), flip),
                              LIST["cmd"]: fakeec.docklist(LIST, recs or RECS),
                              **fakeec.fan(FAN, st, refuse, deaf),
                              **fakeec.kbd(KBD, lit() if kb is None else kb, fakeec.properties(props), stuck, tokdeaf)},
                         **kw)


class Run:
    """One main() of a tool on a fake: exit code, stdout, stderr, systemctl and modprobe argvs."""

    def __init__(self, tmp, mod, argv, f, euid=0, dmi=None, serial=True, env=None, sleep=None, modprobe_rc=0):
        self.calls = calls = []
        self.probes = probes = []

        def systemctl(argv, **_):
            if argv[0] == "modprobe":
                probes.append(argv[1:])
                return types.SimpleNamespace(returncode=modprobe_rc)
            calls.append(argv[1:])
            return types.SimpleNamespace(returncode=0)

        with open(os.path.join(tmp, "dmi"), "w") as d:
            d.write((B["dmi_product"] if dmi is None else dmi) + "\n")
        board.DMI = d.name
        ecmailbox.Port = lambda: f
        ecmailbox.os.geteuid = lambda: euid
        ecmailbox.subprocess.run = systemctl
        if hasattr(mod, "time"):
            mod.time = types.SimpleNamespace(sleep=sleep or (lambda s: None), monotonic=time.monotonic)
        pre = ["--lock", os.path.join(tmp, "run", "lock"), "--timer", "hold.timer"] if serial else []
        sys.argv = [mod.TOOL, *pre, *argv]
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

    def cmds(self):
        """Commands after the gate's two canary peeks, each with the arguments it was triggered with."""
        return [(c, w) for c, w in self.f.sent[2:]]

    def clean(self):
        """The session's own duties: index back at 0 last, the timer stopped and started again."""
        return self.f.trace[-1] == RESTORE and self.calls == CYCLE and self.err.endswith("hold.timer: started again\n")


def common(tmp, mod, good):
    name = mod.TOOL
    r = Run(tmp, mod, [], fake())
    check(f"{name}: no arguments: usage on stderr, exit 2, no port access",
          r.rc == 2 and name in r.err and "[--lock" in r.err and not r.out and not r.f.trace and not r.calls,
          (r.rc, r.err))
    r = Run(tmp, mod, ["nosuch"], fake())
    check(f"{name}: unknown argument: usage, exit 2, no port access", r.rc == 2 and not r.f.trace, (r.rc, r.err))
    r = Run(tmp, mod, good + ["extra"], fake())
    check(f"{name}: one argument too many: usage, exit 2, no port access", r.rc == 2 and not r.f.trace, (r.rc, r.err))
    r = Run(tmp, mod, good, fake(), euid=1000)
    check(f"{name}: not root: not started, no port access, no systemctl",
          r.rc == 1 and r.err.startswith(f"{name}: not started, /dev/port needs root") and not r.f.trace
          and not r.calls, (r.rc, r.err))
    r = Run(tmp, mod, good, fake(), dmi="Latitude 5580")
    check(f"{name}: another machine: not started, no port access",
          r.rc == 1 and r.err.startswith(f"{name}: not started, this machine is") and not r.f.trace, (r.rc, r.err))
    r = Run(tmp, mod, good, fake(), env={"BOARD": "nosuchboard"})
    check(f"{name}: BOARD without a file: not started, no port access",
          r.rc == 1 and "no board file" in r.err and not r.f.trace, (r.rc, r.err))
    r = Run(tmp, mod, good, fake(mem={**memory(), CANARY["va"]: 0xDEAD}))
    check(f"{name}: wrong canary: STOPPED last, nothing sent but the canary peeks",
          r.rc == 1 and r.lines[-1].startswith(f"{name}: STOPPED: canary") and not r.cmds() and r.clean(),
          (r.rc, r.out, r.err))
    r = Run(tmp, mod, good, fake(), serial=False)
    check(f"{name}: no --lock, no --timer: runs, no systemctl, nothing on stderr",
          r.rc is None and not r.calls and not r.err and r.f.trace[-1] == RESTORE, (r.rc, r.err))


def test_pl(tmp):
    pl = load("ec-pl")
    common(tmp, pl, ["show"])
    r = Run(tmp, pl, ["show"], fake())
    want = pl.words(PL)
    raw = ROW.hex()
    decoded = f"k1 1 k2 2 PL1 3 W PL2 4 W +4 {5 | 6 << 8} +6 {7 | 8 << 8} +8 9 +9 10  raw {raw}"
    check("ec-pl show: exit 0, ten words then the three summary lines",
          r.rc is None and len(r.lines) == 13 and r.clean()
          and r.lines[10] == "cached row:      " + decoded
          and r.lines[11] == f"{PL['table_row_name']}:  " + decoded
          and r.lines[12] == "adapter 130 W, reason mask 0x0000, power state 3", (r.rc, r.lines[10:], r.err))
    check("ec-pl show: each word line is its address, value and label, in the board file's order",
          [ln.split()[0] for ln in r.lines[:10]] == [f"{va:#08x}" for va in want]
          and r.lines[0] == f"{PL['power_state']:#08x} 0x00000003  power state, byte 0 (3 = S0)", r.lines[:10])
    sent = [PEEK["base"] + (w[1] | w[2] << 8 | w[3] << 16) for c, w in r.cmds()]
    check("ec-pl show: 20 peeks, each word twice, none off the board file's list",
          [c for c, _ in r.cmds()] == [PEEK["cmd"]] * 20 and sent == [va for va in want for _ in (0, 1)], sent)
    r = Run(tmp, pl, ["show"], fake(flip=(PL["reasons"],)))
    check("ec-pl show: a word that reads differently twice: STOPPED last, no word printed",
          r.rc == 1 and r.lines[-1].startswith(f"ec-pl: STOPPED: {PL['reasons']:#x}:") and len(r.lines) == 1
          and r.clean(), (r.rc, r.out))
    r = Run(tmp, pl, ["show"], fake(never=True))
    check("ec-pl show: EC never ready: STOPPED, one command sent", r.rc == 1 and "EC busy" in r.lines[-1]
          and len(r.f.sent) == 1 and r.clean(), (r.rc, r.out))


def test_dockcfg(tmp):
    dc = load("ec-dockcfg")
    common(tmp, dc, ["get"])
    cmd = DOCK["cmd"]

    def window(op, pid, val):
        return [op, pid & 0xFF, pid >> 8, 0, 0, 1, val]

    props = {p: 0 for p in PIDS}
    props[0x412] = 1
    r = Run(tmp, dc, ["get"], fake(props=props))
    check("ec-dockcfg get: one line per PID, no OK line, exit 0",
          r.rc is None and len(r.lines) == len(PIDS) and r.clean()
          and r.lines[1] == "pid 0x0612 (vbat 0x19 mask 0x40, pd bit 1): status 0x00 value 0x00"
          and r.lines[0].startswith("pid 0x06de (vbat 0x26 mask 0x10, pd bit -)")
          and r.lines[5].endswith("value 0x01"), (r.rc, r.lines, r.err))
    check("ec-dockcfg get: one property get per PID, nothing set",
          [(c, w[:7]) for c, w in r.cmds()] == [(cmd, window(0, p, 0)) for p in PIDS]
          and props == {**{p: 0 for p in PIDS}, 0x412: 1}, r.cmds())

    props = {p: 0 for p in PIDS}
    r = Run(tmp, dc, ["set", "0x612", "1"], fake(props=props))
    check("ec-dockcfg set: the set line, every PID, OK last",
          r.rc is None and len(r.lines) == len(PIDS) + 2 and r.clean()
          and r.lines[0] == "set pid 0x0612 = 0x01: status 0x00"
          and r.lines[-1] == "ec-dockcfg: OK pid 0x0612 reads 0x01", (r.rc, r.lines))
    check("ec-dockcfg set: one set, then the gets; only that field changed",
          [(c, w[:7]) for c, w in r.cmds()] == [(cmd, window(1, 0x612, 1))] + [(cmd, window(0, p, 0)) for p in PIDS]
          and props == {**{p: 0 for p in PIDS}, 0x612: 1}, props)

    props = {p: 0 for p in PIDS}
    r = Run(tmp, dc, ["set", "0x412", "7"], fake(props=props))
    check("ec-dockcfg set, a three-bit field at its top value: sent as 7, OK last, the other fields as they were",
          r.rc is None and r.cmds()[0][1][:7] == window(1, 0x412, 7) and r.clean()
          and r.lines[-1] == "ec-dockcfg: OK pid 0x0412 reads 0x07"
          and props == {**{p: 0 for p in PIDS}, 0x412: 7}, (r.rc, r.lines, props))

    for argv, why in ((["set", "0x999", "1"], "is not one of"), (["set", "612", "2"], "is a field of mask 0x40: 0..1"),
                      (["set", "0x412", "8"], "0..7"), (["set", "0x612", "-1"], "0..1")):
        r = Run(tmp, dc, argv, fake())
        check(f"ec-dockcfg {' '.join(argv)}: not started, no port access, no systemctl",
              r.rc == 1 and r.err.startswith("ec-dockcfg: not started, pid ") and why in r.err
              and not r.f.trace and not r.calls, (r.rc, r.err))
    for argv in (["set", "zz", "1"], ["set", "0x612", "one"], ["set", "0x612"]):
        r = Run(tmp, dc, argv, fake())
        check(f"ec-dockcfg {' '.join(argv)}: usage, exit 2, no port access", r.rc == 2 and not r.f.trace, (r.rc, r.err))

    props = {p: 0 for p in PIDS if p != 0x612}
    r = Run(tmp, dc, ["set", "0x612", "1"], fake(props=props))
    check("ec-dockcfg set the EC answers with a status: every PID still read, STOPPED last",
          r.rc == 1 and len(r.lines) == len(PIDS) + 2 and r.clean()
          and r.lines[-1].startswith("ec-dockcfg: STOPPED: pid 0x612: the set of 0x01 got status 0x01"),
          (r.rc, r.lines))


def test_fan(tmp):
    fn = load("ec-fan")
    common(tmp, fn, ["rpm"])
    c, lp, md = FAN["cmd"], FAN["loop"], FAN["mode"]

    def short(r):
        """(command, its first two argument bytes) per command after the gate."""
        return [(k, w[:2]) for k, w in r.cmds()]

    r = Run(tmp, fn, ["rpm"], fake())
    check("ec-fan rpm: the line the log readers parse, nothing else",
          r.rc is None and r.out == "rpm 2290  state 1  raw (92, 107)\n" and r.clean(), (r.rc, r.out, r.err))
    check("ec-fan rpm: tach, state, raw; 0 at index 0x13 each time",
          short(r) == [(c, [FAN["tach"], 0]), (c, [FAN["state"], 0]), (c, [FAN["raw"], 0])], short(r))

    st = {"rpm": 0, "loop_off": True, "mode": 4, "raw": [0, 0]}
    r = Run(tmp, fn, ["loop"], fake(st))
    check("ec-fan loop: off", r.rc is None and r.out == "loop off\n" and [k for k, _ in r.cmds()] == [lp["cmd"]]
          and r.cmds()[0][1][0] == lp["state"] and st["loop_off"], (r.out, r.cmds()))
    r = Run(tmp, fn, ["loop"], fake())
    check("ec-fan loop: on", r.rc is None and r.out == "loop on\n", r.out)

    r = Run(tmp, fn, ["mode"], fake())
    check("ec-fan mode: the name and the raw mask, one get", r.rc is None and r.out == "mode quiet (raw 0x04)\n"
          and [(k, w[0]) for k, w in r.cmds()] == [(md["cmd"], md["get"])], (r.out, r.cmds()))
    for raw in (0, 0x0C, 0x10):
        st = {"rpm": 0, "loop_off": False, "mode": raw, "raw": [0, 0]}
        r = Run(tmp, fn, ["mode"], fake(st))
        check(f"ec-fan mode: raw {raw:#04x} is no mode", r.rc is None and r.out == f"mode ? (raw {raw:#04x})\n", r.out)

    st = {"rpm": 0, "loop_off": False, "mode": 4, "raw": [0, 0]}
    r = Run(tmp, fn, ["mode", "performance"], fake(st))
    check("ec-fan mode performance: set with the mask at 0x13, read back, OK last",
          r.rc is None and r.lines == ["ec-fan: OK mode performance (raw 0x08)"] and st["mode"] == 8 and r.clean()
          and short(r)[0] == (md["cmd"], [md["set"], 8]) and r.cmds()[1][1][0] == md["get"], (r.out, short(r)))
    r = Run(tmp, fn, ["mode", "performance"], fake(deaf=True))
    check("ec-fan mode performance, the EC keeps its mode: STOPPED",
          r.rc == 1 and r.lines[-1].startswith("ec-fan: STOPPED: asked for performance, the EC reads back mode quiet")
          and r.clean(), (r.rc, r.out))
    r = Run(tmp, fn, ["mode", "turbo"], fake())
    check("ec-fan mode turbo: usage, exit 2, no port access", r.rc == 2 and not r.f.trace, (r.rc, r.err))

    slept = []
    st = {"rpm": 2290, "loop_off": False, "mode": 4, "raw": [0, 0]}
    r = Run(tmp, fn, ["set", "3000"], fake(st), sleep=slept.append)
    check("ec-fan set 3000: loop off, target, settle, tach; OK names the loop",
          r.rc is None and st == {**st, "rpm": 3000, "loop_off": True} and slept == [fn.SETTLE_S] and r.clean()
          and r.lines == ["ec-fan: OK target 3000 rpm, tach 3000 after 3 s; the EC fan loop is off until `ec-fan auto`"],
          (r.rc, r.out, st))
    check("ec-fan set 3000: loop-off, the explicit class with the rpm, tach",
          [(k, w[:5] if k == c else w[:1]) for k, w in r.cmds()]
          == [(lp["cmd"], [lp["off"]]), (c, [FAN["target"], 0, FAN["explicit"], 3000 & 0xFF, 3000 >> 8]),
              (c, [FAN["tach"], 0, FAN["explicit"], 3000 & 0xFF, 3000 >> 8])], r.cmds())
    st = {"rpm": 2290, "loop_off": False, "mode": 4, "raw": [0, 0]}
    r = Run(tmp, fn, ["set", "0"], fake(st))
    check("ec-fan set 0: the fan stops", r.rc is None and st["rpm"] == 0 and st["loop_off"]
          and "target 0 rpm, tach 0 " in r.out, (r.out, st))
    for rpm in ("500", "7000", "-1"):
        r = Run(tmp, fn, ["set", rpm], fake())
        check(f"ec-fan set {rpm}: not started, no port access, no systemctl",
              r.rc == 1 and r.err.startswith(f"ec-fan: not started, {rpm} rpm is neither 0 nor ")
              and not r.f.trace and not r.calls, (r.rc, r.err))
    for argv in (["set"], ["set", "fast"], ["auto", "now"]):
        r = Run(tmp, fn, argv, fake())
        check(f"ec-fan {' '.join(argv)}: usage, exit 2, no port access", r.rc == 2 and not r.f.trace, (r.rc, r.err))

    st = {"rpm": 2290, "loop_off": False, "mode": 4, "raw": [0, 0]}
    r = Run(tmp, fn, ["set", "3000"], fake(st, refuse=True), sleep=slept.append)
    check("ec-fan set, the EC refuses the target: loop back on, then STOPPED saying so",
          r.rc == 1 and not st["loop_off"] and st["rpm"] == 2290 and r.clean()
          and r.lines == ["ec-fan: STOPPED: the EC refused the target 3000; EC fan loop back on; mailbox index back at 0"]
          and r.cmds()[-1][0] == lp["cmd"] and r.cmds()[-1][1][0] == lp["on"], (r.rc, r.out, st))

    ecmailbox.BUSY_S, keep = 0.05, ecmailbox.BUSY_S
    st = {"rpm": 2290, "loop_off": False, "mode": 4, "raw": [0, 0]}
    r = Run(tmp, fn, ["set", "3000"], fake(st, never={c}))
    check("ec-fan set, the EC never takes the target: loop back on, STOPPED",
          r.rc == 1 and not st["loop_off"] and r.clean()
          and r.lines[-1].startswith(f"ec-fan: STOPPED: cmd {c:#04x}: EC busy after 0.05 s; EC fan loop back on"),
          (r.rc, r.out, st))
    st = {"rpm": 2290, "loop_off": False, "mode": 4, "raw": [0, 0]}
    r = Run(tmp, fn, ["set", "3000"], fake(st, never={lp["cmd"]}))
    check("ec-fan set, the EC never takes the loop switch: no target sent, STOPPED names `ec-fan auto`",
          r.rc == 1 and r.clean() and [k for k, _ in r.cmds()] == [lp["cmd"]] * 2
          and "the EC did not take the loop-on either, run `ec-fan auto`" in r.lines[-1], (r.rc, r.out, r.cmds()))
    ecmailbox.BUSY_S = keep

    def interrupt(s):
        raise KeyboardInterrupt

    st = {"rpm": 2290, "loop_off": False, "mode": 4, "raw": [0, 0]}
    r = Run(tmp, fn, ["set", "3000"], fake(st), sleep=interrupt)
    check("ec-fan set, Ctrl-C during the settle: loop back on and said so, index at 0, the interrupt passes on",
          r.raised == "KeyboardInterrupt" and not st["loop_off"] and r.cmds()[-1][1][0] == lp["on"]
          and r.f.trace[-1] == RESTORE and r.calls == CYCLE
          and r.err == "ec-fan: EC fan loop back on\nhold.timer: started again\n", (r.raised, st, r.err))

    st = {"rpm": 3000, "loop_off": True, "mode": 4, "raw": [0, 0]}
    r = Run(tmp, fn, ["auto"], fake(st))
    check("ec-fan auto: loop on, OK", r.rc is None and not st["loop_off"] and r.lines == ["ec-fan: OK EC fan loop on"]
          and [(k, w[0]) for k, w in r.cmds()] == [(lp["cmd"], lp["on"])] and r.clean(), (r.out, r.cmds()))


def locked(tmp):
    """Whether a second descriptor finds the session's lock taken."""
    fd = os.open(os.path.join(tmp, "run", "lock"), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def test_fanlog(tmp):
    fl = load("fan-log", "thermal")
    d = os.path.join(tmp, "fl")
    temps = [44, 43, 45, 47, 37]
    sel, val, n = SENSORS["select"], SENSORS["value"], len(SENSORS["names"])
    line = "pkg 50C kdrt 44/43/45/47/37 rpm 2290  state 1  raw (92, 107)"
    c, md = FAN["cmd"], FAN["mode"]

    def put(path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text + "\n")

    def ram(polls=()):
        r = fakeec.FakeRam(SENSORS, temps, polls)
        ecram.Ram = lambda: r
        return r

    zone = os.path.join(d, "th", "thermal_zone1")
    put(os.path.join(d, "th", "thermal_zone0", "type"), "acpitz")
    put(os.path.join(d, "th", "thermal_zone0", "temp"), "40000")
    put(os.path.join(zone, "type"), "x86_pkg_temp")
    put(os.path.join(zone, "temp"), "50999")
    put(os.path.join(d, "ps", "AC", "online"), "1")
    put(os.path.join(d, "bios"), "1.2.3")
    put(os.path.join(d, "write_support"), "Y")
    os.makedirs(os.path.join(d, "none"))
    fl.ZONES, fl.SUPPLY = os.path.join(d, "th"), os.path.join(d, "ps")
    fl.BIOS, ecram.WRITE_SUPPORT = os.path.join(d, "bios"), os.path.join(d, "write_support")
    try:
        ram()
        common(tmp, fl, ["once"])

        m = ram()
        r = Run(tmp, fl, ["once"], fake())
        check("fan-log once: the sample line and nothing else, exit 0", r.rc is None and r.out == line + "\n" and r.clean(),
              (r.rc, r.out, r.err))
        check("fan-log once: each sensor selected and read twice, in the board file's order",
              m.trace == [x for i in range(n) for x in (("w", sel, i), ("r", val)) * 2], m.trace)
        check("fan-log once: tach, state, raw from the fan block; ec_sys left as it is",
              [(k, w[0]) for k, w in r.cmds()] == [(c, FAN["tach"]), (c, FAN["state"]), (c, FAN["raw"])]
              and not r.probes, (r.cmds(), r.probes))

        m = ram(polls={2})
        r = Run(tmp, fl, ["once"], fake())
        check("fan-log once, a thermal zone poll between a select and its read: the pair is read again, the value is right",
              r.rc is None and r.out == line + "\n" and m.reads == 2 * n + 2, (r.out, m.reads))

        m = ram(polls={2, 4, 6})
        r = Run(tmp, fl, ["once"], fake())
        check("fan-log once, three tries that disagree: `?` for that sensor, the rest printed, STOPPED, exit 1",
              r.rc == 1 and r.lines[0] == line.replace("44/43/", "44/?/") and m.reads == 2 * n + 4 and r.clean()
              and r.lines[-1].startswith("fan-log: STOPPED: the sample is incomplete"), (r.rc, r.out, m.reads))

        ram()
        ecmailbox.BUSY_S, keep = 0.05, ecmailbox.BUSY_S
        r = Run(tmp, fl, ["once"], fake(never={c}))
        check("fan-log once, the fan block never answers: temperatures printed, `rpm ? (why)`, STOPPED",
              r.rc == 1 and r.lines[0] == f"pkg 50C kdrt 44/43/45/47/37 rpm ? (cmd {c:#04x}: EC busy after 0.05 s)"
              and r.lines[-1].startswith("fan-log: STOPPED: the sample is incomplete") and r.clean(), (r.rc, r.out))
        ecmailbox.BUSY_S = keep

        put(os.path.join(zone, "temp"), "")
        r = Run(tmp, fl, ["once"], fake())
        check("fan-log once, the zone gives no number: `pkg ?C`, STOPPED",
              r.rc == 1 and r.lines[0] == line.replace("pkg 50C", "pkg ?C"), (r.rc, r.out))
        put(os.path.join(zone, "temp"), "50999")

        fl.ZONES = os.path.join(d, "none")
        r = Run(tmp, fl, ["once"], fake())
        check("fan-log once, no x86_pkg_temp zone: not started, no port access, no systemctl",
              r.rc == 1 and r.err.startswith("fan-log: not started, no x86_pkg_temp thermal zone")
              and not r.f.trace and not r.calls, (r.rc, r.err))
        fl.ZONES = os.path.join(d, "th")

        put(ecram.WRITE_SUPPORT, "N")
        r = Run(tmp, fl, ["once"], fake())
        check("fan-log once, ec_sys loaded without write support: unloaded and loaded with it",
              r.rc is None and r.probes == [["-r", "ec_sys"], ["ec_sys", "write_support=1"]], (r.rc, r.probes))
        ecram.WRITE_SUPPORT = os.path.join(d, "none", "write_support")
        r = Run(tmp, fl, ["once"], fake())
        check("fan-log once, ec_sys not loaded: loaded with write support, no unload",
              r.rc is None and r.probes == [["ec_sys", "write_support=1"]], (r.rc, r.probes))
        m = ram()
        r = Run(tmp, fl, ["once"], fake(), modprobe_rc=1)
        check("fan-log once, modprobe fails: STOPPED, EC RAM never touched",
              r.rc == 1 and r.lines == ["fan-log: STOPPED: modprobe ec_sys write_support=1 failed; mailbox index back at 0"]
              and not m.trace and r.clean(), (r.rc, r.out))
        ecram.WRITE_SUPPORT = os.path.join(d, "write_support")
        put(ecram.WRITE_SUPPORT, "Y")

        out = os.path.join(d, "a.log")
        for argv in (["log"], ["log", out, "0"], ["log", out, "soon"], ["log", out, "5", "6"]):
            r = Run(tmp, fl, argv, fake())
            check(f"fan-log {' '.join(argv[:1] + argv[2:])}: usage, exit 2, no port access",
                  r.rc == 2 and not r.f.trace and not os.path.exists(out), (r.rc, r.err))
        for path in (fl.BIOS, os.path.join(d, "nodir", "a.log")):
            r = Run(tmp, fl, ["log", path], fake())
            check(f"fan-log log {os.path.relpath(path, d)}: not started, no port access, no systemctl",
                  r.rc == 1 and r.err.startswith(f"fan-log: not started, {path} exists or its directory does not")
                  and not r.f.trace and not r.calls, (r.rc, r.err))

        ram()
        f = fake()
        waits = []

        def wait(s):  # the sensor settle sleeps through the same clock
            if s != fl.SETTLE_S:
                waits.append((s, f.trace[-1], locked(tmp)))

        r = Run(tmp, fl, ["log", out, "12"], f, sleep=wait)
        with open(out) as fh:
            saved = fh.read()
        check("fan-log log 12: the head, a sample at 0, 5 and 10 s, then done; exit 0",
              r.rc is None and len(r.lines) == 5 and r.clean()
              and r.lines[0].startswith("== fan-log 20")
              and r.lines[0].endswith(" bios 1.2.3, on AC, mode quiet (raw 0x04), sensors cpu/skin/mem/ngff/gpu")
              and r.lines[1:4] == ["0s " + line] * 3 and r.lines[4] == f"fan-log: done, 3 samples in {out}",
              (r.rc, r.lines, r.err))
        check("fan-log log: the file holds the head and the samples", saved == "\n".join(r.lines[:4]) + "\n", saved)
        check("fan-log log: two waits to the 5 s grid, index at 0 and the lock free in each",
              len(waits) == 2 and 4 < waits[0][0] <= 5 and 9 < waits[1][0] <= 10
              and all(w[1:] == (RESTORE, False) for w in waits), waits)
        check("fan-log log: one session; the mode once, then the fan block per sample",
              [k for k, _ in r.cmds()] == [md["cmd"]] + [c] * 9, [k for k, _ in r.cmds()])

        put(os.path.join(d, "ps", "AC", "online"), "0")
        out = os.path.join(d, "b.log")
        r = Run(tmp, fl, ["log", out, "1"], fake())
        check("fan-log log 1 on battery: one sample, the head says so",
              r.rc is None and ", on battery, " in r.lines[0] and r.lines[-1] == f"fan-log: done, 1 samples in {out}",
              (r.rc, r.lines))

        def interrupt(s):
            if s == fl.SETTLE_S:
                return
            waits.append(s)
            if len(waits) == 2:
                raise KeyboardInterrupt

        out = os.path.join(d, "c.log")
        del waits[:]
        r = Run(tmp, fl, ["log", out], fake(), sleep=interrupt)
        check("fan-log log, Ctrl-C in the second wait: done with two samples, exit 0, index at 0, timer started again",
              r.rc is None and r.raised is None and r.lines[-1] == f"fan-log: done, 2 samples in {out}" and r.clean()
              and not locked(tmp), (r.rc, r.raised, r.lines))

        out = os.path.join(d, "d.log")
        ecmailbox.BUSY_S = 0.05
        r = Run(tmp, fl, ["log", out], fake(never={md["cmd"]}))
        ecmailbox.BUSY_S = keep
        check("fan-log log, the EC never answers the mode read: STOPPED names the file left behind",
              r.rc == 1 and r.clean() and os.path.getsize(out) == 0
              and r.lines == [f"fan-log: STOPPED: cmd {md['cmd']:#04x}: EC busy after 0.05 s; 0 samples stay in {out}"
                              "; mailbox index back at 0"], (r.rc, r.lines))
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        shutil.rmtree(d)


def test_kbdlight(tmp):
    kl = load("ec-kbdlight")
    common(tmp, kl, ["show"])
    g, t, pid = KBD["gate"], KBD["token"], KBD["token"]["pid"]
    reads = [(g["cmd"], [g["sub"], g["read"]]), (t["cmd"], [0, pid & 0xFF, pid >> 8, 0, 0, 1, 0]),
             (KBD["cmd"], [KBD["level"]]), (KBD["cmd"], [KBD["state"]])]

    def short(r):
        """(command, the argument bytes the tool wrote) per command after the gate."""
        return [(c, w[:len(a)]) for (c, w), (_, a) in zip(r.cmds(), want)]

    want = reads
    kb = lit()
    r = Run(tmp, kl, ["show"], fake(kb=kb))
    check("ec-kbdlight show: the gate, the token, the level, the state decoded and raw; no OK line, exit 0",
          r.rc is None and r.clean() and r.lines == [
              "gate: 0x00 (1 = illumination commands and the key refused)",
              "token 0x0676: status 0x00 value 0x01",
              "level: status 0x00 level 1",
              "state: status 0x00 mode word 0x0040 (level 1) triggers 0x03 timeouts 10 s / 5 min stored byte 0x00",
              "state raw 0x11..0x1f: 00 00 40 00 03 0a 00 00 00 45 00 00 00 00 00"], (r.rc, r.lines, r.err))
    check("ec-kbdlight show: four commands, none of them a write; the EC's state as it was",
          len(r.cmds()) == 4 and short(r) == reads and kb == lit(), (r.cmds(), kb))

    kb = lit(level=2, timeouts=[0xC1, 0x82])
    r = Run(tmp, kl, ["show"], fake(kb=kb))
    check("ec-kbdlight show: a timeout byte of the fourth unit is `?`, hours are h",
          r.rc is None and r.lines[3].startswith("state: status 0x00 mode word 0x0100 (level 2)")
          and " timeouts ? / 2 h " in r.lines[3], r.lines)

    kb = lit(gate=1, level=2)
    r = Run(tmp, kl, ["show"], fake(kb=kb))
    check("ec-kbdlight show, the gate bit reads 1: the two refusals with no level and no state decoded, exit 0",
          r.rc is None and r.clean() and r.lines[0].startswith("gate: 0x01 ") and r.lines[2:] == [
              "level: status 0xff", "state: status 0xff",
              "state raw 0x11..0x1f: ff 00 00 00 00 00 00 00 00 00 00 00 00 00 00"], (r.rc, r.lines))
    check("ec-kbdlight show, the gate bit reads 1: the fake's level went to 0, as the docstring says of the EC",
          kb["level"] == 0, kb)

    want = [(g["cmd"], [g["sub"], 0])] + reads
    kb = lit(gate=1)
    r = Run(tmp, kl, ["gate", "0"], fake(kb=kb))
    check("ec-kbdlight gate 0: the write first, then the four reads; OK last",
          r.rc is None and r.clean() and len(r.cmds()) == 5 and short(r) == want and kb["gate"] == 0
          and r.lines[0] == "gate written: 0" and r.lines[-1] == "ec-kbdlight: OK gate reads 0", (r.rc, r.lines, r.cmds()))
    kb = lit(gate=1)
    r = Run(tmp, kl, ["gate", "0"], fake(kb=kb, stuck=True))
    check("ec-kbdlight gate 0, the bit stays 1: the reads printed, STOPPED last, exit 1",
          r.rc == 1 and r.clean() and len(r.lines) == 7
          and r.lines[-1].startswith("ec-kbdlight: STOPPED: the gate reads 0x01 after the write of 0"), (r.rc, r.lines))

    want = [(t["cmd"], [1, pid & 0xFF, pid >> 8, 0, 0, 1, 0])] + reads
    kb = lit()
    r = Run(tmp, kl, ["token", "0"], fake(kb=kb))
    check("ec-kbdlight token 0: the set with the value at 0x18, then the four reads; OK last",
          r.rc is None and r.clean() and len(r.cmds()) == 5 and short(r) == want and kb["bit4"] == 1
          and r.lines[0] == "token set to 0: status 0x00" and r.lines[2] == "token 0x0676: status 0x00 value 0x00"
          and r.lines[-1] == "ec-kbdlight: OK token reads 0", (r.rc, r.lines, r.cmds()))
    kb = lit(bit4=1)
    r = Run(tmp, kl, ["token", "1"], fake(kb=kb, tokdeaf=True))
    check("ec-kbdlight token 1, the token keeps reading 0: STOPPED last, exit 1",
          r.rc == 1 and r.clean()
          and r.lines[-1].startswith("ec-kbdlight: STOPPED: the set of 1 got status 0x00 and the token reads 0x00"),
          (r.rc, r.lines))

    for argv in (["gate"], ["gate", "2"], ["token", "on"], ["set676", "1"]):
        r = Run(tmp, kl, argv, fake())
        check(f"ec-kbdlight {' '.join(argv)}: usage, exit 2, no port access", r.rc == 2 and not r.f.trace, (r.rc, r.err))

    ecmailbox.BUSY_S, keep = 0.05, ecmailbox.BUSY_S
    r = Run(tmp, kl, ["gate", "1"], fake(never={g["cmd"]}))
    ecmailbox.BUSY_S = keep
    check("ec-kbdlight gate 1, the EC never takes the write: STOPPED, nothing sent after it",
          r.rc == 1 and r.clean() and len(r.cmds()) == 1
          and r.lines == [f"ec-kbdlight: STOPPED: cmd {g['cmd']:#04x}: EC busy after 0.05 s; mailbox index back at 0"],
          (r.rc, r.lines))


def test_docklist(tmp):
    dl = load("ec-docklist")
    common(tmp, dl, ["list"])
    c, build, nxt = LIST["cmd"], LIST["build"], LIST["next"]
    d = os.path.join(tmp, "usb")

    def dev(name, vid, pid):
        os.makedirs(os.path.join(d, name))
        for leaf, text in (("idVendor", vid), ("idProduct", pid)):
            with open(os.path.join(d, name, leaf), "w") as f:
                f.write(text + "\n")

    def subs(r):
        return [(k, w[0]) for k, w in r.cmds()]

    r = Run(tmp, dl, ["list"], fake())
    check("ec-docklist list: the build with its time and status, each record, done last; exit 0",
          r.rc is None and r.clean() and len(r.lines) == 5
          and r.lines[0].startswith("build: ") and r.lines[0].endswith(" ms, status 0x01")
          and r.lines[1:] == ["record 0: status 0x01  00 00 00 00 00 00 00 00 00",
                              "record 1: status 0x01  00 01 00 00 00 06 00 00 21",
                              "record 2: status 0x01  ff ff ff ff ff ff ff ff ff",
                              "ec-docklist: done, 2 records ahead of the end record"], (r.rc, r.lines, r.err))
    check("ec-docklist list: one build, a read per record up to the end record, no other command",
          subs(r) == [(c, build)] + [(c, nxt)] * 3, subs(r))

    r = Run(tmp, dl, ["list"], fake(recs=[[0] * 9, [2, 0, 2, 4, 0, 1, 1, 0, 0x16]]))
    check("ec-docklist list, no end record: the board file's count of reads, then STOPPED; exit 1",
          r.rc == 1 and r.clean() and subs(r) == [(c, build)] + [(c, nxt)] * LIST["records"]
          and r.lines[-1].startswith(f"ec-docklist: STOPPED: no record of 0xFF bytes among {LIST['records']}"),
          (r.rc, r.lines, subs(r)))

    ecmailbox.BUSY_S, keep = 0.05, ecmailbox.BUSY_S
    busy, dl.BUSY_S = dl.BUSY_S, 0.05
    r = Run(tmp, dl, ["list"], fake(never={c}))
    ecmailbox.BUSY_S, dl.BUSY_S = keep, busy
    check("ec-docklist list, the EC never finishes the build: STOPPED, no record read",
          r.rc == 1 and r.clean() and subs(r) == [(c, build)]
          and r.lines == [f"ec-docklist: STOPPED: cmd {c:#04x}: EC busy after 0.05 s; mailbox index back at 0"],
          (r.rc, r.lines))

    for argv in (["list", "0BDA:5413"], ["list", "5413"], ["show"]):
        r = Run(tmp, dl, argv, fake())
        check(f"ec-docklist {' '.join(argv)}: usage, exit 2, no port access", r.rc == 2 and not r.f.trace, (r.rc, r.err))

    dev("usb3", "1d6b", "0002")
    dev("3-2.3", "0bda", "5413")
    dev("3-2.3.5", "0bda", "b06f")
    os.makedirs(os.path.join(d, "3-2.3.5:1.0"))
    dl.USB = d
    try:
        f = fake()
        waits = []

        def tick(s):
            waits.append((f.trace[-1], locked(tmp)))
            if len(waits) == 3:
                dev("3-2.3.1", "0bda", "8153")
            if len(waits) == 7:
                shutil.rmtree(os.path.join(d, "3-2.3.5"))

        r = Run(tmp, dl, ["list", "0bda:5413"], f, sleep=tick)
        check("ec-docklist list <hub>: the hub's devices first, interfaces left out; the changes with their second; "
              "the hub again, then done",
              r.rc is None and r.clean() and r.lines[0] == "hub 0bda:5413: 3-2.3.5 0bda:b06f"
              and r.lines[5:] == ["+ 3 s: 3-2.3.1 0bda:8153 appeared", "+ 7 s: 3-2.3.5 0bda:b06f gone",
                                  "hub after 30 s: 3-2.3.1 0bda:8153",
                                  "ec-docklist: done, 2 records ahead of the end record"], (r.rc, r.lines, r.err))
        check("ec-docklist list <hub>: 30 waits of the watch, index at 0 and the lock free in each",
              len(waits) == dl.WATCH_S and all(w == (RESTORE, False) for w in waits), waits[:3])

        r = Run(tmp, dl, ["list", "dead:beef"], fake())
        check("ec-docklist list <hub>, no such hub: said before and after, the records still read, exit 0",
              r.rc is None and r.clean() and r.lines[0] == "hub dead:beef: not there"
              and r.lines[-2] == "hub after 30 s: not there" and subs(r) == [(c, build)] + [(c, nxt)] * 3,
              (r.rc, r.lines))

        shutil.rmtree(os.path.join(d, "3-2.3.1"))
        r = Run(tmp, dl, ["list", "0bda:5413"], fake())
        check("ec-docklist list <hub>, a hub with nothing below it: `no children`",
              r.rc is None and r.lines[0] == "hub 0bda:5413: no children"
              and r.lines[-2] == "hub after 30 s: no children", r.lines)
    finally:
        shutil.rmtree(d)


def test_batlog(tmp):
    bl = load("bat-log", "thermal")
    d = os.path.join(tmp, "bl")
    sel, pack, (lo, hi) = BAT["select"], BAT["pack"], BAT["block"]
    image = bytearray(ecram.SIZE)
    image[lo + 10:lo + 12] = (2981).to_bytes(2, "little")
    image[0x80:0x82] = (3031).to_bytes(2, "little")
    os.makedirs(d)
    ecram.WRITE_SUPPORT = os.path.join(d, "write_support")

    def support(text):
        with open(ecram.WRITE_SUPPORT, "w") as f:
            f.write(text + "\n")

    def ram(img=image):
        m = fakeec.FakeBattery(BAT, img)
        ecram.Ram = lambda: m
        return m

    def run(argv, **kw):
        return Run(tmp, bl, argv, fake(), serial=False, **kw)

    try:
        support("Y")
        m = ram()
        for argv in ([], ["once", "more"], ["log"], ["nosuch"]):
            r = run(argv)
            check(f"bat-log {' '.join(argv) or '(no arguments)'}: usage on stderr, exit 2, EC RAM not opened",
                  r.rc == 2 and "bat-log.py once" in r.err and not r.out and not m.trace, (r.rc, r.err))
        r = run(["once"], euid=1000)
        check("bat-log once, not root: not started, EC RAM not opened, no modprobe",
              r.rc == 1 and r.err.startswith("bat-log: not started, EC RAM through ec_sys needs root")
              and not m.trace and not r.probes, (r.rc, r.err))
        r = run(["once"], dmi="Latitude 5580")
        check("bat-log once, another machine: not started, EC RAM not opened",
              r.rc == 1 and r.err.startswith("bat-log: not started, this machine is") and not m.trace, (r.rc, r.err))
        r = run(["once"], env={"BOARD": "nosuchboard"})
        check("bat-log once, BOARD without a file: not started, EC RAM not opened",
              r.rc == 1 and "no board file" in r.err and not m.trace, (r.rc, r.err))

        r = run(["once"])
        check("bat-log once: the block and every word in range with its offset and degrees; exit 0",
              r.rc is None and not r.err and r.lines == [
                  f"block {lo:#04x}..{hi - 1:#04x}: " + bytes(image[lo:hi]).hex(" "),
                  f"candidates: {lo + 10:#04x} = 2981 (25.0 C), 0x80 = 3031 (30.0 C)"], (r.rc, r.lines, r.err))
        check("bat-log once: the pack selected, then one read of EC RAM; ec_sys left as it is; the mailbox not touched",
              m.trace == [("w", sel, pack), ("dump",)] and not r.probes and not r.f.trace and not r.calls,
              (m.trace, r.probes))

        m = ram(bytearray(ecram.SIZE))
        r = run(["once"])
        check("bat-log once, no word in range: `candidates: none`, exit 0",
              r.rc is None and r.lines[-1] == "candidates: none", (r.rc, r.lines))
        for w, said in ((2899, False), (2900, True), (3400, True), (3401, False)):
            img = bytearray(ecram.SIZE)
            img[0x40:0x42] = w.to_bytes(2, "little")
            ram(img)
            r = run(["once"])
            check(f"bat-log once: a word of {w} is {'a' if said else 'no'} candidate",
                  r.rc is None and (r.lines[-1] != "candidates: none") == said, r.lines)

        support("N")
        m = ram()
        r = run(["once"])
        check("bat-log once, ec_sys loaded without write support: unloaded, loaded with it, then the read",
              r.rc is None and r.probes == [["-r", "ec_sys"], ["ec_sys", "write_support=1"]] and len(m.trace) == 2,
              (r.rc, r.probes))
        m = ram()
        r = run(["once"], modprobe_rc=1)
        check("bat-log once, modprobe fails: STOPPED last, exit 1, EC RAM not opened",
              r.rc == 1 and r.lines == ["bat-log: STOPPED: modprobe ec_sys write_support=1 failed"] and not m.trace,
              (r.rc, r.lines))
        os.remove(ecram.WRITE_SUPPORT)
        m = ram()
        r = run(["once"])
        check("bat-log once, ec_sys not loaded: loaded with write support, nothing unloaded",
              r.rc is None and r.probes == [["ec_sys", "write_support=1"]], (r.rc, r.probes))
        support("Y")

        out = os.path.join(d, "a.log")
        for argv in (["log", out, "0"], ["log", out, "soon"], ["log", out, "5", "6"]):
            m = ram()
            r = run(argv)
            check(f"bat-log log <file> {' '.join(argv[2:])}: usage, exit 2, no file, EC RAM not opened",
                  r.rc == 2 and not m.trace and not os.path.exists(out), (r.rc, r.err))
        for path in (ecram.WRITE_SUPPORT, os.path.join(d, "nodir", "a.log")):
            m = ram()
            r = run(["log", path])
            check(f"bat-log log {os.path.relpath(path, d)}: not started, EC RAM not opened",
                  r.rc == 1 and r.err.startswith(f"bat-log: not started, {path} exists or its directory does not")
                  and not m.trace, (r.rc, r.err))

        m = ram()
        waits = []

        def wait(s):
            if s != bl.SETTLE_S:
                waits.append(s)

        r = run(["log", out, "25"], sleep=wait)
        with open(out) as fh:
            saved = fh.read().splitlines()
        shown = dict(enumerate(image))
        shown[sel] = pack
        row = "0 " + bytes(shown[i] for i in range(ecram.SIZE)).hex()
        check("bat-log log 25: a sample at 0, 10 and 20 s, each the seconds and 256 bytes; done last, exit 0",
              r.rc is None and not r.err and r.lines == [f"bat-log: done, 3 samples in {out}"] and saved == [row] * 3,
              (r.rc, r.lines, saved[:1]))
        check("bat-log log: the pack selected before every read; two waits to the 10 s grid",
              m.trace == [("w", sel, pack), ("dump",)] * 3 and len(waits) == 2 and 9 < waits[0] <= 10
              and 19 < waits[1] <= 20, (m.trace, waits))

        def interrupt(s):
            if s != bl.SETTLE_S:
                raise KeyboardInterrupt

        out = os.path.join(d, "b.log")
        ram()
        r = run(["log", out], sleep=interrupt)
        check("bat-log log, Ctrl-C in the first wait: done with one sample, exit 0",
              r.rc is None and r.raised is None and r.lines == [f"bat-log: done, 1 samples in {out}"], (r.rc, r.lines))

        class Gone(fakeec.FakeBattery):
            def dump(self):
                if len(self.trace) > 2:
                    raise OSError(5, "Input/output error")
                return super().dump()

        out = os.path.join(d, "c.log")
        m = Gone(BAT, image)
        ecram.Ram = lambda: m
        r = run(["log", out])
        check("bat-log log, EC RAM stops answering: STOPPED names the samples left in the file, exit 1",
              r.rc == 1 and len(r.lines) == 1 and r.lines[0].startswith("bat-log: STOPPED: ")
              and r.lines[0].endswith(f"; 1 samples stay in {out}"), (r.rc, r.lines))
    finally:
        shutil.rmtree(d)


def main():
    if len(sys.argv) != 1:
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(2)
    tmp = tempfile.mkdtemp()
    try:
        test_pl(tmp)
        test_dockcfg(tmp)
        test_fan(tmp)
        test_fanlog(tmp)
        test_kbdlight(tmp)
        test_docklist(tmp)
        test_batlog(tmp)
    finally:
        for name in ("dmi", os.path.join("run", "lock")):
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(tmp, name))
        with contextlib.suppress(OSError):
            os.rmdir(os.path.join(tmp, "run"))
        os.rmdir(tmp)
    print(f"{TOOL}: {'OK' if not failed else 'STOPPED:'} {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
