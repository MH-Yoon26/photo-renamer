from pathlib import Path

from photo_renamer.file_index import FileIndex
from photo_renamer.planner import mark_done
from photo_renamer.upload import UNDATED as UNDATED_DIR, plan_upload, run_upload

ALL = ("시간장소", "인물", "상황")


def _folder(root: Path, name: str, files: dict[str, bytes], done: Path, stages=ALL) -> Path:
    d = root / name
    d.mkdir(parents=True)
    for n, b in files.items():
        (d / n).write_bytes(b)
    for s in stages:
        mark_done(done, d, s, len(files))
    return d


def test_year_folders_and_only_fully_done(tmp_path):
    done = tmp_path / "완료폴더.json"
    a = _folder(tmp_path / "H", "030503_민형_안면도",
                {"2003-05-03_1430_안면도.jpg": b"a" * 10, "2003-05-03_1431_안면도.mp4": b"v" * 5,
                 "scan.jpg": b"s"}, done)
    _folder(tmp_path / "H", "half", {"2004-01-01_0000.jpg": b"h"}, done, ("인물",))
    media = tmp_path / "G" / "미디어"
    jobs = plan_upload(done, media)
    assert [j.src for j in jobs] == [a]
    stats = run_upload(jobs, tmp_path / "log.json")
    assert stats["복사"] == 3 and stats["폴더"] == 1
    assert (media / "2003" / "2003-05-03" / "2003-05-03_1430_안면도.jpg").read_bytes() == b"a" * 10
    assert (media / "2003" / "2003-05-03" / "2003-05-03_1431_안면도.mp4").exists()
    assert (media / "날짜 미상" / "scan.jpg").exists()
    assert (a / "2003-05-03_1430_안면도.jpg").exists()  # 원본 유지
    assert run_upload(plan_upload(done, media))["중복"] == 3  # 다시 실행: 이어하기


def test_duplicate_from_drive_copy_skipped_and_different_photo_numbered(tmp_path):
    done = tmp_path / "완료폴더.json"
    _folder(tmp_path / "H", "h", {"2010-07-01_1200_제주시.jpg": b"x" * 10}, done)
    # 기존 드라이브에서 내려받아 정리한 같은 사진은 번호가 다를 수 있음
    _folder(tmp_path / "D", "d", {"2010-07-01_1200_제주시 (2).jpg": b"x" * 10,
                                  "2010-07-01_1200_제주시 (3).jpg": b"y" * 7}, done)
    media = tmp_path / "미디어"
    stats = run_upload(plan_upload(done, media))
    assert stats["복사"] == 2 and stats["중복"] == 1
    names = sorted(p.name for p in (media / "2010" / "2010-07-01").iterdir())
    assert names == ["2010-07-01_1200_제주시 (2).jpg", "2010-07-01_1200_제주시.jpg"]
    assert (media / "2010" / "2010-07-01" / "2010-07-01_1200_제주시.jpg").read_bytes() == b"x" * 10


def test_keep_folders_and_stage_option(tmp_path):
    done = tmp_path / "완료폴더.json"
    _folder(tmp_path / "H", "030503_민형_안면도", {"2003-05-03_1430.jpg": b"a"}, done, ("시간장소",))
    media = tmp_path / "미디어"
    assert plan_upload(done, media, ALL) == []
    run_upload(plan_upload(done, media, ("시간장소",), keep_folders=True))
    assert (media / "2003" / "2003-05-03" / "030503_민형_안면도" / "2003-05-03_1430.jpg").exists()


def test_same_content_different_name_is_skipped_across_runs(tmp_path):
    done = tmp_path / "완료폴더.json"
    hashes = tmp_path / "hash.json"
    media = tmp_path / "미디어"
    _folder(tmp_path / "H", "030503_아빠,엄마_안면도", {"2003-05-03_2120_안면도_민형.jpg": b"same"}, done)
    assert run_upload(plan_upload(done, media), hash_path=hashes)["복사"] == 1
    # 드라이브에서 받은 사본은 카메라 시계 그대로라 다른 이름·다른 연도
    _folder(tmp_path / "D", "drive", {"2002-07-05_2120.jpg": b"same", "2002-07-05_2121.jpg": b"new"}, done)
    stats = run_upload(plan_upload(done, media), hash_path=hashes)
    assert stats["복사"] == 1 and stats["중복"] == 2  # H 사본(이름) + 드라이브 사본(내용)
    assert not (media / "2002" / "2002-07-05" / "2002-07-05_2120.jpg").exists()
    assert (media / "2002" / "2002-07-05" / "2002-07-05_2121.jpg").exists()


def test_date_place_folders_from_file_index(tmp_path):
    done = tmp_path / "완료폴더.json"
    d = _folder(tmp_path / "H", "030503_가족", {
        "2003-05-03_1000_안면도.jpg": b"a", "2003-05-03_1000_안면도.xmp": b"x",
        "2003-05-03_1800_서산시.jpg": b"b", "2003-05-03_1900_민형.jpg": b"c"}, done)
    db = tmp_path / "파일정보.sqlite3"
    idx = FileIndex(db)
    idx.upsert(d / "2003-05-03_1000_안면도.jpg", taken="2003-05-03 10:00:00", place="안면도")
    idx.upsert(d / "2003-05-03_1800_서산시.jpg", taken="2003-05-03 18:00:00", place="서산시")
    # 장소 없이 인물만: 파일명 셋째 부분(민형)을 장소로 오인하면 안 됨
    idx.upsert(d / "2003-05-03_1900_민형.jpg", taken="2003-05-03 19:00:00", people="민형")
    idx.close()
    media = tmp_path / "미디어"
    run_upload(plan_upload(done, media, index_path=db), index_path=db)
    y = media / "2003"
    assert sorted(p.name for p in (y / "2003-05-03_안면도").iterdir()) == [
        "2003-05-03_1000_안면도.jpg", "2003-05-03_1000_안면도.xmp"]  # 짝 파일도 함께
    assert (y / "2003-05-03_서산시" / "2003-05-03_1800_서산시.jpg").exists()
    assert (y / "2003-05-03" / "2003-05-03_1900_민형.jpg").exists()
    idx = FileIndex(db)
    g = idx.get(y / "2003-05-03_서산시" / "2003-05-03_1800_서산시.jpg")
    assert g and g["place"] == "서산시" and g["taken"] == "2003-05-03 18:00:00"
    assert idx.get(d / "2003-05-03_1800_서산시.jpg") is not None  # 원본 항목 유지
    assert idx.get(y / "2003-05-03_안면도" / "2003-05-03_1000_안면도.xmp") is None  # 짝 파일은 색인 안 함
    idx.close()


