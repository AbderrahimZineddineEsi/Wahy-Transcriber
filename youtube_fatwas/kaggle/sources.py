"""Where a run's audio comes from: a YouTube playlist (yt-dlp, in fatwa_farm.py) or archive.org (this module).

    kind(url) -> "youtube" | "archive"
    list_archive(url, include_video=False, sample_bitrate=True) -> {"id", "title", "kind", "items", "entries",
                                                                     "groups", "formats", "skipped", "errors"}
    title_key(title) -> str          a normalized title: what a dataset already has, whatever the source

archive.org URLs: an item (`/details/<item>`, `/download/<item>[/<path>]`, a path keeps only that file, folder or
ZIP), a collection (`/details/<collection>`, mediatype collection: its items), a search (`/search?query=...`,
`/search.php?query=...`, `/advancedsearch.php?q=...`). Items are read through `https://archive.org/metadata/<item>`,
collections and searches through the advancedsearch API (paged).

ZIPs: listed member by member from the ZIP's own central directory (1-2 HTTP Range reads per ZIP), not from
archive.org's HTML zip view: that view collapses double spaces in names, and its member links then fail ("unzip:
no match"; 2 of 15 in one Fawzan ZIP), and a member it serves can carry an HTML error page after the audio. A member
is downloaded alone, never the whole ZIP: HTTP Range on the ZIP for its local header and compressed bytes, inflated
here, CRC checked, resumable. Its `download_url`/`url` is still the zip-view address
(`/download/<item>/<zip>/<member>`), which a browser opens.

One recording, many copies: archive.org derivatives (an .ogg made from an .mp3, an .mp3 made from a .flac) and
audio/video twin ZIPs (`X - صوتي.zip` / `X - مرئي.zip`). Within an item one entry is kept per title_key: audio
over video, the original over a derivative unless the original is wav/flac (then the derivative mp3). Video files
are used only with include_video=True, and then only for recordings that have no audio copy in the item (counted in
`skipped`: `video_twin` = has an audio copy, `video_only` = no audio copy, left out because include_video is off).

Durations: the metadata `length` when there is one (loose files); otherwise bytes x 8 / bitrate (`duration_est:
True`), the bitrate from ffprobe on the first 256 KB of one file per group, else the metadata bitrate, else 64 kbps.

Stdlib + requests (runs in Kaggle's Python and in the platform). Polite: sequential or <= 4 requests in parallel,
timeouts, retries with backoff, nothing cached.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse as up
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

ARCHIVE = "https://archive.org"
AUDIO_EXT = {"mp3", "m4a", "ogg", "opus", "wav", "flac", "wma", "aac"}
VIDEO_EXT = {"mp4", "webm", "mkv"}
LOSSLESS = {"wav", "flac"}
DEFAULT_KBPS = 64
UA = "tadqeeq-fatwa-farm/1.0 (+archive.org audio listing; python-requests)"
TIMEOUT = 60
PARALLEL = 4                      # requests in flight at most (item metadata, ZIP directories, ffprobe)
MAX_SEARCH_ITEMS = 5000
# group suffixes that only say which copy a ZIP / folder is: "X - صوتي", "X (مرئي)", "X_audio", "X - mp3"
_COPY_SUFFIX = re.compile(r"[\s_\-–—(\[]*(?:صوتي|صوت|مرئي|مرئى|فيديو|audio|video|mp3|mp4)[\s)\]]*$", re.I)
_TRACK = re.compile(r"^\s*\d{1,4}\s*[-._)]+\s*")       # "01. ", "001 - ", "7) ", "02_"


# ---- kinds of URL ------------------------------------------------------------------------------------------------
def kind(url: str) -> str:
    """"archive" for an archive.org URL, else "youtube" (yt-dlp takes playlists, channels and videos)."""
    host = up.urlsplit(str(url or "").strip()).netloc.lower()
    return "archive" if host == "archive.org" or host.endswith(".archive.org") else "youtube"


def parse(url: str) -> dict:
    """{"kind": "item", "id", "path"} (a collection is found out later, from its metadata) or
    {"kind": "search", "query"}."""
    u = up.urlsplit(str(url).strip())
    q = up.parse_qs(u.query)
    parts = [up.unquote(p) for p in u.path.split("/") if p]
    if parts and parts[0] in ("search", "search.php", "advancedsearch.php"):
        query = (q.get("query") or q.get("q") or [""])[0].strip()
        filters = [f for f in q.get("and[]", []) if f.strip()]
        query = " AND ".join([f"({query})"] * bool(query) + filters)
        if not query:
            raise ValueError(f"no search query in {url}")
        return {"kind": "search", "query": query}
    if len(parts) >= 2 and parts[0] in ("details", "download", "embed", "metadata"):
        return {"kind": "item", "id": parts[1], "path": "/".join(parts[2:])}
    raise ValueError(f"not an archive.org item, collection or search URL: {url}")


# ---- HTTP --------------------------------------------------------------------------------------------------------
def session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = UA
    return s


def get(s: requests.Session, url: str, *, tries: int = 4, timeout: float = TIMEOUT, ok=(200, 206), **kw):
    """GET with retries: connection errors, 429 and 5xx wait 2, 4, 8 s (or Retry-After)."""
    err: Exception | None = None
    for k in range(tries):
        try:
            r = s.get(url, timeout=timeout, **kw)
            if r.status_code in ok:
                return r
            if r.status_code not in (429, 500, 502, 503, 504):
                r.raise_for_status()
                raise requests.HTTPError(f"HTTP {r.status_code} for {url}", response=r)
            err = requests.HTTPError(f"HTTP {r.status_code} for {url}", response=r)
            wait = float(r.headers.get("Retry-After") or 0) or 2 ** (k + 1)
        except (requests.ConnectionError, requests.Timeout) as e:
            err, wait = e, 2 ** (k + 1)
        if k + 1 < tries:
            time.sleep(min(wait, 60))
    raise err  # type: ignore[misc]


def download_url(item: str, path: str) -> str:
    """The URL of a file in an item; for a ZIP member, path = "<zip>/<member>" (archive.org's zip view)."""
    return f"{ARCHIVE}/download/{up.quote(item)}/{up.quote(path, safe='/')}"


# ---- ZIP central directory over HTTP Range -----------------------------------------------------------------------
def _name(raw: bytes, flags: int, extra: bytes) -> str:
    if flags & 0x800:
        return raw.decode("utf-8", "replace")
    i = 0
    while i + 4 <= len(extra):                                # Info-ZIP Unicode Path extra field
        tag, n = struct.unpack_from("<HH", extra, i)
        if tag == 0x7075 and n > 5:
            return extra[i + 9:i + 4 + n].decode("utf-8", "replace")
        i += 4 + n
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp437")


def parse_central_directory(cd: bytes) -> list[dict]:
    """[{"name", "size", "csize", "method", "crc", "offset"}] of a ZIP's central directory (directories left out;
    zip64 sizes and offsets read from their extra field)."""
    out, i = [], 0
    while i + 46 <= len(cd) and cd[i:i + 4] == b"PK\x01\x02":
        (_, _, _, flags, method, _, _, crc, csize, size, nlen, elen, clen, _, _, _, off) = struct.unpack_from("<4s6H3I5H2I", cd, i)
        raw = cd[i + 46:i + 46 + nlen]
        extra = cd[i + 46 + nlen:i + 46 + nlen + elen]
        if 0xFFFFFFFF in (size, csize, off):                  # zip64 extra field: the maxed values, in this order
            j = 0
            while j + 4 <= len(extra):
                tag, n = struct.unpack_from("<HH", extra, j)
                if tag == 0x0001:
                    vals = [struct.unpack_from("<Q", extra, k)[0] for k in range(j + 4, j + 4 + n - 7, 8)]
                    if size == 0xFFFFFFFF and vals:
                        size = vals.pop(0)
                    if csize == 0xFFFFFFFF and vals:
                        csize = vals.pop(0)
                    if off == 0xFFFFFFFF and vals:
                        off = vals.pop(0)
                    break
                j += 4 + n
        name = _name(raw, flags, extra)
        if not name.endswith("/"):
            out.append({"name": name, "size": size, "csize": csize, "method": method, "crc": crc, "offset": off})
        i += 46 + nlen + elen + clen
    return out


def zip_members(s: requests.Session, item: str, zip_path: str) -> list[dict]:
    """The members of a ZIP in an item, from its central directory: 1-2 Range requests."""
    url = download_url(item, zip_path)
    tail_r = get(s, url, headers={"Range": "bytes=-65558"})
    tail = tail_r.content
    total = int((tail_r.headers.get("Content-Range") or "/0").rsplit("/", 1)[-1] or 0) or len(tail)
    base = total - len(tail)
    e = tail.rfind(b"PK\x05\x06")
    if e < 0:
        raise ValueError(f"{zip_path}: no ZIP end record")
    n, cd_size, cd_off = struct.unpack_from("<H2I", tail, e + 10)
    if 0xFFFFFFFF in (cd_size, cd_off) or n == 0xFFFF:       # zip64: the locator sits just before the end record
        loc = tail.rfind(b"PK\x06\x07", 0, e)
        z64 = struct.unpack_from("<Q", tail, loc + 8)[0]
        rec = tail[z64 - base:z64 - base + 56] if z64 >= base else \
            get(s, url, headers={"Range": f"bytes={z64}-{z64 + 55}"}).content
        cd_size, cd_off = struct.unpack_from("<2Q", rec, 40)
    if cd_off >= base:
        cd = tail[cd_off - base:cd_off - base + cd_size]
    else:
        cd = get(s, url, headers={"Range": f"bytes={cd_off}-{cd_off + cd_size - 1}"}).content
    return parse_central_directory(cd)


# ---- titles ------------------------------------------------------------------------------------------------------
def file_title(path: str) -> str:
    """'أحكام الرضاع - صوتي/01. [80 84] هل يجوز..._x.mp3' -> '[80 84] هل يجوز... x' (no folder, extension, track
    number; underscores read as spaces; spaces collapsed)."""
    stem = path.rsplit("/", 1)[-1]
    stem = stem.rsplit(".", 1)[0] if "." in stem else stem
    t = " ".join(stem.replace("_", " ").split())
    return _TRACK.sub("", t) or t


def group_name(name: str) -> str:
    """A ZIP or folder name -> the group: no extension, no copy suffix ('- صوتي', '(مرئي)', '_audio')."""
    g = name.rsplit("/", 1)[-1]
    if g.lower().endswith(".zip"):
        g = g[:-4]
    g = " ".join(g.replace("_", " ").split())
    return _COPY_SUFFIX.sub("", g).strip(" -–—_") or g


_clean = None


def _cleaner():
    """fatwa_farm.clean_title (the farm sets it; elsewhere it is loaded from the file next to this one)."""
    global _clean
    if _clean is None:
        mod = sys.modules.get("fatwa_farm")
        if mod is None or not hasattr(mod, "clean_title"):
            spec = importlib.util.spec_from_file_location("_sources_fatwa_farm", Path(__file__).with_name("fatwa_farm.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        _clean = mod.clean_title
    return _clean


_TASHKEEL = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_BRACKET_NUM = re.compile(r"[\[(（]\s*[\d٠-٩\s/\\\-–—_.,]*[\d٠-٩][\d٠-٩\s/\\\-–—_.,]*[\])）]")
# a trailing credit cut short by a file-name limit ("... الشيخ صالح الفوز"): dropped from every key alike
_TAIL_CREDIT = re.compile(r"\s*[-|–—]?\s*(?:ل?لشيخ|الشيخ|العلامة|فضيلة|سماحة|معالي)(?:\s+\S+){0,3}\s*$")
_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ک": "ك", "ی": "ي",
                       **{chr(0x660 + d): str(d) for d in range(10)}, **{chr(0x6F0 + d): str(d) for d in range(10)}})


def title_key(title: str | None) -> str:
    """A title reduced to what identifies the recording across sources: fatwa_farm.clean_title, then no numbers in
    brackets, no trailing (possibly cut) credit, no tashkeel/tatweel, one alef/ya/ta-marbuta form, no punctuation
    and no spaces. '[254 /641] هَلْ يَجُوزُ؟ - الشيخ صالح الفوزان' and '[254 641] هل يجوز الشيخ صالح الفوز'
    give the same key."""
    t = unicodedata.normalize("NFKC", str(title or ""))
    t = _cleaner()(t)
    t = _BRACKET_NUM.sub(" ", t)
    t = _TASHKEEL.sub("", t)
    prev = None
    while prev != t:
        prev, t = t, _TAIL_CREDIT.sub("", t)
    t = t.translate(_FOLD).lower()
    return re.sub(r"[\W_]+", "", t)


class KeySet:
    """Title keys already done, matched as `key in keyset`: the same key, or, for keys of at least PREFIX_MIN
    characters, one being the start of the other. That covers file names cut short: archive.org's Fawzan names stop
    at 104 characters (3,376 of 10,892 do), so their key is the start of the YouTube title's key (2,445 -> 2,842 of
    the 4,997 playlist titles found). Keys shorter than MIN_LEN never match: too generic to trust."""
    MIN_LEN = 8
    PREFIX_MIN = 40

    def __init__(self, keys=()):
        self.keys: set[str] = set()
        self.by_head: dict[str, list[str]] = {}
        for k in keys:
            self.add(k)

    def add(self, k: str) -> None:
        if not k or k in self.keys:
            return
        self.keys.add(k)
        if len(k) >= self.PREFIX_MIN:
            self.by_head.setdefault(k[:self.PREFIX_MIN], []).append(k)

    def __contains__(self, k: str) -> bool:
        if not k or len(k) < self.MIN_LEN:
            return False
        if k in self.keys:
            return True
        return len(k) >= self.PREFIX_MIN and any(
            a.startswith(k) or k.startswith(a) for a in self.by_head.get(k[:self.PREFIX_MIN], ()))

    def __len__(self) -> int:
        return len(self.keys)


# ---- listing -----------------------------------------------------------------------------------------------------
def _ext(path: str) -> str:
    return path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""


def _seconds(v) -> float | None:
    """metadata `length`: '5232.46' or '01:27:12' or '27:12'."""
    if v in (None, ""):
        return None
    try:
        if ":" in str(v):
            x = 0.0
            for p in str(v).split(":"):
                x = 60 * x + float(p)
            return x
        return float(v)
    except ValueError:
        return None


def _rank(c: dict) -> tuple:
    """Lower is better among copies of one recording: audio before video; an original before a derivative,
    except a wav/flac original (its derivative mp3 is better); mp3 before other derivative formats."""
    lossless_orig = c["format"] in LOSSLESS and not c["derivative"]
    return (c["format"] in VIDEO_EXT, lossless_orig, c["derivative"] and c["format"] != "mp3", c["derivative"],
            c["order"])


def item_candidates(s: requests.Session, meta: dict, path: str = "", errors: list | None = None) -> tuple[list[dict], dict]:
    """Every audio/video file of one item (loose files and ZIP members), before the dedup; and how many other
    files there were. `path` keeps only that file, folder or ZIP (or a member / folder inside a ZIP)."""
    item = meta.get("metadata", {}).get("identifier") or str(meta.get("dir", "")).rsplit("/", 1)[-1]
    skipped = {"not_media": 0}
    out: list[dict] = []
    zips = []
    path = path.strip("/")
    under = lambda name, p: not p or name == p or name.startswith(p + "/")
    for f in meta.get("files", []):
        name = f.get("name") or ""
        ext = _ext(name)
        if not (under(name, path) or (ext == "zip" and path.startswith(name + "/"))):
            continue
        if ext == "zip":
            if f.get("source") == "derivative":           # page-image ZIPs and the like
                skipped["not_media"] += 1
            else:
                zips.append(f)
            continue
        if ext not in AUDIO_EXT | VIDEO_EXT or f.get("source") == "metadata":
            skipped["not_media"] += 1
            continue
        try:
            kbps = float(f.get("bitrate") or 0) or None
        except ValueError:
            kbps = None
        out.append({"item": item, "path": name, "folder": name.rsplit("/", 1)[0] if "/" in name else "",
                    "bytes": int(f.get("size") or 0), "format": ext, "derivative": f.get("source") == "derivative",
                    "duration": _seconds(f.get("length")), "kbps": kbps, "zip": None})

    def members(f: dict):
        try:
            return f, zip_members(s, item, f["name"])
        except Exception as e:  # noqa: BLE001  a broken ZIP is reported; the rest goes on
            if errors is not None:
                errors.append(f"{item}/{f['name']}: {type(e).__name__}: {str(e)[:150]}")
            return f, []
    with ThreadPoolExecutor(PARALLEL) as ex:
        for f, mem in ex.map(members, zips):
            inner = path[len(f["name"]) + 1:] if path.startswith(f["name"] + "/") else ""
            for m in mem:
                if not under(m["name"], inner):
                    continue
                ext = _ext(m["name"])
                if ext not in AUDIO_EXT | VIDEO_EXT:
                    skipped["not_media"] += 1
                    continue
                out.append({"item": item, "path": f"{f['name']}/{m['name']}", "folder": f["name"],
                            "bytes": m["size"], "format": ext, "derivative": False, "duration": None, "kbps": None,
                            "zip": f["name"], "member": m})
    return out, skipped


def choose(cands: list[dict], include_video: bool = False) -> tuple[list[dict], dict]:
    """One entry per (item, title_key), the best copy by _rank; the others counted by why they were skipped.
    A video file is kept only when its recording has no audio copy in the item AND include_video is set
    (otherwise it is counted as `video_only`)."""
    skipped = {"video_twin": 0, "video_only": 0, "derivative": 0, "duplicate": 0}
    by: dict[tuple, list[dict]] = {}
    for k, c in enumerate(cands):
        c["order"] = k
        c["title"] = file_title(c["path"])
        c["key"] = title_key(c["title"]) or c["title"]
        by.setdefault((c["item"], c["key"]), []).append(c)
    keep = []
    for copies in by.values():
        copies.sort(key=_rank)
        best = copies[0]
        if best["format"] in VIDEO_EXT and not include_video:
            skipped["video_only"] += len(copies)
            continue
        keep.append(best)
        for c in copies[1:]:
            if c["format"] in VIDEO_EXT and best["format"] not in VIDEO_EXT:
                skipped["video_twin"] += 1
            elif c["derivative"] or best["derivative"]:
                skipped["derivative"] += 1
            else:
                skipped["duplicate"] += 1
    keep.sort(key=lambda c: c["order"])
    return keep, skipped


# ---- downloads ---------------------------------------------------------------------------------------------------
def _zip_data_start(s: requests.Session, item: str, zip_path: str, offset: int) -> int:
    """Where a member's compressed bytes start: after its local header (whose extra field may differ from the
    central directory's)."""
    h = get(s, download_url(item, zip_path), headers={"Range": f"bytes={offset}-{offset + 29}"}).content
    if h[:4] != b"PK\x03\x04":
        raise ValueError("no local ZIP header at the member's offset")
    nlen, elen = struct.unpack_from("<2H", h, 26)
    return offset + 30 + nlen + elen


def _range_to(s: requests.Session, url: str, part: Path, first: int, last: int, timeout: float) -> None:
    """Append bytes first+len(part)..last of `url` to `part` (resumes where an earlier try stopped)."""
    have = part.stat().st_size if part.exists() else 0
    if first + have > last:
        return
    with s.get(url, headers={"Range": f"bytes={first + have}-{last}"}, stream=True, timeout=timeout) as r:
        if r.status_code != 206:
            raise requests.HTTPError(f"HTTP {r.status_code} (wanted 206) for {url}", response=r)
        with part.open("ab") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)


