#!/usr/bin/env python3
"""media-catalog: Kodi's view of the seeded collection.

For every complete torrent in the qBittorrent categories films/series/anime,
resolve a TMDB id and build /tank/media/kodi/<kind>/<Title (Year)>/ as a
hardlink tree of the torrent content plus an NFO holding the TMDB URL. The
torrent directories are only read. Films take the IMDb ids from the tracker
page in the torrent comment (bluebird-hd, fetched once and kept); everything
else resolves by name. Torrents that resolve to nothing get the qBittorrent
tag `needs-title`; renaming the torrent to `Title (Year)` or `tmdb:<id>`
fixes it on the next run and overrides the page. A film torrent holding
several films (one video file each) gets one view folder per file, matched
to the page's or the name's ids by year.

Radarr and Sonarr are used for lookups only (GET).

  catalog.py [--dry-run] [--refresh]
    --dry-run  print the resolution table, write nothing, fetch no page
    --refresh  ignore cached resolutions
"""
import hashlib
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
PAGES = os.environ.get("PAGES", "/var/lib/media-catalog/pages")
KODI = os.environ.get("KODI", "http://192.168.10.103:8080/jsonrpc")
ARR = {"radarr": "http://127.0.0.1:7878", "sonarr": "http://127.0.0.1:8989"}
# qBittorrent category -> (view dir, lookup app)
KINDS = {"films": ("films", "radarr"), "series": ("series", "sonarr"), "anime": ("anime", "sonarr")}
TAG = "needs-title"
VIDEO = re.compile(r"\.(mkv|mp4|avi|m2ts)$", re.I)
# Samples and extras stay out of a collection's split.
MIN_PART = 1 << 30

YEAR = re.compile(r"^\(?((?:19|20)\d\d)\)?$")
SEASON = re.compile(r"^s\d\d(e\d\d+)?$", re.I)
EXPLICIT = re.compile(r"\b(tmdb|imdb|tvdb)[:\-]\s*(tt\d+|\d+)", re.I)
TRACKER = re.compile(r"https?://bluebird-hd\.org/details\.php\?id=\d+")
PAGE_IMDB = re.compile(r"imdb\.com/title/tt(\d+)")
UA = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"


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


def by_id(a, src, ident):
    r = a.get("/movie/lookup/imdb", imdbId=ident) if src == "imdb" else a.get("/movie/lookup/tmdb", tmdbId=ident)
    return r[0] if len(r) == 1 else None


def same_title(c, title):
    """The name starts with one of c's titles; names carry release tags after it."""
    have = norm(title, False) + " "
    return have.strip() != "" and any(have.startswith(norm(x, False) + " ") for x in titles(c) if norm(x, False))


class Pages:
    """Tracker pages by torrent hash: kept on disk, each fetched once."""

    def __init__(self, fetch):
        self.cookie = cookie() if fetch else None
        self.last = 0.0

    def imdb(self, t):
        """IMDb ids on the torrent's tracker page, in page order; [] if none."""
        m = TRACKER.search(t.get("comment") or "")
        if not m:
            return []
        path = os.path.join(PAGES, t["hash"] + ".html")
        if os.path.exists(path):
            page = open(path, encoding="cp1251", errors="replace").read()
        elif self.cookie:
            page = self.fetch(m.group(0), path)
        else:
            return []
        # The tracker pads some ids: tt000084787 is tt0084787.
        return list(dict.fromkeys(f"tt{int(n):07d}" for n in PAGE_IMDB.findall(page)))

    def fetch(self, url, path):
        time.sleep(max(0.0, self.last + 1 - time.time()))
        self.last = time.time()
        req = urllib.request.Request(url, headers={"Cookie": self.cookie, "User-Agent": UA})
        try:
            raw = urllib.request.urlopen(req, timeout=30).read()
        except OSError as e:
            log(f"page {url}: {e}")
            return ""
        page = raw.decode("cp1251", errors="replace")
        # An expired cookie gets the login form with status 200.
        if "logout.php" not in page:
            log(f"page {url}: not logged in, no more fetches this run")
            self.cookie = None
            return ""
        os.makedirs(PAGES, exist_ok=True)
        with open(path + ".tmp", "wb") as f:
            f.write(raw)
        os.replace(path + ".tmp", path)
        return page


def cookie():
    d = os.environ.get("CREDENTIALS_DIRECTORY")
    p = os.path.join(d, "media-bluebird") if d else None
    if not p or not os.path.exists(p):
        return None
    return re.sub(r"^cookie:\s*", "", open(p).read().strip(), flags=re.I) or None


def video_parts(path):
    """Big video files of a film-collection torrent, relative paths, sorted."""
    if not os.path.isdir(path) or disc_roots(path):
        return []
    out = []
    for root, _, files in os.walk(path):
        for f in files:
            p = os.path.join(root, f)
            if VIDEO.search(f) and os.path.getsize(p) >= MIN_PART:
                out.append(os.path.relpath(p, path))
    return sorted(out)


