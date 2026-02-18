/**
 * AlgoTerminal v4 — Production-Ready Trading Dashboard
 * =====================================================
 * Key improvements over v3:
 *   - Historical candles fetched from /api/candles on page load
 *     so the chart is populated BEFORE the websocket connects.
 *   - Chart is created ONCE, never destroyed/recreated on reconnect.
 *   - Disconnect indicator banner with auto-retry.
 *   - Loading spinner while historical candles are fetching.
 *   - Paginated orders table for large order volumes.
 *   - Mode-aware: fake indices only shown in demo mode.
 */

// ── Config ──────────────────────────────────────────────────
const API = '';
const MAX_CANDLES = 500;
const MAX_ORDERS = 200;
const MAX_TRADES = 200;
const MAX_SIGNALS = 100;
const PNL_THROTTLE = 400;
const ORDERS_PAGE_SIZE = 50;   // rows per page for order table pagination

// ── Authenticated fetch helper ──────────────────────────────
// Automatically attaches JWT Bearer token to every request.
// Falls back gracefully when no token is stored (public endpoints).
// Handles 401 responses by surfacing login prompt.
async function authFetch(url, opts = {}) {
    const token = localStorage.getItem('jwt_token');
    const headers = Object.assign({}, opts.headers || {});
    if (token) headers['Authorization'] = 'Bearer ' + token;
    const res = await fetch(url.startsWith('http') ? url : API + url, Object.assign({}, opts, { headers }));
    if (res.status === 401 && !url.includes('/auth/')) {
        // Token expired or invalid — show login prompt
        currentUser = null;
        localStorage.removeItem('jwt_token');
        const overlay = document.getElementById('auth-overlay');
        if (overlay) overlay.style.display = 'flex';
        if (typeof showToast === 'function') showToast('Session expired — please log in again', 'warning');
    }
    return res;
}

// ── Candle grouping: how many ticks per candle for each TF ──
const TF_MAP = { '1': 1, '5': 5, '15': 15, '60': 60, 'D': 1 };
let ticksPerCandle = 1;              // default: 1 tick = 1 candle

// ── State ───────────────────────────────────────────────────
let selectedSymbol = 'RELIANCE.NS';
let selectedSide = 'BUY';
let tickCount = 0;
let signalCount = 0;
let tradeList = [];
let orderList = [];
let lastPnlTs = 0;
let ordersPage = 0;                 // current page of order pagination
let chartReady = false;             // guard: prevent chart operations before init
let historicalLoaded = false;       // guard: have we loaded /api/candles yet?
let engineState = 'IDLE';           // IDLE | RUNNING | STOPPED | PAUSED

// Per-symbol raw tick buffers (for chart reconstruction on symbol switch)
const tickBuffers = {};          // { 'RELIANCE.NS': [{o,h,l,c,v,t}, ...], ... }
// Positions cache (for order form indication)
let positionsCache = {};         // { 'RELIANCE.NS': {side:'BUY',qty:10,...}, ... }
// Ticker tape items
let tickerItems = null;
// Current candle accumulator for the selected symbol
let pendingTicks = [];
// Completed candle array for chart
let candleData = [];
let volumeData = [];
// IST offset in seconds (UTC+5:30 = 19800s)
// TradingView Lightweight Charts displays `time` as UTC.
// To show IST on the X-axis we add the IST offset to every epoch value.
const IST_OFFSET = 5.5 * 3600;   // 19800 seconds

// Watchlist
const watchData = {};
const SYMBOLS = [
    'RELIANCE.NS', 'TCS.NS', 'INFY.NS', 'HDFCBANK.NS', 'SBIN.NS',
    'ICICIBANK.NS', 'HCLTECH.NS', 'AXISBANK.NS', 'LT.NS', 'BAJFINANCE.NS',
    'MARUTI.NS', 'TATAMOTORS.NS', 'ITC.NS', 'ADANIENT.NS', 'WIPRO.NS',
    'SUNPHARMA.NS', 'ULTRACEMCO.NS', 'KOTAKBANK.NS', 'POWERGRID.NS', 'ASIANPAINT.NS',
];
const firstPrice = {};              // for change % calc
let tradingLocked = false;          // risk kill-switch state
let chartMarkers = [];              // persistent markers array (TradingView v4 has no .markers() getter)

// ── DOM ─────────────────────────────────────────────────────
const $ = id => document.getElementById(id);
const connBadge = $('conn-badge'), engBadge = $('engine-badge'), engineStatusBadge = $('engine-status-badge');
const clock = $('clock');
const chSym = $('ch-sym'), chLtp = $('ch-ltp'), chChg = $('ch-chg');
const symSel = $('symbol-select'), stratSel = $('strategy-select');
const mlToggle = $('ml-toggle');
const btnStart = $('btn-start'), btnStop = $('btn-stop');
const orderBody = $('order-body'), posBody = $('pos-body');
const tradesBody = $('trades-body'), signalLog = $('signal-log');
const cntOrders = $('cnt-orders'), cntPos = $('cnt-pos');
const pnlTotal = $('pnl-total'), pnlReal = $('pnl-real');
const pnlUnreal = $('pnl-unreal'), pnlCap = $('pnl-cap'), pnlTrades = $('pnl-trades');
const stName = $('st-name'), stTicks = $('st-ticks'), stSignals = $('st-signals'), stMl = $('st-ml');

// ── Helpers ─────────────────────────────────────────────────
function formatINR(v) {
    const s = v < 0 ? '-' : '';
    return s + '₹' + Math.abs(v).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function pnlColor(v) { return v > 0 ? 'var(--green)' : v < 0 ? 'var(--red)' : 'var(--text)'; }
function shortTime(iso) {
    // Convert UTC ISO timestamp to IST and display.
    // Shows "HH:MM:SS am/pm" for today, or "DD/MM HH:MM" for older dates.
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    const nowIST = new Date(new Date().toLocaleString('en-US', { timeZone: 'Asia/Kolkata' }));
    const dIST = new Date(d.toLocaleString('en-US', { timeZone: 'Asia/Kolkata' }));
    const sameDay = nowIST.getFullYear() === dIST.getFullYear()
        && nowIST.getMonth() === dIST.getMonth()
        && nowIST.getDate() === dIST.getDate();
    if (sameDay) {
        return d.toLocaleTimeString('en-IN', {
            hour: '2-digit', minute: '2-digit', second: '2-digit',
            timeZone: 'Asia/Kolkata'
        });
    }
    // Different day — show date + time (no seconds) so user knows it's old
    return d.toLocaleDateString('en-IN', {
        day: '2-digit', month: '2-digit',
        hour: '2-digit', minute: '2-digit',
        timeZone: 'Asia/Kolkata'
    });
}
function sideClass(s) { return s === 'BUY' ? 'side-buy' : 'side-sell'; }
function statusClass(s) { return 'st-' + (s || 'new').toLowerCase(); }
function n(v, d = 2) { return Number(v).toFixed(d); }

// Client-side clock fallback (server clock overrides via fetchServerClock)
setInterval(() => {
    // Only update if server hasn't set it recently — the server clock
    // update (every 5s) will overwrite this with IST time.
    if (!clock._serverUpdated) {
        const d = new Date();
        clock.textContent = d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' });
    }
}, 1000);

// ═══════════════════════════════════════════════════════════
//  LOADING SPINNER  (shown while fetching historical candles)
// ═══════════════════════════════════════════════════════════
function showChartLoading(show) {
    const chartEl = document.getElementById('tv-chart');
    if (!chartEl) return;
    let spinner = chartEl.querySelector('.chart-spinner');
    if (show) {
        if (!spinner) {
            spinner = document.createElement('div');
            spinner.className = 'chart-spinner';
            spinner.innerHTML = '<div class="spinner-ring"></div><span>Loading chart data…</span>';
            chartEl.appendChild(spinner);
        }
        spinner.style.display = 'flex';
    } else if (spinner) {
        spinner.style.display = 'none';
    }
}

// ═══════════════════════════════════════════════════════════
//  CHART SETUP  (TradingView Lightweight Charts)
// ═══════════════════════════════════════════════════════════
const chartEl = document.getElementById('tv-chart');
const chart = LightweightCharts.createChart(chartEl, {
    layout: {
        background: { type: 'solid', color: '#060911' },
        textColor: '#6b7688',
        fontFamily: "'Inter', sans-serif",
        fontSize: 11,
    },
    grid: {
        vertLines: { color: 'rgba(255,255,255,.025)' },
        horzLines: { color: 'rgba(255,255,255,.025)' },
    },
    crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
        vertLine: { color: '#2a3240', width: 1, style: 2, labelBackgroundColor: '#1e80ff' },
        horzLine: { color: '#2a3240', width: 1, style: 2, labelBackgroundColor: '#1e80ff' },
    },
    rightPriceScale: {
        borderColor: 'rgba(255,255,255,.04)',
        scaleMargins: { top: 0.05, bottom: 0.15 },
    },
    timeScale: {
        borderColor: 'rgba(255,255,255,.04)',
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 3,
        barSpacing: 10,
        minBarSpacing: 5,
    },
    handleScroll: true,
    handleScale: true,
});

const candleSeries = chart.addCandlestickSeries({
    upColor: '#00e676',
    downColor: '#ff5252',
    borderUpColor: '#00e676',
    borderDownColor: '#ff5252',
    wickUpColor: '#00e67699',
    wickDownColor: '#ff525299',
});

const volumeSeries = chart.addHistogramSeries({
    priceFormat: { type: 'volume' },
    priceScaleId: 'vol',
});
chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });

// Overlay line series (lazy-created)
let sma20 = null, sma50 = null;
let ema12 = null, ema26 = null;
let bbUp = null, bbLo = null;

let overlays = { sma: true, ema: false, bb: false, vol: true };

function getOrCreateSma() {
    if (!sma20) {
        sma20 = chart.addLineSeries({ color: '#f0b90b', lineWidth: 1, priceLineVisible: false, lastValueVisible: false, title: 'SMA20' });
        sma50 = chart.addLineSeries({ color: '#1e80ff', lineWidth: 1, priceLineVisible: false, lastValueVisible: false, title: 'SMA50' });
    }
    return [sma20, sma50];
}
function getOrCreateEma() {
    if (!ema12) {
        ema12 = chart.addLineSeries({ color: '#e040fb', lineWidth: 1, priceLineVisible: false, lastValueVisible: false, title: 'EMA12' });
        ema26 = chart.addLineSeries({ color: '#ff6d00', lineWidth: 1, priceLineVisible: false, lastValueVisible: false, title: 'EMA26' });
    }
    return [ema12, ema26];
}
function getOrCreateBB() {
    if (!bbUp) {
        bbUp = chart.addLineSeries({ color: '#00bcd4', lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false, title: 'BB+' });
        bbLo = chart.addLineSeries({ color: '#00bcd4', lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false, title: 'BB-' });
    }
    return [bbUp, bbLo];
}

// ── Indicator calculations ──────────────────────────────────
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

function refreshOverlays() {
    if (candleData.length < 5) return;
    // SMA
    const [s20, s50] = getOrCreateSma();
    if (overlays.sma) { s20.setData(calcSMA(candleData, 20)); s50.setData(calcSMA(candleData, 50)); }
    else { s20.setData([]); s50.setData([]); }
    // EMA
    const [e12, e26] = getOrCreateEma();
    if (overlays.ema) { e12.setData(calcEMA(candleData, 12)); e26.setData(calcEMA(candleData, 26)); }
    else { e12.setData([]); e26.setData([]); }
    // BB
    const [bu, bl] = getOrCreateBB();
    if (overlays.bb) { const bb = calcBB(candleData, 20, 2); bu.setData(bb.up); bl.setData(bb.lo); }
    else { bu.setData([]); bl.setData([]); }
}

// ── Resize ──────────────────────────────────────────────────
function resizeChart() {
    const r = chartEl.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) chart.resize(r.width, r.height);
}
window.addEventListener('resize', resizeChart);
new ResizeObserver(resizeChart).observe(chartEl);
setTimeout(resizeChart, 50);
setTimeout(resizeChart, 300);

// ═══════════════════════════════════════════════════════════
//  TICK → CANDLE CONVERSION
// ═══════════════════════════════════════════════════════════
// Each backend tick is a daily OHLCV bar replayed from CSV.
// We treat each tick as "1 base unit". Timeframe buttons
// control how many ticks are grouped into one chart candle.
//
// Each candle uses the real UTC timestamp from the backend,
// shifted to IST for display on the chart X-axis.

// Convert an ISO-8601 UTC string to chart-time (epoch seconds shifted to IST)
function isoToChartTime(iso) {
    if (!iso) return Math.floor(Date.now() / 1000) + IST_OFFSET;
    const ms = (typeof iso === 'number') ? iso * 1000 : Date.parse(iso);
    if (isNaN(ms)) return Math.floor(Date.now() / 1000) + IST_OFFSET;
    return Math.floor(ms / 1000) + IST_OFFSET;
}

function resetChartData() {
    candleData = [];
    volumeData = [];
    pendingTicks = [];
    chartMarkers = [];
    candleSeries.setData([]);
    candleSeries.setMarkers([]);
    volumeSeries.setData([]);
    getOrCreateSma(); sma20.setData([]); sma50.setData([]);
    if (ema12) { ema12.setData([]); ema26.setData([]); }
    if (bbUp) { bbUp.setData([]); bbLo.setData([]); }
}

