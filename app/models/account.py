"""
app/models/account.py
=====================
Trading account model — each user has one account per mode (SIM / LIVE).

Default starting capital: ₹10,00,000 (INR 10 lakh).
"""

import uuid
from datetime import datetime, timezone

from app.models.base import db

DEFAULT_CAPITAL = 1_000_000.0  # ₹10,00,000


class Account(db.Model):
    """Trading account linked to a user."""

    __tablename__ = "accounts_v2"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(
        db.String(36), db.ForeignKey("users_v2.id"), nullable=False, index=True
    )
    label = db.Column(db.String(32), default="default")  # e.g. "default", "paper"
    mode = db.Column(db.String(10), default="SIM", nullable=False)  # SIM | LIVE_DATA

    # Capital
    initial_capital = db.Column(db.Float, nullable=False, default=DEFAULT_CAPITAL)
    available_capital = db.Column(db.Float, nullable=False, default=DEFAULT_CAPITAL)
    realised_pnl = db.Column(db.Float, nullable=False, default=0.0)

    # Risk limits (per-account overrides)
    max_exposure_pct = db.Column(db.Float, default=80.0)
    daily_loss_limit = db.Column(db.Float, default=50_000.0)
    max_drawdown_pct = db.Column(db.Float, default=10.0)

    # State
    daily_loss_halted = db.Column(db.Boolean, default=False)
    engine_state = db.Column(db.String(16), default="IDLE")

    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False
    )
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    user = db.relationship("User", back_populates="accounts")
    orders = db.relationship("Order", back_populates="account", lazy="dynamic")
    trades = db.relationship("Trade", back_populates="account", lazy="dynamic")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "label": self.label,
            "mode": self.mode,
            "initial_capital": self.initial_capital,
            "available_capital": self.available_capital,
            "realised_pnl": self.realised_pnl,
            "max_exposure_pct": self.max_exposure_pct,
            "daily_loss_limit": self.daily_loss_limit,
            "max_drawdown_pct": self.max_drawdown_pct,
            "daily_loss_halted": self.daily_loss_halted,
            "engine_state": self.engine_state,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    def reset_capital(self, new_capital: float = None):
        """Reset account to initial or specified capital."""
        cap = new_capital if new_capital is not None else self.initial_capital
        self.initial_capital = cap
        self.available_capital = cap
        self.realised_pnl = 0.0
        self.daily_loss_halted = False
        self.updated_at = datetime.now(timezone.utc)

    def __repr__(self):
        return f"<Account {self.id[:8]} user={self.user_id[:8]} cap={self.available_capital:.0f}>"
