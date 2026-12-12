"""폴더 이름에서 날짜·인물·장소 단서 읽기.

예) 030503_아빠,엄마_안면도  -> 2003-05-03, [아빠, 엄마], 안면도
    20240503_제주도          -> 2024-05-03, [], 제주도
    2024-05-03 제주도        -> 2024-05-03, [], 제주도

오래된 디지털카메라는 시계가 맞지 않는 경우가 많아서(예: 2003년 여행 사진이
EXIF에는 2002-07-05로 기록), 폴더 날짜와 크게 다르면 폴더 날짜를 믿는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

_DATE_PREFIX = re.compile(
    r"^(?:(?P<y4>(?:19|20)\d{2})[-.]?(?P<m4>\d{2})[-.]?(?P<d4>\d{2})"
    r"|(?P<y2>\d{2})(?P<m2>\d{2})(?P<d2>\d{2}))"
    r"(?:[_\s\-]+(?P<rest>.*))?$"
)
_PEOPLE_SEP = re.compile(r"\s*[,，、&+]\s*")


@dataclass
class FolderHint:
    day: date | None = None
    people: list[str] = field(default_factory=list)
    place: str = ""


def parse_folder_name(name: str) -> FolderHint:
    # "[070609-안면도]" 처럼 괄호로 감싼 이름도 허용
    name = name.strip()
    if name[:1] in "[(（【" and name[-1:] in "])）】":
        name = name[1:-1].strip()
    m = _DATE_PREFIX.match(name)
    if not m:
        return FolderHint()
    try:
        if m.group("y4"):
            day = date(int(m.group("y4")), int(m.group("m4")), int(m.group("d4")))
        else:
            yy = int(m.group("y2"))
            year = 2000 + yy if yy <= date.today().year % 100 else 1900 + yy
            day = date(year, int(m.group("m2")), int(m.group("d2")))
    except ValueError:
        return FolderHint()
    rest = (m.group("rest") or "").strip()
    parts = [p.strip() for p in rest.split("_") if p.strip()]
    people: list[str] = []
    place = ""
    if len(parts) >= 2:
        people = [p for p in _PEOPLE_SEP.split(parts[0]) if p]
        place = " ".join(parts[1:])
    elif len(parts) == 1:
        if _PEOPLE_SEP.search(parts[0]):  # "아빠,엄마" 처럼 쉼표가 있으면 인물
            people = [p for p in _PEOPLE_SEP.split(parts[0]) if p]
        else:
            place = parts[0]
    return FolderHint(day=day, people=people, place=place)
