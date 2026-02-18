"""
app/market_data/simulation_provider.py
======================================
SimulationProvider — CSV replay + synthetic GBM tick generation.

Wraps the existing DemoDataFeed logic and ``SimulatedDataProvider`` into the
new ``BaseProvider`` contract.  This is the DEFAULT provider when no API key
is configured or when the live provider fails.

No network calls are made — everything is local.
"""

import logging
import math
import random
from pathlib import Path
from typing import Callable, Generator, Optional

from app.market_data.base_provider import BaseProvider

logger = logging.getLogger(__name__)

# Realistic NSE starting prices (used when CSV unavailable)
_DEFAULT_PRICES: dict[str, float] = {
    "RELIANCE.NS": 2450.0,
    "TCS.NS": 3800.0,
    "INFY.NS": 1650.0,
    "HDFCBANK.NS": 1580.0,
    "SBIN.NS": 620.0,
}


class SimulationProvider(BaseProvider):
    """Local CSV-replay + GBM synthetic data provider.

    Lifecycle:
        1. ``connect(symbols)`` — loads CSV files, builds generators.
        2. ``get_tick_generator(sym)`` — yields ticks from CSV / GBM forever.
        3. ``get_candles(sym)`` — returns OHLCV from cached CSV.
        4. ``disconnect()`` — tears down generators.
    """

    def __init__(self, data_dir: str = None, tick_interval: float = 0.5):
        from app.config import DATA_DIR

        self._data_dir = Path(data_dir) if data_dir else DATA_DIR
        self._tick_interval = tick_interval
        self._connected = False
        self._symbols: list[str] = []
        self._generators: dict[str, Generator] = {}
        self._subscribers: dict[str, list[Callable]] = {}
        self._last_prices: dict[str, float] = {}

    # ── Identity ──────────────────────────────────────────────

    @property
    def name(self) -> str:
        return "SimulationProvider"

    @property
    def mode(self) -> str:
        return "SIM"

    @property
    def is_connected(self) -> bool:
        return self._connected

    # ── Lifecycle ─────────────────────────────────────────────

    def connect(self, symbols: list[str]) -> bool:
        self._symbols = symbols
        self._generators = {}
        for sym in symbols:
            try:
                self._generators[sym] = self._create_tick_gen(sym)
            except Exception as exc:
                logger.warning(
                    "SimProvider: CSV load failed for %s — using GBM: %s", sym, exc
                )
                self._generators[sym] = self._synthetic_gen(sym)
        self._connected = True
        logger.info("SimulationProvider connected -- %d symbols", len(self._generators))
        return True

    def disconnect(self) -> None:
        self._connected = False
        self._generators.clear()
        self._subscribers.clear()
        logger.info("SimulationProvider disconnected")

    # ── Data retrieval ────────────────────────────────────────

    def get_ltp(self, symbol: str) -> Optional[float]:
        return self._last_prices.get(symbol)

    def get_candles(
        self,
        symbol: str,
        interval: str = "1day",
        outputsize: int = 250,
    ) -> list[dict]:
        try:
            from app.utils.data import load_cached_ohlcv, resolve_symbol

            resolved = resolve_symbol(symbol)
            df = load_cached_ohlcv(resolved)
            if df.empty:
                return []
            candles = []
            for ts, row in df.tail(outputsize).iterrows():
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
            logger.warning("SimProvider get_candles error for %s: %s", symbol, exc)
            return []

    def get_tick_generator(self, symbol: str) -> Generator[dict, None, None]:
        if symbol not in self._generators:
            try:
                self._generators[symbol] = self._create_tick_gen(symbol)
            except Exception:
                self._generators[symbol] = self._synthetic_gen(symbol)
        return self._tick_wrapper(symbol, self._generators[symbol])

    # ── Streaming ─────────────────────────────────────────────

    def subscribe(self, symbols: list[str], on_tick: Callable[[dict], None]) -> None:
        for sym in symbols:
            self._subscribers.setdefault(sym, []).append(on_tick)

    def unsubscribe(self, symbols: list[str]) -> None:
        for sym in symbols:
            self._subscribers.pop(sym, None)

    # ── Internal generators ───────────────────────────────────

    def _tick_wrapper(self, symbol: str, gen: Generator) -> Generator[dict, None, None]:
        """Wraps a raw generator to update ``_last_prices`` and notify subscribers."""
        for tick in gen:
            self._last_prices[symbol] = tick["price"]
            for cb in self._subscribers.get(symbol, []):
                try:
                    cb(tick)
                except Exception as exc:
                    logger.debug("SimProvider subscriber error: %s", exc)
            yield tick

    def _create_tick_gen(self, symbol: str) -> Generator[dict, None, None]:
        from app.utils.data import load_cached_ohlcv, resolve_symbol

        resolved = resolve_symbol(symbol)
        df = load_cached_ohlcv(resolved)
        if not df.empty:
            return self._csv_replay_gen(symbol, df)
        return self._synthetic_gen(symbol)

    def _csv_replay_gen(self, symbol: str, df) -> Generator[dict, None, None]:
        closes = df["Close"].values if "Close" in df.columns else df["close"].values
        highs = df["High"].values if "High" in df.columns else df["high"].values
        lows = df["Low"].values if "Low" in df.columns else df["low"].values
        opens = df["Open"].values if "Open" in df.columns else df["open"].values
        volumes = df["Volume"].values if "Volume" in df.columns else df["volume"].values
        n = len(closes)
        idx = 0
        while True:
            i = idx % n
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
        price = start_price or _DEFAULT_PRICES.get(symbol, random.uniform(500, 3000))
        mu, sigma = 0.0001, 0.005
        while True:
            z = random.gauss(0, 1)
            price *= math.exp((mu - 0.5 * sigma**2) + sigma * z)
            price = max(price, 1.0)
            vol = int(random.uniform(100_000, 500_000))
            h = round(price * (1 + random.uniform(0, 0.005)), 2)
            l = round(price * (1 - random.uniform(0, 0.005)), 2)
            yield {
                "symbol": symbol,
                "price": round(price, 2),
                "open": round(price * (1 + random.uniform(-0.002, 0.002)), 2),
                "high": h,
                "low": l,
                "close": round(price, 2),
                "volume": vol,
                "change_pct": round(z * sigma * 100, 4),
            }
