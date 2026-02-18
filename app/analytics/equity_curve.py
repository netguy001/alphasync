"""
app/analytics/equity_curve.py
=============================
Equity curve tracking with drawdown overlay.

Maintains a running equity curve in memory and can reconstruct
from DB trade records.  Supports:
    - Real-time equity tracking (from tick events)
    - Drawdown overlay computation
    - Return series computation
    - Histogram of returns
"""

import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)


class EquityCurveTracker:
    """
    Real-time equity curve tracker.

    Updated on every PnL snapshot and/or fill event.
    Maintains a fixed-size ring buffer for memory efficiency.
    """

    def __init__(self, initial_capital: float = 1_000_000.0, max_points: int = 50_000):
        """
        Parameters
        ----------
        initial_capital : float
            Starting equity value.
        max_points : int
            Maximum number of equity points to retain.
        """
        self._initial = initial_capital
        self._max_points = max_points
        self._curve: list[dict] = [
            {"timestamp": time.time(), "equity": initial_capital, "drawdown_pct": 0.0}
        ]
        self._peak = initial_capital

    def update(self, equity: float, timestamp: Optional[float] = None) -> None:
        """Add a new equity point."""
        ts = timestamp or time.time()

        # Update peak
        if equity > self._peak:
            self._peak = equity

        # Compute drawdown
        dd_pct = ((self._peak - equity) / self._peak * 100) if self._peak > 0 else 0

        self._curve.append(
            {
                "timestamp": ts,
                "equity": round(equity, 2),
                "drawdown_pct": round(dd_pct, 4),
            }
        )

        # Trim
        if len(self._curve) > self._max_points:
            self._curve = self._curve[-self._max_points :]

    def get_curve(self, limit: int = 1000) -> list[dict]:
        """Return recent equity curve points."""
        return self._curve[-limit:]

    def get_drawdown_overlay(self, limit: int = 1000) -> list[dict]:
        """Return drawdown values for chart overlay."""
        return [
            {"timestamp": p["timestamp"], "drawdown_pct": p["drawdown_pct"]}
            for p in self._curve[-limit:]
        ]

    def get_returns(self) -> list[float]:
        """Compute period-to-period returns from equity curve."""
        if len(self._curve) < 2:
            return []
        returns = []
        for i in range(1, len(self._curve)):
            prev = self._curve[i - 1]["equity"]
            curr = self._curve[i]["equity"]
            if prev > 0:
                returns.append((curr - prev) / prev)
        return returns

    def get_returns_histogram(self, bins: int = 50) -> dict:
        """Compute histogram of returns for distribution chart."""
        returns = self.get_returns()
        if not returns:
            return {"bins": [], "counts": [], "mean": 0, "std": 0}

        import statistics

        mean = statistics.mean(returns)
        std = statistics.stdev(returns) if len(returns) > 1 else 0

        min_r = min(returns)
        max_r = max(returns)
        if min_r == max_r:
            return {"bins": [min_r], "counts": [len(returns)], "mean": mean, "std": std}

        bin_width = (max_r - min_r) / bins
        bin_edges = [min_r + i * bin_width for i in range(bins + 1)]
        counts = [0] * bins

        for r in returns:
            idx = int((r - min_r) / bin_width)
            idx = min(idx, bins - 1)
            counts[idx] += 1

        return {
            "bins": [round(e, 6) for e in bin_edges[:-1]],
            "counts": counts,
            "mean": round(mean, 6),
            "std": round(std, 6),
        }

    # ── Properties ───────────────────────────────────────────

    @property
    def current_equity(self) -> float:
        return self._curve[-1]["equity"] if self._curve else self._initial

    @property
    def peak_equity(self) -> float:
        return self._peak

    @property
    def total_return_pct(self) -> float:
        if self._initial <= 0:
            return 0.0
        return (self.current_equity / self._initial - 1) * 100

    @property
    def point_count(self) -> int:
        return len(self._curve)
