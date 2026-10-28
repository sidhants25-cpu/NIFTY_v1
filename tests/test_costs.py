import pytest

from desk.costs import load_costs, order_charges


@pytest.fixture
def opt():
    return load_costs()


def test_options_sell_order_hand_checked(opt):
    # Sell 65 x Rs 100 premium: turnover 6,500
    c = order_charges(6500, buy=False, c=opt)
    assert c["brokerage"] == 20
    assert c["stt"] == pytest.approx(6500 * 0.0015)          # 9.75, sell side only
    assert c["exchange"] == pytest.approx(6500 * 0.0003553)   # 2.309
    assert c["sebi"] == pytest.approx(6500 * 0.000001)
    assert c["stamp"] == 0
    assert c["gst"] == pytest.approx(0.18 * (20 + 6500 * 0.0003553 + 6500 * 0.000001))
    assert c["total"] == pytest.approx(sum(v for k, v in c.items() if k != "total"))


def test_options_buy_order_pays_stamp_not_stt(opt):
    c = order_charges(6500, buy=True, c=opt)
    assert c["stt"] == 0 and c["stamp"] == pytest.approx(6500 * 0.00003)


def test_equity_intraday_brokerage_is_lower_of_flat_and_pct():
    eq = load_costs(segment="equity_intraday")
    assert order_charges(10_000, True, eq)["brokerage"] == pytest.approx(3.0)    # 0.03% < Rs 20
    assert order_charges(1_000_000, True, eq)["brokerage"] == 20.0


def test_segment_metadata(opt):
    assert opt["broker"] == "dhan" and opt["segment"] == "options" and opt["tick_size"] == 0.05
