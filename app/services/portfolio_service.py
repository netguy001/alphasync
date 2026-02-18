"""
app/services/portfolio_service.py
==================================
PortfolioManager -- unified portfolio & capital management service.

Provides a clean API for:
    - Per-user portfolio snapshots (positions, PnL, capital)
    - Account-level risk metrics
    - Portfolio analytics (concentration, exposure)
    - Historical equity tracking

Delegates to TradingService for all DB operations.

Thread-safe: read-only aggregations from DB, no mutable state.
"""

import logging
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)


class PortfolioService:
    """Singleton-style service -- call ``init()`` once at startup."""

    _current_prices: dict = {}

    @classmethod
    def init(cls, capital_manager=None, current_prices: dict = None):
        cls._current_prices = current_prices if current_prices is not None else {}
        logger.info("PortfolioService initialised")

    # ── Per-user portfolio (v2 multi-user path) ──────────────

    @classmethod
    def get_portfolio(cls, account_id: str) -> dict:
        """Return complete portfolio snapshot for an account.

        Combines positions, PnL, capital, and risk metrics.
        """
        from app.services.trading_service import TradingService

        pnl = TradingService.get_pnl(account_id, current_prices=cls._current_prices)
        positions = TradingService.get_positions(account_id)
        open_orders = TradingService.get_open_orders(account_id)

        # Enrich positions with current market price and unrealised PnL
        enriched_positions = {}
        for sym, pos in positions.items():
            ltp = cls._current_prices.get(sym, 0)
            qty = pos.get("qty", 0)
            avg = pos.get("avg_price", 0)
            side = pos.get("side", "BUY")

            if side == "BUY":
                unrealised = (ltp - avg) * qty if ltp > 0 else 0
            else:
                unrealised = (avg - ltp) * qty if ltp > 0 else 0

            enriched_positions[sym] = {
                **pos,
                "ltp": round(ltp, 2),
                "unrealised_pnl": round(unrealised, 2),
                "market_value": round(ltp * qty, 2) if ltp > 0 else 0,
                "cost_basis": round(avg * qty, 2),
            }

        return {
            "account_id": account_id,
            "positions": enriched_positions,
            "position_count": len(positions),
            "open_orders_count": len(open_orders),
            "pnl": pnl,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @classmethod
    def get_concentration(cls, account_id: str) -> dict:
        """Return per-symbol concentration as % of equity."""
        from app.services.trading_service import TradingService

        pnl = TradingService.get_pnl(account_id, current_prices=cls._current_prices)
        positions = TradingService.get_positions(account_id)
        equity = pnl.get("equity", 0)

        if equity <= 0:
            return {"concentrations": {}, "max_concentration": 0, "equity": 0}

        concentrations = {}
        max_conc = 0.0
        for sym, pos in positions.items():
            ltp = cls._current_prices.get(sym, pos.get("avg_price", 0))
            value = abs(pos.get("qty", 0) * ltp)
            pct = round((value / equity) * 100, 2)
            concentrations[sym] = pct
            max_conc = max(max_conc, pct)

        return {
            "concentrations": concentrations,
            "max_concentration": round(max_conc, 2),
            "equity": round(equity, 2),
        }

    # ── Analytics ────────────────────────────────────────────

    @classmethod
    def get_summary(cls, account_id: str) -> dict:
        """Return high-level portfolio summary for dashboard display."""
        from app.services.trading_service import TradingService

        pnl = TradingService.get_pnl(account_id, current_prices=cls._current_prices)
        positions = TradingService.get_positions(account_id)
        trades = TradingService.get_trades(account_id, limit=1000)

        winning = [t for t in trades if t.get("pnl", 0) > 0]
        losing = [t for t in trades if t.get("pnl", 0) < 0]

        return {
            "equity": pnl.get("equity", 0),
            "total_pnl": pnl.get("total_pnl", 0),
            "realised_pnl": pnl.get("realised_pnl", 0),
            "unrealised_pnl": pnl.get("unrealised_pnl", 0),
            "exposure_pct": pnl.get("exposure_pct", 0),
            "open_positions": len(positions),
            "total_trades": len(trades),
            "winning_trades": len(winning),
            "losing_trades": len(losing),
            "win_rate": round(len(winning) / len(trades) * 100, 1) if trades else 0,
            "avg_win": (
                round(sum(t["pnl"] for t in winning) / len(winning), 2)
                if winning
                else 0
            ),
            "avg_loss": (
                round(sum(t["pnl"] for t in losing) / len(losing), 2) if losing else 0
            ),
        }
