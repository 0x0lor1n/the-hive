#!/usr/bin/env python3
"""Harness for the platform probes on fakes: platform/pcie-acs.py, pcie-path.py, tbt-osup.py, tbt-force-pwr.py,
igd-backlight.py, hda-coef.py, cmos-dump.py, dock-ec.py, dock-state.py, dpcd-watch.py, wol-send.py, dell-tokens.py.

    python3 scripts/tests/test-platform.py

Each probe runs through its own main(). PCI config space, the iGPU's BAR and
/dev/mem are files in a fake sysfs tree, so the probes' own reads and writes
run on them; the codec, the CMOS ports, fwupdtool, journalctl and the socket
are stand-ins. Reads the board file. Writes that tree and the logs in a temp
dir it removes. Opens no device, sends no packet and calls no other tool.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import shutil
import struct
import subprocess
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
import pcibus  # noqa: E402

TOOL = "test-platform"
B = board.load(TOOL)
P = B["platform"]
RP, IGD, PAD, CODEC = P["tbt_root_port"], P["igd"], P["tbt_force_pwr"], P["codec"]
UP, DOWN = "04:00.0", ["05:00.0", "05:01.0", "05:02.0"]
EXP, PMC, AER, ACS = 0x40, 0x80, 0x100, 0x140
LNKCTL, LNKSTA, LNKCTL2 = EXP + 0x10, EXP + 0x12, EXP + 0x30
TBT2PCIE, PCIE2TBT = 0x548, 0x54C
BAR_SIZE = 0xC9000
# 24 MHz / 128 / 200 Hz = 937 in the high word, half of it in the low one.
PWM_200HZ = 937 << 16 | 468
passed = failed = 0
tmp = ""


def load(name):
    path = os.path.join(HERE, "..", "platform", name + ".py")
    spec = importlib.util.spec_from_loader(name, importlib.machinery.SourceFileLoader(name, path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def check(name, cond, detail=None):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(detail)}")


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(data, (bytes, bytearray)) else "w") as f:
        f.write(data)


class Cfg(pcibus.Config):
    """The real config access on a file, with a log of the writes and a device's reaction to one."""
    log, deaf, react = [], False, None

    def wr(self, off, n, v):
        Cfg.log.append((self.bdf, off, n, v))
        if not Cfg.deaf:
            super().wr(off, n, v)
        if Cfg.react:
            Cfg.react(self, off, v)

    def poke(self, off, n, v):
        os.pwrite(self.fd, v.to_bytes(n, "little"), off)


class Map(pcibus.Mmio):
    log, deaf = [], False

    def wr(self, off, v):
        Map.log.append((off, v))
        if not Map.deaf:
            super().wr(off, v)


pcibus.Config, pcibus.Mmio = Cfg, Map


def cfg(dev, kind=4, slot=1, speed=3, target=3, top=3, up=1, size=4096, acs=True):
    """A port's config space: PCIe at 0x40, PM at 0x80, AER at 0x100, ACS at 0x140."""
    c = bytearray(size)
    struct.pack_into("<HH", c, 0, 0x8086, dev)
    c[0x06], c[0x34] = 0x10, EXP
    c[EXP:EXP + 2] = bytes([pcibus.EXP, PMC])
    struct.pack_into("<H", c, EXP + 2, 2 | kind << 4 | slot << 8)
    struct.pack_into("<I", c, EXP + 0x0C, top | 4 << 4)
    struct.pack_into("<HH", c, LNKCTL, 0x0040, speed | 4 << 4 | up << 13)
    struct.pack_into("<H", c, LNKCTL2, target)
    c[PMC:PMC + 2] = bytes([pcibus.PM, 0])
    struct.pack_into("<H", c, PMC + 4, 0x0008)
    if size > AER:
        struct.pack_into("<I", c, AER, pcibus.AER | 1 << 16 | (ACS if acs else 0) << 20)
        if acs:
            struct.pack_into("<IHHI", c, ACS, pcibus.ACS | 1 << 16, 0x001F, 0, 0x0000000F)
    return c


def dev(bdf, ident, config, sec=None, **attrs):
    d = os.path.join(pcibus.SYSFS, "0000:" + bdf)
    v, i = ident.split(":")
    for leaf, val in {"vendor": "0x" + v, "device": "0x" + i, **attrs}.items():
        put(os.path.join(d, leaf), val + "\n")
    if sec is not None:
        put(os.path.join(d, "secondary_bus_number"), f"{sec}\n")
    put(os.path.join(d, "config"), config)
    return d


def tree(root=None, root_id=None, up=None, up_id=None, controller=True, bar=BAR_SIZE, driver=None, igd_id=None):
    """The fake sysfs: the root port, the controller's four bridges below it, the iGPU with its BAR 0."""
    pcibus.SYSFS = os.path.join(tmp, "pci")
    shutil.rmtree(pcibus.SYSFS, ignore_errors=True)
    dev(RP["bdf"], root_id or RP["id"], root or cfg(0xA114), sec=4, current_link_speed="8.0 GT/s PCIe",
        current_link_width="2")
    if controller:
        dev(UP, up_id or P["tbt_bridge"], up or cfg(0x15DA, kind=5, slot=0), sec=5)
        for n, bdf in enumerate(DOWN):
            dev(bdf, P["tbt_bridge"], cfg(0x15DA, kind=6), sec=6 + n)
        dev("05:04.0", "8086:1234", cfg(0x1234, kind=6))
    d = dev(IGD["bdf"], igd_id or IGD["id"], cfg(0x591D, size=256))
    put(os.path.join(d, "resource0"), bytes(bar))
    if driver:
        os.makedirs(os.path.join(tmp, "drivers", driver), exist_ok=True)
        os.symlink(os.path.join(tmp, "drivers", driver), os.path.join(d, "driver"))


def conf(bdf, off, n):
    with open(pcibus.path(bdf, "config"), "rb") as f:
        f.seek(off)
        return int.from_bytes(f.read(n), "little")


def whole(bdf, leaf="config"):
    with open(pcibus.path(bdf, leaf), "rb") as f:
        return f.read()


