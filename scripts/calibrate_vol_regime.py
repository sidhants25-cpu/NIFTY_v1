"""Replay cheap/fair/rich volatility regimes using expired option candles.

Historical candle closes stand in for option quotes. This is a volatility
research proxy, not an executable-options backtest.
"""
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from desk.features.indicators import realized_vol_cc
from desk.features.options import implied_vol
from scripts.calibrate_trend import read
from scripts.calibrate_vix_expansion import observations

ROOT = Path('data/vix_six_month')


def prepare():
    data = observations(ROOT, ROOT / 'INDIA_VIX_daily_long.parquet', '2026-04-28', '2026-10-27')
    data['future_rv'] = np.sqrt(data.future_variance * 252 * 375 / 60) * 100
    spot = read(ROOT / 'NIFTY_SPOT.parquet').close
    vix = read(ROOT / 'INDIA_VIX.parquet').close
    vd = read(ROOT / 'INDIA_VIX_daily_long.parquet')
    sd = read(ROOT / 'NIFTY_SPOT_daily_long.parquet')
    vd.index = pd.to_datetime(vd.index.date)
    sd.index = pd.to_datetime(sd.index.date)
    rv20 = realized_vol_cc(sd.close, 20).shift() * 100
    rv_by_day = rv20.to_dict()
    daily_vix = vd.close
    rows = []
    files = sorted((ROOT / 'options').glob('*'))
    for folder in files:
        expiry = pd.Timestamp(folder.name).date()
        series = {}
        for path in folder.glob('*.parquet'):
            strike, side = path.stem.split('_')
            df = read(path)
            # Ignore synthetic or stale zero-volume bars rather than pricing them.
            series[(float(strike), side)] = df.close.where(df.volume > 0)
        if not series:
            continue
        prices = pd.DataFrame(series)
        prices.columns = pd.MultiIndex.from_tuples(prices.columns)
        sample = data[data.index.isin(prices.index)]
        strikes = sorted(set(prices.columns.get_level_values(0)))
        for ts, row in sample.iterrows():
            day = pd.Timestamp(ts.date())
            previous_vix = daily_vix.loc[daily_vix.index < day].iloc[-252:]
            if len(previous_vix) != 252 or day not in rv_by_day or not np.isfinite(rv_by_day[day]):
                continue
            current_spot, current_vix = spot.loc[ts], vix.loc[ts]
            pctl = 100 * (previous_vix <= current_vix).mean()
            now = ts + pd.Timedelta(minutes=5)
            expiry_time = pd.Timestamp(f'{expiry} 15:30', tz=ts.tz)
            t = (expiry_time - now).total_seconds() / (365 * 86400)
            if t <= 0:
                continue
            near = sorted(strikes, key=lambda x: abs(x - current_spot))[:5]
            candle = prices.loc[ts]
            fwds = []
            for k in near:
                c, p = candle.get((k, 'CE'), np.nan), candle.get((k, 'PE'), np.nan)
                if np.isfinite(c) and np.isfinite(p) and c > 0 and p > 0:
                    fwds.append(k + (c - p) * math.exp(.065 * t))
            atm = min(strikes, key=lambda x: abs(x - current_spot))
            c, p = candle.get((atm, 'CE'), np.nan), candle.get((atm, 'PE'), np.nan)
            if len(fwds) < 3 or not np.isfinite(c) or not np.isfinite(p) or c <= 0 or p <= 0:
                continue
            fwd = float(np.median(fwds))
            civ, piv = implied_vol(c, fwd, atm, t, .065, 'CE'), implied_vol(p, fwd, atm, t, .065, 'PE')
            if civ is None or piv is None:
                continue
            iv = 50 * (civ + piv)
            rows.append({'ts': ts, 'expiry': str(expiry), 'iv': iv, 'iv_pctl': pctl,
                         'vrp': iv - rv_by_day[day], 'vix_change_pct': row.vix_change_pct,
                         'future_rv': row.future_rv})
    return pd.DataFrame(rows).set_index('ts').sort_index(), len(data)


def summary(frame, cheap, rich):
    # Expanding is first in the desk's classifier and is held at its fixed 5%.
    label = np.where(frame.vix_change_pct >= 5, 'EXPANDING',
                     np.where(frame.iv_pctl <= cheap, 'CHEAP',
                              np.where((frame.iv_pctl >= rich) & (frame.vrp > 0), 'RICH', 'FAIR')))
    output = {}
    for name in ('CHEAP', 'FAIR', 'RICH', 'EXPANDING'):
        subset = frame[label == name]
        spread = subset.future_rv - subset.iv
        output[name] = {'observations': len(subset), 'sessions': len(set(subset.index.date)),
                        'realized_above_iv_pct': round(float((spread > 0).mean() * 100), 2) if len(subset) else None,
                        'median_realized_minus_iv_vol_points': round(float(spread.median()), 2) if len(subset) else None}
    return output


def main():
    data, total = prepare()
    if data.empty:
        raise RuntimeError('No option-IV observations reconstructed')
    days = sorted(set(data.index.date))
    split = days[int(len(days) * .7)]
    train, holdout = data[data.index.date < split], data[data.index.date >= split]
    params = [(15, 60), (25, 60), (35, 60), (25, 50), (25, 70), (25, 80)]
    report = {'eligible_observations': total, 'reconstructed': len(data),
              'sessions': len(days), 'train_dates': [str(days[0]), str(train.index[-1].date())],
              'holdout_dates': [str(split), str(days[-1])],
              'method': 'VIX percentile from previous 252 daily closes, ATM IV from expired option candle closes, '
                        'VRP against previous 20 daily closes; future realized vol annualized from 60-minute five-minute returns',
              'results': [{'cheap': c, 'rich': r, 'train': summary(train, c, r), 'holdout': summary(holdout, c, r)}
                          for c, r in params]}
    (ROOT / 'vol_regime_observations.parquet').parent.mkdir(exist_ok=True)
    data.to_parquet(ROOT / 'vol_regime_observations.parquet')
    Path('data/regime_vol_six_month_results.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
