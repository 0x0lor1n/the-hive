# wintermute

coreboot + edk2 for the Dell Precision 3520 (LA-E152P, Xeon E3-1505M v6, CM238):
pinned upstream trees plus the overlay in `coreboot/`. Build: `nix build .#coreboot-5580`.

## Where we differ from upstream

Board
- Standalone `dell/precision_3520`, not a `dell/sklkbl_desktops` variant: that
  dir is built around the SCH5555 Super I/O, this board has only the EC.
- `bootblock.c` drives `GPP_C15` (HDD_EN) high: FSP-S disables SATA port 2
  if the bay SSD is still unpowered when it probes.
- `gpio.h` is the inteltool dump, except `GPP_D12` (DGPU_PWR_EN) and `GPP_D10`
  (DGPU_HOLD_RST#) forced high; the OS leaves both low with the dGPU in D3.
  `bootblock.c` sets them already, so the M620 is up when FSP-M trains PEG.
- `ramstage.c` sets the 8042 XLATE bit: the EC sends Set 1 scancodes, which
  Linux misreads as Set 2 and keys stick.
- `ramstage.c` sends mailbox cmd 0xbf (CPU class | TDP code, as Dell's DXE
  does): until then the EC reads no PECI and the fan never spins. Then cmd
  0x60 arg 1: the EC keeps the speakers muted until the BIOS unmutes them
  (headphones play either way).
- `ramstage.c` sets Dell token 0x612 (mailbox cmd 0x1c) to 1 when it reads 0
  and does a full reset: the EC keeps it in VBAT RAM, the coin cell takes it
  with it, and at 0 the WD19TBS leaves its USB ports dead. The EC hands it to
  the dock's PD on attach or a 0xcf9 = 0x0e reset only, so the first boot after
  a cell-out resets once.
- `hda_verb.c`: stock pin defaults + codec SSID, so the kernel picks the Dell
  ALC3246 fixup by pin match (headset mic). Dell's PEIM coef writes are left
  out: the kernel fixup programs the codec itself.
- Touchpad: HID over I2C1 (`DLL07A9` at 0x2c, as stock TPD1); the EC's PS/2
  mouse alone has no gestures. I2C0 is on with nothing on it: without
  function 0 nobody scans 15.1. The EC masters the pad's bus until EC RAM
  0x20 is written 0 (stock `ECTP(0)`); `acpi/ec.asl` does that in `_REG`.
- TPM: the NPCT650 sits on SPI CS#2 behind the PCH's TIS MMIO window
  (0xfed40000, stock `MSFT0101`), so `MEMORY_MAPPED_TPM` + `drivers/pc80/tpm`,
  not the SPI TPM driver. USB2 port 8 (touchscreen, not fitted) is off.
- `ec.c` is the one mailbox (0x910/0x911) driver for ramstage and SMM:
  `ec_mailbox_cmd()` writes arguments and command, polls index 0 and returns
  index 0x11 (each command's own reply; there is no common status byte) or -1
  on timeout. CPU id, thermal mode and unmute in `ramstage.c` go through it;
  `ec_property()` (cmd 0x1c) serves the dock token and the SMM charge hold.
- `smihandler.c` answers the EC's eSPI SMI with mailbox cmd 0x04 (fetch +
  ack, as Dell's SMM does), with the index the OS may have left in 0x910 saved
  and restored, and raises SWGPE; `_L62` in `acpi/ec.asl` notifies LID0 and
  diffs EC 0x06 for AC/BAT0. The EC never raises its ACPI SCI on its own.
  It also serves the charge hold, so the OS never shares the mailbox with the
  SMI handler: SW SMI 0x5A with the request in APM_STS (0xC0 get, 0xC1/0xC2
  hold on/off, 0xC8+day = Peak Shift slot "no charging all day"), result back
  in APM_STS (0x00 off, 0x01 on/done, 0xE0 timeout, 0xE1 EC status != 0).
- Own `acpi/ec.asl` (EC at 0x930/0x934, GPE 0x6E, LID0, AC, BAT0, `\_TZ.THRM`
  from the EC CPU sensor at 0x33/0x34): upstream
  `ec/dell/mec5035/acpi` is newer than the pin, and its SCI switch does not stop
  the eSPI SMIs on MEC5105.
- igpu `panel_cfg` (delays and 200 Hz PWM from the VBT): without it the PCH
  backlight PWM stays off and the panel is dark until i915 loads. i915 inherits
  the period, so `intel_backlight` runs 0..937.
- `ramstage.c` writes the lit transcoders into SWF18 after libgfxinit, as a
  VBIOS/GOP does, and sets DPLL0's override bit in DPLL_CTRL1 (libgfxinit
  leaves it clear). Missing either, i915 drops CDCLK to 337.5 MHz under the
  inherited pipes and never raises it for a 4K60 external (529.2 MHz): FIFO
  underruns in a modeset loop until the kernel hangs. libgfxinit already sets
  540 MHz for that mode, so i915 only has to keep it.
- libgfxinit carries upstream 7ac11bc (fixed M/N denominators, as i915) and
  drives external DP at the EDID depth up to 12 bpc, stepping down when the
  link is short; upstream clamps to 8. i915 then computes the same M/N and
  pipe bpp and takes the lit pipes over by fastset, without the blank.
- On external DP whose base EDID gives no depth (1.3), libgfxinit reads the
  CEA extension over AUX and takes the HDMI VSDB deep-colour depth, as i915
  does; upstream reads the extension only on HDMI ports, for the HDMI flag.
- Brightness keys: the EC reports Fn+F11/F12 in the SMI event block (byte 0
  bit 1, byte 2 = Set 1 code 0x57/0x58); `HKEY` in `acpi/ec.asl` notifies
  `GFX0.LCD0` (from `GMA_STATIC_DISPLAYS`) with 0x87/0x86. Notify only, no
  `_BCM` writes, so the OS backlight driver stays the only PWM writer.
- `\_SB._INI` queries `_OSI` as stock does: without "Windows 2012" Linux takes
  `acpi_video0` and skips `intel_backlight`.
- me_cleaner runs offline on the deguarded ME region, not in the build (the
  ME never goes through it, so the board's `ME_CLEANER_ARGS` is unused):
  `me_cleaner.py -S --whitelist MFS` on a full dump, written back with
  `-i me`. The deguarded ME does not boot without MFS.
- M620 VBIOS: the board has no GPU ROM chip, so stock serves the image via
  ACPI `_ROM`. We ship it as CBFS `pci10de,13b4.rom` (`VGA_BIOS`, not run:
  libgfxinit is pinned in the defconfig) and coreboot's `pci_rom_ssdt()` writes
  `_ROM` under `\_SB.PCI0.PEGP.DEV0`; `acpi/peg.asl` declares that scope, which
  the Skylake ASL lacks. The image is not in git: `extract-vbios <stock.bin>`
  pulls it from your own dump into the store (`requireFile`, sha256 pinned).
- M620 runtime power: `acpi/peg.asl` gives `PEGP` a `_PR0/_PR3` power resource
  (D12/D10 with a PWROK wait, SRC7 clock gate, link disable via 0xB0), ported
  from Dell's PegSsdt pre-Windows 8 branch. Dell's Win8+ branch uses the L2/3
  request at 0x248, which hangs nouveau behind a 0x1901 port. `DEV0._DSM`
  answers only Optimus functions 0 and 0x1A, so nouveau turns runtime PM on;
  no GC6.
- SMBIOS BIOS date = the coreboot pin's commit date, not the 01/01/1970 of
  `BUILD_TIMELESS`: Linux keeps root ports of pre-2015 firmware out of runtime
  D3, so the M620 would never reach D3cold.
- Core+cache undervolt −90 mV via the OC mailbox driver, values as CBFS
  `option/oc_undervolt_*` integers (`mkRom` `options`): the board has no CFR
  menu, so they are fixed per build. Measured live: all-core `stress-ng` holds
  the 3.6 GHz ratio ceiling (4-core turbo ratio, MSR 0x1AD) at 34.5–34.9 W.
  Each 10 mV step down to −100 passed 15 min `stress-ng --verify`, no MCE.
- Sustained package power is set by the EC, not by MSR 0x610 or MCHBAR (both
  say PL1 = 45 W, cTDP off): it writes PL1 / PL2 over PECI from a table row
  picked by adapter watts. The stock rows for the 130 W adapter are 35 / 43 W,
  so stock holds 34.9 W in Dell's performance / balanced / cool profiles alike
  (3390 / 3374 / 3378 MHz). A lower MSR still wins: 30 W there holds 29.9 W.
  This board's EC region carries 45 / 45 W in those rows (EC firmware, below).
- Thunderbolt 3 (Alpine Ridge 2C on RP5) via upstream `drivers/intel/dtbt`,
  with `TBT_FORCE_PWR` (`GPP_D4`) held high and PCIe hotplug padding. With D4
  low the controller powers off and comes back on a plug masked again, with
  nobody to send BOOT_ON; stock re-runs it from the plug event. Three
  patches on dtbt.c: SL1 (user authorisation, bolt on the OS side) where
  upstream hardcodes SL0; and BOOT_ON/USB_ON sent before enumeration over a
  temporary bus on the root port. This controller reads VID 0xffff until
  BOOT_ON, so upstream's per-device `.enable` never runs, and its BOOT_ON
  sets no DONE bit, so the VID unmask is the success signal. After a warm
  reset with nothing plugged in the first BOOT_ON is dropped; it is resent
  until the VID unmasks.
  The third adds `\TBOS`, which `\_SB._INI` calls to send OS_UP as the
  stock DSDT does: without it the ICM stays in pre-boot mode and builds no
  PCIe tunnel for a hot-plugged dock (USB behind a replugged WD19TBS dead).
- RP5 capped at Gen2 (`PcieRpPcieSpeed[4] = 2` in `ramstage.c`): at 8 GT/s
  the Alpine Ridge upstream port logs ~4 BadDLLP per MB of host-to-dock
  traffic, none at 5 GT/s. FSP's Gen3 software EQ search did not change it.
  Lifts when a Gen3 EQ setting is found that runs clean.
- `POWER_STATE_OFF_AFTER_FAILURE` (Skylake defaults to on): the EC cuts PCH
  power in S5, so AC or dock plug looked like a G3 exit and booted the laptop.
  Off is Dell's default too.

Payload
- edk2 is MrChromebox `uefipayload_2605`, built as its own derivation:
  coreboot's edk2 Makefile clones into the tree, which the sandbox forbids.
- `PcdPs2KbdExtendedVerification=FALSE`: the EC answers the 8042 interface test
  with 0x08, so Ps2KeyboardDxe never binds and the boot menu has no keyboard.
- LVGL off: with it and edk2 TPM both on, edk2 reset-looped here. TPM is on
  again so that edk2 measures Secure Boot state into PCR 7; LVGL stays off.
- Secure Boot: on a board in Setup Mode with no KEK, `EnrollDefaultKeys` enrols
  the Microsoft set on every boot. Delete only PK in setup, then systemd-boot's
  auto-enrol replaces PK/KEK/db; deleting all keys brings Microsoft back.
- Flash `-i COREBOOT`, never `-i bios`: SMMSTORE holds the enrolled keys.
- No UEFI Shell: edk2 runs images from its own FV unverified, so the Shell
  bypassed Secure Boot. Setup is behind an admin password (UserAuthenticationDxe,
  hash in SMMSTORE); a lost password means `-i bios` and re-enrolling the keys.
- Bootsplash = `assets/bootsplash.png`, faded into the palette black and scaled
  to 400x400, swapped into `MdeModulePkg/Logo/Logo.bmp`: coreboot's `logo`
  target sits in the edk2 Makefile we bypass. BootLogoLib skips a logo taller
  than the screen.
- Console colours: GraphicsConsoleDxe's 16-colour table is rewritten from
  `cells/common/theme.nix` `ansi`. The setup browser's `Colors.h` and field PCDs
  are flipped to a dark body: its stock light-grey body would be the palette's
  tan, with blue text on it. Setup-form title/footer are outlines on that body,
  as the front page has none.
- BootLogoLib and the boot prompt fill with a hard-coded `#000`, which outlives
  the splash in the bottom rows of a 1080 px mode (56 text rows = 1064 px);
  both take palette colour 0 (prompt text colour 15).
- `coreboot-qemu` runs without SMMSTORE: `-bios` maps the ROM read-only and
  edk2 hangs on a black screen.

ME / Boot Guard
- deguard has no PCH-H 5M target. The H/2M donor (ASRock H110M-DGS 7.30,
  ME 11.6.0.1126) padded with 0xFF fills the 5M region, as on the Supermicro
  X11SSH-F (deguard CL 91226). Delta: `deguard/precision_3520`.

EC firmware
- Fan tables: one per sensor and thermal mode, six steps; a step is rpm, an
  "up" temperature to the next step and a "down" one back. The fan runs at the
  highest rpm any sensor asks for. Stock quiet, first step 2300 rpm at CPU 64,
  skin 51, memory 40, M.2 40, GPU 58 °C.
- The patch is 54 bytes: 22 in the tables, 32 the payload digest the EC checks.
  Chronology: `cb32-ecquiet.bin` (CPU table only, 31.10: other sensors took
  over at 3000/3700) → `ecquiet2-dry.bin` (CPU, memory, M.2; live since 01.11,
  sha256 65f9b5bf…).
- The EC region (0x700000–0x74FFFF) on this board is not stock: the quiet
  mode's fan tables are rewritten. CPU: 2500 rpm above 75 °C (off below 60),
  3000 above 84, 3700 above 94, 4400 above 96; memory and M.2 sensors start
  the fan at 48 °C instead of 40, so it stops at idle. Skin and GPU tables are
  stock. Stock quiet runs 2300 rpm at idle on the memory/M.2 steps.
  Measured cover on, 2026-11-01, with the 35 W rows: 0 rpm idle, 3700 rpm
  sustained, pkg 86–88 °C.
  The quiet mode is lost with the RTC cell (default balanced), so `ramstage.c`
  sets it at every boot (mailbox cmd 0xA6 sub 1, mask 4); a mode picked from
  the OS lasts until the next boot. `ec-tables fan` prints a curve with its
  step bytes, `ec-tables fan-set` replaces them, `ec-digest fix` rewrites the
  digest; restore the EC region only from a dump taken after the patch.
- Power limit: PL1 / PL2 45 / 45 W instead of 35 / 43 in the 20 rows a 130 W
  adapter selects (rows 35–39 of tables 3, 7, 11, 15), on top of the fan
  patch: 72 bytes, 40 in the rows, 32 the digest (`ec-51-pl45.bin`).
  `ec-pl-build` makes such a slice and the one that undoes it from the clip
  session's own dump; `flash --ec` writes either.
  Measured at −90 mV, quiet mode, lid closed, docked; the loaded mean on the
  35 W rows (bottom cover off) is in brackets. x265 4K: 43.1 W, 3581 MHz
  (35.4 W, 3354 MHz). ffmpeg build: 38.0 W, 3617 MHz (33.5 W, 3487 MHz), no
  longer power-limited. `stress-ng` is unchanged: it holds the ratio ceiling
  below 35 W. The fan sits at 4400 rpm for most of either load. Upright in a
  stand pkg stays at 81–87 °C; on the desk both reach 97 °C within five
  minutes.

Tools
- `patches/inteltool-cm238-gpio.patch`: stock inteltool has no CM238 GPIO dump.
- `scripts/`: the EC image tools behind the devshell's `ec-tables`, `ec-digest`,
  `ec-kvlog` and `ec-pl-build`, the live EC tools (`ec-fan`, `ec-pl`,
  `ec-dockcfg`), the thermal ones (`fan-log`, `pl1-watch`, `load-run`,
  `fanlog-stat`, `pl1-stat`) and the voltage-offset ones (`uv-probe`,
  `uv-set`, `uv-steps`), and `selftest`, which holds the manifest
  `scripts/tools.toml` (a row per tool) against the tree and runs the
  harnesses on fakes and on a dump; `scripts/README.md` has the contract,
  `scripts/boards/` every value they take from the board (`BOARD`, default
  `xeon`).

OS side (penrose)
- Charge limit: stock does it with Dell SMBIOS tokens through its SMM, which
  coreboot lacks, and the pack ignores the EC's custom start/stop (PIDs
  0x710..0x712). `cells/workstation/profiles/device-battery-dell-ec.nix` toggles
  the EC's Peak Shift hold (PIDs 0x4EA/0x4EE..0x4F4) from a timer: on at 80 %,
  off at 75 %, through the SW SMI 0x5A service of `smihandler.c` only; on
  firmware without it (the request byte reads back unchanged) the script
  refuses, it never drives the mailbox itself. `charge-mode full` until reboot.

## Known, untested

- Thunderbolt 3 PCIe tunnel: tested with a WD19TBS dock only (cold boot and
  hot replug into the hotplug padding; authorised by a udev rule, not boltd).
  Unknown: boltd enrolment (SL1), an eGPU or NVMe enclosure, and whether the
  RP5 Gen2 cap holds under one. With the cap a tunnel gets ~16 Gb/s instead
  of ~32 Gb/s.
