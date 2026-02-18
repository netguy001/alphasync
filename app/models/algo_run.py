"""
app/models/algo_run.py
======================
Algo run model — tracks each algo engine session per user.
"""

import uuid
from datetime import datetime, timezone

from app.models.base import db


class AlgoRun(db.Model):
    """A single algo engine run for a user."""

    __tablename__ = "algo_runs"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(
        db.String(36), db.ForeignKey("users_v2.id"), nullable=False, index=True
    )
    account_id = db.Column(
        db.String(36), db.ForeignKey("accounts_v2.id"), nullable=False, index=True
    )
    strategy = db.Column(db.String(64), nullable=False)
    symbols = db.Column(db.Text, nullable=True)  # JSON list of symbols
    status = db.Column(
        db.String(16), default="IDLE"
    )  # IDLE | RUNNING | STOPPED | ERROR

    # Algo config (JSON)
    config = db.Column(db.Text, nullable=True)  # JSON strategy params

    # Performance summary (updated on stop)
    total_signals = db.Column(db.Integer, default=0)
    total_trades = db.Column(db.Integer, default=0)
    total_pnl = db.Column(db.Float, default=0.0)
    win_rate = db.Column(db.Float, default=0.0)

    started_at = db.Column(db.DateTime, nullable=True)
    stopped_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False
    )

    # Relationships
    user = db.relationship("User", back_populates="algo_runs")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "account_id": self.account_id,
            "strategy": self.strategy,
            "symbols": self.symbols,
            "status": self.status,
            "config": self.config,
            "total_signals": self.total_signals,
            "total_trades": self.total_trades,
            "total_pnl": self.total_pnl,
            "win_rate": self.win_rate,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "stopped_at": self.stopped_at.isoformat() if self.stopped_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }

    def __repr__(self):
        return f"<AlgoRun {self.id[:8]} {self.strategy} {self.status}>"