class Run:
    """One main() of a probe on the fakes: exit code, stdout, stderr."""

    def __init__(self, mod, argv, euid=0, dmi=None, sleep=None, clock=None):
        Cfg.log, Map.log = [], []
        put(os.path.join(tmp, "dmi"), (B["dmi_product"] if dmi is None else dmi) + "\n")
        board.DMI = os.path.join(tmp, "dmi")
        os.geteuid = lambda: euid
        if hasattr(mod, "time"):
            mod.time = clock or types.SimpleNamespace(sleep=sleep or (lambda s: None), monotonic=time.monotonic,
                                                      strftime=time.strftime)
        sys.argv = [mod.TOOL, *argv]
        out, err, self.rc, self.raised = io.StringIO(), io.StringIO(), None, None
        keep = dict(os.environ)
        os.environ.pop("SUDO_UID", None)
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
        self.out, self.err = out.getvalue(), err.getvalue()
        self.lines = self.out.splitlines()
        self.cfg, self.map = list(Cfg.log), list(Map.log)
        Cfg.deaf = Map.deaf = False
        Cfg.react = None

    def quiet(self):
        return not self.cfg and not self.map

    def refused(self, *words):
        return self.rc == 1 and not self.out and "not started" in self.err and all(w in self.err for w in words)

    def stopped(self, *words):
        last = self.lines[-1] if self.lines else ""
        return self.rc == 1 and ": STOPPED: " in last and all(w in last for w in words)


def common(mod, good, gated=True):
    name = mod.TOOL
    for label, argv in (("no arguments", []), ("unknown argument", ["nosuch"]),
                        ("one argument too many", good + ["extra", "more"])):
        tree()
        r = Run(mod, argv)
        check(f"{name}: {label}: usage on stderr, exit 2, no write", r.rc == 2 and r.err.startswith(mod.__doc__.strip()[:40])
              and not r.out and r.quiet(), (r.rc, r.err[:200]))
    if not gated:
        return
    tree()
    r = Run(mod, good, euid=1000)
    check(f"{name}: not root: not started, exit 1, no write", r.refused("needs root") and r.quiet(), (r.rc, r.err))
    r = Run(mod, good, dmi="Another Machine")
    check(f"{name}: another machine: not started, exit 1, no write", r.refused("this machine is 'Another Machine'")
          and r.quiet(), (r.rc, r.err))


def test_acs():
    m = load("pcie-acs")
    bdf = RP["bdf"]
    common(m, ["show"])
    tree()
    before = whole(bdf)
    r = Run(m, ["show"])
    check("pcie-acs show: the capability, both control layouts and AER; no write, config unchanged",
          r.rc is None and r.lines[0] == "ACS at 0x140: capability 0x001f [SV TB RR CR UF]"
          and r.lines[1] == "  control dword at +8 0x0000000f [SV TB RR CR]"
          and r.lines[2] == "  standard control word at +6 0x0000 [-]" and r.lines[3].startswith("AER at 0x100:")
          and len(r.lines) == 4 and r.quiet() and whole(bdf) == before, (r.rc, r.lines, r.err))
    r = Run(m, ["sv0"])
    check("pcie-acs sv0: one write, the control dword without bit 0, read back, OK",
          r.rc is None and r.cfg == [(bdf, ACS + 8, 4, 0x0E)] and conf(bdf, ACS + 8, 4) == 0x0E
          and r.lines[-1] == f"pcie-acs: OK Source Validation off on {bdf}", (r.rc, r.cfg, r.lines))
    r = Run(m, ["sv1"])
    check("pcie-acs sv1: bit 0 set again, the other bits kept",
          r.rc is None and r.cfg == [(bdf, ACS + 8, 4, 0x0F)] and conf(bdf, ACS + 8, 4) == 0x0F
          and r.lines[-1] == f"pcie-acs: OK Source Validation on on {bdf}", (r.rc, r.cfg, r.lines))
    Cfg.deaf = True
    r = Run(m, ["sv0"])
    check("pcie-acs sv0, the port keeps its dword: STOPPED with both values, exit 1",
          r.stopped("reads back 0x0000000f", "not 0x0000000e") and len(r.cfg) == 1, (r.rc, r.lines))
    tree(root=cfg(0xA114, acs=False))
    r = Run(m, ["sv0"])
    check("pcie-acs sv0, no ACS capability: not started, no write", r.refused("no ACS capability") and r.quiet(),
          (r.rc, r.err))
    tree(root=cfg(0xA114, size=256))
    r = Run(m, ["show"])
    check("pcie-acs show, 256 bytes of config space: not started, no ACS capability", r.refused("no ACS capability"),
          (r.rc, r.err))
    tree(root_id="8086:a115")
    r = Run(m, ["sv0"])
    check("pcie-acs sv0, another device at the root port's address: not started, no write",
          r.refused(f"{bdf} is 8086:a115", RP["id"]) and r.quiet(), (r.rc, r.err))


def retrains(c, off, v):
    if off == LNKCTL and v & 0x20:
        c.poke(LNKSTA, 2, c.rd(LNKSTA, 2) & ~0xF | c.rd(LNKCTL2, 2) & 0xF)


def test_path():
    m = load("pcie-path")
    bdf = RP["bdf"]
    common(m, ["show"])
    tree()
    before = [whole(b) for b in [bdf, UP, *DOWN]]
    r = Run(m, ["show"])
    heads = [ln for ln in r.lines if not ln.startswith(" ")]
    check("pcie-path show: the root port, the upstream port and the three bridges with the controller's id; no write",
          r.rc is None and heads == [f"{bdf} {RP['id']}"] + [f"{b} {P['tbt_bridge']}" for b in [UP, *DOWN]]
          and "  type 4 slot 1 DevSta 0x0000" in r.lines and "  PMCSR 0x0008 (D0, PME_En 0, PME_St 0)" in r.lines
          and r.quiet() and before == [whole(b) for b in [bdf, UP, *DOWN]], (r.rc, r.lines[:12], r.err))
    check("pcie-path show: slot and root registers only where the port has them",
          sum("SltSta" in ln for ln in r.lines) == 4 and sum("RootCtl" in ln for ln in r.lines) == 1, r.lines)
    Cfg.react = retrains
    r = Run(m, ["gen2"])
    check("pcie-path gen2: target speed 2 in LnkCtl2, then the retrain bit, both on the root port; OK at 5 GT/s",
          r.rc is None and r.cfg == [(bdf, LNKCTL2, 2, 2), (bdf, LNKCTL, 2, 0x0060)]
          and r.lines[-1] == f"pcie-path: OK {bdf} at 5 GT/s" and [ln for ln in r.lines if not ln.startswith(" ")][:2]
          == [f"{bdf} {RP['id']}", f"{UP} {P['tbt_bridge']}"], (r.rc, r.cfg, r.lines))
    r = Run(m, ["gen3"])
    check("pcie-path gen3, the link stays at 5 GT/s: STOPPED names the target left in LnkCtl2, exit 1",
          r.stopped("is not at 8 GT/s", "target speed 3") and conf(bdf, LNKCTL2, 2) & 0xF == 3, (r.rc, r.lines[-1:]))
    tree(root=cfg(0xA114, top=2, speed=2, target=2))
    r = Run(m, ["gen3"])
    check("pcie-path gen3, the port's LnkCap ends at speed 2: not started, no write",
          r.refused("max speed 2") and r.quiet(), (r.rc, r.err))
    tree(controller=False)
    r = Run(m, ["show"])
    check("pcie-path show, nothing below the root port: the root port alone",
          r.rc is None and [ln for ln in r.lines if not ln.startswith(" ")] == [f"{bdf} {RP['id']}"], (r.rc, r.lines))
    tree(up_id="8086:1578")
    r = Run(m, ["show"])
    check("pcie-path show, another bridge below the root port: not started", r.refused(f"{UP} is 8086:1578"),
          (r.rc, r.err))


