"""
app/analytics/trade_journal.py
==============================
Detailed trade-by-trade analysis and journaling.

Provides:
    - Per-trade breakdown with entry/exit details
    - Tagging and filtering by strategy, symbol, time
    - Trade grading (A/B/C/D based on process quality)
    - Session analysis (morning vs afternoon performance)
"""

import logging
from collections import defaultdict
from typing import Optional

logger = logging.getLogger(__name__)


class TradeJournal:
    """
    Professional trade journal for post-trade analysis.

    Works from the trades table in the DB and enriches each
    trade with analytical metadata.
    """

    def __init__(self, storage_module=None):
        """
        Parameters
        ----------
        storage_module : module
            The app.db.storage module (for fetching trades).
        """
        self._storage = storage_module

    def get_journal(
        self,
        limit: int = 500,
        symbol: Optional[str] = None,
        strategy: Optional[str] = None,
        account_id: str = "default",
    ) -> list[dict]:
        """
        Return enriched trade journal entries.

        Each entry includes:
            - All original trade fields
            - mae (maximum adverse excursion)
            - mfe (maximum favorable excursion)
            - hold_duration (if timestamps available)
            - grade (A/B/C/D)
        """
        if not self._storage:
            return []

        try:
            trades = self._storage.get_trades(limit=limit, account_id=account_id)
        except Exception as exc:
            logger.warning("TradeJournal: failed to fetch trades: %s", exc)
            return []

        # Filter
        if symbol:
            trades = [t for t in trades if t.get("symbol") == symbol]
        if strategy:
            trades = [t for t in trades if t.get("strategy") == strategy]

        # Enrich each trade
        enriched = []
        for t in trades:
            entry = dict(t)
            pnl = entry.get("pnl", 0)
            price = entry.get("price", 0)
            qty = entry.get("qty", 0)

            # Grade based on PnL relative to risk taken
            entry["grade"] = self._grade_trade(entry)

            # Return percentage
            if price > 0 and qty > 0:
                entry["return_pct"] = round(pnl / (price * qty) * 100, 2)
            else:
                entry["return_pct"] = 0

            # R-multiple (PnL / risk amount)
            stop_loss = entry.get("stop_loss", 0)
            if stop_loss > 0 and price > 0:
                risk_per_share = abs(price - stop_loss)
                if risk_per_share > 0:
                    entry["r_multiple"] = round(pnl / (risk_per_share * max(qty, 1)), 2)
                else:
                    entry["r_multiple"] = 0
            else:
                entry["r_multiple"] = 0

            enriched.append(entry)

        return enriched

    def _grade_trade(self, trade: dict) -> str:
        """
        Grade a trade A-D based on process quality.

        A: Profitable with good R-multiple (>2R)
        B: Profitable but small gain (<2R)
        C: Small loss (within risk budget)
        D: Large loss (exceeded stop-loss)
        """
        pnl = trade.get("pnl", 0)
        price = trade.get("price", 0)
        qty = trade.get("qty", 0)
        stop_loss = trade.get("stop_loss", 0)

        if pnl > 0:
            if price > 0 and qty > 0:
                return_pct = pnl / (price * qty) * 100
                if return_pct > 2.0:
                    return "A"
            return "B"
        else:
            if stop_loss > 0 and price > 0:
                expected_loss = abs(price - stop_loss) * max(qty, 1)
                if abs(pnl) <= expected_loss * 1.1:
                    return "C"  # Loss within risk budget
            return "D"

    def get_stats_by_strategy(self, account_id: str = "default") -> dict:
        """Performance breakdown by strategy."""
        journal = self.get_journal(limit=10_000, account_id=account_id)
        return self._group_stats(journal, key="strategy")

    def get_stats_by_symbol(self, account_id: str = "default") -> dict:
        """Performance breakdown by symbol."""
        journal = self.get_journal(limit=10_000, account_id=account_id)
        return self._group_stats(journal, key="symbol")

    def get_stats_by_side(self, account_id: str = "default") -> dict:
        """Performance breakdown by side (BUY vs SELL)."""
        journal = self.get_journal(limit=10_000, account_id=account_id)
        return self._group_stats(journal, key="side")

    def _group_stats(self, trades: list[dict], key: str) -> dict:
        """Group trades by a key and compute stats per group."""
        groups: dict[str, list] = defaultdict(list)
        for t in trades:
            group = t.get(key, "unknown")
            groups[group].append(t.get("pnl", 0))

        result = {}
        for group, pnls in groups.items():
            winners = [p for p in pnls if p > 0]
            losers = [p for p in pnls if p < 0]
            result[group] = {
                "total_pnl": round(sum(pnls), 2),
                "trade_count": len(pnls),
                "win_rate": round(len(winners) / len(pnls) * 100, 1) if pnls else 0,
                "avg_pnl": round(sum(pnls) / len(pnls), 2) if pnls else 0,
                "total_wins": round(sum(winners), 2),
                "total_losses": round(sum(losers), 2),
            }
        return result
