"""이름으로 사진·동영상 찾기.

파일정보 색인(파일정보.sqlite3)을 읽기만 해서 "수하", "수하 어린이집 2008년" 같은 말로 찾는다.
색인도 파일도 바꾸지 않는다. 동영상 얼굴 인식 결과(동영상인물.sqlite3)가 있으면 함께 쓴다.

찾는 말은 띄어쓰기로 나누고, 모두 맞는 것만 보여 준다.
  사람    수하 / 아빠(호칭표) / 윤민형(성을 붙여도 됨) / 수하랑
  시기    2008 / 2008년 5월 / 5월 / 2007~2009 / 2008-05-03 / 여름
  오늘    지난 해들의 오늘과 같은 월·일
  종류    동영상
  그 외   장소·상황·폴더 이름·파일 이름에 들어 있는 말 (연주회, 어린이집)
"""
from __future__ import annotations

import os
import re
import sqlite3
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from .metadata import media_kind

SEASONS = {"봄": {3, 4, 5}, "여름": {6, 7, 8}, "가을": {9, 10, 11}, "겨울": {12, 1, 2}}
VIDEO_WORDS = {"동영상", "영상", "비디오"}
IGNORE = {"사진", "사진들", "나온", "나오는", "찍은", "찾아줘", "보여줘", "전부", "모두", "모든", "나온거"}
_PARTICLE = re.compile(r"(?:이랑|하고|에서|이가|이의|이와|랑|과|와|이|가|은|는|을|를|의|도|에)$")
_YEAR = r"(?:19|20)\d{2}"
_RANGE = re.compile(rf"({_YEAR})년?[~\-]({_YEAR})년?(?:까지)?")
_ISO = re.compile(rf"({_YEAR})[-./](\d{{1,2}})(?:[-./](\d{{1,2}}))?")
_KOR = re.compile(rf"(?:({_YEAR}|\d{{2}})년(?:도)?)?(?:(\d{{1,2}})월)?(?:(\d{{1,2}})일)?")
_LEADING_YEAR = re.compile(rf"^({_YEAR})(?!\d)")


