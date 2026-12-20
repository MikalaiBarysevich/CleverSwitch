import logging
import queue
from abc import ABC, abstractmethod
from threading import Event, Thread

from ...event.device_connected_event import DeviceConnectedEvent
from ...event.hidpp_error_event import HidppErrorEvent
from ...event.hidpp_response_event import HidppResponseEvent
from ...event.info_task_progress_event import InfoTaskProgressEvent
from ...event.transport_disconnected_event import TransportDisconnectedEvent
from ...event.write_event import WriteEvent
from ...hidpp.protocol import build_msg, pack_params
from ...model.logi_device import LogiDevice
from ...subscriber.subscriber import Subscriber
from ...topic.topics import Topics

log = logging.getLogger(__name__)

RESPONSE_TIMEOUT = 2.0
ERROR_RETRY_DELAY = RESPONSE_TIMEOUT


class InfoTask(ABC, Subscriber, Thread):
    """Base class for device info tasks that subscribe to hid_event and wait for HID++ responses.

    The hid_event subscription is released when run() completes; a subclass overriding run() must preserve that.
    """

    def __init__(
        self,
        step_name: str,
        device: LogiDevice,
        topics: Topics,
        request_id: int,
        sw_id: int,
    ) -> None:
        super().__init__(daemon=True)
        self._step_name = step_name
        self._device = device
        self._topics = topics
        self._response_queue: queue.Queue = queue.Queue()
        self._sw_id = sw_id
        self._request_id = (request_id & 0xFFF0) | self._sw_id
        self._expected = self._call_of(self._request_id)
        self._aborted = Event()
        self._error_replied = False
        self._subscription = topics.hid_event.subscribe(self)

    def notify(self, event) -> None:
        if self._is_own_disconnect(event):
            # A reply after this belongs to whatever runs on reconnect, not to this task.
            self._aborted.set()
            self._response_queue.put(None)
            return
        if self._aborted.is_set():
            return
        if (
            isinstance(event, (HidppResponseEvent, HidppErrorEvent))
            and event.slot == self._device.slot
            and event.pid == self._device.pid
            and event.sw_id == self._sw_id
            and (event.feature_index, event.function) == self._expected
        ):
            self._response_queue.put(event)

    def run(self) -> None:
        try:
            already_done = self._step_name not in self._device.pending_steps
            if not already_done:
                try:
                    self.doTask()
                except Exception:
                    log.exception(f"Unhandled error in task {self._step_name} for wpid=0x{self._device.wpid:04X}")
            success = already_done or self._step_name not in self._device.pending_steps
            if not success and self._error_replied:
                self._aborted.wait(ERROR_RETRY_DELAY)
            if success and self._device.connected:
                self._fire_dependent_steps()
            if self._aborted.is_set() and not success:
                log.debug(f"{self._step_name} for wpid=0x{self._device.wpid:04X} aborted: device disconnected")
            self._topics.info_progress.publish(
                InfoTaskProgressEvent(
                    slot=self._device.slot,
                    pid=self._device.pid,
                    step_name=self._step_name,
                    success=success,
                    device=self._device,
                    aborted=self._aborted.is_set(),
                )
            )
        finally:
            self._topics.hid_event.unsubscribe(self._subscription)

    @abstractmethod
    def doTask(self) -> None: ...

    def _send_request(self, *params, request_id: int | None = None) -> None:
        # Anything still queued predates this request, so _wait_response would hand it back as if
        # it were the answer. Tasks that issue sequential request/wait pairs (chunked name reads,
        # getCidInfo sweeps) would then splice a late reply in at the wrong offset and silently
        # record the wrong data, where a clean timeout is the honest outcome.
        self._drain_responses()
        if self._aborted.is_set():
            return
        params_bytes = pack_params(params)
        rid = ((request_id & 0xFFF0) | self._sw_id) if request_id is not None else self._request_id
        # Peer apps (e.g. Logi Options+) reuse our sw_ids, so only a reply to the call just sent is ours.
        self._expected = self._call_of(rid)
        msg = build_msg(self._device.slot, rid, params_bytes)
        self._topics.write.publish(WriteEvent(slot=self._device.slot, pid=self._device.pid, hid_message=msg))

    @staticmethod
    def _call_of(request_id: int) -> tuple[int, int]:
        return request_id >> 8, (request_id >> 4) & 0x0F

    def _wait_response(self, timeout: float = RESPONSE_TIMEOUT) -> HidppResponseEvent | HidppErrorEvent | None:
        if self._aborted.is_set():
            return None
        try:
            response = self._response_queue.get(timeout=timeout)
        except queue.Empty:
            return None
        if isinstance(response, HidppErrorEvent):
            self._error_replied = True
        return response

    def _drain_responses(self) -> None:
        while True:
            try:
                stale = self._response_queue.get_nowait()
            except queue.Empty:
                return
            if stale is None:
                continue
            log.debug(f"Discarding stale {type(stale).__name__} for {self._step_name} sw_id={self._sw_id}")

    def _is_own_disconnect(self, event) -> bool:
        if isinstance(event, TransportDisconnectedEvent):
            return event.pid == self._device.pid
        return (
            isinstance(event, DeviceConnectedEvent)
            and not event.link_established
            and event.pid == self._device.pid
            and event.slot == self._device.slot
            and event.wpid == self._device.wpid
        )

    def _fire_dependent_steps(self):
        log.debug(f"No dependent steps for {self._step_name}")
