"""
app/data_feed/adapters/upstox_ws.py
====================================
Upstox v2 WebSocket adapter.

Wraps Upstox's WebSocket streaming API into the LiveFeedAdapter interface
so ticks are emitted as raw dicts for normalisation.

Requirements:
    pip install upstox-python-sdk websocket-client

Credentials needed:
    - access_token: OAuth2 access token from Upstox login flow

This is a *paper-trading* adapter — receives real market data but
all order execution goes through SimulatedBroker.
"""

import json
import logging
import threading
from typing import Optional

from app.data_feed.live_feed import LiveFeedAdapter

logger = logging.getLogger(__name__)


class UpstoxWSAdapter(LiveFeedAdapter):
    """
    Connects to Upstox v2 WebSocket for real-time market data.

    Upstox v2 tick format (MarketDataFeed)::

        {
            "type": "live_feed",
            "feeds": {
                "NSE_EQ|INE002A01018": {
                    "ff": {
                        "marketFF": {
                            "ltpc": {"ltp": 2500.00, "cp": 2490.00},
                            "marketOHLC": {
                                "ohlc": [
                                    {"open": 2490, "high": 2510, "low": 2485, "close": 2500}
                                ]
                            },
                            "eFeedDetails": {
                                "totBuyQty": 50000,
                                "totSellQty": 45000
                            },
                            "marketLevel": {
                                "bidAskQuote": [
                                    {"bidP": 2499.95, "askP": 2500.05,
                                     "bidQ": 100, "askQ": 150}
                                ]
                            }
                        }
                    }
                }
            }
        }
    """

    def __init__(self):
        super().__init__()
        self._ws = None
        self._access_token: str = ""
        self._instrument_keys: list[str] = []
        self._symbol_map: dict[str, str] = {}  # instrument_key → trading symbol
        self._ws_thread: Optional[threading.Thread] = None

    @property
    def name(self) -> str:
        return "upstox"

    def connect(self, symbols: list[str], credentials: dict = None) -> None:
        """
        Connect to Upstox WebSocket.

        Parameters
        ----------
        symbols : list[str]
            Trading symbols (e.g., ["RELIANCE", "TCS"])
        credentials : dict
            Must contain 'access_token'
        """
        creds = credentials or {}
        self._access_token = creds.get("access_token", "")

        if not self._access_token:
            raise ValueError("Upstox adapter requires 'access_token'")

        self._instrument_keys = self._resolve_instrument_keys(symbols)

        # Get WebSocket URL from Upstox API
        ws_url = self._get_ws_url()
        if not ws_url:
            raise ConnectionError("Failed to get Upstox WebSocket URL")

        self._start_ws(ws_url)
        self._connected = True

        logger.info(
            "Upstox WebSocket connecting — %d instruments",
            len(self._instrument_keys),
        )

    def disconnect(self) -> None:
        """Disconnect from Upstox WebSocket."""
        if self._ws:
            try:
                self._ws.close()
            except Exception as exc:
                logger.warning("Upstox disconnect error: %s", exc)
        self._connected = False
        logger.info("Upstox WebSocket disconnected")

    # ── WebSocket Management ─────────────────────────────────

    def _get_ws_url(self) -> Optional[str]:
        """
        Get WebSocket URL from Upstox market data feed auth endpoint.

        In production:
            GET https://api.upstox.com/v2/feed/market-data-feed/authorize
            Headers: Authorization: Bearer {access_token}
        """
        try:
            import requests

            resp = requests.get(
                "https://api.upstox.com/v2/feed/market-data-feed/authorize",
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Accept": "application/json",
                },
                timeout=10,
            )

            if resp.status_code == 200:
                data = resp.json()
                return data.get("data", {}).get("authorizedRedirectUri")
            else:
                logger.error("Upstox WS auth failed: %s", resp.text)
                return None

        except Exception as exc:
            logger.error("Upstox WS URL fetch failed: %s", exc)
            return None

    def _start_ws(self, ws_url: str) -> None:
        """Start WebSocket connection in a background thread."""
        try:
            import websocket
        except ImportError:
            raise ImportError(
                "websocket-client package not installed. "
                "Install with: pip install websocket-client"
            )

        self._ws = websocket.WebSocketApp(
            ws_url,
            on_open=self._on_open,
            on_message=self._on_message,
            on_close=self._on_close,
            on_error=self._on_error,
        )

        self._ws_thread = threading.Thread(
            target=self._ws.run_forever,
            daemon=True,
            name="UpstoxWS",
        )
        self._ws_thread.start()

    def _on_open(self, ws):
        """Subscribe to instruments after connection."""
        logger.info("Upstox WebSocket connected")

        subscribe_msg = {
            "guid": "upstox-feed",
            "method": "sub",
            "data": {
                "mode": "full",
                "instrumentKeys": self._instrument_keys,
            },
        }
        ws.send(json.dumps(subscribe_msg))
        logger.info("Subscribed to %d instruments", len(self._instrument_keys))

    def _on_message(self, ws, message):
        """Process incoming WebSocket messages."""
        try:
            data = json.loads(message) if isinstance(message, str) else message
            feeds = data.get("feeds", {})

            for instrument_key, feed_data in feeds.items():
                raw = self._format_raw_tick(instrument_key, feed_data)
                self._emit_raw(raw)

        except Exception as exc:
            logger.error("Upstox message parse error: %s", exc)

    def _on_close(self, ws, close_code, close_msg):
        """Called when WebSocket connection is closed."""
        logger.warning("Upstox WebSocket closed: %s -- %s", close_code, close_msg)
        self._connected = False

    def _on_error(self, ws, error):
        """Called when WebSocket encounters an error."""
        logger.error("Upstox WebSocket error: %s", error)

    # ── Helpers ──────────────────────────────────────────────

    def _resolve_instrument_keys(self, symbols: list[str]) -> list[str]:
        """
        Resolve trading symbols to Upstox instrument keys.

        Upstox instrument key format: "NSE_EQ|INE002A01018"

        In production, this would query the Upstox instruments API.
        """
        # TODO: Call Upstox instruments API to resolve ISIN codes
        # GET https://api.upstox.com/v2/market-quote/quotes
        logger.warning(
            "Upstox instrument resolution not configured — "
            "provide instrument_keys in credentials"
        )
        return []

    def _format_raw_tick(self, instrument_key: str, feed_data: dict) -> dict:
        """
        Format Upstox tick into our normalised raw tick dict.

        Maps the nested Upstox v2 feed structure to the format
        expected by TickNormalizer._from_upstox.
        """
        symbol = self._symbol_map.get(instrument_key, instrument_key)

        ff = feed_data.get("ff", {})
        market = ff.get("marketFF", {})

        ltpc = market.get("ltpc", {})
        ltp = ltpc.get("ltp", 0)
        close_price = ltpc.get("cp", 0)

        ohlc_list = market.get("marketOHLC", {}).get("ohlc", [{}])
        ohlc = ohlc_list[0] if ohlc_list else {}

        levels = market.get("marketLevel", {}).get("bidAskQuote", [{}])
        level0 = levels[0] if levels else {}

        feed_details = market.get("eFeedDetails", {})

        return {
            "source": "upstox",
            "instrument_key": instrument_key,
            "symbol": symbol,
            "ltp": ltp,
            "close": close_price,
            "open": ohlc.get("open", 0),
            "high": ohlc.get("high", 0),
            "low": ohlc.get("low", 0),
            "volume": feed_details.get("totTradedVol", 0),
            "bid_price": level0.get("bidP", 0),
            "ask_price": level0.get("askP", 0),
            "bid_qty": level0.get("bidQ", 0),
            "ask_qty": level0.get("askQ", 0),
            "total_buy_qty": feed_details.get("totBuyQty", 0),
            "total_sell_qty": feed_details.get("totSellQty", 0),
        }
