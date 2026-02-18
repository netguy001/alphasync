"""
app/services/trading_service.py
================================
Unified trading service — single source of truth for order placement,
position tracking, PnL, and SL/TP automation.

All orders flow through SimulatedBroker for realistic execution.
All state is persisted in the v2 SQLAlchemy tables.

PnL is computed exclusively from the trades_v2 table — no secondary paths.
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from app.models.base import db
from app.models.account import Account
from app.models.order import Order
from app.models.trade import Trade
from app.models.position import Position
from app.models.risk_profile import RiskProfile

logger = logging.getLogger(__name__)


class TradingService:
    """Unified trading service for all users.

    Handles:
        - Order placement (manual + algo)
        - Position tracking (via positions_v2 table)
        - Capital management (via accounts_v2 table)
        - PnL computation (single path from trades_v2)
        - SL/TP enforcement (auto-close)
        - LIMIT order management (pending book checked every tick)
    """

    # Broker reference — injected from main.py
    _broker_submit_fn = None
    _socketio = None
    _current_prices = None

    # Pending LIMIT orders — checked against market prices each tick
    # Each entry: {"order_id": str, "symbol": str, "side": str,
    #              "qty": int, "price": float, "account_id": str}
    _pending_limits: list[dict] = []

    @classmethod
    def init(cls, broker_submit_fn=None, socketio=None, current_prices=None):
        """Inject dependencies once at startup."""
        cls._broker_submit_fn = broker_submit_fn
        cls._socketio = socketio
        cls._current_prices = current_prices or {}
        cls._pending_limits = []

    # ══════════════════════════════════════════════════════════
    #  ORDER PLACEMENT
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def place_order(
        account_id: str,
        symbol: str,
        side: str,
        qty: int,
        price: float,
        order_type: str = "MARKET",
        stop_loss: float = 0.0,
        take_profit: float = 0.0,
        strategy: str = "manual",
        algo_run_id: str = None,
        parent_order_id: str = None,
        trigger_type: str = None,
        trigger_price: float = 0.0,
        idempotency_key: str = None,
    ) -> dict:
        """Place a trading order and submit to SimulatedBroker.

        Returns dict with 'order' key on success, 'error' on failure.

        When ``trigger_type`` is set (SL/TP/TRAIL), the order is a child
        order linked to ``parent_order_id``.  Child orders are held
        until their trigger price is hit, then submitted to the broker.
        """
        # ── Idempotency ──
        if idempotency_key:
            existing = Order.query.filter_by(idempotency_key=idempotency_key).first()
            if existing:
                return {"order": existing.to_dict(), "idempotent": True}

        account = Account.query.get(account_id)
        if not account:
            return {"error": "Account not found"}

        # ── Risk checks (skip for child orders — already validated on parent) ──
        if not trigger_type:
            risk_check = TradingService._check_risk_limits(
                account, symbol, side, qty, price
            )
            if risk_check:
                return {"error": risk_check}

        # ── Compute SL/TP if not provided (only for non-child orders) ──
        if not trigger_type:
            if stop_loss <= 0:
                from app.config import DEFAULT_STOP_LOSS_PCT

                if side.upper() == "BUY":
                    stop_loss = round(price * (1 - DEFAULT_STOP_LOSS_PCT / 100), 2)
                else:
                    stop_loss = round(price * (1 + DEFAULT_STOP_LOSS_PCT / 100), 2)

            if take_profit <= 0:
                from app.config import DEFAULT_TAKE_PROFIT_PCT

                if side.upper() == "BUY":
                    take_profit = round(price * (1 + DEFAULT_TAKE_PROFIT_PCT / 100), 2)
                else:
                    take_profit = round(price * (1 - DEFAULT_TAKE_PROFIT_PCT / 100), 2)

        # ── Create order in DB ──
        order = Order(
            account_id=account_id,
            symbol=symbol,
            side=side.upper(),
            qty=qty,
            price=price,
            order_type=order_type,
            strategy=strategy,
            algo_run_id=algo_run_id,
            stop_loss=stop_loss,
            take_profit=take_profit,
            parent_order_id=parent_order_id,
            trigger_type=trigger_type,
            trigger_price=trigger_price,
            idempotency_key=idempotency_key,
        )
        db.session.add(order)
        db.session.commit()

        logger.info(
            "Order created: %s %s %s qty=%d @ %.2f SL=%.2f TP=%.2f (acct=%s)",
            order.id[:8],
            side,
            symbol,
            qty,
            price,
            stop_loss,
            take_profit,
            account_id[:8],
        )

        # ── Immediate fill for MARKET orders (simulation mode) ──
        # Bypasses async broker thread to avoid eventlet/threading conflicts.
        # Applies realistic slippage and fills in the same request.
        if order_type == "MARKET" and not trigger_type:
            from app.config import SLIPPAGE_PCT

            slip = price * (SLIPPAGE_PCT / 100)
            fill_price = round(
                price + slip if side.upper() == "BUY" else price - slip, 2
            )
            filled = TradingService.update_order_status(
                order.id, "FILLED", qty, fill_price
            )
            if filled:
                TradingService._emit_fill_events(filled)
                return {"order": filled}
            else:
                return {"error": "Order fill simulation failed"}

        # ── LIMIT orders: ACK immediately, hold in pending book ──
        # Checked every tick cycle in check_pending_limits().
        # Runs in the same eventlet green thread as the tick loop,
        # avoiding the broker thread's stale-session issues.
        if order_type == "LIMIT" and not trigger_type:
            if price <= 0:
                order.status = "REJECTED"
                db.session.commit()
                return {"error": "LIMIT order requires a price > 0"}

            order.status = "ACK"
            db.session.commit()

            TradingService._pending_limits.append(
                {
                    "order_id": order.id,
                    "account_id": account_id,
                    "symbol": symbol,
                    "side": side.upper(),
                    "qty": qty,
                    "price": price,
                }
            )

            logger.info(
                "LIMIT order ACK'd & queued: %s %s %s %d @ %.2f",
                order.id[:8],
                side,
                symbol,
                qty,
                price,
            )
            return {"order": order.to_dict()}

        # ── Child / other orders: submit to broker for async processing ──
        order_dict = order.to_dict()
        if TradingService._broker_submit_fn:
            try:
                TradingService._broker_submit_fn(order_dict)
            except Exception as exc:
                logger.error("Broker submission failed: %s", exc)
                order.status = "REJECTED"
                db.session.commit()
                return {"error": f"Broker submission failed: {exc}"}

        return {"order": order.to_dict()}

    # ══════════════════════════════════════════════════════════
    #  ORDER STATUS UPDATES (called by broker callback)
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def update_order_status(
        order_id: str,
        new_status: str,
        filled_qty: int = 0,
        avg_price: float = 0.0,
    ) -> Optional[dict]:
        """Transition order state, create trade on fill, update position & capital.

        This is the SINGLE path for all order status changes.
        """
        order = Order.query.get(order_id)
        if not order:
            logger.error(
                "Order %s not found for status update",
                order_id[:8] if order_id else "?",
            )
            return None

        valid_transitions = {
            "NEW": {"ACK", "REJECTED", "CANCELLED", "FILLED"},
            "ACK": {"PARTIAL", "FILLED", "CANCELLED", "REJECTED"},
            "PARTIAL": {"PARTIAL", "FILLED", "CANCELLED"},
        }
        allowed = valid_transitions.get(order.status, set())
        if new_status not in allowed:
            logger.warning(
                "Invalid transition %s -> %s for order %s",
                order.status,
                new_status,
                order_id[:8],
            )
            return None

        order.status = new_status
        if filled_qty > 0:
            order.filled_qty = filled_qty
        if avg_price > 0:
            order.avg_price = avg_price

        # ── On fill: update position, compute PnL, update capital ──
        if new_status in ("FILLED", "PARTIAL"):
            fill_price = avg_price or order.price
            fill_qty = filled_qty or order.qty
            pnl = TradingService._apply_fill(order, fill_qty, fill_price)

            # Create trade record
            trade = Trade(
                order_id=order.id,
                account_id=order.account_id,
                symbol=order.symbol,
                side=order.side,
                qty=fill_qty,
                price=fill_price,
                pnl=pnl,
                strategy=order.strategy,
                algo_run_id=order.algo_run_id,
            )
            db.session.add(trade)

            # ── Child order lifecycle ──
            if new_status == "FILLED":
                if order.is_child_order:
                    # A child order just filled → cancel its siblings
                    TradingService._cancel_sibling_children(order)
                elif order.stop_loss > 0 or order.take_profit > 0:
                    # Parent filled → spawn SL/TP child orders
                    TradingService._create_child_orders(order, fill_price)

        db.session.commit()

        logger.info(
            "Order %s: -> %s filled=%d avg=%.2f",
            order_id[:8],
            new_status,
            order.filled_qty,
            order.avg_price,
        )
        return order.to_dict()

    # ══════════════════════════════════════════════════════════
    #  LIMIT ORDER PENDING BOOK
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def check_pending_limits(current_prices: dict) -> list[dict]:
        """Check pending LIMIT orders against current market prices.

        Called from the tick loop (runs in the same eventlet green thread).

        A LIMIT BUY triggers when market price <= limit price.
        A LIMIT SELL triggers when market price >= limit price.

        Returns list of filled order dicts (for WebSocket broadcast).
        """
        if not TradingService._pending_limits:
            return []

        filled = []
        remaining = []

        for entry in TradingService._pending_limits:
            oid = entry["order_id"]
            symbol = entry["symbol"]
            side = entry["side"]
            limit_price = entry["price"]
            qty = entry["qty"]

            market_price = current_prices.get(symbol, 0.0)
            if market_price <= 0 or limit_price <= 0:
                remaining.append(entry)
                continue

            # Check if the order was cancelled while pending
            order = Order.query.get(oid)
            if not order or order.status in ("CANCELLED", "REJECTED", "FILLED"):
                # Already terminal — skip
                continue

            # Check trigger condition
            triggered = False
            if side == "BUY" and market_price <= limit_price:
                triggered = True
            elif side == "SELL" and market_price >= limit_price:
                triggered = True

            if not triggered:
                remaining.append(entry)
                continue

            # ── Triggered: fill the order ──
            from app.config import SLIPPAGE_PCT

            fill_price = market_price
            slip = fill_price * (SLIPPAGE_PCT / 100)
            if side == "BUY":
                fill_price += slip
            else:
                fill_price -= slip
            fill_price = round(fill_price, 2)

            logger.info(
                "LIMIT %s TRIGGERED: %s %s %d @ %.2f " "(market=%.2f, limit=%.2f)",
                side,
                oid[:8],
                symbol,
                qty,
                fill_price,
                market_price,
                limit_price,
            )

            updated = TradingService.update_order_status(oid, "FILLED", qty, fill_price)
            if updated:
                TradingService._emit_fill_events(updated)
                filled.append(updated)

        TradingService._pending_limits = remaining
        return filled

    @staticmethod
    def cancel_pending_limit(order_id: str) -> bool:
        """Remove a LIMIT order from the pending book (on cancellation)."""
        before = len(TradingService._pending_limits)
        TradingService._pending_limits = [
            e for e in TradingService._pending_limits if e["order_id"] != order_id
        ]
        removed = len(TradingService._pending_limits) < before
        if removed:
            logger.info("Removed LIMIT order %s from pending book", order_id[:8])
        return removed

    # ══════════════════════════════════════════════════════════
    #  POSITION & CAPITAL (single path)
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def _apply_fill(order: Order, fill_qty: int, fill_price: float) -> float:
        """Apply a fill to the position book and account capital.

        Returns realised PnL from this fill.
        """
        account = Account.query.get(order.account_id)
        if not account:
            return 0.0

        # Get or create position
        pos = Position.query.filter_by(
            account_id=order.account_id, symbol=order.symbol
        ).first()

        if not pos:
            pos = Position(
                account_id=order.account_id,
                symbol=order.symbol,
                side="FLAT",
                qty=0,
                avg_price=0.0,
            )
            db.session.add(pos)

        pnl = 0.0
        side = order.side

        if pos.side == "FLAT" or pos.qty == 0:
            # Opening new position — lock margin
            margin = fill_qty * fill_price
            account.available_capital -= margin
            pos.side = side
            pos.qty = fill_qty
            pos.avg_price = fill_price

        elif pos.side == side:
            # Adding to existing position — lock additional margin
            additional_margin = fill_qty * fill_price
            account.available_capital -= additional_margin
            total_qty = pos.qty + fill_qty
            pos.avg_price = (
                (pos.avg_price * pos.qty) + (fill_price * fill_qty)
            ) / total_qty
            pos.qty = total_qty

        else:
            # Reducing / closing / reversing
            if fill_qty >= pos.qty:
                # Close entire position (and maybe reverse)
                closed_qty = pos.qty
                if pos.side == "BUY":
                    pnl = (fill_price - pos.avg_price) * closed_qty
                else:
                    pnl = (pos.avg_price - fill_price) * closed_qty

                released_margin = pos.avg_price * closed_qty
                account.available_capital += released_margin + pnl

                remaining = fill_qty - closed_qty
                if remaining > 0:
                    new_margin = remaining * fill_price
                    account.available_capital -= new_margin
                    pos.side = side
                    pos.qty = remaining
                    pos.avg_price = fill_price
                else:
                    pos.side = "FLAT"
                    pos.qty = 0
                    pos.avg_price = 0.0
            else:
                # Partial close
                if pos.side == "BUY":
                    pnl = (fill_price - pos.avg_price) * fill_qty
                else:
                    pnl = (pos.avg_price - fill_price) * fill_qty

                released_margin = pos.avg_price * fill_qty
                account.available_capital += released_margin + pnl
                pos.qty -= fill_qty

        # Update account realised PnL
        pnl = round(pnl, 2)
        account.realised_pnl += pnl
        pos.updated_at = datetime.now(timezone.utc)

        return pnl

    # ══════════════════════════════════════════════════════════
    #  PnL COMPUTATION (single source of truth)
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def get_pnl(account_id: str, current_prices: dict = None) -> dict:
        """Compute full PnL snapshot from v2 tables.

        This is THE SINGLE PnL computation path.
        """
        account = Account.query.get(account_id)
        if not account:
            return {
                "realised_pnl": 0,
                "unrealised_pnl": 0,
                "total_pnl": 0,
                "capital": 0,
                "equity": 0,
                "available_capital": 0,
                "used_margin": 0,
                "exposure_pct": 0,
                "initial_capital": 0,
                "trade_count": 0,
            }

        # Realised PnL from account (accumulated from fills)
        realised = account.realised_pnl

        # Unrealised PnL from open positions
        unrealised = 0.0
        used_margin = 0.0
        positions = Position.query.filter_by(account_id=account_id).all()
        for pos in positions:
            if pos.qty <= 0 or pos.side == "FLAT":
                continue
            used_margin += pos.avg_price * pos.qty
            if current_prices and pos.symbol in current_prices:
                cp = current_prices[pos.symbol]
                if pos.side == "BUY":
                    unrealised += (cp - pos.avg_price) * pos.qty
                elif pos.side == "SELL":
                    unrealised += (pos.avg_price - cp) * pos.qty

        total = realised + unrealised
        # equity = available_capital + used_margin + unrealised_pnl
        # This is equivalent to: initial_capital + realised_pnl + unrealised_pnl
        # available_capital already has realised_pnl baked in (from _apply_fill)
        # used_margin is the cost basis of open positions
        equity = account.available_capital + used_margin + unrealised
        exposure_pct = (
            min((used_margin / equity) * 100.0, 100.0)
            if equity > 0
            else (100.0 if used_margin > 0 else 0.0)
        )

        trade_count = Trade.query.filter_by(account_id=account_id).count()

        return {
            "realised_pnl": round(realised, 2),
            "unrealised_pnl": round(unrealised, 2),
            "total_pnl": round(total, 2),
            "capital": round(equity, 2),
            "equity": round(equity, 2),
            "available_capital": round(account.available_capital, 2),
            "used_margin": round(used_margin, 2),
            "exposure_pct": round(exposure_pct, 2),
            "initial_capital": account.initial_capital,
            "daily_loss_halted": account.daily_loss_halted,
            "trade_count": trade_count,
        }

    @staticmethod
    def get_positions(account_id: str) -> dict:
        """Get all open positions for an account as a dict keyed by symbol."""
        positions = Position.query.filter_by(account_id=account_id).all()
        result = {}
        for pos in positions:
            if pos.qty > 0 and pos.side != "FLAT":
                result[pos.symbol] = {
                    "qty": pos.qty,
                    "avg_price": pos.avg_price,
                    "side": pos.side,
                }
        return result

    # ══════════════════════════════════════════════════════════
    #  SL/TP CHILD ORDER MANAGEMENT
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def _create_child_orders(parent: Order, fill_price: float):
        """Create SL and TP child orders after a parent order fills.

        Child orders sit in NEW status and are triggered by check_sl_tp()
        when the market price crosses the trigger level.
        """
        close_side = "SELL" if parent.side == "BUY" else "BUY"

        if parent.stop_loss > 0:
            sl_child = Order(
                account_id=parent.account_id,
                symbol=parent.symbol,
                side=close_side,
                qty=parent.qty,
                price=parent.stop_loss,
                order_type="LIMIT",
                strategy=f"auto_sl_child",
                algo_run_id=parent.algo_run_id,
                parent_order_id=parent.id,
                trigger_type="SL",
                trigger_price=parent.stop_loss,
                stop_loss=0,
                take_profit=0,
            )
            db.session.add(sl_child)
            logger.info(
                "SL child created for parent %s: trigger=%.2f qty=%d",
                parent.id[:8],
                parent.stop_loss,
                parent.qty,
            )

        if parent.take_profit > 0:
            tp_child = Order(
                account_id=parent.account_id,
                symbol=parent.symbol,
                side=close_side,
                qty=parent.qty,
                price=parent.take_profit,
                order_type="LIMIT",
                strategy=f"auto_tp_child",
                algo_run_id=parent.algo_run_id,
                parent_order_id=parent.id,
                trigger_type="TP",
                trigger_price=parent.take_profit,
                stop_loss=0,
                take_profit=0,
            )
            db.session.add(tp_child)
            logger.info(
                "TP child created for parent %s: trigger=%.2f qty=%d",
                parent.id[:8],
                parent.take_profit,
                parent.qty,
            )

    @staticmethod
    def _cancel_sibling_children(filled_child: Order):
        """When a child order fills, cancel all other pending children
        of the same parent (OCO — one-cancels-other behaviour).
        """
        if not filled_child.parent_order_id:
            return

        siblings = Order.query.filter(
            Order.parent_order_id == filled_child.parent_order_id,
            Order.id != filled_child.id,
            Order.status.in_(["NEW", "ACK", "PARTIAL"]),
        ).all()

        for sib in siblings:
            sib.status = "CANCELLED"
            logger.info(
                "Cancelled sibling %s [%s] (parent %s) -- OCO trigger",
                sib.id[:8],
                sib.trigger_type,
                sib.parent_order_id[:8],
            )

    # ══════════════════════════════════════════════════════════
    #  SL/TP ENFORCEMENT (uses child orders)
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def check_sl_tp(account_id: str, current_prices: dict) -> list[dict]:
        """Check all pending SL/TP child orders against current prices.

        When a trigger price is breached, the child order is submitted
        to the broker for execution.  The sibling child is auto-cancelled
        via _cancel_sibling_children when the broker fill comes back.

        Also falls back to legacy check for orders without children
        (backward compatibility with pre-child-order data).

        Returns list of triggered orders.
        """
        triggered = []

        # ── Check pending child orders ──
        children = Order.query.filter(
            Order.account_id == account_id,
            Order.trigger_type.isnot(None),
            Order.trigger_type != "",
            Order.status.in_(["NEW", "ACK"]),
        ).all()

        triggered_parent_ids = set()
        for child in children:
            price = current_prices.get(child.symbol)
            if price is None:
                continue

            # Determine if trigger is hit
            hit = False
            parent = (
                Order.query.get(child.parent_order_id)
                if child.parent_order_id
                else None
            )
            parent_side = (
                parent.side if parent else ("BUY" if child.side == "SELL" else "BUY")
            )

            if child.trigger_type == "SL":
                if parent_side == "BUY" and price <= child.trigger_price:
                    hit = True
                elif parent_side == "SELL" and price >= child.trigger_price:
                    hit = True
            elif child.trigger_type == "TP":
                if parent_side == "BUY" and price >= child.trigger_price:
                    hit = True
                elif parent_side == "SELL" and price <= child.trigger_price:
                    hit = True

            if hit:
                child.price = price  # Execute at market price
                if child.parent_order_id:
                    triggered_parent_ids.add(child.parent_order_id)

                # Immediate fill for triggered child orders
                result = TradingService.update_order_status(
                    child.id, "FILLED", child.qty, price
                )
                if result:
                    TradingService._emit_fill_events(result)
                    triggered.append(result)
                    logger.info(
                        "%s TRIGGERED: child %s for %s @ %.2f (trigger=%.2f)",
                        child.trigger_type,
                        child.id[:8],
                        child.symbol,
                        price,
                        child.trigger_price,
                    )
                else:
                    child.status = "REJECTED"
                    logger.error("Child order fill failed: %s", child.id[:8])

        db.session.commit()

        # ── Legacy fallback: check positions against parent SL/TP ──
        # This handles orders created before child order architecture
        positions = Position.query.filter(
            Position.account_id == account_id,
            Position.qty > 0,
            Position.side != "FLAT",
        ).all()

        for pos in positions:
            price = current_prices.get(pos.symbol)
            if price is None:
                continue

            # Find the most recent filled parent order with SL/TP set
            # that does NOT already have child orders
            ref_order = (
                Order.query.filter(
                    Order.account_id == account_id,
                    Order.symbol == pos.symbol,
                    Order.status == "FILLED",
                    Order.stop_loss > 0,
                    Order.trigger_type.is_(None),
                    ~Order.id.in_(triggered_parent_ids),  # skip already-handled
                )
                .order_by(Order.updated_at.desc())
                .first()
            )
            if not ref_order:
                continue

            # Check if this parent already has children (skip if so)
            has_children = Order.query.filter(
                Order.parent_order_id == ref_order.id,
            ).first()
            if has_children:
                continue

            sl = ref_order.stop_loss
            tp = ref_order.take_profit
            side = pos.side
            hit = None

            if side == "BUY":
                if sl > 0 and price <= sl:
                    hit = "SL"
                elif tp > 0 and price >= tp:
                    hit = "TP"
            elif side == "SELL":
                if sl > 0 and price >= sl:
                    hit = "SL"
                elif tp > 0 and price <= tp:
                    hit = "TP"

            if hit:
                close_side = "SELL" if side == "BUY" else "BUY"
                result = TradingService.place_order(
                    account_id=account_id,
                    symbol=pos.symbol,
                    side=close_side,
                    qty=pos.qty,
                    price=price,
                    strategy=f"auto_{hit.lower()}_exit",
                    stop_loss=0,
                    take_profit=0,
                )
                if "order" in result:
                    triggered.append(result["order"])
                    logger.info(
                        "LEGACY %s HIT for %s @ %.2f (SL=%.2f TP=%.2f)",
                        hit,
                        pos.symbol,
                        price,
                        sl,
                        tp,
                    )
                    ref_order.stop_loss = 0
                    ref_order.take_profit = 0
                    db.session.commit()

        return triggered

    # ══════════════════════════════════════════════════════════
    #  WEBSOCKET FILL BROADCAST
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def _emit_fill_events(order_data: dict):
        """Emit WebSocket events after an order fill for real-time UI update."""
        if not TradingService._socketio:
            return
        try:
            ts_now = datetime.now(timezone.utc).isoformat()
            order_data["timestamp"] = ts_now
            TradingService._socketio.emit("order_update", order_data)

            account_id = order_data.get("account_id")
            if account_id:
                positions = TradingService.get_positions(account_id)
                TradingService._socketio.emit(
                    "position_update",
                    {
                        "positions": positions,
                        "account_id": account_id,
                        "timestamp": ts_now,
                    },
                )
                pnl = TradingService.get_pnl(
                    account_id,
                    current_prices=TradingService._current_prices,
                )
                pnl["timestamp"] = ts_now
                pnl["account_id"] = account_id
                TradingService._socketio.emit("pnl_update", pnl)
        except Exception as exc:
            logger.error("WebSocket emit after fill failed: %s", exc)

    # ══════════════════════════════════════════════════════════
    #  QUERIES
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def get_orders(
        account_id: str, limit: int = 50, offset: int = 0, status: str = ""
    ) -> list[dict]:
        query = Order.query.filter_by(account_id=account_id)
        if status:
            query = query.filter(Order.status == status)
        orders = (
            query.order_by(Order.created_at.desc()).offset(offset).limit(limit).all()
        )
        return [o.to_dict() for o in orders]

    @staticmethod
    def get_trades(account_id: str, limit: int = 100) -> list[dict]:
        trades = (
            Trade.query.filter_by(account_id=account_id)
            .order_by(Trade.timestamp.desc())
            .limit(limit)
            .all()
        )
        return [t.to_dict() for t in trades]

    @staticmethod
    def get_open_orders(account_id: str) -> list[dict]:
        orders = Order.query.filter(
            Order.account_id == account_id,
            Order.status.in_(["NEW", "ACK", "PARTIAL"]),
        ).all()
        return [o.to_dict() for o in orders]

    @staticmethod
    def cancel_order(order_id: str, account_id: str) -> dict:
        """Cancel an open order — verifies account ownership."""
        order = Order.query.get(order_id)
        if not order:
            return {"error": "Order not found"}
        if order.account_id != account_id:
            return {"error": "Unauthorized"}
        if order.status not in ("NEW", "ACK", "PARTIAL"):
            return {"error": f"Cannot cancel order in {order.status} status"}

        order.status = "CANCELLED"
        db.session.commit()

        # Remove from pending LIMIT book if it was queued
        if order.order_type == "LIMIT":
            TradingService.cancel_pending_limit(order_id)

        return {"status": "cancelled", "order": order.to_dict()}

    # ══════════════════════════════════════════════════════════
    #  RISK VALIDATION
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def _check_risk_limits(
        account: Account, symbol: str, side: str, qty: int, price: float
    ) -> Optional[str]:
        """Pre-trade risk validation. Returns error string or None."""
        if account.daily_loss_halted:
            return "Trading halted -- daily loss limit breached"

        profile = RiskProfile.query.filter_by(account_id=account.id).first()
        if profile and profile.is_halted:
            return f"Trading halted -- {profile.halt_reason or 'risk breach'}"

        order_value = qty * price
        if side.upper() == "BUY" and account.available_capital < order_value:
            return f"Insufficient capital (need ₹{order_value:,.0f}, have ₹{account.available_capital:,.0f})"

        if profile:
            if qty > profile.max_qty_per_order:
                return f"Qty {qty} exceeds max {profile.max_qty_per_order} per order"

            if account.initial_capital > 0:
                used = account.initial_capital - account.available_capital
                new_exposure_pct = (
                    (used + order_value) / account.initial_capital
                ) * 100
                if new_exposure_pct > profile.max_exposure_pct:
                    return f"Exposure {new_exposure_pct:.1f}% would exceed limit {profile.max_exposure_pct}%"

        return None