function processTick(tick) {
    if (tick.symbol !== selectedSymbol) return;

    // Store raw tick
    if (!tickBuffers[tick.symbol]) tickBuffers[tick.symbol] = [];
    tickBuffers[tick.symbol].push(tick);
    if (tickBuffers[tick.symbol].length > MAX_CANDLES * 60) tickBuffers[tick.symbol].shift();

    // Add to pending
    pendingTicks.push(tick);

    // When we have enough ticks to form a candle
    if (pendingTicks.length >= ticksPerCandle) {
        flushCandle();
    }
}

function flushCandle() {
    if (pendingTicks.length === 0) return;

    // Use the LAST tick's real timestamp for this candle
    const last = pendingTicks[pendingTicks.length - 1];
    const chartTime = isoToChartTime(last.timestamp);

    // Aggregate pending ticks into one OHLCV candle
    const first = pendingTicks[0];
    let o = first.open || first.price;
    let h = first.high || first.price;
    let l = first.low || first.price;
    let c = first.close || first.price;
    let v = first.volume || 0;

    for (let i = 1; i < pendingTicks.length; i++) {
        const t = pendingTicks[i];
        const tH = t.high || t.price;
        const tL = t.low || t.price;
        const tC = t.close || t.price;
        h = Math.max(h, tH);
        l = Math.min(l, tL);
        c = tC;
        v += (t.volume || 0);
    }

    // Ensure time is strictly increasing (TradingView requirement)
    let t = chartTime;
    if (candleData.length > 0) {
        const prevTime = candleData[candleData.length - 1].time;
        if (t <= prevTime) t = prevTime + 1;
    }

    const candle = { time: t, open: o, high: h, low: l, close: c };
    const vol = { time: t, value: v, color: c >= o ? '#0ecb8130' : '#f6465d30' };

    pendingTicks = [];

    // Push to history
    candleData.push(candle);
    volumeData.push(vol);
    if (candleData.length > MAX_CANDLES) {
        candleData.shift();
        volumeData.shift();
    }

    // Update chart
    candleSeries.update(candle);
    if (overlays.vol) volumeSeries.update(vol);

    // Refresh overlays every 5 candles
    if (candleData.length % 5 === 0) refreshOverlays();
}

// ═══════════════════════════════════════════════════════════
//  WATCHLIST
// ═══════════════════════════════════════════════════════════
function buildWatchlist() {
    const wl = $('watchlist');
    if (!wl) return;
    wl.innerHTML = '';
    SYMBOLS.forEach(sym => {
        const short = sym.replace('.NS', '');
        watchData[sym] = { price: 0, prevPrice: 0 };
        const row = document.createElement('div');
        row.className = 'wl-row' + (sym === selectedSymbol ? ' active' : '');
        row.dataset.sym = sym;
        row.innerHTML = `
            <span class="wl-sym">${short}<span class="wl-exchange">NSE</span></span>
            <div class="wl-right">
                <canvas class="wl-spark" id="wl-sp-${short}" width="40" height="18"></canvas>
                <span class="wl-price" id="wl-p-${short}">—</span>
                <span class="wl-chg" id="wl-c-${short}"></span>
            </div>
            <div class="strength-bar-container">
                <div class="strength-bar positive" id="wl-str-${short}" style="width:50%"></div>
            </div>`;
        row.addEventListener('click', () => selectSymbol(sym));
        wl.appendChild(row);
    });

    // Watchlist search filter
    const searchInput = $('wl-search');
    if (searchInput) {
        searchInput.addEventListener('input', () => {
            const q = searchInput.value.toLowerCase();
            document.querySelectorAll('.wl-row').forEach(row => {
                const sym = (row.dataset.sym || '').toLowerCase();
                row.style.display = sym.includes(q) || sym.replace('.ns', '').includes(q) ? '' : 'none';
            });
        });
    }

    // Sort & filter controls
    const sortSel = $('wl-sort');
    const filterSel = $('wl-filter');
    if (sortSel) sortSel.addEventListener('change', () => applyWatchlistSortFilter());
    if (filterSel) filterSel.addEventListener('change', () => applyWatchlistSortFilter());

    // Build ticker tape
    buildTickerTape();
}

const POPULAR_SYMBOLS = ['RELIANCE.NS', 'TCS.NS', 'HDFCBANK.NS', 'INFY.NS', 'ICICIBANK.NS', 'SBIN.NS', 'BAJFINANCE.NS', 'LT.NS'];

function buildTickerTape() {
    const track = document.getElementById('ticker-tape-track');
    if (!track || track.children.length > 0) return; // Already built — prevent duplicate rebuild
    track.innerHTML = '';
    // Create items twice for seamless looping
    for (let copy = 0; copy < 2; copy++) {
        SYMBOLS.forEach(sym => {
            const short = sym.replace('.NS', '');
            const item = document.createElement('div');
            item.className = 'ticker-item';
            item.dataset.sym = sym;
            item.innerHTML = `<span class="ticker-sym">${short}</span><span class="ticker-price-val" id="tk-p-${short}-${copy}">—</span><span class="ticker-chg" id="tk-c-${short}-${copy}"></span>`;
            item.addEventListener('click', () => selectSymbol(sym));
            track.appendChild(item);
        });
    }
}

function updateTickerTape(sym, price) {
    const short = sym.replace('.NS', '');
    const base = firstPrice[sym];
    const chg = base ? price - base : 0;
    const pct = base ? (chg / base * 100) : 0;
    for (let copy = 0; copy < 2; copy++) {
        const pEl = document.getElementById('tk-p-' + short + '-' + copy);
        const cEl = document.getElementById('tk-c-' + short + '-' + copy);
        if (pEl) pEl.textContent = n(price);
        if (cEl) {
            cEl.textContent = (chg >= 0 ? '+' : '') + n(pct, 1) + '%';
            cEl.className = 'ticker-chg ' + (chg >= 0 ? 'positive' : 'negative');
        }
    }
}

// Legacy stubs for previous popular strip
function buildPopularStrip() { }
function updatePopularStrip() { }

function getSymPctChange(sym) {
    const base = firstPrice[sym];
    const cur = watchData[sym]?.price || 0;
    if (!base || !cur) return 0;
    return ((cur - base) / base) * 100;
}

function applyWatchlistSortFilter() {
    const wl = $('watchlist');
    if (!wl) return;
    const sortVal = ($('wl-sort') || {}).value || '';
    const filterVal = ($('wl-filter') || {}).value || '';

    const rows = Array.from(wl.querySelectorAll('.wl-row'));

    // Filter
    rows.forEach(row => {
        const sym = row.dataset.sym || '';
        const pct = getSymPctChange(sym);
        let show = true;
        if (filterVal === 'gainers') show = pct > 0;
        else if (filterVal === 'losers') show = pct < 0;
        row.style.display = show ? '' : 'none';
        row._sortPct = pct;
        row._sortSym = sym;
    });

    // Sort
    const visibleRows = rows.filter(r => r.style.display !== 'none');
    if (sortVal === 'change_desc') visibleRows.sort((a, b) => b._sortPct - a._sortPct);
    else if (sortVal === 'change_asc') visibleRows.sort((a, b) => a._sortPct - b._sortPct);
    else if (sortVal === 'name') visibleRows.sort((a, b) => a._sortSym.localeCompare(b._sortSym));

    // Re-append in order (hidden rows go at the end)
    visibleRows.forEach(r => wl.appendChild(r));
    rows.filter(r => r.style.display === 'none').forEach(r => wl.appendChild(r));
}

function updateWatchPrice(sym, price) {
    const short = sym.replace('.NS', '');
    if (!firstPrice[sym]) firstPrice[sym] = price;
    const base = firstPrice[sym];
    const chg = price - base;
    const pct = base ? (chg / base * 100) : 0;
    watchData[sym] = { price, prevPrice: watchData[sym]?.price || price };

    const pEl = document.getElementById('wl-p-' + short);
    const cEl = document.getElementById('wl-c-' + short);
    if (pEl) {
        pEl.textContent = n(price);
        pEl.style.color = chg >= 0 ? 'var(--green)' : 'var(--red)';
    }
    if (cEl) {
        cEl.textContent = (chg >= 0 ? '+' : '') + n(chg) + ' (' + n(pct, 1) + '%)';
        cEl.style.color = chg >= 0 ? 'var(--green)' : 'var(--red)';
    }

    // Update ticker tape stock item
    if (tickerItems) {
        const ti = tickerItems.find(t => t.key === short);
        if (ti) {
            if (!ti.base) ti.base = price;
            ti.price = price;
            const tiChg = ti.base ? ((price - ti.base) / ti.base * 100) : 0;
            const tiSign = tiChg >= 0 ? '+' : '';
            const tiCls = tiChg >= 0 ? 'positive' : 'negative';
            document.querySelectorAll('[data-ticker="' + short + '"]').forEach(el => {
                const priceEl = el.querySelector('.ticker-price');
                const changeEl = el.querySelector('.ticker-change');
                if (priceEl) priceEl.textContent = n(price);
                if (changeEl) {
                    changeEl.textContent = tiSign + tiChg.toFixed(2) + '%';
                    changeEl.className = 'ticker-change ' + tiCls;
                }
            });
        }
    }

    // Update strength bar
    const strEl = document.getElementById('wl-str-' + short);
    if (strEl) {
        const strength = Math.min(100, Math.abs(pct) * 10 + 20);
        strEl.style.width = strength + '%';
        strEl.className = 'strength-bar ' + (chg >= 0 ? 'positive' : 'negative');
    }

    // Keep order panel LTP in sync for selected symbol
    if (sym === selectedSymbol) {
        const orderLtpEl = document.getElementById('order-ltp');
        if (orderLtpEl) orderLtpEl.textContent = n(price);
    }

    // Update popular stocks strip
    updateTickerTape(sym, price);
}

function selectSymbol(sym) {
    if (sym === selectedSymbol && candleData.length > 0) return; // already loaded
    selectedSymbol = sym;
    symSel.value = sym;
    chSym.textContent = sym;
    const ofSym = $('of-sym');
    if (ofSym) ofSym.value = sym;
    const ofSymDisp = document.getElementById('of-sym-display');
    if (ofSymDisp) ofSymDisp.textContent = sym.replace('.NS', '');
    const orderLtpEl = document.getElementById('order-ltp');
    const currentLtp = watchData[sym]?.price || 0;
    if (orderLtpEl && currentLtp) orderLtpEl.textContent = n(currentLtp);
    updateOrderBtn();

    // Reset chart
    resetChartData();

    // Watchlist active highlight
    document.querySelectorAll('.wl-row').forEach(r => {
        r.classList.toggle('active', r.dataset.sym === sym);
    });

    // ── FETCH historical candles for this symbol from DB ──
    showChartLoading(true);
    loadHistoricalCandles(sym).then(() => {
        showChartLoading(false);
        // If we already had in-memory ticks that are newer, replay them
        const buf = tickBuffers[sym] || [];
        if (buf.length > candleData.length) {
            resetChartData();
            const start = Math.max(0, buf.length - MAX_CANDLES * ticksPerCandle);
            for (let i = start; i < buf.length; i++) {
                pendingTicks.push(buf[i]);
                if (pendingTicks.length >= ticksPerCandle) flushCandle();
            }
            refreshOverlays();
        }
        chart.timeScale().fitContent();
    }).catch(() => { showChartLoading(false); });

    // Update LTP display from in-memory buffer
    const buf = tickBuffers[sym] || [];
    if (buf.length > 0) {
        const last = buf[buf.length - 1];
        chLtp.textContent = n(last.price);
    }
}

// ═══════════════════════════════════════════════════════════
//  TABS
// ═══════════════════════════════════════════════════════════
document.querySelectorAll('.tab-bar .tab').forEach(tab => {
    tab.addEventListener('click', () => {
        const parent = tab.closest('.bottom-panel');
        parent.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
        parent.querySelectorAll('.tab-body').forEach(b => b.classList.remove('active'));
        tab.classList.add('active');
        parent.querySelector('#tab-' + tab.dataset.tab).classList.add('active');
    });
});

// ═══════════════════════════════════════════════════════════
//  TIMEFRAME BUTTONS
// ═══════════════════════════════════════════════════════════
document.querySelectorAll('.tf-btn').forEach(btn => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.tf-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        ticksPerCandle = TF_MAP[btn.dataset.tf] || 1;

        // Rebuild chart from tick buffer with new aggregation
        resetChartData();
        const buf = tickBuffers[selectedSymbol] || [];
        const start = Math.max(0, buf.length - MAX_CANDLES * ticksPerCandle);
        for (let i = start; i < buf.length; i++) {
            pendingTicks.push(buf[i]);
            if (pendingTicks.length >= ticksPerCandle) flushCandle();
        }
        refreshOverlays();
        // Apply consistent bar spacing then fit content
        chart.timeScale().applyOptions({ barSpacing: 10, minBarSpacing: 5 });
        chart.timeScale().fitContent();
    });
});

// ═══════════════════════════════════════════════════════════
//  OVERLAY BUTTONS
// ═══════════════════════════════════════════════════════════
document.querySelectorAll('.ov-btn').forEach(btn => {
    btn.addEventListener('click', () => {
        btn.classList.toggle('active');
        overlays[btn.dataset.ov] = btn.classList.contains('active');

        // Volume visibility
        if (btn.dataset.ov === 'vol') {
            if (overlays.vol) volumeSeries.setData(volumeData);
            else volumeSeries.setData([]);
        }

        refreshOverlays();
    });
});

