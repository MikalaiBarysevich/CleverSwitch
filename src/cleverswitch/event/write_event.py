import dataclasses
from collections.abc import Callable

from ..event.event import Event


@dataclasses.dataclass
class WriteEvent(Event):
    hid_message: bytes
    # Called on the write-drain thread after the link's actual write attempt returns, including
    # when no channel accepts the report or the write fails. Used by shutdown cleanup to wait
    # boundedly for un-divert writes.
    on_attempted: Callable[[], None] | None = dataclasses.field(default=None, compare=False, repr=False)
