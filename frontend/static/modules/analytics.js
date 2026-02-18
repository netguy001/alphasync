/**
 * analytics.js — Analytics & Performance Dashboard
 * ==================================================
 * Displays performance metrics, equity curve, drawdown chart,
 * and trade statistics from the backend analytics API.
 */

const AnalyticsManager = (() => {
    let equityChart = null;
    let drawdownChart = null;
    let refreshTimer = null;

    const REFRESH_INTERVAL = 10000; // 10s

    // ── Formatters ──────────────────────────────────────────

    function formatINR(v) {
        const s = v < 0 ? '-' : '';
        return s + '₹' + Math.abs(v).toLocaleString('en-IN', {
            minimumFractionDigits: 2, maximumFractionDigits: 2
        });
    }

    function formatPct(v) {
        return (v >= 0 ? '+' : '') + Number(v).toFixed(2) + '%';
    }

    function pnlColor(v) {
        return v > 0 ? 'var(--green)' : v < 0 ? 'var(--red)' : 'var(--text)';
    }

    // ── Performance Metrics Display ─────────────────────────

    function updateMetrics(metrics) {
        // BUG-008: target perf-* IDs (visible) AND metric-* IDs (compatibility)
        // Primary visible IDs
        _setText('perf-winrate', formatPct(metrics.win_rate || 0));
        _setText('perf-maxdd', formatPct(metrics.max_drawdown_pct || 0));
        _setText('perf-pf', (metrics.profit_factor || 0).toFixed(2));
        _setText('perf-rr', (metrics.payoff_ratio || 0).toFixed(2));
        // Extended metric IDs (also in HTML)
        _setText('metric-sharpe', (metrics.sharpe_ratio || 0).toFixed(3));
        _setText('metric-sortino', (metrics.sortino_ratio || 0).toFixed(3));
        _setText('metric-calmar', (metrics.calmar_ratio || 0).toFixed(3));
        _setText('metric-maxdd', formatPct(metrics.max_drawdown_pct || 0));
        _setText('metric-winrate', formatPct(metrics.win_rate || 0));
        _setText('metric-profit-factor', (metrics.profit_factor || 0).toFixed(2));
        _setText('metric-expectancy', formatINR(metrics.expectancy || 0));
        _setText('metric-avg-win', formatINR(metrics.avg_win || 0));
        _setText('metric-avg-loss', formatINR(metrics.avg_loss || 0));
        _setText('metric-payoff', (metrics.payoff_ratio || 0).toFixed(2));
        _setText('metric-trades', metrics.total_trades || 0);
        _setText('metric-cagr', formatPct(metrics.cagr || 0));

        // Color code
        _colorize('metric-sharpe', metrics.sharpe_ratio);
        _colorize('perf-winrate', (metrics.win_rate || 0) - 50);
        _colorize('metric-winrate', (metrics.win_rate || 0) - 50);
        _colorize('metric-profit-factor', (metrics.profit_factor || 0) - 1);
        _colorize('perf-pf', (metrics.profit_factor || 0) - 1);
    }

    // ── PnL Summary Panel ───────────────────────────────────

    function updatePnlPanel(pnl) {
        const total = pnl.total_pnl || pnl.realised_pnl || 0;
        _setINR('pnl-total', total);
        _setINR('pnl-real', pnl.realised_pnl || 0);
        _setINR('pnl-unreal', pnl.unrealised_pnl || 0);
        _setINR('pnl-cap', pnl.capital || pnl.available_capital || 0);

        const tradesEl = document.getElementById('pnl-trades');
        if (tradesEl) tradesEl.textContent = pnl.total_trades || 0;
    }

    // ── Equity Curve (simple line chart using Canvas) ────────

    function drawEquityCurve(snapshots) {
        const canvas = document.getElementById('equity-canvas');
        if (!canvas || !snapshots || snapshots.length < 2) return;

        const ctx = canvas.getContext('2d');
        const W = canvas.width = canvas.parentElement.clientWidth || 400;
        const H = canvas.height = 150;

        ctx.clearRect(0, 0, W, H);

        const equities = snapshots.map(s => s.equity || s.capital || 0);
        const min = Math.min(...equities) * 0.998;
        const max = Math.max(...equities) * 1.002;
        const range = max - min || 1;

        // Background
        ctx.fillStyle = '#1a1a2e';
        ctx.fillRect(0, 0, W, H);

        // Line
        ctx.beginPath();
        ctx.strokeStyle = '#00c853';
        ctx.lineWidth = 1.5;

        equities.forEach((v, i) => {
            const x = (i / (equities.length - 1)) * W;
            const y = H - ((v - min) / range) * (H - 20) - 10;
            if (i === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
        });
        ctx.stroke();

        // Fill gradient
        ctx.lineTo(W, H);
        ctx.lineTo(0, H);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, 0, 0, H);
        grad.addColorStop(0, '#00c85322');
        grad.addColorStop(1, '#00c85305');
        ctx.fillStyle = grad;
        ctx.fill();

        // Labels
        ctx.fillStyle = '#a0a0b0';
        ctx.font = '10px monospace';
        ctx.fillText(formatINR(max), 4, 14);
        ctx.fillText(formatINR(min), 4, H - 4);
    }

    // ── Drawdown Chart ──────────────────────────────────────

    function drawDrawdownChart(snapshots) {
        const canvas = document.getElementById('drawdown-canvas');
        if (!canvas || !snapshots || snapshots.length < 2) return;

        const ctx = canvas.getContext('2d');
        const W = canvas.width = canvas.parentElement.clientWidth || 400;
        const H = canvas.height = 80;

        ctx.clearRect(0, 0, W, H);

        const dds = snapshots.map(s => -(s.drawdown_pct || 0));
        const min = Math.min(...dds, -0.5);

        ctx.fillStyle = '#1a1a2e';
        ctx.fillRect(0, 0, W, H);

        // Bars
        const barW = Math.max(1, W / dds.length);
        dds.forEach((dd, i) => {
            const x = (i / dds.length) * W;
            const barH = (dd / (min || -1)) * (H - 10);
            ctx.fillStyle = dd < -5 ? '#ff1744aa' : '#ff174466';
            ctx.fillRect(x, 5, barW, barH);
        });

        ctx.fillStyle = '#a0a0b0';
        ctx.font = '10px monospace';
        ctx.fillText(`Max DD: ${min.toFixed(1)}%`, 4, H - 4);
    }

    // ── Auto-refresh from API ───────────────────────────────

    function startAutoRefresh(apiBase = '') {
        if (refreshTimer) clearInterval(refreshTimer);

        refreshTimer = setInterval(() => {
            fetchPerformance(apiBase);
            fetchEquityCurve(apiBase);
        }, REFRESH_INTERVAL);
    }

    function stopAutoRefresh() {
        if (refreshTimer) {
            clearInterval(refreshTimer);
            refreshTimer = null;
        }
    }

    async function fetchPerformance(apiBase = '') {
        try {
            const resp = await fetch(`${apiBase}/api/analytics/performance`);
            if (resp.ok) {
                const data = await resp.json();
                updateMetrics(data);
            }
        } catch (e) {
            console.debug('[Analytics] Performance fetch failed:', e);
        }
    }

    async function fetchEquityCurve(apiBase = '') {
        try {
            const resp = await fetch(`${apiBase}/api/analytics/equity`);
            if (resp.ok) {
                const data = await resp.json();
                if (data.snapshots) {
                    drawEquityCurve(data.snapshots);
                    drawDrawdownChart(data.snapshots);
                }
            }
        } catch (e) {
            console.debug('[Analytics] Equity fetch failed:', e);
        }
    }

    // ── Helpers ─────────────────────────────────────────────

    function _setText(id, text) {
        const el = document.getElementById(id);
        if (el) el.textContent = text;
    }

    function _setINR(id, value) {
        const el = document.getElementById(id);
        if (el) {
            el.textContent = formatINR(value);
            el.style.color = pnlColor(value);
        }
    }

    function _colorize(id, value) {
        const el = document.getElementById(id);
        if (el) el.style.color = pnlColor(value);
    }

    // ── Public API ──────────────────────────────────────────

    return {
        updateMetrics,
        updatePnlPanel,
        drawEquityCurve,
        drawDrawdownChart,
        startAutoRefresh,
        stopAutoRefresh,
        fetchPerformance,
        fetchEquityCurve,
    };
})();

if (typeof window !== 'undefined') {
    window.AnalyticsManager = AnalyticsManager;
}