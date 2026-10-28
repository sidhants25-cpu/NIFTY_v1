"""Research breadth voting thresholds with a chronological holdout.

Uses the cached five-minute inputs prepared for calibrate_trend; it does not
modify the running desk's configuration.
"""
import json
from pathlib import Path

import numpy as np

from scripts.calibrate_trend import build, metrics


def with_breadth(frame, bull, bear, column='breadth'):
    result = frame.copy()
    if result[column].isna().any():
        raise ValueError(f'Missing {column} values; cannot reconstruct all 50 weights')
    new_vote = np.where(result[column] >= bull, 1, np.where(result[column] <= bear, -1, 0))
    result['score'] = result.score - result.breadth_vote + new_vote
    return result


def main():
    frame = build()
    days = sorted(set(frame.index.date))
    split = days[int(len(days) * .7)]
    train, holdout = frame[frame.index.date < split], frame[frame.index.date >= split]
    params = (20, 30, 2, 4)
    thresholds = [(55, 45), (60, 40), (65, 35), (70, 30), (75, 25)]
    results = []
    for bull, bear in thresholds:
        results.append({'bull': bull, 'bear': bear,
                        'train': metrics(with_breadth(train, bull, bear, 'weighted_breadth'), params),
                        'holdout': metrics(with_breadth(holdout, bull, bear, 'weighted_breadth'), params)})
    best = max(results, key=lambda x: x['train']['balanced_accuracy'])
    report = {'sessions': len(days), 'samples': len(frame),
              'train_dates': [str(days[0]), str(train.index[-1].date())],
              'holdout_dates': [str(split), str(days[-1])],
              'objective': 'balanced accuracy of down/range/up versus 60-minute spot move exceeding 0.5 ATR(15m)',
              'breadth': 'sum of live-price times fixed workbook free-float shares for advancing stocks divided by all 50',
              'fixed_trend_params': params, 'training_winner': [best['bull'], best['bear']],
              'equal_weight_current': {'train': metrics(with_breadth(train, 60, 40, 'breadth'), params),
                                       'holdout': metrics(with_breadth(holdout, 60, 40, 'breadth'), params)},
              'results': results}
    Path('data/regime_weighted_breadth_results.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
