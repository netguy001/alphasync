"""
app/models/position.py
======================
Position model — tracks open positions per account per symbol.

Single source of truth for position state. Updated on every fill.
"""

import uuid
from datetime import datetime, timezone

from app.models.base import db


class Position(db.Model):
    """Open position for an account/symbol pair."""

    __tablename__ = "positions_v2"
    __table_args__ = (
        db.UniqueConstraint("account_id", "symbol", name="uq_position_account_symbol"),
    )

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    account_id = db.Column(
        db.String(36), db.ForeignKey("accounts_v2.id"), nullable=False, index=True
    )
    symbol = db.Column(db.String(32), nullable=False, index=True)
    side = db.Column(db.String(4), nullable=False, default="FLAT")  # BUY | SELL | FLAT
    qty = db.Column(db.Integer, nullable=False, default=0)
    avg_price = db.Column(db.Float, nullable=False, default=0.0)

    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    account = db.relationship(
        "Account", backref=db.backref("positions", lazy="dynamic")
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "account_id": self.account_id,
            "symbol": self.symbol,
            "side": self.side,
            "qty": self.qty,
            "avg_price": self.avg_price,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    @property
    def is_open(self) -> bool:
        return self.qty > 0 and self.side != "FLAT"

    @property
    def notional_value(self) -> float:
        return self.qty * self.avg_price if self.qty > 0 else 0.0

    def __repr__(self):
        return f"<Position {self.symbol} {self.side} qty={self.qty} @ {self.avg_price:.2f}>"
