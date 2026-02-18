"""
app/core/event_bus.py
=====================
Thread-safe publish/subscribe event bus — the backbone of the
event-driven trading engine.

Design:
    - Synchronous dispatch (listener runs in publisher's thread)
    - Priority ordering (lower number = higher priority = runs first)
    - Dead letter queue for failed deliveries
    - Event filtering by symbol (optional)
    - Statistics tracking for monitoring

Usage::

    bus = EventBus()
    bus.subscribe(EventType.TICK, my_handler, priority=10)
    bus.publish(tick_event("RELIANCE.NS", 2450.0))

Listeners are called in priority order. If a listener raises an
exception, it is logged and the event is added to the dead-letter
queue — remaining listeners still execute.
"""

import logging
import threading
import time
from collections import defaultdict
from typing import Callable, Optional

from app.core.events import Event, EventType

logger = logging.getLogger(__name__)

# Type alias for event listener functions
Listener = Callable[[Event], None]


class EventBus:
    """
    Thread-safe publish/subscribe event bus.

    Attributes
    ----------
    _listeners : dict[EventType, list[tuple[int, Listener, str|None]]]
        Registered listeners per event type.
        Each entry is (priority, callback, symbol_filter).
    _dead_letters : list[tuple[Event, Exception]]
        Events that caused listener exceptions.
    _event_count : int
        Total events published (for monitoring).
    _paused : bool
        When True, non-system events are silently dropped.
    """

    def __init__(self) -> None:
        self._listeners: dict[EventType, list[tuple[int, Listener, Optional[str]]]] = (
            defaultdict(list)
        )
        self._lock = threading.Lock()
        self._dead_letters: list[tuple[Event, Exception]] = []
        self._event_count: int = 0
        self._event_counts_by_type: dict[str, int] = defaultdict(int)
        self._paused: bool = False
        self._max_dead_letters: int = 1000

    # ── Subscription management ──────────────────────────────

    def subscribe(
        self,
        event_type: EventType,
        listener: Listener,
        priority: int = 50,
        symbol_filter: Optional[str] = None,
    ) -> None:
        """
        Register a listener for an event type.

        Parameters
        ----------
        event_type : EventType
            The event category to listen for.
        listener : Listener
            Callable that accepts an Event.
        priority : int
            Lower number = higher priority (runs first).
            Risk checks should use 1-10, strategies 10-50,
            analytics/logging 50-100.
        symbol_filter : str | None
            If set, listener only receives events for this symbol.
        """
        with self._lock:
            self._listeners[event_type].append((priority, listener, symbol_filter))
            self._listeners[event_type].sort(key=lambda x: x[0])
        logger.debug(
            "EventBus: subscribed %s to %s (priority=%d, symbol=%s)",
            getattr(listener, "__qualname__", str(listener)),
            event_type.name,
            priority,
            symbol_filter or "*",
        )

    def unsubscribe(self, event_type: EventType, listener: Listener) -> None:
        """Remove a listener from an event type."""
        with self._lock:
            self._listeners[event_type] = [
                (p, l, sf)
                for p, l, sf in self._listeners[event_type]
                if l is not listener
            ]

    def unsubscribe_all(self, listener: Listener) -> None:
        """Remove a listener from ALL event types."""
        with self._lock:
            for et in list(self._listeners.keys()):
                self._listeners[et] = [
                    (p, l, sf) for p, l, sf in self._listeners[et] if l is not listener
                ]

    # ── Publishing ───────────────────────────────────────────

    def publish(self, event: Event) -> None:
        """
        Publish an event to all matching listeners.

        Listeners execute synchronously in the publisher's thread,
        ordered by priority (lowest first).

        If a listener raises an exception:
            - The exception is logged
            - The event+exception are added to the dead-letter queue
            - Remaining listeners still execute
        """
        # Drop non-system events when paused
        if self._paused and event.type not in (
            EventType.ENGINE_STATE,
            EventType.KILL_SWITCH,
            EventType.HEARTBEAT,
        ):
            return

        # Snapshot the listener list (avoid holding lock during dispatch)
        with self._lock:
            self._event_count += 1
            self._event_counts_by_type[event.type.name] += 1
            listeners = list(self._listeners.get(event.type, []))

        for priority, listener, symbol_filter in listeners:
            # Apply symbol filter
            if symbol_filter is not None and event.symbol != symbol_filter:
                continue

            try:
                listener(event)
            except Exception as exc:
                listener_name = getattr(listener, "__qualname__", str(listener))
                logger.error(
                    "EventBus: listener %s failed on %s [%s]: %s",
                    listener_name,
                    event.type.name,
                    event.event_id,
                    exc,
                    exc_info=True,
                )
                if len(self._dead_letters) < self._max_dead_letters:
                    self._dead_letters.append((event, exc))

    def publish_many(self, events: list[Event]) -> None:
        """Publish multiple events in sequence."""
        for event in events:
            self.publish(event)

    # ── Control ──────────────────────────────────────────────

    def pause(self) -> None:
        """Pause event dispatch (system events still flow)."""
        self._paused = True
        logger.info("EventBus paused")

    def resume(self) -> None:
        """Resume event dispatch."""
        self._paused = False
        logger.info("EventBus resumed")

    def clear(self) -> None:
        """Remove all subscriptions (for testing)."""
        with self._lock:
            self._listeners.clear()
        self._dead_letters.clear()
        self._event_count = 0
        self._event_counts_by_type.clear()

    # ── Introspection ────────────────────────────────────────

    @property
    def stats(self) -> dict:
        """Return event bus statistics for monitoring."""
        with self._lock:
            subs = {et.name: len(ls) for et, ls in self._listeners.items() if ls}
        return {
            "total_events_published": self._event_count,
            "events_by_type": dict(self._event_counts_by_type),
            "dead_letter_count": len(self._dead_letters),
            "subscriptions": subs,
            "paused": self._paused,
        }

    @property
    def dead_letters(self) -> list[tuple[Event, Exception]]:
        """Return the dead-letter queue (events that caused errors)."""
        return list(self._dead_letters)

    def clear_dead_letters(self) -> int:
        """Clear the dead-letter queue. Returns count cleared."""
        count = len(self._dead_letters)
        self._dead_letters.clear()
        return count

    def has_subscribers(self, event_type: EventType) -> bool:
        """Check if an event type has any registered listeners."""
        with self._lock:
            return bool(self._listeners.get(event_type))
