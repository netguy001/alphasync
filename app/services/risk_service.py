"""
app/services/risk_service.py
=============================
Per-user risk enforcement — exposure, drawdown, daily loss limits.

Runs checks on every trade and periodically on tick updates.
Blocks trades and halts engine when limits are breached.
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from app.models.base import db
from app.models.account import Account
from app.models.trade import Trade
from app.models.risk_profile import RiskProfile
from app.models.order import Order

logger = logging.getLogger(__name__)


class RiskService:
    """Per-user risk monitoring and enforcement."""

    @staticmethod
    def check_pre_trade(
        account_id: str,
        symbol: str,
        side: str,
        qty: int,
        price: float,
    ) -> Optional[str]:
        """Pre-trade risk validation for an account.

        Returns error string if risk limit is breached, None if OK.
        """
        account = Account.query.get(account_id)
        if not account:
            return "Account not found"

        profile = RiskProfile.query.filter_by(account_id=account_id).first()
        if not profile:
            return None  # No risk profile = no limits

        # ── Halt check ──
        if profile.is_halted:
            return f"Trading halted: {profile.halt_reason or 'risk breach'}"
        if account.daily_loss_halted:
            return "Trading halted: daily loss limit breached"

        order_value = qty * price

        # ── Max qty per order ──
        if qty > profile.max_qty_per_order:
            return f"Qty {qty} exceeds limit {profile.max_qty_per_order}"

        # ── Capital check (BUY only) ──
        if side.upper() == "BUY" and order_value > account.available_capital:
            return (
                f"Insufficient capital: need ₹{order_value:,.0f}, "
                f"have ₹{account.available_capital:,.0f}"
            )

        # ── Exposure limit ──
        if account.initial_capital > 0:
            used = account.initial_capital - account.available_capital
            new_exposure = ((used + order_value) / account.initial_capital) * 100
            if new_exposure > profile.max_exposure_pct:
                return (
                    f"Exposure {new_exposure:.1f}% exceeds limit "
                    f"{profile.max_exposure_pct:.0f}%"
                )

        # ── Max open positions ──
        open_count = (
            Order.query.filter(
                Order.account_id == account_id,
                Order.status.in_(["NEW", "ACK", "PARTIAL", "FILLED"]),
            )
            .with_entities(Order.symbol)
            .distinct()
            .count()
        )
        if open_count >= profile.max_open_positions:
            return f"Max open positions ({profile.max_open_positions}) reached"

        return None

    @staticmethod
    def check_daily_loss(account_id: str) -> dict:
        """Check if daily loss limit is breached for an account.

        Returns {breached: bool, daily_pnl: float, limit: float}.
        """
        account = Account.query.get(account_id)
        profile = RiskProfile.query.filter_by(account_id=account_id).first()
        if not account or not profile:
            return {"breached": False, "daily_pnl": 0, "limit": 0}

        # Sum today's trade PnL
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        today_trades = Trade.query.filter(
            Trade.account_id == account_id,
            Trade.timestamp >= today,
        ).all()
        daily_pnl = sum(t.pnl for t in today_trades)

        breached = daily_pnl < -abs(profile.daily_loss_limit)

        if breached and not account.daily_loss_halted:
            account.daily_loss_halted = True
            profile.is_halted = True
            profile.halt_reason = f"Daily loss ₹{abs(daily_pnl):,.0f} >= limit ₹{profile.daily_loss_limit:,.0f}"
            db.session.commit()
            logger.warning(
                "DAILY LOSS HALT: account=%s pnl=%.0f limit=%.0f",
                account_id[:8],
                daily_pnl,
                profile.daily_loss_limit,
            )

        return {
            "breached": breached,
            "daily_pnl": round(daily_pnl, 2),
            "limit": profile.daily_loss_limit,
        }

    @staticmethod
    def check_drawdown(account_id: str) -> dict:
        """Check current drawdown against max allowed.

        Returns {breached: bool, drawdown_pct: float, max_pct: float, peak: float}.
        """
        account = Account.query.get(account_id)
        profile = RiskProfile.query.filter_by(account_id=account_id).first()
        if not account or not profile:
            return {"breached": False, "drawdown_pct": 0, "max_pct": 0, "peak": 0}

        peak = account.initial_capital
        current_equity = account.available_capital + account.realised_pnl
        if current_equity > peak:
            peak = current_equity

        drawdown_pct = 0.0
        if peak > 0:
            drawdown_pct = ((peak - current_equity) / peak) * 100

        breached = drawdown_pct >= profile.max_drawdown_pct

        if breached and not profile.is_halted:
            profile.is_halted = True
            profile.halt_reason = (
                f"Drawdown {drawdown_pct:.1f}% >= limit {profile.max_drawdown_pct}%"
            )
            db.session.commit()
            logger.warning(
                "DRAWDOWN HALT: account=%s dd=%.1f%% limit=%.1f%%",
                account_id[:8],
                drawdown_pct,
                profile.max_drawdown_pct,
            )

        return {
            "breached": breached,
            "drawdown_pct": round(drawdown_pct, 2),
            "max_pct": profile.max_drawdown_pct,
            "peak": round(peak, 2),
        }

    @staticmethod
    def get_exposure(account_id: str) -> dict:
        """Get current exposure metrics for an account."""
        account = Account.query.get(account_id)
        if not account:
            return {"error": "Account not found"}

        used = max(0, account.initial_capital - account.available_capital)
        exposure_pct = (
            (used / account.initial_capital * 100) if account.initial_capital > 0 else 0
        )

        open_orders = Order.query.filter(
            Order.account_id == account_id,
            Order.status.in_(["FILLED", "PARTIAL"]),
        ).all()

        position_value = sum(o.qty * (o.avg_price or o.price) for o in open_orders)

        return {
            "used_margin": round(used, 2),
            "available_capital": round(account.available_capital, 2),
            "exposure_pct": round(exposure_pct, 2),
            "position_value": round(position_value, 2),
            "open_position_count": len(open_orders),
        }

    @staticmethod
    def get_risk_dashboard(account_id: str) -> dict:
        """Full risk dashboard for an account."""
        exposure = RiskService.get_exposure(account_id)
        daily = RiskService.check_daily_loss(account_id)
        drawdown = RiskService.check_drawdown(account_id)
        profile = RiskProfile.query.filter_by(account_id=account_id).first()

        return {
            "exposure": exposure,
            "daily_loss": daily,
            "drawdown": drawdown,
            "risk_limits": profile.to_dict() if profile else {},
            "is_halted": (profile.is_halted if profile else False),
        }

    @staticmethod
    def reset_halt(account_id: str) -> dict:
        """Reset risk halt for an account — allows trading to resume."""
        account = Account.query.get(account_id)
        profile = RiskProfile.query.filter_by(account_id=account_id).first()

        if account:
            account.daily_loss_halted = False
        if profile:
            profile.is_halted = False
            profile.halt_reason = None

        db.session.commit()
        logger.info("Risk halt reset for account %s", account_id[:8])
        return {"status": "halt_reset"}
