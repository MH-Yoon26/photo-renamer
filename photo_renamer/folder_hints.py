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
    situation: str = ""
    photographer: str = ""


_TAKEN_BY = re.compile(r"^(.+?)\s*(?:이|가)?\s*찍은\s*(?:사진|것)?$")
# 장소가 아니라 상황으로 볼 말 (예: 070626_물병하나 놀이)
SITUATION_WORDS = ("놀이", "파티", "생일", "잔치", "산책", "운동회", "발표회", "공연", "졸업", "입학",
                   "돌잔치", "백일", "결혼", "제사", "차례", "명절", "설날", "추석", "크리스마스", "소풍",
                   "캠핑", "목욕", "식사", "외식", "놀기", "체험", "행사", "대회", "모임", "쇼", "공연", "뮤지컬", "전시", "놀러", "다녀오는 길", "가는 길", "오는 길", "등산", "여행", "견학", "외출", "들과")


_PLACE_THEN_SITUATION = re.compile(
    r"^(.*?(?:집|댁|공원|센터|농장|역|학교|유치원|어린이집|식당|휴게소|해수욕장|박물관|놀이터|산))\s+(.+)$")


def parse_folder_name(name: str, known: frozenset[str] | set[str] = frozenset()) -> FolderHint:
    # "[070609-안면도]" 처럼 괄호로 감싼 이름도 허용
    name = name.strip()
    if name[:1] in "[(（【" and name[-1:] in "])）】":
        name = name[1:-1].strip()
    # "[070802] 경림 집", "[070825-드로잉쇼_장소 불명" (괄호 하나만 있거나 괄호 뒤에 장소)
    if name[:1] in "[(（【":
        name = name[1:].strip()
        name = re.sub(r"^(\d{6}|\d{8}|\d{4}[-.]\d{2}[-.]\d{2})\s*[\])）】]\s*", r"\1_", name).strip()
        if name.count("(") < name.count(")") or name[-1:] in "]）】":
            name = name[:-1].strip()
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
    parts = [p.strip() for p in re.split(r"[_\-]+", rest) if p.strip()]
    people: list[str] = []
    place = ""
    situation: list[str] = []
    photographer = ""
    for part in parts:
        # "조정민(민형의 사촌동생)" 같은 괄호 설명은 지운다
        part = re.sub(r"\s*[(（][^)）]*[)）]", "", part).strip()
        part = re.sub(r"^(117|126)(?=$|[\s,])", r"\1동", part)  # "117 놀이터" -> "117동 놀이터" (우리집)
        if not part:
            continue
        # "삼성어린이박물관 다녀 옴" -> "삼성어린이박물관" (다녀옴은 덧말)
        part = re.sub(r"\s*(?:에\s*)?다녀\s*(?:옴|왔음|왔다|오다|온\s*날)$", "", part).strip() or part
        if re.fullmatch(r"(?:장소\s*)?(?:불명|모름|미상|\?+)", part):  # "장소 불명" -> 장소 비움
            continue
        m = _TAKEN_BY.match(part)
        if m:  # "세형이 찍은 사진" -> 찍은 사람 (인물 아님)
            photographer = m.group(1)
            continue
        tokens = [t for t in _PEOPLE_SEP.split(part) if t]
        words = [w for w in re.split(r"[\s,，、&+]+", part) if w]
        # 쉼표로 나뉜 조각이 모두 한 낱말일 때만 사람 목록 ("일산 탄현동 화석,개홍 집"은 장소)
        name_list = (len(tokens) > 1 and all(" " not in t or t in known for t in tokens)
                     and not any(re.search(r"\d", t) for t in tokens))  # "117동 & 놀이터"는 사람 아님
        if (name_list and not people) or (words and all(w in known for w in words)):
            people += [w for w in (words if all(w in known for w in words) else tokens) if w not in people]
            continue
        if len(tokens) == 2 and not place:  # "경미 병원 걷기대회, 월드컵경기장" -> 상황 + 장소
            is_sit = [any(k in t.replace("놀이터", "") for k in SITUATION_WORDS) for t in tokens]
            where = tokens[is_sit.index(False)] if sum(is_sit) == 1 else ""
            if where and not any(w in known for w in where.split()):
                place = where
                situation.append(tokens[is_sit.index(True)])
                continue
        if any(k in part.replace("놀이터", "") for k in SITUATION_WORDS):  # 놀이터는 장소
            # "연우 집 놀러 감" -> 장소 "연우 집" + 상황 "놀러 감"
            m = _PLACE_THEN_SITUATION.match(part)
            if m and not place and not part.endswith("길") and not any(k in m.group(1) for k in SITUATION_WORDS):
                place, part = m.group(1).strip(), m.group(2).strip()
            situation.append(part)
            continue
        if not place:
            place = _PEOPLE_SEP.sub("·", part)
        else:
            situation.append(part)
    return FolderHint(day=day, people=people, place=place, situation=" ".join(situation),
                      photographer=photographer)
