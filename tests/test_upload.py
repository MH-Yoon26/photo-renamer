from pathlib import Path

from photo_renamer.planner import mark_done
from photo_renamer.upload import plan_upload, run_upload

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
    _folder(tmp_path / "H", "half", {"2004-01-01_0000.jpg": b"h"}, done, ("시간장소",))
    media = tmp_path / "G" / "미디어"
    jobs = plan_upload(done, media)
    assert [j.src for j in jobs] == [a]
    stats = run_upload(jobs, tmp_path / "log.json")
    assert stats["복사"] == 3 and stats["폴더"] == 1
    assert (media / "2003" / "2003-05-03_1430_안면도.jpg").read_bytes() == b"a" * 10
    assert (media / "2003" / "2003-05-03_1431_안면도.mp4").exists()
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
    names = sorted(p.name for p in (media / "2010").iterdir())
    assert names == ["2010-07-01_1200_제주시 (2).jpg", "2010-07-01_1200_제주시.jpg"]
    assert (media / "2010" / "2010-07-01_1200_제주시.jpg").read_bytes() == b"x" * 10


def test_keep_folders_and_stage_option(tmp_path):
    done = tmp_path / "완료폴더.json"
    _folder(tmp_path / "H", "030503_민형_안면도", {"2003-05-03_1430.jpg": b"a"}, done, ("시간장소",))
    media = tmp_path / "미디어"
    assert plan_upload(done, media) == []
    run_upload(plan_upload(done, media, ("시간장소",), keep_folders=True))
    assert (media / "2003" / "030503_민형_안면도" / "2003-05-03_1430.jpg").exists()