// ═══════════════════════════════════════════════════════════
//  HISTORICAL CANDLE FETCH  (from /api/candles — persistent DB)
// ═══════════════════════════════════════════════════════════
// Called ONCE on page load, BEFORE websocket connects.
// This ensures the chart shows historical data even after server restart.

async function loadHistoricalCandles(symbol) {
    showChartLoading(true);
    try {
        const res = await fetch(`${API}/api/candles?symbol=${encodeURIComponent(symbol)}&timeframe=tick&limit=500`);
        const data = await res.json();
        if (data.candles && data.candles.length > 0) {
            // Convert DB candles into tick-buffer format
            // c.timestamp is epoch seconds (UTC) from the backend
            const ticks = data.candles.map(c => ({
                symbol: c.symbol,
                price: c.close,
                open: c.open,
                high: c.high,
                low: c.low,
                close: c.close,
                volume: c.volume || 0,
                timestamp: new Date(c.timestamp * 1000).toISOString(),
            }));

            // Load into tick buffer (don't overwrite if websocket already has more)
            if (!tickBuffers[symbol] || tickBuffers[symbol].length < ticks.length) {
                tickBuffers[symbol] = ticks;
            }

            // Build chart from these candles
            resetChartData();
            const buf = tickBuffers[symbol] || [];
            const start = Math.max(0, buf.length - MAX_CANDLES * ticksPerCandle);
            for (let i = start; i < buf.length; i++) {
                pendingTicks.push(buf[i]);
                if (pendingTicks.length >= ticksPerCandle) flushCandle();
            }
            refreshOverlays();
            chart.timeScale().fitContent();

            // Update LTP display
            if (buf.length > 0) {
                const last = buf[buf.length - 1];
                chLtp.textContent = n(last.price);
            }

            historicalLoaded = true;
            console.log('[candles] Loaded', data.candles.length, 'historical candles for', symbol);
        }
    } catch (e) {
        console.warn('[candles] Failed to load historical candles:', e);
    } finally {
        showChartLoading(false);
    }
}

// Also load historical for all symbols on startup (for watchlist)
async function loadAllHistoricalCandles() {
    // Load selected symbol first (for chart), then others in background
    await loadHistoricalCandles(selectedSymbol);
    for (const sym of SYMBOLS) {
        if (sym === selectedSymbol) continue;
        // Fire and forget — just populates tick buffers for watchlist
        fetch(`${API}/api/candles?symbol=${encodeURIComponent(sym)}&timeframe=tick&limit=10`)
            .then(r => r.json())
            .then(data => {
                if (data.candles && data.candles.length > 0) {
                    const last = data.candles[data.candles.length - 1];
                    updateWatchPrice(sym, last.close);
                }
            })
            .catch(() => { });
    }
}

// ═══════════════════════════════════════════════════════════
//  WEBSOCKET  (connects AFTER historical candles are loaded)
// ═══════════════════════════════════════════════════════════
let socket;
let reconnectCount = 0;

function connectSocket() {
    // Guard: only create ONE socket connection
    if (socket && socket.connected) {
        console.log('[ws] Already connected, skipping duplicate connectSocket()');
        return;
    }
    if (socket) {
        // Socket exists but disconnected — reconnect it instead of creating new
        socket.connect();
        return;
    }

    socket = io({
        transports: ['websocket', 'polling'],
        reconnectionDelay: 1000,
        reconnectionDelayMax: 5000,
        reconnectionAttempts: Infinity,
        forceNew: false,       // reuse existing connection
    });

    socket.on('connect', () => {
        reconnectCount++;
        if (connBadge) connBadge.style.display = 'flex';
        connBadge.className = 'market-status connected';
        connBadge.innerHTML = '<div class="status-dot"></div><span>Connected</span>';
        const banner = document.getElementById('disconnect-banner');
        if (banner) banner.style.display = 'none';

        // Request state from server — but do NOT reset the chart.
        // The chart was already populated from /api/candles.
        // We only want position/pnl/status updates here.
        socket.emit('request_state');
    });

    socket.on('disconnect', () => {
        if (connBadge) connBadge.style.display = 'flex';
        connBadge.className = 'market-status disconnected';
        connBadge.innerHTML = '<div class="status-dot"></div><span>Offline</span>';
        const banner = document.getElementById('disconnect-banner');
        if (banner) banner.style.display = 'flex';
        // NOTE: We do NOT reset the chart here. The existing candle data
        // stays visible so the user doesn't lose context during a blip.
    });

    // ── Tick History (sent on connect / reconnect) ──
    // Only used to SUPPLEMENT the chart — never replaces data loaded
    // from /api/candles. This handles new ticks that arrived since
    // the page loaded.
    socket.on('tick_history', history => {
        for (const [sym, ticks] of Object.entries(history)) {
            if (!ticks || !ticks.length) continue;
            // Merge: only replace if server has MORE ticks than we have
            if (!tickBuffers[sym] || ticks.length > tickBuffers[sym].length) {
                tickBuffers[sym] = ticks;
            }
            if (!firstPrice[sym] && ticks.length > 0) {
                firstPrice[sym] = ticks[0].price;
            }
            const last = ticks[ticks.length - 1];
            updateWatchPrice(sym, last.price);
        }

        // Only rebuild chart if we haven't loaded historical yet,
        // or if the server has significantly more data
        const buf = tickBuffers[selectedSymbol] || [];
        if (buf.length > candleData.length + 5) {
            resetChartData();
            const start = Math.max(0, buf.length - MAX_CANDLES * ticksPerCandle);
            for (let i = start; i < buf.length; i++) {
                pendingTicks.push(buf[i]);
                if (pendingTicks.length >= ticksPerCandle) flushCandle();
            }
            refreshOverlays();
            chart.timeScale().fitContent();
        }

        if (buf.length > 0) {
            const last = buf[buf.length - 1];
            chLtp.textContent = n(last.price);
            tickCount = buf.length;
            stTicks.textContent = tickCount;
        }
        console.log('[tick_history] Merged', Object.keys(history).length, 'symbols');
    });

    // ── Tick ──
    socket.on('tick', tick => {
        tickCount++;
        const tickReceiveTime = Date.now();

        // Watchlist update for all symbols (with flash)
        const prevWlPrice = watchData[tick.symbol]?.price || 0;
        updateWatchPrice(tick.symbol, tick.price);
        flashWatchlistPrice(tick.symbol, tick.price, prevWlPrice);

        // Chart: only process for selected symbol
        processTick(tick);

        // Header LTP + OHLCV + latency
        if (tick.symbol === selectedSymbol) {
            const prevLtp = parseFloat(chLtp.textContent) || 0;
            chLtp.textContent = n(tick.price);

            // Update order panel LTP
            const orderLtpEl = document.getElementById('order-ltp');
            if (orderLtpEl) orderLtpEl.textContent = n(tick.price);

            // Price flash effect
            if (prevLtp > 0 && tick.price !== prevLtp) {
                const flashCls = tick.price > prevLtp ? 'flash-up' : 'flash-down';
                chLtp.classList.remove('flash-up', 'flash-down');
                void chLtp.offsetWidth;
                chLtp.classList.add(flashCls);
                chLtp.addEventListener('animationend', function () {
                    chLtp.classList.remove('flash-up', 'flash-down');
                }, { once: true });
            }

            // Change from first candle open
            if (candleData.length > 0) {
                const firstOpen = candleData[0].open;
                const chg = tick.price - firstOpen;
                const pct = firstOpen ? (chg / firstOpen * 100) : 0;
                chChg.textContent = (chg >= 0 ? '+' : '') + n(chg) + ' (' + n(pct, 2) + '%)';
                chChg.style.color = chg >= 0 ? 'var(--green)' : 'var(--red)';
            }

            // OHLCV header update
            updateChartOHLCV(tick);

            // Latency indicator
            updateLatency(tick, tickReceiveTime);

            stTicks.textContent = tickCount;
        }
    });

    // ── Order Update (single order — real-time from broker callback) ──
    socket.on('order_update', order => {
        console.log('[ws] order_update:', order.order_id?.substring(0, 8), order.status);
        upsertOrder(order);
        if (order.status === 'FILLED' || order.status === 'PARTIAL') addTrade(order);

        // Toast notifications for order status
        const sym = (order.symbol || '').replace('.NS', '');
        const side = order.side || '';
        if (order.status === 'FILLED') showToast(`${side} ${sym} × ${order.qty} filled @ ₹${n(order.avg_price || order.price)}`, 'success');
        else if (order.status === 'REJECTED') showToast(`${side} ${sym} order rejected`, 'error');
        else if (order.status === 'CANCELLED') showToast(`${side} ${sym} order cancelled`, 'warning');
    });

    // ── Orders Snapshot (full list — from request_state on connect/refresh) ──
    socket.on('orders_snapshot', data => {
        if (data && data.orders) {
            data.orders.forEach(o => {
                upsertOrder(o, true);   // bulk — skip per-order render
                // Populate trade log with filled orders from snapshot
                if (o.status === 'FILLED' || o.status === 'PARTIAL') addTrade(o);
            });
            sortOrderList();
            renderOrders();
        }
    });

    // ── Position (scoped to logged-in user's account) ──
    socket.on('position_update', data => {
        if (currentUser?.account_id && data.account_id && data.account_id !== currentUser.account_id) return;
        renderPositions(data.positions);
    });

    // ── PnL (throttled) ──
    // NOTE: Do NOT block based on engineState here.
    // The backend already stops periodic PnL broadcasts when engine is stopped.
    // The only PnL we receive when stopped is from request_state (initial load),
    // which must always be accepted to show correct values after page refresh.
    socket.on('pnl_update', pnl => {
        // Ignore PnL updates from other users' accounts
        if (currentUser?.account_id && pnl.account_id && pnl.account_id !== currentUser.account_id) return;
        const now = Date.now();
        if (now - lastPnlTs < PNL_THROTTLE) return;
        lastPnlTs = now;
        const tot = pnl.total_pnl || 0;
        pnlTotal.textContent = formatINR(tot);
        pnlTotal.style.color = pnlColor(tot);
        pnlReal.textContent = formatINR(pnl.realised_pnl || 0);
        pnlReal.style.color = pnlColor(pnl.realised_pnl || 0);
        pnlUnreal.textContent = formatINR(pnl.unrealised_pnl || 0);
        pnlUnreal.style.color = pnlColor(pnl.unrealised_pnl || 0);
        pnlCap.textContent = formatINR(pnl.capital || 0);
        pnlTrades.textContent = pnl.trade_count || orderList.filter(o => o.status === 'FILLED').length;
        // Update topbar equity chip on every PnL update
        const topEq = document.getElementById('topbar-equity');
        if (topEq) {
            topEq.textContent = formatINR(pnl.equity || pnl.capital || 0);
            topEq.style.color = tot >= 0 ? 'var(--green)' : 'var(--red)';
        }
    });

    // ── Signal ──
    socket.on('signal', sig => {
        signalCount++;
        stSignals.textContent = signalCount;
        addSignalRow(sig);

        // Also put a marker on the chart
        if (sig.symbol === selectedSymbol && candleData.length > 0) {
            const last = candleData[candleData.length - 1];
            const isBuy = sig.side === 'BUY' || sig.action === 'BUY';
            chartMarkers.push({
                time: last.time,
                position: isBuy ? 'belowBar' : 'aboveBar',
                color: isBuy ? '#0ecb81' : '#f6465d',
                shape: isBuy ? 'arrowUp' : 'arrowDown',
                text: (sig.side || sig.action || '') + ' ' + n(sig.price || 0, 0),
            });
            chartMarkers.sort((a, b) => a.time - b.time);
            candleSeries.setMarkers(chartMarkers);
        }
    });

    // ── Status ──
    socket.on('status', st => {
        engineState = st.state || (st.running ? 'RUNNING' : 'IDLE');
        // Update both badges
        let badgeText = 'Idle', badgeClass = 'badge-idle';
        if (engineState === 'RUNNING') { badgeText = 'Running'; badgeClass = 'badge-run'; }
        else if (engineState === 'STOPPED') { badgeText = 'Stopped'; badgeClass = 'badge-off'; }
        else if (engineState === 'PAUSED') { badgeText = 'Paused'; badgeClass = 'badge-idle'; }

        if (engBadge) { engBadge.className = 'engine-badge ' + badgeClass; engBadge.textContent = badgeText; }
        if (engineStatusBadge) { engineStatusBadge.className = 'engine-status-pill ' + badgeClass; engineStatusBadge.textContent = '● ' + badgeText; }

        if (st.strategy) stName.textContent = st.strategy;
        stMl.textContent = st.use_ml ? 'ON' : 'OFF';
        stMl.style.color = st.use_ml ? 'var(--green)' : 'var(--text2)';
        updateEngineButtons(engineState);
    });
    // ═══════════════════════════════════════════════════════════
    //  CHART TOOLS SIDEBAR BUTTONS
    // ═══════════════════════════════════════════════════════════
    const toolBtns = [
        { id: 'tool-crosshair', action: () => chart.applyOptions({ crosshair: { mode: LightweightCharts.CrosshairMode.Normal } }) },
        {
            id: 'tool-zoom-in', action: () => {
                const cur = chart.timeScale().options().barSpacing || 10;
                chart.timeScale().applyOptions({ barSpacing: Math.min(cur + 3, 50) });
            }
        },
        {
            id: 'tool-zoom-out', action: () => {
                const cur = chart.timeScale().options().barSpacing || 10;
                chart.timeScale().applyOptions({ barSpacing: Math.max(cur - 3, 2) });
            }
        },
        { id: 'tool-reset', action: () => chart.timeScale().fitContent() },
        { id: 'tool-fit', action: () => chart.timeScale().fitContent() },
        {
            id: 'tool-screenshot', action: () => {
                try {
                    const canvas = chartEl.querySelector('canvas');
                    if (!canvas) return;
                    const link = document.createElement('a');
                    link.download = 'alphasync-' + selectedSymbol.replace('.NS', '') + '-' + Date.now() + '.png';
                    link.href = canvas.toDataURL('image/png');
                    link.click();
                    showToast('Chart saved', 'success');
                } catch (e) { showToast('Screenshot failed', 'error'); }
            }
        },
        {
            id: 'tool-fullscreen', action: () => {
                const panel = document.querySelector('.chart-panel');
                if (!panel) return;
                if (!document.fullscreenElement) {
                    panel.requestFullscreen().catch(() => { });
                } else {
                    document.exitFullscreen().catch(() => { });
                }
            }
        },
    ];
    toolBtns.forEach(({ id, action }) => {
        const btn = document.getElementById(id);
        if (btn) {
            btn.addEventListener('click', () => {
                // Only toggle active state on mode buttons (not action buttons)
                if (id === 'tool-crosshair') {
                    toolBtns.forEach(({ id: tid }) => {
                        const b = document.getElementById(tid);
                        if (b) b.classList.remove('active');
                    });
                    btn.classList.add('active');
                }
                action();
            });
        }
    });
}

