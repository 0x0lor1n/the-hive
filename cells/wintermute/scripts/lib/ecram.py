"""EC RAM through the kernel's ec_sys debugfs file: the access fan-log and bat-log share.

Imported by the tools; no command line. Writes what the caller writes;
`writable()` loads ec_sys with write_support=1 and reloads it if it was
loaded without.
"""
import os
import subprocess

import ecmailbox

IO = "/sys/kernel/debug/ec/ec0/io"
WRITE_SUPPORT = "/sys/module/ec_sys/parameters/write_support"
SIZE = 256


class Ram:
    def __init__(self):
        self.fd = os.open(IO, os.O_RDWR)

    def wr(self, off, v):
        os.pwrite(self.fd, bytes([v]), off)

    def rd(self, off):
        return os.pread(self.fd, 1, off)[0]

    def dump(self):
        return os.pread(self.fd, SIZE, 0)


def writable():
    try:
        with open(WRITE_SUPPORT) as f:
            have = f.read().strip()
    except OSError:
        have = None
    if have == "Y":
        return
    if have is not None:
        subprocess.run(["modprobe", "-r", "ec_sys"])
    if subprocess.run(["modprobe", "ec_sys", "write_support=1"]).returncode:
        raise ecmailbox.Stopped("modprobe ec_sys write_support=1 failed")
