"""장소 직접 지정: GPS도 폴더 이름도 없어서 장소가 빈 사진에 장소를 넣는다.

  python -m photo_renamer 장소지정 "G:\\내 드라이브\\미디어\\2007\\2007-06-06" 을왕리

1. 폴더 안 사진의 파일정보 색인에 장소를 기록한다 (파일 이름은 아직 안 바꿈).
2. 폴더 이름이 날짜뿐이면(2007-06-06) 날짜_장소(2007-06-06_을왕리)로 바꾸고,
   색인과 완료폴더 기록의 경로도 함께 옮긴다.
그다음 `인물` 또는 `이름다시` 명령이 색인의 장소로 파일 이름을 다시 만든다.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import safe_replace
from .file_index import FileIndex
from .naming import clean_part
from .planner import iter_media, load_done

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def set_place(folder: Path, place: str, index_path: Path, done_path: Path | None = None,
              rename_folder: bool = True, overwrite: bool = False) -> dict:
    place = clean_part(place)
    if not place:
        raise ValueError("장소가 비어 있어요")
    files = list(iter_media(folder))
    idx = FileIndex(index_path)
    stats = {"장소기록": 0, "이미있음": 0, "색인없음": 0, "새폴더": ""}
    for p in files:
        info = idx.get(p)
        if info is None:
            stats["색인없음"] += 1
            idx.upsert(p, place=place)
            continue
        if info.get("place") and not overwrite:
            stats["이미있음"] += 1
            continue
        idx.upsert(p, place=place)
        stats["장소기록"] += 1
    idx.commit()

    if rename_folder and _DATE_ONLY.match(folder.name):
        new_folder = folder.with_name(f"{folder.name}_{place}")
        if not new_folder.exists():
            os.rename(folder, new_folder)
            for p in files:
                idx.move(p, new_folder / p.relative_to(folder))
            idx.commit()
            if done_path is not None:
                data = load_done(done_path)
                moved = {}
                for k, v in data.items():
                    kp = Path(k)
                    if kp == folder or folder in kp.parents:
                        k = str(new_folder / kp.relative_to(folder)) if kp != folder else str(new_folder)
                    moved[k] = v
                tmp = done_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(moved, ensure_ascii=False, indent=1), encoding="utf-8")
                safe_replace.replace(tmp, done_path)
            stats["새폴더"] = str(new_folder)
    idx.close()
    return stats
