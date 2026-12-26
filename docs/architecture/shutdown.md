# Shutdown cleanup

`discovery.discover()` owns the teardown order in its `finally` block. It sets
`app_context.shutdown` before any cleanup step, so stopping guards are active even when an
exception starts teardown without a shutdown signal. Each step runs through `_run_quietly` so
one failure cannot skip the rest:

1. Stop the edge and swipe readers, so no queued gesture can send a switch during cleanup.
2. Stop the hotplug backend.
3. Un-divert the Easy-Switch keys (`_undivert_all`).
4. Close every `DeviceLink` (`LinkManager.close_all`).

`HidChannel.close()` stops accepting new writes and signals both the disconnected wait
and any interruptible native read. On older Linux and macOS HIDAPI builds the current
read expires within its normal 100 ms timeout.
The reader closes its own handle in `finally`. If the two-second join expires, the
caller logs a warning and continues teardown. A stalled reader retains its handle until
it exits; closing it from another thread could free memory still in use by native I/O.

On Windows a stalled native write may hold the transport indefinitely. The daemon
writer and reader retain the handle until the driver completes the operation or
the process exits. Neither the un-divert deadline nor the reader join depends on
the writer releasing its lock.

## Un-divert wait

The old cleanup published `SetReportFlagEvent(enable=False)` and slept for a fixed delay. That
could close links before the asynchronous flags/write pipeline had actually attempted the
writes, or made every shutdown pay the delay even when nothing needed cleanup.

Cleanup now waits for the real per-link write attempts:

- A registered device needs cleanup when it has `REPROG_CONTROLS_V4`, has
  `KEY_FLAG_DIVERTABLE`, and is not in analytics mode (`KEY_FLAG_ANALYTICS`). Analytics and
  non-divertable devices are skipped.
- For each eligible device with a `DeviceLink` that has a usable write channel
  (`LinkManager.link_for(pid)` and `DeviceLink.has_write_channel`), discovery publishes a
  `SetReportFlagEvent(enable=False)` carrying a completion callback. A link is usable while any
  HID collection is connected or GATT is subscribed, so a partially disconnected receiver still
  gets best-effort cleanup. Missing links and links with no usable write channel are skipped.
- `SetReportFlagSubscriber` forwards the callback on every `WriteEvent` it produces.
  `DeviceLink.notify()` calls the callback in a `finally` block after its actual GATT/HID write
  attempt returns, so a dropped, skipped, or failed write still counts as attempted.
- Discovery waits on a single `threading.Event` until every expected write attempt has called
  back, bounded by `_UNDIVERT_TIMEOUT`. The wait is event-driven (no polling and no fixed sleep);
  on expiry it logs how many writes are still incomplete and teardown continues to close the
  links. If no device needs cleanup, it returns without publishing or waiting.
- Multiple devices are counted per write attempt (`HOST_SWITCH_CIDS` per device), including
  multiple receiver slots sharing one `DeviceLink`.

Only the write attempt is awaited, not a device response or `setCidReporting` echo. A hung
channel or a stalled subscriber is bounded by the timeout; links are still closed afterwards.

## Re-divert guard

`SetReportFlagSubscriber` receives the shutdown predicate (`shutdown.is_set` in
`app_setup.py`). Once shutdown begins it ignores every `SetReportFlagEvent(enable=True)`, while
still processing the cleanup `enable=False` events. Because `discover()` sets `shutdown` before
teardown starts, this also covers exceptional teardown. It blocks queued reconnects, GATT
re-arms, external-unset restores, analytics fallbacks, or wireless-status re-arms from
re-diverting keys after cleanup has started. `GattChannel` continues to stay silent when a
session ends because of shutdown, and the gesture readers and `HostChangeSubscriber` already
refuse work once the shutdown event is set.