def test_osup():
    m = load("tbt-osup")
    common(m, ["show"])
    send, clear = (UP, PCIE2TBT, 4, 0x0D), (UP, PCIE2TBT, 4, 0)

    def answers(on_send=None, on_clear=None):
        def react(c, off, v):
            if off == PCIE2TBT and (on_send if v else on_clear) is not None:
                c.poke(TBT2PCIE, 4, on_send if v else on_clear)
        return react

    tree()
    r = Run(m, ["show"])
    check("tbt-osup show: the upstream port's id and both registers; no write",
          r.rc is None and r.lines == [f"{UP} {P['tbt_bridge']} TBT2PCIE 0x00000000 PCIE2TBT 0x00000000"] and r.quiet(),
          (r.rc, r.lines, r.err))
    Cfg.react = answers(on_send=1, on_clear=0)
    r = Run(m, ["osup"])
    check("tbt-osup osup, the done bit comes: OS_UP with the valid bit, then 0; OK",
          r.rc is None and r.cfg == [send, clear] and r.lines[-1] == "tbt-osup: OK OS_UP sent, done bit set"
          and conf(UP, PCIE2TBT, 4) == 0, (r.rc, r.cfg, r.lines))
    tree()
    Cfg.react = answers(on_clear=0x0C)
    r = Run(m, ["osup"])
    check("tbt-osup osup, the command echoed only after the clear: OK, the 5 s without an answer printed",
          r.rc is None and r.cfg == [send, clear] and "no answer in 5 s: TBT2PCIE 0x00000000" in r.lines
          and r.lines[-1] == "tbt-osup: OK OS_UP sent, command echoed, no done bit", (r.rc, r.cfg, r.lines))
    tree()
    r = Run(m, ["osup"])
    check("tbt-osup osup, no answer at all: STOPPED, exit 1, PCIE2TBT cleared last",
          r.stopped("neither the done bit nor the command") and r.cfg == [send, clear] and conf(UP, PCIE2TBT, 4) == 0,
          (r.rc, r.cfg, r.lines))
    tree()
    Cfg.react = answers(on_send=0xFFFFFFFF)
    r = Run(m, ["osup"])
    check("tbt-osup osup, the controller drops off the bus: STOPPED, PCIE2TBT cleared last",
          r.stopped("the controller is gone") and r.cfg == [send, clear], (r.rc, r.cfg, r.lines))
    tree()

    def interrupt(s):
        raise KeyboardInterrupt

    r = Run(m, ["osup"], sleep=interrupt)
    check("tbt-osup osup, Ctrl-C in the wait: PCIE2TBT cleared before the interrupt leaves",
          r.raised == "KeyboardInterrupt" and r.cfg == [send, clear] and conf(UP, PCIE2TBT, 4) == 0, (r.raised, r.cfg))
    tree(controller=False)
    r = Run(m, ["osup"])
    check("tbt-osup osup, nothing below the root port: not started, no write",
          r.refused(f"nothing below {RP['bdf']}") and r.quiet(), (r.rc, r.err))
    tree(up_id="8086:1578")
    r = Run(m, ["osup"])
    check("tbt-osup osup, another bridge below the root port: not started, no write",
          r.refused(f"{UP} is 8086:1578") and r.quiet(), (r.rc, r.err))


def devmem(dw0):
    """A sparse stand-in for /dev/mem with the pad's DW0 at its real offset."""
    pcibus.DEVMEM = os.path.join(tmp, "mem")
    with open(pcibus.DEVMEM, "wb") as f:
        f.truncate(PAD["pcr"] + 0x1000)
        f.seek(PAD["pcr"] + PAD["dw0"])
        f.write(struct.pack("<I", dw0))


def pad_now():
    with open(pcibus.DEVMEM, "rb") as f:
        f.seek(PAD["pcr"] + PAD["dw0"])
        return struct.unpack("<I", f.read(4))[0]


def test_force_pwr():
    m = load("tbt-force-pwr")
    hi, lo, off = PAD["value"] | 1, PAD["value"], PAD["dw0"]
    devmem(hi)
    common(m, ["show"])
    link = f"root port {RP['bdf']} link 8.0 GT/s PCIe x2"
    tree()
    r = Run(m, ["show"])
    check("tbt-force-pwr show: DW0, TX and the root port's link; no write",
          r.rc is None and r.lines == [f"before DW0 {hi:#010x} TX 1", link] and r.quiet() and pad_now() == hi,
          (r.rc, r.lines, r.err))
    r = Run(m, ["0"])
    check("tbt-force-pwr 0: one write, DW0 with TX clear and the rest as read; OK",
          r.rc is None and r.map == [(off, lo)] and pad_now() == lo and r.lines[-1] == "tbt-force-pwr: OK TX 0"
          and f"after  DW0 {lo:#010x} TX 0" in r.lines, (r.rc, r.map, r.lines))
    r = Run(m, ["1"])
    check("tbt-force-pwr 1: one write, TX set; OK",
          r.rc is None and r.map == [(off, hi)] and pad_now() == hi and r.lines[-1] == "tbt-force-pwr: OK TX 1",
          (r.rc, r.map, r.lines))
    r = Run(m, ["pulse"])
    check("tbt-force-pwr pulse: low, the link read while low, then high; OK TX 1",
          r.rc is None and r.map == [(off, lo), (off, hi)] and r.lines == [
              f"before DW0 {hi:#010x} TX 1", f"low    DW0 {lo:#010x} TX 0", link, f"after  DW0 {hi:#010x} TX 1", link,
              "tbt-force-pwr: OK TX 1"], (r.rc, r.map, r.lines))
    devmem(hi | 2)
    r = Run(m, ["0"])
    check("tbt-force-pwr 0, the pad's RX bit reads 1: still the pad, RX kept in the write",
          r.rc is None and r.map == [(off, lo | 2)], (r.rc, r.map, r.lines))
    devmem(0x44000300)
    r = Run(m, ["0"])
    check("tbt-force-pwr 0, DW0 is not the board file's pad: STOPPED, exit 1, nothing written",
          r.stopped("0x44000300", f"{PAD['value']:#010x}", "nothing written") and not r.map and pad_now() == 0x44000300,
          (r.rc, r.map, r.lines))
    devmem(hi)
    Map.deaf = True
    r = Run(m, ["0"])
    check("tbt-force-pwr 0, the pad keeps TX: STOPPED, exit 1",
          r.stopped("TX reads back 1, wanted 0") and r.map == [(off, lo)], (r.rc, r.map, r.lines))

    def interrupt(s):
        raise KeyboardInterrupt

    r = Run(m, ["pulse"], sleep=interrupt)
    check("tbt-force-pwr pulse, Ctrl-C while low: TX driven high again before the interrupt leaves",
          r.raised == "KeyboardInterrupt" and r.map == [(off, lo), (off, hi)] and pad_now() == hi
          and "TX back to 1" in r.err, (r.raised, r.map, r.err))
    os.remove(pcibus.DEVMEM)
    r = Run(m, ["show"])
    check("tbt-force-pwr show, /dev/mem cannot be opened: not started", r.refused(pcibus.DEVMEM), (r.rc, r.err))


