/**
 * chart.js — TradingView Lightweight Charts wrapper
 * ==================================================
 * Manages chart creation, candle updates, overlays (SMA/EMA/BB),
 * volume histogram, and marker placement for signals.
 */

const ChartManager = (() => {
    let chart = null;
    let candleSeries = null;
    let volumeSeries = null;
    let smaSeries = null;
    let emaSeries = null;
    let bbUpperSeries = null;
    let bbLowerSeries = null;
    let candleData = [];
    let volumeData = [];
    let markers = [];

    // IST offset for chart display (UTC+5:30)
    const IST_OFFSET = 5.5 * 3600;

    const config = {
        maxCandles: 500,
        smaEnabled: true,
        smaPeriod: 20,
        emaEnabled: false,
        emaPeriod: 12,
        bbEnabled: false,
        bbPeriod: 20,
        bbMult: 2,
    };

    function init(containerId = 'chart') {
        const el = document.getElementById(containerId);
        if (!el || !window.LightweightCharts) {
            console.error('[Chart] Container or LightweightCharts not found');
            return;
        }

        chart = LightweightCharts.createChart(el, {
            width: el.clientWidth,
            height: el.clientHeight || 400,
            layout: {
                background: { type: 'solid', color: '#1a1a2e' },
                textColor: '#a0a0b0',
                fontSize: 12,
            },
            grid: {
                vertLines: { color: '#232342' },
                horzLines: { color: '#232342' },
            },
            crosshair: { mode: 0 },
            timeScale: {
                timeVisible: true,
                secondsVisible: false,
                borderColor: '#2a2a4a',
            },
            rightPriceScale: {
                borderColor: '#2a2a4a',
                scaleMargins: { top: 0.1, bottom: 0.25 },
            },
        });

        candleSeries = chart.addCandlestickSeries({
            upColor: '#00c853',
            downColor: '#ff1744',
            borderUpColor: '#00c853',
            borderDownColor: '#ff1744',
            wickUpColor: '#00c853',
            wickDownColor: '#ff1744',
        });

        volumeSeries = chart.addHistogramSeries({
            color: '#4444aa44',
            priceFormat: { type: 'volume' },
            priceScaleId: '',
            scaleMargins: { top: 0.8, bottom: 0 },
        });

        // Handle resize
        const ro = new ResizeObserver(() => {
            if (chart) {
                chart.applyOptions({
                    width: el.clientWidth,
                    height: el.clientHeight,
                });
            }
        });
        ro.observe(el);

        console.log('[Chart] Initialised');
        return chart;
    }

    function addCandle(candle) {
        if (!candleSeries) return;

        const t = candle.time || (candle.timestamp + IST_OFFSET);
        const c = { time: t, open: candle.open, high: candle.high, low: candle.low, close: candle.close };

        candleData.push(c);
        if (candleData.length > config.maxCandles) {
            candleData = candleData.slice(-config.maxCandles);
        }

        candleSeries.setData(candleData);

        // Volume
        if (candle.volume !== undefined) {
            const v = {
                time: t,
                value: candle.volume,
                color: candle.close >= candle.open ? '#00c85344' : '#ff174444',
            };
            volumeData.push(v);
            if (volumeData.length > config.maxCandles) {
                volumeData = volumeData.slice(-config.maxCandles);
            }
            volumeSeries.setData(volumeData);
        }

        refreshOverlays();
    }

    function updateLastCandle(candle) {
        if (!candleSeries || candleData.length === 0) return;

        const t = candle.time || (candle.timestamp + IST_OFFSET);
        const last = candleData[candleData.length - 1];

        if (last.time === t) {
            last.high = Math.max(last.high, candle.high);
            last.low = Math.min(last.low, candle.low);
            last.close = candle.close;
            candleSeries.update(last);
        } else {
            addCandle(candle);
        }
    }

    function setData(candles) {
        candleData = candles.map(c => ({
            time: c.time || (c.timestamp + IST_OFFSET),
            open: c.open,
            high: c.high,
            low: c.low,
            close: c.close,
        }));
        volumeData = candles.map(c => ({
            time: c.time || (c.timestamp + IST_OFFSET),
            value: c.volume || 0,
            color: c.close >= c.open ? '#00c85344' : '#ff174444',
        }));

        if (candleSeries) candleSeries.setData(candleData);
        if (volumeSeries) volumeSeries.setData(volumeData);
        refreshOverlays();
    }

    function clearData() {
        candleData = [];
        volumeData = [];
        markers = [];
        if (candleSeries) candleSeries.setData([]);
        if (volumeSeries) volumeSeries.setData([]);
    }

    function addMarker(time, side, text) {
        markers.push({
            time,
            position: side === 'BUY' ? 'belowBar' : 'aboveBar',
            color: side === 'BUY' ? '#00c853' : '#ff1744',
            shape: side === 'BUY' ? 'arrowUp' : 'arrowDown',
            text: text || side,
        });
        markers.sort((a, b) => a.time - b.time);
        if (candleSeries) candleSeries.setMarkers(markers);
    }

    // ── Overlay calculations ────────────────────────────────

    function refreshOverlays() {
        if (!candleData.length) return;
        const closes = candleData.map(c => c.close);
        const times = candleData.map(c => c.time);

        if (config.smaEnabled && closes.length >= config.smaPeriod) {
            const sma = calcSMA(closes, config.smaPeriod);
            const data = sma.map((v, i) => ({ time: times[closes.length - sma.length + i], value: v }));
            _getSmaSeries().setData(data);
        }

        if (config.emaEnabled && closes.length >= config.emaPeriod) {
            const ema = calcEMA(closes, config.emaPeriod);
            const data = ema.map((v, i) => ({ time: times[closes.length - ema.length + i], value: v }));
            _getEmaSeries().setData(data);
        }

        if (config.bbEnabled && closes.length >= config.bbPeriod) {
            const bb = calcBB(closes, config.bbPeriod, config.bbMult);
            const upperData = bb.upper.map((v, i) => ({ time: times[closes.length - bb.upper.length + i], value: v }));
            const lowerData = bb.lower.map((v, i) => ({ time: times[closes.length - bb.lower.length + i], value: v }));
            _getBBSeries().upper.setData(upperData);
            _getBBSeries().lower.setData(lowerData);
        }
    }

    function _getSmaSeries() {
        if (!smaSeries) {
            smaSeries = chart.addLineSeries({ color: '#ffd700', lineWidth: 1, title: `SMA${config.smaPeriod}` });
        }
        return smaSeries;
    }

    function _getEmaSeries() {
        if (!emaSeries) {
            emaSeries = chart.addLineSeries({ color: '#00bcd4', lineWidth: 1, title: `EMA${config.emaPeriod}` });
        }
        return emaSeries;
    }

    function _getBBSeries() {
        if (!bbUpperSeries) {
            bbUpperSeries = chart.addLineSeries({ color: '#ff980088', lineWidth: 1, lineStyle: 2, title: 'BB+' });
            bbLowerSeries = chart.addLineSeries({ color: '#ff980088', lineWidth: 1, lineStyle: 2, title: 'BB-' });
        }
        return { upper: bbUpperSeries, lower: bbLowerSeries };
    }

    // ── Indicator calculations ──────────────────────────────

    function calcSMA(arr, period) {
        const result = [];
        for (let i = period - 1; i < arr.length; i++) {
            let sum = 0;
            for (let j = i - period + 1; j <= i; j++) sum += arr[j];
            result.push(sum / period);
        }
        return result;
    }

    function calcEMA(arr, period) {
        const k = 2 / (period + 1);
        const result = [arr.slice(0, period).reduce((a, b) => a + b, 0) / period];
        for (let i = period; i < arr.length; i++) {
            result.push(arr[i] * k + result[result.length - 1] * (1 - k));
        }
        return result;
    }

    function calcBB(arr, period, mult) {
        const upper = [], lower = [];
        for (let i = period - 1; i < arr.length; i++) {
            const slice = arr.slice(i - period + 1, i + 1);
            const avg = slice.reduce((a, b) => a + b, 0) / period;
            const std = Math.sqrt(slice.reduce((s, v) => s + (v - avg) ** 2, 0) / period);
            upper.push(avg + mult * std);
            lower.push(avg - mult * std);
        }
        return { upper, lower };
    }

    // ── Public API ──────────────────────────────────────────

    return {
        init,
        addCandle,
        updateLastCandle,
        setData,
        clearData,
        addMarker,
        refreshOverlays,
        get config() { return config; },
        get chart() { return chart; },
        get candleCount() { return candleData.length; },
    };
})();

if (typeof window !== 'undefined') {
    window.ChartManager = ChartManager;
}
