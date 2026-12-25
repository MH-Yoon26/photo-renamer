"""검색 화면: 이 컴퓨터 안에서만 열리는 작은 웹 화면 (127.0.0.1).

사진과 색인을 읽기만 한다. 만드는 파일은 PhotoRenamer\\썸네일 의 작은 미리보기 사진뿐이다.
"""
from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from collections import Counter
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageOps

from . import metadata  # noqa: F401  (아이폰 HEIC 읽기 등록)
from .planner import load_aliases, load_family
from .search import Item, Query, load_items, near_today, parse_query, search

PORT = 8765
PAGE_SIZE = 200
RELOAD_SECONDS = 15       # 이름 정리 중 색인이 계속 바뀌어도 이보다 자주 다시 읽지 않음
IDLE_SECONDS = 2 * 3600   # 화면을 닫고 이만큼 지나면 저절로 꺼짐
WEB_IMAGES = {".jpg", ".jpeg", ".png", ".webp"}
WEB_VIDEOS = {".mp4", ".m4v", ".mov"}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_HERE = Path(__file__).parent


def code_version() -> str:
    """프로그램이 업데이트되면 켜져 있던 옛 화면 대신 새로 켜기 위한 표시"""
    return str(max(p.stat().st_mtime_ns for p in _HERE.iterdir() if p.suffix in (".py", ".html")))


class Library:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir)
        self.index = self.dir / "파일정보.sqlite3"
        self.videos = self.dir / "동영상인물.sqlite3"
        self.thumbs = self.dir / "썸네일"
        self._lock = threading.Lock()
        self._making = threading.Semaphore(4)
        self._stamp: tuple = ()
        self._loaded = float("-inf")
        self.items: list[Item] = []
        self.missing = 0
        self.by_key: dict[str, Item] = {}
        self.aliases: dict[str, str] = {}
        self.people: set[str] = set()

    @staticmethod
    def key(it: Item) -> str:
        return hashlib.sha1(it.path.encode("utf-8", "surrogatepass")).hexdigest()[:16]

    def refresh(self, force: bool = False) -> None:
        with self._lock:
            stamp = tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in (self.index, self.videos))
            now = time.monotonic()
            if not force and (now - self._loaded < RELOAD_SECONDS or (stamp == self._stamp and self.items)):
                return
            items, missing = load_items(self.index, self.videos)
            self.aliases = load_aliases(self.dir / "호칭표.csv")
            self.people = (load_family(self.dir / "가족.csv") | set(self.aliases.values())
                           | {n for i in items for n in i.people})
            self.by_key = {self.key(i): i for i in items}
            self.items, self.missing = items, missing
            self._stamp, self._loaded = stamp, time.monotonic()

    def thumbnail(self, key: str, it: Item) -> bytes | None:
        cached = self.thumbs / key[:2] / f"{hashlib.sha1((it.sha or it.path).encode()).hexdigest()}.jpg"
        if cached.exists():
            return cached.read_bytes()
        with self._making:
            data = video_thumb(Path(it.path)) if it.kind == "video" else to_jpeg(Path(it.path), 480)
        if data:
            cached.parent.mkdir(parents=True, exist_ok=True)
            tmp = cached.with_name(f"{cached.stem}.{threading.get_ident()}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, cached)
        return data


def to_jpeg(path: Path, side: int) -> bytes | None:
    try:
        with Image.open(path) as im:
            im.draft("RGB", (side * 2, side * 2))  # JPEG은 작게 읽어서 빠르게
            icc = im.info.get("icc_profile")
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
                icc = None
            im.thumbnail((side, side))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=82, **({"icc_profile": icc} if icc else {}))
            return out.getvalue()
    except Exception:
        return None


def video_thumb(path: Path) -> bytes | None:
    from .video_people import grab_frame

    with tempfile.TemporaryDirectory() as tmp:
        jpg = Path(tmp) / "t.jpg"
        for at in (1, 0):  # 1초보다 짧은 영상은 첫 장면
            if grab_frame(path, at, jpg, width=640):
                return to_jpeg(jpg, 480)
    return None


def show_in_folder(path: str) -> None:
    if sys.platform == "win32":
        subprocess.Popen(f'explorer /select,"{path}"')
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


