# Swipe switch

Hold a modifier and move the mouse a configured distance in a mapped direction.
CleverSwitch requests a host change as soon as the threshold is crossed, using the same device-switching
path as edge switch. The gesture uses relative mouse reports, so it works with the cursor pinned at a screen
boundary or locked by an application, provided the application has not exclusively grabbed the input device.

Windows uses Raw Input, macOS uses IOHIDManager, and Linux uses the kernel's evdev interface. All three
feed the same detector without consulting cursor position. The Linux reader needs readable evdev nodes
and libevdev but has no desktop, compositor, init-system, or udev-daemon requirement.

## Configuration

The installers run swipe setup independently after the edge prompt. The existing bundled helpers
(`scripts/edge_switch_setup.sh` and `scripts/windows/configure_edge_switch.ps1`) share the modifier,
host and section-replacement logic. Replacing a section drops its nested keys up to the next top-level
key, including keys after comments inside the section, while preserving comments and unrelated config.
Ctrl and 200 counts are wizard suggestions only. With no mapped directions the installer leaves the
config untouched.

```yaml
swipe_switch:
  modifier: [ctrl, alt]
  distance_counts: 200
  cooldown_ms: 1000
  directions:
    right: 2
```

| Key | Contract |
|---|---|
| `enabled` | Boolean. A missing or null section is off; a mapping is enabled by default. `false` leaves the reader unopened. |
| `modifier` | Required. Same names and list syntax as `edge_switch`. Left and right variants satisfy the same modifier; extra modifiers prevent a match. |
| `distance_counts` | Required positive integer, up to 100,000. The example is a starting point, not a default. |
| `cooldown_ms` | Optional integer from 0 to 60,000; defaults to 1,000. `0` turns off the time delay and leaves the release requirement in place. |
| `directions` | Required mapping from `left`, `right`, `up`, or `down` to Easy-Switch channels 1–3. Omitted directions do nothing. Convert hosts to zero-based indices at parse time. |

Malformed sections, invalid `enabled`, missing or invalid required values, or no
valid direction mappings disable swipe and explain why in the log. Bad individual direction/host mappings
are skipped. A bad cooldown falls back to 1,000 ms with a diagnostic, as for edge switch. Reject YAML
booleans as integers and warn on unknown keys. Read the section once at startup.

Edge and swipe may share a chord. The readers keep their own latches and cooldowns, so both can
request a host change if one movement meets both gestures' conditions. Chords that are strict subsets
of one another get a warning: the shorter chord can match as the longer one is pressed or released.
Both remain enabled.

## Gesture contract

The threshold is in **unaccelerated relative device counts**. At 1,000 DPI, 200 counts is about 5 mm; at
3,200 DPI it is about 1.6 mm. Pointer speed, acceleration, display scaling, and cursor position have no
effect. There is no velocity or time-window requirement. Use a chord you do not normally hold while moving
the mouse. Scroll, cursor warps, and absolute-only input (most touchpads, tablets, and some remote-desktop
pointers) do not contribute.

| State | Transitions |
|---|---|
| Unready | Wait for trusted initial state from devices that together supply the configured modifiers and a relative pointer. If any configured modifier is already down, go to Waiting for release. Otherwise go to Ready. A snapshot never arms the gesture. |
| Ready | Enter Tracking only when a live modifier **press** completes the exact chord with no button down. If an extra modifier or a button is held while a configured key is down, go to Waiting for release. Releasing an extra key or button cannot start a gesture. |
| Tracking | Start every pointer's displacement at zero. If the aggregate modifier state stops matching or a button goes down, discard motion and end the attempt. A mapped threshold hit also ends the attempt. In either case go to Waiting for release unless every configured key is already up. |
| Waiting for release | Ignore motion until **all** configured keys are up across readable devices, then return to Ready. For Ctrl+Alt, releasing and re-pressing Alt while Ctrl stays down does not rearm. Tapping Shift while holding Ctrl does not rearm a fired Ctrl swipe. |

Track physical modifier keys and pointer buttons per input node; combine their held state across nodes.
Holding Ctrl on two keyboards counts as Ctrl until both release it. Match Linux key codes as reported
by evdev; desktop layout remaps apply only if a readable device emits the
remapped codes. Ignore key autorepeat. A mouse button pressed and released during a hold still cancels
it; a button press after a switch request cannot undo that request. On loss of trusted input state,
return to Unready, discard displacement, and require a new chord after reconciliation.

