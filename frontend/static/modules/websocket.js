/**
 * websocket.js — WebSocket connection manager
 * =============================================
 * Manages Socket.IO connection with reconnect logic,
 * connection state tracking, and channel subscriptions.
 */

const WebSocketManager = (() => {
    let socket = null;
    let connected = false;
    let reconnectAttempts = 0;
    const MAX_RECONNECT_DELAY = 30000;
    const handlers = {};

    function init(url = '') {
        socket = io(url, {
            reconnection: true,
            reconnectionDelay: 1000,
            reconnectionDelayMax: MAX_RECONNECT_DELAY,
            reconnectionAttempts: Infinity,
            transports: ['websocket', 'polling'],
        });

        socket.on('connect', () => {
            connected = true;
            reconnectAttempts = 0;
            console.log('[WS] Connected:', socket.id);
            _dispatch('connected', { sid: socket.id });
            _updateBadge(true);
        });

        socket.on('disconnect', (reason) => {
            connected = false;
            console.warn('[WS] Disconnected:', reason);
            _dispatch('disconnected', { reason });
            _updateBadge(false);
        });

        socket.on('connect_error', (err) => {
            reconnectAttempts++;
            console.error('[WS] Connection error:', err.message);
            _dispatch('error', { error: err.message, attempts: reconnectAttempts });
        });

        return socket;
    }

    function on(event, callback) {
        if (socket) {
            socket.on(event, callback);
        }
        // Also store for late binding
        if (!handlers[event]) handlers[event] = [];
        handlers[event].push(callback);
    }

    function emit(event, data) {
        if (socket && connected) {
            socket.emit(event, data);
        }
    }

    function subscribe(channel) {
        emit('subscribe', { channel });
    }

    function unsubscribe(channel) {
        emit('unsubscribe', { channel });
    }

    function _dispatch(type, data) {
        const cbs = handlers[type] || [];
        cbs.forEach(cb => {
            try { cb(data); } catch (e) { console.error('[WS] Handler error:', e); }
        });
    }

    function _updateBadge(isConnected) {
        const badge = document.getElementById('conn-badge');
        if (badge) {
            badge.textContent = isConnected ? '● LIVE' : '○ DISC';
            badge.className = 'badge ' + (isConnected ? 'badge-success' : 'badge-danger');
        }
    }

    return {
        init,
        on,
        emit,
        subscribe,
        unsubscribe,
        get socket() { return socket; },
        get connected() { return connected; },
    };
})();

// Export for use in other modules
if (typeof window !== 'undefined') {
    window.WebSocketManager = WebSocketManager;
}