def bar(values=None):
    """BAR 0 of the fake iGPU as {offset: dword}, or set from one."""
    path = pcibus.path(IGD["bdf"], "resource0")
    if values is None:
        d = whole(IGD["bdf"], "resource0")
        return {o: struct.unpack_from("<I", d, o)[0] for o in range(0, len(d), 4) if d[o:o + 4] != bytes(4)}
    with open(path, "r+b") as f:
        for o, v in values.items():
            f.seek(o)
            f.write(struct.pack("<I", v))
    return None


def test_backlight():
    m = load("igd-backlight")
    common(m, ["show"])
    chicken, ctl1, ctl2, control = (m.REGS[k] for k in ("SOUTH_CHICKEN1", "BLC_PWM_PCH_CTL1", "BLC_PWM_PCH_CTL2",
                                                         "PP_CONTROL"))
    tree()
    bar({control: 0xABCD0003, chicken: 0x10})
    r = Run(m, ["show"])
    check("igd-backlight show: the eight registers; no write",
          r.rc is None and len(r.lines) == 8 and r.lines[1] == "PP_CONTROL        0xabcd0003" and r.quiet()
          and bar() == {control: 0xABCD0003, chicken: 0x10}, (r.rc, r.lines, r.err))
    r = Run(m, ["on"])
    check("igd-backlight on: the 128 increment, period and half duty for 200 Hz, the PWM enable, then bit 2 of "
          "PP_CONTROL; the other bits kept",
          r.rc is None and r.map == [(chicken, 0x11), (ctl2, PWM_200HZ), (ctl1, 0x80000000), (control, 0xABCD0007)]
          and bar() == {chicken: 0x11, ctl2: PWM_200HZ, ctl1: 0x80000000, control: 0xABCD0007}
          and r.lines[-1] == "igd-backlight: OK PWM 200 Hz at half duty, backlight enable set" and len(r.lines) == 18,
          (r.rc, r.map, r.lines[-3:]))
    check("igd-backlight: a frequency above 1875 Hz takes the 16 increment", m.pwm(1875) == (1, 100 << 16 | 50)
          and m.pwm(1876) == (0, 799 << 16 | 399), (m.pwm(1875), m.pwm(1876)))
    tree()
    Map.deaf = True
    r = Run(m, ["on"])
    check("igd-backlight on, the registers keep their values: STOPPED names the four, exit 1",
          r.stopped("SOUTH_CHICKEN1, BLC_PWM_PCH_CTL2, BLC_PWM_PCH_CTL1, PP_CONTROL", "did not read back"),
          (r.rc, r.lines[-1:]))
    tree(driver="i915")
    r = Run(m, ["on"])
    check("igd-backlight on, a driver bound to the iGPU: not started, no write",
          r.refused("is bound to i915") and r.quiet() and not bar(), (r.rc, r.err))
    r = Run(m, ["show"])
    check("igd-backlight show, a driver bound: the registers are still read", r.rc is None and len(r.lines) == 8,
          (r.rc, r.err))
    tree(bar=0x1000)
    r = Run(m, ["show"])
    check("igd-backlight show, BAR 0 shorter than the registers: not started", r.refused("BAR 0 of"), (r.rc, r.err))
    tree(igd_id="8086:5916")
    r = Run(m, ["on"])
    check("igd-backlight on, another iGPU: not started, no write",
          r.refused(f"{IGD['bdf']} is 8086:5916") and r.quiet(), (r.rc, r.err))


class FakeCodec:
    """Coefficient index and values per node; every verb is traced."""

    def __init__(self, fail_at=None):
        self.index, self.trace, self.fail_at = {0x20: 0x1B}, [], fail_at

    def verb(self, nid, verb, param=0):
        self.trace.append((nid, verb, param))
        if len(self.trace) == self.fail_at:
            raise OSError(5, "Input/output error")
        if verb == 0x500:
            self.index[nid] = param
            return 0
        if verb == 0xD00:
            return self.index.get(nid, 0)
        return (self.index[nid] * 3 + 1 if nid == 0x20 else 0) if verb == 0xC00 else 0


