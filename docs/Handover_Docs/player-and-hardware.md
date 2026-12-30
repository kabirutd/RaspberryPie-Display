# the target player and the TV

> Public edition. Target names, account values and recipient labels are examples. Use the approved configuration for actual values and activity names.

[Runbook](12_TV_Display_PiSignage_API_Runbook.md) · [Deployment evidence](pisignage-api-and-deployment.md)

## What the available records establish

| Item | Evidence and limits |
|---|---|
| Device | [Setup guide](../full-setup.html) describes Raspberry Pi 5. [Target profiles](../../fabric/pisignage-targets.json) expect ExamplePlayer as the only member of Example-Group. Physical board revision, location, serial, player license, device ID, installed OS/player versions and current membership are **[NOT VERIFIED]** |
| Playback | The final TV_OFF section of the [Dec 9 release](../release-2026-12-09.html#tv-off-default) records TV_OFF as default after testing and Operations at 06:00–17:00 on configured days. It supersedes the earlier temporary Operations default in that document. Actual weekdays, device timezone, exceptions and current settings are **[NOT VERIFIED]** |
| Rotation | Six accepted images at 20 seconds each imply about two minutes per uninterrupted cycle. This assumes the same list and timing with no interruptions |
| Network loss | The release records onlineOnly=false for Operations. Already downloaded images can remain eligible during the playback window. The device needs power, a correct clock, intact cached media and a working display. New content requires connectivity. A physical outage test is **[NOT VERIFIED]** |
| Cache | The [reference guide](../NB_PiSignage_Deploy_Documentation-v2.html) reports a Terminal check under `/home/pi/media/` and `__Example-Operations.json`. Confirm those paths for the installed player version. The Fabric runtime updates the server playlist through the API |
| TV power | TV_OFF is a playlist setting. Evidence for physical power switching, HDMI-CEC support, wiring, automation commands or a hardware timer is **[NOT VERIFIED]** |
| Access | [IT handoff](../it-handoff.html) requests remote support. The earlier [Chromium guide](../full-setup.html) describes a browser prototype. The installed SSH/VPN/desktop method, kiosk startup and anti-sleep configuration are **[NOT VERIFIED]** |

## Verify a deployment at the screen

1. Record the expected playlist, batch ID, timestamped filenames and acceptedAtUtc from the delivery record. Compare local time, selected days and the intended playback window. An upload can succeed outside the window.
2. In the approved piSignage console, inspect Groups → Example-Group and the configured and deployed playlist rows. Confirm the roster and check for TV_OFF, scheduling exceptions and an online-only restriction. Use the playlist preview to check content and order.
3. In Screens, inspect ExamplePlayer's last connection, sync state and reported playback if available. For an offline player, have onsite support check power, network reachability, DNS, time sync, storage and outbound connectivity to the approved signage service. Exact firewall rules and remote ports are **[NOT VERIFIED]**. The Fabric API host alone does not establish a player firewall allow-list.
4. If approved Terminal access already exists, compare the cached filenames and playlist manifest to the server's accepted list. Avoid editing player-managed files. A missing cache or stale manifest after reconnect needs player support.
5. Ask onsite staff to confirm the TV input, picture, visible Warehouse timestamp and a full rotation. Record device time, first and last slide, and any blank interval privately. If preview works but the TV stays blank, check HDMI input/cable, TV sleep and Pi display output before changing the pipeline.

For replacement hardware, obtain the organization's registration and recovery procedure from IT. Confirm the intended group and exact one-player roster before enabling deployment. Do not install the older Chromium refresh helper on a managed player based on these notes alone. A replacement registered alongside the target player can block the exact-roster check in [target_snapshot](../../fabric/pisignage_deploy.py).
