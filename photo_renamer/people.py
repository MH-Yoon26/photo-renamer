"""2단계: 얼굴 등록과 인물 인식.

등록: 얼굴등록 폴더의 사진 파일명에 왼쪽부터 순서대로 이름을 적는다.
      예) IMG_0087_민형,경미,수하.JPG / SV300015_수하_민형.JPG / 민형(왼쪽)_경미(오른쪽).jpg
      사진에서 가장 크게 나온 얼굴 N개(N=이름 수)를 왼쪽부터 짝짓는다.
      뒤쪽의 작은 얼굴은 무시한다. 얼굴이 이름보다 적으면 건너뛰고 알려준다.
인식: 등록된 가족만 이름을 붙이고, 모르는 얼굴은 무시한다.
      - 생일 이전 사진에는 그 사람이 나올 수 없다.
      - 비슷한 시기에 찍은 등록 사진을 더 믿는다 (아이 얼굴은 자라면서 바뀜).
얼굴 분석 결과는 파일 내용(SHA-256)별로 저장해서 다시 계산하지 않는다.
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable

import numpy as np

from .dedupe import sha256
from .faces import Face, FaceEngine
from .metadata import PHOTO_EXTS, read_media

MATCH_THRESHOLD = 0.38     # 같은 사람으로 볼 최소 유사도 (ArcFace 코사인)
MIN_FACE = 30              # 이보다 작은 얼굴(픽셀)은 인식하지 않음
KID_PENALTY_PER_YEAR = 0.03  # 생일이 있는 사람(아이): 등록 사진과 몇 년 떨어질수록 감점
ADULT_PENALTY_PER_YEAR = 0.004
MAX_PENALTY = 0.15


# ------------------------------------------------------------------ 얼굴 캐시
class FaceCache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.execute("CREATE TABLE IF NOT EXISTS faces (sha TEXT PRIMARY KEY, data TEXT)")

    def get(self, sha: str) -> list[Face] | None:
        row = self._db.execute("SELECT data FROM faces WHERE sha=?", (sha,)).fetchone()
        if row is None:
            return None
        return [Face(np.array(d["box"], np.float32), np.array(d["kps"], np.float32), d["score"],
                     np.array(d["emb"], np.float32)) for d in json.loads(row[0])]

    def put(self, sha: str, faces: list[Face]) -> None:
        data = [{"box": f.box.round(1).tolist(), "kps": f.kps.round(1).tolist(), "score": round(f.score, 3),
                 "emb": f.emb.round(5).tolist()} for f in faces if f.emb is not None]
        self._db.execute("INSERT OR REPLACE INTO faces VALUES (?, ?)", (sha, json.dumps(data)))

    def commit(self):
        self._db.commit()

    def close(self):
        self._db.commit()
        self._db.close()


def faces_for(path: Path, engine: FaceEngine | None, cache: FaceCache) -> tuple[list[Face], bool]:
    """(얼굴 목록, 새로 계산했는지)"""
    try:
        sha = sha256(path)
    except OSError:
        return [], False
    got = cache.get(sha)
    if got is not None:
        return got, False
    if engine is None:
        return [], False
    faces = engine.analyze(path, min_size=20)
    cache.put(sha, faces)
    return faces, True


# ------------------------------------------------------------------ 등록
@dataclass
class Ref:
    name: str
    emb: np.ndarray
    day: date | None
    source: str


@dataclass
class Gallery:
    refs: list[Ref] = field(default_factory=list)
    births: dict[str, date] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    new_files: int = 0

    @property
    def names(self) -> list[str]:
        return sorted({r.name for r in self.refs})


_SPLIT = re.compile(r"[_,\s，、&+]+")
_POS = re.compile(r"\((?:왼쪽|오른쪽|가운데|중간|좌|우|left|right|center)\)", re.I)


_NOTE = re.compile(r"[(（][^)）]*[)）]")
_HANGUL = re.compile(r"[가-힣]")


def name_slots(stem: str, known: set[str], aliases: dict[str, str]) -> list[str | None]:
    """등록 사진 파일명의 사람 자리를 왼쪽부터. 가족이 아닌 사람(예: 도영(베이비시터))은 None.

    가족이 아닌 사람도 자리를 차지해야 얼굴과 이름 순서가 어긋나지 않는다.
    카메라 번호(DSCF3853, IMG_0087)처럼 한글이 없는 조각은 사람으로 보지 않는다.
    """
    stem = _NOTE.sub("", _POS.sub("", stem))
    out: list[str | None] = []
    for tok in _SPLIT.split(stem):
        tok = tok.strip()
        if not tok:
            continue
        name = aliases.get(tok, tok)
        if name not in known:  # "수하2", "수하(2)" 처럼 번호가 붙은 이름
            bare = re.sub(r"\d+$", "", tok)
            name = aliases.get(bare, bare)
        if name in known:
            out.append(name)
        elif _HANGUL.search(tok):
            out.append(None)
    return out


def names_in_filename(stem: str, known: set[str], aliases: dict[str, str]) -> list[str]:
    return [n for n in name_slots(stem, known, aliases) if n]


def parse_birth(text: str) -> date | None:
    """2005-04-19, 2005-04, 2005, 05년 같은 생일. 연도만 알면 그해 1월 1일로."""
    m = re.match(r"^\s*(\d{4}|\d{2})(?:년)?(?:[-./\s]*(\d{1,2})(?:월)?)?(?:[-./\s]*(\d{1,2})(?:일)?)?\s*(?:생)?\s*$", text)
    if not m:
        return None
    y = int(m.group(1))
    if y < 100:
        y += 2000 if y <= date.today().year % 100 else 1900
    try:
        return date(y, int(m.group(2) or 1), int(m.group(3) or 1))
    except ValueError:
        return None


def load_births(family_csv: Path) -> dict[str, date]:
    out: dict[str, date] = {}
    if not family_csv.exists():
        return out
    with open(family_csv, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            b = (row.get("생일") or "").strip()
            if b:
                d = parse_birth(b)
                if d:
                    out[row["이름"].strip()] = d
    return out


def build_gallery(register_dir: Path, engine: FaceEngine | None, cache: FaceCache,
                  known: set[str], aliases: dict[str, str], births: dict[str, date]) -> Gallery:
    g = Gallery(births=dict(births))
    if not register_dir.is_dir():
        g.problems.append(f"얼굴등록 폴더가 없어요: {register_dir}")
        return g
    for p in sorted(register_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in PHOTO_EXTS:
            continue
        names = name_slots(p.stem, known, aliases)
        # 사람별 하위 폴더 방식: 얼등록\수하\아무이름.jpg
        if not any(names) and p.parent != register_dir:
            n = aliases.get(p.parent.name, p.parent.name)
            if n in known:
                names = [n]
        if not any(names):
            g.problems.append(f"{p.name}: 파일명에서 가족 이름을 찾지 못했어요")
            continue
        faces, new = faces_for(p, engine, cache)
        g.new_files += int(new)
        faces = [f for f in faces if f.size >= MIN_FACE]
        if len(faces) < len(names):
            g.problems.append(f"{p.name}: 이름은 {len(names)}명인데 얼굴은 {len(faces)}개만 찾았어요")
            continue
        chosen = sorted(sorted(faces, key=lambda f: -f.size)[:len(names)], key=lambda f: f.cx)
        info = read_media(p)
        day = info.taken_at.date() if info and info.taken_at and info.time_source in ("exif", "video", "filename") else None
        for name, f in zip(names, chosen):
            if name is None:  # 가족이 아닌 사람 자리
                continue
            g.refs.append(Ref(name, f.emb, day, p.name))
    cache.commit()
    g.problems += check_swapped(g.refs)
    return g


def check_swapped(refs: list[Ref], margin: float = 0.1) -> list[str]:
    """이름 순서가 뒤바뀐 듯한 등록 사진 찾기.

    등록 얼굴이 다른 사진의 같은 이름 얼굴보다 다른 사람 얼굴과 훨씬 더 닮았으면 알려 준다.
    (순서가 바뀐 사진 몇 장 때문에 수하가 경미·경림으로 붙은 적이 있음)
    """
    out = []
    for r in refs:
        same = [float(r.emb @ o.emb) for o in refs if o.source != r.source and o.name == r.name]
        other = [(float(r.emb @ o.emb), o.name) for o in refs if o.source != r.source and o.name != r.name]
        if not other:
            continue
        score, name = max(other)
        if score >= MATCH_THRESHOLD and score > max(same, default=0.0) + margin:
            out.append(f"{r.source}: '{r.name}'(으)로 등록된 얼굴이 '{name}'와(과) 더 닮았어요. "
                       f"파일 이름의 왼쪽→오른쪽 순서를 확인해 주세요")
    return out


# ------------------------------------------------------------------ 인식
def _penalty(name: str, ref_day: date | None, photo_day: date | None, births: dict[str, date]) -> float:
    if ref_day is None or photo_day is None:
        return 0.0
    years = abs((photo_day - ref_day).days) / 365.25
    per = KID_PENALTY_PER_YEAR if name in births else ADULT_PENALTY_PER_YEAR
    return min(MAX_PENALTY, years * per)


def recognize(faces: list[Face], photo_day: date | None, g: Gallery,
              threshold: float = MATCH_THRESHOLD) -> list[tuple[str, float, Face]]:
    """[(이름, 점수, 얼굴)] 왼쪽부터. 한 사진에서 한 사람은 한 번만."""
    faces = [f for f in faces if f.size >= MIN_FACE and f.emb is not None]
    if not faces or not g.refs:
        return []
    pairs = []
    for fi, f in enumerate(faces):
        best: dict[str, float] = {}
        for r in g.refs:
            b = g.births.get(r.name)
            if b and photo_day and photo_day < b:
                continue  # 태어나기 전 사진
            s = float(f.emb @ r.emb) - _penalty(r.name, r.day, photo_day, g.births)
            if s > best.get(r.name, -1):
                best[r.name] = s
        for name, s in best.items():
            if s >= threshold:
                pairs.append((s, fi, name))
    pairs.sort(reverse=True)
    used_f, used_n, out = set(), set(), []
    for s, fi, name in pairs:
        if fi in used_f or name in used_n:
            continue
        used_f.add(fi); used_n.add(name)
        out.append((name, s, faces[fi]))
    return sorted(out, key=lambda t: t[2].cx)


def people_in(path: Path, photo_day: date | None, engine: FaceEngine | None, cache: FaceCache,
              g: Gallery) -> list[str]:
    faces, _ = faces_for(path, engine, cache)
    return [n for n, _, _ in recognize(faces, photo_day, g)]


def merge_people(existing: list[str], found: list[str], order: list[str] | None = None) -> list[str]:
    """중복 없이 합치고, order(가족.csv 순서)가 있으면 그 순서로 정렬 (사진마다 같은 순서)."""
    names = list(dict.fromkeys([*existing, *found]))
    if order:
        rank = {n: i for i, n in enumerate(order)}
        names.sort(key=lambda n: rank.get(n, len(rank)))
    return names


def load_family_order(family_csv: Path) -> list[str]:
    if not family_csv.exists():
        return []
    with open(family_csv, newline="", encoding="utf-8-sig") as f:
        return [row["이름"].strip() for row in csv.DictReader(f) if (row.get("이름") or "").strip()]


# ------------------------------------------------------------------ 이름 바꾸기 계획
def build_people_plan(root: Path, engine: FaceEngine | None, cache: FaceCache, g: Gallery,
                      index, progress: Callable[[str, int, int], None] | None = None,
                      order: list[str] | None = None, redo: bool = False):
    """폴더 안 사진에 인물을 덧붙이는 이름 변경 계획 (PlanRow 목록).

    지난번 얼굴 인식으로 붙인 이름(색인의 face_people)은 이번 결과로 바꾸고,
    폴더 이름에서 온 이름은 그대로 둔다. 예전 버전으로 붙여 face_people 기록이 없는
    파일은 redo=True일 때 등록된 사람 이름을 모두 얼굴 인식 결과로 보고 다시 정한다.
    """
    registered = {r.name for r in g.refs}
    from .naming import build_stem, strip_counter
    from .planner import PlanRow, iter_media, resolve_names

    files = list(iter_media(root))
    rows = []
    for i, p in enumerate(files, 1):
        info = index.get(p) if index is not None else None
        if info and info.get("taken"):
            try:
                taken = datetime.strptime(info["taken"], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                taken = None
        else:
            taken = None
        if taken is None:
            m = read_media(p)
            # 스캔 사진처럼 촬영시간을 모르는 것으로 기록된 파일에는 파일 수정시간을 쓰지 않는다
            if m and (info is None or m.time_source in ("exif", "video", "filename")):
                taken = m.taken_at
        existing = [n for n in (info or {}).get("people", "").split(",") if n]
        is_photo = p.suffix.lower() in PHOTO_EXTS
        found: list[str] = []
        rejected: list[str] = []
        if is_photo:
            found = people_in(p, taken.date() if taken else None, engine, cache, g)
            prev = (info or {}).get("face_people", "")
            # "!경미" = 사람이 고쳐서 뺀 이름 -> 얼굴이 비슷해도 다시 붙이지 않음
            rejected = [n[1:] for n in prev.split(",") if n.startswith("!")]
            found = [n for n in found if n not in rejected]
            if prev:
                existing = [n for n in existing if n not in prev.split(",")]
            elif redo:
                existing = [n for n in existing if n not in registered]
        people = merge_people(existing, found, order)
        ext = p.suffix.lower().replace(".jpeg", ".jpg")
        if info and taken:
            stem = build_stem(taken, info.get("place", ""), people, info.get("situation", ""))
        else:  # 색인에 없는 파일: 지금 이름 뒤에 새 인물만 붙임
            stem = strip_counter(p.stem)
            old = [n for n in (info or {}).get("people", "").split(",") if n]
            if old:  # 지난번에 뒤에 붙인 이름은 떼고 새로 붙임
                stem = stem.removesuffix("_" + "-".join(old))
            new = [n for n in (people if info else merge_people([], found, order)) if n not in stem]
            if new:
                stem = f"{stem}_{'-'.join(new)}"
        rows.append(PlanRow(src=p, new_name=stem + ext, status="",
                            taken=taken.strftime("%Y-%m-%d %H:%M:%S") if taken else "",
                            time_source="색인" if info else "", place=(info or {}).get("place", ""),
                            people=",".join(people), situation=(info or {}).get("situation", ""),
                            face_people=",".join(found + [f"!{n}" for n in rejected]) or "-" if is_photo else ""))
        if progress and (i % 20 == 0 or i == len(files)):
            progress("얼굴 인식", i, len(files))
        if i % 200 == 0:
            cache.commit()
    cache.commit()
    return resolve_names(rows)


def build_fix_plan(root: Path, index, remove: str, add: str = "", order: list[str] | None = None):
    """잘못 붙은 이름 바로잡기: root 안에서 remove가 붙은 파일의 이름을 add로 바꾸거나(빈칸이면) 뺀다.

    예) 세형 친구집 사진에서 경미로 인식된 사람이 실제로는 은주 -> remove="경미", add="은주"
    """
    from .naming import build_stem
    from .planner import PlanRow, iter_media, resolve_names

    rows = []
    for p in iter_media(root):
        info = index.get(p)
        if not info or not info.get("taken"):
            continue
        people = [n for n in info.get("people", "").split(",") if n]
        if remove not in people:
            continue
        try:
            taken = datetime.strptime(info["taken"], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        people = merge_people([n for n in people if n != remove], [add] if add else [], order)
        face = [n for n in info.get("face_people", "").split(",") if n and n not in ("-", remove)]
        face.append(f"!{remove}")  # 다음 인식 때 다시 붙지 않게
        ext = p.suffix.lower().replace(".jpeg", ".jpg")
        rows.append(PlanRow(src=p, new_name=build_stem(taken, info.get("place", ""), people,
                                                      info.get("situation", "")) + ext,
                            status="", taken=info["taken"], time_source="색인", place=info.get("place", ""),
                            people=",".join(people), situation=info.get("situation", ""),
                            face_people=",".join(face) or "-"))
    return resolve_names(rows)
