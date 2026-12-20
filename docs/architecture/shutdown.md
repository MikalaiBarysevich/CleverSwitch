# Shutdown cleanup

`discovery.discover()` owns the teardown order in its `finally` block. Each step runs through
`_run_quietly` so one failure cannot skip the rest:

1. Stop the edge and swipe readers, so no queued gesture can send a switch during cleanup.
2. Stop the hotplug backend.
3. Un-divert the Easy-Switch keys (`_undivert_all`).
4. Close every `DeviceLink` (`LinkManager.close_all`).

## Un-divert wait

The old cleanup published `SetReportFlagEvent(enable=False)` and slept for a fixed delay. That
could close links before the asynchronous flags/write pipeline had actually attempted the
writes, or made every shutdown pay the delay even when nothing needed cleanup.

Cleanup now waits for the real per-link write attempts:

- A registered device needs cleanup when it has `REPROG_CONTROLS_V4`, has
  `KEY_FLAG_DIVERTABLE`, and is not in analytics mode (`KEY_FLAG_ANALYTICS`). Analytics and
  non-divertable devices are skipped.
- For each eligible device with a present `DeviceLink` (`LinkManager.link_for(pid)` and
  `DeviceLink.present`), discovery publishes a `SetReportFlagEvent(enable=False)` carrying a
  completion callback. Missing and disconnected/parked links are skipped, because there is no
  transport to attempt a write on.
- `SetReportFlagSubscriber` forwards the callback on every `WriteEvent` it produces.
  `DeviceLink.notify()` calls the callback in a `finally` block after its actual GATT/HID write
  attempt returns, so a dropped, skipped, or failed write still counts as attempted.
- Discovery waits on a single `threading.Event` until every expected write attempt has called
  back, bounded by `_UNDIVERT_TIMEOUT`. The wait is event-driven (no polling and no fixed sleep);
  on expiry it logs how many attempts are still outstanding and teardown continues to close the
  links. If no device needs cleanup, it returns without publishing or waiting.
- Multiple devices are counted per write attempt (`HOST_SWITCH_CIDS` per device), including
  multiple receiver slots sharing one `DeviceLink`.

Only the write attempt is awaited, not a device response or `setCidReporting` echo. A hung
channel or a stalled subscriber is bounded by the timeout; links are still closed afterwards.

## Re-divert guard

`SetReportFlagSubscriber` receives the shutdown predicate (`shutdown.is_set` in
`app_setup.py`). Once shutdown begins it ignores every `SetReportFlagEvent(enable=True)`, while
still processing the cleanup `enable=False` events. This blocks queued reconnects, GATT re-arms,
external-unset restores, analytics fallbacks, or wireless-status re-arms from re-diverting keys
after cleanup has started. `GattChannel` continues to stay silent when a session ends because of
shutdown, and the gesture readers and `HostChangeSubscriber` already refuse work once the
shutdown event is set.
