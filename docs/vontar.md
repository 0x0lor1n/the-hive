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
`cells/server/profiles/monitoring-server.nix`,
`cells/server/monitoring/dashboards/build.py` and the `KODI` constants in
`cells/server/profiles/media-download/{catalog,configure}.py`.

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

## Kodi

Kodi 21.3 plays the library over NFS and is TorrServe's player. No extra
add-ons.

| Setting | Value | Why |
| --- | --- | --- |
| Audio, number of channels | 2.0 | The screen takes stereo only |
| Audio, allow passthrough | off | Kodi decodes DTS and TrueHD itself |
| Player, adjust display refresh rate | on start / stop | 24 fps film judders at 60 Hz |
| Videos, default select action | Show information | A click opens the card, not playback |
| Videos, library, show movie sets | on | Disc 1/Disc 2 folders and sequels fold into one tile |
| Control, require authentication | off | catalog.py and the *arr call JSON-RPC without a password |
| Control, allow remote control via HTTP | on, port 8080 | Same |

Turn "require authentication" off before enabling HTTP control (level
Expert), or Kodi insists on a password.

Library sources, all `nfs://192.168.10.10/tank/media/…`:

| Path | Content | Scraper | Fed by |
| --- | --- | --- | --- |
| `kodi/films` | Movies | TMDB, separate folders by title | `media-catalog` (hand-added torrents) |
| `kodi/series`, `kodi/anime` | TV shows | TMDB TV, separate folders by title | `media-catalog` |
| `films` | Movies | TMDB, separate folders by title | Radarr |
| `series`, `anime` | TV shows | TMDB TV | Sonarr |

Never "Local information only": the catalog's NFOs hold only the TMDB URL,
which steers the TMDB scraper; Local-only needs a full NFO and scans nothing.
Never add `/tank/media` itself: every film would show up two or three times.

A film both in the collection and in Radarr shows as two tiles; delete it
in Radarr and remove its torrent by hand.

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

Two things on the box differ from this file (2026-11-12):

- **iperf3 fails.** Every probe since 2026-10-26 ends with
  `unable to create a new stream`. The router's last good result is from
  2026-10-25. Suspected cause, not tested: iperf3 needs a temp file per
  stream, Android has no `/tmp`, and `service.d` scripts start without
  `TMPDIR`. Candidate fix: `export TMPDIR=/data/local/tmp` in `iperf3.sh`.
- **TorrServe server.** The app has `http://localhost:8090` selected, the
  server bundled with the app, not imladris. The imladris address is in its
  saved list. Nothing listened on 8090 on the box at the time of the check.
