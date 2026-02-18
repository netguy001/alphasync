/**
 * chart.js — Math helper functions (re-exported for external use)
 * ================================================================
 * ChartManager IIFE has been removed — app.js owns the chart instance entirely
 * via direct LightweightCharts calls. This file now only exports standalone
 * indicator calculation helpers so future modules can use them.
 * 
 * IMPORTANT: Do NOT call LightweightCharts.createChart() here.
 * Only one chart instance must exist (created in app.js at module level).
 */

// ── Standalone indicator calculations (used by app.js) ──────

function calcSMA(arr, period) {
    const res = [];
    for (let i = 0; i < arr.length; i++) {
        if (i < period - 1) continue;
        let sum = 0;
        for (let j = i - period + 1; j <= i; j++) sum += arr[j].close;
        res.push({ time: arr[i].time, value: sum / period });
    }
    return res;
}

function calcEMA(arr, period) {
    const res = []; const k = 2 / (period + 1); let ema = null;
    for (let i = 0; i < arr.length; i++) {
        if (ema === null) {
            if (i < period - 1) continue;
            let sum = 0; for (let j = i - period + 1; j <= i; j++) sum += arr[j].close;
            ema = sum / period;
        } else {
            ema = arr[i].close * k + ema * (1 - k);
        }
        res.push({ time: arr[i].time, value: ema });
    }
    return res;
}

function calcBB(arr, period, mult) {
    const up = [], lo = [];
    for (let i = 0; i < arr.length; i++) {
        if (i < period - 1) continue;
        let sum = 0, sum2 = 0;
        for (let j = i - period + 1; j <= i; j++) { sum += arr[j].close; sum2 += arr[j].close ** 2; }
        const mean = sum / period, std = Math.sqrt(Math.max(0, sum2 / period - mean ** 2));
        up.push({ time: arr[i].time, value: mean + mult * std });
        lo.push({ time: arr[i].time, value: mean - mult * std });
    }
    return { up, lo };
}

// Stub — no chart instance created here
if (typeof window !== 'undefined') {
    window.ChartHelpers = { calcSMA, calcEMA, calcBB };
}