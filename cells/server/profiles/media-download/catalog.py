#!/usr/bin/env python3
"""media-catalog: Kodi's view of the seeded collection.

For every complete torrent in the qBittorrent categories films/series/anime,
resolve a TMDB id and build /tank/media/kodi/<kind>/<Title (Year)>/ as a
hardlink tree of the torrent content plus an NFO holding the TMDB URL. The
torrent directories are only read. Torrents that resolve to nothing get the
qBittorrent tag `needs-title`; renaming the torrent to `Title (Year)` or
`tmdb:<id>` fixes it on the next run.

Radarr and Sonarr are used for lookups only (GET).

  catalog.py [--dry-run] [--refresh]
    --dry-run  print the resolution table, write nothing
    --refresh  ignore cached resolutions
"""
import hashlib
import html
import json
import os
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

QBIT = os.environ.get("QBIT", "http://192.168.10.10:8080")
ROOT = os.environ.get("MEDIA_ROOT", "/tank/media")
VIEW = os.path.join(ROOT, "kodi")
STATE = os.environ.get("STATE", "/var/lib/media-catalog/catalog.json")
METRICS = os.environ.get("METRICS", "/var/lib/media-catalog/media-catalog.prom")
KODI = os.environ.get("KODI", "http://192.168.10.103:8080/jsonrpc")
ARR = {"radarr": "http://127.0.0.1:7878", "sonarr": "http://127.0.0.1:8989"}
# qBittorrent category -> (view dir, lookup app)
KINDS = {"films": ("films", "radarr"), "series": ("series", "sonarr"), "anime": ("anime", "sonarr")}
TAG = "needs-title"

YEAR = re.compile(r"^\(?((?:19|20)\d\d)\)?$")
SEASON = re.compile(r"^s\d\d(e\d\d+)?$", re.I)
EXPLICIT = re.compile(r"\b(tmdb|imdb|tvdb)[:\-]\s*(tt\d+|\d+)", re.I)


def log(*a):
    print(*a, flush=True)


def http(url, data=None, headers=None, timeout=30, raw=False):
    body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
    req = urllib.request.Request(url, data=body, headers=headers or {})
    r = urllib.request.urlopen(req, timeout=timeout).read().decode()
    return r if raw else (json.loads(r) if r.strip() else None)


class Arr:
    def __init__(self, name):
        self.base = ARR[name]
        txt = http(f"{self.base}/initialize.json", raw=True, timeout=10)
        self.key = re.search(r'"apiKey": *"([^"]*)', txt).group(1)

    def get(self, path, **q):
        url = f"{self.base}/api/v3{path}?{urllib.parse.urlencode(q)}"
        try:
            r = http(url, headers={"X-Api-Key": self.key})
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return []
            raise
        return r if isinstance(r, list) else [r] if r else []


def norm(s, article=True):
    s = unicodedata.normalize("NFKD", s.replace("&", " and ")).lower()
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"['’]", "", s)
    s = re.sub(r"[^\w]+", " ", s).replace("_", " ").strip()
    if not article:
        s = re.sub(r"^(the|a|an) ", "", s)
    return re.sub(r"\s+", " ", s)


def parse_name(name):
    """(title, year) from a release name; year None when absent."""
    base = re.sub(r"\.(mkv|mp4|avi|m2ts|iso)$", "", name, flags=re.I)
    toks = [t for t in re.split(r"[\s._]+", base) if t]
    cut = next((i for i, t in enumerate(toks) if SEASON.match(t)), len(toks))
    years = [i for i, t in enumerate(toks[:cut + 2]) if i > 0 and YEAR.match(t)]
    year = None
    if years:
        y = years[-1]
        year = int(YEAR.match(toks[y]).group(1))
        cut = min(cut, y)
    # BLUEBIRD disc names abbreviate the article: T_ODYSSEY_2026, T_THING_1982.
    if toks and toks[0] in ("T", "t"):
        toks[0] = "The"
    title = " ".join(toks[:cut])
    return re.sub(r"[()\[\]]", "", title).strip(), year


def titles(c):
    yield c.get("title", "")
    yield c.get("originalTitle") or ""
    for a in c.get("alternateTitles") or []:
        yield a.get("title", "")


def pick(cands, title, year, app):
    """The one candidate with an equal normalised title and equal year."""
    if not norm(title) or year is None and app == "radarr":
        return None
    for article in (True, False):
        want = norm(title, article)
        same = [c for c in cands if any(norm(t, article) == want for t in titles(c))]
        exact = [c for c in same if c.get("year") == year]
        # Sonarr's year is the first air date; release names carry the season's.
        if app == "sonarr" and not exact:
            exact = [c for c in same if year is None or abs((c.get("year") or 0) - year) <= 1]
        # TMDB keeps stub duplicates (two "Falling Down" 1993): no IMDb id = stub.
        if len(exact) > 1:
            exact = [c for c in exact if c.get("imdbId")]
        if len(exact) == 1:
            return exact[0]
        if exact:
            return None
    return None


