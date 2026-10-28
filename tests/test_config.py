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


def test_constituent_weights_fall_back_to_file():
    from desk.config import load_constituent_weights

    w = load_constituent_weights({"universe": {}})
    assert w["HDFCBANK"] > w["SUNPHARMA"] > 0 and len(w) == 15
    assert load_constituent_weights({"universe": {"constituent_weights": {"X": 1.0}}}) == {"X": 1.0}
