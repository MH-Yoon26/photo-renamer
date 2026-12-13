"""파일정보 색인: 최종 파일 경로 -> 촬영시간, 장소, 인물, 상황.

파일명만으로는 "장소"와 "인물"을 확실히 구분할 수 없으므로(장소가 없고 인물이
한 명이면 둘 다 세 번째 칸), 다른 기능(예: 구글 드라이브 업로드)은 이 색인을
읽는다. 이름이 바뀔 때마다 경로를 따라 옮겨지고, 2~3단계에서 인물·상황이
채워진다.

위치: ~/PhotoRenamer/파일정보.sqlite3
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path

FIELDS = ("taken", "place", "people", "situation", "orig_name", "size", "sha256", "meta", "face_people")
_EXTRA = ("orig_name", "size", "sha256", "meta", "face_people")


def _key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


class FileIndex:
    def __init__(self, db_path: Path):
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS files ("
            " key TEXT PRIMARY KEY, path TEXT, taken TEXT, place TEXT,"
            " people TEXT, situation TEXT, updated TEXT)"
        )
        have = {r[1] for r in self._db.execute("PRAGMA table_info(files)")}
        for col in _EXTRA:  # 중복 검사용 지문 (나중에 추가된 칸)
            if col not in have:
                self._db.execute(f"ALTER TABLE files ADD COLUMN {col} TEXT DEFAULT ''")
        self._db.execute("CREATE INDEX IF NOT EXISTS ix_hash ON files(size, sha256)")
        self._db.execute("CREATE INDEX IF NOT EXISTS ix_meta ON files(meta)")

    def get(self, path: Path | str) -> dict | None:
        """{"path", "taken"(YYYY-MM-DD HH:MM:SS), "place", "people"(쉼표 구분), "situation",
        "orig_name", "size", "sha256", "meta"} 또는 None"""
        row = self._db.execute(
            f"SELECT path, {', '.join(FIELDS)} FROM files WHERE key=?", (_key(path),)
        ).fetchone()
        if row is None:
            return None
        return dict(zip(("path",) + FIELDS, row))

    def upsert(self, path: Path | str, **fields: str) -> None:
        cur = self.get(path) or {}
        vals = {f: fields.get(f, cur.get(f, "")) or "" for f in FIELDS}
        cols = ("key", "path") + FIELDS + ("updated",)
        self._db.execute(
            f"INSERT OR REPLACE INTO files ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            (_key(path), str(path), *(vals[f] for f in FIELDS), datetime.now().isoformat(timespec="seconds")),
        )

    def move(self, old: Path | str, new: Path | str) -> None:
        info = self.get(old)
        if info is None:
            return
        self._db.execute("DELETE FROM files WHERE key=?", (_key(old),))
        info.pop("path")
        self.upsert(new, **info)

    def find_by_hash(self, size: str, sha256: str) -> str | None:
        row = self._db.execute(
            "SELECT path FROM files WHERE size=? AND sha256=? LIMIT 1", (size, sha256)
        ).fetchone()
        return row[0] if row else None

    def find_by_meta(self, meta: str, name: str) -> str | None:
        """같은 촬영정보이면서 원래 이름 또는 현재 이름이 같은 파일"""
        if not meta:
            return None
        for path, orig in self._db.execute("SELECT path, orig_name FROM files WHERE meta=?", (meta,)):
            if name.lower() in {(orig or "").lower(), Path(path).name.lower()}:
                return path
        return None

    def commit(self) -> None:
        self._db.commit()

    def close(self) -> None:
        self._db.commit()
        self._db.close()
