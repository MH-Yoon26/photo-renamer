import os
import shutil
import subprocess
from datetime import datetime
from fractions import Fraction
from pathlib import Path

import pytest
from PIL import Image

from photo_renamer.geocode import Geocoder, format_address
from photo_renamer.metadata import read_media, time_from_filename
from photo_renamer.naming import build_stem
from photo_renamer.planner import apply_plan, build_plan, undo, write_plan


def _dms(deg: float):
    d = int(deg)
    m = int((deg - d) * 60)
    s = round(((deg - d) * 60 - m) * 60, 4)
    return (Fraction(d), Fraction(m), Fraction(s).limit_denominator(10000))


def make_jpeg(path: Path, taken: str | None = None, gps: tuple[float, float] | None = None):
    im = Image.new("RGB", (16, 16), "red")
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[36867] = taken
    if gps:
        lat, lon = gps
        g = exif.get_ifd(0x8825)
        g[1] = "N" if lat >= 0 else "S"
        g[2] = _dms(abs(lat))
        g[3] = "E" if lon >= 0 else "W"
        g[4] = _dms(abs(lon))
    im.save(path, exif=exif)


def make_video(path: Path, creation_utc: str, location: str | None = None):
    cmd = ["ffmpeg", "-v", "quiet", "-y", "-f", "lavfi", "-i", "color=c=blue:s=32x32:d=0.2",
           "-metadata", f"creation_time={creation_utc}"]
    if location:
        cmd += ["-metadata", f"location={location}"]
    subprocess.run(cmd + [str(path)], check=True)


class FakeGeo:
    calls = 0

    def __call__(self, lat, lon):
        FakeGeo.calls += 1
        if lat > 34:
            return {"country_code": "kr", "city": "서울특별시", "borough": "종로구"}
        return {"country_code": "kr", "city": "제주시", "province": "제주특별자치도"}


# ------------------------------------------------------------------ 단위
def test_format_address():
    assert format_address({"country_code": "kr", "city": "서울특별시", "borough": "종로구"}) == "서울 종로구"
    assert format_address({"country_code": "kr", "city": "제주시"}) == "제주시"
    assert format_address({"country_code": "kr", "city": "수원시", "borough": "영통구"}) == "수원시 영통구"
    assert format_address({"country_code": "kr", "county": "홍천군", "province": "강원특별자치도"}) == "홍천군"
    assert format_address({"country_code": "kr", "city": "세종특별자치시"}) == "세종"
    assert format_address({"country_code": "jp", "country": "일본", "city": "도쿄"}) == "일본 도쿄"


def test_filename_time():
    assert time_from_filename("IMG_20240503_143012") == datetime(2024, 5, 3, 14, 30, 12)
    assert time_from_filename("KakaoTalk_20230101_090501234") == datetime(2023, 1, 1, 9, 5, 1)
    assert time_from_filename("Screenshot 2022-07-08 21.04.33") == datetime(2022, 7, 8, 21, 4, 33)
    assert time_from_filename("DSC01234") is None
    assert time_from_filename("2024-05-03_1430_제주시 (2)") == datetime(2024, 5, 3, 14, 30)


def test_build_stem_sanitizes():
    s = build_stem(datetime(2024, 5, 3, 14, 30), "제주:시", ["엄마", "지우"], "바닷가 산책?")
    assert s == "2024-05-03_1430_제주시_엄마-지우_바닷가산책"


def test_read_photo_exif_and_gps(tmp_path):
    p = tmp_path / "a.jpg"
    make_jpeg(p, "2024:05:03 14:30:12", (33.4996, 126.5312))
    info = read_media(p)
    assert info.taken_at == datetime(2024, 5, 3, 14, 30, 12)
    assert info.time_source == "exif"
    assert info.lat == pytest.approx(33.4996, abs=1e-4)
    assert info.lon == pytest.approx(126.5312, abs=1e-4)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg 없음")
def test_read_video_utc_to_kst(tmp_path):
    p = tmp_path / "v.mp4"
    make_video(p, "2024-05-03T05:30:00Z", "+37.5735+126.9790/")
    info = read_media(p)
    assert info.taken_at == datetime(2024, 5, 3, 14, 30)  # UTC+9
    assert info.time_source == "video"
    assert info.lat == pytest.approx(37.5735)


