import numpy as np
import pandas as pd
import pytest

from scripts import calibrate_vix_expansion as research


def test_replay_uses_previous_vix_close_and_future_completed_bars(monkeypatch):
    timestamps = pd.DatetimeIndex(list(pd.date_range('2026-07-28 09:15', periods=75, freq='5min'))
                                  + list(pd.date_range('2026-07-29 09:15', periods=75, freq='5min')))
    spot = pd.DataFrame({'close': 100 * np.exp(np.arange(150) * .001)}, index=timestamps)
    vix = pd.DataFrame({'close': [10.] * 75 + [10.5] * 75}, index=timestamps)
    daily_vix = pd.DataFrame({'close': [10., 10.5]}, index=pd.to_datetime(['2026-07-28', '2026-07-29']))
    monkeypatch.setattr(research, 'read', lambda path: spot if path.name == 'NIFTY_SPOT.parquet'
                        else daily_vix if path.parent.name == 'days_1' else vix)
    frame = research.observations()
    row = frame.loc[pd.Timestamp('2026-07-29 09:25')]
    assert row.vix_change_pct == pytest.approx(5)
    assert row.future_variance == pytest.approx(12 * .001 ** 2)


def test_detection_metrics_handle_untriggered_and_triggered():
    frame = pd.DataFrame({'vix_change_pct': [1, 5, 6, 0], 'high_vol': [True, True, False, False]},
                         index=pd.date_range('2026-09-01', periods=4, freq='D'))
    result = research.describe(frame, 5)
    assert result['trigger_count'] == 2
    assert result['high_vol_on_trigger_pct'] == 50
    assert result['high_vol_detected_pct'] == 50