def download(e: dict, dest: Path, s: requests.Session | None = None, tries: int = 4, timeout: float = 120) -> Path:
    """Fetch one entry into `dest` (its suffix is set from the entry's format). A ZIP member is read from the ZIP
    with HTTP Range (local header, then its compressed bytes; inflated here, CRC checked), a loose file with Range
    too; both resume from a `.part` file after a broken connection. Raises after `tries` failures."""
    s = s or session()
    dest = Path(dest).with_suffix("." + e["format"])
    part = dest.with_name(dest.name + ".part")
    m = e.get("member")
    err: Exception | None = None
    for k in range(tries):
        try:
            if m:
                if m["method"] not in (0, 8):
                    raise ValueError(f"ZIP compression method {m['method']} is not supported")
                if "data_start" not in m:
                    m["data_start"] = _zip_data_start(s, e["item"], e["zip"], m["offset"])
                url = download_url(e["item"], e["zip"])
                if m["csize"]:
                    _range_to(s, url, part, m["data_start"], m["data_start"] + m["csize"] - 1, timeout)
                raw = part.read_bytes() if part.exists() else b""
                if len(raw) != m["csize"]:
                    raise ValueError(f"got {len(raw)} of {m['csize']} bytes")
                data = zlib.decompressobj(-15).decompress(raw) if m["method"] == 8 else raw
                if zlib.crc32(data) != m["crc"] or len(data) != m["size"]:
                    part.unlink(missing_ok=True)
                    raise ValueError("CRC mismatch: downloaded again from the start")
                dest.write_bytes(data)
            else:
                if e["bytes"]:
                    _range_to(s, e["download_url"], part, 0, e["bytes"] - 1, timeout)
                else:                                     # size unknown: one plain GET
                    part.write_bytes(get(s, e["download_url"], timeout=timeout).content)
                if e["bytes"] and part.stat().st_size != e["bytes"]:
                    raise ValueError(f"got {part.stat().st_size} of {e['bytes']} bytes")
                part.rename(dest)
            part.unlink(missing_ok=True)
            return dest
        except (requests.RequestException, ValueError, OSError) as x:
            err = x
            if k + 1 < tries:
                time.sleep(2 ** (k + 1))
    raise err  # type: ignore[misc]


