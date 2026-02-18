"""
app/market_data/factory.py
==========================
Factory for creating the appropriate MarketDataProvider.

Supports fallback: if LIVE_DATA provider fails to connect,
automatically falls back to SimulatedDataProvider.
"""

import logging
from app.market_data.provider import MarketDataProvider
from app.market_data.simulated import SimulatedDataProvider
from app.market_data.broker_api import BrokerAPIDataProvider

logger = logging.getLogger(__name__)


def create_market_data_provider(
    mode: str = "SIM",
    broker: str = None,
    credentials: dict = None,
    symbols: list[str] = None,
) -> MarketDataProvider:
    """Create and return the appropriate MarketDataProvider.

    Parameters
    ----------
    mode : str
        'SIM' for simulated data (default), 'LIVE_DATA' for broker API.
    broker : str
        Broker name when mode='LIVE_DATA' (e.g. 'zerodha', 'angelone').
    credentials : dict
        Broker API credentials (api_key, access_token, etc.).
    symbols : list[str]
        Symbols to stream.

    Returns
    -------
    MarketDataProvider
        Connected provider instance. Falls back to SIM if LIVE_DATA fails.
    """
    symbols = symbols or []

    if mode.upper() in ("LIVE_DATA", "LIVE", "PAPER"):
        logger.info("Attempting LIVE_DATA provider with broker=%s", broker)
        try:
            provider = BrokerAPIDataProvider(
                broker=broker or "zerodha",
                credentials=credentials or {},
            )
            if provider.connect(symbols):
                logger.info("LIVE_DATA provider connected: %s", provider.name)
                return provider
            else:
                logger.warning(
                    "LIVE_DATA provider failed to connect -- falling back to SIM"
                )
        except Exception as exc:
            logger.warning("LIVE_DATA provider error: %s -- falling back to SIM", exc)

    # Default / Fallback: Simulated
    provider = SimulatedDataProvider()
    if symbols:
        provider.connect(symbols)
    logger.info("Using SimulatedDataProvider (mode=%s)", mode)
    return provider
