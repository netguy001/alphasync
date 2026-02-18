"""
app/data_feed/normalizer.py
===========================
Tick normalizer — converts broker-specific tick formats into a
unified schema used throughout the system.

Supported sources:
    - demo   (CSV replay, existing DemoDataFeed)
    - zerodha (KiteTicker binary packets)
    - angelone (SmartAPI JSON WebSocket)
    - upstox  (Upstox WebSocket)

The ``UnifiedTick`` dataclass defines the canonical format.
All downstream consumers (strategy, risk, analytics) depend
ONLY on this format — never on broker-specific fields.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class UnifiedTick:
    """
    Canonical tick format used throughout the trading system.

    Every tick — whether from CSV replay, Zerodha, Angel One,
    or Upstox — is normalized into this structure before being
    published to the EventBus.
    """

    symbol: str = ""  # Normalised symbol (e.g. "RELIANCE.NS")
    exchange: str = "NSE"  # "NSE" | "BSE"
    ltp: float = 0.0  # Last traded price
    bid: float = 0.0  # Best bid price
    ask: float = 0.0  # Best ask price
    bid_qty: int = 0  # Bid depth quantity
    ask_qty: int = 0  # Ask depth quantity
    volume: int = 0  # Cumulative traded volume
    oi: int = 0  # Open interest (F&O)
    high: float = 0.0  # Day high
    low: float = 0.0  # Day low
    open: float = 0.0  # Day open
    close: float = 0.0  # Previous close
    timestamp: float = 0.0  # Exchange timestamp (epoch seconds)
    received_at: float = 0.0  # Local receipt timestamp (for latency)
    source: str = ""  # Data source identifier

    def to_dict(self) -> dict:
        """Convert to dict for legacy compatibility."""
        return {
            "symbol": self.symbol,
            "exchange": self.exchange,
            "price": self.ltp,
            "bid": self.bid,
            "ask": self.ask,
            "volume": self.volume,
            "high": self.high,
            "low": self.low,
            "open": self.open,
            "close": self.close,
            "timestamp": self.timestamp,
            "received_at": self.received_at,
            "source": self.source,
        }

    def to_legacy_tick(self) -> dict:
        """Convert to the legacy tick format used by existing strategies."""
        return {
            "symbol": self.symbol,
            "price": self.ltp,
            "high": self.high,
            "low": self.low,
            "open": self.open,
            "close": self.close,
            "volume": self.volume,
            "timestamp": (
                self.timestamp
                if isinstance(self.timestamp, str)
                else time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(self.timestamp))
            ),
        }


class TickNormalizer:
    """
    Normalize raw broker ticks into UnifiedTick.

    Each broker sends data in a different format:
        - Zerodha: binary packets via kiteconnect
        - Angel One: JSON via smartapi websocket
        - Upstox: JSON/protobuf via websocket
        - Demo: dict from CSV replay

    This class handles all format differences so downstream code
    never needs to know the data source.
    """

    def normalize(self, raw: dict, source: str = "demo") -> UnifiedTick:
        """
        Normalize a raw tick dict into UnifiedTick.

        Parameters
        ----------
        raw : dict
            Raw tick data from any source.
        source : str
            Source identifier ("demo", "zerodha", "angelone", "upstox").

        Returns
        -------
        UnifiedTick
            Normalised tick.
        """
        received = time.time()

        if source == "zerodha":
            return self._from_zerodha(raw, received)
        elif source == "angelone":
            return self._from_angelone(raw, received)
        elif source == "upstox":
            return self._from_upstox(raw, received)
        else:
            return self._from_demo(raw, received)

    def _from_demo(self, raw: dict, received: float) -> UnifiedTick:
        """Convert demo CSV tick to UnifiedTick."""
        price = raw.get("price", 0.0)
        return UnifiedTick(
            symbol=raw.get("symbol", ""),
            exchange="NSE",
            ltp=price,
            bid=price * 0.9999,  # Simulate narrow spread
            ask=price * 1.0001,
            volume=int(raw.get("volume", 0)),
            high=raw.get("high", price),
            low=raw.get("low", price),
            open=raw.get("open", price),
            close=raw.get("close", price),
            timestamp=raw.get("timestamp", received),
            received_at=received,
            source="demo",
        )

    def _from_zerodha(self, raw: dict, received: float) -> UnifiedTick:
        """
        Convert Zerodha KiteTicker format to UnifiedTick.

        Zerodha tick format (from kiteconnect):
            {
                "tradable": True,
                "mode": "full",
                "instrument_token": 738561,
                "last_price": 2456.5,
                "ohlc": {"open": 2440, "high": 2460, "low": 2435, "close": 2442},
                "depth": {
                    "buy": [{"price": 2456.0, "quantity": 500}, ...],
                    "sell": [{"price": 2457.0, "quantity": 300}, ...]
                },
                "volume_traded": 1234567,
                "oi": 0,
                "exchange_timestamp": datetime.datetime(...)
            }
        """
        depth = raw.get("depth", {})
        buy_depth = depth.get("buy", [{}])
        sell_depth = depth.get("sell", [{}])
        ohlc = raw.get("ohlc", {})

        # Handle exchange_timestamp
        ts = raw.get("exchange_timestamp")
        if hasattr(ts, "timestamp"):
            ts = ts.timestamp()
        elif ts is None:
            ts = received

        return UnifiedTick(
            symbol=raw.get("tradingsymbol", raw.get("symbol", "")),
            exchange=raw.get("exchange", "NSE"),
            ltp=float(raw.get("last_price", 0)),
            bid=float(buy_depth[0].get("price", 0)) if buy_depth else 0,
            ask=float(sell_depth[0].get("price", 0)) if sell_depth else 0,
            bid_qty=int(buy_depth[0].get("quantity", 0)) if buy_depth else 0,
            ask_qty=int(sell_depth[0].get("quantity", 0)) if sell_depth else 0,
            volume=int(raw.get("volume_traded", raw.get("volume", 0))),
            oi=int(raw.get("oi", 0)),
            high=float(ohlc.get("high", 0)),
            low=float(ohlc.get("low", 0)),
            open=float(ohlc.get("open", 0)),
            close=float(ohlc.get("close", 0)),
            timestamp=float(ts),
            received_at=received,
            source="zerodha",
        )

    def _from_angelone(self, raw: dict, received: float) -> UnifiedTick:
        """
        Convert Angel One SmartAPI WebSocket format to UnifiedTick.

        Angel One tick format:
            {
                "token": "3045",
                "symbol": "SBIN-EQ",
                "ltp": 540.50,
                "open": 538.00,
                "high": 542.00,
                "low": 537.50,
                "close": 539.00,
                "volume": 5678901,
                "best_bid_price": 540.45,
                "best_ask_price": 540.55,
                "exchange_timestamp": 1739454330
            }
        """
        return UnifiedTick(
            symbol=raw.get("symbol", raw.get("tradingsymbol", "")),
            exchange=raw.get("exchange", "NSE"),
            ltp=float(raw.get("ltp", raw.get("last_price", 0))),
            bid=float(raw.get("best_bid_price", 0)),
            ask=float(raw.get("best_ask_price", 0)),
            bid_qty=int(raw.get("best_bid_qty", 0)),
            ask_qty=int(raw.get("best_ask_qty", 0)),
            volume=int(raw.get("volume", 0)),
            oi=int(raw.get("oi", 0)),
            high=float(raw.get("high", 0)),
            low=float(raw.get("low", 0)),
            open=float(raw.get("open", 0)),
            close=float(raw.get("close", 0)),
            timestamp=float(raw.get("exchange_timestamp", received)),
            received_at=received,
            source="angelone",
        )

    def _from_upstox(self, raw: dict, received: float) -> UnifiedTick:
        """
        Convert Upstox WebSocket format to UnifiedTick.

        Upstox tick format:
            {
                "instrument_key": "NSE_EQ|INE002A01018",
                "last_price": 2456.5,
                "open_price": 2440,
                "high_price": 2460,
                "low_price": 2435,
                "close_price": 2442,
                "volume": 1234567,
                "best_bid_price": 2456.0,
                "best_ask_price": 2457.0,
                "exchange_timestamp": 1739454330000
            }
        """
        ts = raw.get("exchange_timestamp", received)
        # Upstox sometimes sends millisecond timestamps
        if isinstance(ts, (int, float)) and ts > 1e12:
            ts = ts / 1000.0

        return UnifiedTick(
            symbol=raw.get("symbol", raw.get("instrument_key", "")),
            exchange=raw.get("exchange", "NSE"),
            ltp=float(raw.get("last_price", 0)),
            bid=float(raw.get("best_bid_price", 0)),
            ask=float(raw.get("best_ask_price", 0)),
            bid_qty=int(raw.get("best_bid_qty", 0)),
            ask_qty=int(raw.get("best_ask_qty", 0)),
            volume=int(raw.get("volume", 0)),
            oi=int(raw.get("oi", 0)),
            high=float(raw.get("high_price", raw.get("high", 0))),
            low=float(raw.get("low_price", raw.get("low", 0))),
            open=float(raw.get("open_price", raw.get("open", 0))),
            close=float(raw.get("close_price", raw.get("close", 0))),
            timestamp=float(ts),
            received_at=received,
            source="upstox",
        )
