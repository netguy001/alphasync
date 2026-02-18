/**
 * riskPanel.js — Risk Management Dashboard
 * ==========================================
 * Displays real-time risk metrics: drawdown, VaR, exposure,
 * position concentration, circuit breaker status, and alerts.
 */

const RiskPanel = (() => {
    let alerts = [];
    const MAX_ALERTS = 50;

    // ── Risk Dashboard Update ───────────────────────────────

    function updateDashboard(risk) {
        _setText('risk-drawdown', _pct(risk.max_drawdown_pct || risk.drawdown_pct || 0));
        _setText('risk-var', _inr(risk.var_95 || 0));
        _setText('risk-exposure', _pct(risk.exposure_pct || 0));
        _setText('risk-positions', risk.open_positions || 0);
        _setText('risk-daily-pnl', _inr(risk.daily_pnl || 0));

        // Circuit breaker indicator
        const cbEl = document.getElementById('risk-circuit-breaker');
        if (cbEl) {
            const active = risk.circuit_breaker === 'ON' || risk.circuit_breaker_active;
            cbEl.textContent = active ? '⚠ ACTIVE' : '✓ Normal';
            cbEl.className = active ? 'risk-cb-active' : 'risk-cb-normal';
        }

        // Color coding
        _colorize('risk-drawdown', -(risk.max_drawdown_pct || 0), [-2, -5, -10]);
        _colorize('risk-exposure', risk.exposure_pct || 0, [50, 70, 90]);
        _colorize('risk-daily-pnl', risk.daily_pnl || 0);

        // Progress bars
        _setProgress('risk-dd-bar', Math.min(100, Math.abs(risk.max_drawdown_pct || 0) * 10));
        _setProgress('risk-exp-bar', Math.min(100, risk.exposure_pct || 0));
    }

    // ── Risk Alerts ─────────────────────────────────────────

    function addAlert(alert) {
        alerts.unshift({
            ...alert,
            time: new Date().toLocaleTimeString('en-IN', {
                hour12: false, timeZone: 'Asia/Kolkata'
            }),
        });
        if (alerts.length > MAX_ALERTS) alerts.pop();
        renderAlerts();
    }

    function renderAlerts() {
        const container = document.getElementById('risk-alerts');
        if (!container) return;

        container.innerHTML = alerts.slice(0, 10).map(a => {
            const severity = a.type === 'circuit_breaker' ? 'alert-critical'
                : a.type === 'signal_rejected' ? 'alert-warning'
                    : 'alert-info';
            return `<div class="risk-alert ${severity}">
                <span class="alert-time">${a.time}</span>
                <span class="alert-type">${a.type || 'alert'}</span>
                <span class="alert-msg">${a.reason || a.message || JSON.stringify(a)}</span>
            </div>`;
        }).join('');
    }

    // ── Position Heatmap ────────────────────────────────────

    function updatePositionHeatmap(positions) {
        const container = document.getElementById('risk-heatmap');
        if (!container) return;

        const totalExposure = positions.reduce((sum, p) => sum + Math.abs((p.qty || 0) * (p.avg_price || 0)), 0);
        if (totalExposure === 0) {
            container.innerHTML = '<div class="heatmap-empty">No open positions</div>';
            return;
        }

        container.innerHTML = positions
            .filter(p => p.qty > 0)
            .map(p => {
                const exposure = Math.abs(p.qty * (p.avg_price || 0));
                const pct = (exposure / totalExposure * 100).toFixed(1);
                const pnl = p.unrealised_pnl || 0;
                const color = pnl >= 0 ? '#00c853' : '#ff1744';
                return `<div class="heatmap-cell" style="flex-basis:${Math.max(pct, 15)}%;border-left:3px solid ${color}">
                    <div class="heatmap-symbol">${p.symbol}</div>
                    <div class="heatmap-pct">${pct}%</div>
                    <div class="heatmap-pnl" style="color:${color}">${_inr(pnl)}</div>
                </div>`;
            }).join('');
    }

    // ── Helpers ─────────────────────────────────────────────

    function _setText(id, text) {
        const el = document.getElementById(id);
        if (el) el.textContent = text;
    }

    function _inr(v) {
        const s = v < 0 ? '-' : '';
        return s + '₹' + Math.abs(v).toLocaleString('en-IN', {
            minimumFractionDigits: 0, maximumFractionDigits: 0
        });
    }

    function _pct(v) {
        return (v >= 0 ? '' : '') + Number(v).toFixed(2) + '%';
    }

    function _colorize(id, value, thresholds) {
        const el = document.getElementById(id);
        if (!el) return;

        if (thresholds) {
            // Graduated: green → yellow → red
            const absVal = Math.abs(value);
            if (absVal >= thresholds[2]) el.style.color = 'var(--red)';
            else if (absVal >= thresholds[1]) el.style.color = '#ff9800';
            else if (absVal >= thresholds[0]) el.style.color = '#ffc107';
            else el.style.color = 'var(--green)';
        } else {
            el.style.color = value >= 0 ? 'var(--green)' : 'var(--red)';
        }
    }

    function _setProgress(id, pct) {
        const el = document.getElementById(id);
        if (el) {
            el.style.width = Math.min(100, Math.max(0, pct)) + '%';
            // Color based on level
            if (pct > 80) el.style.backgroundColor = 'var(--red)';
            else if (pct > 50) el.style.backgroundColor = '#ff9800';
            else el.style.backgroundColor = 'var(--green)';
        }
    }

    // ── Public API ──────────────────────────────────────────

    return {
        updateDashboard,
        addAlert,
        renderAlerts,
        updatePositionHeatmap,
        get alerts() { return alerts; },
    };
})();

if (typeof window !== 'undefined') {
    window.RiskPanel = RiskPanel;
}