def test_hda():
    m = load("hda-coef")
    common(m, ["dump"])
    real = m.Codec
    m.SOUND, m.DEV = os.path.join(tmp, "sound"), os.path.join(tmp, "snd")
    name = f"hwC{CODEC['card']}D{CODEC['device']}"
    put(os.path.join(m.SOUND, name, "vendor_id"), f"{CODEC['vendor_id']:#010x}\n")
    put(os.path.join(m.DEV, name), b"")
    made = []

    def codec(fail_at=None):
        def make(path):
            made.append(FakeCodec(fail_at))
            return made[-1]
        return make

    m.Codec = codec()
    r = Run(m, ["dump", "0x20"])
    c = made[-1]
    check("hda-coef dump 0x20: 64 lines of nid, index, value and the count",
          r.rc is None and len(r.lines) == 65 and r.lines[0] == "0x20 00 0x1" and r.lines[16] == "0x20 10 0x31"
          and r.lines[-1] == "hda-coef: done, 1 nodes, non-zero: 0x20 (64)", (r.rc, r.lines[:2], r.lines[-1:], r.err))
    check("hda-coef dump 0x20: the index is read first and set last to what it was",
          c.trace[0] == (0x20, 0xD00, 0) and c.trace[-1] == (0x20, 0x500, 0x1B) and c.index[0x20] == 0x1B
          and len(c.trace) == 130, (c.trace[:2], c.trace[-1], len(c.trace)))
    r = Run(m, ["dump"])
    c = made[-1]
    check("hda-coef dump: 127 nodes of 64 lines, the non-zero node named, every node's index set back",
          r.rc is None and len(r.lines) == 127 * 64 + 1 and r.lines[-1] == "hda-coef: done, 127 nodes, non-zero: 0x20 (64)"
          and all(c.index[n] == (0x1B if n == 0x20 else 0) for n in range(1, 0x80)), (r.rc, len(r.lines), r.lines[-1:]))
    m.Codec = codec(fail_at=10)
    r = Run(m, ["dump", "0x20"])
    c = made[-1]
    check("hda-coef dump 0x20, a verb fails: STOPPED, exit 1, the index still set back",
          r.stopped("Input/output error") and c.trace[-1] == (0x20, 0x500, 0x1B), (r.rc, r.lines[-1:], c.trace[-1]))
    n = len(made)
    put(os.path.join(m.SOUND, name, "vendor_id"), "0x10ec0295\n")
    r = Run(m, ["dump"])
    check("hda-coef dump, another codec: not started, the hwdep node is not opened",
          r.refused("codec 0x10ec0295", f"{CODEC['vendor_id']:#010x}") and len(made) == n, (r.rc, r.err))
    os.remove(os.path.join(m.SOUND, name, "vendor_id"))
    r = Run(m, ["dump"])
    check("hda-coef dump, no such hwdep node: not started", r.refused(f"{name} is not there") and len(made) == n,
          (r.rc, r.err))
    for bad in ("0x80", "0", "zz"):
        r = Run(m, ["dump", bad])
        check(f"hda-coef dump {bad}: usage, exit 2", r.rc == 2 and len(made) == n, (r.rc, r.err[:80]))

    seen = []

    def ioctl(fd, req, buf):
        seen.append((req, bytes(buf)))
        struct.pack_into("<I", buf, 4, 0x1234)

    m.Codec, m.fcntl = real, types.SimpleNamespace(ioctl=ioctl)
    got = real(os.path.join(m.DEV, name)).verb(0x20, 0x500, 0x10)
    check("hda-coef: a verb is one HDA_IOCTL_VERB_WRITE of nid << 24 | verb << 8 | parameter, the answer its second word",
          seen == [(0xC0084811, struct.pack("<II", 0x20050010, 0))] and got == 0x1234, (seen, got))


class Cmos:
    def __init__(self, fail_at=None):
        self.trace, self.index, self.reads, self.fail_at = [], {0x70: 0, 0x72: 0}, 0, fail_at

    def wr(self, p, v):
        self.trace.append(("w", p, v))
        self.index[p] = v

    def rd(self, p):
        self.trace.append(("r", p))
        self.reads += 1
        if self.reads == self.fail_at:
            raise OSError(5, "Input/output error")
        return self.index[p - 1] ^ (0xFF if p == 0x73 else 0)


def test_cmos():
    m = load("cmos-dump")
    common(m, ["dump"])
    f = Cmos()
    ecmailbox.Port = lambda: f
    r = Run(m, ["dump"])
    writes = [(p, v) for op, p, *rest in f.trace if op == "w" for v in rest]
    check("cmos-dump dump: 16 lines of both banks, the clock bytes not read, 242 bytes",
          r.rc is None and len(r.lines) == 17 and r.lines[0] == "0:00  " + "-- " * 14 + "0e 0f"
          and r.lines[8] == "1:00  " + " ".join(f"{i ^ 0xFF:02x}" for i in range(16))
          and r.lines[-1] == "cmos-dump: done, 242 bytes", (r.rc, r.lines[:1], r.lines[8:9], r.lines[-1:], r.err))
    check("cmos-dump dump: index writes only, none below 0x0e on port 0x70 before the last, which leaves it at 0x0d",
          {p for p, _ in writes} == {0x70, 0x72} and writes[-1] == (0x70, 0x0D)
          and all(0x0E <= v < 0x80 for p, v in writes[:-1] if p == 0x70)
          and [v for p, v in writes if p == 0x72] == list(range(128)), writes[:3] + writes[-2:])
    f = Cmos(fail_at=50)
    r = Run(m, ["dump"])
    check("cmos-dump dump, a port read fails: STOPPED, exit 1, port 0x70 still left at 0x0d",
          r.stopped("Input/output error") and f.trace[-1] == ("w", 0x70, 0x0D) and len(r.lines) == 1,
          (r.rc, r.lines, f.trace[-1]))

    def closed():
        raise OSError(1, "Operation not permitted")

    ecmailbox.Port = closed
    r = Run(m, ["dump"])
    check("cmos-dump dump, /dev/port cannot be opened: not started", r.refused("/dev/port: Operation not permitted"),
          (r.rc, r.err))


DOCK_LOG = """\
17:44:40.100 FuEngine             loading plugins
17:44:40.200 FuDevice             disk Serial: DISKSERIAL0001
17:44:40.899 FuStruct             FuStructDellDockData:
  dock_configuration: 0x0
  dock_type: 0x4
  power_supply_wattage: 0xb4
  module_type: 0x3 [w130-tbt]
  board_id: 0x7
  port0_dock_status: 0x59
  port1_dock_status: 0x0
  dock_firmware_pkg_ver: 0x1030101
  module_serial: MODSERIAL0002
  original_module_serial: ORIGSERIAL0003
  service_tag: TAG0004
  marketing_name: WD19TBS
17:44:40.899 FuDevice             device overwriting name value: dock->WD19TBS
17:44:40.900 FuPluginDellDock     10 devices [0->9]
17:44:40.901 FuPluginDellDock     found thunderbolt dock, port mode: 1
17:44:40.950 FuDevice             Serial: TAG0004
"""
DOCK_SECRETS = ("DISKSERIAL0001", "MODSERIAL0002", "ORIGSERIAL0003", "TAG0004")


