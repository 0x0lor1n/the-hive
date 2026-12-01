# Vontar X5: what is set by hand

The TV box. It runs Android TV, not Nix, so nothing in this repo deploys to
it. Everything below was done by hand and a factory reset loses it. Values
were read from the box on 2026-11-12.

| Part | Value |
| --- | --- |
| Model | Vontar X5 (`ross_009`), Amlogic S7D, arm64 |
| System | Android 14, firmware build of 2026-03-09, SELinux permissive |
| Network | `eth0`, 1G, router port `enp3s0`, DHCP lease `192.168.10.103` |
| Screen | LG over HDMI, 2160p60. HDR10 and HLG, no Dolby Vision |
| Sound | The screen accepts stereo PCM only |
| Root | Magisk 30.7. `adb shell` is root without it |

The address is a DHCP lease, not a static one. If it changes, change it in
`cells/server/profiles/monitoring-probes.nix`,
`cells/server/profiles/monitoring-server.nix` and
`cells/server/monitoring/dashboards/build.py`.

## adb

```bash
adb connect 192.168.10.103:5555
```

The firmware listens on 5555 with `ro.adb.secure=0`: there is no pairing
prompt and the shell is uid 0. Anyone on the LAN is root on the box.

## Magisk

Magisk 30.7, no modules, denylist off. We use it for one thing: it runs
`/data/adb/service.d/*.sh` as root late in boot, which starts the iperf3
server below.

Root is granted to TorrServe (`ru.yourok.torrserve`), to the firmware's
settings app (`mod.tv`) and to the Android system uid.

## iperf3 server

The router's daily `net-speed-probe` measures the link to the box and needs
an iperf3 server on port 5201. The binary is the static aarch64 iperf3 from
nixpkgs (3.21).

Save the boot script as `iperf3.sh`:

```sh
#!/system/bin/sh
# Magisk runs service.d scripts as root, before the system is up.
until [ "$(getprop sys.boot_completed)" = 1 ]; do sleep 5; done
exec /data/local/tmp/iperf3 -s -D -p 5201 --logfile /data/local/tmp/iperf3.log
```

Build the binary, push both files, reboot:

```bash
nix build --impure --expr '(import <nixpkgs> {}).pkgsCross.aarch64-multiplatform.pkgsStatic.iperf3'
adb push result/bin/iperf3 /data/local/tmp/iperf3
adb push iperf3.sh /data/adb/service.d/iperf3.sh
adb shell chmod 755 /data/local/tmp/iperf3 /data/adb/service.d/iperf3.sh
adb reboot
```

## Jellyfin

```bash
adb install -r jellyfin-androidtv-v0.19.x-libre.apk   # from GitHub releases
adb shell monkey -p org.jellyfin.androidtv 1
```

In the app: server `http://192.168.10.10:8096`, user `tv`. Two settings
differ from the defaults:

| Setting | Value | Why |
| --- | --- | --- |
| Max bitrate | 200 Mbit/s | UHD remuxes peak above 100 |
| External player | on | Video opens in Kodi |

The server never transcodes video for `tv`
(`cells/server/profiles/media-download/configure.py`): the i5-6600T cannot
re-encode 4K HDR in real time. A file plays as it is or not at all.

## Kodi

Kodi 21.3 is the player for Jellyfin and for TorrServe. It has no sources
and no extra add-ons.

| Setting | Value | Why |
| --- | --- | --- |
| Audio, number of channels | 2.0 | The screen takes stereo only |
| Audio, allow passthrough | off | Kodi decodes DTS and TrueHD itself |
| Player, adjust display refresh rate | on start / stop | 24 fps film judders at 60 Hz |

## TorrServe

The TorrServe app (MatriX.141) is a client. The server runs on imladris
(`cells/server/profiles/torrserver.nix`). NUM plays through TorrServe too.

| Setting | Value |
| --- | --- |
| Server | `http://192.168.10.10:8090` |
| Player | Kodi |
| Start on boot | off |

## What the hive checks

| Check | Source | Alert |
| --- | --- | --- |
| Ping | `icmp-lan` job on the router | `HostDown`, critical after 2 m |
| Speed, daily at 05:17 | `net-speed-probe` on the router | `LanSlow` below 500 Mbit/s |
| Traffic | router port `enp3s0` | none |

A healthy link measures 940 Mbit/s both ways. Details: `docs/monitoring.md`.

## Check

```bash
adb connect 192.168.10.103:5555
adb shell 'ss -ltn | grep 5201'                 # iperf3 listens
adb shell 'tail -3 /data/local/tmp/iperf3.log'  # last probe: no "error" line
ssh minas-tirith cat /var/lib/net-speed-probe/vontar.prom
```

The last command prints the last good speed and its Unix time.

## Still open

Three things on the box differ from this file (2026-11-12):

- **iperf3 fails.** Every probe since 2026-10-26 ends with
  `unable to create a new stream`. The router's last good result is from
  2026-10-25. Suspected cause, not tested: iperf3 needs a temp file per
  stream, Android has no `/tmp`, and `service.d` scripts start without
  `TMPDIR`. Candidate fix: `export TMPDIR=/data/local/tmp` in `iperf3.sh`.
- **Kodi refresh rate.** "Adjust display refresh rate" is off.
- **TorrServe server.** The app has `http://localhost:8090` selected, the
  server bundled with the app, not imladris. The imladris address is in its
  saved list. Nothing listened on 8090 on the box at the time of the check.