def head_bytes(s: requests.Session, e: dict, n: int = 262144) -> bytes:
    """About the first `n` bytes of an entry's audio (a ZIP member's are inflated here)."""
    m = e.get("member")
    if m:
        start = m.get("data_start") or _zip_data_start(s, e["item"], e["zip"], m["offset"])
        m["data_start"] = start
        raw = get(s, download_url(e["item"], e["zip"]),
                  headers={"Range": f"bytes={start}-{start + min(n, max(1, m['csize'])) - 1}"}).content
        return zlib.decompressobj(-15).decompress(raw) if m["method"] == 8 else raw
    return get(s, e["download_url"], headers={"Range": f"bytes=0-{n - 1}"}).content


def probe_kbps(data: bytes, fmt: str, timeout: float = 30) -> float | None:
    """The bitrate (kbps) of an audio file's first bytes, by ffprobe on a temp file; None without ffprobe."""
    exe = shutil.which("ffprobe")
    if not exe or not data:
        return None
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / f"head.{fmt}"
        f.write_bytes(data)
        try:
            r = subprocess.run([exe, "-v", "error", "-show_entries", "stream=bit_rate:format=bit_rate", "-of", "json",
                                str(f)], capture_output=True, text=True, timeout=timeout)
            d_ = json.loads(r.stdout or "{}")
        except (subprocess.TimeoutExpired, ValueError, OSError):
            return None
    for v in [x.get("bit_rate") for x in d_.get("streams", [])] + [d_.get("format", {}).get("bit_rate")]:
        try:
            if v not in (None, "N/A") and float(v) > 0:
                return round(float(v) / 1000, 1)
        except ValueError:
            continue
    return None