def norm(text: str) -> str:
    """띄어쓰기·대소문자·한글 자모 분리(맥에서 온 파일) 차이를 없앤다."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", text or "")).lower()


@dataclass
class Item:
    id: int
    path: str
    kind: str                 # "photo" | "video"
    taken: str                # "2008-05-03 14:30:00", 모르면 ""
    year: int | None
    month: int | None
    day: int | None
    people: list[str]
    place: str
    situation: str
    sha: str = ""
    size: str = ""
    label: str = ""           # 장소+상황 (공백 없음)
    hay: str = ""             # 글자로 찾을 내용 (공백 없음)

    @property
    def sort_key(self):
        # 날짜를 모르는 스캔 사진은 그해 맨 뒤, 연도도 모르면 맨 끝
        return (self.year or 9999, self.month or 13, self.taken, self.path)


# ------------------------------------------------------------------ 색인 읽기
def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)


def load_video_people(path: Path) -> dict[str, list[str]]:
    """동영상인물.sqlite3: {열쇠(SHA-256): [이름]}"""
    if not Path(path).exists():
        return {}
    db = _read_only(path)
    try:
        return {k: [n for n in names.split(",") if n] for k, names in db.execute("SELECT key, names FROM videos")}
    except sqlite3.OperationalError:
        return {}
    finally:
        db.close()


def _existing(paths: list[str]) -> set[str]:
    """실제로 있는 파일만. 파일마다 확인하지 않고 폴더 단위로 읽어서 9만 장도 빠르다."""
    by_dir: dict[str, list[str]] = {}
    for p in paths:
        by_dir.setdefault(os.path.dirname(p), []).append(p)
    out = set()
    for d, ps in by_dir.items():
        try:
            names = {os.path.normcase(n) for n in os.listdir(d)}
        except OSError:
            continue
        out.update(p for p in ps if os.path.normcase(os.path.basename(p)) in names)
    return out


def load_items(index_path: Path, video_people_path: Path | None = None) -> tuple[list[Item], int]:
    """(시기 순 목록, 색인에는 있지만 지금 파일이 없는 개수)

    업로드한 뒤에도 색인에는 옛 원본 경로가 남아 있으므로 지금 있는 파일만 쓰고,
    내용이 같은 파일은 하나만 남긴다.
    """
    if not Path(index_path).exists():
        return [], 0
    db = _read_only(index_path)
    try:
        have = {r[1] for r in db.execute("PRAGMA table_info(files)")}
        opt = [c if c in have else "''" for c in ("size", "sha256", "face_people")]
        rows = db.execute(f"SELECT path, taken, place, people, situation, {', '.join(opt)} "
                          "FROM files ORDER BY updated DESC").fetchall()
    finally:
        db.close()
    videos = load_video_people(video_people_path) if video_people_path else {}
    alive = _existing([r[0] for r in rows])
    items, seen, missing = [], set(), 0
    for path, taken, place, people, situation, size, sha, face_people in rows:
        kind = media_kind(Path(path))
        if kind is None:
            continue
        if path not in alive:
            missing += 1
            continue
        if sha:
            if (size, sha) in seen:
                continue
            seen.add((size, sha))
        names = [n for n in (people or "").split(",") if n]
        if kind == "video":
            removed = {n[1:] for n in (face_people or "").split(",") if n.startswith("!")}
            names += [n for n in videos.get(video_key(path, sha), []) if n not in names and n not in removed]
        name, folder = os.path.basename(path), os.path.basename(os.path.dirname(path))
        y = mo = d = None
        if m := re.match(r"(\d{4})-(\d{2})-(\d{2})", taken or ""):
            y, mo, d = map(int, m.groups())
        elif m := _LEADING_YEAR.match(name) or _LEADING_YEAR.match(folder):
            y = int(m.group(1))
        items.append(Item(0, path, kind, taken or "", y, mo, d, names, place or "", situation or "",
                          sha or "", size or "", norm(f"{place or ''}{situation or ''}"),
                          "\n".join(map(norm, (place, situation, folder, os.path.splitext(name)[0])))))
    items.sort(key=lambda i: i.sort_key)
    for n, it in enumerate(items):
        it.id = n
    return items, missing


def video_key(path: str, sha: str) -> str:
    return sha or "path:" + os.path.normcase(os.path.abspath(path))


# ------------------------------------------------------------------ 찾는 말 읽기
@dataclass
class Query:
    people: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    dates: list[tuple[str, object]] = field(default_factory=list)  # (보여 줄 말, 판정 함수)
    video: bool = False
    today: date | None = None  # "오늘"로 찾을 때 그 날짜
    phrase: str = ""  # "경림 집"처럼 사람 이름이 든 장소를 통째로 찾기 위한 말

    def matches(self, it: Item) -> bool:
        if self.video and it.kind != "video":
            return False
        if self.today and not (it.year and it.year < self.today.year
                               and (it.month, it.day) == (self.today.month, self.today.day)):
            return False
        if not all(ok(it) for _, ok in self.dates):
            return False
        if all(p in it.people for p in self.people) and all(t in it.hay for t in self.texts):
            return True
        return bool(self.phrase) and self.phrase in it.label

    def describe(self) -> list[dict]:
        return ([{"kind": "사람", "text": p} for p in self.people]
                + ([{"kind": "오늘", "text": f"과거의 오늘 ({self.today.month}월 {self.today.day}일)"}] if self.today else [])
                + [{"kind": "시기", "text": t} for t, _ in self.dates]
                + [{"kind": "내용", "text": t} for t in self.texts]
                + ([{"kind": "종류", "text": "동영상"}] if self.video else []))


def _date_term(tok: str):
    if tok in SEASONS:
        months = SEASONS[tok]
        return tok, lambda it: it.month in months
    if re.fullmatch(_YEAR, tok):
        tok += "년"
    if m := _RANGE.fullmatch(tok):
        a, b = sorted(map(int, m.groups()))
        return f"{a}~{b}년", lambda it: it.year is not None and a <= it.year <= b
    if m := _ISO.fullmatch(tok) or (tok and _KOR.fullmatch(tok)):
        y, mo, d = (int(g) if g else None for g in m.groups())
        if (mo and not 1 <= mo <= 12) or (d and not 1 <= d <= 31):
            return None
        if y is not None and y < 100:
            y += 2000 if y < 70 else 1900
        text = " ".join(f"{v}{u}" for v, u in ((y, "년"), (mo, "월"), (d, "일")) if v)
        return text, lambda it: ((y is None or it.year == y) and (mo is None or it.month == mo)
                                 and (d is None or it.day == d))
    return None


def _person(tok: str, names: dict[str, str], aliases: dict[str, str]) -> str | None:
    if tok in names:
        return names[tok]
    if tok in aliases:
        return aliases[tok]
    if len(tok) == 3 and tok[1:] in names:  # 윤민형 -> 민형 (명단에 '윤민형'이 있으면 위에서 끝남)
        return names[tok[1:]]
    return None


def parse_query(text: str, items: list[Item], people: set[str], aliases: dict[str, str] | None = None,
                today: date | None = None) -> Query:
    names = {norm(p): p for p in people}
    al = {norm(k): v for k, v in (aliases or {}).items()}
    q = Query()
    free: list[str] = []
    text = re.sub(r"\s*~\s*", "~", unicodedata.normalize("NFC", text or ""))
    for tok in map(norm, re.split(r"[\s,，、&+]+", text)):
        if not tok or tok in IGNORE:
            continue
        if tok in VIDEO_WORDS:
            q.video = True
            continue
        if tok == "오늘":
            q.today = today or date.today()
            continue
        bare = _PARTICLE.sub("", tok)
        if term := _date_term(tok) or _date_term(re.sub(r"(?:에|의)$", "", tok)):
            q.dates.append(term)
            continue
        free.append(tok)
        if person := _person(tok, names, al) or _person(bare, names, al):
            if person not in q.people:
                q.people.append(person)
            continue
        # "어린이집에서" -> 그대로는 어디에도 없으면 조사를 떼고 찾는다
        if bare and bare != tok and not any(tok in it.hay for it in items):
            tok = bare
        q.texts.append(tok)
    if len(free) > 1 and q.people:
        q.phrase = "".join(free)
    return q


def near_today(items: list[Item], q: Query) -> list[tuple[int, int, int]]:
    """오늘 찍은 것이 없을 때: 앞뒤로 가장 가까운 날 [(월, 일, 개수)]"""
    past = [it for it in items if it.day and it.year < q.today.year and replace(q, today=None).matches(it)]
    count = Counter((it.month, it.day) for it in past)

    def after(md):  # 오늘부터 며칠 뒤인지 (해를 넘어 이어짐, 2월 29일이 있는 2000년 기준)
        return (date(2000, *md) - date(2000, q.today.month, q.today.day)).days % 366

    days = sorted((md for md in count if after(md)), key=after)
    return [(*md, count[md]) for md in dict.fromkeys(days[-1:] + days[:1])]


def search(items: list[Item], q: Query) -> list[Item]:
    return [it for it in items if q.matches(it)]
