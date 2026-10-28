import os

from desk.config import load_dotenv


def test_dotenv_does_not_override_existing(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# comment\nNDESK_A="one"\nNDESK_B=two\n')
    monkeypatch.setenv("NDESK_B", "already")
    monkeypatch.delenv("NDESK_A", raising=False)
    load_dotenv(env)
    assert os.environ["NDESK_A"] == "one" and os.environ["NDESK_B"] == "already"
    monkeypatch.delenv("NDESK_A")


def test_events_and_groups_load_from_config():
    from datetime import date

    from desk.config import load_events, load_groups

    assert load_events(date(2026, 10, 28)) == [e for e in load_events() if str(e["date"]) == "2026-10-28"]
    assert "HDFCBANK" in load_groups()["BANKS"]
