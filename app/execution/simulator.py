"""
app/execution/simulator.py
==========================
Market microstructure simulator.

Combines slippage, spread, and latency models into a single
``MarketSimulator`` that transforms a decision price into a
realistic simulated fill price.

Used by the ExecutionManager to provide realistic paper-trading
fills that closely mirror what would happen with a real broker.
"""

import logging
import random
from typing import Optional

from app.execution.slippage_model import SlippageModel, FixedSlippage
from app.execution.latency_model import LatencyModel, GammaLatency

logger = logging.getLogger(__name__)


class SpreadModel:
    """
    Bid-ask spread simulation.

    In paper-trading mode we don't have a real order book, so we
    estimate the spread based on:
        - Instrument liquidity (large-cap vs mid-cap)
        - Time of day (wider near open/close)
        - Volatility (wider during high-vol periods)

    For Indian large-caps (RELIANCE, TCS, INFY):
        typical spread = 0.01-0.03% of price (very liquid)

    For mid/small-caps:
        typical spread = 0.05-0.20% of price
    """

    def __init__(self, base_spread_pct: float = 0.03, vol_multiplier: float = 1.0):
        """
        Parameters
        ----------
        base_spread_pct : float
            Base spread as percentage of price (0.03 = 0.03%).
        vol_multiplier : float
            Multiply spread during high-volatility periods.
        """
        self._base_pct = base_spread_pct / 100.0
        self._vol_mult = vol_multiplier

    def compute(self, price: float, volatility: float = 0.0) -> float:
        """
        Compute the bid-ask spread in price units.

        Returns the FULL spread (bid-ask distance).
        Half-spread is what each side pays.
        """
        base = price * self._base_pct
        # Widen spread during volatile periods
        vol_adj = 1.0
        if volatility > 0:
            vol_adj = 1.0 + (volatility * self._vol_mult)
        # Add random noise (±15%)
        noise = random.uniform(0.85, 1.15)
        return abs(base * vol_adj * noise)


class MarketSimulator:
    """
    Unified market microstructure simulator.

    Combines slippage + spread + latency into realistic fill simulation.

    Usage::

        sim = MarketSimulator()
        result = sim.simulate_fill(
            side="BUY", decision_price=2450.0, qty=100
        )
        # result = {
        #     "fill_price": 2451.23,
        #     "slippage": 0.73,
        #     "spread_cost": 0.50,
        #     "latency_ms": 47.3,
        #     "total_cost_bps": 5.0,
        # }
    """

    def __init__(
        self,
        slippage_model: Optional[SlippageModel] = None,
        latency_model: Optional[LatencyModel] = None,
        spread_model: Optional[SpreadModel] = None,
    ):
        self._slippage = slippage_model or FixedSlippage(pct=0.05)
        self._latency = latency_model or GammaLatency(mean_ms=50.0)
        self._spread = spread_model or SpreadModel(base_spread_pct=0.03)

    @property
    def slippage_model(self) -> SlippageModel:
        return self._slippage

    @property
    def latency_model(self) -> LatencyModel:
        return self._latency

    @property
    def spread_model(self) -> SpreadModel:
        return self._spread

    def simulate_fill(
        self,
        side: str,
        decision_price: float,
        qty: int,
        avg_daily_volume: int = 1_000_000,
        volatility: float = 0.0,
    ) -> dict:
        """
        Simulate a realistic fill for a paper order.

        Parameters
        ----------
        side : str
            ``"BUY"`` or ``"SELL"``.
        decision_price : float
            Price at the time the strategy made the decision.
        qty : int
            Order quantity.
        avg_daily_volume : int
            Average daily volume.
        volatility : float
            Current volatility estimate (for spread adjustment).

        Returns
        -------
        dict with keys:
            fill_price, slippage, spread_cost, half_spread,
            latency_ms, total_cost, total_cost_bps
        """
        # 1. Compute spread
        full_spread = self._spread.compute(decision_price, volatility)
        half_spread = full_spread / 2.0

        # 2. Compute slippage
        slippage = self._slippage.compute(side, decision_price, qty, avg_daily_volume)

        # 3. Compute latency
        latency_ms = self._latency.sample()

        # 4. Compute fill price
        if side == "BUY":
            # Buy at ask + slippage
            fill_price = decision_price + half_spread + slippage
        else:
            # Sell at bid - slippage
            fill_price = decision_price - half_spread - slippage

        fill_price = round(fill_price, 2)
        total_cost = abs(fill_price - decision_price) * qty
        total_cost_bps = (
            abs(fill_price - decision_price) / decision_price * 10_000
            if decision_price > 0
            else 0
        )

        result = {
            "fill_price": fill_price,
            "decision_price": decision_price,
            "slippage": round(slippage, 4),
            "spread_cost": round(half_spread, 4),
            "half_spread": round(half_spread, 4),
            "latency_ms": round(latency_ms, 1),
            "total_cost": round(total_cost, 2),
            "total_cost_bps": round(total_cost_bps, 2),
            "models": {
                "slippage": self._slippage.name,
                "latency": self._latency.name,
            },
        }

        logger.debug(
            "SimFill: %s %d @ %.2f -> %.2f  slip=%.4f spread=%.4f lat=%.1fms",
            side,
            qty,
            decision_price,
            fill_price,
            slippage,
            half_spread,
            latency_ms,
        )

        return result

    def config_summary(self) -> dict:
        """Return human-readable configuration summary."""
        return {
            "slippage_model": self._slippage.name,
            "latency_model": self._latency.name,
            "spread_model": f"base={self._spread._base_pct * 100:.3f}%",
        }
