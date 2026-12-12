"""이름 정리가 끝난 폴더를 구글 드라이브(Google Drive for desktop의 G: 드라이브)로 복사.

완료 여부는 `적용`이 남기는 ~/PhotoRenamer/완료폴더.json을 본다.
필요한 단계(기본: 시간장소, 인물, 상황)가 모두 기록된 폴더만 복사한다.
실제 업로드는 구글 드라이브 데스크톱 앱이 알아서 한다.

- 원본은 절대 지우거나 바꾸지 않는다 (복사만).
- 대상에 같은 이름·같은 크기 파일이 있으면 건너뛴다 → 중간에 끊겨도 다시 실행하면 이어서 한다.
- 같은 이름인데 크기가 다른 파일은 덮어쓰지 않고 '충돌'로 알린다.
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

from .planner import load_done

DEFAULT_STAGES = ("시간장소", "인물", "상황")


@dataclass
class FolderJob:
    src: Path
    dst: Path
    files: list[Path] = field(default_factory=list)


def ready_folders(done: dict, stages: tuple[str, ...]) -> list[Path]:
    """필요한 단계가 모두 기록된 폴더 (경로 순)."""
    return sorted(Path(f) for f, rec in done.items() if all(s in rec for s in stages))


def dest_for(folder: Path, target: Path, base: Path | None) -> Path:
    """기준 폴더가 있으면 그 아래 구조를 유지, 없으면 폴더 이름만 사용."""
    if base is not None:
        try:
            return target / folder.relative_to(base)
        except ValueError:
            pass
    return target / folder.name


def plan_upload(done_path: Path, target: Path, base: Path | None = None,
                stages: tuple[str, ...] = DEFAULT_STAGES) -> list[FolderJob]:
    jobs = []
    for folder in ready_folders(load_done(done_path), stages):
        if not folder.is_dir():
            continue
        files = sorted(p for p in folder.iterdir() if p.is_file() and not p.name.endswith(".part"))
        jobs.append(FolderJob(folder, dest_for(folder, target, base), files))
    return jobs


def _copy_one(src: Path, dst: Path) -> str:
    if dst.exists():
        return "있음" if dst.stat().st_size == src.stat().st_size else "충돌"
    tmp = dst.with_name(dst.name + ".part")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    return "복사"


def run_upload(jobs: list[FolderJob], log_path: Path | None = None,
               progress: Callable[[str, int, int], None] | None = None) -> dict:
    stats = {"복사": 0, "있음": 0, "충돌": 0, "오류": 0, "폴더": 0}
    conflicts: list[str] = []
    total = sum(len(j.files) for j in jobs)
    i = 0
    for job in jobs:
        job.dst.mkdir(parents=True, exist_ok=True)
        ok = True
        for f in job.files:
            i += 1
            try:
                r = _copy_one(f, job.dst / f.name)
            except OSError as e:
                r = "오류"
                conflicts.append(f"{f} (오류: {e})")
            stats[r] += 1
            if r == "충돌":
                conflicts.append(str(job.dst / f.name))
            if r in ("충돌", "오류"):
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
    data[str(job.src)] = {"대상": str(job.dst), "파일수": len(job.files),
                          "시각": datetime.now().isoformat(timespec="seconds")}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = log_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, log_path)