def test_dock_ec():
    m = load("dock-ec")
    out = os.path.join(tmp, "dock.log")
    calls = []

    def fwupdtool(log, hangs=False):
        def run(argv, stdout, stderr, timeout):
            calls.append(argv)
            stdout.write(log)
            stdout.flush()
            if hangs:
                raise subprocess.TimeoutExpired(argv, timeout)
        return types.SimpleNamespace(run=run, STDOUT=subprocess.STDOUT, TimeoutExpired=subprocess.TimeoutExpired)

    m.shutil = types.SimpleNamespace(which=lambda name: "/fake/" + name)
    m.subprocess = fwupdtool(DOCK_LOG)
    for label, argv in (("no arguments", []), ("no file", ["dump"]), ("unknown mode", ["read", out])):
        r = Run(m, argv)
        check(f"dock-ec: {label}: usage, exit 2, fwupdtool not called", r.rc == 2 and not calls and not r.out,
              (r.rc, r.err[:80]))
    r = Run(m, ["dump", out], euid=1000)
    check("dock-ec dump, not root: not started, fwupdtool not called, no file",
          r.refused("needs root") and not calls and not os.path.exists(out), (r.rc, r.err))
    r = Run(m, ["dump", out])
    check("dock-ec dump: one fwupdtool call without a plugin list, the data block and the plugin's lines, done",
          r.rc is None and calls == [["fwupdtool", "get-devices", "--show-all", "-vv"]]
          and r.lines[:8] == ["dock_configuration: 0x0", "dock_type: 0x4", "power_supply_wattage: 0xb4",
                              "module_type: 0x3 [w130-tbt]", "board_id: 0x7", "port0_dock_status: 0x59",
                              "port1_dock_status: 0x0", "dock_firmware_pkg_ver: 0x1030101"]
          and r.lines[8:] == ["marketing_name: WD19TBS", "10 devices [0->9]", "found thunderbolt dock, port mode: 1",
                              f"dock-ec: done, 19 lines in {out}"], (r.rc, calls, r.lines, r.err))
    with open(out) as f:
        kept = f.read()
    check("dock-ec dump: no serial and no service tag on stdout; the file holds the whole log",
          not any(s in r.out + r.err for s in DOCK_SECRETS) and kept == DOCK_LOG, r.out)
    n = len(calls)
    r = Run(m, ["dump", out])
    check("dock-ec dump, the file exists: not started, fwupdtool not called, the file unchanged",
          r.refused("exists") and len(calls) == n and open(out).read() == kept, (r.rc, r.err))
    r = Run(m, ["dump", os.path.join(tmp, "nodir", "x.log")])
    check("dock-ec dump, no such directory: not started, fwupdtool not called", r.refused() and len(calls) == n,
          (r.rc, r.err))
    os.remove(out)
    m.subprocess = fwupdtool("17:44:40.100 FuEngine             loading plugins\n")
    r = Run(m, ["dump", out])
    check("dock-ec dump, fwupd read no dock: STOPPED, exit 1, the log stays",
          r.stopped("dell_dock plugin read no dock", f"the log stays in {out}") and os.path.exists(out),
          (r.rc, r.lines))
    os.remove(out)
    m.subprocess = fwupdtool(DOCK_LOG, hangs=True)
    r = Run(m, ["dump", out])
    check("dock-ec dump, fwupdtool does not end: STOPPED names the limit, what was logged is still printed",
          r.stopped("did not end in 180 s") and "port0_dock_status: 0x59" in r.lines
          and not any(s in r.out for s in DOCK_SECRETS), (r.rc, r.lines))
    os.remove(out)
    m.shutil = types.SimpleNamespace(which=lambda name: None)
    r = Run(m, ["dump", out])
    check("dock-ec dump, no fwupdtool on PATH: not started, no file",
          r.refused("no fwupdtool on PATH") and not os.path.exists(out), (r.rc, r.err))


def systree(kind):
    """A nested sysfs for dock-state: a discrete controller below a root port, or one beside its root ports."""
    sysd = os.path.join(tmp, "sys")
    shutil.rmtree(sysd, ignore_errors=True)
    host = os.path.join(sysd, "devices", "pci0000:00")

    def link(bus, name, target):
        os.makedirs(os.path.join(sysd, "bus", bus, "devices"), exist_ok=True)
        os.symlink(target, os.path.join(sysd, "bus", bus, "devices", name))

    def pcidev(rel, ident, sec=None):
        d = os.path.join(host, rel)
        v, i = ident.split(":")
        attrs = {"vendor": "0x" + v, "device": "0x" + i, "class": "0x060400" if sec else "0x0c0340"}
        if sec:
            attrs |= {"secondary_bus_number": str(sec), "subordinate_bus_number": str(sec + 1),
                      "current_link_speed": "8.0 GT/s PCIe", "current_link_width": "2", "max_link_speed": "8.0 GT/s PCIe",
                      "resource": "0x0 0x0 0x0\n" * 13 + "0x2000 0x2fff 0x101\n0xd4000000 0xea0fffff 0x200\n0x0 0x0 0x0\n",
                      "aer_dev_correctable": "RxErr 0\nBadTLP 3\nTOTAL_ERR_COR 3"}
        for leaf, val in attrs.items():
            put(os.path.join(d, leaf), val + "\n")
        put(os.path.join(d, "config"), bytes(range(64)))
        link("pci", os.path.basename(rel), d)
        return d

    def domain(nhi):
        put(os.path.join(nhi, "domain0", "security"), "user\n")
        put(os.path.join(nhi, "domain0", "0-0", "vendor_name"), "INTEL\n")
        put(os.path.join(nhi, "domain0", "0-0", "authorized"), "1\n")
        link("thunderbolt", "domain0", os.path.join(nhi, "domain0"))
        link("thunderbolt", "0-0", os.path.join(nhi, "domain0", "0-0"))

    xhci = pcidev("0000:00:14.0", "8086:a12f")
    for rel, vals in (("usb1", ("1d6b", "0002", "480", "Linux", "xHCI Host Controller")),
                      (os.path.join("usb1", "1-1"), ("0bda", "5487", "480", "Dell", "Dock Hub"))):
        for leaf, val in zip(("idVendor", "idProduct", "speed", "manufacturer", "product"), vals):
            put(os.path.join(xhci, rel, leaf), val + "\n")
        link("usb", os.path.basename(rel), os.path.join(xhci, rel))
    os.makedirs(os.path.join(sysd, "bus", "usb", "drivers", "hub"))
    os.makedirs(os.path.join(xhci, "usb1", "1-1", "1-1:1.0"))
    os.symlink(os.path.join(sysd, "bus", "usb", "drivers", "hub"), os.path.join(xhci, "usb1", "1-1", "1-1:1.0", "driver"))
    link("usb", "1-1:1.0", os.path.join(xhci, "usb1", "1-1", "1-1:1.0"))
    if kind == "discrete":
        chain = "0000:00:1c.4"
        pcidev(chain, "8086:a114", sec=4)
        for bdf, sec in (("0000:04:00.0", 5), ("0000:05:00.0", 6)):
            chain = os.path.join(chain, bdf)
            pcidev(chain, "8086:15da", sec=sec)
        domain(pcidev(os.path.join(chain, "0000:06:00.0"), "8086:15d9"))
    elif kind == "integrated":
        nhi = pcidev("0000:00:0d.2", "8086:a73e")
        os.makedirs(os.path.join(nhi, "consumer:pci:0000:00:07.0"))
        pcidev("0000:00:07.0", "8086:a76e", sec=1)
        pcidev(os.path.join("0000:00:07.0", "0000:01:00.0"), "8086:0b26", sec=2)
        domain(nhi)
    put(os.path.join(sysd, "class", "dmi", "id", "bios_version"), "1.16.0\n")
    put(os.path.join(tmp, "proc", "uptime"), "100.00 200.00\n")
    return sysd


