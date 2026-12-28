"""Reproducible market replay and point-in-time research."""

import csv
import itertools
import math
import random
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from statistics import mean, pstdev

SYMBOLS = ("ATLAS", "MERIDIAN", "NOVA")
START = datetime(2024, 1, 1, tzinfo=UTC)
STRATEGIES = ("cash", "momentum", "mean_reversion", "volatility_target", "regime_adaptive")


@dataclass(frozen=True)
class Bar:
    symbol: str
    time: str
    known: str
    close: float
    volume: int
    source: str
    schema: int = 1
    quality: str = "validated"

    def __post_init__(self):
        event, known = [datetime.fromisoformat(t) for t in (self.time, self.known)]
        if event.tzinfo is None or known.tzinfo is None or known < event:
            raise ValueError("Event and knowledge times must be timezone-aware and ordered")
        object.__setattr__(self, "time", event.astimezone(UTC).isoformat())
        object.__setattr__(self, "known", known.astimezone(UTC).isoformat())
        if not self.symbol or not math.isfinite(self.close) or self.close <= 0 or self.volume < 0:
            raise ValueError("Invalid bar")


def synthetic(seed: int = 42, days: int = 360) -> dict[str, list[Bar]]:
    rng = random.Random(seed)
    result = {}
    for index, symbol in enumerate(SYMBOLS):
        price = 100 - index * 17
        stream = []
        for day in range(days):
            drift, sigma = [(0.0014, 0.006), (-0.003, 0.023), (0.0003, 0.008)][day // 120 % 3]
            price *= math.exp(drift + rng.gauss(0, sigma))
            at = (START + timedelta(days=day)).isoformat()
            stream.append(Bar(symbol, at, at, round(price, 4), rng.randrange(7000, 18000), "synthetic"))
        result[symbol] = stream
    return result


def load_csv(path: str) -> list[Bar]:
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return sorted(
            {
                Bar(row["symbol"], row["time"], row["known"], float(row["close"]), int(row["volume"]), "csv")
                for row in csv.DictReader(handle)
            },
            key=lambda bar: (bar.symbol, bar.time, bar.known),
        )


def visible(bars: list[Bar], at: str) -> list[Bar]:
    cutoff = datetime.fromisoformat(at).astimezone(UTC).isoformat()
    revisions = {}
    for bar in sorted(bars, key=lambda item: (item.time, item.known)):
        if bar.time <= cutoff and bar.known <= cutoff:
            revisions[bar.time] = bar
    return list(revisions.values())


def returns(bars: list[Bar]) -> list[float]:
    return [after.close / before.close - 1 for before, after in itertools.pairwise(bars)]


def regime(bars: list[Bar]) -> dict:
    changes = returns(bars)[-60:]
    if len(changes) < 20:
        return {"label": "uncertain", "confidence": 0, "volatility": 0, "trend": 0, "break_score": 0}
    recent = changes[-20:]
    vol = pstdev(recent)
    baseline = max(pstdev(changes[:-20] or recent), 0.0001)
    trend = mean(recent)
    cumulative = 0.0
    break_score = 0.0
    reference = mean(changes[:-20] or recent)
    for change in recent:
        cumulative += (change - reference) / baseline
        break_score = max(break_score, abs(cumulative))
    signal = trend / max(vol, 0.0001) * math.sqrt(20)
    label = (
        "high_volatility" if vol > 0.018 else "bull" if signal > 1.3 else "bear" if signal < -1.3 else "range"
    )
    return {
        "label": label,
        "confidence": round(min(1.0, max(abs(signal) / 4, vol / 0.03)), 5),
        "volatility": round(vol * math.sqrt(252), 6),
        "trend": round(trend, 6),
        "break_score": round(break_score, 5),
    }


def exposure(strategy: str, bars: list[Bar], window: int) -> float:
    if strategy == "cash" or len(bars) <= window:
        return 0.0
    trend = bars[-1].close / bars[-window - 1].close - 1
    if strategy == "momentum":
        return float(trend > 0)
    if strategy == "mean_reversion":
        return float(trend < -0.02)
    state = regime(bars)
    if strategy == "volatility_target":
        return min(1.0, 0.12 / max(state["volatility"], 0.01))
    if strategy == "regime_adaptive":
        return 0.75 if state["label"] == "bull" else 0.25 if state["label"] == "range" else 0.0
    raise ValueError("Unknown strategy")


def drawdown(equity: list[float]) -> float:
    peak = equity[0]
    worst = 0.0
    for point in equity:
        peak = max(peak, point)
        worst = max(worst, 1 - point / peak)
    return worst


def backtest(bars: list[Bar], strategy: str, window: int = 20, cost_bps: int = 12) -> dict:
    # The prior target earns the next move. The new target and its costs are booked at this close.
    equity = [10000.0]
    weights = []
    position = 0.0
    turnover = 0.0
    costs = 0.0
    eligible = []
    for at in sorted({bar.known for bar in bars}):
        snapshot = visible(bars, at)
        if not snapshot or (eligible and snapshot[-1].time <= eligible[-1].time):
            continue
        mark = snapshot[-1]
        gross = (
            equity[-1] * (1 + position * (mark.close / eligible[-1].close - 1)) if eligible else equity[-1]
        )
        target = exposure(strategy, snapshot, window)
        traded = abs(target - position)
        fees = gross * traded * cost_bps / 10000
        equity.append(gross - fees)
        costs += fees
        turnover += traded
        position = target
        weights.append(target)
        eligible.append(mark)
    daily = [after / before - 1 for before, after in itertools.pairwise(equity)]
    volatility = pstdev(daily) if daily else 0
    return {
        "strategy": strategy,
        "window": window,
        "cost_bps": cost_bps,
        "observations": len(daily),
        "return": round(equity[-1] / equity[0] - 1, 8),
        "max_drawdown": round(drawdown(equity), 8),
        "sharpe": round(mean(daily) / volatility * math.sqrt(252), 6) if volatility else 0.0,
        "turnover": round(turnover, 6),
        "cost": round(costs, 4),
        "equity": [round(value, 4) for value in equity],
        "weights": weights,
    }


def walk_forward(bars: list[Bar], strategy: str, cost_bps: int) -> list[dict]:
    folds = []
    for end in (120, 180, 240, 300):
        if end + 60 > len(bars):
            break
        candidates = [backtest(bars[end - 120 : end], strategy, window, cost_bps) for window in (10, 20, 40)]
        best = max(candidates, key=lambda sample: sample["sharpe"])
        evaluation = backtest(bars[end : end + 60], strategy, best["window"], cost_bps)
        folds.append(
            {
                "test_start": bars[end].time,
                "window": best["window"],
                "return": evaluation["return"],
                "drawdown": evaluation["max_drawdown"],
            }
        )
    return folds


def stress(bars: list[Bar], scenario: str, seed: int, trials: int) -> dict:
    rng = random.Random(seed)
    sample = returns(bars)[-120:]
    if not sample:
        raise ValueError("Insufficient market data")
    shock, scale = {"crash": (-0.2, 1.0), "volatility": (0.0, 2.5), "bootstrap": (0.0, 1.0)}[scenario]
    outcomes = []
    for _ in range(trials):
        terminal = (1 + shock) * math.prod(1 + rng.choice(sample) * scale for _ in range(30))
        outcomes.append(terminal - 1)
    outcomes.sort()
    tail = outcomes[: max(1, math.ceil(trials * 0.05))]
    return {
        "scenario": scenario,
        "seed": seed,
        "trials": trials,
        "horizon": 30,
        "median_return": outcomes[trials // 2],
        "var95": max(0, -tail[-1]),
        "expected_shortfall95": max(0, -mean(tail)),
        "minimum_return": outcomes[0],
    }


def bar_records(bars: list[Bar]) -> list[dict]:
    return [asdict(bar) for bar in bars]
