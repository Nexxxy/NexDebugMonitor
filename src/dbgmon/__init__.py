"""debugMonitor: PC-Gegenseite zum Debuggen von Arduino/ESP32."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("dbgmon")
except PackageNotFoundError:  # pragma: no cover - nur ohne Installation
    __version__ = "0.0.0"

__all__ = ["__version__"]
