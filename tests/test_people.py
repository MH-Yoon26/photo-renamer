import pytest

pytest.importorskip("cv2")
pytest.importorskip("onnxruntime")

from datetime import date

import numpy as np

from photo_renamer.faces import Face
from photo_renamer.people import Gallery, Ref, names_in_filename, recognize


def _v(*xs):
    v = np.zeros(512, np.float32)
    for i, x in enumerate(xs):
        v[i] = x
    return v / np.linalg.norm(v)


def _face(emb, cx, size=100):
    return Face(np.array([cx - size / 2, 0, cx + size / 2, size], np.float32), np.zeros((5, 2), np.float32), 0.9, emb)


def test_names_in_filename():
    known = {"민형", "경미", "수하", "예하"}
    al = {"아빠": "민형"}
    assert names_in_filename("IMG_0087_민형,경미,수하", known, al) == ["민형", "경미", "수하"]
    assert names_in_filename("SV300015_수하_민형", known, al) == ["수하", "민형"]
    assert names_in_filename("민형(왼쪽)_경미(오른쪽)", known, al) == ["민형", "경미"]
    assert names_in_filename("DSC_1_아빠", known, al) == ["민형"]


def test_recognize_left_to_right_and_unknown_ignored():
    g = Gallery(refs=[Ref("민형", _v(1), None, "a"), Ref("경미", _v(0, 1), None, "a")])
    faces = [_face(_v(0, 1), cx=500), _face(_v(0, 0, 1), cx=300), _face(_v(1), cx=100)]
    assert [n for n, _, _ in recognize(faces, None, g)] == ["민형", "경미"]


def test_recognize_birthday_excludes_unborn():
    g = Gallery(refs=[Ref("예하", _v(1), date(2012, 1, 1), "a"), Ref("수하", _v(1, 0.3), date(2008, 1, 1), "b")],
                births={"예하": date(2010, 5, 3), "수하": date(2005, 4, 19)})
    face = [_face(_v(1), cx=100)]
    assert [n for n, _, _ in recognize(face, date(2012, 1, 1), g)] == ["예하"]
    assert [n for n, _, _ in recognize(face, date(2008, 1, 1), g)] == ["수하"]  # 예하 태어나기 전


def test_one_person_once_per_photo():
    g = Gallery(refs=[Ref("수하", _v(1), None, "a")])
    faces = [_face(_v(1), cx=100), _face(_v(1, 0.1), cx=300)]
    assert [n for n, _, _ in recognize(faces, None, g)] == ["수하"]


def test_rerecognition_replaces_only_face_names(tmp_path, monkeypatch):
    import photo_renamer.people as pm
    from photo_renamer.file_index import FileIndex

    a, b = tmp_path / "a.jpg", tmp_path / "b.jpg"
    for p in (a, b):
        p.write_bytes(b"x")
    idx = FileIndex(tmp_path / "i.sqlite3")
    # a: 지난번 얼굴로 도현을 붙임 / b: 예전 버전(기록 없음), 정민은 폴더 이름에서 옴
    idx.upsert(a, taken="2007-07-07 20:53:00", place="식당", people="원홍,도현", face_people="원홍,도현")
    idx.upsert(b, taken="2007-07-07 20:54:00", place="식당", people="도현,정민")
    monkeypatch.setattr(pm, "people_in", lambda *a, **k: ["원홍", "민상"])
    g = Gallery(refs=[Ref(n, _v(1), None, "x") for n in ("원홍", "도현", "민상")])
    order = ["원홍", "민상", "도현", "정민"]
    rows = {r.src.name: r for r in pm.build_people_plan(tmp_path, None, pm.FaceCache(tmp_path / "c.sqlite3"),
                                                         g, idx, order=order)}
    assert rows["a.jpg"].people == "원홍,민상"
    assert rows["b.jpg"].people == "원홍,민상,도현,정민"  # redo 없으면 예전처럼 합침
    rows = {r.src.name: r for r in pm.build_people_plan(tmp_path, None, pm.FaceCache(tmp_path / "c2.sqlite3"),
                                                         g, idx, order=order, redo=True)}
    assert rows["b.jpg"].people == "원홍,민상,정민"
    assert rows["b.jpg"].face_people == "원홍,민상"


