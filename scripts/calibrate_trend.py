"""Research-only trend threshold calibration from locally cached five-minute candles.

Run after scripts.backfill and scripts.fetch_regime_futures. Uses completed bars,
an expanding chronological split and a 60-minute underlying-price outcome.
Does not change live settings or simulate trading P&L.
"""
from itertools import product
from pathlib import Path
import json

import numpy as np
import pandas as pd

from desk.config import load_free_float_shares
from desk.features import indicators as ind
from desk.regime import load_regime_config

BASE = Path('data/candles/minutes_5')


def read(path):
    d = pd.read_parquet(path).sort_values('ts').drop_duplicates('ts')
    return d.set_index('ts')


def build():
    spot = read(BASE / 'NIFTY_SPOT.parquet')
    spot = spot.between_time('09:15', '15:25')
    futs = [(pd.Timestamp(p.stem).date(), read(p)) for p in sorted(Path('data/regime_futures').glob('*.parquet'))]
    active = sorted(BASE.glob('NIFTY_FUT_23_NOV_26.parquet'))
    futs += [(pd.Timestamp('2026-11-23').date(), read(p)) for p in active]
    pieces = []
    for i, (expiry, frame) in enumerate(futs):
        first = futs[i - 1][0] if i else pd.Timestamp('2026-06-01').date()
        pieces.append(frame[(frame.index.date > first) & (frame.index.date <= expiry)].copy())
    fut = pd.concat(pieces).sort_index()
    fut['day'] = fut.index.date
    fut['vwap'] = (((fut.high + fut.low + fut.close) / 3 * fut.volume).groupby(fut.day).cumsum()
                   / fut.volume.groupby(fut.day).cumsum().replace(0, np.nan))
    # Previous close/OI must belong to the same contract, including after a roll.
    prevs = []
    for expiry, frame in futs:
        dates = frame.index.date
        eod = frame.groupby(dates)[['close', 'oi']].last().shift()
        p = frame[['close']].copy()
        p['prev_close'] = [eod.loc[d, 'close'] for d in dates]
        p['prev_oi'] = [eod.loc[d, 'oi'] for d in dates]
        p['expiry'] = expiry
        prevs.append(p)
    prev = pd.concat(prevs)
    prev = prev[prev.index.isin(fut.index)]
    # Select the same contract that produced each continuous futures bar.
    expiry_by_day = {d: min(e for e, _ in futs if e >= d) for d in set(fut.index.date)}
    prev = prev[[e == expiry_by_day[t.date()] for t, e in zip(prev.index, prev.expiry)]]
    fut = fut.join(prev[['prev_close', 'prev_oi']], how='left')
    pricechg = (fut.close / fut.prev_close - 1) * 100
    oichg = (fut.oi / fut.prev_oi - 1) * 100
    fut['vote'] = np.where((pricechg.abs() >= .05) & (oichg.abs() >= .5), np.sign(pricechg), 0)
    fut.loc[fut.prev_close.isna() | fut.prev_oi.isna() | (fut.prev_oi <= 0), 'vote'] = np.nan
    stocks = []
    caps = []
    advancing_caps = []
    for symbol, shares in load_free_float_shares().items():
        f = BASE / (symbol.replace('&', 'and') + '.parquet')
        stock = read(f).between_time('09:15', '15:25')
        day = stock.index.date
        eod = stock.groupby(day).close.last().shift()
        prior = pd.Series([eod.loc[d] for d in day], index=stock.index)
        stocks.append(((stock.close > prior).where(prior.notna())).rename(symbol))
        cap = (stock.close * shares).where(prior.notna())
        caps.append(cap.rename(symbol))
        advancing_caps.append(cap.where(stock.close > prior, 0).where(prior.notna()).rename(symbol))
    breadth = pd.concat(stocks, axis=1).reindex(spot.index)
    breadth_pct = breadth.astype(float).mean(axis=1) * 100
    breadth_pct[breadth.notna().sum(axis=1) < 50] = np.nan
    cap_frame = pd.concat(caps, axis=1).reindex(spot.index)
    adv_frame = pd.concat(advancing_caps, axis=1).reindex(spot.index)
    weighted_breadth = 100 * adv_frame.sum(axis=1, min_count=50) / cap_frame.sum(axis=1, min_count=50)
    s = spot.reset_index()
    ema = [ind.ema(s.close, n).to_numpy() for n in (9, 21, 50)]
    s['ema_vote'] = np.where((ema[0] > ema[1]) & (ema[1] > ema[2]), 1,
                             np.where((ema[0] < ema[1]) & (ema[1] < ema[2]), -1, 0))
    s = s.set_index('ts')
    d15 = spot.resample('15min', label='left', closed='left').agg(
        {'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum'}).dropna().reset_index()
    d15['adx'] = ind.adx(d15)
    d15['atr'] = ind.atr(d15)
    d15['ts'] += pd.Timedelta(minutes=10)  # index the completed 15m bar by its last 5m bar start
    s = s.join(d15.set_index('ts')[['adx', 'atr']], how='left')
    s[['adx', 'atr']] = s[['adx', 'atr']].ffill()
    opening = spot.between_time('09:15', '09:25').groupby(lambda t: t.date()).agg({'high': 'max', 'low': 'min'})
    s['or_high'] = [opening.loc[t.date(), 'high'] for t in s.index]
    s['or_low'] = [opening.loc[t.date(), 'low'] for t in s.index]
    s['or_vote'] = np.where(s.close > s.or_high, 1, np.where(s.close < s.or_low, -1, 0))
    s['fut_vote'] = fut.vote.reindex(s.index)
    s['vwap_vote'] = np.sign(fut.close.reindex(s.index) - fut.vwap.reindex(s.index))
    s['breadth'] = breadth_pct
    s['weighted_breadth'] = weighted_breadth
    s['breadth_vote'] = np.where(s.weighted_breadth >= 60, 1, np.where(s.weighted_breadth <= 40, -1, 0))
    s.loc[s.weighted_breadth.isna(), 'breadth_vote'] = np.nan
    s['score'] = s[['ema_vote', 'or_vote', 'fut_vote', 'vwap_vote', 'breadth_vote']].sum(axis=1, min_count=5)
    # Labels use the exact future 60-minute close within the same session.
    future = spot.close.reindex(s.index + pd.Timedelta(minutes=60)).to_numpy()
    s['future_move'] = future - s.close
    s['outcome'] = np.where(s.future_move > .5 * s.atr, 1, np.where(s.future_move < -.5 * s.atr, -1, 0))
    s.loc[s.future_move.isna(), 'outcome'] = np.nan
    # 09:30 etc are decision times; candle start is five minutes earlier.
    mask = (s.index.minute % 15 == 10) & (s.index.time >= pd.Timestamp('09:25').time()) & (s.index.time <= pd.Timestamp('14:10').time())
    s = s.loc[mask & (s.index.date >= pd.Timestamp('2026-07-28').date()) & (s.index.date <= pd.Timestamp('2026-10-27').date())]
    return s.dropna(subset=['score', 'adx', 'atr', 'outcome'])


