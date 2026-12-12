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
