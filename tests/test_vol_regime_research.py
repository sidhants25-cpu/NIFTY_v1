import pandas as pd
import pytest

from scripts.calibrate_vol_regime import summary


def test_summary_respects_expanding_priority_and_positive_vrp_for_rich():
    data = pd.DataFrame({
        'vix_change_pct': [5, 0, 0, 0, 0],
        'iv_pctl': [10, 25, 60, 60, 50],
        'vrp': [2, -1, 1, 0, 2],
        'iv': [10, 10, 10, 10, 10],
        'future_rv': [20, 20, 5, 5, 10],
    }, index=pd.date_range('2026-08-01', periods=5, freq='D'))
    result = summary(data, 25, 60)
    assert result['EXPANDING']['observations'] == 1
    assert result['CHEAP']['observations'] == 1
    assert result['RICH']['observations'] == 1
    assert result['FAIR']['observations'] == 2
    assert result['CHEAP']['median_realized_minus_iv_vol_points'] == pytest.approx(10)
