"""
app/models/order.py
===================
Order model — every order is linked to an account (and thus a user).

SL/TP child order architecture:
    When an order is FILLED, the system can automatically create child
    orders for stop-loss and take-profit.  These are linked back to the
    parent via ``parent_order_id``.

    ParentOrder (FILLED)
        ├── ChildOrder (stop_loss, side=opposite, trigger_type='SL')
        └── ChildOrder (take_profit, side=opposite, trigger_type='TP')

    The ``trigger_type`` field marks an order as a child:
        - None / '' → normal order
        - 'SL'      → stop-loss child
        - 'TP'      → take-profit child
        - 'TRAIL'   → trailing stop (future)

    When one child fills, the other is automatically cancelled.
"""

import uuid
from datetime import datetime, timezone

from app.models.base import db


class Order(db.Model):
    """A trading order (manual or algo-generated)."""

    __tablename__ = "orders_v2"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    account_id = db.Column(
        db.String(36), db.ForeignKey("accounts_v2.id"), nullable=False, index=True
    )
    symbol = db.Column(db.String(32), nullable=False, index=True)
    side = db.Column(db.String(4), nullable=False)  # BUY | SELL
    qty = db.Column(db.Integer, nullable=False)
    price = db.Column(db.Float, nullable=True)
    order_type = db.Column(db.String(10), default="MARKET")  # MARKET | LIMIT
    status = db.Column(db.String(12), default="NEW", index=True)
    filled_qty = db.Column(db.Integer, default=0)
    avg_price = db.Column(db.Float, default=0.0)
    strategy = db.Column(db.String(64), nullable=True)
    algo_run_id = db.Column(db.String(36), db.ForeignKey("algo_runs.id"), nullable=True)

    # SL / Target (on the parent order — defines desired levels)
    stop_loss = db.Column(db.Float, default=0.0)
    take_profit = db.Column(db.Float, default=0.0)

    # ── Child order architecture ─────────────────────────────
    # Links a child (SL/TP) order back to its parent
    parent_order_id = db.Column(
        db.String(36), db.ForeignKey("orders_v2.id"), nullable=True, index=True
    )
    # What kind of child is this?  None=normal, SL=stop-loss, TP=take-profit
    trigger_type = db.Column(db.String(10), nullable=True)  # SL | TP | TRAIL
    # Trigger price for conditional orders (SL/TP fire when market crosses this)
    trigger_price = db.Column(db.Float, default=0.0)

    # ── Idempotency ──────────────────────────────────────────
    idempotency_key = db.Column(db.String(64), nullable=True, unique=True, index=True)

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
    account = db.relationship("Account", back_populates="orders")
    trades = db.relationship("Trade", back_populates="order", lazy="dynamic")
    # Self-referential: parent → children
    children = db.relationship(
        "Order",
        backref=db.backref("parent", remote_side=[id]),
        lazy="dynamic",
    )

    @property
    def is_child_order(self) -> bool:
        """True if this is a SL/TP/TRAIL child order."""
        return bool(self.trigger_type)

    @property
    def is_terminal(self) -> bool:
        """True if order is in a final state (FILLED/CANCELLED/REJECTED)."""
        return self.status in ("FILLED", "CANCELLED", "REJECTED")

    def to_dict(self) -> dict:
        return {
            "order_id": self.id,
            "account_id": self.account_id,
            "symbol": self.symbol,
            "side": self.side,
            "qty": self.qty,
            "price": self.price,
            "order_type": self.order_type,
            "status": self.status,
            "filled_qty": self.filled_qty,
            "avg_price": self.avg_price,
            "strategy": self.strategy,
            "algo_run_id": self.algo_run_id,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "parent_order_id": self.parent_order_id,
            "trigger_type": self.trigger_type,
            "trigger_price": self.trigger_price,
            "idempotency_key": self.idempotency_key,
            "created_at": (
                self.created_at.replace(tzinfo=timezone.utc).isoformat()
                if self.created_at and self.created_at.tzinfo is None
                else (self.created_at.isoformat() if self.created_at else None)
            ),
            "updated_at": (
                self.updated_at.replace(tzinfo=timezone.utc).isoformat()
                if self.updated_at and self.updated_at.tzinfo is None
                else (self.updated_at.isoformat() if self.updated_at else None)
            ),
        }

    def __repr__(self):
        tag = f" [{self.trigger_type}]" if self.trigger_type else ""
        return f"<Order {self.id[:8]} {self.side} {self.symbol} qty={self.qty} {self.status}{tag}>"