# ---- the whole listing -------------------------------------------------------------------------------------------
def _group_of(c: dict, multi: bool, titles: dict) -> str:
    if c["zip"]:
        return group_name(c["zip"])
    if c["folder"]:
        return group_name(c["folder"])
    return (titles.get(c["item"]) or c["item"]) if multi else ""


def _search_docs(s: requests.Session, query: str) -> list[dict]:
    """[{identifier, title, mediatype}] for an advancedsearch query, paged, sorted by identifier."""
    out, page, rows = [], 1, 500
    while len(out) < MAX_SEARCH_ITEMS:
        res = get(s, f"{ARCHIVE}/advancedsearch.php", params={
            "q": query, "fl[]": ["identifier", "title", "mediatype"], "rows": rows, "page": page,
            "sort[]": "identifier asc", "output": "json"}).json()["response"]
        docs = res.get("docs", [])
        out += docs
        if not docs or len(out) >= int(res.get("numFound", 0)):
            break
        page += 1
    return out[:MAX_SEARCH_ITEMS]


def entry_of(c: dict) -> dict:
    """A chosen candidate -> the entry the farm and the platform use (see the module doc)."""
    e = {"id": "ia_" + hashlib.sha1(f"{c['item']}/{c['path']}".encode()).hexdigest()[:12],
         "item": c["item"], "path": c["path"], "title": c["title"], "group": c["group"],
         "duration": c["duration"], "duration_est": c["duration"] is None, "bytes": c["bytes"], "format": c["format"],
         "download_url": download_url(c["item"], c["path"]),
         "url": (download_url(c["item"], c["path"]) if c["zip"]
                 else f"{ARCHIVE}/details/{up.quote(c['item'])}/{up.quote(c['path'], safe='/')}")}
    if c["zip"]:
        m = c["member"]
        e["zip"] = c["zip"]
        e["member"] = {k: m[k] for k in ("offset", "csize", "size", "method", "crc")}
    return e


