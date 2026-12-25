import json
import threading
import urllib.error
import urllib.request
from datetime import date

import pytest
from PIL import Image

from photo_renamer.file_index import FileIndex
from photo_renamer.search import load_items, parse_query, search
from photo_renamer.search_app import Library, Server, run_search

ALIASES = {"아빠": "민형", "첫째": "수하"}


@pytest.fixture
def data(tmp_path):
    """작은 가족 사진 모음"""
    media = tmp_path / "미디어"
    idx = FileIndex(tmp_path / "파일정보.sqlite3")

    def add(rel, taken="", place="", people="", situation="", **kw):
        p = media / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix == ".jpg":
            Image.new("RGB", (80, 60), "teal").save(p)
        else:
            p.write_bytes(bytes(range(200)))
        idx.upsert(p, taken=taken, place=place, people=people, situation=situation, **kw)
        return p

    add("2007/2007-06-09_안면도/a.jpg", "2007-06-09 10:00:00", "안면도", "민형,수하")
    add("2008/2008-05-03_이화 어린이집/b.jpg", "2008-05-03 14:30:00", "이화 어린이집", "수하", "연주회")
    add("2008/2008-05-03_이화 어린이집/c.mp4", "2008-05-03 14:40:00", "이화 어린이집", "", "연주회",
        size="200", sha256="vid")
    add("2008/2008-12-25_경림 집/d.jpg", "2008-12-25 19:00:00", "경림 집", "경미", "파티")
    add("2008/2008_이화 어린이집(스캔)/2008_이화 어린이집_001.jpg", "", "이화 어린이집", "수하")
    add("2009/2009-01-17/e.jpg", "2009-01-17 09:00:00", "", "민형,경림", "등산")
    idx.close()
    return tmp_path


def find(data, text, people=("민형", "경미", "수하", "예하", "경림")):
    items, _ = load_items(data / "파일정보.sqlite3", data / "동영상인물.sqlite3")
    return [i.path.replace("\\", "/").rsplit("/", 1)[1] for i in search(items, parse_query(text, items, set(people), ALIASES))]


SCAN = "2008_이화 어린이집_001.jpg"


@pytest.mark.parametrize("text, want", [
    ("수하", ["a.jpg", "b.jpg", SCAN]),
    ("윤수하", ["a.jpg", "b.jpg", SCAN]),
    ("첫째", ["a.jpg", "b.jpg", SCAN]),
    ("수하랑 아빠", ["a.jpg"]),
    ("수하 연주회", ["b.jpg"]),
    ("수하가 어린이집에서 나온 사진", ["b.jpg", SCAN]),
    ("이화어린이집", ["b.jpg", "c.mp4", SCAN]),
    ("경림", ["e.jpg"]),
    ("경림 집", ["d.jpg"]),
    ("연주회 동영상", ["c.mp4"]),
    ("수하 2008", ["b.jpg", SCAN]),
    ("수하 2008년 5월", ["b.jpg"]),
    ("2008-05-03", ["b.jpg", "c.mp4"]),
    ("민형 2007 ~ 2008", ["a.jpg"]),
    ("08년 겨울", ["d.jpg"]),
    ("예하", []),
    ("없는말", []),
])
def test_queries(data, text, want):
    assert find(data, text) == want


def test_today_in_past_years(data):
    lib = Library(data)
    xmas = run_search(lib, "오늘", today=date(2026, 12, 25))
    assert [(i["name"], i["group"]) for i in xmas["items"]] == [("d.jpg", "2008년 12월 25일 · 18년 전")]
    assert run_search(lib, "수하 오늘", today=date(2026, 5, 3))["total"] == 1
    assert run_search(lib, "오늘", today=date(2008, 5, 3))["total"] == 0  # 올해 것은 과거가 아님


def test_today_empty_offers_nearest_days(data):
    lib = Library(data)
    r = run_search(lib, "오늘", today=date(2026, 12, 31))
    assert r["total"] == 0
    assert r["near"] == [{"text": "12월 25일", "count": 1}, {"text": "1월 17일", "count": 1}]
    assert [n["text"] for n in run_search(lib, "수하 오늘", today=date(2024, 2, 29))["near"]] == ["6월 9일", "5월 3일"]
    assert run_search(lib, "예하 오늘", today=date(2026, 1, 1))["near"] == []


def test_exact_full_name_wins():
    """글리 명단처럼 성까지 적힌 이름이 있으면 그 사람만"""
    q = parse_query("윤민형 연주회", [], {"윤민형", "김민형", "민형"})
    assert q.people == ["윤민형"] and q.texts == ["연주회"]


def test_missing_and_duplicate_files_hidden(data):
    idx = FileIndex(data / "파일정보.sqlite3")
    idx.upsert(data / "옛원본" / "a.jpg", taken="2007-06-09 10:00:00", people="수하")  # 휴지통으로 간 원본
    copy = data / "미디어" / "copy.mp4"
    copy.write_bytes(b"x")
    idx.upsert(copy, taken="2008-05-03 14:40:00", situation="연주회", size="200", sha256="vid")
    idx.close()
    items, missing = load_items(data / "파일정보.sqlite3")
    assert missing == 1 and len(items) == 6
    assert sum(i.kind == "video" for i in items) == 1


def test_video_people_used_and_removed_names_respected(data):
    import sqlite3

    db = sqlite3.connect(data / "동영상인물.sqlite3")
    db.execute("CREATE TABLE videos (key TEXT PRIMARY KEY, path TEXT, names TEXT, frames TEXT, updated TEXT)")
    db.execute("INSERT INTO videos VALUES ('vid', '', '수하,경미', '[]', '')")
    db.commit()
    db.close()
    assert find(data, "수하 연주회") == ["b.jpg", "c.mp4"]
    idx = FileIndex(data / "파일정보.sqlite3")
    idx.upsert(data / "미디어/2008/2008-05-03_이화 어린이집/c.mp4", face_people="!경미")
    idx.close()
    assert find(data, "경미 연주회") == []


def test_search_does_not_write_index(data):
    db = data / "파일정보.sqlite3"
    before = db.read_bytes()
    run_search(Library(data), "수하")
    assert db.read_bytes() == before


def test_result_groups_and_order(data):
    lib = Library(data)
    r = run_search(lib, "수하")
    assert [i["group"] for i in r["items"]] == ["2007년 6월", "2008년 5월", "2008년 (날짜 모름)"]
    assert r["years"] == [("2007", 1), ("2008", 2)]
    assert run_search(lib, "", year="2008", kind="video")["total"] == 1
    assert run_search(lib, "", newest=True)["items"][0]["name"] == "e.jpg"


@pytest.fixture
def server(data):
    srv = Server(Library(data), 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _open(url, headers=None, data=None):
    o = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return o.open(urllib.request.Request(url, data, headers or {}), timeout=10)


def test_server_serves_results_thumbs_and_ranges(server, data):
    r = json.load(_open(server + "/api/search?q=%EC%97%B0%EC%A3%BC%ED%9A%8C"))  # 연주회
    photo, video = r["items"]
    assert _open(f"{server}/thumb/{photo['key']}").read()[:2] == b"\xff\xd8"
    assert list((data / "썸네일").rglob("*.jpg"))
    part = _open(f"{server}/view/{video['key']}", {"Range": "bytes=10-19"})
    assert part.status == 206 and part.read() == bytes(range(10, 20))
    assert part.headers["Content-Range"] == "bytes 10-19/200"


def test_server_refuses_other_sites(server):
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(server + "/api/search", {"Host": "evil.example"})
    assert e.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as e:
        _open(server + "/quit", data=b"")
    assert e.value.code == 403
