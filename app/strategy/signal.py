"""
app/strategy/signal.py
======================
Signal dataclass — canonical representation of a trading signal.

Replaces ad-hoc dicts throughout the codebase with a typed, validated
object that carries all information needed for risk validation and
order execution.
"""

from dataclasses import dataclass, field, asdict
from typing import Optional
import time
import uuid


@dataclass(frozen=True)
class Signal:
    """
    Immutable trading signal emitted by a strategy.

    Attributes
    ----------
    symbol : str
        Trading symbol (e.g., "RELIANCE.NS")
    side : str
        "BUY" or "SELL"
    strategy : str
        Name of the strategy that generated this signal
    price : float
        Reference price at signal generation time
    strength : float
        Signal strength / confidence (0.0 → 1.0)
    qty : int
        Suggested quantity (may be overridden by position sizer)
    order_type : str
        "MARKET" or "LIMIT"
    stop_loss : float
        Stop-loss price (0 = not set)
    take_profit : float
        Take-profit price (0 = not set)
    signal_id : str
        Unique identifier for this signal
    timestamp : float
        Unix timestamp of signal generation
    reason : str
        Human-readable reason for the signal
    metadata : dict
        Additional strategy-specific data (indicator values, etc.)
    """

    symbol: str
    side: str
    strategy: str
    price: float = 0.0
    strength: float = 1.0
    qty: int = 0
    order_type: str = "MARKET"
    stop_loss: float = 0.0
    take_profit: float = 0.0
    signal_id: str = field(default_factory=lambda: str(uuid.uuid4())[:12])
    timestamp: float = field(default_factory=time.time)
    reason: str = ""
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        """Validate signal fields."""
        if self.side not in ("BUY", "SELL"):
            raise ValueError(f"Invalid side: {self.side!r} — must be BUY or SELL")
        if self.strength < 0 or self.strength > 1:
            raise ValueError(f"Signal strength must be 0.0–1.0, got {self.strength}")
        if self.order_type not in ("MARKET", "LIMIT"):
            raise ValueError(
                f"Invalid order_type: {self.order_type!r} — must be MARKET or LIMIT"
            )

    @property
    def is_buy(self) -> bool:
        return self.side == "BUY"

    @property
    def is_sell(self) -> bool:
        return self.side == "SELL"

    @property
    def has_stop_loss(self) -> bool:
        return self.stop_loss > 0

    @property
    def has_take_profit(self) -> bool:
        return self.take_profit > 0

    @property
    def risk_reward_ratio(self) -> Optional[float]:
        """Calculate risk/reward ratio if SL and TP are set."""
        if not self.has_stop_loss or not self.has_take_profit or self.price <= 0:
            return None
        risk = abs(self.price - self.stop_loss)
        reward = abs(self.take_profit - self.price)
        return reward / risk if risk > 0 else None

    def to_dict(self) -> dict:
        """Convert to dict for serialization."""
        d = asdict(self)
        # Add computed properties
        d["is_buy"] = self.is_buy
        d["risk_reward_ratio"] = self.risk_reward_ratio
        return d

    @classmethod
    def from_dict(cls, data: dict) -> "Signal":
        """Create Signal from a dict (e.g., from legacy code)."""
        # Map legacy field names
        return cls(
            symbol=data.get("symbol", ""),
            side=data.get("side", data.get("action", "BUY")).upper(),
            strategy=data.get("strategy", "unknown"),
            price=data.get("price", data.get("ltp", 0)),
            strength=data.get("strength", data.get("confidence", 1.0)),
            qty=data.get("qty", data.get("quantity", 0)),
            order_type=data.get("order_type", "MARKET"),
            stop_loss=data.get("stop_loss", data.get("sl", 0)),
            take_profit=data.get("take_profit", data.get("tp", 0)),
            reason=data.get("reason", ""),
            metadata=data.get("metadata", data.get("details", {})),
        )

    def __repr__(self) -> str:
        return (
            f"Signal({self.side} {self.symbol} @{self.price:.2f} "
            f"qty={self.qty} strategy={self.strategy} "
            f"strength={self.strength:.2f})"
        )
