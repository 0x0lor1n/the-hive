#!/usr/bin/env python3
"""Package temperature, the EC's sensors and the fan, one line per sample. Writes the EC's sensor select byte. Root.

    fan-log [--lock <file>] [--timer <unit>] once
    fan-log [--lock <file>] [--timer <unit>] log <file> [seconds]

    once   one sample on stdout; exit 1 if a part of it could not be read
    log    a sample every 5 s into <file> and on stdout, until Ctrl-C or for
           [seconds]; <file> must not exist

A sample:  pkg 50C kdrt 44/43/45/47/37 rpm 2290  state 1  raw (92, 107)
kdrt is the board file's sensor list in order. A sensor is selected and read
twice and the two reads have to agree; after three tries it is `?`, as is a
package temperature the zone did not give. A fan read the EC did not answer
is `rpm ? (<why>)`. Between two samples of a log the lock is free.

Reads the board file, the x86_pkg_temp thermal zone, EC RAM through ec_sys and
the fan block through the mailbox. Writes the sensor select byte before every
sensor read, the mailbox and <file>; loads ec_sys with write_support=1 and
reloads it if it was loaded without.
"""
import datetime
import glob
import os
import signal
import subprocess
import sys
import time

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import ecfan  # noqa: E402
import ecmailbox  # noqa: E402

TOOL = "fan-log"
STEP_S = 5
SETTLE_S = 0.05
TRIES = 3
ZONES = "/sys/class/thermal"
SUPPLY = "/sys/class/power_supply"
BIOS = "/sys/class/dmi/id/bios_version"
EC_IO = "/sys/kernel/debug/ec/ec0/io"
EC_SYS = "/sys/module/ec_sys/parameters/write_support"


class Ram:
    """EC RAM through ec_sys."""

    def __init__(self):
        self.fd = os.open(EC_IO, os.O_RDWR)

    def wr(self, off, v):
        os.pwrite(self.fd, bytes([v]), off)

    def rd(self, off):
        return os.pread(self.fd, 1, off)[0]


def text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def pkg_zone():
    for z in sorted(glob.glob(os.path.join(ZONES, "thermal_zone*"))):
        if text(os.path.join(z, "type")) == "x86_pkg_temp":
            return os.path.join(z, "temp")
    return None


def ec_sys():
    have = text(EC_SYS)
    if have == "Y":
        return
    if have is not None:
        subprocess.run(["modprobe", "-r", "ec_sys"])
    if subprocess.run(["modprobe", "ec_sys", "write_support=1"]).returncode:
        raise ecmailbox.Stopped("modprobe ec_sys write_support=1 failed")


def sensor(ram, s, n):
    # The kernel's thermal zone poll selects sensor 0 through the same byte; a poll between
    # the select and the read gives sensor 0's value.
    for _ in range(TRIES):
        got = []
        for _ in (0, 1):
            ram.wr(s["select"], n)
            time.sleep(SETTLE_S)
            got.append(ram.rd(s["value"]))
        if got[0] == got[1]:
            return str(got[0])
    return "?"


def sample(mb, ram, b, zone):
    s = b["ec"]["sensors"]
    milli = text(zone) or ""
    pkg = int(milli) // 1000 if milli.isdigit() else "?"
    kdrt = "/".join(sensor(ram, s, n) for n in range(len(s["names"])))
    try:
        rpm = ecfan.rpm_line(mb, b["ec"]["fan"])
    except ecmailbox.Stopped as e:
        rpm = f"rpm ? ({e})"
    return f"pkg {pkg}C kdrt {kdrt} {rpm}"


def head(mb, b):
    ac = any(text(p) == "1" for p in glob.glob(os.path.join(SUPPLY, "AC*", "online")))
    return (f"== {TOOL} {datetime.datetime.now().astimezone().isoformat(timespec='seconds')} bios {text(BIOS)}, "
            f"{'on AC' if ac else 'on battery'}, {ecfan.mode_line(mb, b['ec']['fan'])}, "
            f"sensors {'/'.join(b['ec']['sensors']['names'])}")


def log(mb, ram, b, zone, path, secs):
    n, t0 = 0, time.monotonic()
    with open(path, "x") as f:
        if "SUDO_UID" in os.environ:
            os.chown(path, int(os.environ["SUDO_UID"]), int(os.environ.get("SUDO_GID", -1)))

        def put(line):
            print(line, flush=True)
            f.write(line + "\n")
            f.flush()

        try:
            put(head(mb, b))
            while True:
                put(f"{int(time.monotonic() - t0)}s {sample(mb, ram, b, zone)}")
                n += 1
                if secs is not None and n * STEP_S > secs:
                    break
                with mb.released():
                    time.sleep(max(0.0, t0 + n * STEP_S - time.monotonic()))
        except KeyboardInterrupt:
            pass
        except (ecmailbox.Stopped, OSError) as e:
            raise ecmailbox.Stopped(f"{e}; {n} samples stay in {path}") from None
    return n


def interrupt(*_):
    raise KeyboardInterrupt


def main():
    lock, timer, a = ecmailbox.options(__doc__, sys.argv[1:])
    out = secs = None
    n = 0
    if a[:1] == ["log"] and len(a) in (2, 3):
        out = a[1]
        if len(a) == 3:
            if not a[2].isdigit() or not int(a[2]):
                board.usage(__doc__)
            secs = int(a[2])
    elif a != ["once"]:
        board.usage(__doc__)
    b = board.load(TOOL)
    zone = pkg_zone()
    if not zone:
        sys.exit(f"{TOOL}: not started, no x86_pkg_temp thermal zone")
    if out and (os.path.exists(out) or not os.path.isdir(os.path.dirname(os.path.abspath(out)))):
        sys.exit(f"{TOOL}: not started, {out} exists or its directory does not")

    with ecmailbox.session(TOOL, b, lock, timer) as mb:
        ec_sys()
        ram = Ram()
        if out:
            signal.signal(signal.SIGTERM, interrupt)
            n = log(mb, ram, b, zone, out, secs)
        else:
            line = sample(mb, ram, b, zone)
            print(line)
            if "?" in line:
                raise ecmailbox.Stopped("the sample is incomplete")
    if out:
        print(f"{TOOL}: done, {n} samples in {out}")


if __name__ == "__main__":
    main()
