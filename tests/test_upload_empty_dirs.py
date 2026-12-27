from pathlib import Path

from photo_renamer.upload import _remove_empty_dirs


def test_read_only_empty_folder_is_removed(tmp_path, monkeypatch):
    d = tmp_path / "[090606] 롯데월드"
    d.mkdir()
    real, calls = Path.rmdir, []

    def rmdir(self):
        calls.append(self)
        if len(calls) == 1:
            raise PermissionError("read only")
        real(self)

    monkeypatch.setattr(Path, "rmdir", rmdir)
    _remove_empty_dirs(d, lambda p: None)
    assert not d.exists() and len(calls) == 2


def test_failure_is_shown(tmp_path, monkeypatch, capsys):
    d = tmp_path / "[090606] 롯데월드"
    d.mkdir()

    def rmdir(self):
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "rmdir", rmdir)
    _remove_empty_dirs(d, lambda p: None)
    assert "locked" in capsys.readouterr().out
