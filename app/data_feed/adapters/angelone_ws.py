"""
app/data_feed/adapters/angelone_ws.py
======================================
Angel One SmartAPI WebSocket adapter.

Wraps Angel One's ``SmartWebSocket`` into the LiveFeedAdapter interface
so ticks are emitted as raw dicts for normalisation.

Requirements:
    pip install smartapi-python

Credentials needed:
    - api_key: Angel One API key
    - client_id: Angel One client ID
    - access_token: JWT token from login flow
    - feed_token: WebSocket feed token

This is a *paper-trading* adapter — receives real market data but
all order execution goes through SimulatedBroker.
"""

import logging
from typing import Optional

from app.data_feed.live_feed import LiveFeedAdapter

logger = logging.getLogger(__name__)


class AngelOneWSAdapter(LiveFeedAdapter):
    """
    Connects to Angel One SmartAPI WebSocket for real-time market data.

    Angel One tick format (SmartWebSocket)::

        {
            "token": "3045",
            "symbol": "SBIN-EQ",
            "ltp": 595.25,
            "open": 590.00,
            "high": 598.00,
            "low": 589.50,
            "close": 592.00,
            "volume": 5432100,
            "best_bid_price": 595.20,
            "best_ask_price": 595.30,
            "best_bid_qty": 500,
            "best_ask_qty": 350,
            "exchange_timestamp": 1700000000
        }
    """

    def __init__(self):
        super().__init__()
        self._ss = None  # SmartWebSocket instance
        self._api_key: str = ""
        self._client_id: str = ""
        self._access_token: str = ""
        self._feed_token: str = ""
        self._token_list: list[dict] = []

    @property
    def name(self) -> str:
        return "angelone"

    def connect(self, symbols: list[str], credentials: dict = None) -> None:
        """
        Connect to Angel One WebSocket.

        Parameters
        ----------
        symbols : list[str]
            Trading symbols (e.g., ["RELIANCE", "TCS"])
        credentials : dict
            Must contain 'api_key', 'client_id', 'access_token', 'feed_token'
        """
        try:
            from SmartApi import SmartWebSocket
        except ImportError:
            raise ImportError(
                "smartapi-python package not installed. "
                "Install with: pip install smartapi-python"
            )

        creds = credentials or {}
        self._api_key = creds.get("api_key", "")
        self._client_id = creds.get("client_id", "")
        self._access_token = creds.get("access_token", "")
        self._feed_token = creds.get("feed_token", "")

        required = ["api_key", "client_id", "access_token", "feed_token"]
        missing = [k for k in required if not creds.get(k)]
        if missing:
            raise ValueError(f"Angel One adapter requires: {', '.join(missing)}")

        self._token_list = self._resolve_tokens(symbols)

        self._ss = SmartWebSocket(
            self._feed_token,
            self._client_id,
        )

        self._ss.on_data = self._on_data
        self._ss.on_open = self._on_open
        self._ss.on_close = self._on_close
        self._ss.on_error = self._on_error

        logger.info("Angel One WebSocket connecting -- %d symbols", len(symbols))

        self._ss.connect()
        self._connected = True

    def disconnect(self) -> None:
        """Disconnect from Angel One WebSocket."""
        if self._ss:
            try:
                self._ss.close_connection()
            except Exception as exc:
                logger.warning("Angel One disconnect error: %s", exc)
        self._connected = False
        logger.info("Angel One WebSocket disconnected")

    # ── SmartWebSocket Callbacks ─────────────────────────────

    def _on_open(self, ws):
        """Called when WebSocket connection is established."""
        logger.info("Angel One WebSocket connected")
        if self._token_list:
            self._ss.subscribe(
                "mw",  # market watch mode
                self._token_list,
            )

    def _on_data(self, ws, message):
        """Called when data is received."""
        if isinstance(message, dict):
            raw = self._format_raw_tick(message)
            self._emit_raw(raw)
        elif isinstance(message, list):
            for tick in message:
                raw = self._format_raw_tick(tick)
                self._emit_raw(raw)

    def _on_close(self, ws):
        """Called when WebSocket connection is closed."""
        logger.warning("Angel One WebSocket closed")
        self._connected = False

    def _on_error(self, ws, error):
        """Called when WebSocket encounters an error."""
        logger.error("Angel One WebSocket error: %s", error)

    # ── Helpers ──────────────────────────────────────────────

    def _resolve_tokens(self, symbols: list[str]) -> list[dict]:
        """
        Resolve trading symbols to Angel One token list format.

        In production, this would query the Angel One instrument master.
        Returns list of dicts: [{"exchangeType": 1, "tokens": ["3045"]}]
        """
        # TODO: Load instrument master from Angel One API
        # from SmartApi import SmartConnect
        # obj = SmartConnect(api_key=self._api_key)
        # instruments = obj.instrument_list()
        logger.warning(
            "Angel One token resolution not configured — "
            "provide token_list in credentials"
        )
        return []

    def _format_raw_tick(self, tick: dict) -> dict:
        """
        Format Angel One tick into our normalised raw tick dict.

        Maps Angel One fields to the format expected by
        TickNormalizer._from_angelone.
        """
        return {
            "source": "angelone",
            "token": tick.get("token", ""),
            "symbol": tick.get("symbol", "UNKNOWN"),
            "ltp": tick.get("ltp", 0),
            "open": tick.get("open", 0),
            "high": tick.get("high", 0),
            "low": tick.get("low", 0),
            "close": tick.get("close", 0),
            "volume": tick.get("volume", 0),
            "best_bid_price": tick.get("best_bid_price", 0),
            "best_ask_price": tick.get("best_ask_price", 0),
            "best_bid_qty": tick.get("best_bid_qty", 0),
            "best_ask_qty": tick.get("best_ask_qty", 0),
            "exchange_timestamp": tick.get("exchange_timestamp"),
        }