def list_archive(url: str, include_video: bool = False, sample_bitrate: bool = True,
                 s: requests.Session | None = None, progress=None) -> dict:
    """Everything an archive.org URL holds, as entries the farm can download (see the module doc)."""
    s = s or session()
    say = progress or (lambda msg: None)
    p = parse(url)
    errors: list[str] = []
    meta: dict = {}
    if p["kind"] == "search":
        src = {"id": p["query"], "title": p["query"], "kind": "search"}
        docs = _search_docs(s, p["query"])
    else:
        meta = get(s, f"{ARCHIVE}/metadata/{up.quote(p['id'])}").json()
        if not meta or "metadata" not in meta:
            raise ValueError(f"archive.org has no item {p['id']!r}")
        md = meta["metadata"]
        src = {"id": p["id"], "title": md.get("title") or p["id"],
               "kind": "collection" if md.get("mediatype") == "collection" else "item"}
        docs = _search_docs(s, f"collection:({p['id']})") if src["kind"] == "collection" else []
    if src["kind"] == "item":
        metas = [meta]
    else:
        docs = [d for d in docs if d.get("mediatype") != "collection" and d.get("identifier") != src["id"]]
        say(f"{len(docs)} items: reading their file lists")

        def one(d):
            try:
                return get(s, f"{ARCHIVE}/metadata/{up.quote(d['identifier'])}").json()
            except Exception as e:  # noqa: BLE001
                errors.append(f"{d['identifier']}: {type(e).__name__}: {str(e)[:150]}")
                return {}
        with ThreadPoolExecutor(PARALLEL) as ex:
            metas = [m for m in ex.map(one, docs) if m.get("files")]
    titles = {m["metadata"].get("identifier"): m["metadata"].get("title") for m in metas if m.get("metadata")}
    cands: list[dict] = []
    skipped = {"not_media": 0}
    for m in metas:
        c, sk = item_candidates(s, m, p.get("path", ""), errors)
        cands += c
        skipped["not_media"] += sk["not_media"]
    say(f"{len(cands)} audio/video files in {len(metas)} item(s)")
    keep, sk = choose(cands, include_video)
    skipped.update(sk)
    multi = len(metas) > 1
    for c in keep:
        c["group"] = _group_of(c, multi, titles)
    entries = [entry_of(c) for c in keep]
    # durations without metadata: bytes x 8 / bitrate (ffprobe on one file per group, else metadata, else 64 kbps)
    sample = {}
    for e, c in zip(entries, keep):
        if e["duration"] is None and e["group"] not in sample:
            sample[e["group"]] = e
    rates: dict[str, float | None] = {}
    if sample_bitrate and sample and shutil.which("ffprobe"):
        say(f"sampling the bitrate of {len(sample)} group(s) with ffprobe")

        def rate(e):
            try:
                return probe_kbps(head_bytes(s, e), e["format"])
            except Exception:  # noqa: BLE001
                return None
        with ThreadPoolExecutor(PARALLEL) as ex:
            rates = dict(zip(sample, ex.map(rate, sample.values())))
    for e, c in zip(entries, keep):
        if e["duration"] is None and e["bytes"]:
            e["duration"] = round(e["bytes"] * 8 / (1000 * (rates.get(e["group"]) or c["kbps"] or DEFAULT_KBPS)), 1)
    entries.sort(key=lambda e: (e["item"], e["path"]))
    groups: dict[str, dict] = {}
    formats: dict[str, int] = {}
    for e in entries:
        g = groups.setdefault(e["group"], {"name": e["group"], "count": 0, "bytes": 0})
        g["count"] += 1
        g["bytes"] += e["bytes"]
        formats[e["format"]] = formats.get(e["format"], 0) + 1
    return {**src, "items": len(metas), "entries": entries, "groups": list(groups.values()), "formats": formats,
            "skipped": skipped, "errors": errors, "kbps": {g: r for g, r in rates.items() if r}}


def keep_groups(entries: list[dict], groups) -> list[dict]:
    """Only the entries of these groups (ZIP / folder names as list_archive gives them); empty = all."""
    want = {str(g).strip() for g in (groups or []) if str(g).strip()}
    return [e for e in entries if not want or e.get("group") in want]


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="List what an archive.org item / collection / search holds.")
    ap.add_argument("url")
    ap.add_argument("--include-video", action="store_true")
    ap.add_argument("--no-probe", action="store_true", help="no ffprobe bitrate sampling")
    ap.add_argument("--out", default="", help="write the whole listing (JSON) here")
    a = ap.parse_args()
    res = list_archive(a.url, a.include_video, not a.no_probe, progress=lambda m: print(m, file=sys.stderr))
    if a.out:
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    hours = sum(e["duration"] or 0 for e in res["entries"]) / 3600
    print(json.dumps({k: res[k] for k in ("id", "title", "kind", "items", "formats", "skipped", "errors")}
                     | {"entries": len(res["entries"]), "groups": len(res["groups"]), "hours": round(hours, 1),
                        "gb": round(sum(e["bytes"] for e in res["entries"]) / 1e9, 2)}, ensure_ascii=False, indent=1))
