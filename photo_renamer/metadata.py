"""사진·동영상에서 촬영시간과 GPS 좌표를 읽는다.

우선순위
  촬영시간: EXIF(사진) / 컨테이너 메타데이터(동영상) -> 파일명 속 날짜 -> 파일 수정시간
  GPS: EXIF GPS(사진) / ISO6709 location 태그(동영상)
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image

try:  # 아이폰 HEIC 지원 (선택)
    from pillow_heif import register_heif_opener

    register_heif_opener()
except Exception:  # pragma: no cover
    pass

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp", ".dng"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".3gp", ".k3g", ".3g2", ".mpg", ".mpeg", ".avi", ".mkv", ".mts", ".m2ts", ".wmv"}
MEDIA_EXTS = PHOTO_EXTS | VIDEO_EXTS

DEFAULT_TZ = ZoneInfo("Asia/Seoul")

# EXIF 태그 번호
_EXIF_IFD = 0x8769
_GPS_IFD = 0x8825
_DATETIME_ORIGINAL = 36867
_DATETIME_DIGITIZED = 36868
_DATETIME = 306


@dataclass
class MediaInfo:
    path: Path
    kind: str  # "photo" | "video"
    taken_at: datetime | None
    time_source: str  # "exif" | "video" | "filename" | "mtime" | "none"
    lat: float | None = None
    lon: float | None = None


def media_kind(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in PHOTO_EXTS:
        return "photo"
    if ext in VIDEO_EXTS:
        return "video"
    return None


# ---------------------------------------------------------------- 사진
def _parse_exif_dt(value) -> datetime | None:
    if not value:
        return None
    s = str(value).strip().replace("\x00", "")
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M"):
        try:
            dt = datetime.strptime(s[:19] if "S" in fmt else s[:16], fmt)
        except ValueError:
            continue
        if dt.year < 1980:
            return None
        return dt
    return None


def _dms_to_deg(dms, ref) -> float | None:
    try:
        d, m, s = (float(x) for x in dms)
    except Exception:
        return None
    deg = d + m / 60 + s / 3600
    if str(ref).upper().startswith(("S", "W")):
        deg = -deg
    return deg


def read_photo(path: Path) -> tuple[datetime | None, float | None, float | None]:
    try:
        with Image.open(path) as im:
            exif = im.getexif()
    except Exception:
        return None, None, None
    sub = exif.get_ifd(_EXIF_IFD) if exif else {}
    taken = (
        _parse_exif_dt(sub.get(_DATETIME_ORIGINAL))
        or _parse_exif_dt(sub.get(_DATETIME_DIGITIZED))
        or _parse_exif_dt(exif.get(_DATETIME))
    )
    lat = lon = None
    gps = exif.get_ifd(_GPS_IFD) if exif else {}
    if gps and 2 in gps and 4 in gps:
        lat = _dms_to_deg(gps[2], gps.get(1, "N"))
        lon = _dms_to_deg(gps[4], gps.get(3, "E"))
        if lat is not None and lon is not None and abs(lat) < 1e-6 and abs(lon) < 1e-6:
            lat = lon = None  # 0,0 은 GPS 없음으로 취급
    return taken, lat, lon


# ---------------------------------------------------------------- 동영상
_ISO6709 = re.compile(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


def ffprobe_path() -> str | None:
    return shutil.which("ffprobe")


LOCAL_TIME_VIDEO_EXTS = {".k3g", ".3gp", ".3g2"}


def _closer_to_mtime(path: Path, local: datetime, shifted: datetime) -> bool:
    """기록 시간을 그대로 쓴 쪽이 파일 수정시간과 10분 안이고, 변환한 쪽은 아니면 True."""
    try:
        mtime = datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return False
    near = lambda t: abs((t - mtime).total_seconds()) <= 600
    return near(local) and not near(shifted)


def read_video(path: Path, tz: ZoneInfo = DEFAULT_TZ) -> tuple[datetime | None, float | None, float | None]:
    exe = ffprobe_path()
    if not exe:
        return None, None, None
    try:
        out = subprocess.run(
            [exe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(out.stdout.decode("utf-8", "replace") or "{}")
    except Exception:
        return None, None, None
    tags: dict[str, str] = {}
    for src in [data.get("format", {})] + data.get("streams", []):
        for k, v in (src.get("tags") or {}).items():
            tags.setdefault(k.lower(), v)

    taken = None
    # 애플 기기는 로컬 시간+오프셋을 따로 기록
    apple = tags.get("com.apple.quicktime.creationdate")
    if apple:
        try:
            taken = datetime.fromisoformat(apple.replace("Z", "+00:00")).astimezone(tz).replace(tzinfo=None)
        except ValueError:
            taken = None
    if taken is None and tags.get("creation_time"):
        try:
            dt = datetime.fromisoformat(tags["creation_time"].replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)  # QuickTime 규격은 UTC
            if dt.year >= 1980:
                taken = dt.astimezone(tz).replace(tzinfo=None)
                local = dt.replace(tzinfo=None)  # 옛 휴대폰(k3g/3gp)은 현지 시간을 UTC처럼 기록
                if path.suffix.lower() in LOCAL_TIME_VIDEO_EXTS or _closer_to_mtime(path, local, taken):
                    taken = local
        except ValueError:
            pass

    lat = lon = None
    loc = tags.get("com.apple.quicktime.location.iso6709") or tags.get("location") or tags.get("location-eng")
    if loc:
        m = _ISO6709.match(loc.strip())
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
    return taken, lat, lon


# ---------------------------------------------------------------- 파일명/수정시간
_NAME_PATTERNS = [
    # 20240503_143012, 20240503-143012, IMG_20240503_143012, KakaoTalk_20240503_143012345
    re.compile(r"(?<!\d)(20\d{2}|19\d{2})(\d{2})(\d{2})[_\-\s]?(\d{2})(\d{2})(\d{2})"),
    # 2024-05-03 14.30.12 / 2024-05-03_14-30-12
    re.compile(r"(?<!\d)(20\d{2}|19\d{2})[-_.](\d{2})[-_.](\d{2})[ _T\-](\d{2})[.\-:_](\d{2})[.\-:_](\d{2})"),
    # 이 앱이 만든 이름: 2024-05-03_1430 (분 단위)
    re.compile(r"^(\d{4})-(\d{2})-(\d{2})_(\d{2})(\d{2})(?!\d)"),
]


def time_from_filename(name: str) -> datetime | None:
    for pat in _NAME_PATTERNS:
        m = pat.search(name)
        if m:
            try:
                dt = datetime(*(int(g) for g in m.groups()))
            except ValueError:
                continue
            if 1980 <= dt.year <= datetime.now().year + 1:
                return dt
    return None


def read_media(path: Path, tz: ZoneInfo = DEFAULT_TZ) -> MediaInfo | None:
    kind = media_kind(path)
    if kind is None:
        return None
    if kind == "photo":
        taken, lat, lon = read_photo(path)
        source = "exif" if taken else ""
    else:
        taken, lat, lon = read_video(path, tz)
        source = "video" if taken else ""
    if taken is None:
        taken = time_from_filename(path.stem)
        source = "filename" if taken else ""
    if taken is None:
        try:
            taken = datetime.fromtimestamp(path.stat().st_mtime, tz).replace(tzinfo=None)
            source = "mtime"
        except OSError:
            source = "none"
    return MediaInfo(path=path, kind=kind, taken_at=taken, time_source=source, lat=lat, lon=lon)
