/**
 * orderbook.js — Stub (app.js owns all order/trade/position rendering)
 * =====================================================================
 * OrderBookManager IIFE has been removed. app.js directly manages:
 *   - orderList[], tradeList[] arrays
 *   - renderOrders(), addTrade(), renderPositions() functions
 * This file is kept to avoid 404 on the <script> tag in index.html.
 */
if (typeof window !== 'undefined') {
    window.OrderBookManager = {};
}