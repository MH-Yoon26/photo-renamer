from pathlib import Path

from photo_renamer.planner import mark_done
from photo_renamer.upload import plan_upload, run_upload


def _setup(tmp_path: Path):
    base = tmp_path / "H" / "편집후"
    a = base / "2003" / "030503_민형_안면도"
    b = base / "2003" / "030601_가족_제주"
    for d in (a, b):
        d.mkdir(parents=True)
        (d / "2003-05-03_1430.jpg").write_bytes(b"x" * 10)
    done = tmp_path / "완료폴더.json"
    for s in ("시간장소", "인물", "상황"):
        mark_done(done, a, s, 1)
    mark_done(done, b, "시간장소", 1)
    return base, a, b, done


def test_only_fully_done_folders_copied_keeping_structure(tmp_path):
    base, a, b, done = _setup(tmp_path)
    target = tmp_path / "G"
    jobs = plan_upload(done, target, base)
    assert [j.src for j in jobs] == [a]
    stats = run_upload(jobs, tmp_path / "log.json")
    assert stats["복사"] == 1 and stats["폴더"] == 1
    assert (target / "2003" / "030503_민형_안면도" / "2003-05-03_1430.jpg").read_bytes() == b"x" * 10
    assert (a / "2003-05-03_1430.jpg").exists()  # 원본 유지
    # 다시 실행하면 건너뜀
    assert run_upload(plan_upload(done, target, base))["있음"] == 1


def test_stage_option_and_conflict(tmp_path):
    base, a, b, done = _setup(tmp_path)
    target = tmp_path / "G"
    jobs = plan_upload(done, target, base, ("시간장소",))
    assert len(jobs) == 2
    clash = target / "2003" / "030601_가족_제주"
    clash.mkdir(parents=True)
    (clash / "2003-05-03_1430.jpg").write_bytes(b"other")
    stats = run_upload(jobs)
    assert stats["충돌"] == 1 and stats["폴더"] == 1
    assert (clash / "2003-05-03_1430.jpg").read_bytes() == b"other"  # 덮어쓰지 않음
