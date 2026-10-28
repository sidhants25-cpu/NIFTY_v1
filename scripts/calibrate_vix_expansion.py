"""Research the VIX expansion threshold using completed intraday candles.

The binary outcome is high subsequent 60-minute realized volatility: the sum
of squared five-minute NIFTY log returns is above the 75th percentile observed
at the same decision time in the training sessions. Thresholds are never fit
on the holdout. This is an index-volatility study, not an options P&L test.
"""
import json
import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.calibrate_trend import BASE, read


def observations(candles_dir=BASE, daily_path=Path('data/candles/days_1/INDIA_VIX.parquet'),
                 start='2026-07-28', end='2026-10-27'):
    spot = read(candles_dir / 'NIFTY_SPOT.parquet').between_time('09:15', '15:25')
    vix = read(candles_dir / 'INDIA_VIX.parquet').between_time('09:15', '15:25')
    daily = read(daily_path)
    previous_vix = daily.groupby(daily.index.date).close.last().shift()
    aligned_vix = vix.close.reindex(spot.index)
    prev = pd.Series([previous_vix.get(t.date(), np.nan) for t in spot.index], index=spot.index)
    chg = (aligned_vix / prev - 1) * 100
    # Each timestamp marks the beginning of a completed five-minute candle.
    # The decision is at its end; only subsequent closes enter the outcome.
    log_close = np.log(spot.close)
    squared = []
    for offset in range(1, 13):
        now = log_close.reindex(spot.index + pd.Timedelta(minutes=5 * offset)).to_numpy()
        prior = log_close.reindex(spot.index + pd.Timedelta(minutes=5 * (offset - 1))).to_numpy()
        squared.append((now - prior) ** 2)
    future_variance = np.sum(np.stack(squared), axis=0)
    frame = pd.DataFrame({'vix_change_pct': chg, 'future_variance': future_variance}, index=spot.index)
    mask = ((frame.index.minute % 15 == 10)
            & (frame.index.time >= pd.Timestamp('09:25').time())
            & (frame.index.time <= pd.Timestamp('14:10').time())
            & (frame.index.date >= pd.Timestamp(start).date())
            & (frame.index.date <= pd.Timestamp(end).date()))
    return frame.loc[mask].dropna()


def describe(frame, threshold):
    flagged = frame.vix_change_pct >= threshold
    actual = frame.high_vol
    n_flagged = int(flagged.sum())
    n_high = int(actual.sum())
    return {'threshold_pct': threshold, 'observations': len(frame),
            'trigger_count': n_flagged, 'trigger_pct': round(100 * flagged.mean(), 2),
            'high_vol_count': n_high,
            'high_vol_on_trigger_pct': round(100 * actual[flagged].mean(), 2) if n_flagged else None,
            'high_vol_without_trigger_pct': round(100 * actual[~flagged].mean(), 2) if (~flagged).any() else None,
            'high_vol_detected_pct': round(100 * (actual & flagged).sum() / n_high, 2) if n_high else None,
            'trigger_sessions': int(len(set(frame.index[flagged].date)))}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--candles-dir', type=Path, default=BASE)
    parser.add_argument('--daily-path', type=Path, default=Path('data/candles/days_1/INDIA_VIX.parquet'))
    parser.add_argument('--start', default='2026-07-28')
    parser.add_argument('--end', default='2026-10-27')
    parser.add_argument('--output', type=Path, default=Path('data/regime_vix_expansion_results.json'))
    args = parser.parse_args()
    frame = observations(args.candles_dir, args.daily_path, args.start, args.end)
    days = sorted(set(frame.index.date))
    if len(days) < 40:
        raise ValueError(f'Insufficient complete sessions: {len(days)}')
    split = days[int(len(days) * .7)]
    training = frame[frame.index.date < split].copy()
    holdout = frame[frame.index.date >= split].copy()
    # Decision-time specific thresholds avoid comparing the open with midday.
    cutoffs = training.groupby(training.index.time).future_variance.quantile(.75)
    for subset in (training, holdout):
        subset['high_vol'] = subset.future_variance.to_numpy() > np.array([cutoffs[t] for t in subset.index.time])
    report = {'sessions': len(days), 'train_dates': [str(days[0]), str(training.index[-1].date())],
              'holdout_dates': [str(split), str(days[-1])],
              'outcome': 'next 60-minute sum of squared five-minute log returns exceeds the training 75th percentile for the same time of day',
              'train_high_vol_pct': round(100 * training.high_vol.mean(), 2),
              'holdout_high_vol_pct': round(100 * holdout.high_vol.mean(), 2),
              'candidates': [{'threshold_pct': n, 'train': describe(training, n), 'holdout': describe(holdout, n)}
                             for n in [2, 3, 4, 5, 6, 7]]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
