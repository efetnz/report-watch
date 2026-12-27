from .base import Connector, FetchError, Snapshot
from .files import Files
from .microstrategy import MicroStrategy
from .powerbi import PowerBI
from .tableau import Tableau

CONNECTORS: dict[str, type[Connector]] = {
    "microstrategy": MicroStrategy,
    "powerbi": PowerBI,
    "tableau": Tableau,
    "file": Files,
}

__all__ = ["CONNECTORS", "Connector", "FetchError", "Snapshot"]
