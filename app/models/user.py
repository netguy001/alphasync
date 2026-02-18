"""
app/models/user.py
==================
User model for multi-user trading simulator.

Supports 2FA via TOTP (pyotp).  The ``otp_secret`` column stores the
per-user TOTP secret (base32).  ``totp_verified`` is set True after the
user confirms their authenticator setup.
"""

import uuid
from datetime import datetime, timezone

from app.models.base import db


class User(db.Model):
    """Platform user. Each user has one or more trading accounts."""

    __tablename__ = "users_v2"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    email = db.Column(db.String(128), nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    # 2FA TOTP
    otp_secret = db.Column(db.String(64), nullable=True)
    totp_verified = db.Column(db.Boolean, default=False, nullable=False)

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
    accounts = db.relationship("Account", back_populates="user", lazy="dynamic")
    algo_runs = db.relationship("AlgoRun", back_populates="user", lazy="dynamic")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "email": self.email,
            "is_active": self.is_active,
            "totp_enabled": self.totp_verified,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }

    def __repr__(self):
        return f"<User {self.username}>"
