"""
app/services/reporting_service.py
==================================
Performance reporting and CSV export for per-user analytics.

Metrics:
    - Total return
    - Win rate
    - Average R:R (reward-to-risk ratio)
    - Max drawdown
    - Profit factor
    - CSV export of trades
"""

import csv
import io
import logging
from datetime import datetime, timezone
from typing import Optional

from app.models.base import db
from app.models.account import Account
from app.models.trade import Trade
from app.models.order import Order

logger = logging.getLogger(__name__)


class ReportingService:
    """Per-user performance reporting and export."""

    @staticmethod
    def get_performance(account_id: str) -> dict:
        """Compute all performance metrics for an account.

        Returns comprehensive metrics dict.
        """
        account = Account.query.get(account_id)
        if not account:
            return {"error": "Account not found"}

        trades = (
            Trade.query.filter_by(account_id=account_id)
            .order_by(Trade.timestamp.asc())
            .all()
        )

        if not trades:
            return {
                "total_trades": 0,
                "total_return": 0,
                "total_return_pct": 0,
                "win_rate": 0,
                "avg_rr": 0,
                "max_drawdown": 0,
                "max_drawdown_pct": 0,
                "profit_factor": 0,
                "avg_win": 0,
                "avg_loss": 0,
                "largest_win": 0,
                "largest_loss": 0,
                "sharpe_ratio": 0,
                "initial_capital": account.initial_capital,
            }

        # ── Basic stats ──
        pnl_list = [t.pnl for t in trades]
        total_pnl = sum(pnl_list)
        winners = [p for p in pnl_list if p > 0]
        losers = [p for p in pnl_list if p < 0]

        total_trades = len(trades)
        win_count = len(winners)
        loss_count = len(losers)

        win_rate = (win_count / total_trades * 100) if total_trades > 0 else 0

        avg_win = (sum(winners) / win_count) if win_count > 0 else 0
        avg_loss = (sum(losers) / loss_count) if loss_count > 0 else 0

        # ── R:R ratio ──
        avg_rr = (abs(avg_win / avg_loss)) if avg_loss != 0 else 0

        # ── Profit Factor ──
        gross_profit = sum(winners) if winners else 0
        gross_loss = abs(sum(losers)) if losers else 0
        profit_factor = (
            (gross_profit / gross_loss)
            if gross_loss > 0
            else float("inf") if gross_profit > 0 else 0
        )

        # ── Max Drawdown ──
        max_dd, max_dd_pct = ReportingService._compute_max_drawdown(
            pnl_list, account.initial_capital
        )

        # ── Total Return ──
        total_return = total_pnl
        total_return_pct = (
            (total_pnl / account.initial_capital * 100)
            if account.initial_capital > 0
            else 0
        )

        # ── Sharpe (simplified - daily returns approximation) ──
        sharpe = ReportingService._compute_sharpe(pnl_list, account.initial_capital)

        return {
            "total_trades": total_trades,
            "winning_trades": win_count,
            "losing_trades": loss_count,
            "total_return": round(total_return, 2),
            "total_return_pct": round(total_return_pct, 2),
            "win_rate": round(win_rate, 2),
            "avg_rr": round(avg_rr, 2),
            "avg_win": round(avg_win, 2),
            "avg_loss": round(avg_loss, 2),
            "largest_win": round(max(winners) if winners else 0, 2),
            "largest_loss": round(min(losers) if losers else 0, 2),
            "gross_profit": round(gross_profit, 2),
            "gross_loss": round(-gross_loss, 2),
            "profit_factor": (
                round(profit_factor, 2) if profit_factor != float("inf") else "∞"
            ),
            "max_drawdown": round(max_dd, 2),
            "max_drawdown_pct": round(max_dd_pct, 2),
            "sharpe_ratio": round(sharpe, 2),
            "initial_capital": account.initial_capital,
            "current_capital": round(account.available_capital, 2),
        }

    @staticmethod
    def export_trades_csv(account_id: str) -> str:
        """Export all trades as CSV string."""
        trades = (
            Trade.query.filter_by(account_id=account_id)
            .order_by(Trade.timestamp.asc())
            .all()
        )

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "Trade ID",
                "Timestamp",
                "Symbol",
                "Side",
                "Qty",
                "Price",
                "PnL",
                "Strategy",
                "Order ID",
            ]
        )

        for t in trades:
            writer.writerow(
                [
                    t.trade_id,
                    t.timestamp.isoformat() if t.timestamp else "",
                    t.symbol,
                    t.side,
                    t.qty,
                    t.price,
                    t.pnl,
                    t.strategy or "",
                    t.order_id or "",
                ]
            )

        return output.getvalue()

    @staticmethod
    def export_orders_csv(account_id: str) -> str:
        """Export all orders as CSV string."""
        orders = (
            Order.query.filter_by(account_id=account_id)
            .order_by(Order.created_at.asc())
            .all()
        )

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "Order ID",
                "Created At",
                "Symbol",
                "Side",
                "Type",
                "Qty",
                "Price",
                "Filled Qty",
                "Avg Price",
                "Status",
                "Strategy",
                "Stop Loss",
                "Take Profit",
            ]
        )

        for o in orders:
            writer.writerow(
                [
                    o.id,
                    o.created_at.isoformat() if o.created_at else "",
                    o.symbol,
                    o.side,
                    o.order_type,
                    o.qty,
                    o.price,
                    o.filled_qty,
                    o.avg_price,
                    o.status,
                    o.strategy or "",
                    o.stop_loss,
                    o.take_profit,
                ]
            )

        return output.getvalue()

    @staticmethod
    def get_equity_curve(account_id: str) -> list[dict]:
        """Build equity curve from trade history."""
        trades = (
            Trade.query.filter_by(account_id=account_id)
            .order_by(Trade.timestamp.asc())
            .all()
        )

        account = Account.query.get(account_id)
        initial = account.initial_capital if account else 1_000_000

        curve = [{"timestamp": None, "equity": initial, "pnl": 0}]
        running_pnl = 0

        for t in trades:
            running_pnl += t.pnl
            curve.append(
                {
                    "timestamp": t.timestamp.isoformat() if t.timestamp else None,
                    "equity": round(initial + running_pnl, 2),
                    "pnl": round(running_pnl, 2),
                    "trade_pnl": round(t.pnl, 2),
                }
            )

        return curve

    # ── Internal helpers ─────────────────────────────────────

    @staticmethod
    def _compute_max_drawdown(
        pnl_list: list[float], initial_capital: float
    ) -> tuple[float, float]:
        """Compute max drawdown from PnL series."""
        if not pnl_list:
            return 0, 0

        equity = initial_capital
        peak = equity
        max_dd = 0

        for pnl in pnl_list:
            equity += pnl
            if equity > peak:
                peak = equity
            dd = peak - equity
            if dd > max_dd:
                max_dd = dd

        max_dd_pct = (max_dd / peak * 100) if peak > 0 else 0
        return max_dd, max_dd_pct

    @staticmethod
    def _compute_sharpe(
        pnl_list: list[float], initial_capital: float, risk_free: float = 0.06
    ) -> float:
        """Simplified Sharpe ratio from trade PnL."""
        if len(pnl_list) < 2:
            return 0

        import math

        returns = [p / initial_capital for p in pnl_list]
        avg_ret = sum(returns) / len(returns)
        std_ret = math.sqrt(
            sum((r - avg_ret) ** 2 for r in returns) / (len(returns) - 1)
        )
        if std_ret == 0:
            return 0

        # Annualise (assume ~252 trading days)
        daily_rf = risk_free / 252
        sharpe = (avg_ret - daily_rf) / std_ret * math.sqrt(252)
        return sharpe
