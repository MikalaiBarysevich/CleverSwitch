"""Compatibility import for the former receiver-only transport disconnection subscriber.

Transport connection and disconnection are now handled by the single
TransportConnectionSubscriber so both share one serialized topic queue.
"""

from .transport_connection_subscriber import TransportConnectionSubscriber

TransportDisconnectionSubscriber = TransportConnectionSubscriber

__all__ = ["TransportConnectionSubscriber", "TransportDisconnectionSubscriber"]