def test_geocoder_cache(tmp_path):
    FakeGeo.calls = 0
    g = Geocoder(tmp_path / "c.sqlite3", fetch=FakeGeo(), min_interval=0)
    assert g.lookup(37.57351, 126.97901) == "서울 종로구"
    assert g.lookup(37.57381, 126.97899) == "서울 종로구"  # 같은 100m 칸
    assert FakeGeo.calls == 1
    assert g.lookup(None, None) == ""


# ------------------------------------------------------------------ 전체 흐름
def test_preview_apply_undo(tmp_path):
    root = tmp_path / "photos"
    (root / "sub").mkdir(parents=True)
    make_jpeg(root / "IMG_0001.JPG", "2024:05:03 14:30:12", (33.4996, 126.5312))
    make_jpeg(root / "IMG_0002.jpg", "2024:05:03 14:30:40", (33.4996, 126.5312))  # 같은 분 -> (2)
    (root / "IMG_0002.xmp").write_text("x")
    make_jpeg(root / "sub" / "KakaoTalk_20230101_090501234.jpg")  # EXIF 없음 -> 파일명
    make_jpeg(root / "sub" / "2022-01-01_1200.jpg", "2022:01:01 12:00:00")  # 이미 정리됨
    (root / "notes.txt").write_text("skip me")

    geo = Geocoder(tmp_path / "c.sqlite3", fetch=FakeGeo(), min_interval=0)
    rows = build_plan(root, place_lookup=geo.lookup)
    by = {r.src.name: r for r in rows}
    assert len(rows) == 4
    assert by["IMG_0001.JPG"].new_name == "2024-05-03_1430_제주시.jpg"
    assert by["IMG_0002.jpg"].new_name == "2024-05-03_1430_제주시 (2).jpg"
    assert by["KakaoTalk_20230101_090501234.jpg"].new_name == "2023-01-01_0905.jpg"
    assert by["KakaoTalk_20230101_090501234.jpg"].time_source == "filename"
    assert by["2022-01-01_1200.jpg"].status == "유지"

    plan = write_plan(rows, tmp_path / "plan.csv")
    log = tmp_path / "log.jsonl"
    stats = apply_plan(plan, log)
    assert stats["변경"] == 3
    names = sorted(os.listdir(root))
    assert "2024-05-03_1430_제주시.jpg" in names
    assert "2024-05-03_1430_제주시 (2).xmp" in names  # 짝 파일도 같이

    # 다시 미리보기 하면 모두 '유지'
    again = build_plan(root, place_lookup=geo.lookup)
    assert {r.status for r in again} == {"유지"}

    stats = undo(log)
    assert stats["복구"] == 4  # 사진 3 + xmp 1
    assert sorted(os.listdir(root)) == ["IMG_0001.JPG", "IMG_0002.jpg", "IMG_0002.xmp", "notes.txt", "sub"]


def test_apply_chain_rename(tmp_path):
    """A가 B의 현재 이름을 원하고 B는 다른 이름으로 바뀌는 경우."""
    root = tmp_path / "p"
    root.mkdir()
    make_jpeg(root / "2024-05-03_1430.jpg", "2024:06:01 10:00:00")  # 잘못 붙은 이름
    make_jpeg(root / "x.jpg", "2024:05:03 14:30:00")
    rows = build_plan(root)
    plan = write_plan(rows, tmp_path / "plan.csv")
    stats = apply_plan(plan, tmp_path / "log.jsonl")
    assert stats["변경"] == 2
    assert sorted(os.listdir(root)) == ["2024-05-03_1430.jpg", "2024-06-01_1000.jpg"]


# ------------------------------------------------------------------ 폴더 이름 단서
from photo_renamer.folder_hints import parse_folder_name
from datetime import date


def test_parse_folder_name():
    h = parse_folder_name("030503_아빠,엄마_안면도")
    assert (h.day, h.people, h.place) == (date(2003, 5, 3), ["아빠", "엄마"], "안면도")
    h = parse_folder_name("20240503_제주도")
    assert (h.day, h.people, h.place) == (date(2024, 5, 3), [], "제주도")
    h = parse_folder_name("2024-05-03 엄마, 지우")
    assert (h.day, h.people, h.place) == (date(2024, 5, 3), ["엄마", "지우"], "")
    assert parse_folder_name("편집후").day is None
    h = parse_folder_name("[070609-안면도]")
    assert (h.day, h.people, h.place) == (date(2007, 6, 9), [], "안면도")
    assert parse_folder_name("[070602]").day == date(2007, 6, 2)
    assert parse_folder_name("2003").day is None