// ═══════════════════════════════════════════════════════════
//  ORDERS TABLE  (with pagination)
// ═══════════════════════════════════════════════════════════
function upsertOrder(order, skipRender) {
    const idx = orderList.findIndex(o => o.order_id === order.order_id);
    if (idx >= 0) orderList[idx] = order;
    else { orderList.unshift(order); if (orderList.length > MAX_ORDERS) orderList.pop(); }
    if (!skipRender) renderOrders();
}

// Sort order list so newest (by updated_at/created_at) appear first
function sortOrderList() {
    orderList.sort((a, b) => {
        const ta = new Date(a.updated_at || a.created_at || 0).getTime();
        const tb = new Date(b.updated_at || b.created_at || 0).getTime();
        return tb - ta;  // descending — newest first
    });
}

function renderOrders() {
    if (!orderList.length) {
        orderBody.innerHTML = '<tr><td colspan="10" class="empty">No orders yet</td></tr>';
        cntOrders.textContent = '0';
        renderOrderPagination();
        return;
    }
    cntOrders.textContent = orderList.length;

    // Pagination: show only ORDERS_PAGE_SIZE rows at a time
    const start = ordersPage * ORDERS_PAGE_SIZE;
    const end = Math.min(start + ORDERS_PAGE_SIZE, orderList.length);
    const pageOrders = orderList.slice(start, end);

    let h = '';
    for (const o of pageOrders) {
        const canC = o.status === 'NEW' || o.status === 'ACK' || o.status === 'PARTIAL';
        // Child order indicator tag
        const triggerTag = o.trigger_type
            ? `<span class="order-tag tag-${o.trigger_type.toLowerCase()}">${o.trigger_type}</span> `
            : '';
        const strategyLabel = triggerTag + (o.strategy || 'manual');
        h += `<tr>
            <td>${shortTime(o.updated_at || o.created_at)}</td>
            <td>${o.symbol}</td>
            <td class="${sideClass(o.side)}">${o.side}</td>
            <td>${o.order_type || 'MKT'}</td>
            <td>${o.qty}</td>
            <td>${n(o.avg_price || o.price || 0)}</td>
            <td>${o.filled_qty || 0}/${o.qty}</td>
            <td class="${statusClass(o.status)}">${o.status}</td>
            <td>${strategyLabel}</td>
            <td>${canC ? '<button class="cancel-btn" onclick="cancelOrder(\'' + o.order_id + '\')">Cancel</button>' : ''}</td>
        </tr>`;
    }
    orderBody.innerHTML = h;
    renderOrderPagination();
}

function renderOrderPagination() {
    // Create or update pagination controls below the orders table
    let pagEl = document.getElementById('orders-pagination');
    const totalPages = Math.max(1, Math.ceil(orderList.length / ORDERS_PAGE_SIZE));

    if (!pagEl) {
        const tabOrders = document.getElementById('tab-orders');
        if (!tabOrders) return;
        pagEl = document.createElement('div');
        pagEl.id = 'orders-pagination';
        pagEl.className = 'pagination-bar';
        tabOrders.appendChild(pagEl);
    }

    if (totalPages <= 1) {
        pagEl.innerHTML = '';
        return;
    }

    let h = '<button class="pg-btn" onclick="changeOrdersPage(-1)"' + (ordersPage === 0 ? ' disabled' : '') + '>&laquo; Prev</button>';
    h += `<span class="pg-info">Page ${ordersPage + 1} of ${totalPages}</span>`;
    h += '<button class="pg-btn" onclick="changeOrdersPage(1)"' + (ordersPage >= totalPages - 1 ? ' disabled' : '') + '>Next &raquo;</button>';
    pagEl.innerHTML = h;
}

window.changeOrdersPage = function (delta) {
    const totalPages = Math.ceil(orderList.length / ORDERS_PAGE_SIZE);
    ordersPage = Math.max(0, Math.min(ordersPage + delta, totalPages - 1));
    renderOrders();
};

window.cancelOrder = async function (id) {
    try {
        const res = await authFetch('/api/cancel-order', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ order_id: id }),
        });
        const d = await res.json();
        if (res.ok && d.order) {
            upsertOrder(d.order);
            showToast('Order cancelled', 'warning');
        } else {
            showToast(d.error || 'Cancel failed', 'error');
        }
    } catch (e) {
        console.error('Cancel fail', e);
        showToast('Network error cancelling order', 'error');
    }
};

// ═══════════════════════════════════════════════════════════
//  POSITIONS TABLE
// ═══════════════════════════════════════════════════════════
function renderPositions(positions) {
    // Store in cache for order form indication
    positionsCache = positions || {};
    updateOrderBtn();  // refresh button label with open/close indication

    if (!positions || !Object.keys(positions).length) {
        posBody.innerHTML = '<tr><td colspan="8" class="empty">No open positions</td></tr>';
        cntPos.textContent = '0'; return;
    }
    let cnt = 0, h = '';
    for (const [sym, pos] of Object.entries(positions)) {
        if (pos.qty === 0) continue;
        cnt++;
        // Use position's current_price, fall back to watchlist LTP if unavailable
        let ltp = pos.current_price || 0;
        if (ltp <= 0 && watchData[sym] && watchData[sym].price > 0) {
            ltp = watchData[sym].price;
        }
        // Prefer backend-computed PnL; fall back to inline calc only if absent
        let pnl, pct;
        if (typeof pos.unrealised_pnl === 'number') {
            pnl = pos.unrealised_pnl;
            pct = typeof pos.pnl_pct === 'number' ? pos.pnl_pct : ((pos.avg_price && ltp > 0) ? ((pos.side === 'BUY' ? ltp - pos.avg_price : pos.avg_price - ltp) / pos.avg_price * 100) : 0);
        } else {
            const diff = pos.side === 'BUY' ? ltp - pos.avg_price : pos.avg_price - ltp;
            pnl = ltp > 0 ? diff * pos.qty : 0;
            pct = (pos.avg_price && ltp > 0) ? (diff / pos.avg_price * 100) : 0;
        }
        h += `<tr>
            <td>${sym}</td>
            <td class="${sideClass(pos.side)}">${pos.side}</td>
            <td>${pos.qty}</td>
            <td>${n(pos.avg_price)}</td>
            <td>${ltp > 0 ? n(ltp) : '—'}</td>
            <td style="color:${pnlColor(pnl)}">${ltp > 0 ? formatINR(pnl) : '—'}</td>
            <td style="color:${pnlColor(pnl)}">${ltp > 0 ? (pct >= 0 ? '+' : '') + n(pct) + '%' : '—'}</td>
            <td><button class="close-btn" onclick="closePos('${sym}','${pos.side}',${pos.qty})">Close</button></td>
        </tr>`;
    }
    cntPos.textContent = cnt;
    posBody.innerHTML = h || '<tr><td colspan="8" class="empty">No open positions</td></tr>';
}

window.closePos = async function (sym, side, qty) {
    const cs = side === 'BUY' ? 'SELL' : 'BUY';
    const ltp = (watchData[sym] && watchData[sym].price) || 0;
    if (ltp <= 0) {
        showToast('Cannot close — no market price available for ' + sym.replace('.NS', ''), 'error');
        return;
    }
    try {
        const res = await authFetch('/api/place-order', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ symbol: sym, side: cs, qty, price: ltp, order_type: 'MARKET' }),
        });
        const d = await res.json();
        if (res.ok) {
            showToast('Closing ' + sym.replace('.NS', '') + ' — order placed', 'success');
            if (d.order) upsertOrder(d.order);
        } else {
            showToast(d.error || 'Close order failed', 'error');
        }
    } catch (e) {
        console.error('Close fail', e);
        showToast('Network error closing position', 'error');
    }
};

// ═══════════════════════════════════════════════════════════
//  TRADE LOG
// ═══════════════════════════════════════════════════════════
function addTrade(order) {
    // Dedup by order_id (trades from both /api/trades and order_update events)
    const id = order.order_id || order.trade_id || '';
    if (id && tradeList.find(t => (t.order_id || t.trade_id) === id)) return;
    tradeList.unshift(order);
    if (tradeList.length > MAX_TRADES) tradeList.pop();
    renderTrades();
}
function renderTrades() {
    if (!tradeList.length) {
        tradesBody.innerHTML = '<tr><td colspan="6" class="empty">No trades yet</td></tr>'; return;
    }
    let h = '';
    for (const t of tradeList) {
        const time = t.updated_at || t.timestamp || '';
        const lastCol = t.strategy ? t.strategy : (t.pnl !== undefined ? formatINR(t.pnl || 0) : 'manual');
        h += `<tr>
            <td>${shortTime(time)}</td>
            <td>${t.symbol}</td>
            <td class="${sideClass(t.side)}">${t.side}</td>
            <td>${t.filled_qty || t.qty}</td>
            <td>${n(t.avg_price || t.price || 0)}</td>
            <td>${lastCol}</td>
        </tr>`;
    }
    tradesBody.innerHTML = h;
}

// ═══════════════════════════════════════════════════════════
//  SIGNAL LOG
// ═══════════════════════════════════════════════════════════
function addSignalRow(sig) {
    const empty = signalLog.querySelector('.empty');
    if (empty) empty.remove();
    const row = document.createElement('div');
    row.className = 'sig-row signal-entry';
    row.style.cursor = 'pointer';
    row.addEventListener('click', () => {
        if (sig.symbol && sig.symbol !== selectedSymbol) selectSymbol(sig.symbol);
        if (chart) chart.timeScale().scrollToRealTime();
    });
    const dir = sig.side || sig.action || '—';
    row.innerHTML = `
        <span class="sig-time">${shortTime(sig.timestamp || new Date().toISOString())}</span>
        <span class="sig-sym">${sig.symbol || '—'}</span>
        <span class="sig-dir ${dir === 'BUY' ? 'side-buy' : 'side-sell'}">${dir}</span>
        <span class="sig-price">${n(sig.price || 0)}</span>
        <span class="sig-strat">${sig.strategy || '—'}</span>`;
    // UPGRADE-007: click signal row to jump to that symbol on the chart
    row.style.cursor = 'pointer';
    row.addEventListener('click', () => {
        if (sig.symbol && sig.symbol !== selectedSymbol) selectSymbol(sig.symbol);
        if (typeof chart !== 'undefined' && chart) {
            setTimeout(() => chart.timeScale().scrollToRealTime(), 150);
        }
    });
    signalLog.prepend(row);
    while (signalLog.children.length > MAX_SIGNALS) signalLog.lastChild.remove();
}

// ═══════════════════════════════════════════════════════════
//  CONTROLS
// ═══════════════════════════════════════════════════════════
symSel.addEventListener('change', () => selectSymbol(symSel.value));

btnStart.addEventListener('click', () => {
    socket.emit('control', { action: 'start', strategy: stratSel.value });
});

btnStop.addEventListener('click', () => {
    socket.emit('control', { action: 'stop' });
});

stratSel.addEventListener('change', () => {
    socket.emit('control', { action: 'set_strategy', strategy: stratSel.value });
    stName.textContent = stratSel.options[stratSel.selectedIndex].text;
});

mlToggle.addEventListener('change', () => {
    socket.emit('control', { action: 'toggle_ml', use_ml: mlToggle.checked });
    stMl.textContent = mlToggle.checked ? 'ON' : 'OFF';
    stMl.style.color = mlToggle.checked ? 'var(--green)' : 'var(--text2)';
});

