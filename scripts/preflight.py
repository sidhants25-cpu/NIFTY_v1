"""Read-only paper desk checks. Use --smoke for paid model and Upstox API calls."""
from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import shutil
from datetime import date, time
from pathlib import Path

from desk.clock import now_ist
from desk.config import ROOT, load_dotenv, load_events, load_settings


def check(day: date, smoke: bool = False, trader_smoke: bool = False) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    def fail(message):
        errors.append(message)
    for name in ('httpx', 'websockets', 'google.protobuf', 'pandas', 'openpyxl', 'pyarrow', 'yaml', 'pydantic', 'desk.upstox.proto.MarketDataFeed_pb2'):
        try:
            importlib.import_module(name)
        except Exception:
            fail(f'Cannot import {name}; install requirements or run python -m scripts.fetch_proto')
    try:
        cfg = load_settings()
        if cfg.get('mode') != 'paper':
            fail('Set mode: paper in config/settings.yaml before launching')
        risk = cfg.get('risk', {})
        if risk.get('capital') != 200000:
            fail('Expected paper risk.capital of Rs 200000; review config/settings.yaml')
        for key in ('capital', 'max_daily_loss_pct', 'max_weekly_loss_pct', 'loss_per_lot_at_stop',
                    'max_expiry_loss_per_trade', 'max_capital_in_use', 'spread_margin_per_lot',
                    'max_open_structures', 'max_lots_per_structure', 'losing_streak_one_lot',
                    'max_tick_age_s', 'reprice_tolerance_pct'):
            value = risk.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                fail(f'risk.{key} must be a finite positive number')
        try:
            before, after, expiry, flat = (time.fromisoformat(str(risk[k])) for k in
                                            ('no_entry_before', 'no_entry_after', 'no_entry_after_expiry_day', 'force_flat'))
            if not (before < expiry <= after < flat):
                raise ValueError('incoherent windows')
        except (KeyError, ValueError, TypeError):
            fail('Check risk entry times: no_entry_before < expiry cutoff <= normal cutoff < force_flat')
        if risk.get('intraday_only') is not True:
            fail('Set risk.intraday_only: true for the paper session')
    except Exception:
        fail('Cannot load settings or constituent workbook; check config/settings.yaml and NIFTY_FF.xlsx')
        cfg = {}
    load_dotenv()
    if not os.environ.get('UPSTOX_ACCESS_TOKEN'):
        fail('Set a fresh UPSTOX_ACCESS_TOKEN for the session')
    try:
        from desk.agents.llm import analyst_transport_from_env
        analyst = analyst_transport_from_env()
    except Exception:
        analyst = None
        fail('Analyst transport unavailable; check DESK_LLM_BACKEND, DESK_MODEL, API key and reasoning effort')
    backend = os.environ.get('DESK_TRADER_BACKEND', 'interactive').lower()
    if backend == 'interactive':
        if not shutil.which('claude'):
            fail('Claude Code executable not found on PATH for interactive trader')
        warnings.append('Interactive trader requires an open Claude Code session running /loop 1m /desk-round; availability and quota are not checked')
        if not (ROOT / '.claude/commands/desk-round.md').exists():
            fail('Install /desk-round: python -m scripts.install_claude_commands')
    elif backend == 'deepseek':
        pass  # same transport as the analysts, checked above
    elif backend == 'claude_code':
        if not shutil.which('claude'):
            fail('Claude Code executable not found on PATH for headless trader')
    elif backend == 'anthropic_api':
        if not os.environ.get('ANTHROPIC_API_KEY'):
            fail('Set ANTHROPIC_API_KEY for the configured trader')
        try:
            importlib.import_module('anthropic')
        except ImportError:
            fail('Install anthropic for the configured trader')
    else:
        fail('Unknown DESK_TRADER_BACKEND; use interactive, deepseek, claude_code or anthropic_api')
    storage = ROOT / cfg.get('storage', {}).get('dir', 'data')
    state = storage / 'desk/state.json'
    if state.exists():
        try:
            saved = json.loads(state.read_text(encoding='utf-8'))
            saved_day = date.fromisoformat(saved['date'])
            if not isinstance(saved['open_positions'], list):
                raise ValueError('invalid positions')
            if saved_day != day and saved['open_positions']:
                fail(f'Unresolved paper positions from {saved_day}; reconcile before a new session')
        except (OSError, ValueError, KeyError, TypeError):
            fail('Cannot read saved desk state; inspect data/desk/state.json before launching')
    try:
        from desk.agents.daycontext import load_plan
        if not load_plan(storage / 'briefs', day):
            warnings.append(f'No usable day plan for {day}; run python -m scripts.morning_brief on the session day')
    except Exception:
        warnings.append(f'Cannot load day plan for {day}; inspect or regenerate it')
    try:
        if not load_events():
            warnings.append('Events calendar is empty; review config/events.yaml before the session')
    except Exception:
        fail('Cannot read config/events.yaml; inspect its format')
    if smoke:
        if os.environ.get('UPSTOX_ACCESS_TOKEN'):
            try:
                from desk.upstox.client import UpstoxClient
                client = UpstoxClient(os.environ['UPSTOX_ACCESS_TOKEN'])
                try:
                    client.ltp([cfg.get('universe', {}).get('index_key', 'NSE_INDEX|Nifty 50')])
                finally:
                    client.close()
            except Exception:
                fail('Upstox read-only LTP smoke failed; verify the fresh token and API connectivity')
        if analyst:
            try:
                reply = analyst('Return JSON.', 'Return {"ok": true}.', {'type': 'object', 'properties': {'ok': {'type': 'boolean'}}, 'required': ['ok']})
                if json.loads(reply).get('ok') is not True:
                    raise ValueError('unexpected response')
            except Exception:
                fail('Analyst model smoke failed; verify model, credentials, quota and gateway connectivity')
        warnings.append('Smoke does not test the head trader or guarantee future quota or feed availability')
    if trader_smoke:
        if backend == 'interactive':
            warnings.append('Interactive trader smoke skipped: session and quota must be verified in Claude Code; no handoff was sent')
        elif backend in ('claude_code', 'anthropic_api'):
            try:
                from desk.agents.llm import trader_transport_from_env
                trader = trader_transport_from_env()
                schema = {'type': 'object', 'properties': {'ok': {'type': 'boolean'}}, 'required': ['ok']}
                reply = trader('Return JSON.', 'Return {"ok": true}.', schema)
                if json.loads(reply).get('ok') is not True:
                    raise ValueError('unexpected response')
            except Exception:
                fail('Trader model smoke failed; verify configured backend, model, credentials, quota and connectivity')
    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', type=date.fromisoformat, default=None, help='session date YYYY-MM-DD (default: today IST)')
    parser.add_argument('--smoke', action='store_true', help='make read-only Upstox and paid analyst model calls')
    parser.add_argument('--trader-smoke', action='store_true', help='make a paid call to the configured noninteractive trader')
    args = parser.parse_args()
    day = args.date or now_ist().date()
    errors, warnings = check(day, args.smoke, args.trader_smoke)
    print(f'Paper preflight for {day} ({"network smoke" if args.smoke or args.trader_smoke else "offline"})')
    for message in warnings:
        print(f'WARNING: {message}')
    for message in errors:
        print(f'ERROR: {message}')
    print('FAILED' if errors else 'PASS: local checks only; review warnings')
    return bool(errors)


if __name__ == '__main__':
    raise SystemExit(main())