def test_wrong_camera_clock_shifted_to_folder_date(tmp_path):
    d = tmp_path / "030503_아빠,엄마_안면도"
    d.mkdir()
    make_jpeg(d / "S2300018.JPG", "2002:07:05 21:20:10")
    make_jpeg(d / "S2300040.JPG", "2002:07:05 23:27:31")
    make_jpeg(d / "S2300021.jpg")  # 편집하며 EXIF가 사라진 사진 -> 수정시간
    from zoneinfo import ZoneInfo
    ts = datetime(2003, 5, 3, 21, 51, 55, tzinfo=ZoneInfo("Asia/Seoul")).timestamp()
    os.utime(d / "S2300021.jpg", (ts, ts))
    rows = {r.src.name: r for r in build_plan(d)}
    assert rows["S2300018.JPG"].new_name == "2003-05-03_2120_안면도_아빠-엄마.jpg"
    assert rows["S2300018.JPG"].time_source == "exif+폴더날짜"
    assert rows["S2300018.JPG"].camera_time == "2002-07-05 21:20:10"
    assert rows["S2300040.JPG"].new_name == "2003-05-03_2327_안면도_아빠-엄마.jpg"
    assert rows["S2300021.jpg"].new_name == "2003-05-03_2151_안면도_아빠-엄마.jpg"
    assert rows["S2300021.jpg"].place_source == "폴더이름"


def test_aliases_replace_folder_titles(tmp_path):
    from photo_renamer.planner import load_aliases
    d = tmp_path / "030503_아빠,엄마_안면도"
    d.mkdir()
    make_jpeg(d / "a.jpg", "2003:05:03 10:00:00")
    table = tmp_path / "호칭표.csv"
    table.write_text("호칭,이름\n아빠,윤철수\n엄마,김영희\n", encoding="utf-8-sig")
    rows = build_plan(d, aliases=load_aliases(table))
    assert rows[0].new_name == "2003-05-03_1000_안면도_윤철수-김영희.jpg"


def test_output_folder_skipped(tmp_path):
    (tmp_path / "Output").mkdir()
    make_jpeg(tmp_path / "Output" / "x.jpg", "2020:01:01 10:00:00")
    make_jpeg(tmp_path / "y.jpg", "2020:01:01 11:00:00")
    assert [r.src.name for r in build_plan(tmp_path)] == ["y.jpg"]


def test_done_folders_recorded(tmp_path):
    from photo_renamer.planner import load_done
    ok = tmp_path / "ok"; bad = tmp_path / "bad"
    ok.mkdir(); bad.mkdir()
    make_jpeg(ok / "a.jpg", "2020:01:01 10:00:00")
    make_jpeg(bad / "b.jpg", "2020:01:01 10:00:00")
    plan = write_plan(build_plan(tmp_path), tmp_path / "plan.csv")
    (bad / "b.jpg").unlink()  # 적용 전에 사라진 파일 -> 미완료
    done = tmp_path / "done.json"
    apply_plan(plan, tmp_path / "log.jsonl", done_path=done)
    data = load_done(done)
    assert list(data) == [str(ok)]
    assert data[str(ok)]["시간장소"]["파일수"] == 1


def test_file_index_tracks_place_and_people(tmp_path):
    from photo_renamer.file_index import FileIndex
    d = tmp_path / "030503_민형_안면도"
    d.mkdir()
    make_jpeg(d / "a.jpg", "2003:05:03 10:00:00")
    d2 = tmp_path / "030504_수하"   # 장소 없이 인물만 -> 파일명 세 번째 칸이 인물
    d2.mkdir()
    make_jpeg(d2 / "b.jpg", "2003:05:04 10:00:00")
    plan = write_plan(build_plan(tmp_path, known_people={"민형", "수하"}), tmp_path / "plan.csv")
    db = tmp_path / "idx.sqlite3"
    log = tmp_path / "log.jsonl"
    apply_plan(plan, log, index_path=db)
    idx = FileIndex(db)
    a = idx.get(d / "2003-05-03_1000_안면도_민형.jpg")
    assert (a["place"], a["people"], a["taken"]) == ("안면도", "민형", "2003-05-03 10:00:00")
    b = idx.get(d2 / "2003-05-04_1000_수하.jpg")
    assert (b["place"], b["people"]) == ("", "수하")
    idx.close()
    undo(log, index_path=db)
    idx = FileIndex(db)
    assert idx.get(d / "a.jpg")["place"] == "안면도"
    assert idx.get(d / "2003-05-03_1000_안면도_민형.jpg") is None