def open_file(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606  (윈도우 기본 프로그램)
    else:
        subprocess.Popen(["xdg-open", path])


def run_search(lib: Library, text: str, kind: str = "", year: str = "", newest: bool = False, offset: int = 0,
               today: date | None = None) -> dict:
    lib.refresh()
    items = lib.items
    q = parse_query(text, items, lib.people, lib.aliases, today)
    hits = search(items, q)
    kinds = Counter(i.kind for i in hits)
    if kind:
        hits = [i for i in hits if i.kind == kind]
    years = Counter(str(i.year) if i.year else "모름" for i in hits)
    if year:
        hits = [i for i in hits if (str(i.year) if i.year else "모름") == year]
    if newest:
        known = [i for i in hits if i.year]
        hits = known[::-1] + [i for i in hits if not i.year]
    groups = Counter(_group(i, q) for i in hits)
    page = hits[offset:offset + PAGE_SIZE]
    return {
        "total": len(hits), "library": len(items), "missing": lib.missing,
        "terms": q.describe(), "photos": kinds["photo"], "videos": kinds["video"],
        "near": [{"text": f"{m}월 {d}일", "count": n} for m, d, n in near_today(items, q)] if q.today and not hits else [],
        "years": sorted(years.items()), "groups": dict(groups),
        "people": [n for n, _ in Counter(n for i in items for n in i.people).most_common(24)] if offset == 0 else [],
        "items": [{"key": lib.key(i), "kind": i.kind, "group": _group(i, q), "taken": i.taken[:16], "people": i.people,
                   "place": i.place, "situation": i.situation, "name": os.path.basename(i.path),
                   "folder": os.path.dirname(i.path),
                   "playable": Path(i.path).suffix.lower() in WEB_VIDEOS} for i in page],
        "next": offset + PAGE_SIZE if offset + PAGE_SIZE < len(hits) else None,
    }


def _group(i: Item, q: Query) -> str:
    if q.today:
        return f"{i.year}년 {i.month}월 {i.day}일 · {q.today.year - i.year}년 전"
    if not i.year:
        return "날짜 모름"
    return f"{i.year}년 {i.month}월" if i.month else f"{i.year}년 (날짜 모름)"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: "Server"

    def log_message(self, *a):  # 콘솔 없이도 돌도록
        pass

    def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8", cache: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=86400" if cache else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data) -> None:
        self._send(200, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _local(self) -> bool:
        """다른 사이트가 이 주소를 통해 사진을 들여다보지 못하게 주소를 확인"""
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self):
        if not self._local():
            return self._send(403)
        lib = self.server.lib
        url = urlsplit(self.path)
        if url.path == "/ping":
            return self._json({"app": "photo-search", "version": self.server.version, "data": str(lib.dir)})
        self.server.last_used = time.monotonic()
        if url.path == "/":
            return self._send(200, (_HERE / "search_page.html").read_bytes(), "text/html; charset=utf-8")
        if url.path == "/api/search":
            a = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                offset = max(0, int(a.get("offset", 0)))
            except ValueError:
                offset = 0
            return self._json(run_search(lib, a.get("q", "")[:200], a.get("kind", ""), a.get("year", ""),
                                         a.get("sort") == "newest", offset))
        what, _, key = url.path.strip("/").partition("/")
        it = lib.by_key.get(key)
        if it is None:
            return self._send(404)
        if what == "thumb":
            data = lib.thumbnail(key, it)
            return self._send(200, data, "image/jpeg", cache=True) if data else self._send(404)
        if what == "view":
            p = Path(it.path)
            if it.kind == "video" or p.suffix.lower() in WEB_IMAGES:
                return self._file(p)
            data = to_jpeg(p, 2400)  # HEIC, TIFF 등은 브라우저가 못 여니까 바꿔서 보여 줌
            return self._send(200, data, "image/jpeg", cache=True) if data else self._send(404)
        self._send(404)

    do_HEAD = do_GET

    def do_POST(self):
        # 이 화면만 보낼 수 있는 머리글이 있어야 함 (다른 사이트는 못 붙임)
        if not self._local() or self.headers.get("X-Photo-Search") != "1":
            self.close_connection = True
            return self._send(403)
        lib = self.server.lib
        if self.path == "/quit":
            self._send(204)
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if self.path == "/refresh":
            lib.refresh(force=True)
            return self._send(204)
        what, _, key = self.path.strip("/").partition("/")
        it = lib.by_key.get(key)
        action = {"folder": show_in_folder, "open": open_file}.get(what)
        if it is None or action is None or not os.path.exists(it.path):
            return self._send(404)
        try:
            action(it.path)
        except OSError:
            return self._send(500)
        self._send(204)

    def _file(self, path: Path) -> None:
        """원본 보내기. 동영상 건너뛰기를 위해 일부만 요청(Range)하는 것도 지원."""
        try:
            f = open(path, "rb")
        except OSError:
            return self._send(404)
        with f:
            size = os.fstat(f.fileno()).st_size
            start, end, code = 0, size - 1, 200
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes=") and "," not in rng:
                a, _, b = rng[6:].partition("-")
                try:
                    if a:
                        start, end = int(a), min(int(b) if b else end, end)
                    else:
                        start = max(0, size - int(b))
                    code = 206
                except ValueError:
                    start, end = 0, size - 1
                if code == 206 and start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            self.send_response(code)
            self.send_header("Content-Type", {".mov": "video/mp4", ".m4v": "video/mp4"}.get(
                path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("X-Content-Type-Options", "nosniff")
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            f.seek(start)
            left = end - start + 1
            while left > 0 and (chunk := f.read(min(1 << 18, left))):
                self.wfile.write(chunk)
                left -= len(chunk)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"  # 윈도우에서는 이 옵션이 같은 포트를 둘이 쓰게 함

    def __init__(self, lib: Library, port: int):
        super().__init__(("127.0.0.1", port), Handler)
        self.lib = lib
        self.version = code_version()
        self.last_used = time.monotonic()

    def handle_error(self, request, client_address):
        pass  # 화면을 넘기면서 끊긴 연결

    def stop_when_idle(self) -> None:
        while time.monotonic() - self.last_used < IDLE_SECONDS:
            time.sleep(60)
        self.shutdown()


# 회사·집 프록시 설정이 있어도 내 컴퓨터 주소는 바로 연결
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _running(port: int) -> dict | None:
    try:
        with _direct.open(f"http://127.0.0.1:{port}/ping", timeout=1) as r:
            d = json.load(r)
        return d if d.get("app") == "photo-search" else None
    except (OSError, ValueError, AttributeError):
        return None


def serve(data_dir: Path, port: int = PORT, open_browser: bool = True) -> int:
    """검색 화면을 켠다. 이미 켜져 있으면 브라우저만 연다."""
    for p in range(port, port + 10):
        url = f"http://127.0.0.1:{p}/"
        if d := _running(p):
            if d.get("data") != str(data_dir):
                continue
            if d.get("version") == code_version():
                if open_browser:
                    webbrowser.open(url)
                print(f"이미 켜져 있어요: {url}")
                return 0
            try:
                _direct.open(urllib.request.Request(url + "quit", b"", {"X-Photo-Search": "1"}), timeout=3).close()
            except OSError:
                pass
            for _ in range(20):
                time.sleep(0.2)
                if _running(p) is None:
                    break
        try:
            srv = Server(Library(data_dir), p)
            break
        except OSError:
            continue
    else:
        print("검색 화면을 열 자리(포트)를 찾지 못했어요. 컴퓨터를 다시 켠 뒤 해 보세요.")
        return 1
    print(f"검색 화면: {url}  (끄려면 Ctrl+C)")
    threading.Thread(target=srv.stop_when_idle, daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


def make_shortcut() -> bool:
    """바탕화면에 '사진 찾기' 아이콘 만들기 (윈도우)."""
    if sys.platform != "win32":
        return False
    pyw = Path(sys.executable).with_name("pythonw.exe")
    env = {**os.environ, "PS_EXE": str(pyw if pyw.exists() else sys.executable), "PS_DIR": str(_HERE.parent)}
    script = ("$ErrorActionPreference='Stop';"
              "$n=-join[char[]](0xC0AC,0xC9C4,0x20,0xCC3E,0xAE30);"  # 사진 찾기
              "$d=[Environment]::GetFolderPath('Desktop');"
              "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d ($n+'.lnk')));"
              "$s.TargetPath=$env:PS_EXE;$s.Arguments='-m photo_renamer search';"
              "$s.WorkingDirectory=$env:PS_DIR;$s.IconLocation='imageres.dll,-72';$s.Save()")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", script], env=env, capture_output=True,
                       creationflags=_NO_WINDOW)
    return r.returncode == 0
