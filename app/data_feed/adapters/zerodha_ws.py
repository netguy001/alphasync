"""
app/data_feed/adapters/zerodha_ws.py
=====================================
Zerodha KiteTicker WebSocket adapter.

Wraps Zerodha's ``kiteconnect.KiteTicker`` into the LiveFeedAdapter
interface so ticks are emitted as raw dicts for normalisation.

Requirements:
    pip install kiteconnect

Credentials needed:
    - api_key: Zerodha API key
    - access_token: Session token from login flow

This is a *paper-trading* adapter — receives real market data but
all order execution goes through SimulatedBroker.
"""

import logging
from typing import Optional

from app.data_feed.live_feed import LiveFeedAdapter

logger = logging.getLogger(__name__)


class ZerodhaWSAdapter(LiveFeedAdapter):
    """
    Connects to Zerodha KiteTicker WebSocket for real-time market data.

    Tick format from Zerodha::

        {
            "instrument_token": 738561,
            "last_price": 2500.00,
            "volume": 1234567,
            "ohlc": {"open": 2490, "high": 2510, "low": 2485, "close": 2500},
            "change": 0.52,
            "depth": {
                "buy": [{"quantity": 100, "price": 2499.95, "orders": 5}, ...],
                "sell": [{"quantity": 150, "price": 2500.05, "orders": 3}, ...]
            }
        }
    """

    def __init__(self):
        super().__init__()
        self._kws = None
        self._api_key: str = ""
        self._access_token: str = ""
        self._instrument_tokens: list[int] = []
        self._symbol_map: dict[int, str] = {}  # token → trading symbol

    @property
    def name(self) -> str:
        return "zerodha"

    def connect(self, symbols: list[str], credentials: dict = None) -> None:
        """
        Connect to Zerodha WebSocket.

        Parameters
        ----------
        symbols : list[str]
            Trading symbols (e.g., ["RELIANCE", "TCS"])
        credentials : dict
            Must contain 'api_key' and 'access_token'
        """
        try:
            from kiteconnect import KiteTicker
        except ImportError:
            raise ImportError(
                "kiteconnect package not installed. "
                "Install with: pip install kiteconnect"
            )

        creds = credentials or {}
        self._api_key = creds.get("api_key", "")
        self._access_token = creds.get("access_token", "")

        if not self._api_key or not self._access_token:
            raise ValueError("Zerodha adapter requires 'api_key' and 'access_token'")

        # Resolve instrument tokens from symbols
        self._instrument_tokens = self._resolve_tokens(symbols)

        self._kws = KiteTicker(self._api_key, self._access_token)
        self._kws.on_ticks = self._on_ticks
        self._kws.on_connect = self._on_connect
        self._kws.on_close = self._on_close
        self._kws.on_error = self._on_error

        logger.info(
            "Zerodha KiteTicker connecting — %d tokens", len(self._instrument_tokens)
        )
        self._kws.connect(threaded=True)
        self._connected = True

    def disconnect(self) -> None:
        """Disconnect from Zerodha WebSocket."""
        if self._kws:
            try:
                self._kws.close()
            except Exception as exc:
                logger.warning("Zerodha disconnect error: %s", exc)
        self._connected = False
        logger.info("Zerodha WebSocket disconnected")

    # ── KiteTicker Callbacks ─────────────────────────────────

    def _on_connect(self, ws, response):
        """Called when WebSocket connection is established."""
        logger.info("Zerodha WebSocket connected")
        ws.subscribe(self._instrument_tokens)
        ws.set_mode(ws.MODE_FULL, self._instrument_tokens)

    def _on_ticks(self, ws, ticks):
        """Called when ticks are received."""
        for tick in ticks:
            raw = self._format_raw_tick(tick)
            self._emit_raw(raw)

    def _on_close(self, ws, code, reason):
        """Called when WebSocket connection is closed."""
        logger.warning("Zerodha WebSocket closed: %s -- %s", code, reason)
        self._connected = False

    def _on_error(self, ws, code, reason):
        """Called when WebSocket encounters an error."""
        logger.error("Zerodha WebSocket error: %s -- %s", code, reason)

    # ── Helpers ──────────────────────────────────────────────

    def _resolve_tokens(self, symbols: list[str]) -> list[int]:
        """
        Resolve trading symbols to instrument tokens.

        In production, this would query Zerodha's instrument list.
        For now, returns empty list (needs instruments CSV mapping).
        """
        # TODO: Load instruments CSV from Zerodha and build token map
        # instruments = kite.instruments("NSE")
        # token_map = {i['tradingsymbol']: i['instrument_token'] for i in instruments}
        logger.warning(
            "Zerodha token resolution not configured — "
            "provide instrument_tokens in credentials"
        )
        return []

    def _format_raw_tick(self, tick: dict) -> dict:
        """
        Format Zerodha tick into our normalised raw tick dict.

        Maps Zerodha fields to the format expected by TickNormalizer._from_zerodha.
        """
        token = tick.get("instrument_token", 0)
        symbol = self._symbol_map.get(token, f"TOKEN_{token}")

        depth = tick.get("depth", {})
        buy_depth = depth.get("buy", [{}])
        sell_depth = depth.get("sell", [{}])

        bid = buy_depth[0].get("price", 0) if buy_depth else 0
        ask = sell_depth[0].get("price", 0) if sell_depth else 0

        ohlc = tick.get("ohlc", {})

        return {
            "source": "zerodha",
            "instrument_token": token,
            "tradingsymbol": symbol,
            "last_price": tick.get("last_price", 0),
            "volume_traded": tick.get("volume", 0),
            "best_bid_price": bid,
            "best_ask_price": ask,
            "ohlc": ohlc,
            "change": tick.get("change", 0),
            "exchange_timestamp": tick.get("exchange_timestamp"),
        }