def test_dock_state():
    m = load("dock-state")
    calls = []
    log = ("[    1.0] kernel: thunderbolt 0000:06:00.0: enabling device\n[    1.1] kernel: e1000e: up\n"
           "[    1.2] kernel: pcieport 0000:00:1c.4: AER: Correctable error\n"
           "[    1.25] kernel: usb 1-1: SerialNumber: 0A1B2C3D\n"
           "[    1.3] kernel: i915 0000:00:02.0: [drm] *ERROR* CPU pipe A FIFO underrun\n")

    def journalctl(rc=0):
        def run(argv, **kw):
            calls.append(argv)
            return types.SimpleNamespace(returncode=rc, stdout=log if not rc else "", stderr="" if not rc else "no journal\n")
        return types.SimpleNamespace(run=run)

    m.shutil = types.SimpleNamespace(which=lambda name: "/fake/" + name)
    m.subprocess = journalctl()
    m.PROC = os.path.join(tmp, "proc")
    m.SYS = systree("discrete")
    for label, argv in (("no arguments", []), ("unknown mode", ["list"]), ("one argument too many", ["show", "a", "b"])):
        r = Run(m, argv)
        check(f"dock-state: {label}: usage, exit 2, journalctl not called", r.rc == 2 and not calls and not r.out,
              (r.rc, r.err[:80]))
    r = Run(m, ["show"], euid=1000, dmi="Another Machine")
    below = [ln.split()[0] for ln in r.lines[r.lines.index("pci below 00:1c.4:") + 1:] if ":" in ln.split()[0]
             and not ln.lstrip().startswith(("config", "AER", "io", "mem", "pref", "buses", "kernel"))][:4] \
        if "pci below 00:1c.4:" in r.lines else []
    check("dock-state show, a discrete controller, not root, on any machine: the tree from the root port above it",
          r.rc is None and below == ["00:1c.4", "04:00.0", "05:00.0", "06:00.0"]
          and r.lines[-1] == "dock-state: done, 2 USB devices, 4 PCI devices, 2 log lines", (r.rc, below, r.lines[-1:], r.err))
    check("dock-state show: USB devices with their drivers, a bridge's bus range, windows and non-zero AER counts",
          "usb1 on 0000:00:14.0 1d6b:0002 480 Mb/s 'Linux xHCI Host Controller' []" in r.lines
          and "  1-1 0bda:5487 480 Mb/s 'Dell Dock Hub' [hub]" in r.lines
          and "  buses 04..05 link 8.0 GT/s PCIe x2 (max 8.0 GT/s PCIe)" in r.lines and "  io 0x2000..0x2fff" in r.lines
          and "  mem 0xd4000000..0xea0fffff" in r.lines and "  AER correctable: BadTLP 3, TOTAL_ERR_COR 3" in r.lines
          and not any(ln.strip().startswith("pref") for ln in r.lines), r.lines)
    check("dock-state show: the kernel's bus lines of this boot only, no hostname asked for",
          calls == [["journalctl", "-k", "-b", "--no-hostname", "--no-pager", "-o", "short-monotonic"]]
          and sum("kernel: " in ln for ln in r.lines) == 2 and not any("e1000e" in ln or "FIFO" in ln for ln in r.lines),
          (calls, r.lines[-4:]))
    del calls[:]
    r = Run(m, ["show", "12:00:00"])
    check("dock-state show <since>: every kernel line since then but the FIFO underruns",
          r.rc is None and calls == [["journalctl", "-k", "-b", "--no-hostname", "--no-pager", "-o", "short-precise",
                                      "--since", "12:00:00"]] and sum("kernel: " in ln for ln in r.lines) == 3
          and r.lines[-1].endswith("3 log lines"), (calls, r.lines[-5:]))
    for argv in (["show"], ["show", "12:00:00"]):
        r = Run(m, argv)
        check(f"dock-state {' '.join(argv)}: no serial number line of the kernel log",
              r.rc is None and not any("SerialNumber" in ln or "0A1B2C3D" in ln for ln in r.lines), r.lines[-6:])
    m.SYS = systree("integrated")
    r = Run(m, ["show"])
    check("dock-state show, a controller inside the CPU: the tree from the root port the kernel links to it",
          r.rc is None and "pci below 00:07.0:" in r.lines and "  01:00.0 8086:0b26 class 0x060400 driver -" in r.lines
          and not any(ln.startswith("pci below 00:0d.2") for ln in r.lines)
          and r.lines[-1] == "dock-state: done, 2 USB devices, 2 PCI devices, 2 log lines", (r.rc, r.lines, r.err))
    m.SYS = systree("none")
    r = Run(m, ["show"])
    check("dock-state show, no Thunderbolt domain: says so, done",
          r.rc is None and "no Thunderbolt domain" in r.lines and r.lines[-1].startswith("dock-state: done, 2 USB devices, 0 PCI"),
          (r.rc, r.lines))
    m.subprocess = journalctl(rc=1)
    r = Run(m, ["show"])
    check("dock-state show, journalctl fails: STOPPED with its first line, exit 1", r.stopped("journalctl: no journal"),
          (r.rc, r.lines[-1:]))
    m.shutil = types.SimpleNamespace(which=lambda name: None)
    r = Run(m, ["show"])
    check("dock-state show, no journalctl on PATH: not started", r.refused("no journalctl on PATH"), (r.rc, r.err))