def bdmt_title(path):
    for root, dirs, files in os.walk(path):
        if "bdmt_eng.xml" in files and root.endswith(os.path.join("META", "DL")):
            m = re.search(r"<di:name>(.*?)</di:name>", open(os.path.join(root, "bdmt_eng.xml"), errors="ignore").read())
            if m:
                t = html.unescape(m.group(1)).replace("™", "")
                t = re.sub(r"\s+-\s+.*$|\s*\([^)]*\)", "", t)
                return re.sub(r"\s+(19|20)\d\d$", "", t).strip()
        dirs[:] = [d for d in dirs if d.upper() in ("BDMV", "META", "DL") or root == path or d.lower().startswith("disc")]
    return None


def resolve(t, arr):
    """(candidate, method) or (None, reason)."""
    app = KINDS[t["category"]][1]
    a = arr[app]
    m = EXPLICIT.search(t["name"])
    if m:
        src, ident = m.group(1).lower(), m.group(2)
        if app == "radarr" and src == "tvdb":
            return None, "tvdb ids are for series"
        if app == "radarr":
            r = a.get("/movie/lookup/imdb", imdbId=ident) if src == "imdb" else a.get("/movie/lookup/tmdb", tmdbId=ident)
        else:
            r = a.get("/series/lookup", term=f"{src}:{ident}")
        return (r[0], src) if len(r) == 1 else (None, f"{src}:{ident} not found")
    title, year = parse_name(t["name"])
    path = "/movie/lookup" if app == "radarr" else "/series/lookup"
    if title:
        c = pick(a.get(path, term=f"{title} {year or ''}".strip()), title, year, app)
        if c:
            return c, "name"
    disc = bdmt_title(t["content_path"]) if app == "radarr" and os.path.isdir(t["content_path"]) else None
    if disc and year:
        c = pick(a.get(path, term=f"{disc} {year}"), disc, year, app)
        if c:
            return c, "disc"
    return None, f"no single match for {title!r} {year or '-'}" + (f", disc {disc!r}" if disc else "")


def safe(s):
    s = re.sub(r"\s*:\s*", " - ", s)
    return re.sub(r"\s+", " ", re.sub(r'[\\/*?"<>|]+', " ", s)).strip(" .")


def nfo_url(c, app):
    if app == "radarr":
        return f"https://www.themoviedb.org/movie/{c['tmdbId']}"
    if c.get("tmdbId"):
        return f"https://www.themoviedb.org/tv/{c['tmdbId']}"
    return f"https://thetvdb.com/?tab=series&id={c['tvdbId']}"


def disc_roots(path):
    """Directories directly holding a BDMV folder, sorted."""
    out = []
    for root, dirs, _ in os.walk(path):
        if "BDMV" in dirs:
            out.append(root)
            dirs[:] = []
        elif root.count(os.sep) - path.count(os.sep) >= 3:
            dirs[:] = []
    return sorted(out)


def plan(t, c, app, label):
    """{view dir: [(src, dst) ...]} plus {nfo path: url} for one torrent."""
    kind = KINDS[t["category"]][0]
    src = t["content_path"]
    url = nfo_url(c, app)
    links, nfos = {}, {}
    if app == "sonarr":
        show = os.path.join(VIEW, kind, label)
        dst = os.path.join(show, safe(os.path.basename(src)))
        links[dst] = tree(src, dst)
        nfos[os.path.join(show, "tvshow.nfo")] = url
        return links, nfos
    discs = disc_roots(src) if os.path.isdir(src) else []
    if len(discs) > 1:
        for n, d in enumerate(discs, 1):
            dst = os.path.join(VIEW, kind, f"{label} - Disc {n}")
            links[dst] = tree(d, dst)
            nfos[os.path.join(dst, "BDMV", "index.nfo")] = url
    elif discs:
        dst = os.path.join(VIEW, kind, label)
        links[dst] = tree(discs[0], dst)
        nfos[os.path.join(dst, "BDMV", "index.nfo")] = url
    else:
        dst = os.path.join(VIEW, kind, label)
        links[dst] = tree(src, dst)
        if os.path.isfile(src):
            nfos[os.path.join(dst, os.path.splitext(os.path.basename(src))[0] + ".nfo")] = url
        nfos[os.path.join(dst, "movie.nfo")] = url
    return links, nfos


def tree(src, dst):
    if os.path.isfile(src):
        return [(src, os.path.join(dst, os.path.basename(src)))]
    pairs = []
    for root, _, files in os.walk(src):
        rel = os.path.relpath(root, src)
        for f in files:
            pairs.append((os.path.join(root, f), os.path.normpath(os.path.join(dst, rel, f))))
    return pairs


def in_view(p):
    p = os.path.realpath(p)
    return p.startswith(VIEW + os.sep) and p.count(os.sep) - VIEW.count(os.sep) >= 2


def remove(path):
    if not in_view(path) or not os.path.lexists(path):
        return
    shutil.rmtree(path)
    parent = os.path.dirname(path)
    # A show folder left with only its tvshow.nfo goes too.
    if in_view(parent) and set(os.listdir(parent)) <= {"tvshow.nfo"}:
        shutil.rmtree(parent)


