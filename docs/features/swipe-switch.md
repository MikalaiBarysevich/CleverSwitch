# Swipe switch

Hold a modifier and move the mouse to switch to a host mapped to that direction. Swipe measures mouse
motion directly, so it works even when the cursor is pinned against a screen boundary. It is available on
Windows, macOS and Linux.

During installation, answer **yes** to **Configure swipe switch?** You can skip edge switch.
Press Enter to accept Ctrl and 200 mouse counts, then choose a host for each direction or press
Enter to skip it. The installer asks before replacing an existing `swipe_switch` section.

To set it up manually, add a section to your [config](../configuration.md#location) and restart CleverSwitch:

```yaml
swipe_switch:
  modifier: [ctrl, alt]
  distance_counts: 200
  directions:
    right: 2
```

In this example, hold Ctrl+Alt and move the mouse right to switch to Easy-Switch channel 2. On that host,
configure `left: 1` for the return gesture. Using opposite directions on the two hosts helps avoid
switching back if the newly connected keyboard reports the modifier as still held.

| Key | Meaning |
|---|---|
| `modifier` | Required: `ctrl`, `alt`, `shift`, `meta`, or a combination such as `[ctrl, alt]`. The keys held must match exactly. |
| `distance_counts` | Required: a positive integer from 1 to 100,000. The distance is in mouse counts. A higher-DPI mouse may need a higher number to feel the same. |
| `directions` | Required: map any of `left`, `right`, `up`, `down` to host 1, 2, or 3. Unmapped directions do nothing. |
| `cooldown_ms` | Optional: between 0 and 60,000; defaults to 1,000. |
| `enabled` | Defaults to `true` when the section is present. Use `false` or remove the section to turn it off. |

On Linux, CleverSwitch automatically uses all readable keyboards and relative pointers, including
virtual devices created by remappers. See [Linux input access](#linux-input-access).

Dragging blocks a swipe. After switching, release all keys in the chord before trying again. Mouse DPI
affects the gesture; desktop pointer speed does not. Scroll wheels, cursor warps, and devices that only
report absolute position do not count as motion. [Edge switch](edge-switch.md) can share the same
modifier: if one movement meets both gestures' conditions, each can request its mapped host.

## Windows and macOS input access

- **Windows:** No extra permissions are needed. Swipe and edge switch share one Raw Input window.
- **macOS:** Allow CleverSwitch in **System Settings → Privacy & Security → Input Monitoring**,
  then restart it. Swipe uses IOHIDManager; edge switch uses a separate Quartz event tap.

## Linux input access

Swipe works on X11 and Wayland without a compositor plugin.

Install the system libevdev runtime if it is missing (`libevdev` on Arch and Fedora, `libevdev2` on Debian
and Ubuntu). CleverSwitch must be able to read both the keyboard and a relative mouse under
`/dev/input/`. The [bundled udev rule](https://github.com/MikalaiBarysevich/CleverSwitch/blob/main/rules.d/42-cleverswitch.rules)
can grant access for Logitech devices to a logged-in user. For other devices, configure device-specific
read access. Access to these nodes allows programs running under your account to read the device's input.

If a remapper grabs a physical device exclusively, its virtual output must also be readable. Desktop focus and
screen locking do not by themselves pause input access.

## If nothing happens

If the gesture does nothing, check the log for `Swipe switch` messages. Try a larger motion with the exact
chord held, then confirm ordinary Easy-Switch still works: swipe uses the same connection to switch the
devices. If the host you left appears to have a stuck modifier, tap that key when you return.

[Switch hooks](hooks.md) report `CLEVERSWITCH_SWITCH_SOURCE=swipe` for this gesture.
