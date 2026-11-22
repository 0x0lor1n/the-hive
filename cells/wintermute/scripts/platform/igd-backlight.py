#!/usr/bin/env python3
"""The PCH's panel power and backlight PWM registers; `on` sets the PWM and the backlight enable bit. Root, no driver on the iGPU.

    igd-backlight.py show
    igd-backlight.py on

    show    PP_STATUS, PP_CONTROL, the delays and divisor, SOUTH_CHICKEN1,
            BLC_PWM_PCH_CTL1 / CTL2
    on      the PWM as coreboot's graphics_soc_panel_init sets it for the
            board file's frequency, at half duty; then the backlight enable
            bit of PP_CONTROL; every register again

For a boot where the panel stays dark and no graphics driver is loaded. `on`
has no run on a board, and refuses with a driver bound to the iGPU. `show`
maps the BAR read-only through sysfs and reads with i915 bound, also under
CONFIG_IO_STRICT_DEVMEM.

Reads the board file, sysfs and the iGPU's BAR 0. `on` writes SOUTH_CHICKEN1
bit 0, BLC_PWM_PCH_CTL1, BLC_PWM_PCH_CTL2 and bit 2 of PP_CONTROL.
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import pcibus  # noqa: E402

TOOL = "igd-backlight"
REGS = {"PP_STATUS": 0xC7200, "PP_CONTROL": 0xC7204, "PP_ON_DELAYS": 0xC7208, "PP_OFF_DELAYS": 0xC720C,
        "PP_DIVISOR": 0xC7210, "SOUTH_CHICKEN1": 0xC2000, "BLC_PWM_PCH_CTL1": 0xC8250, "BLC_PWM_PCH_CTL2": 0xC8254}
SIZE = 0xC9000
BLC_ENABLE, PWM_ENABLE = 1 << 2, 1 << 31
CLOCK_HZ = 24_000_000
# Above this frequency a 128-step increment leaves fewer than 100 duty steps.
HZ_LIMIT = CLOCK_HZ // 128 // 100


def dump(m):
    for name, off in REGS.items():
        print(f"{name:17} {m.rd(off):#010x}")


def pwm(hz):
    """(SOUTH_CHICKEN1 bit 0, BLC_PWM_PCH_CTL2) for a frequency."""
    coarse = hz <= HZ_LIMIT
    period = CLOCK_HZ // (128 if coarse else 16) // hz
    return int(coarse), period << 16 | period // 2


def main():
    a = sys.argv[1:]
    if a not in (["show"], ["on"]):
        board.usage(__doc__)
    b = board.load(TOOL)
    p = b["platform"]
    bdf, hz = p["igd"]["bdf"], p["backlight_pwm_hz"]
    on = a == ["on"]

    with pcibus.session(TOOL, b, "the iGPU's BAR"):
        pcibus.expect(TOOL, bdf, p["igd"]["id"])
        driver = os.path.basename(os.path.realpath(pcibus.path(bdf, "driver"))) if os.path.exists(
            pcibus.path(bdf, "driver")) else ""
        if on and driver:
            sys.exit(f"{TOOL}: not started, {bdf} is bound to {driver}, which owns these registers")
        try:
            m = pcibus.Mmio(pcibus.path(bdf, "resource0"), 0, SIZE, on)
        except (OSError, ValueError) as e:
            sys.exit(f"{TOOL}: not started, BAR 0 of {bdf}: {e}" + (f"; {driver} is bound" if driver else ""))
        dump(m)
        if not on:
            return
        chicken, ctl2 = pwm(hz)
        m.wr(REGS["SOUTH_CHICKEN1"], m.rd(REGS["SOUTH_CHICKEN1"]) & ~1 | chicken)
        m.wr(REGS["BLC_PWM_PCH_CTL2"], ctl2)
        m.wr(REGS["BLC_PWM_PCH_CTL1"], PWM_ENABLE)
        m.wr(REGS["PP_CONTROL"], m.rd(REGS["PP_CONTROL"]) | BLC_ENABLE)
        print("after:")
        dump(m)
        kept = [name for name, want, mask in (("SOUTH_CHICKEN1", chicken, 1), ("BLC_PWM_PCH_CTL2", ctl2, 0xFFFFFFFF),
                                              ("BLC_PWM_PCH_CTL1", PWM_ENABLE, PWM_ENABLE),
                                              ("PP_CONTROL", BLC_ENABLE, BLC_ENABLE))
                if m.rd(REGS[name]) & mask != want]
        if kept:
            raise pcibus.Stopped(f"{', '.join(kept)} did not read back as written; the others stay written")
    print(f"{TOOL}: OK PWM {hz} Hz at half duty, backlight enable set")


if __name__ == "__main__":
    main()
