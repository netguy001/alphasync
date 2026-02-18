"""
app/analytics/performance.py
============================
Professional-grade trading performance metrics.

Computed incrementally where possible to avoid full-history
recomputation on every request.

Metrics:
    - Sharpe Ratio (annualised)
    - Sortino Ratio (downside-deviation adjusted)
    - Calmar Ratio (return / max drawdown)
    - Maximum Drawdown
    - Win Rate
    - Profit Factor
    - Expectancy (avg ₹ per trade)
    - Payoff Ratio (avg win / avg loss)
    - Recovery Factor
    - CAGR
    - Annualised Volatility
    - Consecutive win/loss streaks
    - Average holding period
"""

import logging
import math
import statistics
from typing import Optional

logger = logging.getLogger(__name__)

# Annualisation factor (NSE has ~252 trading days)
TRADING_DAYS = 252


class PerformanceCalculator:
    """
    Calculate professional trading performance metrics.

    Can work with:
        - A list of trade dicts (from DB)
        - An equity curve (list of floats)

    Usage::

        calc = PerformanceCalculator()
        metrics = calc.compute_all(trades=trade_list, initial_capital=1_000_000)
    """

    def __init__(self, risk_free_rate: float = 0.065):
        """
        Parameters
        ----------
        risk_free_rate : float
            Annual risk-free rate (India: ~6.5% for T-bills).
        """
        self._rf = risk_free_rate

    def compute_all(
        self,
        trades: list[dict] = None,
        equity_curve: list[float] = None,
        initial_capital: float = 1_000_000.0,
    ) -> dict:
        """
        Compute all performance metrics.

        Parameters
        ----------
        trades : list[dict]
            List of trade dicts with at minimum: pnl, side, timestamp.
        equity_curve : list[float]
            Point-in-time equity values.
        initial_capital : float
            Starting capital.

        Returns
        -------
        dict
            All computed metrics.
        """
        trades = trades or []
        if equity_curve is None and trades:
            equity_curve = self._trades_to_equity(trades, initial_capital)
        elif equity_curve is None:
            equity_curve = [initial_capital]

        returns = self._compute_returns(equity_curve)
        pnl_list = [t.get("pnl", 0) for t in trades]
        winners = [p for p in pnl_list if p > 0]
        losers = [p for p in pnl_list if p < 0]

        total_return = (
            (equity_curve[-1] / equity_curve[0] - 1) * 100 if equity_curve[0] > 0 else 0
        )
        max_dd = self._max_drawdown(equity_curve)

        return {
            # Return metrics
            "total_return_pct": round(total_return, 2),
            "cagr": round(self._cagr(equity_curve), 2),
            "annualised_vol": round(self._annualised_vol(returns), 2),
            # Risk-adjusted return
            "sharpe_ratio": round(self._sharpe(returns), 2),
            "sortino_ratio": round(self._sortino(returns), 2),
            "calmar_ratio": round(self._calmar(equity_curve, max_dd), 2),
            # Drawdown
            "max_drawdown_pct": round(max_dd, 2),
            "max_drawdown_duration_bars": self._max_dd_duration(equity_curve),
            # Trade statistics
            "total_trades": len(trades),
            "win_rate": round(self._win_rate(pnl_list), 2),
            "profit_factor": round(self._profit_factor(winners, losers), 2),
            "expectancy": round(self._expectancy(pnl_list), 2),
            "payoff_ratio": round(self._payoff_ratio(winners, losers), 2),
            "avg_win": round(statistics.mean(winners), 2) if winners else 0,
            "avg_loss": round(statistics.mean(losers), 2) if losers else 0,
            "best_trade": round(max(pnl_list), 2) if pnl_list else 0,
            "worst_trade": round(min(pnl_list), 2) if pnl_list else 0,
            "recovery_factor": round(
                self._recovery_factor(equity_curve, max_dd, initial_capital), 2
            ),
            # Streaks
            "max_consecutive_wins": self._max_streak(pnl_list, positive=True),
            "max_consecutive_losses": self._max_streak(pnl_list, positive=False),
            # Meta
            "winning_trades": len(winners),
            "losing_trades": len(losers),
            "risk_free_rate": self._rf,
        }

    # ── Individual metric calculations ───────────────────────

    def _compute_returns(self, equity: list[float]) -> list[float]:
        """Compute period-to-period returns."""
        if len(equity) < 2:
            return []
        return [
            (equity[i] - equity[i - 1]) / equity[i - 1]
            for i in range(1, len(equity))
            if equity[i - 1] != 0
        ]

    def _trades_to_equity(self, trades: list[dict], initial: float) -> list[float]:
        """Build equity curve from trade PnL list."""
        curve = [initial]
        running = initial
        for t in trades:
            running += t.get("pnl", 0)
            curve.append(running)
        return curve

    def _sharpe(self, returns: list[float]) -> float:
        """Annualised Sharpe ratio."""
        if len(returns) < 2:
            return 0.0
        try:
            avg = statistics.mean(returns)
            std = statistics.stdev(returns)
            if std == 0:
                return 0.0
            daily_rf = self._rf / TRADING_DAYS
            return (avg - daily_rf) / std * math.sqrt(TRADING_DAYS)
        except Exception:
            return 0.0

    def _sortino(self, returns: list[float]) -> float:
        """Sortino ratio (uses downside deviation only)."""
        if len(returns) < 2:
            return 0.0
        try:
            avg = statistics.mean(returns)
            daily_rf = self._rf / TRADING_DAYS
            downside = [r for r in returns if r < daily_rf]
            if not downside:
                return 0.0
            dd_std = math.sqrt(
                sum((r - daily_rf) ** 2 for r in downside) / len(downside)
            )
            if dd_std == 0:
                return 0.0
            return (avg - daily_rf) / dd_std * math.sqrt(TRADING_DAYS)
        except Exception:
            return 0.0

    def _calmar(self, equity: list[float], max_dd: float) -> float:
        """Calmar ratio (CAGR / max drawdown)."""
        if max_dd <= 0:
            return 0.0
        cagr = self._cagr(equity)
        return cagr / max_dd

    def _cagr(self, equity: list[float]) -> float:
        """Compound Annual Growth Rate."""
        if len(equity) < 2 or equity[0] <= 0:
            return 0.0
        total_return = equity[-1] / equity[0]
        if total_return <= 0:
            return 0.0
        n_years = max(len(equity) / TRADING_DAYS, 1 / TRADING_DAYS)
        return (total_return ** (1 / n_years) - 1) * 100

    def _annualised_vol(self, returns: list[float]) -> float:
        """Annualised volatility."""
        if len(returns) < 2:
            return 0.0
        try:
            return statistics.stdev(returns) * math.sqrt(TRADING_DAYS) * 100
        except Exception:
            return 0.0

    def _max_drawdown(self, equity: list[float]) -> float:
        """Maximum drawdown as percentage."""
        if len(equity) < 2:
            return 0.0
        peak = equity[0]
        max_dd = 0.0
        for val in equity:
            if val > peak:
                peak = val
            dd = (peak - val) / peak * 100 if peak > 0 else 0
            if dd > max_dd:
                max_dd = dd
        return max_dd

    def _max_dd_duration(self, equity: list[float]) -> int:
        """Maximum drawdown duration in bars."""
        if len(equity) < 2:
            return 0
        peak = equity[0]
        duration = 0
        max_duration = 0
        for val in equity:
            if val >= peak:
                peak = val
                duration = 0
            else:
                duration += 1
                max_duration = max(max_duration, duration)
        return max_duration

    def _win_rate(self, pnl_list: list[float]) -> float:
        if not pnl_list:
            return 0.0
        wins = sum(1 for p in pnl_list if p > 0)
        return wins / len(pnl_list) * 100

    def _profit_factor(self, winners: list[float], losers: list[float]) -> float:
        """Gross profit / gross loss."""
        gross_profit = sum(winners) if winners else 0
        gross_loss = abs(sum(losers)) if losers else 0
        if gross_loss == 0:
            return float("inf") if gross_profit > 0 else 0.0
        return gross_profit / gross_loss

    def _expectancy(self, pnl_list: list[float]) -> float:
        """Average PnL per trade (₹)."""
        if not pnl_list:
            return 0.0
        return sum(pnl_list) / len(pnl_list)

    def _payoff_ratio(self, winners: list[float], losers: list[float]) -> float:
        """Average win / average loss."""
        avg_win = statistics.mean(winners) if winners else 0
        avg_loss = abs(statistics.mean(losers)) if losers else 0
        if avg_loss == 0:
            return 0.0
        return avg_win / avg_loss

    def _recovery_factor(
        self, equity: list[float], max_dd: float, initial: float
    ) -> float:
        """Net profit / max drawdown amount."""
        if max_dd <= 0 or initial <= 0:
            return 0.0
        net_profit = equity[-1] - initial if equity else 0
        max_dd_amount = initial * max_dd / 100
        if max_dd_amount <= 0:
            return 0.0
        return net_profit / max_dd_amount

    def _max_streak(self, pnl_list: list[float], positive: bool = True) -> int:
        """Maximum consecutive wins or losses."""
        max_s = 0
        current = 0
        for p in pnl_list:
            if (positive and p > 0) or (not positive and p < 0):
                current += 1
                max_s = max(max_s, current)
            else:
                current = 0
        return max_s
