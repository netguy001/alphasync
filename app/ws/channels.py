"""
app/ws/channels.py
==================
Channel-based WebSocket pub/sub manager.

Provides structured channels for the trading platform:
    - market:{symbol}     → tick data, candles, order book
    - orders              → order lifecycle updates
    - trades              → trade fills
    - portfolio           → positions, capital, PnL
    - risk                → risk dashboard, alerts, circuit breakers
    - analytics           → performance metrics, equity curve
    - engine              → engine state, heartbeat
    - strategy:{name}     → strategy-specific signals

Each channel supports:
    - Per-channel throttle (e.g., 200ms for market data)
    - Room-based fan-out via Flask-SocketIO rooms
    - Message batching to reduce WebSocket frame overhead
"""

import logging
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


@dataclass
class ChannelConfig:
    """Configuration for a WebSocket channel."""

    name: str
    throttle_ms: int = 0  # min interval between emits (0 = no throttle)
    batch_size: int = 1  # batch N messages before emitting
    max_buffer: int = 100  # max buffer before dropping oldest
    compress: bool = False  # enable per-message compression


# ── Default Channel Configurations ───────────────────────────

DEFAULT_CHANNELS: dict[str, ChannelConfig] = {
    "market": ChannelConfig("market", throttle_ms=200, batch_size=1),
    "orders": ChannelConfig("orders", throttle_ms=0),
    "trades": ChannelConfig("trades", throttle_ms=0),
    "portfolio": ChannelConfig("portfolio", throttle_ms=500),
    "risk": ChannelConfig("risk", throttle_ms=1000),
    "analytics": ChannelConfig("analytics", throttle_ms=2000),
    "engine": ChannelConfig("engine", throttle_ms=0),
    "strategy": ChannelConfig("strategy", throttle_ms=100),
}