def test_dpcd():
    m = load("dpcd-watch")
    m.DEV = os.path.join(tmp, "aux", "drm_dp_aux")
    m.NAME = os.path.join(tmp, "aux", "name{}")
    for label, argv in (("no arguments", []), ("0 seconds", ["0"]), ("a channel that is no number", ["5", "x"])):
        r = Run(m, argv)
        check(f"dpcd-watch: {label}: usage, exit 2", r.rc == 2 and not r.out, (r.rc, r.err[:80]))
    check("dpcd-watch: a count is 15 bits per lane, `?` while its valid bit is clear; a count without the bit still counts",
          m.counts(bytes.fromhex("0580 0000 0300 0080")) == ("5/?0/?3/0", True)
          and m.counts(bytes.fromhex("0080 0080 0080 0080")) == ("0/0/0/0", False) and m.counts("errno 5") == ("errno 5", False),
          m.counts(bytes.fromhex("0580 0000 0300 0080")))
    os.makedirs(os.path.join(tmp, "aux"), exist_ok=True)
    r = Run(m, ["3"])
    check("dpcd-watch 3, no AUX node: not started", r.refused("no " + m.DEV), (r.rc, r.err))
    d = bytearray(0x300)
    d[0:3] = bytes([0x14, 0x14, 0xC4])
    d[0x202:0x208] = bytes([0x77, 0x77, 0x01, 0x00, 0x00, 0x00])
    put(m.DEV + "2", d)
    put(m.NAME.format(2), "DPDDC-B\n")
    r = Run(m, ["3"], euid=1000)
    check("dpcd-watch 3, not root: not started", r.refused("need root"), (r.rc, r.err))
    now = [0.0]
    clock = types.SimpleNamespace(sleep=lambda s: now.__setitem__(0, now[0] + s), monotonic=lambda: now[0],
                                  strftime=lambda f: "12:00:00")
    r = Run(m, ["3"], clock=clock)
    check("dpcd-watch 3: the channel's name and capabilities, one line for the first status, none while nothing changes",
          r.rc is None and r.lines == ["aux2 'DPDDC-B' DPCD 0x000: 14 14 c4" + " 00" * 13, "watching 3 s",
                                       "12:00:00 aux2 status 77 77 01 00 00 00 symbol errors ?0/?0/?0/?0",
                                       "dpcd-watch: done, 1 channels, 1 lines with a change or a count"], (r.rc, r.lines, r.err))
    r = Run(m, ["3", "7"])
    check("dpcd-watch 3 7, no such channel: not started", r.refused(m.DEV + "7"), (r.rc, r.err))


def test_wol():
    m = load("wol-send")

    class Sock:
        sent, opts = [], []

        def __init__(self, *a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def setsockopt(self, *a):
            Sock.opts.append(a)

        def sendto(self, pkt, addr):
            Sock.sent.append((pkt, addr))

    m.socket = types.SimpleNamespace(socket=Sock, AF_INET=2, SOCK_DGRAM=2, SOL_SOCKET=1, SO_BROADCAST=6)
    for label, argv in (("no arguments", []), ("five bytes of address", ["00:11:22:33:44", "192.0.2.255"]),
                        ("no IPv4 address", ["00:11:22:33:44:55", "300.1.1.1"]),
                        ("port 0", ["00:11:22:33:44:55", "192.0.2.255", "0"])):
        r = Run(m, argv)
        check(f"wol-send: {label}: usage, exit 2, nothing sent", r.rc == 2 and not Sock.sent, (r.rc, r.err[:80]))
    pkt = b"\xff" * 6 + bytes.fromhex("001122334455") * 16
    r = Run(m, ["00:11:22:33:44:55", "192.0.2.255"])
    check("wol-send: six 0xff and the address 16 times, broadcast to port 9 and port 7",
          r.rc is None and Sock.sent == [(pkt, ("192.0.2.255", 9)), (pkt, ("192.0.2.255", 7))] and Sock.opts == [(1, 6, 1)]
          and r.lines == ["wol-send: OK 102 bytes for 00:11:22:33:44:55 to 192.0.2.255, port 9 and 7"], (r.rc, r.lines))
    del Sock.sent[:]
    r = Run(m, ["00-11-22-33-44-55", "192.0.2.255", "7"])
    check("wol-send, port 7: one datagram", r.rc is None and Sock.sent == [(pkt, ("192.0.2.255", 7))], (r.rc, Sock.sent))


def test_tokens():
    m = load("dell-tokens")
    body = os.path.join(tmp, "body.bin")

    def image(rows):
        d = bytearray(0x2000)
        d[0x80:0x90] = bytes(range(0xA0, 0xB0))
        for n in range(rows):
            struct.pack_into("<6Q", d, 0x100 + n * 48, 0x400 + n, 0x80, 1, 2, 0x1000, 0x1010)
        return d

    put(body, image(20))
    r = Run(m, [])
    check("dell-tokens: no arguments: usage, exit 2", r.rc == 2 and not r.out, (r.rc, r.err[:80]))
    r = Run(m, [body, "zz"])
    check("dell-tokens: a token that is no hex number: usage, exit 2", r.rc == 2 and not r.out, (r.rc, r.err[:80]))
    r = Run(m, [body], euid=1000, dmi="Another Machine")
    check("dell-tokens <body>: not root, on any machine: the table's range, the 16 bytes every row points at, a line per row",
          r.rc is None and len(r.lines) == 21 and r.lines[0] == "table 0x100..0x4c0, 20 rows; every row points at 0x80: "
          + bytes(range(0xA0, 0xB0)).hex(" ") and r.lines[1] == "0x0400 row   0 at 0x0100: words 1 2, code 0x1000 0x1010",
          (r.rc, r.lines[:2], r.err))
    r = Run(m, [body, "413", "999"])
    check("dell-tokens <body> <token> ..: the row of one token, a token that is not there said so",
          r.rc is None and r.lines[1:] == ["0x0413 row  19 at 0x0490: words 1 2, code 0x1000 0x1010",
                                           "0x0999 not in the table"], (r.rc, r.lines))
    put(body, image(10))
    r = Run(m, [body])
    check("dell-tokens, fewer than 16 rows in a run: not started", r.refused("no token table"), (r.rc, r.err))
    r = Run(m, [os.path.join(tmp, "nosuch.bin")])
    check("dell-tokens, no such file: not started", r.refused("nosuch.bin"), (r.rc, r.err))


def main():
    global tmp
    if len(sys.argv) != 1:
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(2)
    tmp = tempfile.mkdtemp()
    try:
        test_acs()
        test_path()
        test_osup()
        test_force_pwr()
        test_backlight()
        test_hda()
        test_cmos()
        test_dock_ec()
        test_dock_state()
        test_dpcd()
        test_wol()
        test_tokens()
    finally:
        shutil.rmtree(tmp)
    print(f"{TOOL}: {'OK' if not failed else 'STOPPED:'} {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
