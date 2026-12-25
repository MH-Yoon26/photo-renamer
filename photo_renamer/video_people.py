"""동영상에 나오는 사람 찾기: 중간중간 장면을 뽑아 사진과 같은 방법으로 얼굴을 인식한다.

파일 이름과 파일정보 색인은 바꾸지 않고 결과를 따로(동영상인물.sqlite3) 저장한다. 검색이 이것을 읽는다.
장면별 얼굴 분석도 함께 저장해서, 등록 사진을 고친 뒤 다시 돌리면 이름만 새로 정하므로 빠르다.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Callable

import numpy as np

from .faces import Face, FaceEngine
from .metadata import media_kind
from .people import Gallery, recognize
from .planner import iter_media
from .search import video_key

STEP_SECONDS = 2.0   # 이 간격으로 장면을 뽑고
MAX_FRAMES = 90      # 긴 영상은 이 개수에 맞춰 간격을 넓힌다
SURE_SCORE = 0.5     # 한 장면에만 나온 사람은 이만큼 확실할 때만 인정
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class VideoFaces:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, timeout=30)
        self._db.execute("CREATE TABLE IF NOT EXISTS videos (key TEXT PRIMARY KEY, path TEXT, names TEXT,"
                         " frames TEXT, updated TEXT)")

    def frames(self, key: str) -> list[list[Face]] | None:
        row = self._db.execute("SELECT frames FROM videos WHERE key=?", (key,)).fetchone()
        if row is None:
            return None
        return [[Face(np.array(d["box"], np.float32), np.zeros((5, 2), np.float32), d["score"],
                      np.array(d["emb"], np.float32)) for d in fr] for fr in json.loads(row[0])]

    def put(self, key: str, path: Path, names: list[str], frames: list[list[Face]]) -> None:
        data = [[{"box": f.box.round(1).tolist(), "score": round(f.score, 3), "emb": f.emb.round(4).tolist()}
                 for f in fr if f.emb is not None] for fr in frames]
        self._db.execute("INSERT OR REPLACE INTO videos VALUES (?,?,?,?,?)",
                         (key, str(path), ",".join(names), json.dumps(data),
                          datetime.now().isoformat(timespec="seconds")))
        self._db.commit()

    def close(self) -> None:
        self._db.close()


def duration(path: Path) -> float:
    try:
        r = subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, timeout=60, creationflags=_NO_WINDOW)
        return float(r.stdout.decode().strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def frame_times(seconds: float) -> list[float]:
    n = min(MAX_FRAMES, max(1, int(seconds / STEP_SECONDS)))
    return [round((i + 0.5) * seconds / n, 2) for i in range(n)]


def grab_frame(path: Path, at: float, out: Path, width: int = 1920) -> bool:
    """at초 장면을 JPEG로. 큰 영상만 줄인다."""
    try:
        subprocess.run(["ffmpeg", "-v", "quiet", "-y", "-ss", str(at), "-i", str(path), "-frames:v", "1",
                        "-vf", f"scale='min({width},iw)':-2", "-q:v", "3", str(out)],
                       capture_output=True, timeout=60, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.exists() and out.stat().st_size > 0


def analyze_video(path: Path, engine: FaceEngine) -> list[list[Face]] | None:
    """장면별 얼굴. 장면을 하나도 못 뽑으면 None (다음에 다시 시도)."""
    frames = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, t in enumerate(frame_times(duration(path))):
            jpg = Path(tmp) / f"{i}.jpg"
            if grab_frame(path, t, jpg):
                frames.append(engine.analyze(jpg, min_size=20))
                jpg.unlink()
    return frames or None


def names_in_video(frames: list[list[Face]], day: date | None, g: Gallery) -> list[str]:
    """두 장면 이상에 나왔거나 한 장면이라도 아주 확실한 사람."""
    count: dict[str, int] = {}
    best: dict[str, float] = {}
    for faces in frames:
        for name, score, _ in recognize(faces, day, g):
            count[name] = count.get(name, 0) + 1
            best[name] = max(best.get(name, 0.0), score)
    return [n for n in count if count[n] >= 2 or best[n] >= SURE_SCORE]


def scan_videos(root: Path, engine: FaceEngine, g: Gallery, index, store: VideoFaces, order: list[str] | None = None,
                progress: Callable[[str, int, int], None] | None = None) -> tuple[dict[Path, list[str]], list[Path]]:
    """({동영상: 이름들}, 읽지 못한 동영상)"""
    videos = [p for p in iter_media(root) if media_kind(p) == "video"]
    rank = {n: i for i, n in enumerate(order or [])}
    out: dict[Path, list[str]] = {}
    failed = []
    for i, p in enumerate(videos, 1):
        info = index.get(p) or {}
        key = video_key(str(p), info.get("sha256") or "")
        frames = store.frames(key)
        if frames is None:
            frames = analyze_video(p, engine)
        if frames is None:
            failed.append(p)
        else:
            try:
                day = datetime.strptime((info.get("taken") or "")[:10], "%Y-%m-%d").date()
            except ValueError:
                day = None
            out[p] = sorted(names_in_video(frames, day, g), key=lambda n: rank.get(n, len(rank)))
            store.put(key, p, out[p], frames)
        if progress:
            progress("동영상 얼굴 인식", i, len(videos))
    return out, failed