def test_fix_plan_replaces_name(tmp_path):
    from photo_renamer.file_index import FileIndex
    from photo_renamer.people import build_fix_plan

    a = tmp_path / "2007-07-01_1504_세형 친구집_경미-수하_놀러감.jpg"
    b = tmp_path / "2007-07-01_1505_세형 친구집_수하_놀러감.jpg"
    for p in (a, b):
        p.write_bytes(b"x")
    idx = FileIndex(tmp_path / "i.sqlite3")
    idx.upsert(a, taken="2007-07-01 15:04:00", place="세형 친구집", people="경미,수하", situation="놀러감",
               face_people="경미,수하")
    idx.upsert(b, taken="2007-07-01 15:05:00", place="세형 친구집", people="수하", situation="놀러감")
    rows = build_fix_plan(tmp_path, idx, "경미", "은주", order=["경미", "수하"])
    assert len(rows) == 1
    assert rows[0].new_name == "2007-07-01_1504_세형 친구집_수하-은주_놀러감.jpg"
    assert rows[0].face_people == "수하,!경미"


def test_rejected_name_not_readded(tmp_path, monkeypatch):
    import photo_renamer.people as pm
    from photo_renamer.file_index import FileIndex

    a = tmp_path / "a.jpg"
    a.write_bytes(b"x")
    idx = FileIndex(tmp_path / "i.sqlite3")
    idx.upsert(a, taken="2008-02-13 20:51:00", place="117동", people="", face_people="!경미")
    monkeypatch.setattr(pm, "people_in", lambda *a, **k: ["경미"])
    g = Gallery(refs=[Ref("경미", _v(1), None, "x")])
    rows = pm.build_people_plan(tmp_path, None, pm.FaceCache(tmp_path / "c.sqlite3"), g, idx)
    assert rows[0].people == "" and rows[0].face_people == "!경미"


def test_swapped_registration_is_reported():
    from photo_renamer.people import check_swapped

    kid, mom = _v(1, 0), _v(0, 1)
    good = [Ref("수하", kid, None, "a.jpg"), Ref("경미", mom, None, "a.jpg"),
            Ref("수하", kid, None, "b.jpg"), Ref("경미", mom, None, "b.jpg")]
    assert check_swapped(good) == []
    # c.jpg에 경미만 있는데 얼굴은 수하
    msgs = check_swapped(good + [Ref("경미", kid, None, "c.jpg")])
    assert any(m.startswith("c.jpg") and "수하" in m for m in msgs)


def test_scan_without_date_keeps_number_and_swaps_names(tmp_path, monkeypatch):
    import photo_renamer.people as pm
    from photo_renamer.file_index import FileIndex

    a = tmp_path / "2008_이화 어린이집_001.jpg"
    a.write_bytes(b"x")
    idx = FileIndex(tmp_path / "i.sqlite3")
    idx.upsert(a, taken="", place="이화 어린이집")
    days = []
    monkeypatch.setattr(pm, "people_in", lambda p, day, *r: days.append(day) or ["수하"])
    g = Gallery(refs=[Ref("수하", _v(1), None, "x")])
    rows = pm.build_people_plan(tmp_path, None, pm.FaceCache(tmp_path / "c.sqlite3"), g, idx)
    assert rows[0].new_name == "2008_이화 어린이집_001_수하.jpg" and days == [None]

    b = a.rename(tmp_path / "2008_이화 어린이집_001_경미.jpg")
    idx.upsert(b, taken="", place="이화 어린이집", people="경미", face_people="경미")
    rows = pm.build_people_plan(tmp_path, None, pm.FaceCache(tmp_path / "c2.sqlite3"), g, idx)
    assert rows[0].new_name == "2008_이화 어린이집_001_수하.jpg"
