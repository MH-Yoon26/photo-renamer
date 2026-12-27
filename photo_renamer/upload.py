r"""이름 정리가 끝난 폴더를 구글 드라이브(Google Drive for desktop의 G: 드라이브)로 복사.

드라이브 구조 (구글 드라이브 정리와 합의, 2026-12-12):
    내 드라이브\미디어\<연도>\<날짜>_<장소>\   예: 미디어\2003\2003-05-03_안면도\
    장소를 모르면 미디어\<연도>\<날짜>\, 날짜도 모르면 미디어\날짜 미상\
사진과 동영상을 한 폴더에. 날짜·장소는 적용 때 기록된 파일정보 색인(FileIndex)에서 읽고,
색인에 없으면 파일명 앞의 날짜(YYYY-MM-DD_...)만 쓴다. 폴더는 이 명령이 만든다.

완료 여부는 `적용`이 남기는 ~/PhotoRenamer/완료폴더.json을 본다.
필요한 단계(기본: 시간장소)가 기록된 폴더만 복사한다. 인물·상황은 나중에 G:의 파일 이름에 덧붙인다.
실제 업로드는 구글 드라이브 데스크톱 앱이 알아서 한다.

- 원본은 절대 지우거나 바꾸지 않는다 (복사만).
- 중복 건너뛰기는 **내용**으로 한다: 올린 파일마다 SHA-256을 ~/PhotoRenamer/업로드해시.json에
  기록하고, 내용이 같은 파일은 이름·연도가 달라도 건너뛴다. 같은 사진이 하드와 기존 드라이브에서
  서로 다른 이름(폴더 이름 보정, 카메라 시계 오류 등)으로 와도 한 번만 올라간다.
- 대상 연도 폴더에 같은 이름(끝의 " (2)" 번호 무시)·같은 크기 파일이 있어도 건너뛴다
  (기록 저장 전에 끊긴 경우 이어하기용).
- 같은 이름인데 크기가 다르면 다른 사진이므로 덮어쓰지 않고 " (2)" 같은 번호를 붙여 복사한다.
- 복사는 임시 이름(.part)으로 한 뒤 바꿔서, 반쯤 복사된 파일이 올라가지 않게 한다.
- `--원본삭제`를 주면, G:에 같은 크기로 복사된 것이 확인된 파일(또는 같은 내용이 이미 올라가 있는
  파일)만 원본을 휴지통으로 보낸다. 빈 폴더도 지운다.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .dedupe import to_trash as trash  # noqa: F401 (cli에서 사용)
from . import safe_replace
from .file_index import FileIndex
from .metadata import MEDIA_EXTS
from .naming import OUR_NAME, clean_part, strip_counter, with_counter
from .planner import load_done

# Yoon 결정 (2026-12-12): 시간장소만 끝나도 바로 올림. 인물·상황은 나중에 G:의 파일 이름에 덧붙임.
DEFAULT_STAGES = ("시간장소",)
UNDATED = "날짜 미상"
SIDECAR_EXTS = {".xmp", ".aae"}
# 윈도우·맥이 폴더마다 만드는 파일: 올리지도, 하나하나 지우지도 않음 (폴더 정리 때만 함께 치움)
JUNK_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}


def upload_files(folder: Path) -> list[Path]:
    """올릴 파일: 사진·동영상과 그 짝 파일(.xmp/.aae)만."""
    files = [p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")]
    media = [p for p in files if p.suffix.lower() in MEDIA_EXTS]
    stems = {p.stem.lower() for p in media} | {p.name.lower() for p in media}
    side = [p for p in files if p.suffix.lower() in SIDECAR_EXTS and p.stem.lower() in stems]
    return sorted(media + side)


@dataclass
class FolderJob:
    src: Path
    dst: Path
    files: list[Path] = field(default_factory=list)
    keep_folder: bool = False
    dests: dict[Path, Path] = field(default_factory=dict)  # 파일 -> 대상 폴더
    infos: dict[Path, dict] = field(default_factory=dict)  # 파일 -> 파일정보 색인 값


def _inside(folder: Path, target: Path) -> bool:
    try:
        f, t = Path(os.path.abspath(folder)), Path(os.path.abspath(target))
    except OSError:
        return False
    norm = lambda p: os.path.normcase(str(p))  # noqa: E731
    return norm(f) == norm(t) or any(norm(p) == norm(t) for p in f.parents)


def ready_folders(done: dict, stages: tuple[str, ...]) -> list[Path]:
    """필요한 단계가 모두 기록된 폴더 (경로 순)."""
    return sorted(Path(f) for f, rec in done.items() if all(s in rec for s in stages))


def folder_for(name: str, info: dict | None) -> Path:
    r"""미디어 아래 상대 경로: 연도\날짜[_장소] 또는 날짜 미상."""
    date = ""
    if info and info.get("taken"):
        date = info["taken"][:10]
    else:
        stem = strip_counter(Path(name).stem)
        if OUR_NAME.match(stem):
            date = stem[:10]
    if not date:
        return Path(UNDATED)
    place = clean_part(info.get("place", "")) if info else ""
    return Path(date[:4]) / (f"{date}_{place}" if place else date)


def _lookup(index: FileIndex | None, f: Path, siblings: list[Path]) -> dict | None:
    if index is None:
        return None
    info = index.get(f)
    if info is None:  # 짝 파일(.xmp, .aae 등)은 같은 이름의 사진을 따라간다
        for s in siblings:
            if s != f and s.stem == f.stem and (info := index.get(s)):
                break
    return info


def plan_upload(done_path: Path, target: Path, stages: tuple[str, ...] = DEFAULT_STAGES,
                keep_folders: bool = False, index_path: Path | None = None) -> list[FolderJob]:
    r"""target = 미디어 폴더. 파일은 target\연도\날짜_장소\ 로
    (keep_folders면 그 안에 원래 폴더 이름을 한 단계 더)."""
    index = FileIndex(index_path) if index_path is not None and index_path.exists() else None
    jobs = []
    try:
        for folder in ready_folders(load_done(done_path), stages):
            if not folder.is_dir() or _inside(folder, target):
                continue  # 이미 드라이브(대상) 안에 있는 폴더는 원본이 아님 -> 절대 다시 올리거나 지우지 않음
            files = upload_files(folder)
            job = FolderJob(folder, target, files, keep_folders)
            for f in files:
                info = _lookup(index, f, files)
                if info is not None and index.get(f) is not None:
                    job.infos[f] = info
                d = target / folder_for(f.name, info)
                job.dests[f] = d / folder.name if keep_folders else d
            jobs.append(job)
    finally:
        if index is not None:
            index.close()
    return jobs


def dest_dir(job: FolderJob, f: Path) -> Path:
    if f in job.dests:
        return job.dests[f]
    d = job.dst / folder_for(f.name, None)
    return d / job.src.name if job.keep_folder else d


def _listing(dst_dir: Path, cache: dict) -> dict[str, int]:
    """대상 폴더의 {파일명: 크기}. 연도 폴더에 수천 개가 있으니 한 번만 읽어 둔다."""
    if dst_dir not in cache:
        cache[dst_dir] = ({p.name: p.stat().st_size for p in dst_dir.iterdir()
                           if p.is_file() and not p.name.endswith(".part")}
                          if dst_dir.exists() else {})
    return cache[dst_dir]


def file_hash(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def load_hashes(path: Path | None) -> dict[str, str]:
    """{sha256: 올린 위치}"""
    if path is None:
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8")
    safe_replace.replace(tmp, path)


def _copy_one(src: Path, dst_dir: Path, cache: dict, hashes: dict[str, str]) -> tuple[str, str]:
    """('복사' 또는 '중복', 내용 해시)."""
    digest = file_hash(src)
    size = src.stat().st_size
    if _uploaded_copy(hashes, digest, size):  # 기록만 있고 G:에서 사라졌으면 다시 복사
        return "중복", digest
    base = strip_counter(src.stem)
    existing = _listing(dst_dir, cache)
    for name, sz in existing.items():
        p = Path(name)
        if (strip_counter(p.stem) == base and p.suffix.lower() == src.suffix.lower() and sz == size
                and file_hash(dst_dir / name) == digest):  # 연사처럼 이름·크기만 같은 다른 사진 구별
            hashes[digest] = str(dst_dir / name)
            return "중복", digest
    dst_dir.mkdir(parents=True, exist_ok=True)
    n = 1
    while (name := with_counter(base, n) + src.suffix) in existing:
        n += 1
    dst = dst_dir / name
    tmp = dst.with_name(dst.name + ".part")
    shutil.copy2(src, tmp)
    safe_replace.replace(tmp, dst)
    existing[name] = size
    hashes[digest] = str(dst)
    return "복사", digest


def _uploaded_copy(hashes: dict[str, str], digest: str, size: int) -> bool:
    """이 내용이 G:에 실제로 같은 크기로 있는지."""
    dst = hashes.get(digest)
    if not dst:
        return False
    try:
        return Path(dst).stat().st_size == size
    except OSError:
        return False


def _remove_empty_dirs(root: Path, delete: Callable[[Path], None]) -> None:
    """root 아래(자신 포함)에서 비었거나 desktop.ini 같은 시스템 파일만 남은 폴더 지우기.
    사진·동영상이나 다른 파일이 하나라도 있으면 그대로 둔다."""
    dirs = sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True)
    for d in dirs + [root]:
        try:
            items = list(d.iterdir())
            if any(p.is_dir() or p.name.lower() not in JUNK_NAMES for p in items):
                continue
            for p in items:
                delete(p)
            try:
                d.rmdir()
            except PermissionError:  # 읽기 전용으로 표시된 폴더는 윈도우가 지우지 못하게 함
                os.chmod(d, 0o700)
                d.rmdir()
        except OSError as e:
            print(f"빈 폴더를 지우지 못함: {d} ({e})")


def run_upload(jobs: list[FolderJob], log_path: Path | None = None,
               progress: Callable[[str, int, int], None] | None = None,
               hash_path: Path | None = None,
               delete_source: Callable[[Path], None] | None = None,
               index_path: Path | None = None) -> dict:
    """index_path가 있으면 복사한 G: 경로도 파일정보 색인에 추가 (원본 항목은 그대로 둠)."""
    stats = {"복사": 0, "중복": 0, "오류": 0, "폴더": 0, "원본삭제": 0}
    conflicts: list[str] = []
    total = sum(len(j.files) for j in jobs)
    cache: dict = {}
    hashes = load_hashes(hash_path)
    index = FileIndex(index_path) if index_path is not None else None
    try:
        _run(jobs, log_path, progress, hash_path, delete_source, index, stats, conflicts, total, cache, hashes)
    finally:
        if index is not None:
            index.close()
    stats["문제파일"] = conflicts
    return stats


def _run(jobs, log_path, progress, hash_path, delete_source, index, stats, conflicts, total, cache, hashes):
    i = 0
    for job in jobs:
        ok = True
        for f in job.files:
            i += 1
            try:
                r, digest = _copy_one(f, dest_dir(job, f), cache, hashes)
            except OSError as e:
                r = "오류"
                conflicts.append(f"{f} (오류: {e})")
            stats[r] += 1
            if r == "복사" and index is not None and f in job.infos:
                info = {k: v for k, v in job.infos[f].items() if k != "path"}
                index.upsert(hashes[digest], **info)  # G: 경로 추가 (원본 항목은 그대로)
            if r == "오류":
                ok = False
            elif delete_source:
                try:
                    if _uploaded_copy(hashes, digest, f.stat().st_size):
                        delete_source(f)
                        stats["원본삭제"] += 1
                except OSError as e:
                    conflicts.append(f"{f} (원본 삭제 실패: {e})")
            if progress:
                progress("업로드 복사", i, total)
        if hash_path is not None:
            _save_json(hash_path, hashes)
        if delete_source:
            _remove_empty_dirs(job.src, delete_source)
        if ok:
            stats["폴더"] += 1
            if log_path:
                _record(log_path, job)
        if index is not None:
            index.commit()
    if delete_source:  # 하위 폴더가 나중에 정리된 경우를 위해 깊은 폴더부터 한 번 더
        for job in sorted(jobs, key=lambda j: len(j.src.parts), reverse=True):
            if job.src.exists():
                _remove_empty_dirs(job.src, delete_source)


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
    safe_replace.replace(tmp, log_path)
