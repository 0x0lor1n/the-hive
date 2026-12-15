# Media stack: the in-app half

`media-download.nix` owns the services, datasets and firewall. What the
*arr / Prowlarr / qbittorrent keep in their own SQLite/XML is pushed by
`configure.py`, which runs as the
`media-configure` oneshot after every deploy (and by hand: `media-configure`
on imladris). It is idempotent: resources are matched by name and PUT in
place, so editing the script and redeploying is the way to change a setting.

Nothing here is done in a web UI anymore. If a UI change is wanted, put it in
`configure.py`; the next run overwrites what it owns and leaves the rest.

## Datasets

Created by hand on imladris before the first deploy; `fast/services` is
snapshotted hourly and copied to warm1, `fast/downloads` (qbittorrent's
incomplete pieces) is not.

```bash
for s in qbittorrent prowlarr radarr sonarr; do
  sudo zfs create -o mountpoint=legacy fast/services/$s; done
sudo zfs create -o mountpoint=legacy -o recordsize=1M tank/media/library
sudo zfs create -o mountpoint=legacy -o recordsize=1M -o quota=1T fast/downloads
```

`tank/media/library` is mounted at `/tank/media`. Torrents seed from
`torrents/<category>` and are never moved or removed after completion; the
*arr libraries `films`, `series`, `anime` are directories of the same
dataset, so an import is a hardlink and the torrent keeps seeding.

The library is group `media` (gid 950), setgid and group-writable; tmpfiles
fixes only the top directories, so a tree copied in from elsewhere needs:

```bash
cd /tank/media && sudo chgrp -R media films series anime \
  && sudo find films series anime -type d -exec chmod 2775 {} + \
  && sudo find films series anime -type f -exec chmod 664 {} +
```

Music is not part of the stack: it sits in `tank/archive/backups/music`,
Lidarr is off (its `fast/services/lidarr` state is kept).

## What it sets

| app | what |
|---|---|
| qbittorrent | no global share limit, no queueing, Automatic Torrent Management on by default; categories `films`/`series`/`anime`/`games` (added by hand) and `radarr`/`sonarr` all seed forever; each saves to `/tank/media/torrents/<cat>`, incomplete on `/fast/downloads/incomplete` (paths/port/LAN auth bypass are the nix seed) |
| Sonarr | root `/tank/media/series`, qBittorrent client (cat `sonarr`, completed downloads not removed), hardlink imports, episodes renamed to `Series - SxxEyy - Title [original file name]`, 755 folders, Kodi notification (library scan on import), tag `anime`, TRaSH CFs + `WEB-1080p RU` / `Anime RU` / `Anime UHD RU`, every series forced to type `standard` |
| Radarr | root `/tank/media/films`, client (cat `radarr`, completed downloads not removed), hardlink imports, no rename, Kodi notification (library scan on import), TRaSH CFs + `UHD Bluray + WEB RU` / `HD Bluray + WEB RU` / `Anime RU` |
| Prowlarr | tag `cf` + FlareSolverr proxy; indexers RuTracker.org, Kinozal (both `cf`), RuTor, Nyaa.si, Anime Tosho, AniLiberty (local `anilibria-torznab` bridge, priority 10); apps Radarr full sync, Sonarr add-only, Lidarr app removed (per-indexer anime flags are set by `configure.py`) |

TRaSH data comes from the `trash-guides` flake input (`cells/server/flake.nix`,
pinned by rev). Own additions: the `RU Audio` custom format (+2500, parsed
Russian or dub keywords, not sub-only), `Dubs Only` neutralised, x265 softened.
Anime lives in `/tank/media/anime` as `Series (Year)/Season
01/Series S01Exx.mkv` with external `.ru.mka`/`.ru.ass` next to the video
(rename log in `/tank/media/anime/.rename-log.tsv`). Sonarr's series type is
forced to `standard`: `anime` fans a season search out per episode (380
Prowlarr queries vs one per indexer). Cartoons are not a
separate library any more: feature films live in `films`, episodic ones in
`series`.

## Kodi view

`catalog.py` (`media-catalog.timer`, every 5 min, as `qbittorrent`) builds
`/tank/media/kodi/{films,series,anime}/<Title (Year)>/` as hardlink trees of
the complete torrents in those categories, with an NFO holding the TMDB URL
(`BDMV/index.nfo` for disc folders, one `- Disc N` folder per disc). Names
are resolved through Radarr/Sonarr lookups (read-only): `tmdb:<id>` /
`imdb:<id>` in the torrent name; for films, the IMDb id on the bluebird-hd
page linked in the torrent comment when its title matches the name's; else
title + year from the name, with the page as the last resort when only the
year agrees (abbreviated disc names). Pages are fetched once, one per second,
into `/var/lib/media-catalog/pages/`; a page link can be wrong, so the name
check stays. The rest get the qBittorrent tag `needs-title` and the
`MediaNeedsTitle` alert; renaming the torrent to `Title (Year)` or
`tmdb:<id>` fixes it on the next run.

```bash
media-catalog --dry-run                # resolution table, writes nothing
journalctl -u media-catalog -o cat
```

## Secrets

Tracker logins are agenix-rekey secrets:
`secrets/imladris/{rutracker,kinozal}.age`, each a
`USERNAME=…\nPASSWORD=…` file encrypted to the workstation TPM identities and
the recovery key. `agenix rekey -a` re-encrypts them to imladris's host key;
imladris decrypts them into `/run/credstore` at activation, and they reach the
oneshot via `ImportCredential`; a missing file just skips that indexer.
`secrets/imladris/bluebird.age` holds one `Cookie: uid=…; pass=…` line from a
logged-in browser (the login form has a captcha) for `media-catalog`; when it
expires the run logs "not logged in" and keeps using the cached pages.

```bash
# create / rotate; recipients = both TPM pubkeys + recovery, the age1… strings
# in secrets-agenix-zfs.nix (one -r each)
printf 'USERNAME=%s\nPASSWORD=%s\n' user pass | rage -e -r age1tag1… -r age1tag1… -r age12tng… -o secrets/imladris/rutracker.age
# read back
rage -d -i secrets/$(uname -n)-nix-rage.pub secrets/imladris/rutracker.age
```

## Debug

```bash
media-configure                                                  # re-run, print the log
media-configure search sonarr 'seriesId=1&seasonNumber=1' [n]    # top releases with CF scores
journalctl -u media-configure -o cat
```

## Vontar X5 (Android TV, 192.168.10.103, DHCP lease)

The TV box. It plays the library in Kodi over NFS; its Kodi and TorrServe
settings are set by hand: `docs/vontar.md`.
