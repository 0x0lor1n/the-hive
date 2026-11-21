#!/usr/bin/env python3
"""Harness for the live EC tools on the fake EC: ec/live/ec-fan.py, ec-pl.py, ec-dockcfg.py and thermal/fan-log.py.

    python3 scripts/tests/test-ec-live.py

Each tool runs through its own main(). Reads the board file. Writes a lock
file, a fake DMI file and fan-log's fake sysfs tree and logs in a temp dir it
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
import fakeec  # noqa: E402

TOOL = "test-ec-live"
B = board.load(TOOL)
EC = B["ec"]
FAN, PL, DOCK, SENSORS = EC["fan"], EC["pl"], EC["dock"], EC["sensors"]
PEEK, CANARY = EC["peek"], EC["canary"]
PIDS = [int(k, 16) for k in DOCK["pids"]]
RESTORE = ("w", EC["mailbox"]["idx"], 0)
CYCLE = [["is-active", "--quiet", "hold.timer"], ["stop", "hold.timer"], ["start", "hold.timer"]]
ROW = bytes(range(1, 13))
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


def fake(st=None, props=None, mem=None, flip=(), refuse=False, deaf=False, **kw):
    """The fake EC with every handler the three tools use; st and props are the caller's to inspect."""
    st = {"rpm": 2290, "loop_off": False, "mode": 4, "raw": [92, 107]} if st is None else st
    props = {p: 0 for p in PIDS} if props is None else props
    return fakeec.FakeEC(EC, {PEEK["cmd"]: fakeec.memory(PEEK, mem or memory(), flip),
                              DOCK["cmd"]: fakeec.properties(props),
                              **fakeec.fan(FAN, st, refuse, deaf)}, **kw)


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
          r.rc == 2 and f"{name} [--lock" in r.err and not r.out and not r.f.trace and not r.calls, (r.rc, r.err))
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
        fl.Ram = lambda: r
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
    fl.BIOS, fl.EC_SYS = os.path.join(d, "bios"), os.path.join(d, "write_support")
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

        put(fl.EC_SYS, "N")
        r = Run(tmp, fl, ["once"], fake())
        check("fan-log once, ec_sys loaded without write support: unloaded and loaded with it",
              r.rc is None and r.probes == [["-r", "ec_sys"], ["ec_sys", "write_support=1"]], (r.rc, r.probes))
        fl.EC_SYS = os.path.join(d, "none", "write_support")
        r = Run(tmp, fl, ["once"], fake())
        check("fan-log once, ec_sys not loaded: loaded with write support, no unload",
              r.rc is None and r.probes == [["ec_sys", "write_support=1"]], (r.rc, r.probes))
        m = ram()
        r = Run(tmp, fl, ["once"], fake(), modprobe_rc=1)
        check("fan-log once, modprobe fails: STOPPED, EC RAM never touched",
              r.rc == 1 and r.lines == ["fan-log: STOPPED: modprobe ec_sys write_support=1 failed; mailbox index back at 0"]
              and not m.trace and r.clean(), (r.rc, r.out))
        fl.EC_SYS = os.path.join(d, "write_support")
        put(fl.EC_SYS, "Y")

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
