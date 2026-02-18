"""
app/core/events.py
==================
Event type definitions for the event-driven trading engine.

Every inter-component communication flows through typed Event objects
published on the EventBus.  This module defines:

    - ``EventType`` enum — all event categories
    - ``Event`` dataclass — immutable event envelope
    - Convenience constructors for common events

Design principles:
    - Events are immutable (frozen dataclass)
    - Every event carries a source identifier for tracing
    - ``data`` dict holds event-specific payload
    - All timestamps are UTC epoch floats
"""

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Optional


class EventType(Enum):
    """All event categories in the trading system."""

    # ── Market data ──────────────────────────────────────────
    TICK = auto()  # Raw tick from data feed
    CANDLE_CLOSED = auto()  # Completed OHLCV candle
    ORDERBOOK_UPDATE = auto()  # L2 order book snapshot (future)

    # ── Strategy ─────────────────────────────────────────────
    SIGNAL = auto()  # Strategy signal (BUY/SELL)
    SIGNAL_REJECTED = auto()  # Signal blocked by risk/validator

    # ── Execution ────────────────────────────────────────────
    ORDER_SUBMITTED = auto()  # Order sent to broker
    ORDER_ACKED = auto()  # Broker acknowledged receipt
    ORDER_FILLED = auto()  # Fully filled
    ORDER_PARTIAL = auto()  # Partially filled
    ORDER_CANCELLED = auto()  # Cancelled
    ORDER_REJECTED = auto()  # Rejected by broker

    # ── Risk ─────────────────────────────────────────────────
    RISK_BREACH = auto()  # Risk limit hit (soft warning)
    DRAWDOWN_ALERT = auto()  # Drawdown threshold crossed
    KILL_SWITCH = auto()  # Emergency stop — no exceptions
    EXPOSURE_WARNING = auto()  # Exposure approaching limit

    # ── Portfolio ────────────────────────────────────────────
    POSITION_OPENED = auto()  # New position created
    POSITION_CLOSED = auto()  # Position fully closed
    POSITION_UPDATED = auto()  # Position size changed

    # ── System ───────────────────────────────────────────────
    ENGINE_STATE = auto()  # State transition (IDLE→RUNNING etc.)
    PNL_SNAPSHOT = auto()  # Periodic PnL snapshot
    HEARTBEAT = auto()  # System health pulse
    CONFIG_CHANGED = auto()  # Configuration updated at runtime


@dataclass(frozen=True, slots=True)
class Event:
    """
    Immutable event envelope.

    Attributes
    ----------
    type : EventType
        Category of the event.
    timestamp : float
        UTC epoch when the event was created.
    symbol : str | None
        Instrument symbol (if applicable).
    data : dict
        Event-specific payload.
    source : str
        Originating component name (for tracing).
    event_id : str
        Unique identifier for deduplication and audit trail.
    """

    type: EventType
    timestamp: float = field(default_factory=time.time)
    symbol: Optional[str] = None
    data: dict[str, Any] = field(default_factory=dict)
    source: str = ""
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])


# ── Convenience constructors ─────────────────────────────────


def tick_event(
    symbol: str,
    price: float,
    volume: int = 0,
    high: float = 0,
    low: float = 0,
    open_: float = 0,
    bid: float = 0,
    ask: float = 0,
    source: str = "data_feed",
) -> Event:
    """Create a TICK event with standard market data fields."""
    return Event(
        type=EventType.TICK,
        symbol=symbol,
        data={
            "price": price,
            "volume": volume,
            "high": high or price,
            "low": low or price,
            "open": open_ or price,
            "bid": bid,
            "ask": ask,
        },
        source=source,
    )


def signal_event(
    symbol: str,
    action: str,
    price: float,
    reason: str = "",
    strategy: str = "",
    qty: int = 0,
    source: str = "strategy",
) -> Event:
    """Create a SIGNAL event from a strategy."""
    return Event(
        type=EventType.SIGNAL,
        symbol=symbol,
        data={
            "action": action,
            "price": price,
            "reason": reason,
            "strategy": strategy,
            "qty": qty,
        },
        source=source,
    )


def order_event(
    event_type: EventType,
    order_id: str,
    symbol: str,
    side: str,
    qty: int,
    price: float,
    filled_qty: int = 0,
    avg_price: float = 0,
    source: str = "broker",
) -> Event:
    """Create an order lifecycle event."""
    return Event(
        type=event_type,
        symbol=symbol,
        data={
            "order_id": order_id,
            "side": side,
            "qty": qty,
            "price": price,
            "filled_qty": filled_qty,
            "avg_price": avg_price,
        },
        source=source,
    )


def risk_event(
    event_type: EventType, reason: str, details: dict = None, source: str = "risk"
) -> Event:
    """Create a risk-related event."""
    return Event(
        type=event_type,
        data={"reason": reason, **(details or {})},
        source=source,
    )
