import pytest

pytest.importorskip("cv2")
pytest.importorskip("onnxruntime")

import shutil
import subprocess

import numpy as np

import photo_renamer.video_people as vp
from photo_renamer.faces import Face
from photo_renamer.file_index import FileIndex
from photo_renamer.people import Gallery, Ref
from photo_renamer.search import load_video_people


def _face(*xs):
    v = np.zeros(512, np.float32)
    v[:len(xs)] = xs
    return Face(np.array([0, 0, 100, 100], np.float32), np.zeros((5, 2), np.float32), 0.9, v / np.linalg.norm(v))


def _gallery(**people):
    return Gallery(refs=[Ref(n, f.emb, None, "x") for n, f in people.items()])


def test_person_needs_two_frames_or_a_sure_match():
    g = _gallery(수하=_face(1, 0, 0), 경미=_face(0, 1, 0))
    weak_mom = _face(0, 0.45, 0.9)  # 유사도 0.45: 한 장면만으로는 부족
    assert vp.names_in_video([[_face(1, 0, 0)], [weak_mom]], None, g) == ["수하"]
    assert vp.names_in_video([[weak_mom], [], [weak_mom]], None, g) == ["경미"]


def test_frame_times():
    assert vp.frame_times(0.8) == [0.4]
    assert len(vp.frame_times(10)) == 5
    long = vp.frame_times(7200)
    assert len(long) == vp.MAX_FRAMES and long[-1] < 7200


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg 없음")
def test_scan_saves_names_and_reuses_faces(tmp_path):
    video = tmp_path / "v" / "a.mp4"
    video.parent.mkdir()
    subprocess.run(["ffmpeg", "-v", "quiet", "-f", "lavfi", "-i", "color=red:s=64x48:d=5", str(video)], check=True)
    (tmp_path / "v" / "broken.avi").write_bytes(b"x")
    idx = FileIndex(tmp_path / "i.sqlite3")
    idx.upsert(video, taken="2008-05-03 10:00:00", sha256="abc", size="1")
    calls = []

    class Engine:
        def analyze(self, path, min_size):
            calls.append(path)
            return [_face(1, 0)]

    store = vp.VideoFaces(tmp_path / "동영상인물.sqlite3")
    found, failed = vp.scan_videos(video.parent, Engine(), _gallery(경미=_face(1, 0)), idx, store)
    assert found == {video: ["경미"]} and [p.name for p in failed] == ["broken.avi"]
    n = len(calls)
    assert n == 2
    # 등록 사진을 고친 뒤: 장면을 다시 뽑지 않고 이름만 바뀜
    vp.scan_videos(video.parent, Engine(), _gallery(수하=_face(1, 0)), idx, store)
    store.close()
    assert len(calls) == n
    assert load_video_people(tmp_path / "동영상인물.sqlite3") == {"abc": ["수하"]}
