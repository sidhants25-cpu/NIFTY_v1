"""atomic_write retries a locked rename; write_status never stops the desk (L3, 30 Oct crash)."""
import json
import os
import sys
import threading

import pytest

import desk.files as files
from desk.agents.handoff import write_status


def flaky_replace(fails: int):
    """os.replace that raises PermissionError `fails` times, then works."""
    real, calls = os.replace, {"n": 0}

    def replace(src, dst):
        calls["n"] += 1
        if calls["n"] <= fails:
            raise PermissionError(5, "Access is denied")
        real(src, dst)
    return replace, calls


def test_atomic_write_retries_a_locked_rename(tmp_path, monkeypatch):
    replace, calls = flaky_replace(fails=2)
    monkeypatch.setattr(files.os, "replace", replace)
    monkeypatch.setattr(files.time, "sleep", lambda s: None)
    files.atomic_write(tmp_path / "a.json", "new")
    assert (tmp_path / "a.json").read_text(encoding="utf-8") == "new"
    assert calls["n"] == 3


def test_atomic_write_raises_after_the_last_try(tmp_path, monkeypatch):
    replace, calls = flaky_replace(fails=99)
    monkeypatch.setattr(files.os, "replace", replace)
    monkeypatch.setattr(files.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError):
        files.atomic_write(tmp_path / "a.json", "new")
    assert calls["n"] == files.REPLACE_TRIES


def test_write_status_logs_and_carries_on_when_the_file_stays_locked(tmp_path, monkeypatch, caplog):
    (tmp_path / "status.json").write_text('{"time": "old"}', encoding="utf-8")
    replace, _ = flaky_replace(fails=99)
    monkeypatch.setattr(files.os, "replace", replace)
    monkeypatch.setattr(files.time, "sleep", lambda s: None)
    assert write_status({"time": "new"}, root=tmp_path) is False
    assert "status.json not written" in caplog.text
    assert json.loads((tmp_path / "status.json").read_text(encoding="utf-8")) == {"time": "old"}


@pytest.mark.skipif(sys.platform != "win32", reason="the lock is Windows behaviour")
def test_a_reader_holding_status_json_open_no_longer_crashes_the_write(tmp_path):
    """The 30 Oct crash for real: a reader has status.json open while the desk replaces it."""
    path = tmp_path / "status.json"
    path.write_text('{"time": "old"}', encoding="utf-8")
    reader = open(path, encoding="utf-8")
    threading.Timer(0.08, reader.close).start()
    assert write_status({"time": "new"}, root=tmp_path) is True
    assert json.loads(path.read_text(encoding="utf-8")) == {"time": "new"}
