# Device lifecycle

```
discovery.discover()
  ├── hotplug/backend_factory.create_backend() → HotplugBackend, one per platform (nothing polls):
  │     Linux: NetlinkHotplugBackend — udevd's netlink group (2, after rules ran, so the uaccess ACL
  │     is already applied), root-sent messages only, hidraw add/remove → pid from DEVPATH; ENOBUFS →
  │     HotplugResyncEvent; any other socket error re-checks every device and retries after 0.5 s,
  │     stopping hotplug for good after 5 consecutive failures.
  │     macOS: IOKitHotplugBackend — an IOHIDManager matching Logitech's vendor id, scheduled on its
  │     own CFRunLoop thread; matching/removal callbacks read only ProductID (the IORegistry entry is
  │     already gone on removal; IOHIDDeviceRef values are reused, so never key by the ref). The
  │     manager is never opened, so it needs no Input Monitoring permission.
  │     Windows: CfgMgrHotplugBackend — CM_Register_Notification for GUID_DEVINTERFACE_HID; the
  │     callback runs on a system thread pool, parses the pid from the interface's symbolic link
  │     (USB `VID_046D&PID_xxxx`, BLE `VID&02046D_PID&xxxx`) and publishes. A switched-away BT
  │     device's interfaces are removed, so no extra Bluetooth signal is needed. stop() must never
  │     run on a callback: CM_Unregister_Notification waits for callbacks in flight.
  │     No backend for the platform, or one that cannot start → HotplugError →
  │     exit 1. Publishes HidNode{Added,Removed}Event(pid) on the hotplug topic
  ├── one HotplugResyncEvent after the backend is registered (startup sweep)
  ├── LinkManager (hotplug subscriber, single drain thread): every event re-enumerates its pid with
  │     hidapi — the event only says where to look — and creates the pid's link the first time,
  │     otherwise calls DeviceLink.update(collections). Links are parked, never destroyed
  └── link_factory.create_link(pid, collections) → DeviceLink — one per HID product id
      ├── update(collections): one HidChannel per (usage_page, usage), created on first sight;
      │     listed collections are attach(path)ed, missing ones detach()ed
      ├── HidChannel — one reader thread per HID collection (Bluetooth ones write output reports);
      │     driven by attach/detach (latest command wins; it sleeps when it has nothing to open);
      │     reports every open/close to DeviceLink.on_hid_state_changed (non-blocking). A failed
      │     open retries after 1/2/4/8/16 s, then waits for the next attach. A failed read, or a
      │     failed reopen after a write failure, closes the handle and waits for the next attach —
      │     unless an attach arrived since the open (Windows keeps one path across a quick drop and
      │     return), then it reopens at once. A failed write only reopens the handle quietly
      ├── GattChannel — macOS Bluetooth only (and only when bleak imports); see the BLE section
      ├── EventListener (thread, reads raw bytes → parses → publishes to hid_event)
      ├── the only write-topic subscriber for that pid: GATT first when subscribed, otherwise the
      │     HID collection its WriteRouter picks (ReportIdWriteRouter on Windows, where short/long
      │     reports are separate collections; first channel elsewhere) via HidChannel.submit()
      └── owns presence: the device is present while EVERY collection is open (and, for a Windows
            receiver, both its short and long HID++ collections have been listed — they arrive as
            separate events, so an early enumeration can see just one), and only changes
            are emitted (through EventListener.emit, in order with raw reports), so a
            multi-collection device connects and disconnects once:
            ├── TransportConnectedEvent(pid, "receiver") → ReceiverArmingSubscriber enables
            │     HID++ notifications + enumerates paired devices → DeviceConnectedEvent(s)
            ├── TransportConnectedEvent(pid, "bluetooth") → TransportConnectionSubscriber
            │     → DeviceConnectedEvent(slot=0xFF, wpid=pid)
            └── TransportDisconnectedEvent(pid, connection_type) → TransportConnectionSubscriber:
                  ├── bluetooth → DeviceConnectedEvent(slot=0xFF, wpid=pid, link_established=False),
                  │     independent of the registry
                  └── receiver → one DeviceConnectedEvent(link_established=False) per registered device
                        on that pid

## Native HID enumeration

`enumerate_hid_devices()` holds `_ENUM_LOCK` while HIDAPI builds the list, Python copies the device records, and HIDAPI frees the list. `_enumerate_locked()` keeps the original head and frees it in `finally`, so a failure partway through the walk releases the entire list before the exception reaches the caller.

## Interruptible reads

Release builds pin HIDAPI 0.16.0. With all three read-interrupt functions available, a
channel can wait indefinitely for input. Linux and macOS retain the 100 ms timeout
when the library lacks the full interrupt API.
The reader owns open, reopen and close. A writer registers before waking the reader so
another read cannot get ahead of it. Lifecycle commands also wake a read, including
one about to start. The transport serializes interrupt, query and clear against one
another and handle destruction. Only the reader clears a sticky interrupt after the
read returns. It delivers any report returned during that race and treats an interrupted
wait as a wake-up, without publishing a disconnect.

An interrupted read and a disconnect can both return `-1`. If the interrupt flag
is set, the reader clears it and checks once with a zero timeout while the handle
is still reserved. The retry runs outside the condition lock, so shutdown can
signal the channel even if a driver stalls. A persistent failure triggers recovery.
The reader delivers queued data or completes the wake-up on an empty read.
Error text is only used for diagnostics.
Write failures request recovery only for the transport that attempted the write;
a replacement connection must remain undisturbed. Writes to that transport stay
suppressed until the reader finishes reopening it or withdraws it.

Windows requires HIDAPI 0.16.0+ because `hid_close` must wait for pending read
cancellation before freeing the buffer and `OVERLAPPED` structure. Every open and
reopen calls `hid_winapi_set_write_timeout` with `INFINITE` before publishing
the handle. With the default one-second
timeout, `hid_write` can return while the kernel still uses its buffer and `OVERLAPPED`
structure. Waiting for completion keeps both alive under the transport's exclusive
lock. A DLL missing this API is rejected at load time.

## Design note: transport ordering and stale addresses

- **One serialized transport subscriber.** Bluetooth connect and disconnect both go through the single
  `TransportConnectionSubscriber`. One topic queue preserves their order, so a rapid connect/disconnect cannot
  let the direct connect execute after the disconnect. `event.connection_type` selects the path explicitly:
  Bluetooth connect/disconnect is handled directly from the event (no registry lookup), while receiver
  disconnect fans out to registered devices by pid. A Bluetooth device already in the registry is never also
  fanned out as a receiver device.
- **Cached offline notifications do not register stale addresses.** A cached device absent from the registry
  is only registered on `link_established=True`; an offline pairing notification for it is ignored just like a
  new offline device. Before a cached device is published in the registry its `slot` and `pid` are updated to
  the connection event, so concurrent readers never see the stale cached address, and eviction runs once
  before registration. A successful registration/address update evicts any other device already owning that
  `(pid, slot)` regardless of its `connected` flag, keeping one owner per address and preventing duplicate
  writes to a reused slot. The displaced owner is marked disconnected so the orchestrator cannot retry its
  pending tasks; a stale task for a disconnected or evicted device does not fire dependent steps or publish a
  re-arm.
- **Disconnects are address-scoped.** A disconnect for an old `(slot, pid)` after a device moved to a new
  address does not clear the new connection in `DeviceConnectionSubscriber`, does not fire a DISCONNECT hook in
  `EventHookSubscriber`, and does not abort an in-flight `InfoTask` for the new address.

## Shutdown

`discovery.discover()` waits for the shutdown event, sets the shutdown event before teardown,
stops both gesture readers, stops the hotplug backend, publishes un-divert requests, waits
boundedly for every link with a usable write channel (`DeviceLink.has_write_channel`) to attempt
its writes, and closes all links. `SetReportFlagSubscriber` ignores `enable=True` requests once
shutdown is set. See [shutdown.md](shutdown.md) for the per-link wait and edge cases.

DeviceConnectionSubscriber.notify(DeviceConnectedEvent)
  ├── known device + stale-address disconnect → ignored (device stays connected at its current address)
  ├── idempotence: skips if logi_device.connected == event.link_established and (slot, pid) equal the
  │     event's (absorbs duplicates, e.g. from the disconnect fan-out)
  ├── new device + cache hit → cached LogiDevice updated to the event address and registered, then
  │     reconnection path (skips discovery); only for link_established=True (offline cached notifications
  │     are stale pairings)
  ├── new device + link_established=True  → LogiDevice registered (any other entry in the same (pid, slot)
  │     is marked disconnected and unregistered first, even if its connected flag was stale),
  │     DeviceInfoRequestEvent published
  ├── new device + link_established=False → skipped (stale pairing entry from receiver enumeration)
  └── reconnect → logi_device.connected updated, SetReportFlagEvent re-published if supported_flags known,
        DeviceInfoRequestEvent published only for still-pending_steps

DeviceInfoSubscriber.notify(DeviceInfoRequestEvent)
  └── starts InfoTask threads: CidReportingFeatureTask, ChangeHostFeatureTask, NameAndTypeFeatureTask, FriendlyNameFeatureTask

InfoTask (Thread + Subscriber)
  ├── doTask() — sends HID++ requests via write topic, blocks on response queue
  ├── on success: removes step from device.pending_steps, fires dependent tasks
  └── publishes InfoTaskProgressEvent to info_progress

InfoTaskOrchestrator.notify(InfoTaskProgressEvent)
  ├── success + pending_steps empty → cache.save(device), logs "Device fully discovered" (once per wpid).
  │     friendly_name is never back-filled from name; display_name already falls back to it.
  └── failure + device.connected → retries the task immediately, up to MAX_DISCOVERY_ATTEMPTS (5)
        for the steps in _CAPPED_STEPS (CHANGE_HOST, CID_REPORTING, NAME_AND_TYPE, FRIENDLY_NAME,
        FIND_ES_CIDS_FLAGS, GET_DEVICE_TYPE, GET_DEVICE_NAME, GET_DEVICE_FRIENDLY_NAME);
        on exhaustion logs once at CRITICAL and keeps running. Any step not in the set retries unbounded.
        A task that failed after an error reply reports it only after ERROR_RETRY_DELAY (2s), so a
        device that answers everything with an error (a receiver's 0x09 for an unreachable device)
        is retried at the pace of a timeout, not in a hot loop.
        The step stays in pending_steps, so the device is never cached and gets a fresh budget
        when DeviceInfoRequestEvent arrives (the orchestrator's second subscription, on
        device_info) — two subscriptions mean two drain threads, hence the lock on _attempts.
```

## macOS autorelease pools

On macOS, the `HidChannel` reader thread survives reconnects. Temporary Foundation objects
created by hidapi can accumulate on that thread until it exits. `HIDTransport` wraps each
`hid_open_path()` and `hid_close()` call in a separate `objc.autorelease_pool()` so those
objects are released promptly, even if the call fails. Reads and writes stay outside the pools.
The wrapper does nothing outside macOS or when PyObjC is unavailable.

## Receiver enable-notifications message

`ReceiverArmingSubscriber` (`subscriber/receiver_arming_subscriber.py`) sends `ENABLE_HIDPP_NOTIFICATIONS_MESSAGE` (SET_REGISTER 0x00 with `r1=0x09`: wireless notifications + software present) before the enumeration message. The receiver's register 0x00 is RAM-only and defaults to 0 at USB power-up, which blocks 0x41 device-connection notifications. Without enabling first, fresh-plugged receivers (notably on macOS) deliver no connection events. It reacts to the `TransportConnectedEvent(connection_type="receiver")` that `DeviceLink` emits whenever the receiver becomes present, so notifications are re-armed automatically after USB re-plug.
