import json
from datetime import date

from scripts import preflight


def test_prior_positions_block_new_day(tmp_path, monkeypatch):
    storage = tmp_path / 'data'
    state = storage / 'desk' / 'state.json'
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({'date': '2026-10-29', 'open_positions': [{}]}))
    monkeypatch.setattr(preflight, 'ROOT', tmp_path)
    monkeypatch.setattr(preflight, 'load_settings', lambda: {'mode': 'paper', 'risk': {'capital': 200000}, 'storage': {'dir': 'data'}})
    monkeypatch.setattr(preflight, 'load_events', lambda: [])
    monkeypatch.setenv('UPSTOX_ACCESS_TOKEN', 'test')
    errors, warnings = preflight.check(date(2026, 10, 30))
    assert any('Unresolved paper positions' in e for e in errors)
    assert any('Events calendar is empty' in w for w in warnings)


def test_live_and_wrong_capital_block(tmp_path, monkeypatch):
    monkeypatch.setattr(preflight, 'ROOT', tmp_path)
    monkeypatch.setattr(preflight, 'load_settings', lambda: {'mode': 'live', 'risk': {'capital': 1}})
    monkeypatch.setattr(preflight, 'load_events', lambda: [])
    errors, _ = preflight.check(date(2026, 10, 30))
    assert any('mode: paper' in e for e in errors)
    assert any('200000' in e for e in errors)


def test_corrupt_state_and_missing_token(tmp_path, monkeypatch):
    state = tmp_path / 'data' / 'desk' / 'state.json'
    state.parent.mkdir(parents=True)
    state.write_text('{broken')
    monkeypatch.setattr(preflight, 'ROOT', tmp_path)
    monkeypatch.setattr(preflight, 'load_dotenv', lambda: None)
    monkeypatch.setattr(preflight, 'load_settings', lambda: {'mode': 'paper', 'risk': {'capital': 200000}})
    monkeypatch.setattr(preflight, 'load_events', lambda: [])
    monkeypatch.delenv('UPSTOX_ACCESS_TOKEN', raising=False)
    errors, _ = preflight.check(date(2026, 10, 30))
    assert any('Cannot read saved desk state' in e for e in errors)
    assert any('UPSTOX_ACCESS_TOKEN' in e for e in errors)


def test_missing_dependency_and_invalid_risk(tmp_path, monkeypatch):
    real_import = preflight.importlib.import_module
    def import_module(name):
        if name == 'pyarrow':
            raise ImportError('missing')
        return real_import(name)
    monkeypatch.setattr(preflight.importlib, 'import_module', import_module)
    monkeypatch.setattr(preflight, 'ROOT', tmp_path)
    monkeypatch.setattr(preflight, 'load_settings', lambda: {'mode': 'paper', 'risk': {'capital': 200000, 'max_daily_loss_pct': float('nan')}})
    monkeypatch.setattr(preflight, 'load_events', lambda: [])
    errors, _ = preflight.check(date(2026, 10, 30))
    assert any('Cannot import pyarrow' in e for e in errors)
    assert any('risk.max_daily_loss_pct' in e for e in errors)
    assert any('risk entry times' in e for e in errors)


def test_interactive_trader_smoke_does_not_call_transport(tmp_path, monkeypatch):
    monkeypatch.setattr(preflight, 'ROOT', tmp_path)
    monkeypatch.setenv('DESK_TRADER_BACKEND', 'interactive')
    monkeypatch.setattr(preflight, 'load_settings', lambda: {'mode': 'paper', 'risk': {'capital': 200000}})
    monkeypatch.setattr(preflight, 'load_events', lambda: [])
    _, warnings = preflight.check(date(2026, 10, 30), trader_smoke=True)
    assert any('smoke skipped' in w for w in warnings)
