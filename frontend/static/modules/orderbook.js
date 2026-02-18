/**
 * orderbook.js — Order & Position Management UI
 * ===============================================
 * Manages order table, position table, order form,
 * trade log, and signal log displays.
 */

const OrderBookManager = (() => {
    const MAX_ORDERS = 200;
    const MAX_TRADES = 200;
    const MAX_SIGNALS = 100;
    const PAGE_SIZE = 50;

    let orders = [];
    let trades = [];
    let signals = [];
    let positions = {};
    let currentPage = 0;

    // ── Helpers ─────────────────────────────────────────────

    function formatINR(v) {
        const s = v < 0 ? '-' : '';
        return s + '₹' + Math.abs(v).toLocaleString('en-IN', {
            minimumFractionDigits: 2, maximumFractionDigits: 2
        });
    }

    function sideClass(s) { return s === 'BUY' ? 'side-buy' : 'side-sell'; }
    function statusClass(s) { return 'st-' + (s || 'new').toLowerCase(); }
    function n(v, d = 2) { return Number(v).toFixed(d); }

    function shortTime(iso) {
        if (!iso) return '';
        try {
            const d = new Date(iso);
            return d.toLocaleTimeString('en-IN', {
                hour: '2-digit', minute: '2-digit', second: '2-digit',
                hour12: false, timeZone: 'Asia/Kolkata'
            });
        } catch { return iso; }
    }

    // ── Order Table ─────────────────────────────────────────

    function addOrder(order) {
        // Update existing or add new
        const idx = orders.findIndex(o => o.order_id === order.order_id);
        if (idx >= 0) {
            orders[idx] = { ...orders[idx], ...order };
        } else {
            orders.unshift(order);
            if (orders.length > MAX_ORDERS) orders.pop();
        }
        renderOrders();
    }

    function renderOrders() {
        const body = document.getElementById('order-body');
        if (!body) return;

        const start = currentPage * PAGE_SIZE;
        const page = orders.slice(start, start + PAGE_SIZE);

        body.innerHTML = page.map(o => `
            <tr>
                <td>${shortTime(o.updated_at || o.created_at)}</td>
                <td>${o.symbol || ''}</td>
                <td class="${sideClass(o.side)}">${o.side || ''}</td>
                <td>${o.qty || 0}</td>
                <td>${n(o.price || 0)}</td>
                <td class="${statusClass(o.status)}">${o.status || 'NEW'}</td>
                <td>${o.filled_qty || 0}@${n(o.avg_price || 0)}</td>
                <td>${o.strategy || '-'}</td>
            </tr>
        `).join('');

        const cnt = document.getElementById('cnt-orders');
        if (cnt) cnt.textContent = orders.length;

        // Pagination info
        const pageInfo = document.getElementById('orders-page-info');
        if (pageInfo) {
            const totalPages = Math.ceil(orders.length / PAGE_SIZE);
            pageInfo.textContent = `Page ${currentPage + 1}/${Math.max(1, totalPages)}`;
        }
    }

    // ── Position Table ──────────────────────────────────────

    function updatePositions(positionList) {
        positions = {};
        (positionList || []).forEach(p => {
            positions[p.symbol] = p;
        });
        renderPositions();
    }

    function renderPositions() {
        const body = document.getElementById('pos-body');
        if (!body) return;

        const posArray = Object.values(positions).filter(p => p.qty > 0);
        body.innerHTML = posArray.map(p => {
            const unrealPnl = p.unrealised_pnl || 0;
            return `
                <tr>
                    <td>${p.symbol}</td>
                    <td class="${sideClass(p.side)}">${p.side}</td>
                    <td>${p.qty}</td>
                    <td>${n(p.avg_price || 0)}</td>
                    <td style="color:${unrealPnl >= 0 ? 'var(--green)' : 'var(--red)'}">${formatINR(unrealPnl)}</td>
                </tr>
            `;
        }).join('');

        const cnt = document.getElementById('cnt-pos');
        if (cnt) cnt.textContent = posArray.length;
    }

    // ── Trade Log ───────────────────────────────────────────

    function addTrade(trade) {
        trades.unshift(trade);
        if (trades.length > MAX_TRADES) trades.pop();
        renderTrades();
    }

    function renderTrades() {
        const body = document.getElementById('trades-body');
        if (!body) return;

        body.innerHTML = trades.slice(0, 50).map(t => `
            <tr>
                <td>${shortTime(t.timestamp)}</td>
                <td>${t.symbol || ''}</td>
                <td class="${sideClass(t.side)}">${t.side}</td>
                <td>${t.qty || 0}</td>
                <td>${n(t.price || 0)}</td>
                <td style="color:${(t.pnl || 0) >= 0 ? 'var(--green)' : 'var(--red)'}">${formatINR(t.pnl || 0)}</td>
            </tr>
        `).join('');
    }

    // ── Signal Log ──────────────────────────────────────────

    function addSignal(signal) {
        signals.unshift(signal);
        if (signals.length > MAX_SIGNALS) signals.pop();
        renderSignals();
    }

    function renderSignals() {
        const log = document.getElementById('signal-log');
        if (!log) return;

        log.innerHTML = signals.slice(0, 20).map(s => {
            const cls = (s.action || s.side) === 'BUY' ? 'side-buy' : 'side-sell';
            return `<div class="signal-entry">
                <span class="signal-time">${shortTime(s.timestamp)}</span>
                <span class="${cls}">${s.action || s.side}</span>
                <span>${s.symbol}</span>
                <span>@${n(s.price || 0)}</span>
                <span class="signal-reason">${s.reason || s.strategy || ''}</span>
            </div>`;
        }).join('');

        const cntEl = document.getElementById('st-signals');
        if (cntEl) cntEl.textContent = signals.length;
    }

    // ── Pagination ──────────────────────────────────────────

    function nextPage() {
        const totalPages = Math.ceil(orders.length / PAGE_SIZE);
        if (currentPage < totalPages - 1) {
            currentPage++;
            renderOrders();
        }
    }

    function prevPage() {
        if (currentPage > 0) {
            currentPage--;
            renderOrders();
        }
    }

    // ── Public API ──────────────────────────────────────────

    return {
        addOrder,
        addTrade,
        addSignal,
        updatePositions,
        renderOrders,
        renderPositions,
        renderTrades,
        renderSignals,
        nextPage,
        prevPage,
        get orders() { return orders; },
        get trades() { return trades; },
        get positions() { return positions; },
        get signalCount() { return signals.length; },
    };
})();

if (typeof window !== 'undefined') {
    window.OrderBookManager = OrderBookManager;
}
