# TCL Fire TV tools

ADB utilities for the TCL 55F35 / AFTDEC012E. The package guard protects the
native AirPlay and TV input packages, disables only the explicitly listed apps
and runs every 15 minutes when installed on macOS.

## AirPlay / HomeKit

The TV implements HomeKit natively. The Mac is only the ADB host, not a HomeKit
bridge. ADB connectivity does not prove the native service is available.

- `python3 fire-tv-guard.py airplay-status`: read-only status of the pinned TV,
  daemon, listening AirPlay TCP port, boot, power, foreground and idle checks.
- `python3 fire-tv-guard.py recover-airplay`: explicit recovery, only from the
  awake Home launcher with no active playback. Opens the native **Settings →
  Display & Sounds → Apple AirPlay and HomeKit** menu, verifies the daemon, and
  returns to Home. No pairing reset, force-stop, privilege escalation or reboot.
- The existing 15-minute `guard` adds AirPlay monitoring. After two distinct
  missing-daemon observations, at least five minutes apart, it may recover only
  if the TV was booted at least five minutes, already on the Home launcher,
  idle at least two minutes, and has no playing media sessions. HDMI or other
  foreground activities, sleep, ambiguous status and disabled packages are
  skipped. At most one attempt per outage and one per six hours. It never
  wakes or reboots the TV. The guard does NOT navigate away from HDMI.
- A healthy daemon with TCP unavailable is reported, not restarted blindly.
  HomeKit availability also depends on its LAN advertisement and the Home hub;
  use Home to confirm actual control. Logs/state are local and not committed.

Existing installs use a copy of the two scripts under
`~/Library/Application Support/fire-tv-tools`. For a fresh install,
`python3 fire-tv-guard.py install TV_HOST[:PORT]` validates and pins the device.
For an existing setup, `python3 fire-tv-guard.py update` atomically refreshes
the installed copies without changing the TV binding or launchd schedule.
`python3 fire-tv-guard.py remove` stops the guard without undoing TV settings.

Run offline regression tests with `python3 -B -m unittest -v test_airplay_health`.
