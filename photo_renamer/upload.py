"""이름 정리가 끝난 폴더를 구글 드라이브(Google Drive for desktop의 G: 드라이브)로 복사.

드라이브 구조 (구글 드라이브 정리와 합의, 2026-12-12):
    내 드라이브\미디어\2004\ ... 2026\, 날짜 미상\
사진과 동영상을 한 폴더에, 연도는 새 파일명 앞의 날짜(YYYY-MM-DD_...)로 정한다.
연도 폴더는 이 명령이 만든다 (드라이브 쪽은 '미디어' 폴더만 있으면 됨).

완료 여부는 `적용`이 남기는 ~/PhotoRenamer/완료폴더.json을 본다.
필요한 단계(기본: 시간장소, 인물, 상황)가 모두 기록된 폴더만 복사한다.
실제 업로드는 구글 드라이브 데스크톱 앱이 알아서 한다.

- 원본은 절대 지우거나 바꾸지 않는다 (복사만).
- 중복 건너뛰기: 대상 연도 폴더에 같은 이름(끝의 " (2)" 같은 번호는 무시)·같은 크기 파일이
  있으면 같은 사진으로 보고 건너뛴다. 하드와 기존 드라이브에서 온 같은 사진이 두 번 올라가지 않고,
  중간에 끊겨도 다시 실행하면 이어서 한다.
- 같은 이름인데 크기가 다르면 다른 사진이므로 덮어쓰지 않고 " (2)" 같은 번호를 붙여 복사한다.
- 복사는 임시 이름(.part)으로 한 뒤 바꿔서, 반쯤 복사된 파일이 올라가지 않게 한다.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .naming import OUR_NAME, strip_counter, with_counter
from .planner import load_done

DEFAULT_STAGES = ("시간장소", "인물", "상황")
UNDATED = "날짜 미상"


@dataclass
class FolderJob:
    src: Path
    dst: Path
    files: list[Path] = field(default_factory=list)
    keep_folder: bool = False


def ready_folders(done: dict, stages: tuple[str, ...]) -> list[Path]:
    """필요한 단계가 모두 기록된 폴더 (경로 순)."""
    return sorted(Path(f) for f, rec in done.items() if all(s in rec for s in stages))


def year_of(name: str) -> str:
    stem = strip_counter(Path(name).stem)
    return stem[:4] if OUR_NAME.match(stem) else UNDATED


def plan_upload(done_path: Path, target: Path, stages: tuple[str, ...] = DEFAULT_STAGES,
                keep_folders: bool = False) -> list[FolderJob]:
    """target = 미디어 폴더. 파일은 target\연도\ 로 (keep_folders면 target\연도\원래폴더이름\)."""
    jobs = []
    for folder in ready_folders(load_done(done_path), stages):
        if not folder.is_dir():
            continue
        files = sorted(p for p in folder.iterdir() if p.is_file() and not p.name.endswith(".part"))
        jobs.append(FolderJob(folder, target, files, keep_folders))
    return jobs


def dest_dir(job: FolderJob, f: Path) -> Path:
    d = job.dst / year_of(f.name)
    return d / job.src.name if job.keep_folder else d


def _listing(dst_dir: Path, cache: dict) -> dict[str, int]:
    """대상 폴더의 {파일명: 크기}. 연도 폴더에 수천 개가 있으니 한 번만 읽어 둔다."""
    if dst_dir not in cache:
        cache[dst_dir] = ({p.name: p.stat().st_size for p in dst_dir.iterdir()
                           if p.is_file() and not p.name.endswith(".part")}
                          if dst_dir.exists() else {})
    return cache[dst_dir]


def _copy_one(src: Path, dst_dir: Path, cache: dict) -> str:
    """'복사' / '중복'(같은 사진이 이미 있음)."""
    size = src.stat().st_size
    base = strip_counter(src.stem)
    existing = _listing(dst_dir, cache)
    for name, sz in existing.items():
        p = Path(name)
        if strip_counter(p.stem) == base and p.suffix.lower() == src.suffix.lower() and sz == size:
            return "중복"
    dst_dir.mkdir(parents=True, exist_ok=True)
    n = 1
    while (name := with_counter(base, n) + src.suffix) in existing:
        n += 1
    dst = dst_dir / name
    tmp = dst.with_name(dst.name + ".part")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    existing[name] = size
    return "복사"


def run_upload(jobs: list[FolderJob], log_path: Path | None = None,
               progress: Callable[[str, int, int], None] | None = None) -> dict:
    stats = {"복사": 0, "중복": 0, "오류": 0, "폴더": 0}
    conflicts: list[str] = []
    total = sum(len(j.files) for j in jobs)
    cache: dict = {}
    i = 0
    for job in jobs:
        ok = True
        for f in job.files:
            i += 1
            try:
                r = _copy_one(f, dest_dir(job, f), cache)
            except OSError as e:
                r = "오류"
                conflicts.append(f"{f} (오류: {e})")
            stats[r] += 1
            if r == "오류":
                ok = False
            if progress:
                progress("업로드 복사", i, total)
        if ok:
            stats["폴더"] += 1
            if log_path:
                _record(log_path, job)
    stats["문제파일"] = conflicts
    return stats


def _record(log_path: Path, job: FolderJob) -> None:
    try:
        data = json.loads(log_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[str(job.src)] = {"대상": str(job.dst), "폴더유지": job.keep_folder, "파일수": len(job.files),
                          "시각": datetime.now().isoformat(timespec="seconds")}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = log_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, log_path)
