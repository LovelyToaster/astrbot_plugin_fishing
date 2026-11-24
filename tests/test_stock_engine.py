import unittest

from core.services.stock.engine import QuoteState, calculate_quote, market_step


class StockEngineTests(unittest.TestCase):
    def test_sustained_game_activity_reprices_in_both_directions(self):
        prices = {}
        for metric in (-2, 0, 2):
            state = QuoteState.listed(10_000)
            for hour in range(24):
                state = calculate_quote(
                    "BANK", state, salt=17, hour=hour, market=(0, 0, 0),
                    shares=10_000, metric=metric, day_start=hour==0,
                ).state
            prices[metric] = state.price
        self.assertLess(prices[-2], prices[0] * .95)
        self.assertGreater(prices[2], prices[0] * 1.05)

    def test_replaying_inputs_does_not_change_quote(self):
        state = QuoteState.listed(1240)
        market = market_step(17, 24, 0)
        inputs = dict(salt=17, hour=24, market=market, shares=200, day_start=True)
        quote = calculate_quote("FISH", state, **inputs)
        self.assertEqual(quote, calculate_quote("FISH", state, **inputs))
        self.assertEqual(quote.state, calculate_quote("FISH", state, **inputs, include_ohlc=False).state)
        self.assertLessEqual(quote.low, min(quote.open, quote.state.price))
        self.assertGreaterEqual(quote.high, max(quote.open, quote.state.price))

    def test_integer_limits_and_business_day_reset(self):
        state = QuoteState.listed(101)
        inputs = dict(salt=17, market=(0, .7, 0), shares=200, event_jump=1.)
        for hour in range(7):
            quote = calculate_quote("FISH", state, hour=hour, **inputs)
            self.assertLessEqual(quote.state.price * 100, state.price * 105)
            state = quote.state
        self.assertEqual(state.price, 116)
        self.assertTrue(quote.daily_limit_hit)
        reset = calculate_quote("FISH", state, hour=24, day_start=True, **inputs)
        self.assertEqual(reset.state.day_open, 116)
        self.assertGreater(reset.state.price, state.price)
