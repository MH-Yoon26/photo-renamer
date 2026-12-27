import pytest

from photo_renamer.folder_hints import parse_folder_name


@pytest.mark.parametrize("name,place,situation", [
    ("[090409] 117", "117동", ""),
    ("090524 117 놀이터", "117동 놀이터", ""),
    ("[090208] 117동 놀이터", "117동 놀이터", ""),
    ("[090523] 경미 병원 걷기대회, 월드컵경기장", "월드컵경기장", "경미 병원 걷기대회"),
    ("[080914] 117동, 추석 음식 준비", "117동", "추석 음식 준비"),
    ("[090516] 경미 병원 동료들과", "", "경미 병원 동료들과"),
    ("090503 외출", "", "외출"),
    ("[090726] 북한산 산책", "북한산", "산책"),
    ("090404 뽀로로 실내놀이터", "뽀로로 실내놀이터", ""),
])
def test_2009_names(name, place, situation):
    h = parse_folder_name(name, {"수하", "경미", "민형"})
    assert (h.place, h.situation, h.people) == (place, situation, [])
