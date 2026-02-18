"""
app/execution/slippage_model.py
===============================
Configurable slippage models for realistic paper-trading simulation.

Models:
    FixedSlippage            — constant percentage (simplest)
    VolumeWeightedSlippage   — proportional to participation rate
    HistoricalSlippage       — sample from historical tick-level fills

All models implement the ``SlippageModel`` ABC.
"""

import logging
import math
import random
from abc import ABC, abstractmethod
from typing import Optional

logger = logging.getLogger(__name__)


class SlippageModel(ABC):
    """Abstract slippage model."""

    @abstractmethod
    def compute(
        self,
        side: str,
        price: float,
        qty: int,
        avg_daily_volume: int = 1_000_000,
    ) -> float:
        """
        Return estimated slippage in **price units** (always positive).

        Parameters
        ----------
        side : str
            ``"BUY"`` or ``"SELL"``.
        price : float
            Decision price (mid-price at signal time).
        qty : int
            Order quantity.
        avg_daily_volume : int
            Average daily volume for the instrument.
        """
        ...

    @property
    @abstractmethod
    def name(self) -> str: ...


class FixedSlippage(SlippageModel):
    """
    Fixed percentage slippage (the simplest model).

    Every order pays ``pct`` of price regardless of size or volume.
    """

    def __init__(self, pct: float = 0.05):
        """
        Parameters
        ----------
        pct : float
            Slippage as percentage of price (e.g. 0.05 = 0.05%).
        """
        self._pct = pct / 100.0

    @property
    def name(self) -> str:
        return f"fixed({self._pct * 100:.2f}%)"

    def compute(
        self, side: str, price: float, qty: int, avg_daily_volume: int = 1_000_000
    ) -> float:
        return abs(price * self._pct)


class VolumeWeightedSlippage(SlippageModel):
    """
    Square-root market impact model.

    Based on the Almgren-Chriss framework::

        impact = σ_daily * sqrt(qty / ADV) * price

    Where σ_daily is daily volatility.  This captures the empirical
    observation that market impact scales with the square root of
    participation rate.

    For Indian markets, typical σ_daily:
        - Large-cap (RELIANCE, TCS):  ~1.5-2.5%
        - Mid-cap:                    ~2.5-4.0%
        - Small-cap:                  ~4.0-8.0%
    """

    def __init__(self, sigma_daily: float = 0.02, impact_coefficient: float = 1.0):
        """
        Parameters
        ----------
        sigma_daily : float
            Daily volatility as decimal (0.02 = 2%).
        impact_coefficient : float
            Scaling factor to tune the model.
        """
        self._sigma = sigma_daily
        self._coeff = impact_coefficient

    @property
    def name(self) -> str:
        return f"volume_weighted(σ={self._sigma:.3f})"

    def compute(
        self, side: str, price: float, qty: int, avg_daily_volume: int = 1_000_000
    ) -> float:
        if avg_daily_volume <= 0:
            avg_daily_volume = 1_000_000
        participation = qty / avg_daily_volume
        # Square-root impact
        impact = self._sigma * math.sqrt(participation) * self._coeff * price
        # Add small random noise (±10% of computed impact)
        noise = random.uniform(0.9, 1.1)
        return abs(impact * noise)


class TieredSlippage(SlippageModel):
    """
    Tiered slippage based on order size brackets.

    Small orders (<1% of ADV): near-zero slippage
    Medium orders (1-5% of ADV): moderate impact
    Large orders (>5% of ADV): significant impact
    """

    def __init__(
        self, small_pct: float = 0.02, medium_pct: float = 0.08, large_pct: float = 0.20
    ):
        self._small = small_pct / 100
        self._medium = medium_pct / 100
        self._large = large_pct / 100

    @property
    def name(self) -> str:
        return "tiered"

    def compute(
        self, side: str, price: float, qty: int, avg_daily_volume: int = 1_000_000
    ) -> float:
        if avg_daily_volume <= 0:
            avg_daily_volume = 1_000_000
        participation = qty / avg_daily_volume

        if participation < 0.01:
            pct = self._small
        elif participation < 0.05:
            pct = self._medium
        else:
            pct = self._large

        noise = random.uniform(0.8, 1.2)
        return abs(price * pct * noise)


def create_slippage_model(model_name: str, **kwargs) -> SlippageModel:
    """Factory function to create slippage models by name."""
    models = {
        "fixed": FixedSlippage,
        "volume_weighted": VolumeWeightedSlippage,
        "tiered": TieredSlippage,
    }
    cls = models.get(model_name.lower())
    if cls is None:
        logger.warning("Unknown slippage model '%s', using fixed", model_name)
        cls = FixedSlippage
    return cls(**kwargs)