class ChannelManager:
    """
    Manages WebSocket channels with throttling, batching, and room fan-out.

    Integrates with Flask-SocketIO to emit messages to correct rooms.

    Usage::

        cm = ChannelManager(socketio)

        # Server-side: push data to channel
        cm.publish("market:RELIANCE.NS", {"ltp": 2500.0, ...})
        cm.publish("risk", {"drawdown_pct": 3.2, ...})

        # Client subscribes via SocketIO event (handled automatically)
        # socket.emit('subscribe', {channel: 'market:RELIANCE.NS'})
    """

    def __init__(self, socketio=None):
        self._socketio = socketio
        self._lock = threading.Lock()

        # Track subscriptions: channel → set of session IDs
        self._subscriptions: dict[str, set[str]] = defaultdict(set)

        # Channel configs
        self._configs: dict[str, ChannelConfig] = dict(DEFAULT_CHANNELS)

        # Throttle state: channel → last_emit_time
        self._last_emit: dict[str, float] = {}

        # Message buffers for batching: channel → list[dict]
        self._buffers: dict[str, list[dict]] = defaultdict(list)

        # Stats
        self._stats = {
            "messages_published": 0,
            "messages_throttled": 0,
            "messages_emitted": 0,
        }

    def set_socketio(self, socketio) -> None:
        """Set or replace the SocketIO instance (for late binding)."""
        self._socketio = socketio

    # ── Channel Config ───────────────────────────────────────

    def configure_channel(self, name: str, config: ChannelConfig) -> None:
        """Override configuration for a channel."""
        self._configs[name] = config

    def _get_config(self, channel: str) -> ChannelConfig:
        """Get config for a channel, falling back to base channel name."""
        # "market:RELIANCE.NS" → look up "market" config
        base = channel.split(":")[0]
        return self._configs.get(base, ChannelConfig(name=base))

    # ── Pub/Sub ──────────────────────────────────────────────

    def subscribe(self, sid: str, channel: str) -> None:
        """Subscribe a client (by session ID) to a channel."""
        with self._lock:
            self._subscriptions[channel].add(sid)

        # Join SocketIO room
        if self._socketio:
            try:
                from flask_socketio import join_room

                join_room(channel, sid=sid)
            except Exception:
                pass  # May not be in request context

        logger.debug("Client %s subscribed to %s", sid[:8], channel)

    def unsubscribe(self, sid: str, channel: str) -> None:
        """Unsubscribe a client from a channel."""
        with self._lock:
            self._subscriptions[channel].discard(sid)

        if self._socketio:
            try:
                from flask_socketio import leave_room

                leave_room(channel, sid=sid)
            except Exception:
                pass

        logger.debug("Client %s unsubscribed from %s", sid[:8], channel)

    def unsubscribe_all(self, sid: str) -> None:
        """Remove a client from all channels (on disconnect)."""
        with self._lock:
            for channel in list(self._subscriptions.keys()):
                self._subscriptions[channel].discard(sid)

    def publish(self, channel: str, data: dict, event: str = None) -> None:
        """
        Publish data to a channel, respecting throttle/batch settings.

        Parameters
        ----------
        channel : str
            Channel name (e.g., "market:RELIANCE.NS", "risk")
        data : dict
            Data payload to emit
        event : str, optional
            SocketIO event name. Defaults to channel base name.
        """
        self._stats["messages_published"] += 1

        config = self._get_config(channel)
        event_name = event or channel.split(":")[0]

        # ── Throttle check ───────────────────────────────────
        if config.throttle_ms > 0:
            now = time.time()
            last = self._last_emit.get(channel, 0)
            elapsed_ms = (now - last) * 1000

            if elapsed_ms < config.throttle_ms:
                self._stats["messages_throttled"] += 1

                # Buffer for batch delivery
                if config.batch_size > 1:
                    buf = self._buffers[channel]
                    buf.append(data)
                    if len(buf) > config.max_buffer:
                        buf.pop(0)  # drop oldest
                return

            self._last_emit[channel] = now

        # ── Batch check ──────────────────────────────────────
        if config.batch_size > 1:
            buf = self._buffers[channel]
            buf.append(data)
            if len(buf) < config.batch_size:
                return  # wait for more messages

            # Flush batch
            data = {"batch": list(buf)}
            buf.clear()

        # ── Emit ─────────────────────────────────────────────
        self._emit(channel, event_name, data)

    def flush(self, channel: str = None) -> None:
        """Force-flush buffered messages for a channel (or all channels)."""
        channels = [channel] if channel else list(self._buffers.keys())
        for ch in channels:
            buf = self._buffers.get(ch, [])
            if buf:
                event_name = ch.split(":")[0]
                self._emit(ch, event_name, {"batch": list(buf)})
                buf.clear()

    def _emit(self, channel: str, event: str, data: dict) -> None:
        """Emit data via SocketIO to the channel room."""
        if not self._socketio:
            return

        try:
            self._socketio.emit(
                event,
                {"channel": channel, "data": data},
                room=channel,
            )
            self._stats["messages_emitted"] += 1
        except Exception as exc:
            logger.error("ChannelManager emit error [%s]: %s", channel, exc)

    # ── Broadcast (all clients, no room) ─────────────────────

    def broadcast(self, event: str, data: dict) -> None:
        """Broadcast to ALL connected clients (no channel/room filter)."""
        if self._socketio:
            try:
                self._socketio.emit(event, data)
                self._stats["messages_emitted"] += 1
            except Exception as exc:
                logger.error("ChannelManager broadcast error: %s", exc)

    # ── Convenience Publishers ───────────────────────────────

    def publish_tick(self, symbol: str, tick_data: dict) -> None:
        """Publish a market tick to the symbol's market channel."""
        self.publish(f"market:{symbol}", tick_data, event="tick")

    def publish_candle(self, symbol: str, candle_data: dict) -> None:
        """Publish a candle update."""
        self.publish(f"market:{symbol}", candle_data, event="candle_update")

    def publish_order_update(self, order_data: dict) -> None:
        """Publish an order lifecycle update."""
        self.publish("orders", order_data, event="order_update")

    def publish_trade(self, trade_data: dict) -> None:
        """Publish a trade fill."""
        self.publish("trades", trade_data, event="trade_fill")

    def publish_portfolio(self, portfolio_data: dict) -> None:
        """Publish portfolio state (positions, capital, PnL)."""
        self.publish("portfolio", portfolio_data, event="portfolio_update")

    def publish_risk_alert(self, alert_data: dict) -> None:
        """Publish a risk alert or dashboard update."""
        self.publish("risk", alert_data, event="risk_update")

    def publish_analytics(self, analytics_data: dict) -> None:
        """Publish analytics/performance update."""
        self.publish("analytics", analytics_data, event="analytics_update")

    def publish_engine_state(self, state_data: dict) -> None:
        """Publish engine state change."""
        self.publish("engine", state_data, event="engine_state")

    def publish_signal(self, strategy: str, signal_data: dict) -> None:
        """Publish a strategy signal."""
        self.publish(f"strategy:{strategy}", signal_data, event="signal")

    # ── Info ─────────────────────────────────────────────────

    @property
    def stats(self) -> dict:
        return dict(self._stats)

    @property
    def active_channels(self) -> list[str]:
        """Return channels that have at least one subscriber."""
        with self._lock:
            return [ch for ch, subs in self._subscriptions.items() if len(subs) > 0]

    def subscriber_count(self, channel: str) -> int:
        """Return number of subscribers for a channel."""
        with self._lock:
            return len(self._subscriptions.get(channel, set()))
