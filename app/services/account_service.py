"""
app/services/account_service.py
================================
Account management — capital tracking, reset, modify.
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from app.models.base import db
from app.models.account import Account, DEFAULT_CAPITAL
from app.models.risk_profile import RiskProfile

logger = logging.getLogger(__name__)


class AccountService:
    """Account capital and state management for a user."""

    @staticmethod
    def get_account(account_id: str) -> Optional[Account]:
        return Account.query.get(account_id)

    @staticmethod
    def get_user_account(user_id: str, label: str = "default") -> Optional[Account]:
        """Get the default account for a user."""
        return Account.query.filter_by(user_id=user_id, label=label).first()

    @staticmethod
    def get_or_create_account(
        user_id: str, label: str = "default", initial_capital: float = None
    ) -> Account:
        """Get existing account or create a new one."""
        account = Account.query.filter_by(user_id=user_id, label=label).first()
        if account:
            return account

        cap = initial_capital or DEFAULT_CAPITAL
        account = Account(
            user_id=user_id,
            label=label,
            initial_capital=cap,
            available_capital=cap,
        )
        db.session.add(account)

        # Create risk profile
        risk_profile = RiskProfile(account_id=account.id)
        db.session.add(risk_profile)

        db.session.commit()
        logger.info(
            "Created account %s for user %s (capital=%.0f)",
            account.id[:8],
            user_id[:8],
            cap,
        )
        return account

    # ── Capital management ───────────────────────────────────

    @staticmethod
    def reset_capital(account_id: str, new_capital: float = None) -> dict:
        """Reset account to initial (or specified) capital.

        Clears positions but preserves order/trade history.
        """
        account = Account.query.get(account_id)
        if not account:
            return {"error": "Account not found"}

        cap = new_capital if new_capital is not None else account.initial_capital
        account.reset_capital(cap)
        db.session.commit()

        logger.info("Account %s capital reset to %.0f", account_id[:8], cap)
        return {"status": "reset", "account": account.to_dict()}

    @staticmethod
    def modify_capital(account_id: str, new_capital: float) -> dict:
        """Change the initial and available capital (for custom demo setups)."""
        if new_capital < 10_000:
            return {"error": "Minimum capital is ₹10,000"}
        if new_capital > 100_000_000:
            return {"error": "Maximum capital is ₹10,00,00,000"}

        account = Account.query.get(account_id)
        if not account:
            return {"error": "Account not found"}

        account.initial_capital = new_capital
        account.available_capital = new_capital
        account.realised_pnl = 0.0
        account.daily_loss_halted = False
        db.session.commit()

        logger.info("Account %s capital modified to %.0f", account_id[:8], new_capital)
        return {"status": "modified", "account": account.to_dict()}

    @staticmethod
    def update_capital(
        account_id: str,
        available_capital: float,
        realised_pnl: float,
    ) -> None:
        """Update account capital after a trade fill."""
        account = Account.query.get(account_id)
        if account:
            account.available_capital = available_capital
            account.realised_pnl = realised_pnl
            account.updated_at = datetime.now(timezone.utc)
            db.session.commit()

    @staticmethod
    def set_daily_loss_halted(account_id: str, halted: bool) -> None:
        account = Account.query.get(account_id)
        if account:
            account.daily_loss_halted = halted
            db.session.commit()

    # ── Risk profile ─────────────────────────────────────────

    @staticmethod
    def get_risk_profile(account_id: str) -> Optional[RiskProfile]:
        return RiskProfile.query.filter_by(account_id=account_id).first()

    @staticmethod
    def update_risk_profile(account_id: str, updates: dict) -> dict:
        """Update risk limits for an account."""
        profile = RiskProfile.query.filter_by(account_id=account_id).first()
        if not profile:
            return {"error": "Risk profile not found"}

        allowed_fields = {
            "max_exposure_pct",
            "max_position_size",
            "max_open_positions",
            "max_qty_per_order",
            "daily_loss_limit",
            "max_drawdown_pct",
            "max_daily_loss_pct",
            "signal_cooldown_sec",
        }
        for key, val in updates.items():
            if key in allowed_fields and hasattr(profile, key):
                setattr(profile, key, val)

        db.session.commit()
        return {"status": "updated", "risk_profile": profile.to_dict()}

    # ── Account info ─────────────────────────────────────────

    @staticmethod
    def get_account_summary(account_id: str, current_prices: dict = None) -> dict:
        """Full account summary with PnL and risk info."""
        account = Account.query.get(account_id)
        if not account:
            return {"error": "Account not found"}

        from app.models.trade import Trade

        trades = Trade.query.filter_by(account_id=account_id).all()
        total_realised = sum(t.pnl for t in trades)

        summary = account.to_dict()
        summary["total_trades"] = len(trades)
        summary["computed_realised_pnl"] = round(total_realised, 2)
        return summary
