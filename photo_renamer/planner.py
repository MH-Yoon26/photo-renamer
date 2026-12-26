"""폴더 스캔 -> 이름 변경 계획(미리보기) -> 적용 -> 되돌리기.

계획은 CSV(엑셀에서 열림)로 저장하고, 적용할 때마다 되돌리기 기록(JSONL)을
한 줄씩 즉시 저장해서 중간에 꺼져도 되돌릴 수 있게 한다.
"""
from __future__ import annotations

import csv
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable, Iterator

from . import safe_replace
from .file_index import FileIndex
from .folder_hints import FolderHint, parse_folder_name
from .metadata import MEDIA_EXTS, MediaInfo, read_media
from .naming import OUR_NAME, build_stem, strip_counter, with_counter

SIDECAR_EXTS = (".xmp", ".aae", ".XMP", ".AAE")
# 대소문자 구분 없이 비교. "output"은 Yoon님이 예전에 편집본만 모아 둔 폴더라 제외.
SKIP_DIRS = {"$recycle.bin", "system volume information", ".thumbnails", "@eadir", ".trash", "output"}

PLAN_FIELDS = ["원래경로", "새이름", "상태", "촬영시간", "시간출처", "카메라기록시간", "장소", "장소출처", "인물", "상황",
               "위도", "경도", "얼굴인물"]


@dataclass
class PlanRow:
    src: Path
    new_name: str
    status: str  # "변경" | "유지" | "오류"
    taken: str = ""
    time_source: str = ""
    place: str = ""
    lat: str = ""
    lon: str = ""
    place_source: str = ""
    people: str = ""
    situation: str = ""
    camera_time: str = ""
    face_people: str = ""  # 얼굴 인식으로 찾은 이름 ("-" = 찾았지만 없음). 다시 인식할 때 이것만 바꾼다
    sidecars: list[Path] = field(default_factory=list)


def iter_media(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith("."))
        for f in sorted(filenames):
            if f.startswith("."):
                continue
            p = Path(dirpath) / f
            if p.suffix.lower() in MEDIA_EXTS:
                yield p


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _sidecars(p: Path) -> list[Path]:
    """같은 이름의 짝 파일(.xmp/.aae). 대소문자 구분 없는 Windows에서도 중복 없이."""
    out: list[Path] = []
    for ext in SIDECAR_EXTS:
        for cand in (p.with_suffix(ext), Path(str(p) + ext)):
            if cand.exists() and not any(_same_file(cand, o) for o in out):
                out.append(cand)
    return out


@lru_cache(maxsize=4096)
def _hint(folder: Path, known: frozenset[str] = frozenset()) -> FolderHint:
    """폴더 이름 단서. 날짜 없는 하위 폴더(예: [070609-안면도]\세형)는
    가장 가까운 날짜 있는 상위 폴더의 단서를 물려받는다."""
    h = parse_folder_name(folder.name, known)
    if h.day is not None:
        return h
    for parent in list(folder.parents)[:3]:
        ph = parse_folder_name(parent.name, known)
        if ph.day is not None:
            return ph
    return h


def _apply_folder_dates(files: list[Path], infos: list[MediaInfo | None]) -> dict[Path, tuple[datetime, str]]:
    """폴더 이름 날짜와 카메라 날짜가 하루 넘게 다르면 폴더 날짜를 따른다.

    카메라 시계가 틀린 경우 폴더 전체가 같은 만큼 어긋나 있으므로, 가장 이른
    카메라 날짜를 폴더 날짜에 맞추는 '일 단위 이동'을 폴더 전체에 적용한다.
    (사진 사이의 순서와 시간 간격은 그대로 유지)
    """
    out: dict[Path, tuple[datetime, str]] = {}
    by_dir: dict[Path, list[tuple[Path, MediaInfo]]] = {}
    for p, info in zip(files, infos):
        if info is not None and info.taken_at is not None:
            by_dir.setdefault(p.parent, []).append((p, info))
    for d, items in by_dir.items():
        hint = _hint(d)
        if hint.day is None:
            continue
        camera = [i for _, i in items if i.time_source in ("exif", "video")]
        shift = timedelta(0)
        if camera:
            first = min(i.taken_at for i in camera).date()
            last = max(i.taken_at for i in camera).date()
            if not (first - timedelta(days=1) <= hint.day <= last + timedelta(days=1)):
                shift = timedelta(days=(hint.day - first).days)
        for p, info in items:
            if info.time_source in ("exif", "video"):
                if shift:
                    out[p] = (info.taken_at + shift, info.time_source + "+폴더날짜")
            elif abs((info.taken_at.date() - hint.day).days) > 1:
                # 수정시간/파일명 날짜가 폴더와 다르면 날짜만 폴더 날짜로
                out[p] = (datetime.combine(hint.day, info.taken_at.time()), info.time_source + "+폴더날짜")
    return out