// ═══════════════════════════════════════════════════════════
//  ORDER FORM
// ═══════════════════════════════════════════════════════════
document.querySelectorAll('.os-tab').forEach(tab => {
    tab.addEventListener('click', () => {
        document.querySelectorAll('.os-tab').forEach(t => t.classList.remove('active'));
        tab.classList.add('active');
        selectedSide = tab.dataset.side;
        updateOrderBtn();
    });
});

$('of-type').addEventListener('change', function () {
    const row = $('of-limit-row');
    if (this.value === 'LIMIT') row.classList.add('show');
    else row.classList.remove('show');
});

// Live estimated order value updater
function updateEstOrderValue() {
    const el = document.getElementById('order-est-value');
    if (!el) return;
    const qty = parseInt($('of-qty')?.value || 0, 10);
    const sym = $('of-sym')?.value || selectedSymbol;
    const ltp = watchData[sym]?.price || parseFloat($('of-price')?.value) || 0;
    const val = qty * ltp;
    el.textContent = val > 0 ? 'Est. Value: ' + formatINR(val) : '';
}

// Qty preset buttons
document.querySelectorAll('.qty-btn').forEach(btn => {
    btn.addEventListener('click', () => {
        const qtyInput = $('of-qty');
        if (qtyInput) qtyInput.value = btn.dataset.qty;
        updateEstOrderValue();
    });
});
const qtyInput = $('of-qty');
if (qtyInput) qtyInput.addEventListener('input', updateEstOrderValue);

// Order type buttons (sync with hidden select)
document.querySelectorAll('.order-type-btn').forEach(btn => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.order-type-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        const typeSelect = $('of-type');
        if (typeSelect) {
            typeSelect.value = btn.dataset.type;
            typeSelect.dispatchEvent(new Event('change'));
        }
    });
});

function updateOrderBtn() {
    const btn = $('btn-order');
    if (!btn) return;
    const ofSym = $('of-sym');
    const sym = ofSym ? ofSym.value : '';
    const shortSym = sym.replace('.NS', '');

    // Determine if this order would OPEN, CLOSE, or ADD to position
    let action = 'OPEN';
    const pos = positionsCache[sym];
    if (pos && pos.qty > 0) {
        if (pos.side === selectedSide) {
            action = 'ADD';   // same side = adding to position
        } else {
            action = 'CLOSE'; // opposite side = closing position
        }
    }

    btn.textContent = `${selectedSide} ${shortSym} (${action})`;
    btn.className = 'submit-btn ' + (selectedSide === 'BUY' ? 'buy' : 'sell');
}

const ofSymEl = $('of-sym');
if (ofSymEl) ofSymEl.addEventListener('input', updateOrderBtn);

$('btn-order').addEventListener('click', async () => {
    const sym = $('of-sym').value;
    const type = $('of-type').value;
    const qty = parseInt($('of-qty').value, 10);
    let price = parseFloat($('of-price').value) || 0;
    // For MARKET orders, send the current LTP so the backend doesn't reject with "No market price"
    if (type === 'MARKET' && price <= 0 && watchData[sym] && watchData[sym].price > 0) {
        price = watchData[sym].price;
    }
    const msg = $('ord-msg');

    if (!sym || !qty || qty < 1) { msg.textContent = 'Fill all fields'; msg.style.color = 'var(--red)'; return; }

    // Show confirmation modal
    const sl = parseFloat($('of-sl')?.value) || 0;
    const tp = parseFloat($('of-tp')?.value) || 0;
    const shortSym = sym.replace('.NS', '');
    const orderValue = (price * qty).toLocaleString('en-IN', { maximumFractionDigits: 0 });

    const confirmBody = document.getElementById('confirm-body');
    confirmBody.innerHTML = `
        <div class="order-summary">
            <div class="summary-item"><span class="summary-label">Symbol</span><span class="summary-value">${shortSym}</span></div>
            <div class="summary-item"><span class="summary-label">Side</span><span class="summary-value ${selectedSide.toLowerCase()}">${selectedSide}</span></div>
            <div class="summary-item"><span class="summary-label">Quantity</span><span class="summary-value">${qty}</span></div>
            <div class="summary-item"><span class="summary-label">Price</span><span class="summary-value">₹${price.toFixed(2)}</span></div>
            <div class="summary-item"><span class="summary-label">Type</span><span class="summary-value">${type}</span></div>
            <div class="summary-item"><span class="summary-label">SL / TP</span><span class="summary-value">${sl > 0 ? '₹' + sl.toFixed(0) : '—'} / ${tp > 0 ? tp.toFixed(1) + '%' : '—'}</span></div>
        </div>
        <div class="order-total"><span>Estimated Value</span><span>₹${orderValue}</span></div>
    `;

    const modal = document.getElementById('confirm-modal');
    modal.style.display = 'flex';

    // Wait for confirmation
    const confirmed = await new Promise(resolve => {
        const onConfirm = () => { cleanup(); resolve(true); };
        const onCancel = () => { cleanup(); resolve(false); };
        const cleanup = () => {
            document.getElementById('modal-confirm').removeEventListener('click', onConfirm);
            document.getElementById('modal-cancel').removeEventListener('click', onCancel);
            document.getElementById('modal-close').removeEventListener('click', onCancel);
            modal.style.display = 'none';
        };
        document.getElementById('modal-confirm').addEventListener('click', onConfirm);
        document.getElementById('modal-cancel').addEventListener('click', onCancel);
        document.getElementById('modal-close').addEventListener('click', onCancel);
    });

    if (!confirmed) return;

    try {
        const res = await authFetch('/api/place-order', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(Object.assign({ symbol: sym, side: selectedSide, qty, price, order_type: type },
                sl > 0 ? { stop_loss: sl } : {},
                tp > 0 ? { target_pct: tp } : {})),
        });
        const d = await res.json();
        if (res.ok) {
            msg.textContent = 'Placed: ' + (d.order?.order_id || '').substring(0, 8);
            msg.style.color = 'var(--green)';
            if (d.order) upsertOrder(d.order);
            showToast(`${selectedSide} ${qty} ${shortSym} order placed`, 'success');
        } else {
            msg.textContent = d.error || 'Failed'; msg.style.color = 'var(--red)';
            showToast(d.error || 'Order failed', 'error');
        }
    } catch (e) {
        msg.textContent = 'Network error'; msg.style.color = 'var(--red)';
    }
    setTimeout(() => { msg.textContent = ''; }, 4000);
});

// ═══════════════════════════════════════════════════════════
//  AUTH  (login / register / guest)
// ═══════════════════════════════════════════════════════════
let currentUser = null;   // { username, account_id } or null

function showAuth() {
    const ov = document.getElementById('auth-overlay');
    if (ov) ov.style.display = 'flex';
    // Reset OTP setup state
    const otpSetup = document.getElementById('otp-setup');
    if (otpSetup) otpSetup.style.display = 'none';
    const otpSection = document.getElementById('otp-section');
    if (otpSection) otpSection.style.display = 'none';
    const tabBar = document.getElementById('auth-tab-bar');
    if (tabBar) tabBar.style.display = '';
    const loginForm = document.getElementById('login-form');
    if (loginForm) loginForm.style.display = 'flex';
    const regForm = document.getElementById('register-form');
    if (regForm) regForm.style.display = 'none';
    const authMsg = document.getElementById('auth-msg');
    if (authMsg) authMsg.textContent = '';
}
function hideAuth() {
    const ov = document.getElementById('auth-overlay');
    if (ov) ov.style.display = 'none';
}
function showUserInfo(username) {
    const el = document.getElementById('user-info');
    const nm = document.getElementById('user-name');
    const sbUser = document.getElementById('sb-user');
    const avatar = document.getElementById('user-avatar');
    const menuName = document.getElementById('user-menu-name');
    if (el) el.style.display = 'inline-flex';
    if (nm) nm.textContent = username || '';
    if (sbUser) sbUser.textContent = username || '';
    if (avatar && username) avatar.textContent = username[0].toUpperCase();
    if (menuName && username) menuName.textContent = username;
}

// Auth tab switching
document.querySelectorAll('.auth-tab').forEach(tab => {
    tab.addEventListener('click', () => {
        document.querySelectorAll('.auth-tab').forEach(t => t.classList.remove('active'));
        tab.classList.add('active');
        const isLogin = tab.dataset.auth === 'login';
        document.getElementById('login-form').style.display = isLogin ? 'flex' : 'none';
        document.getElementById('register-form').style.display = isLogin ? 'none' : 'flex';
        document.getElementById('auth-msg').textContent = '';
    });
});

// Login form
document.getElementById('login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const msg = document.getElementById('auth-msg');
    const username = document.getElementById('login-user').value.trim();
    const password = document.getElementById('login-pass').value;
    const otpInput = document.getElementById('login-otp');
    const otpCode = otpInput ? otpInput.value.trim() : '';
    if (!username || !password) { msg.textContent = 'Fill all fields'; msg.style.color = 'var(--red)'; return; }
    try {
        const payload = { username, password };
        if (otpCode) payload.otp_code = otpCode;
        const res = await fetch(API + '/auth/login', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const d = await res.json();
        if (res.ok) {
            // Store JWT token
            if (d.token) localStorage.setItem('jwt_token', d.token);
            currentUser = { username: d.user?.username || d.username || username, account_id: d.account?.id || d.account_id || '' };
            document.getElementById('otp-section').style.display = 'none';
            hideAuth();
            showUserInfo(currentUser.username);
            startApp();
        } else if (d.requires_otp) {
            // Show OTP input
            document.getElementById('otp-section').style.display = 'block';
            msg.textContent = 'Enter the 6-digit code from your authenticator app';
            msg.style.color = 'var(--accent, #3b82f6)';
            if (otpInput) otpInput.focus();
        } else {
            msg.textContent = d.error || 'Login failed'; msg.style.color = 'var(--red)';
        }
    } catch (err) {
        msg.textContent = 'Network error'; msg.style.color = 'var(--red)';
    }
});

// Register form
document.getElementById('register-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const msg = document.getElementById('auth-msg');
    const username = document.getElementById('reg-user').value.trim();
    const password = document.getElementById('reg-pass').value;
    if (!username || !password) { msg.textContent = 'Fill all fields'; msg.style.color = 'var(--red)'; return; }
    if (password.length < 4) { msg.textContent = 'Password min 4 chars'; msg.style.color = 'var(--red)'; return; }
    try {
        const res = await fetch(API + '/auth/register', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ username, password }),
        });
        const d = await res.json();
        if (res.ok) {
            // Store user context for OTP verification
            window._pendingUserId = d.user?.id || '';
            window._pendingUsername = d.user?.username || username;
            window._pendingAccountId = d.account?.id || '';

            // Show QR code for 2FA setup
            if (d.qr_code || d.requires_otp_setup) {
                document.getElementById('register-form').style.display = 'none';
                document.getElementById('auth-tab-bar').style.display = 'none';
                const otpSetup = document.getElementById('otp-setup');
                otpSetup.style.display = 'block';

                if (d.qr_code) {
                    const qrContainer = document.getElementById('qr-code-container');
                    qrContainer.innerHTML = '<img src="data:image/png;base64,' + d.qr_code + '" alt="QR Code">';
                }
                msg.textContent = '';
            } else {
                // No 2FA — proceed directly
                if (d.token) localStorage.setItem('jwt_token', d.token);
                currentUser = { username: d.user?.username || username, account_id: d.account?.id || '' };
                hideAuth();
                showUserInfo(currentUser.username);
                startApp();
            }
        } else {
            msg.textContent = d.error || 'Registration failed'; msg.style.color = 'var(--red)';
        }
    } catch (err) {
        msg.textContent = 'Network error'; msg.style.color = 'var(--red)';
    }
});

// OTP Verification after registration
document.getElementById('btn-verify-otp').addEventListener('click', async () => {
    const msg = document.getElementById('auth-msg');
    const otpCode = document.getElementById('setup-otp-code').value.trim();
    const userId = window._pendingUserId;
    if (!otpCode || otpCode.length !== 6) { msg.textContent = 'Enter a valid 6-digit OTP'; msg.style.color = 'var(--red)'; return; }
    try {
        const res = await fetch(API + '/auth/verify-otp', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId, otp_code: otpCode }),
        });
        const d = await res.json();
        if (res.ok) {
            if (d.token) localStorage.setItem('jwt_token', d.token);
            currentUser = { username: window._pendingUsername || '', account_id: window._pendingAccountId || '' };
            hideAuth();
            showUserInfo(currentUser.username);
            startApp();
            showToast('Two-factor authentication enabled!', 'success');
        } else {
            msg.textContent = d.error || 'Invalid OTP code'; msg.style.color = 'var(--red)';
        }
    } catch (err) {
        msg.textContent = 'Network error'; msg.style.color = 'var(--red)';
    }
});

// Guest access removed — login required

// Logout
document.getElementById('btn-logout').addEventListener('click', async () => {
    try { await fetch(API + '/auth/logout', { method: 'POST' }); } catch (e) { }
    localStorage.removeItem('jwt_token');
    currentUser = null;
    document.getElementById('user-info').style.display = 'none';
    // Stop risk poller
    if (riskPollInterval) { clearInterval(riskPollInterval); riskPollInterval = null; }
    // Disconnect socket and reset app state so re-login is clean
    if (socket) { socket.disconnect(); socket = null; }
    appStarted = false;
    orderList = []; tradeList = []; signalCount = 0; tickCount = 0;
    showAuth();
});