def test_dedupe_finds_already_processed(tmp_path):
    import shutil as sh
    from photo_renamer.dedupe import find_duplicates
    from photo_renamer.file_index import FileIndex
    done = tmp_path / "done"; done.mkdir()
    make_jpeg(done / "S2300018.JPG", "2002:07:05 21:20:10")
    make_jpeg(done / "S2300019.JPG", "2002:07:05 21:20:16")
    db = tmp_path / "idx.sqlite3"
    apply_plan(write_plan(build_plan(done), tmp_path / "p.csv"), tmp_path / "l.jsonl", index_path=db)

    inbox = tmp_path / "inbox"; inbox.mkdir()
    sh.copy(done / "2002-07-05_2120.jpg", inbox / "copy_of_renamed.jpg")     # 내용 동일
    make_jpeg(inbox / "S2300019.JPG", "2002:07:05 21:20:16")                 # 같은 이름·촬영정보
    # 사진 데이터 살짝 다르게 (내용 해시는 다름)
    from PIL import Image
    im = Image.open(inbox / "S2300019.JPG"); ex = im.getexif()
    im2 = im.copy(); im2.putpixel((0, 0), (0, 0, 0)); im2.save(inbox / "S2300019.JPG", exif=ex)
    im3 = im.copy(); im3.putpixel((1, 1), (9, 9, 9))
    im3.save(inbox / "S2300019_other.JPG", exif=ex)                          # 이름·내용 다름 -> 새 파일
    Image.new("RGB", (16, 16), "green").save(inbox / "new.jpg")
    sh.copy(inbox / "new.jpg", inbox / "new_copy.jpg")                       # 폴더 안 사본

    idx = FileIndex(db)
    from photo_renamer.planner import iter_media
    dups = {d.path.name: d.reason for d in find_duplicates(list(iter_media(inbox)), idx)}
    assert dups == {"copy_of_renamed.jpg": "내용 동일",
                    "S2300019.JPG": "이름·촬영정보 동일",
                    "new_copy.jpg": "작업 폴더 안 사본"}


def test_subfolder_inherits_parent_hint(tmp_path):
    d = tmp_path / "[070609-안면도]" / "세형"
    d.mkdir(parents=True)
    make_jpeg(d / "DSC_0001.JPG", "2007:06:09 15:00:00")
    rows = build_plan(tmp_path)
    assert rows[0].new_name == "2007-06-09_1500_안면도.jpg"
    rows = build_plan(tmp_path, known_people={"세형"})
    assert rows[0].new_name == "2007-06-09_1500_안면도.jpg"  # 하위 폴더 이름 = 찍은 사람


def test_counters_follow_shooting_order(tmp_path):
    from photo_renamer.planner import PlanRow, resolve_names
    d = tmp_path
    for n in ["X (2).jpg", "X.jpg", "X (3).jpg"]:
        (d / n).write_bytes(b"x")
    rows = [PlanRow(src=d / "X (2).jpg", new_name="Y.jpg", status="", taken="2007-06-06 08:56:10"),
            PlanRow(src=d / "X.jpg", new_name="Y.jpg", status="", taken="2007-06-06 08:56:03"),
            PlanRow(src=d / "X (3).jpg", new_name="Y.jpg", status="", taken="2007-06-06 08:56:20")]
    out = {r.src.name: r.new_name for r in resolve_names(rows)}
    assert out == {"X.jpg": "Y.jpg", "X (2).jpg": "Y (2).jpg", "X (3).jpg": "Y (3).jpg"}


def test_people_fixed_order():
    from photo_renamer.people import merge_people
    order = ["민형", "경미", "수하", "예하"]
    assert merge_people([], ["수하", "경미"], order) == ["경미", "수하"]
    assert merge_people(["세형"], ["수하", "민형"], order) == ["민형", "수하", "세형"]