def build_plan(
    root: Path,
    place_lookup: Callable[[float | None, float | None], str] | None = None,
    limit: int | None = None,
    workers: int = 8,
    use_folder_names: bool = True,
    aliases: dict[str, str] | None = None,
    known_people: set[str] | None = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> list[PlanRow]:
    files = list(iter_media(root))
    if limit:
        files = files[:limit]
    total = len(files)

    infos: list[MediaInfo | None] = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, info in enumerate(ex.map(read_media, files), 1):
            infos.append(info)
            if progress and (i % 50 == 0 or i == total):
                progress("메타데이터 읽기", i, total)

    adjusted = _apply_folder_dates(files, infos) if use_folder_names else {}

    known = set(known_people or ()) | set(aliases or {}) | set((aliases or {}).values())
    rows: list[PlanRow] = []
    for i, (path, info) in enumerate(zip(files, infos), 1):
        if info is None or info.taken_at is None:
            rows.append(PlanRow(src=path, new_name=path.name, status="오류", time_source="none"))
            continue
        hint = _hint(path.parent, frozenset(known)) if use_folder_names else FolderHint()
        # 날짜 없는 하위 폴더(예: [070609-안면도]\세형)는 상위 폴더의 날짜·장소만 물려받는다.
        # 하위 폴더의 사람 이름은 '찍은 사람'이라서 인물로 넣지 않는다 (Yoon 확인).
        if hint.place and not hint.people:
            words = [w for w in re.split(r"[\s,]+", hint.place) if w]
            if words and all(w in known for w in words):  # "030504_수하" -> 장소 아니라 인물
                hint = FolderHint(day=hint.day, people=words, place="")
        taken, source = adjusted.get(path, (info.taken_at, info.time_source))
        place = place_lookup(info.lat, info.lon) if place_lookup else ""
        place_source = "GPS" if place else ""
        if not place and hint.place:
            place, place_source = hint.place, "폴더이름"
        if progress and (i % 50 == 0 or i == total):
            progress("장소 찾기", i, total)
        people = [(aliases or {}).get(p, p) for p in hint.people]
        stem = build_stem(taken, place, people, hint.situation)
        ext = path.suffix.lower()
        if ext == ".jpeg":
            ext = ".jpg"
        rows.append(PlanRow(
            src=path, new_name=stem + ext, status="",
            taken=taken.strftime("%Y-%m-%d %H:%M:%S"), time_source=source,
            place=place, place_source=place_source, people=",".join(people), situation=hint.situation,
            lat=f"{info.lat:.6f}" if info.lat is not None else "",
            lon=f"{info.lon:.6f}" if info.lon is not None else "",
            camera_time=info.taken_at.strftime("%Y-%m-%d %H:%M:%S") if source != info.time_source else "",
            sidecars=_sidecars(path),
        ))

    return resolve_names(rows)


def load_aliases(path: Path) -> dict[str, str]:
    """호칭 -> 이름 표 (CSV: 호칭,이름). 예: 아빠,윤OO"""
    if not path.exists():
        return {}
    out: dict[str, str] = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.reader(f):
            if len(row) >= 2 and row[0].strip() and row[1].strip() and row[0].strip() != "호칭":
                out[row[0].strip()] = row[1].strip()
    return out


def load_family(path: Path) -> set[str]:
    """가족.csv (이름,관계,생일)의 이름 목록"""
    if not path.exists():
        return set()
    with open(path, newline="", encoding="utf-8-sig") as f:
        return {row["이름"].strip() for row in csv.DictReader(f) if (row.get("이름") or "").strip()}


def write_plan(rows: Iterable[PlanRow], out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:  # 엑셀 호환
        w = csv.writer(f)
        w.writerow(PLAN_FIELDS)
        for r in rows:
            w.writerow([str(r.src), r.new_name, r.status, r.taken, r.time_source, r.camera_time,
                        r.place, r.place_source, r.people, r.situation, r.lat, r.lon, r.face_people])
    return out



def _counter_of(stem: str) -> int:
    m = re.search(r" \((\d+)\)$", stem)
    return int(m.group(1)) if m else 1


def resolve_names(rows: list[PlanRow]) -> list[PlanRow]:
    """같은 폴더 안 이름 충돌 처리: 이미 원하는 이름인 파일을 먼저 자리 잡게 하고
    나머지는 " (2)" 등을 붙인다. status가 ""/"변경"/"유지"인 행의 new_name은 '원하는 이름'."""
    # 충돌 처리: 폴더별로, 이미 원하는 이름인 파일을 먼저 자리 잡게 한다.
    by_dir: dict[Path, list[PlanRow]] = {}
    for r in rows:
        by_dir.setdefault(r.src.parent, []).append(r)
    for d, drows in by_dir.items():
        planned_srcs = {r.src.name.lower() for r in drows}
        try:
            others = {n.lower() for n in os.listdir(d)} - planned_srcs
        except OSError:
            others = set()
        taken_names = set(others)
        for r in drows:
            if r.status == "오류":
                taken_names.add(r.src.name.lower())
        pending = []
        for r in drows:
            if r.status == "오류":
                continue
            want_stem, ext = Path(r.new_name).stem, Path(r.new_name).suffix
            cur_stem, cur_ext = r.src.stem, r.src.suffix.lower().replace(".jpeg", ".jpg")
            if cur_ext == ext and strip_counter(cur_stem) == want_stem and r.src.name.lower() not in taken_names:
                r.new_name, r.status = r.src.name, "유지"
                taken_names.add(r.src.name.lower())
            else:
                pending.append(r)
        # 촬영 순서대로 (2), (3)... 을 매긴다. 시간이 같으면 지금 붙은 번호 순서.
        pending.sort(key=lambda r: (r.taken, _counter_of(r.src.stem), r.src.name))
        for r in pending:
            want_stem, ext = Path(r.new_name).stem, Path(r.new_name).suffix
            n = 1
            while with_counter(want_stem, n).lower() + ext in taken_names:
                n += 1
            r.new_name = with_counter(want_stem, n) + ext
            taken_names.add(r.new_name.lower())
            r.status = "유지" if r.new_name == r.src.name else "변경"
    return rows

def _fp(path: Path, orig_name: str, idx: FileIndex) -> dict[str, str]:
    """중복 검사용 지문. 이미 기록된 원래 이름은 유지(2·3단계에서 다시 바뀌어도)."""
    from .dedupe import fingerprint

    cur = idx.get(path) or {}
    try:
        fp = fingerprint(path)
    except OSError:
        fp = {}
    return {**fp, "orig_name": cur.get("orig_name") or orig_name}


def _plan_infos(path: Path) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            info = {"taken": row.get("촬영시간", ""), "place": row.get("장소", ""),
                    "people": row.get("인물", ""), "situation": row.get("상황", "")}
            if row.get("얼굴인물"):  # 인물 단계 계획에만 있음
                info["face_people"] = row["얼굴인물"]
            out[row["원래경로"]] = info
    return out


def read_plan(path: Path) -> list[tuple[Path, str, str]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [(Path(row["원래경로"]), row["새이름"], row["상태"]) for row in csv.DictReader(f)]


def apply_plan(plan_csv: Path, log_path: Path,
               progress: Callable[[str, int, int], None] | None = None,
               done_path: Path | None = None, stage: str = "시간장소",
               index_path: Path | None = None) -> dict[str, int]:
    """CSV 계획대로 이름을 바꾼다. 사용자가 CSV의 '새이름'을 고쳤다면 그것을 따른다.

    done_path를 주면, 폴더 안의 모든 대상 파일이 문제없이 끝난 폴더를
    완료 목록(JSON)에 단계(stage)와 함께 기록한다.
    """
    plan = read_plan(plan_csv)
    items = [(src, new, st) for src, new, st in plan if st == "변경" and new and new != src.name]
    stats = {"변경": 0, "건너뜀": 0, "오류": 0}
    failed_dirs: set[Path] = {src.parent for src, _, st in plan if st == "오류"}
    idx = FileIndex(index_path) if index_path is not None else None
    infos = _plan_infos(plan_csv) if idx is not None else {}
    if idx is not None:
        for src, _, st in plan:
            if st == "유지":
                idx.upsert(src, **infos.get(str(src), {}), **_fp(src, src.name, idx))
    log_path.parent.mkdir(parents=True, exist_ok=True)
    total = len(items)
    done_count = 0
    with open(log_path, "a", encoding="utf-8") as log:
        # 다른 파일이 아직 차지한 이름이면 다음 회차에 다시 시도 (A->B, B->C 순서 문제)
        remaining = items
        while remaining:
            blocked = []
            for src, new, st in remaining:
                dst = src.with_name(new)
                if not src.exists() or Path(new).name != new:
                    stats["건너뜀"] += 1
                    failed_dirs.add(src.parent)
                    continue
                if dst.exists() and not _same_file(src, dst):
                    blocked.append((src, new, st))
                    continue
                before = stats["변경"]
                _rename_with_sidecars(src, dst, log, stats)
                if stats["변경"] == before:
                    failed_dirs.add(src.parent)
                elif idx is not None:
                    idx.move(src, dst)
                    idx.upsert(dst, **infos.get(str(src), {}), **_fp(dst, src.name, idx))
                    if done_count % 200 == 0:
                        idx.commit()
                done_count += 1
                if progress and (done_count % 100 == 0 or done_count == total):
                    progress("이름 바꾸기", done_count, total)
            if len(blocked) == len(remaining):
                stats["건너뜀"] += len(blocked)
                failed_dirs.update(b[0].parent for b in blocked)
                break
            remaining = blocked
    if idx is not None:
        idx.close()
    if done_path is not None:
        counts: dict[Path, int] = {}
        for src, _, st in plan:
            counts[src.parent] = counts.get(src.parent, 0) + 1
        for d, n in counts.items():
            if d not in failed_dirs:
                mark_done(done_path, d, stage, n)
    return stats


def mark_done(done_path: Path, folder: Path, stage: str, file_count: int) -> None:
    """완료 폴더 목록: {폴더경로: {단계: {"시각":..., "파일수":...}}}
    업로드 등 다른 작업은 필요한 단계가 모두 있는 폴더만 골라 쓰면 된다."""
    data = load_done(done_path)
    entry = data.setdefault(str(folder), {})
    entry[stage] = {"시각": datetime.now().isoformat(timespec="seconds"), "파일수": file_count}
    done_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = done_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    safe_replace.replace(tmp, done_path)


def load_done(done_path: Path) -> dict:
    try:
        return json.loads(done_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _rename_with_sidecars(src: Path, dst: Path, log, stats: dict[str, int]) -> None:
    new = dst.name
    moves = [(src, dst)]
    for sc in _sidecars(src):
        if sc.name == src.name + sc.suffix:  # IMG_1.jpg.xmp 형식
            sdst = dst.with_name(new + sc.suffix)
        else:  # IMG_1.xmp 형식
            sdst = dst.with_name(Path(new).stem + sc.suffix)
        if not sdst.exists():
            moves.append((sc, sdst))
    for a, b in moves:
        try:
            os.rename(a, b)
        except OSError as e:
            if a == src:
                stats["오류"] += 1
            log.write(json.dumps({"error": str(e), "src": str(a)}, ensure_ascii=False) + "\n")
            if a == src:
                return  # 본 파일이 실패하면 짝 파일도 건드리지 않음
            continue
        log.write(json.dumps({"from": str(a), "to": str(b),
                              "at": datetime.now().isoformat(timespec="seconds")},
                             ensure_ascii=False) + "\n")
        log.flush()
        if a == src:
            stats["변경"] += 1


def undo(log_path: Path, index_path: Path | None = None) -> dict[str, int]:
    """되돌리기 기록을 거꾸로 따라가며 원래 이름으로 복구."""
    entries = []
    with open(log_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                e = json.loads(line)
                if "from" in e:
                    entries.append(e)
    stats = {"복구": 0, "건너뜀": 0}
    idx = FileIndex(index_path) if index_path is not None else None
    for e in reversed(entries):
        a, b = Path(e["to"]), Path(e["from"])
        if a.exists() and not b.exists():
            os.rename(a, b)
            if idx is not None:
                idx.move(a, b)
            stats["복구"] += 1
        else:
            stats["건너뜀"] += 1
    if idx is not None:
        idx.close()
    done = log_path.with_suffix(log_path.suffix + ".undone")
    log_path.rename(done)
    return stats


def is_our_name(stem: str) -> bool:
    return bool(OUR_NAME.match(strip_counter(stem)))
