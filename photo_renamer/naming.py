"""새 파일명 만들기.

형식: YYYY-MM-DD_HHMM[_장소][_인물1-인물2][_상황].확장자
예:   2024-05-03_1430_제주시_엄마-지우_바닷가산책.jpg
"""
from __future__ import annotations

import re
from datetime import datetime

_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SPACES = re.compile(r"\s+")
# 이 앱이 만든 이름인지 판별 (다시 실행할 때 이미 정리된 파일 인식용)
OUR_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{4}(?:_.*)?$")

MAX_PART = 40  # 한 요소당 최대 글자수
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def clean_part(text: str) -> str:
    text = _ILLEGAL.sub("", text or "")
    text = text.replace("_", " ")  # '_' 는 구분자로만 사용
    text = _SPACES.sub(" ", text).strip(" .")
    return text[:MAX_PART].strip(" .")


def build_stem(taken: datetime, place: str = "", people: list[str] | None = None, situation: str = "") -> str:
    parts = [taken.strftime("%Y-%m-%d_%H%M")]
    place = clean_part(place)
    if place:
        parts.append(place)
    names = [clean_part(p).replace("-", " ") for p in (people or [])]
    names = [n for n in names if n]
    if names:
        parts.append("-".join(names))
    situation = clean_part(situation).replace(" ", "")
    if situation:
        parts.append(situation)
    stem = "_".join(parts)
    if stem.upper() in _WIN_RESERVED:
        stem += "_"
    return stem


def with_counter(stem: str, n: int) -> str:
    return stem if n <= 1 else f"{stem} ({n})"


def strip_counter(stem: str) -> str:
    return re.sub(r" \(\d+\)$", "", stem)
