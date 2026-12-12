"""GPS 좌표 -> 짧은 한국어 지명 ("서울 종로구", "제주시", "일본 도쿄").

OpenStreetMap Nominatim 역지오코딩을 사용한다.
- 이용 정책상 초당 1건 이하로만 요청한다.
- 결과는 SQLite 캐시에 저장하고, 좌표를 소수점 3자리(약 100m)로 묶어
  같은 장소에서 찍은 사진은 한 번만 조회한다.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable

import requests

NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
USER_AGENT = "photo-renamer/0.1 (personal photo organizer)"

_METRO_SUFFIXES = ("특별자치시", "특별시", "광역시")


def _strip_metro(name: str) -> str:
    for suf in _METRO_SUFFIXES:
        if name.endswith(suf) and len(name) > len(suf):
            return name[: -len(suf)]
    return name


def format_address(addr: dict) -> str:
    """Nominatim address 딕셔너리를 짧은 지명으로."""
    if not addr:
        return ""
    cc = (addr.get("country_code") or "").lower()
    city = addr.get("city") or ""
    borough = addr.get("borough") or addr.get("city_district") or ""
    county = addr.get("county") or ""
    town = addr.get("town") or addr.get("village") or ""

    if cc == "kr":
        if city and any(city.endswith(s) for s in _METRO_SUFFIXES):
            # 서울특별시 종로구 -> 서울 종로구 / 세종특별자치시 -> 세종
            parts = [_strip_metro(city)]
            if borough or county:
                parts.append(borough or county)
            return " ".join(parts)
        if city:
            # 수원시 영통구 -> 수원시 영통구 / 제주시 -> 제주시
            return f"{city} {borough}".strip() if borough.endswith("구") else city
        if county:
            return county  # 홍천군
        return town or addr.get("province") or addr.get("state") or ""

    # 해외: 나라 + 도시
    country = addr.get("country") or ""
    place = city or town or county or addr.get("state") or ""
    return " ".join(p for p in (country, place) if p)


class Geocoder:
    def __init__(self, cache_path: Path, fetch: Callable[[float, float], dict] | None = None,
                 min_interval: float = 1.1):
        self.cache_path = Path(cache_path)
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.cache_path, check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS places (key TEXT PRIMARY KEY, name TEXT)")
        self._fetch = fetch or self._fetch_nominatim
        self._min_interval = min_interval
        self._last = 0.0
        self._lock = threading.Lock()
        self._session = requests.Session()
        self._session.headers["User-Agent"] = USER_AGENT

    @staticmethod
    def key(lat: float, lon: float) -> str:
        return f"{lat:.3f},{lon:.3f}"

    def _fetch_nominatim(self, lat: float, lon: float) -> dict:
        r = self._session.get(
            NOMINATIM_URL,
            params={"format": "jsonv2", "lat": f"{lat:.5f}", "lon": f"{lon:.5f}",
                    "zoom": 14, "accept-language": "ko"},
            timeout=20,
        )
        r.raise_for_status()
        return r.json().get("address") or {}

    def lookup(self, lat: float | None, lon: float | None) -> str:
        if lat is None or lon is None:
            return ""
        k = self.key(lat, lon)
        with self._lock:
            row = self._db.execute("SELECT name FROM places WHERE key=?", (k,)).fetchone()
            if row is not None:
                return row[0]
            wait = self._min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                addr = self._fetch(round(lat, 3), round(lon, 3))
            except Exception:
                return ""  # 네트워크 오류는 캐시하지 않음 (다음 실행 때 재시도)
            finally:
                self._last = time.monotonic()
            name = format_address(addr)
            self._db.execute("INSERT OR REPLACE INTO places VALUES (?, ?)", (k, name))
            self._db.commit()
            return name

    def close(self):
        self._db.close()
