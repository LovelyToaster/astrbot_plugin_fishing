"""离线验证小时报价、做市资金和库存，输出可复算的 JSON 汇总。"""

import argparse
import json
import math
import random
import statistics
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.services.stock.engine import (
    DEFAULT_IMPACT_LAMBDA,
    STOCK_RISK,
    QuoteState,
    calculate_quote,
    market_step,
)
from core.services.stock.fundamentals import PAYOUT


@dataclass
class MarketAccount:
    supply: int
    reserve: int
    cash: int
    held: int = 0
    fees: int = 0
    cost: int = 0
    taxes: int = 0
    dividends: int = 0

    def trade(self, price, requested):
        """按可成交数量结算，返回净买卖额。"""
        if requested > 0:
            quantity = min(requested, self.supply - self.held,
                           self.cash * 1000 // (1002 * price))
        else:
            quantity = -min(-requested, self.held, self.reserve // price)
        gross = price * quantity
        fee = (abs(gross) * 2 + 999) // 1000
        tax = 0
        if quantity > 0:
            self.cost += gross + fee
        elif quantity < 0:
            assigned = self.cost * (-quantity) // self.held
            self.cost -= assigned
            tax = max(0, -gross - fee - assigned) // 20
        self.cash -= gross + fee + tax
        self.reserve += gross
        self.held += quantity
        self.fees += fee
        self.taxes += tax
        assert min(self.cash, self.reserve, self.held, self.supply - self.held) >= 0
        return gross

    def distribute(self, per_share):
        payout = min(self.reserve, self.held * per_share)
        self.reserve -= payout
        self.cash += payout
        self.dividends += payout


def run_case(task):
    seed, ticks, scenario, impact_lambda = task
    rng = random.Random(seed)
    orders = random.Random(seed + 1)
    initial = 10_000
    shares = 10_000
    regime = 0
    accounts = {symbol: MarketAccount(shares, initial * shares // 4, initial * shares * 4)
                for symbol in STOCK_RISK}
    strategy = {name: MarketAccount(shares, initial * shares // 4, initial*100)
                for name in ("hold", "frequent", "trend")}
    states = {symbol: QuoteState.listed(initial) for symbol in STOCK_RISK}
    daily = {symbol: [] for symbol in states}
    lows = dict.fromkeys(states, initial)
    highs = dict.fromkeys(states, initial)
    hourly_hits = daily_hits = 0
    daily_touched = set()
    perturbation = QuoteState.listed(initial)
    max_perturbation = 0.
    for hour in range(ticks):
        market = market_step(seed, hour, regime)
        regime = market[0]
        for symbol, state in states.items():
            account = accounts[symbol]
            metric = rng.gauss(0, .6)
            jump = rng.choice((-.10, .10)) if rng.random() < .0004 else 0.
            quote = calculate_quote(
                symbol, state, salt=seed, hour=hour, market=market, shares=shares,
                metric=metric, event_jump=jump, day_start=hour % 24 == 0,
                include_ohlc=False, impact_lambda=impact_lambda,
            )
            state = quote.state
            if symbol == "BANK" and hour < 24:
                altered = calculate_quote(
                    symbol, perturbation, salt=seed, hour=hour, market=market, shares=shares,
                    metric=2., event_jump=jump, day_start=hour==0, include_ohlc=False,
                    impact_lambda=impact_lambda,
                )
                perturbation = replace(altered.state, net_flow=state.net_flow)
                max_perturbation = max(max_perturbation,abs(perturbation.price/state.price-1))
            lows[symbol] = min(lows[symbol], state.price)
            highs[symbol] = max(highs[symbol], state.price)
            hourly_hits += quote.hourly_limit_hit
            if quote.daily_limit_hit:
                daily_touched.add(symbol)
            if hour % 24 == 23:
                daily[symbol].append(math.log(state.price / state.day_open))
            if scenario == "typical":
                flow = account.trade(state.price, orders.randrange(-20, 21))
            elif scenario == "one_sided":
                flow = account.trade(state.price, 200)
            else:
                flow = 0
            states[symbol] = replace(state, net_flow=state.net_flow + flow)
            if symbol == "BANK":
                if hour == 0:
                    strategy["hold"].trade(state.price, 90)
                if hour % 2 == 0:
                    frequent = strategy["frequent"]
                    frequent.trade(state.price, -frequent.held if frequent.held else 90)
                if state.price > quote.open and not strategy["trend"].held:
                    strategy["trend"].trade(state.price, 90)
                elif state.price < quote.open:
                    strategy["trend"].trade(state.price, -strategy["trend"].held)
                if hour % 168 == 20:
                    for trader in strategy.values():
                        trader.distribute(int(math.exp(state.log_anchor)*PAYOUT[symbol]))
        if hour % 24 == 23:
            daily_hits += len(daily_touched)
            daily_touched.clear()
    budget = initial * shares // 4 + initial * shares * 4
    assert all(account.cash + account.reserve + account.fees + account.taxes == budget
               for account in accounts.values())
    strategy_returns = {}
    for name, trader in strategy.items():
        trader.trade(states["BANK"].price, -trader.held)
        assert trader.cash + trader.reserve + trader.fees + trader.taxes == initial*100+initial*shares//4
        final = trader.cash + trader.held*states["BANK"].price
        strategy_returns[name] = (final/(initial*100))**(8760/ticks)-1
    clustering = {}
    for symbol, returns in daily.items():
        left = [value*value for value in returns[:-1]]
        right = [value*value for value in returns[1:]]
        left_mean, right_mean = statistics.mean(left), statistics.mean(right)
        left = [value-left_mean for value in left]
        right = [value-right_mean for value in right]
        scale = math.sqrt(sum(value*value for value in left)*sum(value*value for value in right))
        clustering[symbol] = sum(a*b for a,b in zip(left,right))/scale if scale else 0.
    return {
        "scenario": scenario,
        "within_band": min(lows.values()) >= initial * .05 and max(highs.values()) <= initial * 20,
        "daily_sigma": {symbol: statistics.pstdev(returns) for symbol, returns in daily.items()},
        "hourly_hit_rate": hourly_hits / (ticks * len(states)),
        "daily_hit_rate": daily_hits / (ticks // 24 * len(states)),
        "fees": sum(account.fees for account in accounts.values()),
        "taxes": sum(account.taxes for account in accounts.values()),
        "strategy_return": strategy_returns,
        "clustering": clustering,
        "perturbation": max_perturbation,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=50)
    parser.add_argument("--ticks", type=int, default=10_000)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--impact", type=float, default=DEFAULT_IMPACT_LAMBDA)
    args = parser.parse_args()
    if args.seeds < 1 or args.ticks < 48 or args.workers < 1:
        parser.error("至少需要一个种子、48 个整点和一个工作进程")
    if not 0 <= args.impact <= 1:
        parser.error("净买卖压反馈系数须在 0 到 1 之间")

    account = MarketAccount(supply=1, reserve=0, cash=100, held=1)
    assert account.trade(20, -1) == 0
    account.reserve = 20
    assert account.trade(20, -1) == -20 and account.held == 0
    scenarios = ("none", "typical", "one_sided")
    jobs = [
        (seed, args.ticks, scenario, args.impact)
        for scenario in scenarios for seed in range(args.seeds)
    ]
    if args.workers == 1:
        results = list(map(run_case, jobs))
    else:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            results = list(pool.map(run_case, jobs))
    summary = {}
    for scenario in scenarios:
        cases = [case for case in results if case["scenario"] == scenario]
        summary[scenario] = {
            key: statistics.mean(case[key] for case in cases)
            for key in ("within_band", "hourly_hit_rate", "daily_hit_rate", "fees", "taxes")
        }
        summary[scenario]["daily_sigma"] = {
            symbol: statistics.mean(case["daily_sigma"][symbol] for case in cases)
            for symbol in STOCK_RISK
        }
        summary[scenario]["strategy_return"] = {
            name: statistics.mean(case["strategy_return"][name] for case in cases)
            for name in ("hold", "frequent", "trend")
        }
        summary[scenario]["max_perturbation"] = max(case["perturbation"] for case in cases)
        summary[scenario]["clustering"] = {
            symbol: statistics.mean(case["clustering"][symbol] for case in cases)
            for symbol in STOCK_RISK
        }
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
