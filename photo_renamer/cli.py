"""명령줄 실행 (4단계에서 윈도우 화면 앱으로 감쌀 예정).

  python -m photo_renamer 미리보기 "D:\\사진" --limit 100
  python -m photo_renamer 적용 "C:\\Users\\me\\PhotoRenamer\\계획_20261212_0930.csv"
  python -m photo_renamer 되돌리기 "C:\\Users\\me\\PhotoRenamer\\기록_20261212_0935.jsonl"

영어 명령(preview / apply / undo)도 같다.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from .geocode import Geocoder
from .metadata import ffprobe_path
from .planner import apply_plan, build_plan, load_aliases, load_family, undo, write_plan

DATA_DIR = Path.home() / "PhotoRenamer"


def _progress(stage: str, i: int, total: int) -> None:
    print(f"\r{stage}: {i}/{total}", end="" if i < total else "\n", flush=True)


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def cmd_preview(args) -> int:
    root = Path(args.folder)
    if not root.is_dir():
        print(f"폴더를 찾을 수 없어요: {root}")
        return 1
    if not ffprobe_path():
        print("참고: ffprobe가 없어 동영상은 파일명/수정시간으로만 날짜를 정해요. (README 참고)")
    geo = None if args.no_place else Geocoder(DATA_DIR / "장소캐시.sqlite3")
    rows = build_plan(root, place_lookup=geo.lookup if geo else None, limit=args.limit,
                      use_folder_names=not args.ignore_folder_names,
                      aliases=load_aliases(DATA_DIR / "호칭표.csv"),
                      known_people=load_family(DATA_DIR / "가족.csv"), progress=_progress)
    if geo:
        geo.close()
    out = Path(args.out) if args.out else DATA_DIR / f"계획_{_stamp()}.csv"
    write_plan(rows, out)

    status = Counter(r.status for r in rows)
    source = Counter(r.time_source.split("+")[0] for r in rows if r.status != "오류")
    with_place = sum(1 for r in rows if r.place)
    fixed = sum(1 for r in rows if "폴더날짜" in r.time_source)
    print(f"\n파일 {len(rows)}개: 바뀜 {status['변경']}, 그대로 {status['유지']}, 날짜 못 찾음 {status['오류']}")
    print(f"촬영시간 출처: 사진정보 {source['exif']}, 동영상정보 {source['video']}, "
          f"파일명 {source['filename']}, 파일수정시간 {source['mtime']}")
    print(f"장소 붙음: {with_place}개, 폴더 날짜로 보정: {fixed}개")
    print("\n예시:")
    for r in [r for r in rows if r.status == "변경"][:10]:
        print(f"  {r.src.name}  ->  {r.new_name}")
    print(f"\n전체 미리보기: {out}")
    print("엑셀로 열어 '새이름'을 고칠 수도 있어요. 괜찮으면 아래 명령으로 적용하세요:")
    print(f'  python -m photo_renamer 적용 "{out}"')
    return 0


def cmd_apply(args) -> int:
    plan = Path(args.plan)
    log = DATA_DIR / f"기록_{_stamp()}.jsonl"
    stats = apply_plan(plan, log, progress=_progress, done_path=DATA_DIR / "완료폴더.json", stage=args.stage,
                       index_path=DATA_DIR / "파일정보.sqlite3")
    print(f"바꿈 {stats['변경']}, 건너뜀 {stats['건너뜀']}, 오류 {stats['오류']}")
    print("되돌리려면:")
    print(f'  python -m photo_renamer 되돌리기 "{log}"')
    return 0


def cmd_dedupe(args) -> int:
    import csv

    from .dedupe import find_duplicates, to_trash
    from .file_index import FileIndex
    from .planner import iter_media

    root = Path(args.folder)
    files = list(iter_media(root))
    idx = FileIndex(DATA_DIR / "파일정보.sqlite3")
    dups = find_duplicates(files, idx)
    idx.close()
    report = DATA_DIR / f"중복_{_stamp()}.csv"
    report.parent.mkdir(parents=True, exist_ok=True)
    with open(report, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["파일", "이미 작업한 파일", "이유", "처리"])
        for d in dups:
            done = ""
            if args.delete:
                try:
                    to_trash(d.path)
                    done = "휴지통"
                except Exception as e:  # noqa: BLE001
                    done = f"실패: {e}"
            w.writerow([str(d.path), d.same_as, d.reason, done])
    print(f"파일 {len(files)}개 중 이미 작업한 파일 {len(dups)}개")
    print("휴지통으로 보냈어요." if args.delete else "확인만 했어요. 지우려면 --삭제 를 붙이세요.")
    print(f"목록: {report}")
    return 0


REGISTER_DIR = Path(r"H:\사진동영상 정리\얼굴등록")


def cmd_people(args) -> int:
    from .file_index import FileIndex
    from .people import FaceCache, build_gallery, build_people_plan, load_births
    from .faces import FaceEngine

    aliases = load_aliases(DATA_DIR / "호칭표.csv")
    known = load_family(DATA_DIR / "가족.csv") | set(aliases.values())
    births = load_births(DATA_DIR / "가족.csv")
    engine = FaceEngine(DATA_DIR / "models")
    print(f"얼굴 인식 장치: {', '.join(engine.providers)}")
    cache = FaceCache(DATA_DIR / "얼굴캐시.sqlite3")

    reg = Path(args.register) if args.register else REGISTER_DIR
    g = build_gallery(reg, engine, cache, known, aliases, births)
    print(f"얼굴등록 폴더 확인: 새 등록 사진 {g.new_files}장, 등록된 얼굴 {len(g.refs)}개")
    print("등록된 사람: " + (", ".join(f"{n}({sum(r.name == n for r in g.refs)})" for n in g.names) or "없음"))
    for msg in g.problems:
        print(f"  확인 필요: {msg}")
    if not g.refs:
        print("등록된 얼굴이 없어서 멈춰요.")
        return 1

    idx = FileIndex(DATA_DIR / "파일정보.sqlite3")
    rows = build_people_plan(Path(args.folder), engine, cache, g, idx, progress=_progress)
    idx.close()
    cache.close()
    out = DATA_DIR / f"인물계획_{_stamp()}.csv"
    write_plan(rows, out)
    changed = [r for r in rows if r.status == "변경"]
    with_people = sum(1 for r in rows if r.people)
    print(f"\n파일 {len(rows)}개 중 인물 붙음 {with_people}개, 이름 바뀜 {len(changed)}개")
    for r in changed[:15]:
        print(f"  {r.src.name}  ->  {r.new_name}")
    print(f"\n전체 미리보기: {out}")
    if args.apply:
        log = DATA_DIR / f"기록_{_stamp()}.jsonl"
        stats = apply_plan(out, log, progress=_progress, done_path=DATA_DIR / "완료폴더.json",
                           stage="인물", index_path=DATA_DIR / "파일정보.sqlite3")
        print(f"바꿈 {stats['변경']}, 건너뜀 {stats['건너뜀']}, 오류 {stats['오류']}")
        print(f'되돌리려면: python -m photo_renamer 되돌리기 "{log}"')
    else:
        print(f'적용하려면: python -m photo_renamer 적용 "{out}" --단계 인물')
    return 0


def cmd_undo(args) -> int:
    stats = undo(Path(args.log), index_path=DATA_DIR / "파일정보.sqlite3")
    print(f"원래 이름으로 복구 {stats['복구']}, 건너뜀 {stats['건너뜀']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="photo_renamer", description="사진·동영상 파일명 정리")
    sub = p.add_subparsers(dest="cmd", required=True)

    for name in ("미리보기", "preview"):
        sp = sub.add_parser(name, help="이름 변경 계획 만들기 (파일은 바뀌지 않음)")
        sp.add_argument("folder")
        sp.add_argument("--limit", type=int, help="앞에서부터 N개만 (시험용)")
        sp.add_argument("--out", help="계획 CSV 저장 위치")
        sp.add_argument("--no-place", action="store_true", help="장소 찾기 생략 (인터넷 사용 안 함)")
        sp.add_argument("--ignore-folder-names", action="store_true",
                        help="폴더 이름(예: 030503_아빠,엄마_안면도)의 날짜·인물·장소를 쓰지 않음")
        sp.set_defaults(func=cmd_preview)
    for name in ("적용", "apply"):
        sp = sub.add_parser(name, help="계획 CSV대로 이름 바꾸기")
        sp.add_argument("plan")
        sp.add_argument("--단계", "--stage", dest="stage", default="시간장소",
                        help="완료폴더.json에 남길 단계 이름 (시간장소 / 인물 / 상황)")
        sp.set_defaults(func=cmd_apply)
    for name in ("인물", "people"):
        sp = sub.add_parser(name, help="얼굴 인식으로 파일명에 가족 이름 덧붙이기")
        sp.add_argument("folder")
        sp.add_argument("--등록", "--register", dest="register", help="얼굴등록 폴더 (기본: H:\\사진동영상 정리\\얼굴등록)")
        sp.add_argument("--적용", "--apply", dest="apply", action="store_true", help="미리보기 후 바로 적용")
        sp.set_defaults(func=cmd_people)
    for name in ("중복정리", "dedupe"):
        sp = sub.add_parser(name, help="이미 작업한 사진 찾기 (--삭제: 휴지통으로)")
        sp.add_argument("folder")
        sp.add_argument("--삭제", "--delete", dest="delete", action="store_true")
        sp.set_defaults(func=cmd_dedupe)
    for name in ("되돌리기", "undo"):
        sp = sub.add_parser(name, help="기록 파일로 원래 이름 복구")
        sp.add_argument("log")
        sp.set_defaults(func=cmd_undo)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