// Check if already logged in (JWT or session cookie)
async function checkAuth() {
    try {
        const res = await authFetch('/auth/me');
        if (res.ok) {
            const d = await res.json();
            if (d.logged_in) {
                currentUser = { username: d.username, account_id: d.account_id };
                hideAuth();
                showUserInfo(d.username);
                return true;
            }
        }
    } catch (e) { }
    return false;
}

// ═══════════════════════════════════════════════════════════
//  SERVER CLOCK  (IST time from /api/clock)
// ═══════════════════════════════════════════════════════════
async function fetchServerClock() {
    try {
        const res = await fetch(API + '/api/clock');
        if (res.ok) {
            const d = await res.json();
            if (d.ist_time) {
                clock.textContent = d.ist_time;
                clock._serverUpdated = true;
                // Reset flag after 6s so client fallback resumes if server stops responding
                clearTimeout(clock._resetTimer);
                clock._resetTimer = setTimeout(() => { clock._serverUpdated = false; }, 6000);
            }
        }
    } catch (e) { clock._serverUpdated = false; }
}
// Update IST clock from server every 5s (client clock as fallback)
setInterval(fetchServerClock, 5000);

// ═══════════════════════════════════════════════════════════
//  LOAD EXISTING DATA + FAKE INDICES  (mode-aware)
// ═══════════════════════════════════════════════════════════
async function loadExisting() {
    try {
        const res = await authFetch('/api/orders?limit=50&offset=0');
        const d = await res.json();
        if (d.orders) {
            d.orders.forEach(o => upsertOrder(o, true));  // bulk load — skip per-order render
            sortOrderList();   // ensure newest orders on page 1
            renderOrders();
            // Also populate trade log with filled orders
            d.orders.filter(o => o.status === 'FILLED' || o.status === 'PARTIAL')
                .forEach(o => addTrade(o));
        }
    } catch (e) { }
    // Also fetch trades from dedicated endpoint
    try {
        const res = await authFetch('/api/trades?limit=100');
        const d = await res.json();
        if (d.trades && d.trades.length) {
            d.trades.forEach(t => addTrade(t));
        }
    } catch (e) { }
}

// ── Data Source Debug Panel ──
async function loadDataSourceInfo() {
    try {
        const res = await fetch(API + '/api/datasource');
        if (!res.ok) return;
        const d = await res.json();
        const body = document.getElementById('datasource-body');
        const modeEl = document.getElementById('ds-mode');
        if (!body) return;

        if (modeEl) modeEl.textContent = 'Mode: ' + (d.mode || '?').toUpperCase();

        const syms = d.symbols || {};
        if (!Object.keys(syms).length) {
            body.innerHTML = '<tr><td colspan="5" class="empty">No symbols configured</td></tr>';
            return;
        }

        let h = '';
        for (const [sym, info] of Object.entries(syms)) {
            const srcClass = (info.source || '').includes('Yahoo') ? 'side-buy' : 'side-sell';
            h += `<tr>
                <td>${sym}</td>
                <td class="${srcClass}">${info.source || '?'}</td>
                <td>${info.rows || 0}</td>
                <td style="font-size:.72rem">${info.date_range || '—'}</td>
                <td>${info.csv_exists ? '✓' : '✗'}</td>
            </tr>`;
        }
        body.innerHTML = h;
    } catch (e) { console.debug('datasource load error', e); }
}

// Fake market indices — ONLY shown in demo mode.
// In paper/live mode these should come from real data feeds.
function initTickerTape() {
    const wrapper = document.getElementById('ticker-wrapper');
    if (!wrapper) return null;
    const items = [
        { key: 'NIFTY', label: 'NIFTY 50', price: 25800, base: 25800 },
        { key: 'SENSEX', label: 'SENSEX', price: 83800, base: 83800 },
        { key: 'BANKNIFTY', label: 'BANK NIFTY', price: 60700, base: 60700 },
    ];
    SYMBOLS.forEach(s => {
        const short = s.replace('.NS', '');
        items.push({ key: short, label: short, price: 0, base: 0 });
    });
    function renderItems() {
        return items.map(item => {
            const chg = item.base ? ((item.price - item.base) / item.base * 100) : 0;
            const cls = chg >= 0 ? 'positive' : 'negative';
            const sign = chg >= 0 ? '+' : '';
            const priceStr = item.price ? Math.round(item.price).toLocaleString('en-IN') : '—';
            return '<div class="ticker-item" data-ticker="' + item.key + '">'
                + '<span class="ticker-symbol">' + item.label + '</span>'
                + '<span class="ticker-price">' + priceStr + '</span>'
                + '<span class="ticker-change ' + cls + '">' + sign + chg.toFixed(2) + '%</span>'
                + '</div>';
        }).join('');
    }
    const html = renderItems();
    wrapper.innerHTML = html + html; // duplicate for seamless scroll
    return items;
}

function fakeIndices() {
    tickerItems = initTickerTape();
    if (!tickerItems) return;
    function tick() {
        for (let i = 0; i < 3; i++) {
            const item = tickerItems[i];
            item.price += (Math.random() - 0.48) * 30;
            const chg = ((item.price - item.base) / item.base * 100);
            const sign = chg >= 0 ? '+' : '';
            const cls = chg >= 0 ? 'positive' : 'negative';
            document.querySelectorAll('[data-ticker="' + item.key + '"]').forEach(el => {
                const priceEl = el.querySelector('.ticker-price');
                const changeEl = el.querySelector('.ticker-change');
                if (priceEl) priceEl.textContent = Math.round(item.price).toLocaleString('en-IN');
                if (changeEl) {
                    changeEl.textContent = sign + chg.toFixed(2) + '%';
                    changeEl.className = 'ticker-change ' + cls;
                }
            });
        }
    }
    tick();
    setInterval(tick, 4000);
}

// Detect mode from status endpoint
async function detectMode() {
    try {
        const res = await fetch(API + '/api/status');
        const st = await res.json();
        return st.mode || 'demo';
    } catch (e) {
        return 'demo';
    }
}

// ═══════════════════════════════════════════════════════════
//  INIT  —  Auth check → Historical candles → WebSocket
// ═══════════════════════════════════════════════════════════
let appStarted = false;

async function startApp() {
    if (appStarted) return;
    appStarted = true;

    buildWatchlist();
    const ofSymDispInit = document.getElementById('of-sym-display');
    if (ofSymDispInit) ofSymDispInit.textContent = selectedSymbol.replace('.NS', '');
    updateOrderBtn();

    // 1. Show loading state and fetch persistent candles from DB
    showChartLoading(true);
    await loadAllHistoricalCandles();

    // 2. Now connect websocket — new ticks will APPEND to the chart
    connectSocket();

    // 3. Load existing orders
    loadExisting();

    // 4. Data source debug info
    loadDataSourceInfo();

    // 5. Fake indices only in demo mode (strict mode compliance)
    const mode = await detectMode();
    if (mode === 'demo') {
        fakeIndices();
    } else {
        // In non-demo modes, hide the SIM tags or show real data
        document.querySelectorAll('.sim-tag').forEach(el => el.style.display = 'none');
    }

    // 5. Fetch server IST clock immediately
    fetchServerClock();

    // 6. Start risk dashboard poller (after auth + app init)
    startRiskDashboardPoller();
}

async function init() {
    // Check if already logged in (session cookie persists across refresh)
    const loggedIn = await checkAuth();
    if (loggedIn) {
        startApp();
    } else {
        // Show login overlay
        showAuth();
    }
}

// ═══════════════════════════════════════════════════════════
//  CHART HEADER — OHLCV, Spread
// ═══════════════════════════════════════════════════════════
function updateChartOHLCV(tick) {
    const oEl = document.getElementById('ch-open');
    const hEl = document.getElementById('ch-high');
    const lEl = document.getElementById('ch-low');
    const cEl = document.getElementById('ch-close');
    const vEl = document.getElementById('ch-vol');
    const sEl = document.getElementById('ch-spread');

    if (oEl) oEl.textContent = n(tick.open || tick.price);
    if (hEl) hEl.textContent = n(tick.high || tick.price);
    if (lEl) lEl.textContent = n(tick.low || tick.price);
    if (cEl) {
        cEl.textContent = n(tick.close || tick.price);
        cEl.style.color = (tick.close || tick.price) >= (tick.open || tick.price) ? 'var(--green)' : 'var(--red)';
    }
    if (vEl) {
        const vol = tick.volume || 0;
        vEl.textContent = vol > 1e6 ? (vol / 1e6).toFixed(1) + 'M' : vol > 1e3 ? (vol / 1e3).toFixed(0) + 'K' : vol;
    }
    // Spread (simulated: high - low as proxy)
    if (sEl) {
        const spread = (tick.high || tick.price) - (tick.low || tick.price);
        sEl.textContent = n(spread, 2);
    }
}

// ═══════════════════════════════════════════════════════════
//  FEED LATENCY INDICATOR
// ═══════════════════════════════════════════════════════════
let lastTickServerTime = 0;

function updateLatency(tick, receiveTime) {
    const latMs = document.getElementById('latency-ms');
    const latDot = document.querySelector('.latency-dot');
    const lastTickEl = document.getElementById('last-tick-time');

    if (!latMs) return;

    // Compute latency from server timestamp
    let latency = 0;
    if (tick.timestamp) {
        const serverMs = typeof tick.timestamp === 'number'
            ? tick.timestamp * 1000
            : Date.parse(tick.timestamp);
        if (!isNaN(serverMs)) {
            latency = Math.max(0, receiveTime - serverMs);
            lastTickServerTime = serverMs;
        }
    }

    latMs.textContent = latency < 1000 ? Math.round(latency) + 'ms' : (latency / 1000).toFixed(1) + 's';

    // Color code the dot
    if (latDot) {
        latDot.classList.remove('warn', 'bad');
        if (latency > 5000) latDot.classList.add('bad');
        else if (latency > 1000) latDot.classList.add('warn');
    }

    // Last tick time
    if (lastTickEl) {
        const d = new Date(receiveTime);
        lastTickEl.textContent = d.toLocaleTimeString('en-IN', {
            hour: '2-digit', minute: '2-digit', second: '2-digit',
            hour12: false, timeZone: 'Asia/Kolkata',
        });
    }
}

// ═══════════════════════════════════════════════════════════
//  PRICE FLASH — Watchlist
// ═══════════════════════════════════════════════════════════
function flashWatchlistPrice(sym, newPrice, oldPrice) {
    if (!oldPrice || newPrice === oldPrice) return;
    const short = sym.replace('.NS', '');
    const pEl = document.getElementById('wl-p-' + short);
    if (!pEl) return;
    const cls = newPrice > oldPrice ? 'flash-up' : 'flash-down';
    pEl.classList.remove('flash-up', 'flash-down');
    void pEl.offsetWidth;
    pEl.classList.add(cls);
    // Clean up class after animation ends
    pEl.addEventListener('animationend', function () {
        pEl.classList.remove('flash-up', 'flash-down');
    }, { once: true });
}

// ═══════════════════════════════════════════════════════════
//  EXPOSURE METER + RISK BADGE
// ═══════════════════════════════════════════════════════════
function updateExposureMeter(data) {
    const fill = document.getElementById('exposure-fill');
    const valEl = document.getElementById('exposure-val');
    const maxEl = document.getElementById('exposure-max');
    const usedEl = document.getElementById('exp-used-margin');
    const ddEl = document.getElementById('exp-drawdown');
    const limitMarker = document.getElementById('exposure-limit-marker');

    if (!fill || !data) return;

    const pnl = data.pnl || {};
    const risk = data.risk || {};
    const dd = data.drawdown || {};

    const exposurePct = pnl.exposure_pct || risk.exposure_pct || 0;
    const maxExp = risk.max_exposure_limit || 80;

    fill.style.width = Math.min(exposurePct, 100) + '%';
    fill.classList.remove('warn', 'danger');
    if (exposurePct > 95) fill.classList.add('danger');
    else if (exposurePct > 60) fill.classList.add('warn');

    if (valEl) valEl.textContent = exposurePct.toFixed(1) + '%';
    if (maxEl) maxEl.textContent = 'Max: ' + maxExp + '%';
    if (limitMarker) limitMarker.style.left = Math.min(maxExp, 100) + '%';
    if (usedEl) usedEl.textContent = formatINR(pnl.used_margin || 0);
    if (ddEl) ddEl.textContent = (dd.current_pct || 0).toFixed(1) + '%';
    const pctLabel = document.getElementById('exposure-pct-label');
    if (pctLabel) pctLabel.textContent = exposurePct.toFixed(1) + '%';

    // Risk alert banner
    updateRiskBadge(data);
}

function updateRiskBadge(data) {
    const banner = document.getElementById('risk-alert-banner');
    const textEl = document.getElementById('risk-alert-text');
    if (!banner) return;

    const risk = data.risk || {};
    const dd = data.drawdown || {};
    const pnl = data.pnl || {};
    const exposurePct = pnl.exposure_pct || risk.exposure_pct || 0;
    const maxExp = risk.max_exposure_limit || 80;
    const ddPct = dd.current_pct || 0;
    const maxDD = risk.max_drawdown_limit || 10;

    const alerts = [];
    if (exposurePct > maxExp) alerts.push('Exposure ' + exposurePct.toFixed(1) + '% > ' + maxExp + '%');
    if (ddPct > maxDD) alerts.push('Drawdown ' + ddPct.toFixed(1) + '% > ' + maxDD + '%');
    if (risk.kill_switch_active) alerts.push('Kill Switch Active');
    if (dd.circuit_breaker) alerts.push('Circuit Breaker');

    if (alerts.length > 0) {
        banner.style.display = 'flex';
        if (textEl) textEl.textContent = alerts.join(' | ');
    } else {
        banner.style.display = 'none';
    }
}