def resolve_parts(t, a, ids, how):
    """[(file, candidate)] for a torrent holding several films, or (None, reason).

    Each file takes the id whose year it carries; without ids it resolves by name.
    """
    files = video_parts(t["content_path"])
    if len(files) < 2:
        return None, "not a collection"
    cands = [c for c in (by_id(a, s, i) for s, i in ids) if c]
    if len(cands) < len(ids):
        return None, "an id is not found"
    out = []
    for f in files:
        # BLUEBIRD numbers collection files: 04FAST&Furious_2009_...
        title, year = parse_name(re.sub(r"^\d{1,2}(?=\D)", "", os.path.basename(f)))
        if cands:
            same = [c for c in cands if c.get("year") == year]
            c = same[0] if len(same) == 1 else pick(same, title, year, "radarr")
        else:
            c = pick(a.get("/movie/lookup", term=f"{title} {year or ''}".strip()), title, year, "radarr")
        if not c:
            return None, f"no single match for part {f!r}"
        out.append((f, c))
    if len({c["tmdbId"] for _, c in out}) < len(out):
        return None, "two parts resolve to one film"
    return out, how


def resolve_film(t, a, pages):
    named = [(s.lower(), i) for s, i in EXPLICIT.findall(t["name"])]
    if any(s == "tvdb" for s, _ in named):
        return None, "tvdb ids are for series"
    if len(named) == 1:
        c = by_id(a, *named[0])
        return (c, named[0][0]) if c else (None, "{}:{} not found".format(*named[0]))
    if named:
        return resolve_parts(t, a, named, "parts-id")
    paged = [("imdb", i) for i in pages.imdb(t)]
    if len(paged) > 1:
        r = resolve_parts(t, a, paged, "parts-page")
        if r[0]:
            return r
        paged = []
    title, year = parse_name(t["name"])
    p = by_id(a, *paged[0]) if paged else None
    if p and same_title(p, title):
        return p, "page"
    c = pick(a.get("/movie/lookup", term=f"{title} {year or ''}".strip()), title, year, "radarr") if title else None
    if c:
        return c, "name"
    # Disc names abbreviate the title (MKII_2026): the page decides when the year agrees.
    # A page link can point at the wrong film (PRESSURE_2026), so the name wins above.
    if p and year and abs((p.get("year") or 0) - year) <= 1:
        return p, "page"
    r = resolve_parts(t, a, [], "parts")
    if r[0]:
        return r
    seen = f", page {p['title']} ({p['year']})" if p else ""
    return None, f"no single match for {title!r} {year or '-'}{seen}"


def resolve_series(t, a):
    m = EXPLICIT.search(t["name"])
    if m:
        src, ident = m.group(1).lower(), m.group(2)
        r = a.get("/series/lookup", term=f"{src}:{ident}")
        return (r[0], src) if len(r) == 1 else (None, f"{src}:{ident} not found")
    title, year = parse_name(t["name"])
    c = pick(a.get("/series/lookup", term=f"{title} {year or ''}".strip()), title, year, "sonarr") if title else None
    return (c, "name") if c else (None, f"no single match for {title!r} {year or '-'}")


def resolve(t, arr, pages):
    """(candidate, method), ([(file, candidate)], method) or (None, reason)."""
    app = KINDS[t["category"]][1]
    return resolve_film(t, arr[app], pages) if app == "radarr" else resolve_series(t, arr[app])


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


def slim(c):
    return {k: c.get(k) for k in ("title", "year", "tmdbId", "tvdbId", "imdbId")}


def main():
    dry = "--dry-run" in sys.argv
    refresh = "--refresh" in sys.argv or dry
    old = json.load(open(STATE))["torrents"] if os.path.exists(STATE) else {}
    arr = {n: Arr(n) for n in ARR}
    pages = Pages(fetch=not dry)
    ts = [t for t in http(f"{QBIT}/api/v2/torrents/info") if t["category"] in KINDS and t["progress"] == 1]

    new, unresolved, rows, keep, shows, changed = {}, [], [], set(), set(), False
    for t in sorted(ts, key=lambda t: (t["added_on"], t["hash"])):
        h, app = t["hash"], KINDS[t["category"]][1]
        prev = old.get(h, {})
        if not refresh and prev.get("match") and prev.get("name") == t["name"] and prev.get("category") == t["category"]:
            c, how = prev.get("match"), prev.get("method")
        else:
            c, how = resolve(t, arr, pages)
            if isinstance(c, list):
                c = [dict(slim(m), file=f) for f, m in c]
            elif c:
                c = slim(c)
        shown = "; ".join(f"{m['title']} ({m['year']})" for m in c) if isinstance(c, list) else f"{c['title']} ({c['year']})" if c else how
        rows.append((t["category"], how if c else "-", shown, t["name"]))
        new[h] = entry = {"name": t["name"], "category": t["category"], "match": c, "method": how}
        if not c:
            unresolved.append(t)
            continue
        links, nfos = {}, {}
        # A collection torrent: one view folder per film file, the torrent untouched.
        for part, m in ([(os.path.join(t["content_path"], m["file"]), m) for m in c] if isinstance(c, list) else [(t["content_path"], c)]):
            pt = dict(t, content_path=part)
            label = safe(f"{m['title']} ({m['year']})")
            pl, pn = plan(pt, m, app, label)
            # A second torrent of the same film gets its own folder, not the first one's.
            if app == "radarr" and (keep | set(links)) & set(pl):
                pl, pn = plan(pt, m, app, f"{label} [{h[:6]}]")
            links |= pl
            nfos |= pn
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
