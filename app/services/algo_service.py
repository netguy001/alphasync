"""
app/services/algo_service.py
=============================
Per-user algo engine management — start/stop/status.

Each user gets an isolated algo instance. Algo trades are recorded
in the trades table with algo_run_id for attribution.
"""

import json
import logging
import threading
from datetime import datetime, timezone
from typing import Optional

from app.models.base import db
from app.models.algo_run import AlgoRun
from app.models.trade import Trade

logger = logging.getLogger(__name__)


class AlgoService:
    """Manages algo engine instances per user."""

    # Active algo instances: {user_id: AlgoInstance}
    _instances: dict[str, "AlgoInstance"] = {}
    _lock = threading.Lock()

    @classmethod
    def start_algo(
        cls,
        user_id: str,
        account_id: str,
        strategy: str,
        symbols: list[str] = None,
        config: dict = None,
    ) -> dict:
        """Start an algo engine for a user.

        Only one algo run per user at a time.
        """
        with cls._lock:
            if user_id in cls._instances and cls._instances[user_id].is_running:
                return {"error": "Algo already running for this user"}

        # Create algo run record
        run = AlgoRun(
            user_id=user_id,
            account_id=account_id,
            strategy=strategy,
            symbols=json.dumps(symbols or []),
            config=json.dumps(config or {}),
            status="RUNNING",
            started_at=datetime.now(timezone.utc),
        )
        db.session.add(run)
        db.session.commit()

        # Create and start instance
        instance = AlgoInstance(
            run_id=run.id,
            user_id=user_id,
            account_id=account_id,
            strategy=strategy,
            symbols=symbols or [],
            config=config or {},
        )
        instance.start()

        with cls._lock:
            cls._instances[user_id] = instance

        logger.info(
            "Algo started: user=%s strategy=%s run=%s",
            user_id[:8],
            strategy,
            run.id[:8],
        )
        return {"status": "started", "algo_run": run.to_dict()}

    @classmethod
    def stop_algo(cls, user_id: str) -> dict:
        """Stop the algo engine for a user."""
        with cls._lock:
            instance = cls._instances.get(user_id)

        if not instance:
            return {"error": "No algo running for this user"}

        instance.stop()

        # Update algo run record
        run = AlgoRun.query.get(instance.run_id)
        if run:
            run.status = "STOPPED"
            run.stopped_at = datetime.now(timezone.utc)

            # Compute summary
            trades = Trade.query.filter_by(algo_run_id=run.id).all()
            run.total_trades = len(trades)
            run.total_pnl = sum(t.pnl for t in trades)
            winning = [t for t in trades if t.pnl > 0]
            run.win_rate = (len(winning) / len(trades) * 100) if trades else 0

            db.session.commit()

        with cls._lock:
            cls._instances.pop(user_id, None)

        logger.info("Algo stopped: user=%s", user_id[:8])
        return {"status": "stopped", "algo_run": run.to_dict() if run else {}}

    @classmethod
    def get_status(cls, user_id: str) -> dict:
        """Get current algo status for a user."""
        with cls._lock:
            instance = cls._instances.get(user_id)

        if not instance:
            # Check for historical runs
            last_run = (
                AlgoRun.query.filter_by(user_id=user_id)
                .order_by(AlgoRun.created_at.desc())
                .first()
            )
            return {
                "running": False,
                "last_run": last_run.to_dict() if last_run else None,
            }

        return {
            "running": instance.is_running,
            "run_id": instance.run_id,
            "strategy": instance.strategy,
            "signals_count": instance.signal_count,
            "trades_count": instance.trade_count,
        }

    @classmethod
    def get_runs(cls, user_id: str, limit: int = 20) -> list[dict]:
        """Get algo run history for a user."""
        runs = (
            AlgoRun.query.filter_by(user_id=user_id)
            .order_by(AlgoRun.created_at.desc())
            .limit(limit)
            .all()
        )
        return [r.to_dict() for r in runs]

    @classmethod
    def feed_tick(cls, tick: dict) -> None:
        """Feed a tick to all running algo instances.

        Called from the tick loop for each tick.
        """
        with cls._lock:
            instances = list(cls._instances.values())

        for inst in instances:
            if inst.is_running:
                try:
                    inst.on_tick(tick)
                except Exception as exc:
                    logger.error(
                        "Algo tick error for user %s: %s", inst.user_id[:8], exc
                    )


class AlgoInstance:
    """A single running algo engine instance for one user."""

    def __init__(
        self,
        run_id: str,
        user_id: str,
        account_id: str,
        strategy: str,
        symbols: list[str],
        config: dict,
    ):
        self.run_id = run_id
        self.user_id = user_id
        self.account_id = account_id
        self.strategy = strategy
        self.symbols = symbols
        self.config = config
        self._running = False
        self._strategy_engine = None
        self.signal_count = 0
        self.trade_count = 0

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        """Initialize and start the strategy engine."""
        from app.strategy.strategies import STRATEGY_REGISTRY

        cls = STRATEGY_REGISTRY.get(self.strategy)
        if cls is None:
            logger.error("Unknown strategy: %s", self.strategy)
            return

        self._strategy_engine = cls(**self.config)
        self._running = True
        logger.info(
            "AlgoInstance started: %s for user %s", self.strategy, self.user_id[:8]
        )

    def stop(self) -> None:
        self._running = False
        self._strategy_engine = None

    def on_tick(self, tick: dict) -> Optional[dict]:
        """Process a tick through the strategy.

        If a signal is generated, places an order via TradingService.
        """
        if not self._running or not self._strategy_engine:
            return None

        sym = tick.get("symbol", "")
        if self.symbols and sym not in self.symbols:
            return None

        signal = self._strategy_engine.on_tick(tick)
        if signal is None:
            return None

        self.signal_count += 1

        # Place order via TradingService
        from app.services.trading_service import TradingService

        result = TradingService.place_order(
            account_id=self.account_id,
            symbol=signal.get("symbol", sym),
            side=signal.get("action", "BUY"),
            qty=signal.get("qty", 10),
            price=signal.get("price", tick.get("price", 0)),
            strategy=self.strategy,
            algo_run_id=self.run_id,
        )

        if "order" in result:
            self.trade_count += 1
            # Update the algo run record
            try:
                run = AlgoRun.query.get(self.run_id)
                if run:
                    run.total_signals = self.signal_count
                    run.total_trades = self.trade_count
                    db.session.commit()
            except Exception:
                pass

        return signal
