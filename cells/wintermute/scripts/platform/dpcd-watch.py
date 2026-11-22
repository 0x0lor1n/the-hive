#!/usr/bin/env python3
"""DisplayPort lane status and symbol error counts per AUX channel, over time. Reading the counts clears them in most sinks. Root.

    dpcd-watch.py <seconds> [<aux> ..]

    <seconds>   how long to watch, one sample a second
    <aux>       the N of /dev/drm_dp_auxN; without any, every one there is

Per channel first its name and DPCD 0x000..0x00f, then a line whenever the
status bytes 0x202..0x207 (lane status, alignment, adjust requests) change
or a count in 0x210..0x217 is not 0, and `alive` every 30 s. A count is
shown as lane0/lane1/lane2/lane3, with `?` in front while its valid bit is
clear. The channel of a port's first hop answers for that link only; an MST
channel reaches the sink behind a hub.

Takes nothing from the board file and has no machine gate.

Reads the DPCD through the kernel's AUX device nodes: AUX read transactions
only, no DPCD write.
"""
import glob
import os
import sys
import time

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402

TOOL = "dpcd-watch"
DEV = "/dev/drm_dp_aux"
NAME = "/sys/class/drm_dp_aux_dev/drm_dp_aux{}/name"
CAPS, STATUS, COUNTS = (0x000, 16), (0x202, 6), (0x210, 8)
BEAT_S = 30


def read(fd, where):
    try:
        return os.pread(fd, where[1], where[0])
    except OSError as e:
        return f"errno {e.errno}"


def hexed(b):
    return b if isinstance(b, str) else b.hex(" ")


def counts(b):
    """(text, whether any lane counted) of the four symbol error words."""
    if isinstance(b, str):
        return b, False
    words = [b[i] | b[i + 1] << 8 for i in range(0, 8, 2)]
    return "/".join(f"{'' if w & 0x8000 else '?'}{w & 0x7FFF}" for w in words), any(w & 0x7FFF for w in words)


def main():
    a = sys.argv[1:]
    if not a or not a[0].isdigit() or not int(a[0]) or not all(x.isdigit() for x in a[1:]):
        board.usage(__doc__)
    secs = int(a[0])
    auxes = [int(x) for x in a[1:]] or sorted(int(p[len(DEV):]) for p in glob.glob(DEV + "*"))
    if os.geteuid():
        sys.exit(f"{TOOL}: not started, the AUX device nodes need root; run it under sudo")
    if not auxes:
        sys.exit(f"{TOOL}: not started, no {DEV}* node: no DisplayPort AUX channel, or drm_dp_aux_dev is not loaded")
    fds = {}
    for n in auxes:
        try:
            fds[n] = os.open(f"{DEV}{n}", os.O_RDONLY)
        except OSError as e:
            sys.exit(f"{TOOL}: not started, {DEV}{n}: {e.strerror}")

    for n, fd in fds.items():
        try:
            with open(NAME.format(n)) as f:
                name = f.read().strip()
        except OSError:
            name = "?"
        print(f"aux{n} {name!r} DPCD 0x000: {hexed(read(fd, CAPS))}")
    print(f"watching {secs} s", flush=True)
    last, shown, beat = {}, 0, time.monotonic()
    end = beat + secs
    try:
        while time.monotonic() < end:
            now = time.strftime("%H:%M:%S")
            for n, fd in fds.items():
                status = hexed(read(fd, STATUS))
                errors, counted = counts(read(fd, COUNTS))
                if last.get(n) != status or counted:
                    print(f"{now} aux{n} status {status} symbol errors {errors}", flush=True)
                    last[n], shown = status, shown + 1
            if time.monotonic() - beat >= BEAT_S:
                print(f"{now} alive", flush=True)
                beat = time.monotonic()
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    print(f"{TOOL}: done, {len(fds)} channels, {shown} lines with a change or a count")


if __name__ == "__main__":
    main()
