"""이미 작업한 사진 알아보기 (중복 검사).

판정 기준 (둘 중 하나면 중복)
  1. 내용이 똑같음: 파일 크기 + SHA-256 해시가 같음
  2. 이름과 촬영정보가 같음: 원래 파일명(또는 정리된 파일명)이 같고,
     EXIF 촬영시각(초 단위)·카메라 모델·가로세로 크기가 모두 같음
     (편집하거나 메타데이터만 바뀐 사본도 잡기 위해)

작업한 파일의 지문은 적용할 때 파일정보 색인에 기록된다.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from .file_index import FileIndex
from .metadata import PHOTO_EXTS

_CHUNK = 1 << 20


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def meta_key(path: Path) -> str:
    """사진의 '촬영시각|카메라|크기'. 촬영시각이 없으면 빈 문자열(비교 안 함)."""
    if path.suffix.lower() not in PHOTO_EXTS:
        return ""
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            dto = exif.get_ifd(0x8769).get(36867) if exif else None
            if not dto:
                return ""
            model = str(exif.get(272) or "").strip().strip("\x00")
            return f"{str(dto).strip()}|{model}|{im.width}x{im.height}"
    except Exception:
        return ""


def fingerprint(path: Path) -> dict[str, str]:
    return {"size": str(path.stat().st_size), "sha256": sha256(path), "meta": meta_key(path)}


@dataclass
class Duplicate:
    path: Path
    same_as: str  # 이미 작업한 파일 경로 (또는 같은 폴더 안 다른 사본)
    reason: str   # "내용 동일" | "이름·촬영정보 동일" | "작업 폴더 안 사본"


def find_duplicates(files: list[Path], idx: FileIndex) -> list[Duplicate]:
    out: list[Duplicate] = []
    seen: dict[tuple[str, str], Path] = {}
    for p in files:
        try:
            fp = fingerprint(p)
        except OSError:
            continue
        hit = idx.find_by_hash(fp["size"], fp["sha256"])
        if hit:
            out.append(Duplicate(p, hit, "내용 동일"))
            continue
        if fp["meta"]:
            hit = idx.find_by_meta(fp["meta"], p.name)
            if hit:
                out.append(Duplicate(p, hit, "이름·촬영정보 동일"))
                continue
        k = (fp["size"], fp["sha256"])
        if k in seen:
            out.append(Duplicate(p, str(seen[k]), "작업 폴더 안 사본"))
        else:
            seen[k] = p
    return out


def to_trash(path: Path) -> None:
    """휴지통으로 보내기 (영구 삭제 아님)."""
    from send2trash import send2trash

    send2trash(os.fspath(path))
