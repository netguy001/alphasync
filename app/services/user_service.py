"""
app/services/user_service.py
=============================
User registration, authentication, and profile management.

All users must register or login — no guest access.
Uses werkzeug password hashing for security.
Supports 2FA via TOTP (pyotp) with QR code generation.
"""

import base64
import io
import logging
import uuid
from typing import Optional

from werkzeug.security import generate_password_hash, check_password_hash

import pyotp

from app.models.base import db
from app.models.user import User
from app.models.account import Account, DEFAULT_CAPITAL
from app.models.risk_profile import RiskProfile

logger = logging.getLogger(__name__)

_ISSUER_NAME = "AlphaSync Trading"


class UserService:
    """Handles user CRUD, authentication, TOTP 2FA, and account provisioning."""

    # ── Registration ─────────────────────────────────────────

    @staticmethod
    def register(username: str, password: str, email: str = None) -> dict:
        """Register a new user, generate TOTP secret, create default account.

        Returns dict with user info, account info, and ``otp_uri`` + ``qr_code``
        (base64 PNG) for the user to scan with an authenticator app.
        """
        username = username.strip().lower()
        if len(username) < 2:
            return {"error": "Username must be at least 2 characters"}
        if len(password) < 4:
            return {"error": "Password must be at least 4 characters"}

        existing = User.query.filter_by(username=username).first()
        if existing:
            return {"error": "Username already taken"}

        user_id = str(uuid.uuid4())
        pw_hash = generate_password_hash(password)
        otp_secret = pyotp.random_base32()

        user = User(
            id=user_id,
            username=username,
            password_hash=pw_hash,
            email=email,
            otp_secret=otp_secret,
            totp_verified=False,
        )
        db.session.add(user)

        # Create default SIM account with ₹10,00,000
        account = Account(
            user_id=user_id,
            label="default",
            mode="SIM",
            initial_capital=DEFAULT_CAPITAL,
            available_capital=DEFAULT_CAPITAL,
        )
        db.session.add(account)
        db.session.flush()

        # Create default risk profile
        risk_profile = RiskProfile(account_id=account.id)
        db.session.add(risk_profile)

        db.session.commit()

        # Generate TOTP provisioning URI + QR code
        otp_uri = pyotp.totp.TOTP(otp_secret).provisioning_uri(
            name=username, issuer_name=_ISSUER_NAME
        )
        qr_b64 = UserService._generate_qr_base64(otp_uri)

        logger.info(
            "User registered: %s (account=%s, 2FA pending)", username, account.id[:8]
        )
        return {
            "user": user.to_dict(),
            "account": account.to_dict(),
            "otp_uri": otp_uri,
            "qr_code": qr_b64,
            "requires_otp_setup": True,
        }

    # ── TOTP Verification ────────────────────────────────────

    @staticmethod
    def verify_totp_setup(user_id: str, otp_code: str) -> dict:
        """Verify the user's first TOTP code to confirm authenticator setup.

        Called once after registration.  Sets ``totp_verified = True``.
        """
        user = User.query.get(user_id)
        if not user:
            return {"error": "User not found"}
        if not user.otp_secret:
            return {"error": "No OTP secret — register first"}

        totp = pyotp.TOTP(user.otp_secret)
        if not totp.verify(otp_code, valid_window=1):
            return {"error": "Invalid OTP code"}

        user.totp_verified = True
        db.session.commit()
        logger.info("2FA verified for user %s", user.username)
        return {"status": "verified", "user": user.to_dict()}

    @staticmethod
    def verify_totp(user: "User", otp_code: str) -> bool:
        """Verify a TOTP code during login.  Returns True if valid."""
        if not user.otp_secret:
            return False
        totp = pyotp.TOTP(user.otp_secret)
        return totp.verify(otp_code, valid_window=1)

    # ── Authentication ───────────────────────────────────────

    @staticmethod
    def login(username: str, password: str, otp_code: str = None) -> dict:
        """Authenticate user.  Returns user + account info or error.

        If 2FA is enabled (``totp_verified``), ``otp_code`` is REQUIRED.
        """
        username = username.strip().lower()
        user = User.query.filter_by(username=username, is_active=True).first()
        if not user:
            return {"error": "Invalid credentials"}

        if not check_password_hash(user.password_hash, password):
            return {"error": "Invalid credentials"}

        # 2FA check
        if user.totp_verified:
            if not otp_code:
                return {"error": "OTP code required", "requires_otp": True}
            if not UserService.verify_totp(user, otp_code):
                return {"error": "Invalid OTP code", "requires_otp": True}

        # Get default account
        account = Account.query.filter_by(user_id=user.id, label="default").first()

        result = {"user": user.to_dict()}
        if account:
            result["account"] = account.to_dict()
        return result

    # ── Lookup ───────────────────────────────────────────────

    @staticmethod
    def get_user(user_id: str) -> Optional[User]:
        return User.query.get(user_id)

    @staticmethod
    def get_user_by_username(username: str) -> Optional[User]:
        return User.query.filter_by(username=username.strip().lower()).first()

    # ── QR Code generation ───────────────────────────────────

    @staticmethod
    def _generate_qr_base64(data: str) -> str:
        """Generate a QR code PNG as a base64-encoded string."""
        try:
            import qrcode

            qr = qrcode.QRCode(version=1, box_size=6, border=2)
            qr.add_data(data)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            buf.seek(0)
            return base64.b64encode(buf.read()).decode("ascii")
        except ImportError:
            logger.warning("qrcode package not installed -- returning raw URI")
            return ""
        except Exception as exc:
            logger.warning("QR generation failed: %s", exc)
            return ""
