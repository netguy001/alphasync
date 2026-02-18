"""
app/models/trade.py
===================
Trade (fill) model — every executed trade is linked to an order and account.
"""

import uuid
from datetime import datetime, timezone

from app.models.base import db


class Trade(db.Model):
    """A filled trade (execution record)."""

    __tablename__ = "trades_v2"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    trade_id = db.Column(
        db.String(36), unique=True, default=lambda: str(uuid.uuid4()), index=True
    )
    order_id = db.Column(
        db.String(36), db.ForeignKey("orders_v2.id"), nullable=True, index=True
    )
    account_id = db.Column(
        db.String(36), db.ForeignKey("accounts_v2.id"), nullable=False, index=True
    )
    symbol = db.Column(db.String(32), nullable=False)
    side = db.Column(db.String(4), nullable=False)  # BUY | SELL
    qty = db.Column(db.Integer, nullable=False)
    price = db.Column(db.Float, nullable=False)
    pnl = db.Column(db.Float, default=0.0)  # Realised PnL from this trade
    strategy = db.Column(db.String(64), nullable=True)
    algo_run_id = db.Column(db.String(36), db.ForeignKey("algo_runs.id"), nullable=True)
    timestamp = db.Column(
        db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False
    )

    # Relationships
    order = db.relationship("Order", back_populates="trades")
    account = db.relationship("Account", back_populates="trades")

    def to_dict(self) -> dict:
        return {
            "trade_id": self.trade_id,
            "order_id": self.order_id,
            "account_id": self.account_id,
            "symbol": self.symbol,
            "side": self.side,
            "qty": self.qty,
            "price": self.price,
            "pnl": self.pnl,
            "strategy": self.strategy,
            "algo_run_id": self.algo_run_id,
            "timestamp": (
                self.timestamp.replace(tzinfo=timezone.utc).isoformat()
                if self.timestamp and self.timestamp.tzinfo is None
                else (self.timestamp.isoformat() if self.timestamp else None)
            ),
        }

    def __repr__(self):
        return (
            f"<Trade {self.trade_id[:8]} {self.side} {self.symbol} pnl={self.pnl:.2f}>"
        )