def sweep(keep, shows):
    """Remove view entries no torrent owns; True if any went."""
    gone = False
    for kind, _ in KINDS.values():
        base = os.path.join(VIEW, kind)
        for top in (os.path.join(base, e) for e in (os.listdir(base) if os.path.isdir(base) else [])):
            if top in keep:
                continue
            if top not in shows:
                remove(top)
                gone = True
                continue
            for sub in (os.path.join(top, s) for s in os.listdir(top) if s != "tvshow.nfo"):
                if sub not in keep:
                    remove(sub)
                    gone = True
    return gone


def build(dst, pairs):
    tmp = dst + ".tmp"
    remove(tmp)
    for s, d in pairs:
        d = tmp + d[len(dst):]
        os.makedirs(os.path.dirname(d), exist_ok=True)
        os.link(s, d)
    if os.path.lexists(dst):
        remove(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.rename(tmp, dst)


def kodi(method):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method}).encode()
    try:
        http(KODI, body, {"Content-Type": "application/json"}, timeout=5)
        log(f"kodi: {method}")
    except (OSError, urllib.error.URLError) as e:
        log(f"kodi: {method} skipped ({e})")


def qbit_tags(add, drop):
    for verb, hashes in (("addTags", add), ("removeTags", drop)):
        if hashes:
            http(f"{QBIT}/api/v2/torrents/{verb}", {"hashes": "|".join(hashes), "tags": TAG}, raw=True)


def main():
    dry = "--dry-run" in sys.argv
    refresh = "--refresh" in sys.argv or dry
    old = json.load(open(STATE))["torrents"] if os.path.exists(STATE) else {}
    arr = {n: Arr(n) for n in ARR}
    ts = [t for t in http(f"{QBIT}/api/v2/torrents/info") if t["category"] in KINDS and t["progress"] == 1]

    new, unresolved, rows, keep, shows, changed = {}, [], [], set(), set(), False
    for t in sorted(ts, key=lambda t: (t["added_on"], t["hash"])):
        h, app = t["hash"], KINDS[t["category"]][1]
        prev = old.get(h, {})
        if not refresh and prev.get("name") == t["name"] and prev.get("category") == t["category"]:
            c, how = prev.get("match"), prev.get("method")
        else:
            c, how = resolve(t, arr)
            if c:
                c = {k: c.get(k) for k in ("title", "year", "tmdbId", "tvdbId", "imdbId")}
        rows.append((t["category"], how if c else "-", f"{c['title']} ({c['year']})" if c else how, t["name"]))
        new[h] = entry = {"name": t["name"], "category": t["category"], "match": c, "method": how}
        if not c:
            unresolved.append(t)
            continue
        label = safe(f"{c['title']} ({c['year']})")
        links, nfos = plan(t, c, app, label)
        # A second torrent of the same film gets its own folder, not the first one's.
        if app == "radarr" and keep & set(links):
            links, nfos = plan(t, c, app, f"{label} [{h[:6]}]")
        keep |= set(links)
        if app == "sonarr":
            shows |= {os.path.dirname(d) for d in links}
        sig = hashlib.sha256(json.dumps([sorted(links.items()), sorted(nfos.items())]).encode()).hexdigest()[:16]
        entry["sig"] = sig
        if dry or prev.get("sig") == sig and all(os.path.isdir(d) for d in links):
            continue
        for d, pairs in links.items():
            build(d, pairs)
        for p, url in nfos.items():
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(url + "\n")
        changed = True

    if dry:
        for r in sorted(rows, key=lambda r: r[3].lower()):
            log(" | ".join(r))
        n = len(rows)
        log(f"resolved {n - len(unresolved)}/{n}")
        return

    removed = sweep(keep, shows)
    tagged = {t["hash"] for t in http(f"{QBIT}/api/v2/torrents/info?tag={TAG}")}
    want = {t["hash"] for t in unresolved}
    qbit_tags(sorted(want - tagged), sorted(tagged - want))
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".tmp", "w") as f:
        json.dump({"torrents": new}, f, ensure_ascii=False, indent=1)
    os.replace(STATE + ".tmp", STATE)
    with open(METRICS + ".tmp", "w") as f:
        f.write("# TYPE media_catalog_unresolved gauge\n"
                f"media_catalog_unresolved {len(unresolved)}\n"
                "# TYPE media_catalog_last_run_seconds gauge\n"
                f"media_catalog_last_run_seconds {int(time.time())}\n")
    os.chmod(METRICS + ".tmp", 0o644)
    os.replace(METRICS + ".tmp", METRICS)
    log(f"catalog: {len(new)} torrents, {len(unresolved)} unresolved, view {'changed' if changed or removed else 'unchanged'}")
    if changed or removed:
        kodi("VideoLibrary.Scan")
    if removed:
        kodi("VideoLibrary.Clean")


if __name__ == "__main__":
    main()