// ═══════════════════════════════════════════════════════════
//  EQUITY MINI CHART (canvas sparkline)
// ═══════════════════════════════════════════════════════════
const equityHistory = [];
const MAX_EQUITY_POINTS = 60;

function pushEquityPoint(equity) {
    equityHistory.push(equity);
    if (equityHistory.length > MAX_EQUITY_POINTS) equityHistory.shift();
    drawEquityMini();
}

function drawEquityMini() {
    const canvas = document.getElementById('equity-mini-chart');
    if (!canvas || equityHistory.length < 2) return;
    const ctx = canvas.getContext('2d');
    const w = canvas.width;
    const h = canvas.height;
    const data = equityHistory;

    ctx.clearRect(0, 0, w, h);

    const min = Math.min(...data);
    const max = Math.max(...data);
    const range = max - min || 1;

    const isUp = data[data.length - 1] >= data[0];
    const lineColor = isUp ? '#0ecb81' : '#f6465d';
    const fillColor = isUp ? 'rgba(14,203,129,.12)' : 'rgba(246,70,93,.12)';

    // Line
    ctx.beginPath();
    ctx.strokeStyle = lineColor;
    ctx.lineWidth = 1.5;
    for (let i = 0; i < data.length; i++) {
        const x = (i / (data.length - 1)) * w;
        const y = h - ((data[i] - min) / range) * (h - 6) - 3;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
    }
    ctx.stroke();

    // Fill under curve
    ctx.lineTo(w, h);
    ctx.lineTo(0, h);
    ctx.closePath();
    ctx.fillStyle = fillColor;
    ctx.fill();
}

// ═══════════════════════════════════════════════════════════
//  MARKET DEPTH (simulated — smoothed)
// ═══════════════════════════════════════════════════════════
let depthState = null; // persistent depth quantities for smooth updates

function updateMarketDepth(price) {
    const rowsEl = document.getElementById('depth-rows');
    const totalBidEl = document.getElementById('depth-total-bid');
    const totalAskEl = document.getElementById('depth-total-ask');
    if (!rowsEl || !price || price <= 0) return;

    const levels = 5;
    const maxQty = 5000;

    // Initialize or smoothly update depth quantities
    if (!depthState || depthState.length !== levels) {
        depthState = [];
        for (let i = 0; i < levels; i++) {
            depthState.push({
                bidQty: Math.round(500 + Math.random() * 3000),
                askQty: Math.round(500 + Math.random() * 3000),
            });
        }
    } else {
        // Smoothly drift quantities by small random amounts (~5-15%)
        for (let i = 0; i < levels; i++) {
            const drift = 0.05 + Math.random() * 0.1;
            const bDir = Math.random() > 0.5 ? 1 : -1;
            const aDir = Math.random() > 0.5 ? 1 : -1;
            depthState[i].bidQty = Math.max(50, Math.round(depthState[i].bidQty * (1 + bDir * drift)));
            depthState[i].askQty = Math.max(50, Math.round(depthState[i].askQty * (1 + aDir * drift)));
            // Clamp to reasonable range
            depthState[i].bidQty = Math.min(depthState[i].bidQty, 8000);
            depthState[i].askQty = Math.min(depthState[i].askQty, 8000);
        }
    }

    let html = '';
    let totalBid = 0;
    let totalAsk = 0;

    for (let i = 0; i < levels; i++) {
        const spread = price * 0.0005 * (i + 1); // proportional spread
        const bidPrice = price - spread;
        const askPrice = price + spread;
        const bidQty = depthState[i].bidQty;
        const askQty = depthState[i].askQty;
        totalBid += bidQty;
        totalAsk += askQty;

        const bidBarW = Math.min((bidQty / maxQty) * 50, 50);
        const askBarW = Math.min((askQty / maxQty) * 50, 50);
        const best = i === 0 ? ' depth-best' : '';

        html += '<div class="depth-row' + best + '">'
            + '<div class="depth-bid-bar" style="width:' + bidBarW + '%"></div>'
            + '<div class="depth-ask-bar" style="width:' + askBarW + '%"></div>'
            + '<span class="depth-bid-col">' + bidQty.toLocaleString() + '</span>'
            + '<span class="depth-price-col">' + n(bidPrice) + ' / ' + n(askPrice) + '</span>'
            + '<span class="depth-ask-col">' + askQty.toLocaleString() + '</span>'
            + '</div>';
    }
    rowsEl.innerHTML = html;
    if (totalBidEl) totalBidEl.textContent = 'Bid: ' + totalBid.toLocaleString();
    if (totalAskEl) totalAskEl.textContent = 'Ask: ' + totalAsk.toLocaleString();

    // Depth indicator bars and spread
    const depthTotal = totalBid + totalAsk || 1;
    const bidBarEl = document.getElementById('depth-bar-bid');
    const askBarEl = document.getElementById('depth-bar-ask');
    const spreadEl = document.getElementById('depth-spread');
    if (bidBarEl) bidBarEl.style.width = (totalBid / depthTotal * 100).toFixed(1) + '%';
    if (askBarEl) askBarEl.style.width = (totalAsk / depthTotal * 100).toFixed(1) + '%';
    if (spreadEl) {
        const bestSpread = price * 0.001;
        spreadEl.textContent = n(bestSpread, 2);
    }
}

// ═══════════════════════════════════════════════════════════
//  RISK DASHBOARD POLLER (1.5s interval)
// ═══════════════════════════════════════════════════════════
let riskPollInterval = null;

function startRiskDashboardPoller() {
    if (riskPollInterval) return;
    riskPollInterval = setInterval(fetchRiskDashboard, 1500);
    fetchRiskDashboard(); // immediate first call
}

async function fetchRiskDashboard() {
    try {
        const res = await authFetch('/api/risk-dashboard');
        if (!res.ok) return;
        const data = await res.json();

        // Update exposure meter + risk badge
        updateExposureMeter(data);

        // Push equity point for mini chart
        const equity = data.pnl?.equity || data.pnl?.capital || 0;
        if (equity > 0) pushEquityPoint(equity);

        // Update PnL display from risk dashboard (more accurate)
        if (data.pnl) {
            const pnl = data.pnl;
            const tot = pnl.total_pnl || 0;
            pnlTotal.textContent = formatINR(tot);
            pnlTotal.style.color = pnlColor(tot);
            pnlReal.textContent = formatINR(pnl.realised_pnl || 0);
            pnlReal.style.color = pnlColor(pnl.realised_pnl || 0);
            pnlUnreal.textContent = formatINR(pnl.unrealised_pnl || 0);
            pnlUnreal.style.color = pnlColor(pnl.unrealised_pnl || 0);
            pnlCap.textContent = formatINR(pnl.capital || 0);
            if (pnl.trade_count > 0) pnlTrades.textContent = pnl.trade_count;

            // Topbar equity chip
            const topEq = document.getElementById('topbar-equity');
            if (topEq) {
                topEq.textContent = formatINR(pnl.equity || pnl.capital || 0);
                topEq.style.color = (pnl.total_pnl || 0) >= 0 ? 'var(--green)' : 'var(--red)';
            }
        }

        // Status bar counters
        const sbTicks = document.getElementById('sb-ticks');
        const sbOrders = document.getElementById('sb-orders');
        if (sbTicks) sbTicks.textContent = tickCount;
        if (sbOrders) sbOrders.textContent = orderList.length;

        // Update market depth with current price
        const currentPrice = watchData[selectedSymbol]?.price || 0;
        if (currentPrice > 0) updateMarketDepth(currentPrice);

        // Update performance strip
        updatePerfPanel(data);

        // Handle trading_locked / risk_state from risk engine
        const risk = data.risk || {};
        if (risk.trading_locked !== undefined) applyTradingLocked(risk.trading_locked);
        if (risk.risk_state) applyRiskState(risk.risk_state);

    } catch (e) {
        // Silent fail — will retry in 1.5s
    }
}

// ═══════════════════════════════════════════════════════════
//  TOAST NOTIFICATIONS
// ═══════════════════════════════════════════════════════════
function showToast(message, type = 'info', duration = 3000) {
    const container = document.getElementById('toast-container');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = 'toast toast-' + type;
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(() => {
        toast.classList.add('toast-out');
        toast.addEventListener('animationend', () => toast.remove());
    }, duration);
}

// ═══════════════════════════════════════════════════════════
//  PERFORMANCE STRIP (Win Rate, Avg R:R, Max DD, Profit Factor)
// ═══════════════════════════════════════════════════════════
const perfEquityHistory = [];
const MAX_PERF_POINTS = 50;

function updatePerfPanel(data) {
    const risk = data.risk || {};
    const pnl = data.pnl || {};
    const dd = data.drawdown || {};

    // Win rate from trade list
    const fills = tradeList.filter(t => t.status === 'FILLED');
    let winners = 0, totalRR = 0, grossWin = 0, grossLoss = 0;
    fills.forEach(t => {
        const p = t.pnl || 0;
        if (p > 0) { winners++; grossWin += p; }
        else if (p < 0) { grossLoss += Math.abs(p); }
    });
    const winRate = fills.length > 0 ? ((winners / fills.length) * 100) : 0;
    const avgRR = grossLoss > 0 ? (grossWin / grossLoss) : (grossWin > 0 ? Infinity : 0);
    const maxDD = dd.max_pct || dd.current_pct || 0;
    const profitFactor = grossLoss > 0 ? (grossWin / grossLoss) : (grossWin > 0 ? 999 : 0);

    // Update DOM
    const wrEl = $('perf-winrate');
    const rrEl = $('perf-rr');
    const ddEl = $('perf-maxdd');
    const pfEl = $('perf-pf');
    if (wrEl) { wrEl.textContent = winRate.toFixed(1) + '%'; wrEl.style.color = winRate >= 50 ? 'var(--green)' : 'var(--red)'; }
    if (rrEl) { rrEl.textContent = avgRR === Infinity ? '∞' : avgRR.toFixed(2); rrEl.style.color = avgRR >= 1 ? 'var(--green)' : 'var(--red)'; }
    if (ddEl) { ddEl.textContent = maxDD.toFixed(1) + '%'; ddEl.style.color = maxDD > 5 ? 'var(--red)' : 'var(--yellow)'; }
    if (pfEl) { pfEl.textContent = profitFactor >= 999 ? '∞' : profitFactor.toFixed(2); pfEl.style.color = profitFactor >= 1.5 ? 'var(--green)' : profitFactor >= 1 ? 'var(--yellow)' : 'var(--red)'; }

    // Perf equity sparkline
    const eq = pnl.equity || pnl.capital || 0;
    if (eq > 0) {
        perfEquityHistory.push(eq);
        if (perfEquityHistory.length > MAX_PERF_POINTS) perfEquityHistory.shift();
        drawPerfEquity();
    }
}

function drawPerfEquity() {
    const canvas = document.getElementById('perf-equity-chart');
    if (!canvas || perfEquityHistory.length < 2) return;
    const ctx = canvas.getContext('2d');
    const w = canvas.width;
    const h = canvas.height;
    const data = perfEquityHistory;
    ctx.clearRect(0, 0, w, h);
    const min = Math.min(...data);
    const max = Math.max(...data);
    const range = max - min || 1;
    const isUp = data[data.length - 1] >= data[0];
    const lineColor = isUp ? '#0ecb81' : '#f6465d';
    ctx.beginPath();
    ctx.strokeStyle = lineColor;
    ctx.lineWidth = 1.5;
    for (let i = 0; i < data.length; i++) {
        const x = (i / (data.length - 1)) * w;
        const y = h - ((data[i] - min) / range) * (h - 4) - 2;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
    }
    ctx.stroke();
    // Fill under curve
    ctx.lineTo(w, h);
    ctx.lineTo(0, h);
    ctx.closePath();
    ctx.fillStyle = isUp ? 'rgba(14,203,129,.1)' : 'rgba(246,70,93,.1)';
    ctx.fill();
}

// ═══════════════════════════════════════════════════════════
//  ENGINE STATE — Button management
// ═══════════════════════════════════════════════════════════
function updateEngineButtons(state) {
    if (!btnStart || !btnStop) return;
    const s = (state || '').toUpperCase();
    btnStart.disabled = (s === 'RUNNING');
    btnStop.disabled = (s === 'STOPPED' || s === 'IDLE' || s === '');
}

// ═══════════════════════════════════════════════════════════
//  RISK STATE — Trading locked UI
// ═══════════════════════════════════════════════════════════
function applyTradingLocked(locked) {
    tradingLocked = !!locked;
    const orderPanel = document.querySelector('.order-panel');
    if (orderPanel) {
        orderPanel.classList.toggle('trading-locked', tradingLocked);
    }
    // Also disable start button if locked
    if (tradingLocked && btnStart) btnStart.disabled = true;
}

function applyRiskState(riskState) {
    if (!riskState) return;
    const badge = $('engine-badge');
    if (riskState === 'HALTED' && badge) {
        badge.className = 'engine-badge badge-halted';
        badge.textContent = 'HALTED';
    }
}