On each complete relative motion report, add signed `dx` and `dy` to the sums for that pointer only.
The larger absolute sum chooses the axis; horizontal wins ties. Positive X is right and positive Y is down.
If the dominant direction is mapped and its magnitude is at least `distance_counts`, consume the gesture.
Emit exactly one request and start the monotonic cooldown if no cooldown is active. A hit during cooldown
is consumed without extending the deadline; expiry alone never triggers work. Two mice moving 100 counts
each do not make a 200-count swipe. A movement of 150 right followed by 150 left totals zero if the
threshold was not reached on the way out. A dominant unmapped direction continues tracking net movement
without falling back to the other axis.

### Host handoff

The release latch is local. A keyboard already held when a reader takes its initial snapshot is blocked,
but a receiver or Bluetooth stack can deliver the still-held key as an ordinary down event after that
snapshot. The destination cannot reliably distinguish that event from a new physical press. With immediate
commit, the departure host can also miss the key-up. No synthetic release, timed guess about arrival, or
inter-host coordination is part of this design.

For two hosts, configure only `right: 2` on host 1 and only `left: 1` on host 2. Continuing in the same
direction then cannot send the devices straight back. Reversing while the key is still held can still
trigger the other host if it treated the arrival as a fresh key press. On either transport, if a modifier
appears stuck on the host you left, tap that key when you return.

## Architecture

```
relative reports → SwipeSink → SwipeDetector → topics.swipe: SwipeEvent(direction)
  → SwipeSwitchSubscriber → topics.hid_event: HostChangeEvent(source=SWIPE, target_host=…)
  → HostChangeSubscriber → existing write path
```

Keep the detector independent of I/O and pass it an injectable monotonic clock. The reader keeps key and
button state and hands the detector aggregate state, live presses and complete relative motion reports.
Only accepted directions cross the topic; keyboard events and motion samples stay on the reader's thread.
Add `Topics.swipe` with a default factory. Wire `SwipeSwitchSubscriber` only when enabled. It maps the
direction to a zero-based host, checks shutdown, and publishes `HostChangeEvent(slot=0, pid=0, …)`.
`HostChangeSubscriber` remains the only host-change sender. Treat `SwitchSource.SWIPE` like `EDGE` for
representative-device selection and export `CLEVERSWITCH_SWITCH_SOURCE=swipe`. As for edge switch, a hook
means a request was made, not that every device acknowledged it.

Reuse `LoopEdgeBackend`'s thread, attempt, wake, and close logic by parameterizing its trigger publisher and
label. Keep an edge wrapper so its callers, defaults, and diagnostics remain intact. Start Linux and macOS swipe
independently in `discovery.discover()`; reader startup failures leave edge and device switching running.
Retry a failed reader on the existing device-connected notification. A healthy reader handles input-node
hotplug itself. Use a fresh detector on reader restart; neither partial displacement nor its local cooldown
survives that restart. On daemon shutdown, stop both gesture readers before un-diverting. Preserve the
existing shutdown checks on publication and dispatch, including for queued events.

## Linux reader