def labels(s, params):
    low, high, minscore, strongscore = params
    score = s.score.to_numpy()
    adx = s.adx.to_numpy()
    return np.where((abs(score) < minscore) | ((adx < low) & (abs(score) < strongscore)), 0,
                    np.where((abs(score) >= strongscore) & (adx >= high), 2 * np.sign(score), np.sign(score)))


def metrics(s, params):
    classes = labels(s, params)
    prediction = np.sign(classes)
    outcome = s.outcome.to_numpy()
    recalls = [float(np.mean(prediction[outcome == i] == i)) if np.any(outcome == i) else 0 for i in (-1, 0, 1)]
    strengths = {}
    for name, mask in [('ordinary', abs(classes) == 1), ('strong', abs(classes) == 2)]:
        strengths[name] = {'count': int(mask.sum()),
                           'correct_direction': round(float(np.mean(prediction[mask] == outcome[mask])), 4) if mask.any() else None,
                           'mean_signed_move_atr': round(float(np.mean(prediction[mask] * s.future_move.to_numpy()[mask] / s.atr.to_numpy()[mask])), 4) if mask.any() else None}
    return {'balanced_accuracy': round(float(np.mean(recalls)), 4), 'recall_down_range_up': [round(v, 4) for v in recalls],
            'directional_accuracy': round(float(np.mean(prediction[prediction != 0] == outcome[prediction != 0])), 4) if np.any(prediction != 0) else None,
            'counts': {str(k): int(v) for k, v in zip(*np.unique(classes, return_counts=True))}, 'strengths': strengths}


def main():
    s = build()
    days = sorted(set(s.index.date))
    if len(days) < 40:
        raise RuntimeError(f'Insufficient complete sessions: {len(days)}')
    split = days[int(len(days) * .7)]
    train, test = s[s.index.date < split], s[s.index.date >= split]
    current = (20, 30, 2, 4)
    # Hold strong gates fixed: strong ADX changes strength labels without changing
    # direction, while the strong score also affects the low-ADX range gate.
    candidates = [(low, 30, score, 4) for low, score in product([15, 20, 25, 30], [1, 2, 3])]
    ranking = sorted(((metrics(train, p)['balanced_accuracy'], p) for p in candidates), reverse=True)
    best = ranking[0][1]
    result = {'sessions': len(days), 'samples': len(s), 'train_dates': [str(days[0]), str(train.index[-1].date())],
              'holdout_dates': [str(split), str(days[-1])], 'train_samples': len(train), 'holdout_samples': len(test),
              'objective': 'balanced accuracy for down/range/up; 60-minute close move versus 0.5 ATR(15m)',
              'current': {'parameters': current, 'train': metrics(train, current), 'holdout': metrics(test, current)},
              'best_training': {'parameters': best, 'train': metrics(train, best), 'holdout': metrics(test, best)},
              'ranking': ranking}
    out = Path('data/regime_trend_results.json')
    out.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