// ═══════════════════════════════════════════════════════════
//  WATCHLIST COLLAPSE / EXPAND
// ═══════════════════════════════════════════════════════════
(function initWatchlistToggle() {
    const WL_KEY = 'alphasync-wl-collapsed';
    const btn = document.getElementById('wl-toggle');
    const panel = document.getElementById('watchlist-panel');
    const layout = panel ? panel.closest('.terminal-layout') : null;
    if (!btn || !panel) return;

    function setCollapsed(collapsed) {
        panel.classList.toggle('collapsed', collapsed);
        if (layout) layout.classList.toggle('wl-collapsed', collapsed);
        btn.title = collapsed ? 'Expand watchlist' : 'Collapse watchlist';
        localStorage.setItem(WL_KEY, collapsed ? '1' : '0');
        // Trigger chart resize after transition
        setTimeout(() => {
            if (typeof chart !== 'undefined' && chart && chart.timeScale) {
                chart.timeScale().fitContent();
            }
            resizeChart();
            window.dispatchEvent(new Event('resize'));
        }, 320);
    }

    btn.addEventListener('click', function () {
        setCollapsed(!panel.classList.contains('collapsed'));
    });

    // Restore saved state
    if (localStorage.getItem(WL_KEY) === '1') {
        setCollapsed(true);
    }
})();

// ═══════════════════════════════════════════════════════════
//  THEME TOGGLE (Light / Dark)
// ═══════════════════════════════════════════════════════════
(function initThemeToggle() {
    const THEME_KEY = 'alphasync-theme';
    const btn = document.getElementById('theme-toggle');
    if (!btn) return;

    const darkChart = {
        layout: { background: { type: 'solid', color: '#060911' }, textColor: '#6b7688' },
        grid: { vertLines: { color: 'rgba(255,255,255,.025)' }, horzLines: { color: 'rgba(255,255,255,.025)' } },
        rightPriceScale: { borderColor: 'rgba(255,255,255,.04)' },
        timeScale: { borderColor: 'rgba(255,255,255,.04)' },
    };
    const lightChart = {
        layout: { background: { type: 'solid', color: '#ffffff' }, textColor: '#59636e' },
        grid: { vertLines: { color: '#e1e4e8' }, horzLines: { color: '#e1e4e8' } },
        rightPriceScale: { borderColor: '#d0d7de' },
        timeScale: { borderColor: '#d0d7de' },
    };

    function applyTheme(theme) {
        const isLight = theme === 'light';
        document.body.classList.toggle('light-theme', isLight);
        btn.textContent = isLight ? '☀️' : '🌙';
        btn.title = isLight ? 'Switch to dark theme' : 'Switch to light theme';
        if (typeof chart !== 'undefined' && chart) {
            chart.applyOptions(isLight ? lightChart : darkChart);
        }
        localStorage.setItem(THEME_KEY, theme);
    }

    btn.addEventListener('click', function () {
        const current = document.body.classList.contains('light-theme') ? 'light' : 'dark';
        applyTheme(current === 'light' ? 'dark' : 'light');
    });

    // Apply saved preference (default: dark)
    const saved = localStorage.getItem(THEME_KEY) || 'dark';
    if (saved === 'light') applyTheme('light');
})();

// ═══════════════════════════════════════════════════════════
//  MULTI-USER SETTINGS & API v2
// ═══════════════════════════════════════════════════════════
(function initSettingsPanel() {
    const V2 = '/api/v2';

    // Derive account ID from the global currentUser (set at login/checkAuth)
    function getAccountId() {
        return (typeof currentUser !== 'undefined' && currentUser) ? (currentUser.account_id || currentUser.id || null) : null;
    }

    // --- User menu dropdown toggle ---
    const userMenuBtn = document.getElementById('btn-user-menu');
    const userMenu = document.getElementById('user-menu');
    if (userMenuBtn && userMenu) {
        userMenuBtn.addEventListener('click', function (e) {
            e.stopPropagation();
            userMenu.style.display = userMenu.style.display === 'block' ? 'none' : 'block';
        });
        document.addEventListener('click', function (e) {
            if (userMenu && !userMenu.contains(e.target) && !userMenuBtn.contains(e.target)) {
                userMenu.style.display = 'none';
            }
        });
    }

    // --- Mode badge ---
    async function fetchMode() {
        try {
            const res = await authFetch(V2 + '/mode');
            if (!res.ok) return;
            const data = await res.json();
            const badge = document.getElementById('mode-badge');
            const sbMode = document.getElementById('sb-mode');
            // Use data_mode from FallbackManager if available
            const dataMode = data.data_mode || data.mode || 'SIM';
            const isLive = dataMode === 'LIVE' || data.mode === 'LIVE_DATA';
            const label = isLive ? 'LIVE' : 'SIMULATION';
            if (badge) {
                badge.textContent = label;
                badge.className = 'mode-badge ' + (isLive ? 'mode-live' : 'mode-sim');
                badge.title = 'Provider: ' + (data.provider || 'unknown');
            }
            if (sbMode) sbMode.textContent = label;
        } catch (_) { }
    }

    // --- Set Capital (new IDs) ---
    const setCapBtn = document.getElementById('btn-modify-capital');
    if (setCapBtn) {
        setCapBtn.addEventListener('click', async function () {
            const inp = document.getElementById('settings-capital');
            const val = parseFloat(inp?.value);
            if (!val || val <= 0) { showToast('Enter a valid capital amount', 'error'); return; }
            try {
                const res = await authFetch(V2 + '/account/modify-capital', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ capital: val }),
                });
                const d = await res.json();
                if (d.status) showToast('Capital set to ₹' + val.toLocaleString('en-IN'), 'success');
                else showToast(d.error || 'Failed', 'error');
            } catch (_) { showToast('Network error', 'error'); }
        });
    }

    // --- Reset Capital (new IDs) ---
    const resetCapBtn = document.getElementById('btn-reset-capital');
    if (resetCapBtn) {
        resetCapBtn.addEventListener('click', async function () {
            if (!confirm('Reset account to ₹10,00,000 and clear all positions?')) return;
            try {
                const res = await authFetch('/api/account/reset', { method: 'POST' });
                const d = await res.json();
                if (d.status) showToast('Capital reset to ₹' + Number(d.initial_capital).toLocaleString('en-IN'), 'success');
                else showToast(d.error || 'Failed', 'error');
            } catch (_) { showToast('Network error', 'error'); }
        });
    }

    // --- Save risk limits (new IDs) ---
    const saveLimitsBtn = document.getElementById('btn-save-risk');
    if (saveLimitsBtn) {
        saveLimitsBtn.addEventListener('click', async function () {
            const maxExp = parseFloat(document.getElementById('settings-max-exposure')?.value) || 80;
            const dailyLoss = parseFloat(document.getElementById('settings-daily-loss')?.value) || 50000;
            try {
                const res = await authFetch(V2 + '/account/risk-profile', {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ max_exposure_pct: maxExp, daily_loss_limit: dailyLoss }),
                });
                const d = await res.json();
                showToast(d.error ? d.error : 'Risk limits saved', d.error ? 'error' : 'success');
            } catch (_) { showToast('Network error', 'error'); }
        });
    }

    // --- CSV Exports (new IDs) ---
    const exportTradesBtn = document.getElementById('btn-export-trades');
    if (exportTradesBtn) {
        exportTradesBtn.addEventListener('click', function () {
            window.open(V2 + '/export/trades', '_blank');
        });
    }
    const exportOrdersBtn = document.getElementById('btn-export-orders');
    if (exportOrdersBtn) {
        exportOrdersBtn.addEventListener('click', function () {
            window.open(V2 + '/export/orders', '_blank');
        });
    }

    // --- Reset risk halt (new IDs) ---
    const resetHaltBtn = document.getElementById('btn-reset-halt');
    if (resetHaltBtn) {
        resetHaltBtn.addEventListener('click', async function () {
            try {
                const res = await authFetch(V2 + '/risk/reset-halt', { method: 'POST' });
                const d = await res.json();
                showToast(d.error ? d.error : 'Risk halt reset', d.error ? 'error' : 'warning');
            } catch (_) { showToast('Network error', 'error'); }
        });
    }

    // --- Initialize on page load ---
    fetchMode();
})();

// (Sidebar removed — fixed grid layout shows all panels simultaneously)

// (qty-btn and order-type-btn listeners are bound in the main ORDER FORM section above)

// (Logout is handled by the main auth section — no duplicate handler needed)

init();

// ═══════════════════════════════════════════════════════════
//  v6 VISUAL REFINEMENTS (UI state only — no backend changes)
// ═══════════════════════════════════════════════════════════

// --- Tab indicator slide animation ---
(function initTabIndicator() {
    const tabBar = document.querySelector('.bottom-tabs.tab-bar');
    const indicator = tabBar ? tabBar.querySelector('.tab-indicator') : null;
    if (!tabBar || !indicator) return;

    function moveIndicator() {
        const activeTab = tabBar.querySelector('.tab.active');
        if (!activeTab) return;
        const barRect = tabBar.getBoundingClientRect();
        const tabRect = activeTab.getBoundingClientRect();
        indicator.style.left = (tabRect.left - barRect.left) + 'px';
        indicator.style.width = tabRect.width + 'px';
    }

    // Attach to existing tab click logic
    tabBar.querySelectorAll('.tab').forEach(tab => {
        tab.addEventListener('click', () => {
            setTimeout(moveIndicator, 10);
        });
    });

    // Initial position — double rAF ensures layout is stable
    requestAnimationFrame(() => requestAnimationFrame(moveIndicator));
    window.addEventListener('resize', moveIndicator);
})();

// --- Replace "0.00" LTP in positions table with "—" ---
// Uses MutationObserver on pos-body since renderPositions is module-scoped
(function patchLTPDisplay() {
    const posBody = document.getElementById('pos-body');
    if (!posBody) return;

    function replaceBlanks() {
        posBody.querySelectorAll('td').forEach(td => {
            const txt = td.textContent.trim();
            if (txt === '0.00' || txt === '₹0.00') {
                td.textContent = '—';
                td.style.color = 'var(--text-tertiary)';
            }
        });
    }

    const observer = new MutationObserver(replaceBlanks);
    observer.observe(posBody, { childList: true, subtree: true });
})();

// --- Smooth price color transition for watchlist ---
(function patchWatchlistPriceColor() {
    // Add tick-up/tick-down class to wl-price for CSS transition
    const observer = new MutationObserver(function (mutations) {
        mutations.forEach(function (m) {
            if (m.type === 'characterData' || m.type === 'childList') {
                const el = m.target.nodeType === 3 ? m.target.parentElement : m.target;
                if (el && el.classList && el.classList.contains('wl-price')) {
                    // Briefly add a tick class for number flash
                    const text = el.textContent;
                    if (text && text !== '—') {
                        el.classList.remove('tick-up', 'tick-down');
                        void el.offsetWidth; // force reflow
                        // Determine direction from parent row
                        const chgEl = el.parentElement ? el.parentElement.querySelector('.wl-chg') : null;
                        if (chgEl) {
                            if (chgEl.classList.contains('positive')) el.classList.add('tick-up');
                            else if (chgEl.classList.contains('negative')) el.classList.add('tick-down');
                        }
                        setTimeout(() => el.classList.remove('tick-up', 'tick-down'), 800);
                    }
                }
            }
        });
    });
    document.querySelectorAll('.wl-price').forEach(el => {
        observer.observe(el, { characterData: true, childList: true, subtree: true });
    });
})();


// ═══════════════════════════════════════════════════════════
//  UPGRADE-006: Bottom Panel Resize Drag Handle
// ═══════════════════════════════════════════════════════════
(function initBottomPanelResize() {
    const handle = document.getElementById('bottom-drag-handle');
    const panel = document.getElementById('bottom-panel');
    if (!handle || !panel) return;

    const STORAGE_KEY = 'alphasync-bottom-height';
    const MIN_H = 120, MAX_H = 480;

    // Restore saved height
    const saved = parseInt(localStorage.getItem(STORAGE_KEY), 10);
    if (saved && saved >= MIN_H && saved <= MAX_H) {
        panel.style.height = saved + 'px';
    }

    let dragging = false, startY = 0, startH = 0;

    handle.addEventListener('mousedown', e => {
        dragging = true;
        startY = e.clientY;
        startH = panel.offsetHeight;
        handle.classList.add('dragging');
        document.body.style.userSelect = 'none';
        e.preventDefault();
    });

    document.addEventListener('mousemove', e => {
        if (!dragging) return;
        const delta = startY - e.clientY; // dragging up = increase height
        const newH = Math.min(MAX_H, Math.max(MIN_H, startH + delta));
        panel.style.height = newH + 'px';
        if (typeof resizeChart === 'function') resizeChart();
    });

    document.addEventListener('mouseup', () => {
        if (!dragging) return;
        dragging = false;
        handle.classList.remove('dragging');
        document.body.style.userSelect = '';
        localStorage.setItem(STORAGE_KEY, panel.offsetHeight);
    });
})();

// ── Analytics auto-refresh (safe addition — no backend changes) ──
// Starts the 10s polling loop defined in analytics.js once the page is ready.
if (typeof AnalyticsManager !== 'undefined' && AnalyticsManager.startAutoRefresh) {
    AnalyticsManager.startAutoRefresh('');
}