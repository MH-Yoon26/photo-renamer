"""명령줄 실행 (4단계에서 윈도우 화면 앱으로 감쌀 예정).

  python -m photo_renamer 미리보기 "D:\\사진" --limit 100
  python -m photo_renamer 적용 "C:\\Users\\me\\PhotoRenamer\\계획_20261212_0930.csv"
  python -m photo_renamer 되돌리기 "C:\\Users\\me\\PhotoRenamer\\기록_20261212_0935.jsonl"
  python -m photo_renamer 업로드 "G:\\내 드라이브\\미디어" --미리보기
  python -m photo_renamer 검색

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
from .upload import DEFAULT_STAGES, dest_dir, plan_upload, run_upload, trash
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
    from .people import FaceCache, build_gallery, build_people_plan, load_births, load_family_order
    from .faces import FaceEngine

    aliases = load_aliases(DATA_DIR / "호칭표.csv")
    known = load_family(DATA_DIR / "가족.csv") | set(aliases.values())
    births = load_births(DATA_DIR / "가족.csv")
    engine = FaceEngine(DATA_DIR / "models", cpu_only=args.cpu)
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
    rows = build_people_plan(Path(args.folder), engine, cache, g, idx, progress=_progress,
                             order=load_family_order(DATA_DIR / "가족.csv"), redo=args.redo)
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
        # 드라이브(G:) 폴더를 완료폴더.json에 넣으면 업로드가 원본으로 착각할 수 있어 기록하지 않음
        stats = apply_plan(out, log, progress=_progress, index_path=DATA_DIR / "파일정보.sqlite3")
        print(f"바꿈 {stats['변경']}, 건너뜀 {stats['건너뜀']}, 오류 {stats['오류']}")
        print(f'되돌리려면: python -m photo_renamer 되돌리기 "{log}"')
    else:
        print(f'적용하려면: python -m photo_renamer 적용 "{out}" --단계 인물')
    return 0


def cmd_fix_people(args) -> int:
    from .file_index import FileIndex
    from .people import build_fix_plan, load_family_order

    idx = FileIndex(DATA_DIR / "파일정보.sqlite3")
    rows = build_fix_plan(Path(args.folder), idx, args.remove, args.add or "",
                          order=load_family_order(DATA_DIR / "가족.csv"))
    idx.close()
    out = DATA_DIR / f"인물고침_{_stamp()}.csv"
    write_plan(rows, out)
    print(f"'{args.remove}'이(가) 붙은 파일 {len(rows)}개 -> " + (f"'{args.add}'(으)로 바꿈" if args.add else "이름에서 뺌"))
    for r in rows[:15]:
        print(f"  {r.src.name}  ->  {r.new_name}")
    print(f"\n전체 미리보기: {out}")
    if args.apply:
        log = DATA_DIR / f"기록_{_stamp()}.jsonl"
        stats = apply_plan(out, log, progress=_progress, index_path=DATA_DIR / "파일정보.sqlite3")
        print(f"바꿈 {stats['변경']}, 건너뜀 {stats['건너뜀']}, 오류 {stats['오류']}")
        print(f'되돌리려면: python -m photo_renamer 되돌리기 "{log}"')
    return 0


def cmd_set_place(args) -> int:
    from .place_set import set_place

    st = set_place(Path(args.folder), args.place, DATA_DIR / "파일정보.sqlite3",
                   done_path=DATA_DIR / "완료폴더.json", rename_folder=not args.keep_folder,
                   overwrite=args.overwrite)
    print(f"장소 기록 {st['장소기록']}개, 이미 장소 있음 {st['이미있음']}개, 색인에 없던 파일 {st['색인없음']}개")
    if st["새폴더"]:
        print(f"폴더 이름 바꿈: {st['새폴더']}")
    print("파일 이름에 반영하려면 인물 명령(또는 이름다시)을 실행하세요.")
    return 0


def cmd_search(args) -> int:
    from .search_app import make_shortcut, serve

    if args.shortcut:
        ok = make_shortcut()
        print("바탕화면에 '사진 찾기' 아이콘을 만들었어요." if ok else "바탕화면 아이콘을 만들지 못했어요.")
        return 0 if ok else 1
    return serve(DATA_DIR, port=args.port, open_browser=not args.no_browser)


def cmd_video_people(args) -> int:
    from .faces import FaceEngine
    from .file_index import FileIndex
    from .people import FaceCache, build_gallery, load_births, load_family_order
    from .video_people import VideoFaces, scan_videos

    if not ffprobe_path():
        print("동영상을 읽으려면 ffmpeg가 필요해요. (README 참고)")
        return 1
    aliases = load_aliases(DATA_DIR / "호칭표.csv")
    known = load_family(DATA_DIR / "가족.csv") | set(aliases.values())
    engine = FaceEngine(DATA_DIR / "models", cpu_only=args.cpu)
    cache = FaceCache(DATA_DIR / "얼굴캐시.sqlite3")
    g = build_gallery(Path(args.register) if args.register else REGISTER_DIR, engine, cache, known, aliases,
                      load_births(DATA_DIR / "가족.csv"))
    cache.close()
    for msg in g.problems:
        print(f"  확인 필요: {msg}")
    if not g.refs:
        print("등록된 얼굴이 없어서 멈춰요.")
        return 1
    idx = FileIndex(DATA_DIR / "파일정보.sqlite3")
    store = VideoFaces(DATA_DIR / "동영상인물.sqlite3")
    found, failed = scan_videos(Path(args.folder), engine, g, idx, store,
                                order=load_family_order(DATA_DIR / "가족.csv"), progress=_progress)
    store.close()
    idx.close()
    print(f"\n동영상 {len(found) + len(failed)}개 중 사람을 찾은 것 {sum(1 for n in found.values() if n)}개")
    for p, names in found.items():
        print(f"  {p.name}: {', '.join(names) or '없음'}")
    for p in failed:
        print(f"  읽지 못함: {p}")
    print("검색에 바로 반영돼요. 파일 이름은 바뀌지 않았어요.")
    return 0


def cmd_undo(args) -> int:
    stats = undo(Path(args.log), index_path=DATA_DIR / "파일정보.sqlite3")
    print(f"원래 이름으로 복구 {stats['복구']}, 건너뜀 {stats['건너뜀']}")
    return 0


def cmd_upload(args) -> int:
    stages = tuple(s.strip() for s in args.stages.split(",") if s.strip())
    jobs = plan_upload(DATA_DIR / "완료폴더.json", Path(args.target), stages, args.keep_folders,
                       index_path=DATA_DIR / "파일정보.sqlite3")
    if not jobs:
        print(f"올릴 폴더가 없어요 (필요한 단계: {', '.join(stages)}).")
        return 0
    for j in jobs:
        years = sorted({str(dest_dir(j, f).relative_to(j.dst)) for f in j.files})
        print(f"{j.src}  ->  {', '.join(years) or '-'}  ({len(j.files)}개)")
    if args.dry_run:
        print(f"미리보기: 폴더 {len(jobs)}개, 파일 {sum(len(j.files) for j in jobs)}개. 실제로 복사하려면 --미리보기를 빼세요.")
        return 0
    stats = run_upload(jobs, DATA_DIR / "업로드기록.json", progress=_progress,
                       hash_path=DATA_DIR / "업로드해시.json",
                       delete_source=trash if args.delete_source else None,
                       index_path=DATA_DIR / "파일정보.sqlite3")
    print(f"복사 {stats['복사']}, 중복이라 건너뜀 {stats['중복']}, 오류 {stats['오류']}, 끝난 폴더 {stats['폴더']}/{len(jobs)}")
    if args.delete_source:
        print(f"올라간 것을 확인하고 원본을 휴지통으로 보냄: {stats['원본삭제']}개")
    for f in stats["문제파일"]:
        print("  확인 필요:", f)
    print("구글 드라이브 앱이 G: 드라이브의 새 파일을 자동으로 올립니다.")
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
        sp.add_argument("--cpu", action="store_true", help="그래픽카드 대신 CPU만 사용")
        sp.add_argument("--다시인식", "--redo", dest="redo", action="store_true",
                        help="예전에 얼굴로 붙인 이름도 지금 등록 사진 기준으로 다시 정함 (잘못 등록한 사진을 고친 뒤)")
        sp.set_defaults(func=cmd_people)
    for name in ("인물고침", "fix-people"):
        sp = sub.add_parser(name, help="잘못 붙은 인물 이름을 폴더 단위로 바꾸거나 빼기")
        sp.add_argument("folder")
        sp.add_argument("--빼기", "--remove", dest="remove", required=True, help="잘못 붙은 이름")
        sp.add_argument("--넣기", "--add", dest="add", help="대신 넣을 이름 (없으면 빼기만)")
        sp.add_argument("--적용", "--apply", dest="apply", action="store_true")
        sp.set_defaults(func=cmd_fix_people)
    for name in ("중복정리", "dedupe"):
        sp = sub.add_parser(name, help="이미 작업한 사진 찾기 (--삭제: 휴지통으로)")
        sp.add_argument("folder")
        sp.add_argument("--삭제", "--delete", dest="delete", action="store_true")
        sp.set_defaults(func=cmd_dedupe)
    for name in ("장소지정", "set-place"):
        sp = sub.add_parser(name, help="장소가 없는 폴더의 사진에 장소 넣기 (색인 + 날짜 폴더 이름)")
        sp.add_argument("folder")
        sp.add_argument("place")
        sp.add_argument("--덮어쓰기", "--overwrite", dest="overwrite", action="store_true",
                        help="이미 장소가 있는 사진도 바꾸기")
        sp.add_argument("--폴더이름유지", "--keep-folder", dest="keep_folder", action="store_true")
        sp.set_defaults(func=cmd_set_place)
    for name in ("검색", "search"):
        sp = sub.add_parser(name, help="사람 이름으로 사진·동영상 찾는 화면 열기")
        sp.add_argument("--바로가기", "--shortcut", dest="shortcut", action="store_true",
                        help="바탕화면에 '사진 찾기' 아이콘 만들기")
        sp.add_argument("--port", type=int, default=8765)
        sp.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")
        sp.set_defaults(func=cmd_search)
    for name in ("동영상인물", "video-people"):
        sp = sub.add_parser(name, help="동영상에 나오는 가족 찾기 (검색용, 파일 이름은 그대로)")
        sp.add_argument("folder")
        sp.add_argument("--등록", "--register", dest="register", help="얼굴등록 폴더")
        sp.add_argument("--cpu", action="store_true", help="그래픽카드 대신 CPU만 사용")
        sp.set_defaults(func=cmd_video_people)
    for name in ("되돌리기", "undo"):
        sp = sub.add_parser(name, help="기록 파일로 원래 이름 복구")
        sp.add_argument("log")
        sp.set_defaults(func=cmd_undo)

    for name in ("업로드", "upload"):
        sp = sub.add_parser(name, help="이름 정리가 끝난 폴더를 구글 드라이브(G:) 폴더로 복사")
        sp.add_argument("target", help="미디어 폴더, 예: \"G:\\내 드라이브\\미디어\" (연도 폴더는 자동으로 만듦)")
        sp.add_argument("--폴더유지", "--keep-folders", dest="keep_folders", action="store_true",
                        help="연도 폴더 안에 원래 폴더 이름(예: 030503_민형_안면도)을 하나 더 만듦")
        sp.add_argument("--단계", "--stages", dest="stages", default=",".join(DEFAULT_STAGES),
                        help="완료로 볼 단계 (기본: 시간장소)")
        sp.add_argument("--미리보기", "--dry-run", dest="dry_run", action="store_true",
                        help="복사하지 않고 목록만 보기")
        sp.add_argument("--원본삭제", "--delete-source", dest="delete_source", action="store_true",
                        help="G:에 올라간 것이 확인된 파일만 원본을 휴지통으로 보냄")
        sp.set_defaults(func=cmd_upload)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