def test_delete_source_after_verified_copy(tmp_path):
    done = tmp_path / "완료폴더.json"
    hashes = tmp_path / "hash.json"
    media = tmp_path / "미디어"
    inbox = tmp_path / "작업 전"
    d = _folder(inbox, "a", {"2003-05-03_1000.jpg": b"aa", "2003-05-03_1001.jpg": b"bb"}, done)
    deleted = []

    def fake_trash(p):
        deleted.append(p.name)
        p.unlink()

    stats = run_upload(plan_upload(done, media), hash_path=hashes, delete_source=fake_trash)
    assert stats["복사"] == 2 and stats["원본삭제"] == 2
    assert not d.exists()  # 빈 폴더도 정리
    assert (media / "2003" / "2003-05-03" / "2003-05-03_1000.jpg").read_bytes() == b"aa"



def test_missing_upload_is_copied_again_before_delete(tmp_path):
    done = tmp_path / "완료폴더.json"
    hashes = tmp_path / "hash.json"
    media = tmp_path / "미디어"
    d = _folder(tmp_path / "in", "a", {"2003-05-03_1000.jpg": b"aa"}, done)
    run_upload(plan_upload(done, media), hash_path=hashes)
    up = media / "2003" / "2003-05-03" / "2003-05-03_1000.jpg"
    up.unlink()  # 드라이브 쪽 사본이 사라졌다면
    stats = run_upload(plan_upload(done, media), hash_path=hashes, delete_source=lambda p: p.unlink())
    assert stats["복사"] == 1 and stats["원본삭제"] == 1
    assert up.read_bytes() == b"aa"


def test_burst_photos_same_name_and_size_are_not_duplicates(tmp_path):
    done = tmp_path / "완료폴더.json"
    media = tmp_path / "미디어"
    d = _folder(tmp_path / "in", "a", {"2007-06-06_0856.jpg": b"aaaa", "2007-06-06_0856 (2).jpg": b"bbbb"}, done)
    stats = run_upload(plan_upload(done, media), hash_path=tmp_path / "h.json", delete_source=lambda p: p.unlink())
    assert stats["복사"] == 2 and stats["중복"] == 0 and stats["원본삭제"] == 2
    out = media / "2007" / "2007-06-06"
    assert sorted(p.read_bytes() for p in out.iterdir()) == [b"aaaa", b"bbbb"]


def test_only_media_uploaded_and_junk_only_folders_removed(tmp_path):
    done = tmp_path / "완료폴더.json"
    media = tmp_path / "미디어"
    inbox = tmp_path / "작업 전"
    d = _folder(inbox, "[070609-안면도]", {"2007-06-09_1000.jpg": b"a", "desktop.ini": b"ini",
                                          "Thumbs.db": b"t", "메모.txt": b"m"}, done)
    sub = _folder(d, "세형", {"2007-06-09_1100.jpg": b"b", "desktop.ini": b"ini"}, done)
    jobs = plan_upload(done, media)
    assert sorted(f.name for j in jobs for f in j.files) == ["2007-06-09_1000.jpg", "2007-06-09_1100.jpg"]
    stats = run_upload(jobs, delete_source=lambda p: p.unlink(), hash_path=tmp_path / "h.json")
    assert stats["복사"] == 2 and not (media / UNDATED_DIR).exists()
    assert not sub.exists()  # 사진 빠지고 desktop.ini만 남은 폴더는 정리
    assert sorted(p.name for p in d.iterdir()) == ["Thumbs.db", "desktop.ini", "메모.txt"]  # 다른 파일 있으면 유지


def test_parent_with_only_desktop_ini_removed_after_child(tmp_path):
    done = tmp_path / "완료폴더.json"
    d = _folder(tmp_path / "in", "[070609-안면도]", {"2007-06-09_1000.jpg": b"a", "desktop.ini": b"i"}, done)
    _folder(d, "세형", {"2007-06-09_1100.jpg": b"b", "desktop.ini": b"i"}, done)
    run_upload(plan_upload(done, tmp_path / "미디어"), delete_source=lambda p: p.unlink())
    assert not d.exists() and (tmp_path / "in").exists()


def test_folders_inside_target_are_never_sources(tmp_path):
    import json as _json
    from photo_renamer.upload import plan_upload
    target = tmp_path / "미디어"
    g = target / "2007" / "2007-06-06_을왕리"
    g.mkdir(parents=True)
    (g / "2007-06-06_0856_을왕리.jpg").write_bytes(b"x")
    done = tmp_path / "done.json"
    done.write_text(_json.dumps({str(g): {"시간장소": {}, "인물": {}}}), encoding="utf-8")
    assert plan_upload(done, target) == []
