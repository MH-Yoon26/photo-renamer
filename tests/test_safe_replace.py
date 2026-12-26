import os

import pytest

from photo_renamer import safe_replace


def test_retries_while_file_is_locked(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("new")
    b.write_text("old")
    real, calls = os.replace, []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("locked")
        real(src, dst)

    monkeypatch.setattr(safe_replace.os, "replace", flaky)
    monkeypatch.setattr(safe_replace.time, "sleep", lambda s: None)
    safe_replace.replace(a, b)
    assert b.read_text() == "new" and len(calls) == 3


def test_still_locked_raises(tmp_path, monkeypatch):
    def locked(src, dst):
        raise PermissionError("locked")

    monkeypatch.setattr(safe_replace.os, "replace", locked)
    monkeypatch.setattr(safe_replace.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError):
        safe_replace.replace(tmp_path / "a", tmp_path / "b")