Use [evdev](https://docs.kernel.org/input/input.html#evdev) via a thin libevdev binding. libevdev provides
capability checks, the kernel's initial key/button state and stream resynchronization without the need for
libinput or udev. The project's current `SeatState` starts empty and consumes key/button events; it is not
a state snapshot. Extending the existing udev-backed libinput loop would still leave discovery and
snapshot work. XI2 can supply driver-dependent raw motion on X11, but it does not cover native Wayland or
a console. Choose one Linux input path and reuse the edge-switch lifecycle and host-switch path around it.

### Devices, permissions, and lifetime

1. Subscribe to the kernel `NETLINK_KOBJECT_UEVENT` multicast group 1 before the initial scan of
   `/dev/input/event*`. Accept `input` add/remove notifications for evdev nodes only from the kernel
   (sender port ID 0), and reconcile against the current filesystem. Use inotify on `/dev/input` for
   node and permission changes; watch its parent if the directory is absent.
   This covers nodes made accessible after the kernel event. A lost-event
   indication or watch loss triggers watch repair and a rescan. Do not use a periodic scan.
2. Discover all readable event nodes and deduplicate by identity. Open candidates read-only, nonblocking,
   and close-on-exec. Retain nodes with modifier keys, relevant mouse buttons, or `REL_X` /
   `REL_Y` pointer motion. Watch all modifier codes even if they are outside the configured chord. A
   device can supply more than one role. Keep physical key identities per node and distinguish a
   reopened node from its previous generation, even if the kernel reuses its name. Never grab devices
   or inject events.
3. If the readable nodes cannot supply the chord or a relative pointer, report the missing
   capability once per change and keep the watcher alive. The exact chord and drag guard can only
   see accessible devices.
   A later permission or device change triggers a new open attempt. When access changes on an open
   node, re-evaluate it rather than assuming an ACL change revoked the old file descriptor. On unplug
   or a fatal device read error, unregister and close that node, discard its held state, and reconcile.
   An `eventN` reused by a different device inherits no state. Treat `ENODEV` as unplug: wait for a
   device or permission notification before retrying that identity. For other read or sync errors, allow one
   immediate reopen per identity with a new generation and full snapshot. Restore the retry only after
   a live `SYN_REPORT` from that node (including typing or scrolling) or an external change. Neither a successful
   open nor an empty bootstrap drain proves recovery. Internal rescans must not reopen other failed
   nodes in a loop.
4. Run all native descriptors and the existing shutdown wake pipe on one blocking event loop. Device
   floods must not starve the keyboard, hotplug, or stop pipe; drain bounded batches and revisit any
   events buffered inside libevdev before sleeping. Skip unrelated devices without logging keystrokes or
   motion. Close all descriptors on the owning thread.

On a typical single-seat system, the existing Logitech input rule may already grant access. It does not
grant access to a non-Logitech laptop keyboard just because the mouse is Logitech. Prefer narrow,
device-specific permissions; don't run CleverSwitch as root or change permissions from the daemon.
The reader combines all readable devices across seats, including virtual devices from remappers.
Changing an exclusive grab while swipe is running is unsupported: a passive reader
may stop seeing a keyboard's transitions even while it still receives motion from another device.
Window focus and desktop lock alone do not suspend the reader.

**Application portability boundary.** The current CleverSwitch HID discovery listens for udev's group 2
notifications. The swipe reader can discover evdev devices without a udev daemon, but that does not make
the existing HID transport portable by itself. Before claiming end-to-end hotplug on a udev-less
installation, verify `hid_enumerate` and host changes on that setup. If existing HID discovery misses
reconnects, add a separate Linux HID hotplug path that publishes the existing `HotplugResyncEvent` on
kernel `hidraw` or node-permission changes. A working `hidapi` backend and device access are still
prerequisites. Test with actual devices before expanding the documented support matrix.

### Frames, snapshots, and recovery

- Take an initial held-state snapshot through libevdev and reconcile pending state before enabling
  gestures. Initialize each fd with `libevdev_new_from_fd` and read held state via
  `libevdev_get_event_value`; use forced sync when an existing fd needs a fresh snapshot. Use the same
  reconciliation after participating-device changes and loss of state. Never treat
  state read from a snapshot, queued bootstrap events, or synthetic sync deltas as new presses.
- Read only relevant `EV_KEY` transitions and signed `EV_REL` X/Y motion for the gesture. Collect both
  axes until `SYN_REPORT` before classifying a direction. A frame with a modifier or mouse-button
  transition is applied to control state first and contributes no motion. Wheel axes and `EV_ABS`
  never contribute. Ignore autorepeats and irrelevant keys.
- Set a common `CLOCK_MONOTONIC` timestamp on all participating fds. After collecting frames, check
  readiness once more without blocking for control sources that became readable during the drain.
  Leave nodes that exhausted their read budget for the next dispatch. Merge complete frames in the
  batch by timestamp, preserving order within each fd. At equal timestamps, handle
  control changes before motion where fd order permits; require counted motion to be strictly later
  than the arming press. Discard motion older than the last reset, arm or previous frame from that
  pointer. A newer report from another pointer cannot invalidate a correction. If a node cannot supply the
  common clock, report it and don't use it. Separate kernel queues cannot guarantee physical ordering
  of near-simultaneous input across devices; do not hold past events indefinitely to try to recover it.
  Ordering is bounded by the dispatch batch in this implementation. A control transition still queued
  behind the read budget can arrive after a later motion frame has already fired.
- Check the collected batch for `SYN_DROPPED` before delivering its frames to the detector. On loss,
  discard partial and queued gesture motion and reconcile using libevdev sync mode and its key/button
  state. Lost relative deltas cannot be reconstructed. An out-of-order control change older than the
  most recently processed frame also cancels the hold and forces reconciliation; an already-published
  request cannot be recalled. Resume only from a trusted state, with a fresh press after all held
  configured modifiers have been released.

See the kernel's [input event codes](https://docs.kernel.org/input/event-codes.html) for frame and loss
semantics, and the [libevdev event API](https://www.freedesktop.org/software/libevdev/doc/latest/group__events.html)
for snapshot and sync behavior.

## Windows and macOS readers

**Windows.** Share the existing Raw Input window. [Registration is process-wide per device class][raw-registration],
so a second window would steal input from edge switch. Keep edge's burst-end position/state sampling.
For swipe, read `WM_INPUT` through `GetRawInputData` in delivery order and register for device removal.
Check that `MOUSE_MOVE_ABSOLUTE` is clear: [`MOUSE_MOVE_RELATIVE` is zero][raw-mouse]. Preserve left/right
make/break identities per `hDevice`; button transitions cancel motion in the same report. Use global
pressed-state sampling only as a conservative startup/resync gate; it cannot assign keys to devices.
When swipe is enabled, monitor desktop switches through `EVENT_SYSTEM_DESKTOPSWITCH` and session
changes through `WM_WTSSESSION_CHANGE`. Either transition clears held controls, partial displacement
and any pending edge burst. Resume swipe only after the input desktop is active, the Raw Input queue
has drained and global modifier and button state is neutral. This prevents a missed release on the
lock screen from leaving a gesture armed. If Windows session notifications are unavailable at login,
keep the desktop hook active and retry registration on a desktop switch rather than on mouse reports.
When both gestures are enabled, discovery passes the edge configuration into the swipe backend instead
of starting a second reader. Each attempt creates both sinks anew. A shared Raw Input failure affects
both gestures on Windows. Test removal with held keys, desktop/session switches and a pinned cursor.

**macOS.** A passive IOHIDManager on its own thread matches keyboard, keypad, mouse and pointer
collections. Group those usages in one `DeviceUsagePairs` dictionary. Separate matching dictionaries
can create multiple device objects and input queues for one composite device, some of which remain
allocated after disconnection. Filter values to physical modifiers, buttons and Generic Desktop X/Y, ignoring absolute
axes. After one blocking Core Foundation dispatch, collect up to 32 immediately available dispatches.
Group each device's consecutive values by timestamp and report ID, then merge report queues by timestamp,
giving controls priority on ties while preserving per-device order. A control older than the last processed
report invalidates the batch's remaining input. Check motion timestamps per pointer so a second
mouse cannot suppress a delayed correction. On startup, device changes or stale controls, reset held
state and wait for neutral Quartz HID flags and buttons. Reject reports at or before the snapshot's
`mach_absolute_time()` cutoff so a queued historical press cannot arm a swipe. Device references
can be reused, so reset per-device state too. The reader reuses the interruptible Quartz run loop without
installing an event tap. Input Monitoring denial or input callback failure ends the attempt. Verify
background delivery, Bluetooth and receiver input, and coexistence with the edge tap on hardware.

[raw-registration]: https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-registerrawinputdevices
[raw-mouse]: https://learn.microsoft.com/en-us/windows/win32/api/winuser/ns-winuser-rawmouse

## Build and verification

Installers must finish both gesture wizards before enabling automatic startup. The startup helpers
can launch the daemon immediately, and each daemon reads the gesture configuration only once.

Native libraries load only on the selected platform. Use fake readers for frame, recovery, and lifecycle
tests, then verify actual input delivery and host changes on hardware.

| Level | Acceptance checks |
|---|---|
| Detector | First report at or beyond threshold, below threshold, four directions and ties, unmapped dominant axis, signed reversals, two independent mice, extra modifiers, button press/release, Ctrl+Alt partial release, two keyboards with the same held modifier, and a cooldown hit followed by expiry while still held. |
| Reader | Startup and resync with modifiers or buttons down; startup press/release backlog; both axes in one frame; interleaved or equally timestamped keyboard/pointer frames; stale frames; `SYN_DROPPED` during a hold; hot-unplug and event-number reuse; lost hotplug notification; input permissions granted or removed later; stop during a motion burst. |
| Pipeline | Malformed swipe config leaves edge and device switching running. A mapped swipe yields one request through the real topic/subscriber path and one normal write per eligible device. Verify hook source, no-device behavior, both features enabled with a shared chord, edge-only regression, isolated Linux reader failure, and queued-event handling during shutdown. |
| Linux hardware | BLE and receiver handoffs in both directions while the key is still held; one working keyboard and mouse on a Wayland compositor unsupported by edge switch; X11 and a console without display variables; a run without a udev daemon for any end-to-end claim; denied and partial permissions; a relative mouse at a pinned cursor; an exclusive remapper with a readable virtual device. |
