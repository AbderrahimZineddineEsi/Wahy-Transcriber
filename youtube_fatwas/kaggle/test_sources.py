"""Tests for sources.py (archive.org listing, downloads, title keys) and the archive.org path through fatwa_farm.py,
dataset_hub.py, slice_lectures.py and Daleel's builder / card label. No network: archive.org's answers are small
recorded fixtures (fixtures/archive/: trimmed metadata of fawzan-durus-cut, Silsilat_Al-Huda_Wan-Noor, the collection
fav-user_24688 and two of its items, its advancedsearch page, and the real central directories of the
"أحكام الرضاع" audio and video ZIPs), served by a fake requests session.

    python -m pytest youtube_fatwas/kaggle/test_sources.py
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse as up
import zipfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fatwa_farm as FF  # noqa: E402  (sets sources' title cleaner)
import slice_lectures as SL  # noqa: E402
import sources as S  # noqa: E402

FX = HERE / "fixtures" / "archive"
DALEEL_REPO = Path("/home/zeno/Documents/work/FULL_PROJECTS/binbaz-rag")
DURUS = "fawzan-durus-cut"
RADA_A, RADA_V = "أحكام الرضاع - صوتي.zip", "أحكام الرضاع - مرئي.zip"


# ---- a fake archive.org -------------------------------------------------------------------------------------------
class Resp:
    def __init__(self, status: int, content: bytes = b"", headers: dict | None = None, url: str = ""):
        self.status_code, self.content, self.headers, self.url = status, content, headers or {}, url

    def json(self):
        return json.loads(self.content)

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def iter_content(self, n):
        for i in range(0, len(self.content), n):
            yield self.content[i:i + n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeArchive:
    """A requests.Session stand-in: metadata and advancedsearch from fixtures, files (whole bytes or a recorded ZIP
    tail) with HTTP Range."""

    def __init__(self):
        self.headers: dict = {}
        self.calls: list[str] = []
        self.files: dict[str, bytes] = {}          # path under /download/ -> bytes
        self.tails: dict[str, tuple[bytes, int]] = {}   # path -> (last bytes, total size)
        self.fail_once: set[str] = set()
        self.cut_once: dict[str, int] = {}         # path -> bytes sent before the connection "drops"
        sizes = json.loads((FX / "zip_sizes.json").read_text())
        for z, f in ((RADA_A, "zip_tail_audio.bin"), (RADA_V, "zip_tail_video.bin")):
            self.tails[f"{DURUS}/{z}"] = ((FX / f).read_bytes(), sizes[z])

    def get(self, url, headers=None, params=None, stream=False, timeout=None, **kw):
        self.calls.append(url)
        u = up.urlsplit(url)
        path = up.unquote(u.path)
        if path.startswith("/metadata/"):
            f = FX / f"metadata_{path.split('/', 2)[2]}.json"
            return Resp(200, f.read_bytes() if f.exists() else b"{}", url=url)
        if path == "/advancedsearch.php":
            q = (params or {}).get("q", "")
            m = re.fullmatch(r"collection:\((.+)\)", q)
            f = FX / f"search_{m.group(1) if m else 'none'}.json"
            return Resp(200, f.read_bytes() if f.exists() else json.dumps({"response": {"numFound": 0, "docs": []}}).encode())
        key = path[len("/download/"):]
        if key in self.fail_once:
            self.fail_once.discard(key)
            return Resp(503, b"<div>busy</div>", url=url)
        rng = (headers or {}).get("Range", "")
        if key in self.tails:
            tail, total = self.tails[key]
            if rng.startswith("bytes=-"):
                n = min(int(rng[7:]), len(tail))
                return Resp(206, tail[-n:], {"Content-Range": f"bytes {total - n}-{total - 1}/{total}"}, url)
            a, b = (int(x) for x in rng[6:].split("-"))
            base = total - len(tail)
            return Resp(206, tail[a - base:b - base + 1], {"Content-Range": f"bytes {a}-{b}/{total}"}, url)
        data = self.files.get(key)
        if data is None:
            return Resp(404, b"not found", url=url)
        if rng:
            if rng.startswith("bytes=-"):
                a, b = len(data) - int(rng[7:]), len(data) - 1
            else:
                lo, hi = rng[6:].split("-")
                a, b = int(lo), int(hi) if hi else len(data) - 1
            a = max(0, a)
            body = data[a:b + 1]
            if key in self.cut_once:                 # a broken connection: only part of the bytes arrive
                body = body[:self.cut_once.pop(key)]
            return Resp(206, body, {"Content-Range": f"bytes {a}-{min(b, len(data) - 1)}/{len(data)}"}, url)
        return Resp(200, data, url=url)


def synthetic_zip(members: dict[str, bytes], zip64: bool = False, folder: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        if folder:
            z.writestr(folder + "/", b"")
        for name, data in members.items():
            with z.open(zipfile.ZipInfo(name), "w", force_zip64=zip64) as f:
                f.write(data)
    return buf.getvalue()


# ---- URLs and titles ----------------------------------------------------------------------------------------------
def test_kind_and_parse():
    assert S.kind("https://archive.org/details/x") == "archive" and S.kind("http://ia800804.us.archive.org/a") == "archive"
    assert S.kind("https://www.youtube.com/playlist?list=PL1") == "youtube" and S.kind("") == "youtube"
    assert S.parse("https://archive.org/details/fawzan-durus-cut") == {"kind": "item", "id": DURUS, "path": ""}
    p = S.parse("https://archive.org/download/fawzan-durus-cut/%D8%A3%D8%AD%D9%83%D8%A7%D9%85%20%D8%A7%D9%84%D8%B1%D8%B6%D8%A7%D8%B9%20-%20%D8%B5%D9%88%D8%AA%D9%8A.zip")
    assert p == {"kind": "item", "id": DURUS, "path": RADA_A}
    assert S.parse("https://archive.org/search?query=creator%3A%28x%29&and[]=mediatype%3A%22audio%22") == \
        {"kind": "search", "query": '(creator:(x)) AND mediatype:"audio"'}
    assert S.parse("https://archive.org/advancedsearch.php?q=uploader%3Ay&rows=50")["query"] == "(uploader:y)"
    for bad in ("https://archive.org/", "https://archive.org/search?query="):
        try:
            S.parse(bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_titles_groups_keys():
    assert S.file_title("أحكام الرضاع - صوتي/01. [80 84] هل يجوز رضاعة الكبير؟  الشيخ صالح الفوزان.mp3") == \
        "[80 84] هل يجوز رضاعة الكبير؟ الشيخ صالح الفوزان"
    assert S.file_title("dir/001 - Some_Lecture_Name.MP3") == "Some Lecture Name" and S.file_title("H0001.mp3") == "H0001"
    assert S.file_title("1438 هـ درس.mp3") == "1438 هـ درس"                 # a year is not a track number
    assert S.group_name(RADA_A) == S.group_name(RADA_V) == "أحكام الرضاع"
    assert S.group_name("lessons_audio") == "lessons" and S.group_name("الطهارة ( التيمم ) (مرئي).zip") == "الطهارة ( التيمم )"
    yt = "[456 /641] امرأة كبيرة في السن أرضعت أبناء أبنائها ولكن لم يخرج من ثدييها حليب!؟ - الشيخ صالح الفوزان"
    ia = "[456 641] امرأة كبيرة في السن أرضعت أبناء أبنائها ولكن لم يخرج من ثدييها حليب!؟ الشيخ صالح الفوز"
    assert S.title_key(yt) == S.title_key(ia) and S.title_key(yt).startswith("امراهكبيره")
    assert S.title_key("هَلْ يَجُوزُ ـ الإِحْرَامُ؟") == S.title_key("هل يجوز الاحرام") == "هليجوزالاحرام"
    assert S.title_key("ما حكم الصلاة (١٢)") == S.title_key("ما حكم الصلاة") and S.title_key("") == ""
    assert S.title_key("حكم صلاة الجماعة الدرس 12") != S.title_key("حكم صلاة الجماعة الدرس 13")   # digits outside brackets stay
    # fatwa_farm.clean_title: archive.org's "[80 84]" and a credit cut short
    assert FF.clean_title("[80 84] هل يجوز رضاعة الكبير؟ الشيخ صالح الفوزان") == "هل يجوز رضاعة الكبير؟"
    assert FF.clean_title("[1158 -3022] سؤال طويل - صالح الفوز") == "سؤال طويل"


def test_keyset_prefix_for_cut_names():
    full = S.title_key("[938 -939] هل يجوز للرجل المعتكف في رمضان أن يكلم زوجته بالجوال، وقد تصدر منه بعض كلمات الغزل لها؟")
    cut = S.title_key("[938 939] هل يجوز للرجل المعتكف في رمضان أن يكلم زوجته بالجوال، وقد تصدر منه بعض كلمات الغزل له")
    ks = S.KeySet([cut])
    assert full != cut and full in ks and len(ks) == 1
    assert S.KeySet([full]).__contains__(cut)
    short = S.KeySet([S.title_key("أقرب الناس إلى الله يوم القيامة")])     # a short complete title: exact only
    assert S.title_key("أقرب الناس إلى الله يوم القيامة أقربهم إلى الإمام يوم الجمعة") not in short
    tiny = S.KeySet(["سؤال"])
    assert "سؤال" not in tiny and "" not in tiny                          # too short to trust


# ---- listing ------------------------------------------------------------------------------------------------------
def test_zip_central_directory_real_fixture():
    fa = FakeArchive()
    mem = S.zip_members(fa, DURUS, RADA_A)
    assert len(mem) == 15 and all(m["name"].endswith(".mp3") and m["method"] == 8 for m in mem)
    assert len(fa.calls) == 1                                               # the directory sits in the tail read
    names = [m["name"] for m in mem]
    # a double space the HTML zip view collapses; a name stored without the UTF-8 flag (Info-ZIP unicode field)
    assert any("الكبير؟  الشيخ" in n for n in names)
    assert any(n.startswith("أحكام الرضاع - صوتي/05. [141 -954] شاب وشابة") for n in names)
    one = next(m for m in mem if "/01. " in m["name"])
    assert one["size"] == 2008021 and one["csize"] > 0 and one["offset"] >= 0


def test_list_item_with_twin_zips():
    fa = FakeArchive()
    res = S.list_archive("https://archive.org/details/fawzan-durus-cut", sample_bitrate=False, s=fa)
    assert res["kind"] == "item" and res["items"] == 1 and res["formats"] == {"mp3": 15} and not res["errors"]
    assert res["skipped"]["video_twin"] == 15 and res["skipped"]["video_only"] == 0
    assert res["skipped"]["not_media"] == 3              # the pdf, the jp2 ZIP (derivative), the meta xml
    assert res["groups"] == [{"name": "أحكام الرضاع", "count": 15, "bytes": sum(e["bytes"] for e in res["entries"])}]
    e = next(x for x in res["entries"] if "/01. " in x["path"])
    assert e["id"] == "ia_" + __import__("hashlib").sha1(f"{DURUS}/{e['path']}".encode()).hexdigest()[:12]
    assert e["duration_est"] is True and e["duration"] == round(2008021 * 8 / 64000, 1)   # no ffprobe: 64 kbps
    assert e["url"] == e["download_url"] == "https://archive.org/download/fawzan-durus-cut/" + up.quote(e["path"], safe="/")
    assert e["zip"] == RADA_A and e["member"]["size"] == e["bytes"] == 2008021
    assert [x["path"] for x in res["entries"]] == sorted(x["path"] for x in res["entries"])
    # include_video changes nothing here: every video has its audio twin
    again = S.list_archive("https://archive.org/details/fawzan-durus-cut", include_video=True, sample_bitrate=False, s=fa)
    assert [x["id"] for x in again["entries"]] == [x["id"] for x in res["entries"]]
    # a path in the URL keeps only that ZIP
    only = S.list_archive(f"https://archive.org/download/{DURUS}/{up.quote(RADA_V)}", sample_bitrate=False, s=fa)
    assert only["skipped"]["video_only"] == 15 and not only["entries"]
    vid = S.list_archive(f"https://archive.org/download/{DURUS}/{up.quote(RADA_V)}", include_video=True,
                         sample_bitrate=False, s=fa)
    assert vid["formats"] == {"mp4": 15} and vid["groups"][0]["name"] == "أحكام الرضاع"


def test_list_item_loose_files_and_derivatives():
    fa = FakeArchive()
    res = S.list_archive("https://archive.org/details/Silsilat_Al-Huda_Wan-Noor", s=fa)
    assert [e["path"] for e in res["entries"]] == ["H0001.mp3", "H0002.mp3"]   # the .ogg derivatives skipped
    assert res["skipped"]["derivative"] == 2 and res["skipped"]["not_media"] == 4
    e = res["entries"][0]
    assert e["duration"] == 5232.46 and e["duration_est"] is False and e["group"] == "" and "member" not in e
    assert e["url"] == "https://archive.org/details/Silsilat_Al-Huda_Wan-Noor/H0001.mp3"
    assert not [c for c in fa.calls if "/download/" in c]                    # lengths known: no ffprobe sampling


def test_rank_lossless_original_loses_to_its_mp3():
    meta = {"metadata": {"identifier": "x"}, "files": [
        {"name": "a.flac", "source": "original", "size": "900", "length": "10"},
        {"name": "a.mp3", "source": "derivative", "size": "100", "length": "10", "original": "a.flac"},
        {"name": "a.ogg", "source": "derivative", "size": "90", "length": "10", "original": "a.flac"},
        {"name": "b.mp3", "source": "original", "size": "100", "length": "10"},
        {"name": "b.ogg", "source": "derivative", "size": "90", "length": "10", "original": "b.mp3"},
        {"name": "c.mp4", "source": "original", "size": "500", "length": "10"},
        {"name": "c.mp3", "source": "derivative", "size": "50", "length": "10", "original": "c.mp4"}]}
    cands, _ = S.item_candidates(None, meta)
    keep, sk = S.choose(cands)
    assert [c["path"] for c in keep] == ["a.mp3", "b.mp3", "c.mp3"]
    assert sk == {"video_twin": 1, "video_only": 0, "derivative": 3, "duplicate": 0}


def test_list_collection():
    fa = FakeArchive()
    res = S.list_archive("https://archive.org/details/fav-user_24688", s=fa)
    assert res["kind"] == "collection" and res["items"] == 3 and len(res["entries"]) == 2
    assert {e["group"] for e in res["entries"]} == {
        json.loads((FX / f"metadata_{i}.json").read_text())["metadata"]["title"]
        for i in ("1_20200404_20200404_2008", "20200402_20200402_1801")}          # several items: the item title
    assert all(not e["duration_est"] for e in res["entries"])


# ---- downloads ----------------------------------------------------------------------------------------------------
def entry_for(fa: FakeArchive, item: str, zip_name: str, member: str) -> dict:
    mem = {m["name"]: m for m in S.zip_members(fa, item, zip_name)}[member]
    c = {"item": item, "path": f"{zip_name}/{member}", "title": S.file_title(member), "group": S.group_name(zip_name),
         "duration": None, "bytes": mem["size"], "format": "mp3", "zip": zip_name, "member": mem}
    return S.entry_of(c)


def test_download_zip_member_resume_and_crc():
    fa = FakeArchive()
    audio = bytes(range(256)) * 400 + b"tail"
    for zip64 in (False, True):
        z = synthetic_zip({"d/one.mp3": audio, "d/two  spaces.mp3": b"x" * 5000}, zip64=zip64, folder="d")
        fa.files[f"it/a{zip64}.zip"] = z
        e = entry_for(fa, "it", f"a{zip64}.zip", "d/two  spaces.mp3")
        assert e["member"]["size"] == 5000
        e = entry_for(fa, "it", f"a{zip64}.zip", "d/one.mp3")
        with tempfile.TemporaryDirectory() as d:
            fa.cut_once[f"it/a{zip64}.zip"] = 1000            # first data request breaks after 1,000 bytes
            fa.fail_once.add(f"it/a{zip64}.zip")
            S.time.sleep, sleep = (lambda s: None), S.time.sleep
            try:
                out = S.download(e, Path(d) / e["id"], fa)
            finally:
                S.time.sleep = sleep
            assert out.name == e["id"] + ".mp3" and out.read_bytes() == audio
            assert not list(Path(d).glob("*.part"))
            ranges = [c for c in fa.calls if c.endswith(f"a{zip64}.zip")]
            assert len(ranges) >= 3


def test_download_bad_crc_and_loose_file():
    fa = FakeArchive()
    z = bytearray(synthetic_zip({"x.mp3": b"abc" * 3000}))
    fa.files["it/z.zip"] = bytes(z)
    e = entry_for(fa, "it", "z.zip", "x.mp3")
    e["member"]["crc"] ^= 1                                    # the directory says another CRC
    sleep, S.time.sleep = S.time.sleep, (lambda s: None)
    try:
        with tempfile.TemporaryDirectory() as d:
            try:
                S.download(e, Path(d) / "x", fa, tries=2)
                raise AssertionError("bad CRC accepted")
            except ValueError as err:
                assert "CRC" in str(err)
        fa.files["it/loose.mp3"] = b"ID3" + b"\0" * 9000
        e = {"item": "it", "path": "loose.mp3", "format": "mp3", "bytes": 9003,
             "download_url": S.download_url("it", "loose.mp3")}
        fa.cut_once["it/loose.mp3"] = 100
        with tempfile.TemporaryDirectory() as d:
            assert S.download(e, Path(d) / "ia_1", fa).read_bytes() == fa.files["it/loose.mp3"]
    finally:
        S.time.sleep = sleep


def test_probe_kbps_on_a_real_mp3_head():
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        return
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "t.mp3"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=6", "-b:a", "128k", str(f)], check=True)
        data = f.read_bytes()
        assert abs(S.probe_kbps(data[:65536], "mp3") - 128) < 2
        fa = FakeArchive()
        fa.files["it/l.zip"] = synthetic_zip({"g/a.mp3": data})
        e = entry_for(fa, "it", "l.zip", "g/a.mp3")
        assert S.head_bytes(fa, e, 4096) == data[:len(S.head_bytes(fa, e, 4096))]


# ---- the farm, dataset_hub, slicing, Daleel -----------------------------------------------------------------------
def farm_args(w: Path, **k) -> argparse.Namespace:
    base = dict(work=str(w), playlist="https://archive.org/details/fawzan-durus-cut", source="", start=0, end=0,
                skip_ids="", skip_keys="", only_ids="", title_strip="", limit=0, max_minutes=20, groups="",
                include_video=False, live_repo="", live_run="", live_every=300, max_backlog=150, budget_h=11,
                archive_workers=6, download_workers=6)
    return argparse.Namespace(**{**base, **k})


def test_farm_archive_listing_skips_and_download():
    fa = FakeArchive()
    res = S.list_archive("https://archive.org/details/fawzan-durus-cut", sample_bitrate=False, s=fa)
    with tempfile.TemporaryDirectory() as d:
        w = Path(d)
        (w / "playlist.json").write_text(json.dumps({"source": "archive", "url": "u", **res}, ensure_ascii=False))
        e0, e1, e2 = res["entries"][:3]
        # done already: e0 by id, e1 by title from YouTube (full title, the archive name may be cut), e2 in this dir
        (w / "skip_ids.txt").write_text(e0["id"] + "\n")
        yt_title = "[1 /84] " + FF.clean_title(e1["title"]) + " - الشيخ صالح الفوزان"
        (w / "skip_keys.txt").write_text(S.title_key(FF.clean_title(yt_title)) + "\n")
        (w / "fatwas.jsonl").write_text(json.dumps({"video_id": "ia_x", "title": FF.clean_title(e2["title"])},
                                                   ensure_ascii=False) + "\n")
        farm = FF.Farm(farm_args(w, skip_ids=str(w / "skip_ids.txt"), skip_keys=str(w / "skip_keys.txt")))
        assert farm.source == "archive"
        vids = farm.videos()
        assert {v["id"] for v in vids} == {e["id"] for e in res["entries"]} - {e0["id"], e1["id"], e2["id"]}
        v = vids[0]
        assert v["source"] == "archive" and v["group"] == "أحكام الرضاع" and v["member"] and v["zip"] == RADA_A
        assert "[" not in v["title"] and v["raw_title"].startswith("[")
        log = (w / "progress.log").read_text()
        assert "2 by title" in log and "skipped 15 video twin" in log      # e1 (YouTube) and e2 (this dir)
        farm.a.groups = json.dumps(["غير موجود"])
        assert farm.videos() == []
        farm.a.groups = "أحكام الرضاع|other"
        assert len(farm.videos()) == len(vids)
        # one download through the farm's own downloader (a synthetic ZIP stands in for archive.org)
        audio = b"ID3" + bytes(range(256)) * 50
        fa.files["it/s.zip"] = synthetic_zip({"s/q.mp3": audio})
        e = entry_for(fa, "it", "s.zip", "s/q.mp3")
        job = {**e, "title": "q", "raw_title": "q", "source": "archive"}
        old = S.session
        S.session = lambda: fa
        try:
            farm.downloader([job], 0)
        finally:
            S.session = old
        assert (w / "audio" / f"{e['id']}.mp3").read_bytes() == audio
        meta = json.loads((w / "meta" / f"{e['id']}.json").read_text())
        assert meta["group"] == "s" and meta["url"] == e["url"] and meta["item"] == "it"
        farm.summary(1)
        assert (w / "done_ids.txt").read_text().split() == ["ia_x"]
        assert (w / "done_keys.txt").read_text(encoding="utf-8").split() == [S.title_key(FF.clean_title(e2["title"]))]


def test_farm_title_skip_only_for_unique_titles():
    with tempfile.TemporaryDirectory() as d:
        w = Path(d)
        q = "هل يجوز للمرأة أن تكشف أمام زوج ابنتها من الرضاعة"
        (w / "playlist.json").write_text(json.dumps({"source": "youtube", "id": "PL", "entries": [
            {"id": "a1", "title": "[1] شرح كتاب التوحيد", "duration": 60},
            {"id": "a2", "title": "[2] شرح كتاب التوحيد", "duration": 60},
            {"id": "b1", "title": f"[858 -1024] {q}؟ - الشيخ صالح الفوزان", "duration": 60}]}, ensure_ascii=False))
        (w / "fatwas.jsonl").write_text("")
        (w / "keys.txt").write_text(S.title_key("شرح كتاب التوحيد") + "\n" + S.title_key(q) + "\n", encoding="utf-8")
        farm = FF.Farm(farm_args(w, playlist="https://www.youtube.com/playlist?list=PL", skip_keys=str(w / "keys.txt")))
        assert farm.source == "youtube"
        assert [v["id"] for v in farm.videos()] == ["a1", "a2"]          # a shared title proves nothing: by id only
        farm.a.only_ids = "b1"
        assert [v["id"] for v in farm.videos()] == ["b1"]                # --only-ids ignores the skip lists


def test_dataset_hub_keys_from_old_runs():
    import test_notebook_main as T
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        H, ns = T.fake_hub(d)
        rows = [{"video_id": "v1", "title": "هل يجوز رضاعة الكبير؟"}, {"video_id": "v2", "title": "سؤال"}]
        T.FakeApi.files = {
            "dataset.json": json.dumps({"name": "fz", "scholar": "Fz", "format": 1, "runs": []}).encode(),
            "runs/R0/done_ids.txt": b"v1\nv2\n",                               # an old run: keys from its titles
            "runs/R0/tadqeeq/fatwas.jsonl": "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode(),
            "runs/R1/done_ids.txt": b"ia_1\n", "runs/R1/done_keys.txt": "مفتاحمحفوظ\n".encode()}
        H.prepare(ns(dataset="fz", skip_out=str(d / "skip.txt"), skip_keys_out=str(d / "keys.txt"),
                     json_out=str(d / "ds.json")))
        keys = (d / "keys.txt").read_text(encoding="utf-8").split()
        assert sorted(keys) == sorted([S.title_key(r["title"]) for r in rows] + ["مفتاحمحفوظ"])
        assert json.loads((d / "ds.json").read_text())["done_keys"] == 3 and not T.FakeApi.commits   # read only
        farm, dal = d / "farm", d / "dal"
        farm.mkdir(), dal.mkdir()
        (farm / "done_ids.txt").write_text("ia_2\n")
        (farm / "done_keys.txt").write_text("كلمة\n", encoding="utf-8")
        (farm / "playlist.json").write_text(json.dumps({"source": "archive", "id": DURUS, "title": "t", "entries": []}))
        H.publish(ns(dataset="fz", run_id="R2", farm=str(farm), daleel=str(dal), playlist="https://archive.org/details/x"))
        assert T.FakeApi.files["runs/R2/done_keys.txt"] == "كلمة\n".encode()
        run = json.loads(T.FakeApi.files["dataset.json"])["runs"][-1]
        assert run["source"] == "archive" and run["playlist_id"] == DURUS
        assert run["groups"] == [] and run["include_video"] is False
        (farm / "summary.json").write_text(json.dumps({"settings": {"groups": '["أحكام الرضاع"]', "include_video": True}}))
        H.publish(ns(dataset="fz", run_id="R3", farm=str(farm), daleel=str(dal), playlist="https://archive.org/details/x"))
        run = json.loads(T.FakeApi.files["dataset.json"])["runs"][-1]
        assert run["groups"] == ["أحكام الرضاع"] and run["include_video"] is True       # the platform's "continue"
        assert H.groups_of("a|b") == ["a", "b"] and H.groups_of(["x", ""]) == ["x"] and H.groups_of("") == []


def test_slices_of_archive_rows_use_media_fragments():
    words = [{"w": f"w{i}", "s": i * 1.0, "e": i * 1.0 + 0.5} for i in range(900)]
    url = "https://archive.org/details/Silsilat_Al-Huda_Wan-Noor/H0001.mp3"
    row = {"video_id": "ia_abc", "url": url, "title": "H0001", "words": words, "findings": [], "audio_s": 900,
           "source": "archive", "item": "Silsilat_Al-Huda_Wan-Noor", "path": "H0001.mp3", "group": "الهدى والنور"}
    parts = SL.slice_video(row, 3, 20)
    assert len(parts) > 1 and parts[0]["url"] == url + "#t=0"
    assert all(re.fullmatch(re.escape(url) + r"#t=\d+", p["url"]) for p in parts)
    assert parts[1]["url"] == f"{url}#t={int(parts[1]['start_s'])}" and parts[1]["group"] == "الهدى والنور"
    yt = SL.slice_video({**row, "video_id": "abc", "url": "https://www.youtube.com/watch?v=abc"}, 3, 20)
    assert yt[1]["url"] == f"https://www.youtube.com/watch?v=abc&t={int(yt[1]['start_s'])}s"


def _daleel_function(path: Path, name: str):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    ns: dict = {"re": re}
    exec(compile(ast.Module([fn], []), str(path), "exec"), ns)
    return ns[name]


def test_daleel_categories_and_archive_label():
    if not DALEEL_REPO.exists():
        return
    cats = _daleel_function(DALEEL_REPO / "scripts/build_extra_dataset.py", "categories")
    assert cats({"group": "أحكام الصيام"}) == "['أحكام الصيام']" and cats({}) == "[]" and cats({"group": ""}) == "[]"
    assert ast.literal_eval(cats({"group": "it's"})) == ["it's"]
    label = _daleel_function(DALEEL_REPO / "app.py", "link_label_key")
    assert label("https://archive.org/download/x/a.zip/b.mp3#t=30") == "archive_link"
    assert label("https://www.youtube.com/watch?v=a&t=3s") == "youtube_link" and label("https://binbaz.org.sa/x") == "original_link"
    app = (DALEEL_REPO / "app.py").read_text(encoding="utf-8")
    assert '"archive_link": "استمع على archive.org ↗"' in app and '"archive_link": "Listen on archive.org ↗"' in app


if __name__ == "__main__":
    failed = 0
    for k, fn in list(globals().items()):
        if k.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", k)
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                failed += 1
                print("FAIL", k, repr(e)[:300])
    sys.exit(1 if failed else 0)
