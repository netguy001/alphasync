"""
app/market_data/__init__.py
===========================
MarketDataProvider abstraction layer.

Architecture:
    BaseProvider (ABC)
        ├── SimulationProvider  — CSV replay + GBM (default)
        ├── LiveProvider        — TwelveData REST API
        └── FallbackManager     — routes through best available provider

    Legacy wrappers (kept for backward compat):
        MarketDataProvider, SimulatedDataProvider, BrokerAPIDataProvider
"""

# ── New architecture (preferred) ──
from app.market_data.base_provider import BaseProvider
from app.market_data.simulation_provider import SimulationProvider
from app.market_data.live_provider import LiveProvider
from app.market_data.fallback_manager import FallbackManager

# ── Legacy (backward compat) ──
from app.market_data.provider import MarketDataProvider
from app.market_data.simulated import SimulatedDataProvider
from app.market_data.broker_api import BrokerAPIDataProvider
from app.market_data.factory import create_market_data_provider

__all__ = [
    "MarketDataProvider",
    "SimulatedDataProvider",
    "BrokerAPIDataProvider",
    "create_market_data_provider",
]
