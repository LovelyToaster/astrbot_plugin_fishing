"""虚构股市的小时报价。输入为已固定的基本面、事件与成交快照。"""

import hashlib
import math
import random
from dataclasses import dataclass


@dataclass(frozen=True)
class StockRisk:
    daily_sigma: float
    beta: float
    reversion: float


STOCK_RISK = {
    "FISH": StockRisk(.025, .8, .04),
    "BAIT": StockRisk(.035, 1., .03),
    "GEAR": StockRisk(.035, 1., .03),
    "BANK": StockRisk(.015, .5, .04),
    "DEEP": StockRisk(.060, 1.3, .02),
    "VOLT": StockRisk(.065, 1.4, .02),
    "LUCK": StockRisk(.080, 1.6, .015),
}

REGIMES = (
    ((.94, .05, .008, .002), .7, 0.),
    ((.10, .82, .05, .03), 1., .0005),
    ((.03, .25, .67, .05), 1.5, .002),
    ((.10, .30, .02, .58), 2., -.003),
)
DEFAULT_IMPACT_LAMBDA = .03
ANCHOR_DRIFT = .000025
METRIC_VALUATION_WEIGHT = .08


@dataclass(frozen=True)
class QuoteState:
    price: int
    day_open: int
    log_fundamental: float
    log_anchor: float
    metric_ema: float = 0.
    net_flow: float = 0.

    @classmethod
    def listed(cls, price):
        if price <= 0:
            raise ValueError("发行价必须为正")
        return cls(price, price, math.log(price), math.log(price))


@dataclass(frozen=True)
class Quote:
    state: QuoteState
    open: int
    high: int
    low: int
    hourly_limit_hit: bool
    daily_limit_hit: bool


def skip_hours(state, hours):
    """在没有可用行情时衰减冲击，以少量锚点漂移推进基本面。"""
    recovery = .996 ** hours
    return QuoteState(
        state.price, state.day_open,
        state.log_anchor + (state.log_fundamental-state.log_anchor)*recovery,
        state.log_anchor + ANCHOR_DRIFT * min(hours,72),
        state.metric_ema * (11/12) ** hours,
        state.net_flow * .89 ** hours,
    )


def _random(salt, hour, symbol, purpose):
    key = f"{salt}:{hour}:{symbol}:{purpose}".encode("ascii")
    digest = hashlib.blake2b(key, digest_size=16).digest()
    return random.Random(int.from_bytes(digest, "big"))


def _clamp(value, lower, upper):
    return max(lower, min(value, upper))


def market_step(salt, hour, regime):
    rng = _random(salt, hour, "", "market")
    regime = rng.choices(range(len(REGIMES)), weights=REGIMES[regime][0])[0]
    _, multiplier, bias = REGIMES[regime]
    return regime, multiplier, bias + .004 * rng.gauss(0, 1)


def calculate_quote(
    symbol, state, *, salt, hour, market, shares, metric=0., event_jump=0.,
    day_start=False, include_ohlc=True, impact_lambda=DEFAULT_IMPACT_LAMBDA,
):
    """生成整数报价。日开盘取业务日首个整点前的收盘价。"""
    risk = STOCK_RISK[symbol]
    price = state.price
    day_open = price if day_start else state.day_open
    ema = state.metric_ema + (_clamp(metric, -2., 2.) - state.metric_ema) / 12
    fundamental = (
        state.log_fundamental + .02 * ema / 24
        - .004 * (state.log_fundamental - state.log_anchor) + event_jump
    )
    rng = _random(salt, hour, symbol, "price")
    noise = rng.gauss(0, 1) * math.sqrt(1.5 / rng.gammavariate(2.5, 1))
    _, multiplier, factor = market
    sigma = risk.daily_sigma / math.sqrt(24)
    impact = _clamp(impact_lambda * state.net_flow / (shares * price), -.03, .03)
    # 活动强弱直接进入估值目标，同时保留基本面累积与均值回归。
    valuation = fundamental + METRIC_VALUATION_WEIGHT * ema
    change = (
        risk.reversion * (valuation - math.log(price)) + risk.beta * factor
        + multiplier * sigma * noise + .5 * event_jump + impact
    )

    hourly_min, hourly_max = (95 * price + 99) // 100, 105 * price // 100
    daily_min, daily_max = (85 * day_open + 99) // 100, 115 * day_open // 100
    candidate = round(price * math.exp(_clamp(change, -.05, .05)))
    close = _clamp(candidate, max(hourly_min, daily_min), min(hourly_max, daily_max))
    low, high = sorted((price, close))
    if include_ohlc:
        chart = _random(salt, hour, symbol, "chart")
        path = [0.]
        for _ in range(6):
            path.append(path[-1] + chart.gauss(0, sigma / math.sqrt(6)))
        for step in range(1, 6):
            fraction = step / 6
            bridge = path[step] - fraction * path[-1]
            log_price = math.log(price) + fraction * math.log(close / price) + bridge
            sample = _clamp(round(math.exp(log_price)), daily_min, daily_max)
            low, high = min(low, sample), max(high, sample)
    updated = QuoteState(close, day_open, fundamental, state.log_anchor + ANCHOR_DRIFT,
                         ema, state.net_flow * .89)
    return Quote(updated, price, high, low,
                 candidate < hourly_min or candidate > hourly_max or abs(change) > .05,
                 candidate < daily_min or candidate > daily_max)
