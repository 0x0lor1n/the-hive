#!/usr/bin/env python3
"""What fwupd's dell_dock plugin reads from a Dell dock's EC. fwupd sends its query commands to every device it knows and, where fwupd.service runs, stops it. Root.

    dock-ec.py dump <file>

    dump    one `fwupdtool get-devices --show-all -vv` into <file>, which
            must not exist; from it the dock's data block (type, adapter
            watts, module, board id, the two port status bytes, package
            version) and the plugin's own lines, on stdout

The port status bytes are the dock EC's view of its upstream link, which is
why two machines on one dock are worth comparing. The probe has no machine
gate and takes nothing from the board file.

<file> is the whole debug log: it holds the dock's service tag and the
serial numbers of this machine's disks and other devices. The lines printed
here leave the dock's two module serials and its service tag out.

fwupdtool is not narrowed with --plugins: with a plugin list fwupd 2.1.9
disabled dell_dock as well and found no dock.

Reads through fwupdtool, which must be on PATH. Writes <file>. fwupd's
plugins send HID reports to the dock and remote-control commands to its MST
hub; as root fwupdtool stops fwupd.service first, and nothing here starts
it again.
"""
import os
import re
import shutil
import subprocess
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402

TOOL = "dock-ec"
ARGV = ["fwupdtool", "get-devices", "--show-all", "-vv"]
TIMEOUT_S = 180
BLOCK = "FuStructDellDockData:"
PLUGIN = re.compile(r"FuPluginDellDock\s+(.*)")
PRIVATE = ("serial", "service_tag")


def block(lines):
    """The fields of the first dock data block, without the serials and the service tag."""
    out = []
    for i, ln in enumerate(lines):
        if ln.rstrip().endswith(BLOCK):
            for field in lines[i + 1:]:
                if not field.startswith("  "):
                    break
                if not any(p in field.partition(":")[0] for p in PRIVATE):
                    out.append(field.strip())
            break
    return out


def main():
    a = sys.argv[1:]
    if len(a) != 2 or a[0] != "dump":
        board.usage(__doc__)
    out = a[1]
    if os.geteuid():
        sys.exit(f"{TOOL}: not started, the dock's HID device needs root; run it under sudo")
    if not shutil.which(ARGV[0]):
        sys.exit(f"{TOOL}: not started, no {ARGV[0]} on PATH")
    if os.path.exists(out) or not os.path.isdir(os.path.dirname(os.path.abspath(out))):
        sys.exit(f"{TOOL}: not started, {out} exists or its directory does not")

    why = None
    with open(out, "x") as f:
        if "SUDO_UID" in os.environ:
            os.chown(out, int(os.environ["SUDO_UID"]), int(os.environ.get("SUDO_GID", -1)))
        try:
            subprocess.run(ARGV, stdout=f, stderr=subprocess.STDOUT, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            why = f"{ARGV[0]} did not end in {TIMEOUT_S} s"
    with open(out, errors="replace") as f:
        lines = f.read().splitlines()
    fields = block(lines)
    print("\n".join(fields + [m.group(1).strip() for m in map(PLUGIN.search, lines) if m]))
    why = why or (None if fields else "fwupd's dell_dock plugin read no dock")
    if why:
        print(f"{TOOL}: STOPPED: {why}; the log stays in {out}")
        sys.exit(1)
    print(f"{TOOL}: done, {len(lines)} lines in {out}")


if __name__ == "__main__":
    main()