def test_set_place_updates_index_and_folder(tmp_path):
    import json as _json
    from photo_renamer.file_index import FileIndex
    from photo_renamer.place_set import set_place
    d = tmp_path / "2007" / "2007-06-06"
    d.mkdir(parents=True)
    make_jpeg(d / "2007-06-06_0856.jpg", "2007:06:06 08:56:03")
    db = tmp_path / "idx.sqlite3"
    idx = FileIndex(db); idx.upsert(d / "2007-06-06_0856.jpg", taken="2007-06-06 08:56:03"); idx.close()
    done = tmp_path / "done.json"
    done.write_text(_json.dumps({str(d): {"시간장소": {}}}), encoding="utf-8")
    st = set_place(d, "을왕리", db, done_path=done)
    new = tmp_path / "2007" / "2007-06-06_을왕리"
    assert st["장소기록"] == 1 and st["새폴더"] == str(new)
    idx = FileIndex(db)
    assert idx.get(new / "2007-06-06_0856.jpg")["place"] == "을왕리"
    assert idx.get(new / "2007-06-06_0856.jpg")["taken"] == "2007-06-06 08:56:03"
    assert list(_json.loads(done.read_text(encoding="utf-8"))) == [str(new)]


def test_folder_names_photographer_and_situation():
    from photo_renamer.folder_hints import parse_folder_name
    known = frozenset({"세형", "수하", "경미"})
    h = parse_folder_name("[070609-안면도-세형이 찍은 사진]", known)
    assert (h.day, h.place, h.people, h.photographer, h.situation) == (date(2007, 6, 9), "안면도", [], "세형", "")
    h = parse_folder_name("[070626_물병하나 놀이]", known)
    assert (h.place, h.situation) == ("", "물병하나 놀이")
    h = parse_folder_name("[070610-가족농장]", known)
    assert (h.place, h.situation) == ("가족농장", "")
    h = parse_folder_name("20070630", known)
    assert h.day == date(2007, 6, 30)
    h = parse_folder_name("070701_수하_에버랜드", known)
    assert (h.people, h.place) == (["수하"], "에버랜드")
    h = parse_folder_name("030503_아빠,엄마_안면도", known)
    assert (h.people, h.place) == (["아빠", "엄마"], "안면도")


def test_situation_from_folder_in_name(tmp_path):
    d = tmp_path / "[070626_물병하나 놀이]"
    d.mkdir()
    make_jpeg(d / "a.jpg", "2007:06:26 10:00:00")
    assert build_plan(d)[0].new_name == "2007-06-26_1000_물병하나놀이.jpg"


def test_folder_place_with_comma_and_notes():
    from photo_renamer.folder_hints import parse_folder_name
    k = frozenset({"수하", "화석", "개홍", "민상"})
    h = parse_folder_name("070707_일산 탄현동 화석,개홍 집_민상 생일기념", k)
    assert h.people == [] and h.place == "일산 탄현동 화석·개홍 집" and h.situation == "민상 생일기념"
    h = parse_folder_name("070728_수하,조정민(민형의 사촌동생)", k)
    assert h.people == ["수하", "조정민"]


def test_birth_and_name_slots():
    from datetime import date
    from photo_renamer.people import name_slots, parse_birth
    assert parse_birth("2004") == date(2004, 1, 1)
    assert parse_birth("06년생") == date(2006, 1, 1)
    assert parse_birth("2005-04-19") == date(2005, 4, 19)
    assert name_slots("DSCF3853_수하,도영(베이비시터)", {"수하"}, {}) == ["수하", None]


def test_folder_bracket_date_then_place():
    from photo_renamer.folder_hints import parse_folder_name
    h = parse_folder_name("[070802] 경림 집")
    assert h.day.isoformat() == "2007-08-02" and h.place == "경림 집"
    h = parse_folder_name("[070825-드로잉쇼_장소 불명")
    assert h.place == "" and h.situation == "드로잉쇼"


def test_folder_place_then_situation():
    from photo_renamer.folder_hints import parse_folder_name
    h = parse_folder_name("070901_연우 집(민형 사촌동생 정훈의 딸) 놀러 감")
    assert h.place == "연우 집" and h.situation == "놀러 감"
    h = parse_folder_name("[070901-가족농장 다녀오는 길]")  # 이동 중: 장소 없음
    assert h.place == "" and h.situation == "가족농장 다녀오는 길"
    assert parse_folder_name("070626_물병하나 놀이").place == ""


def test_folder_playground_is_place():
    from photo_renamer.folder_hints import parse_folder_name
    h = parse_folder_name("[080417-놀이터]")
    assert h.place == "놀이터" and h.situation == ""


def test_folder_visit_filler_and_place_pairs():
    from photo_renamer.folder_hints import parse_folder_name
    k = frozenset({"수하", "경미"})
    assert parse_folder_name("[080720-삼성어린이박물관 다녀 옴]", k).place == "삼성어린이박물관"
    h = parse_folder_name("[080731-117동 & 놀이터]", k)
    assert h.people == [] and h.place == "117동·놀이터"
