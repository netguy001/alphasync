"""
app/analytics/attribution.py
=============================
PnL attribution — break down profit/loss by multiple dimensions.

Dimensions:
    - By strategy (which algo made/lost money)
    - By symbol (which instruments performed)
    - By time (hourly/daily/weekly decomposition)
    - By trade type (long vs short)
    - By entry reason (SMA cross, RSI, manual, SL/TP exit)
"""

import logging
from collections import defaultdict
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)


class PnLAttribution:
    """
    Multi-dimensional PnL attribution engine.

    Works from a list of trade dicts (from DB or trade journal).

    Usage::

        attr = PnLAttribution()
        by_strategy = attr.by_strategy(trades)
        by_symbol = attr.by_symbol(trades)
        hourly = attr.by_hour(trades)
    """

    def by_strategy(self, trades: list[dict]) -> dict[str, dict]:
        """Break down PnL by strategy."""
        return self._group_and_summarise(trades, "strategy")

    def by_symbol(self, trades: list[dict]) -> dict[str, dict]:
        """Break down PnL by symbol."""
        return self._group_and_summarise(trades, "symbol")

    def by_side(self, trades: list[dict]) -> dict[str, dict]:
        """Break down PnL by side (BUY vs SELL)."""
        return self._group_and_summarise(trades, "side")

    def by_hour(self, trades: list[dict]) -> dict[int, dict]:
        """
        Break down PnL by hour of day.

        Reveals time-of-day edges (e.g. morning vs afternoon).
        """
        grouped: dict[int, list[float]] = defaultdict(list)
        for t in trades:
            ts = t.get("created_at") or t.get("timestamp", "")
            try:
                if isinstance(ts, str):
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                elif isinstance(ts, (int, float)):
                    dt = datetime.fromtimestamp(ts)
                else:
                    continue
                grouped[dt.hour].append(t.get("pnl", 0))
            except (ValueError, TypeError, OSError):
                continue

        result = {}
        for hour in sorted(grouped.keys()):
            pnls = grouped[hour]
            wins = [p for p in pnls if p > 0]
            result[hour] = {
                "total_pnl": round(sum(pnls), 2),
                "trade_count": len(pnls),
                "win_rate": round(len(wins) / len(pnls) * 100, 1) if pnls else 0,
                "avg_pnl": round(sum(pnls) / len(pnls), 2) if pnls else 0,
            }
        return result

    def by_day_of_week(self, trades: list[dict]) -> dict[str, dict]:
        """
        PnL by weekday — reveals day-of-week patterns.

        Keys are weekday names (Monday, Tuesday, etc.).
        """
        days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
        grouped: dict[str, list[float]] = defaultdict(list)
        for t in trades:
            ts = t.get("created_at") or t.get("timestamp", "")
            try:
                if isinstance(ts, str):
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                elif isinstance(ts, (int, float)):
                    dt = datetime.fromtimestamp(ts)
                else:
                    continue
                day_name = days[dt.weekday()] if dt.weekday() < 5 else "Weekend"
                grouped[day_name].append(t.get("pnl", 0))
            except (ValueError, TypeError, OSError):
                continue

        result = {}
        for day in days:
            pnls = grouped.get(day, [])
            if not pnls:
                result[day] = {
                    "total_pnl": 0,
                    "trade_count": 0,
                    "win_rate": 0,
                    "avg_pnl": 0,
                }
                continue
            wins = [p for p in pnls if p > 0]
            result[day] = {
                "total_pnl": round(sum(pnls), 2),
                "trade_count": len(pnls),
                "win_rate": round(len(wins) / len(pnls) * 100, 1),
                "avg_pnl": round(sum(pnls) / len(pnls), 2),
            }
        return result

    def by_month(self, trades: list[dict]) -> dict[str, dict]:
        """PnL by calendar month (YYYY-MM)."""
        grouped: dict[str, list[float]] = defaultdict(list)
        for t in trades:
            ts = t.get("created_at") or t.get("timestamp", "")
            try:
                if isinstance(ts, str):
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                elif isinstance(ts, (int, float)):
                    dt = datetime.fromtimestamp(ts)
                else:
                    continue
                key = dt.strftime("%Y-%m")
                grouped[key].append(t.get("pnl", 0))
            except (ValueError, TypeError, OSError):
                continue

        result = {}
        for key in sorted(grouped.keys()):
            pnls = grouped[key]
            wins = [p for p in pnls if p > 0]
            result[key] = {
                "total_pnl": round(sum(pnls), 2),
                "trade_count": len(pnls),
                "win_rate": round(len(wins) / len(pnls) * 100, 1) if pnls else 0,
                "avg_pnl": round(sum(pnls) / len(pnls), 2) if pnls else 0,
            }
        return result

    def full_attribution(self, trades: list[dict]) -> dict:
        """Run all attribution dimensions and return combined result."""
        return {
            "by_strategy": self.by_strategy(trades),
            "by_symbol": self.by_symbol(trades),
            "by_side": self.by_side(trades),
            "by_hour": self.by_hour(trades),
            "by_day_of_week": self.by_day_of_week(trades),
            "by_month": self.by_month(trades),
        }

    # ── Internal ─────────────────────────────────────────────

    def _group_and_summarise(self, trades: list[dict], key: str) -> dict[str, dict]:
        """Group trades by a key and compute summary stats."""
        grouped: dict[str, list[float]] = defaultdict(list)
        trade_counts: dict[str, int] = defaultdict(int)
        for t in trades:
            group = str(t.get(key, "unknown"))
            grouped[group].append(t.get("pnl", 0))
            trade_counts[group] += 1

        total_pnl = sum(sum(pnls) for pnls in grouped.values())

        result = {}
        for group, pnls in sorted(grouped.items()):
            wins = [p for p in pnls if p > 0]
            losses = [p for p in pnls if p < 0]
            group_pnl = sum(pnls)
            contribution = (group_pnl / total_pnl * 100) if total_pnl != 0 else 0

            result[group] = {
                "total_pnl": round(group_pnl, 2),
                "contribution_pct": round(contribution, 1),
                "trade_count": len(pnls),
                "win_rate": round(len(wins) / len(pnls) * 100, 1) if pnls else 0,
                "avg_pnl": round(group_pnl / len(pnls), 2) if pnls else 0,
                "total_wins": round(sum(wins), 2),
                "total_losses": round(sum(losses), 2),
            }
        return result
