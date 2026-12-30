import pytest

from parlaybot.swing_rules import Quote, Rules, fee, pregame, summary, target_price, trade

TIP = 1_000_000


def path(*asks, before=.75, start=20, spread=.01):
    """Pre-game quote, then one ask per minute from `start` minutes after tip."""
    return [Quote(TIP - 60, before, before - spread)] + [Quote(TIP + (start + i) * 60, a, round(a - spread, 4)) for i, a in enumerate(asks)]


def test_target_covers_both_fees():
    cost = .60 + fee(.60, .11)
    price = target_price(cost, .10, .11)
    assert price - fee(price, .11) >= cost * 1.10 - 1e-9
    assert (price - .01) - fee(price - .01, .11) < cost * 1.10
    assert target_price(.97, .10, .11) is None


def test_buys_a_minute_late_and_takes_profit():
    result = trade(path(.70, .62, .61, .66, .72, .80), TIP, 0)
    assert result["buy"] == .61 and result["how"] == "target"
    assert result["profit"] == pytest.approx(result["cost"] * .10, abs=.011)
    assert result["hold_profit"] == pytest.approx(-result["cost"])


def test_stop_sells_a_minute_later_at_the_worse_price():
    result = trade(path(.62, .61, .49, .44, .80), TIP, 1)
    assert result["how"] == "stop" and result["sell"] == .43


def test_time_stop_and_settlement():
    late = Quote(TIP + 131 * 60, .60, .59)
    assert trade(path(.62, .61) + [late], TIP, 1)["how"] == "time"
    settled = trade(path(.62, .61), TIP, 1)
    assert settled["how"] == "settled" and settled["profit"] == pytest.approx(1 - settled["cost"])
    assert trade(path(.62, .61), TIP, None) is None


@pytest.mark.parametrize("quotes", [
    path(.62, .61, before=.60),             # not a clear favorite
    path(.62, .61, before=.90),             # too heavy a favorite
    path(.68, .67),                         # too small a drop
    path(.50, .49),                         # too big a drop
    path(.62, .50),                         # fell out of range before the fill
    path(.62, .61, start=90),               # after the buy window
    path(.62, .61)[1:],                     # no pre-game price
])
def test_no_trade(quotes):
    assert trade(quotes, TIP, 1) is None


def test_old_pregame_price_is_ignored():
    assert pregame([Quote(TIP - 601, .75, .74)], TIP) is None


def test_no_stop_rides_through():
    assert trade(path(.62, .61, .40, .40, .80), TIP, 1, Rules(stop=None))["how"] == "target"


def test_summary_range_contains_mean():
    s = summary([.05, -.1, .05, .05], resamples=500)
    assert s["low"] <= s["mean"] <= s["high"] and s["n"] == 4 and s["wins"] == .75
