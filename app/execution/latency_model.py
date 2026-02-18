"""
app/execution/latency_model.py
==============================
Network latency simulation models for paper-trading.

Models:
    FixedLatency        — constant latency (testing)
    GammaLatency        — Gamma-distributed (realistic retail)
    ReplayLatency       — replay from recorded latency samples

Typical latencies for Indian broker APIs:
    Co-located (DMA):   2-5 ms
    Retail API:         30-80 ms
    Cloud-hosted:       100-300 ms
    Zerodha WebSocket:  ~50 ms average
"""

import logging
import random
from abc import ABC, abstractmethod

logger = logging.getLogger(__name__)


class LatencyModel(ABC):
    """Abstract latency model."""

    @abstractmethod
    def sample(self) -> float:
        """Return a latency sample in milliseconds."""
        ...

    @property
    @abstractmethod
    def name(self) -> str: ...


class FixedLatency(LatencyModel):
    """Constant latency (useful for testing)."""

    def __init__(self, ms: float = 50.0):
        self._ms = ms

    @property
    def name(self) -> str:
        return f"fixed({self._ms:.0f}ms)"

    def sample(self) -> float:
        return self._ms


class GammaLatency(LatencyModel):
    """
    Gamma-distributed latency — realistic model for retail trading.

    The Gamma distribution produces:
        - Right-skewed samples (occasional spikes)
        - Always positive values
        - Controllable mean and variance

    Parameters
    ----------
    mean_ms : float
        Average latency in milliseconds.
    shape : float
        Gamma shape parameter.  Higher = more concentrated around mean.
        - shape=2:  highly variable (co-located jitter)
        - shape=4:  moderate jitter (retail API)
        - shape=8:  tight distribution (cloud, stable connection)
    """

    def __init__(self, mean_ms: float = 50.0, shape: float = 4.0):
        self._shape = max(shape, 1.0)
        self._scale = mean_ms / self._shape
        self._mean = mean_ms

    @property
    def name(self) -> str:
        return f"gamma(μ={self._mean:.0f}ms, k={self._shape:.1f})"

    def sample(self) -> float:
        return max(1.0, random.gammavariate(self._shape, self._scale))


class UniformLatency(LatencyModel):
    """Uniform distribution between min and max (simple model)."""

    def __init__(self, min_ms: float = 30.0, max_ms: float = 100.0):
        self._min = min_ms
        self._max = max_ms

    @property
    def name(self) -> str:
        return f"uniform({self._min:.0f}-{self._max:.0f}ms)"

    def sample(self) -> float:
        return random.uniform(self._min, self._max)


def create_latency_model(model_name: str, **kwargs) -> LatencyModel:
    """Factory function to create latency models by name."""
    models = {
        "fixed": FixedLatency,
        "gamma": GammaLatency,
        "uniform": UniformLatency,
    }
    cls = models.get(model_name.lower())
    if cls is None:
        logger.warning("Unknown latency model '%s', using gamma", model_name)
        cls = GammaLatency
    return cls(**kwargs)
