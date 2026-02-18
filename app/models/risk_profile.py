"""
app/models/risk_profile.py
==========================
Per-user risk profile stored in DB — enforced by risk service.
"""

import uuid
from datetime import datetime, timezone

from app.models.base import db


class RiskProfile(db.Model):
    """Risk limits for a user account."""

    __tablename__ = "risk_profiles"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    account_id = db.Column(
        db.String(36), db.ForeignKey("accounts_v2.id"), nullable=False, unique=True
    )

    # Exposure limits
    max_exposure_pct = db.Column(db.Float, default=80.0)
    max_position_size = db.Column(db.Integer, default=500)
    max_open_positions = db.Column(db.Integer, default=10)
    max_qty_per_order = db.Column(db.Integer, default=10000)

    # Loss limits
    daily_loss_limit = db.Column(db.Float, default=50_000.0)
    max_drawdown_pct = db.Column(db.Float, default=10.0)
    max_daily_loss_pct = db.Column(db.Float, default=5.0)

    # Signal controls
    signal_cooldown_sec = db.Column(db.Float, default=30.0)
    strategy_cooldown_candles = db.Column(db.Integer, default=5)

    # State
    is_halted = db.Column(db.Boolean, default=False)
    halt_reason = db.Column(db.String(128), nullable=True)

    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "account_id": self.account_id,
            "max_exposure_pct": self.max_exposure_pct,
            "max_position_size": self.max_position_size,
            "max_open_positions": self.max_open_positions,
            "max_qty_per_order": self.max_qty_per_order,
            "daily_loss_limit": self.daily_loss_limit,
            "max_drawdown_pct": self.max_drawdown_pct,
            "max_daily_loss_pct": self.max_daily_loss_pct,
            "signal_cooldown_sec": self.signal_cooldown_sec,
            "strategy_cooldown_candles": self.strategy_cooldown_candles,
            "is_halted": self.is_halted,
            "halt_reason": self.halt_reason,
        }

    def __repr__(self):
        return f"<RiskProfile account={self.account_id[:8]} halted={self.is_halted}>"
