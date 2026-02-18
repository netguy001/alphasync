"""
app/risk/position_sizer.py
==========================
Multiple position sizing algorithms for professional risk management.

Supported methods:
    - fixed_fractional:   Risk N% of capital per trade (classic)
    - kelly:              Kelly Criterion (growth-optimal)
    - volatility_target:  Target a specific portfolio volatility
    - equal_weight:       Equal allocation across all positions
    - half_kelly:         Conservative Kelly (half the optimal fraction)

All methods return an integer share count and respect hard limits.
"""

import logging
import math
from typing import Optional

logger = logging.getLogger(__name__)


class PositionSizer:
    """
    Professional position sizing calculator.

    Wraps multiple algorithms behind a single ``size()`` method.
    Always respects ``max_qty`` and ``max_notional`` hard caps.
    """

    def __init__(
        self,
        max_qty: int = 10_000,
        max_notional: float = 500_000.0,
        max_pct_of_capital: float = 10.0,
    ):
        """
        Parameters
        ----------
        max_qty : int
            Absolute maximum shares per order.
        max_notional : float
            Maximum notional value per order (₹).
        max_pct_of_capital : float
            Maximum percentage of capital per position.
        """
        self._max_qty = max_qty
        self._max_notional = max_notional
        self._max_pct = max_pct_of_capital / 100.0

    def size(
        self,
        method: str,
        price: float,
        capital: float,
        stop_distance_pct: float = 2.0,
        risk_pct: float = 1.0,
        win_rate: float = 0.5,
        avg_win: float = 1.0,
        avg_loss: float = 1.0,
        target_vol: float = 0.15,
        daily_vol: float = 0.02,
        num_positions: int = 5,
    ) -> int:
        """
        Compute position size using the specified method.

        Parameters
        ----------
        method : str
            Sizing algorithm name.
        price : float
            Current price of the instrument.
        capital : float
            Available capital.
        stop_distance_pct : float
            Stop-loss distance as percentage (e.g. 2.0 = 2%).
        risk_pct : float
            Risk per trade as percentage of capital.
        win_rate : float
            Historical win rate (0-1).
        avg_win : float
            Average winning trade amount.
        avg_loss : float
            Average losing trade amount.
        target_vol : float
            Target annualised portfolio volatility (for vol-target method).
        daily_vol : float
            Instrument daily volatility.
        num_positions : int
            Expected number of concurrent positions.

        Returns
        -------
        int
            Number of shares (0 if trade should be rejected).
        """
        if price <= 0 or capital <= 0:
            return 0

        methods = {
            "fixed_fractional": self._fixed_fractional,
            "kelly": self._kelly,
            "half_kelly": self._half_kelly,
            "volatility_target": self._vol_target,
            "equal_weight": self._equal_weight,
        }

        fn = methods.get(method.lower(), self._fixed_fractional)

        try:
            qty = fn(
                price=price,
                capital=capital,
                stop_distance_pct=stop_distance_pct,
                risk_pct=risk_pct,
                win_rate=win_rate,
                avg_win=avg_win,
                avg_loss=avg_loss,
                target_vol=target_vol,
                daily_vol=daily_vol,
                num_positions=num_positions,
            )
        except Exception as exc:
            logger.warning("PositionSizer.%s failed: %s -- returning 1", method, exc)
            qty = 1

        # Apply hard caps
        qty = self._apply_caps(qty, price, capital)
        return qty

    # ── Sizing algorithms ────────────────────────────────────

    def _fixed_fractional(
        self, price, capital, stop_distance_pct, risk_pct, **_
    ) -> int:
        """
        Risk N% of capital per trade.

        qty = (capital * risk_pct) / (price * stop_distance_pct)
        """
        if stop_distance_pct <= 0:
            stop_distance_pct = 2.0
        risk_amount = capital * (risk_pct / 100.0)
        risk_per_share = price * (stop_distance_pct / 100.0)
        if risk_per_share <= 0:
            return 1
        return int(risk_amount / risk_per_share)

    def _kelly(
        self, price, capital, win_rate, avg_win, avg_loss, stop_distance_pct, **_
    ) -> int:
        """
        Kelly Criterion: f* = (b * p - q) / b

        Where b = avg_win/avg_loss, p = win_rate, q = 1 - win_rate.
        """
        if avg_loss <= 0:
            avg_loss = 1.0
        b = avg_win / avg_loss
        p = min(max(win_rate, 0.01), 0.99)
        q = 1.0 - p

        f_star = (b * p - q) / b
        f_star = max(0, min(f_star, 0.50))  # Cap at 50%

        notional = capital * f_star
        if price <= 0:
            return 0
        return int(notional / price)

    def _half_kelly(self, **kwargs) -> int:
        """Conservative Kelly — half the optimal fraction."""
        full = self._kelly(**kwargs)
        return max(1, full // 2)

    def _vol_target(
        self, price, capital, target_vol, daily_vol, num_positions, **_
    ) -> int:
        """
        Target a specific portfolio volatility.

        Allocate capital such that: daily_vol * weight ≈ target_daily_vol
        """
        if daily_vol <= 0:
            daily_vol = 0.02
        if num_positions <= 0:
            num_positions = 1

        # Convert annual target to daily (approx √252)
        target_daily = target_vol / math.sqrt(252)

        # Weight per position
        weight = target_daily / (daily_vol * math.sqrt(num_positions))
        weight = min(weight, self._max_pct)

        notional = capital * weight
        if price <= 0:
            return 0
        return int(notional / price)

    def _equal_weight(self, price, capital, num_positions, **_) -> int:
        """Equal capital allocation across N positions."""
        if num_positions <= 0:
            num_positions = 5
        allocation = capital / num_positions
        allocation = min(allocation, capital * self._max_pct)
        if price <= 0:
            return 0
        return int(allocation / price)

    # ── Caps ─────────────────────────────────────────────────

    def _apply_caps(self, qty: int, price: float, capital: float) -> int:
        """Apply hard caps to computed quantity."""
        if qty <= 0:
            return 0

        # Max quantity
        qty = min(qty, self._max_qty)

        # Max notional
        if price > 0:
            max_by_notional = int(self._max_notional / price)
            qty = min(qty, max_by_notional)

        # Max % of capital
        if price > 0 and capital > 0:
            max_by_pct = int((capital * self._max_pct) / price)
            qty = min(qty, max_by_pct)

        return max(qty, 0)

    # ── Info ─────────────────────────────────────────────────

    @staticmethod
    def available_methods() -> list[str]:
        return [
            "fixed_fractional",
            "kelly",
            "half_kelly",
            "volatility_target",
            "equal_weight",
        ]
