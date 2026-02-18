"""
app/models/base.py
==================
SQLAlchemy engine, session factory, and declarative base.

Uses SQLite with WAL mode for concurrent access.
"""

import logging
from pathlib import Path
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event

logger = logging.getLogger(__name__)

db = SQLAlchemy()


def _set_sqlite_pragmas(dbapi_conn, connection_record):
    """Apply performance PRAGMAs on every new SQLite connection."""
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA cache_size=-8000")
    cursor.execute("PRAGMA mmap_size=67108864")
    cursor.execute("PRAGMA temp_store=MEMORY")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def init_db(app):
    """Initialise SQLAlchemy with the Flask app and create all tables."""
    from app.config import DB_PATH

    db_path = Path(DB_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    app.config.setdefault("SQLALCHEMY_DATABASE_URI", f"sqlite:///{db_path}")
    app.config.setdefault("SQLALCHEMY_TRACK_MODIFICATIONS", False)
    app.config.setdefault(
        "SQLALCHEMY_ENGINE_OPTIONS",
        {
            "pool_pre_ping": True,
            "connect_args": {"check_same_thread": False},
        },
    )

    db.init_app(app)

    # Apply SQLite PRAGMAs
    with app.app_context():
        event.listen(db.engine, "connect", _set_sqlite_pragmas)
        db.create_all()

        # ── Lightweight schema migration ──────────────────────────
        # SQLAlchemy's create_all() does NOT add columns to existing
        # tables.  We check for missing columns and ALTER TABLE to
        # add them so the app works with older databases.
        _migrate_missing_columns(app)

        logger.info("SQLAlchemy models initialised at %s", db_path)


def get_session():
    """Return the current scoped session."""
    return db.session


def _migrate_missing_columns(app):
    """Add any columns that exist in the ORM models but not in the DB.

    This covers upgrades where new columns (e.g. otp_secret, totp_verified,
    updated_at) were added to the User model after the table was first created.
    SQLite only supports ``ALTER TABLE … ADD COLUMN`` — this is safe and
    idempotent (we check PRAGMA table_info first).
    """
    _MIGRATIONS = [
        # (table, column, SQL type, default expression or None)
        ("users_v2", "otp_secret", "VARCHAR(64)", None),
        ("users_v2", "totp_verified", "BOOLEAN", "0"),
        ("users_v2", "updated_at", "DATETIME", None),
        # Child order architecture (Order model)
        ("orders_v2", "parent_order_id", "VARCHAR(36)", None),
        ("orders_v2", "trigger_type", "VARCHAR(10)", None),
        ("orders_v2", "trigger_price", "FLOAT", "0.0"),
        ("orders_v2", "idempotency_key", "VARCHAR(64)", None),
    ]

    with db.engine.connect() as conn:
        for table, col, col_type, default in _MIGRATIONS:
            # Check if column already exists
            result = conn.execute(db.text(f"PRAGMA table_info({table})"))
            existing = {row[1] for row in result.fetchall()}
            if col in existing:
                continue
            # Check the table actually exists before altering
            tbl_check = conn.execute(
                db.text(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name=:t"
                ),
                {"t": table},
            )
            if not tbl_check.fetchone():
                continue
            # Add the missing column
            default_clause = f" DEFAULT {default}" if default is not None else ""
            sql = f"ALTER TABLE {table} ADD COLUMN {col} {col_type}{default_clause}"
            try:
                conn.execute(db.text(sql))
                conn.commit()  # commit after each ALTER so next PRAGMA sees it
                logger.info("Migration: added column %s.%s (%s)", table, col, col_type)
            except Exception as exc:
                logger.warning("Migration skipped %s.%s: %s", table, col, exc)
                conn.rollback()
