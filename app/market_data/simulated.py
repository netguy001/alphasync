"""
app/market_data/simulated.py
============================
Simulated market data provider — uses CSV replay + synthetic GBM.

This is the default provider for SIM mode. It replays historical data
from CSV files (downloaded via yfinance) and generates synthetic ticks
using Geometric Brownian Motion when data is unavailable.
"""

import logging
import math
import random
import time
from pathlib import Path
from typing import Any, Callable, Generator, Optional

from app.market_data.provider import MarketDataProvider

logger = logging.getLogger(__name__)


class SimulatedDataProvider(MarketDataProvider):
    """
    CSV replay + synthetic data generator.

    Wraps the existing DemoDataFeed and data utilities to provide
    the MarketDataProvider interface.
    """

    def __init__(self, data_dir: str = None, tick_interval: float = 0.5):
        from app.config import DATA_DIR

        self._data_dir = Path(data_dir) if data_dir else DATA_DIR
        self._tick_interval = tick_interval
        self._connected = False
        self._symbols: list[str] = []
        self._generators: dict[str, Generator] = {}
        self._subscribers: dict[str, list[Callable]] = {}
        self._historical_cache: dict[str, list[dict]] = {}

    @property
    def name(self) -> str:
        return "SimulatedDataProvider"

    @property
    def mode(self) -> str:
        return "SIM"

    @property
    def is_connected(self) -> bool:
        return self._connected

    def connect(self, symbols: list[str]) -> bool:
        """Load CSV data and prepare tick generators."""
        self._symbols = symbols
        self._generators = {}

        for sym in symbols:
            try:
                gen = self._create_tick_gen(sym)
                self._generators[sym] = gen
            except Exception as exc:
                logger.warning("Failed to create generator for %s: %s", sym, exc)
                # Use synthetic fallback
                self._generators[sym] = self._synthetic_gen(sym)

        self._connected = True
        logger.info(
            "SimulatedDataProvider connected — %d symbols", len(self._generators)
        )
        return True

    def disconnect(self) -> None:
        self._connected = False
        self._generators.clear()
        logger.info("SimulatedDataProvider disconnected")

    def get_tick_generator(self, symbol: str) -> Generator[dict, None, None]:
        """Return tick generator for a symbol."""
        if symbol in self._generators:
            return self._generators[symbol]
        # Create on demand
        gen = self._create_tick_gen(symbol)
        self._generators[symbol] = gen
        return gen

    def get_historical(
        self, symbol: str, timeframe: str = "1d", limit: int = 250
    ) -> list[dict]:
        """Return historical OHLCV from cached CSV."""
        try:
            from app.utils.data import load_cached_ohlcv, resolve_symbol

            resolved = resolve_symbol(symbol)
            df = load_cached_ohlcv(resolved)
            if df.empty:
                return []

            candles = []
            for ts, row in df.tail(limit).iterrows():
                candles.append(
                    {
                        "timestamp": str(ts),
                        "open": float(row.get("Open", row.get("open", 0))),
                        "high": float(row.get("High", row.get("high", 0))),
                        "low": float(row.get("Low", row.get("low", 0))),
                        "close": float(row.get("Close", row.get("close", 0))),
                        "volume": float(row.get("Volume", row.get("volume", 0))),
                    }
                )
            return candles
        except Exception as exc:
            logger.warning("Historical data error for %s: %s", symbol, exc)
            return []

    def subscribe(self, symbols: list[str], on_tick: Callable[[dict], None]) -> None:
        """Add a tick callback for symbols."""
        for sym in symbols:
            if sym not in self._subscribers:
                self._subscribers[sym] = []
            self._subscribers[sym].append(on_tick)

    def unsubscribe(self, symbols: list[str]) -> None:
        for sym in symbols:
            self._subscribers.pop(sym, None)

    # ── Internal generators ──────────────────────────────────

    def _create_tick_gen(self, symbol: str) -> Generator[dict, None, None]:
        """Create a tick generator from CSV or synthetic data."""
        try:
            from app.utils.data import load_cached_ohlcv, resolve_symbol

            resolved = resolve_symbol(symbol)
            df = load_cached_ohlcv(resolved)
            if not df.empty:
                return self._csv_replay_gen(symbol, df)
        except Exception:
            pass
        return self._synthetic_gen(symbol)

    def _csv_replay_gen(self, symbol: str, df) -> Generator[dict, None, None]:
        """Replay CSV rows as simulated ticks — loops forever."""
        import numpy as np

        closes = df["Close"].values if "Close" in df.columns else df["close"].values
        highs = df["High"].values if "High" in df.columns else df["high"].values
        lows = df["Low"].values if "Low" in df.columns else df["low"].values
        opens = df["Open"].values if "Open" in df.columns else df["open"].values
        volumes = df["Volume"].values if "Volume" in df.columns else df["volume"].values

        idx = 0
        n = len(closes)
        while True:
            i = idx % n
            # Add micro-noise for realism
            noise = random.uniform(-0.002, 0.002)
            price = float(closes[i]) * (1 + noise)
            yield {
                "symbol": symbol,
                "price": round(price, 2),
                "open": round(float(opens[i]) * (1 + noise * 0.5), 2),
                "high": round(float(highs[i]) * (1 + abs(noise)), 2),
                "low": round(float(lows[i]) * (1 - abs(noise)), 2),
                "close": round(price, 2),
                "volume": int(float(volumes[i]) * random.uniform(0.8, 1.2)),
                "change_pct": round(noise * 100, 4),
            }
            idx += 1

    def _synthetic_gen(
        self, symbol: str, start_price: float = None
    ) -> Generator[dict, None, None]:
        """Generate synthetic ticks using Geometric Brownian Motion."""
        # Realistic starting prices for Indian stocks
        defaults = {
            "RELIANCE.NS": 2450.0,
            "TCS.NS": 3800.0,
            "INFY.NS": 1650.0,
            "HDFCBANK.NS": 1580.0,
            "SBIN.NS": 620.0,
        }
        price = start_price or defaults.get(symbol, random.uniform(500, 3000))
        mu = 0.0001  # drift
        sigma = 0.005  # volatility

        while True:
            dt = 1.0 / 252.0
            z = random.gauss(0, 1)
            price *= math.exp((mu - 0.5 * sigma**2) * dt + sigma * math.sqrt(dt) * z)
            price = max(price, 1.0)

            noise = random.uniform(-0.001, 0.001)
            high = price * (1 + abs(random.gauss(0, 0.002)))
            low = price * (1 - abs(random.gauss(0, 0.002)))

            yield {
                "symbol": symbol,
                "price": round(price, 2),
                "open": round(price * (1 + noise), 2),
                "high": round(high, 2),
                "low": round(low, 2),
                "close": round(price, 2),
                "volume": random.randint(10_000, 500_000),
                "change_pct": round(noise * 100, 4),
            }
