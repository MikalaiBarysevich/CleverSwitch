import dataclasses
from collections.abc import Callable

from ..event.event import Event
from ..hidpp.constants import HOST_SWITCH_CIDS


@dataclasses.dataclass
class SetReportFlagEvent(Event):
    wpid: int
    cids: set[int] = dataclasses.field(default_factory=lambda: set(HOST_SWITCH_CIDS))
    enable: bool = True
    # Propagated to every WriteEvent produced for this request; see WriteEvent.on_attempted.
    on_write_attempted: Callable[[], None] | None = dataclasses.field(default=None, compare=False, repr=False)
