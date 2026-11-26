# Requests for IT - station PC CLC03-IT017

What IT has to change on the vision station PC, why, and how to check it afterwards. Everything here needs Windows
administrator rights; the vision program cannot (and must not) change it by itself. Values marked "now" were read
on 2026-11-26 from the PC itself (read-only: `Get-NetAdapter`, `Get-NetAdapterAdvancedProperty`, `Get-NetIPAddress`,
`Get-NetConnectionProfile`, the station's own pages).

Order of priority: 1 (camera network card) is the one that makes a measurable difference today; 2 and 3 are needed
before the station is used in production; 4-7 are housekeeping.

| # | Request | Who | Effect on the line |
|---|---|---|---|
| 1 | Camera network card "Ethernet 2": Jumbo Packet 9014, Receive Buffers 2048, Energy Efficient Ethernet off (+ power saving off) | IT | none while changing (no inspections on the GigE camera today); the link drops for ~5 s |
| 2 | Firewall rule for the GigE camera, only if the station's Diagnostics says the firewall blocks | IT | none |
| 3 | A network share for the shift reports (and backups) | IT, then an engineer on the station | none |
| 4 | Keep the station PC awake (power plan) | IT | none |
| 5 | Optional: fixed address for the camera network instead of 169.254.x.x | IT + engineer | camera re-found once |
| 6 | Protect the station data folder (camera passwords are stored there) | IT | none |
| 7 | Retire the original inspection app's auto-start once Casey signs it off | Casey / IT | frees the USB camera for good |

---

## 1. Camera network card "Ethernet 2" (Cognex GigE camera)

**Why.** The Cognex camera (CIC-A12-MG-9-G, 12 MP, 169.254.7.11) is connected to "Ethernet 2" (Intel I219-LM, 1 Gbit/s).
A full picture is 4096 x 3000 = 12 MB in about 8,700 network packets. With the card's default settings the card
itself throws packets away when its small receive buffer is full (Windows counter ReceivedDiscardedPackets matched the
missing camera packets exactly; measured by lane CAM2 on 2026-11-25). The camera then sends them again: every picture
still arrives, but a picture takes 200-600 ms (worst 1.6 s) instead of about 105 ms, and live view is limited to about
3 frames per second. The station's Diagnostics page for the camera shows the same request in its own words.

**Now** (read 2026-11-26):

| Setting (Device Manager name) | Registry keyword | Now | Set to |
|---|---|---|---|
| Jumbo Packet | `*JumboPacket` | 1514 | **9014** |
| Receive Buffers | `*ReceiveBuffers` | 256 | **2048** (the card's maximum if lower) |
| Energy Efficient Ethernet | `EEELinkAdvertisement` | On | **Off** |
| Interrupt Moderation / Rate | `*InterruptModeration` / `ITR` | Enabled / Adaptive | leave as is |
| PCI Express Link Power Saving | `EnableK1` | Enabled | Disabled (recommended) |
| Ultra Low Power Mode | `ULPMode` | Enabled | Disabled (recommended) |
| Selective Suspend | `*SelectiveSuspend` | Enabled | Disabled (recommended) |
| Reduce Speed On Power Down | `ReduceSpeedOnPowerDown` | Enabled | Disabled (recommended) |

Only "Ethernet 2" changes. Do not change "Wi-Fi 2" (office network) or the VPN adapters ("Ethernet 3", "Ethernet 4").

**Steps, either way:**

A. Device Manager: Network adapters > "Intel(R) Ethernet Connection (17) I219-LM" > Properties > Advanced > set each
   value from the table > OK. The link drops for a few seconds.

B. PowerShell as administrator:

```powershell
Set-NetAdapterAdvancedProperty -Name "Ethernet 2" -RegistryKeyword "*JumboPacket"    -RegistryValue 9014
Set-NetAdapterAdvancedProperty -Name "Ethernet 2" -RegistryKeyword "*ReceiveBuffers"  -RegistryValue 2048
Set-NetAdapterAdvancedProperty -Name "Ethernet 2" -DisplayName "Energy Efficient Ethernet" -DisplayValue "Off"
# recommended (power saving on the camera link):
Set-NetAdapterAdvancedProperty -Name "Ethernet 2" -DisplayName "PCI Express Link Power Saving" -DisplayValue "Disabled"
Set-NetAdapterAdvancedProperty -Name "Ethernet 2" -DisplayName "Ultra Low Power Mode" -DisplayValue "Disabled"
Set-NetAdapterAdvancedProperty -Name "Ethernet 2" -DisplayName "Selective Suspend" -DisplayValue "Disabled"
Set-NetAdapterAdvancedProperty -Name "Ethernet 2" -DisplayName "Reduce Speed On Power Down" -DisplayValue "Disabled"
```

If a DisplayValue is refused, use the exact text the card offers:
`Get-NetAdapterAdvancedProperty -Name "Ethernet 2" | Format-Table DisplayName, DisplayValue, ValidDisplayValues`.

Also: Device Manager > the same adapter > Power Management > untick "Allow the computer to turn off this device to save
power".

**Check afterwards:**

```powershell
Get-NetAdapterAdvancedProperty -Name "Ethernet 2" -RegistryKeyword "*JumboPacket","*ReceiveBuffers","EEELinkAdvertisement" |
  Format-Table DisplayName, DisplayValue
```

Then, on the station (an engineer, Test mode): Cameras > the Cognex > Diagnostics. Expected: the packet size line shows
the larger (jumbo) size, no packets dropped by the network card during the stream test, and no "Ask IT ..." advice. The
station chooses the larger packet by itself (it sends a test packet to see what the card carries); nothing has to be
set in the program.

**Undo:** the same commands with 1514 / 256 / On / Enabled.

---

## 2. Windows Firewall: GigE camera discovery and picture stream (only if needed)

**Why.** GigE Vision cameras answer discovery on UDP (port 3956 on the camera side) and send the picture as UDP packets
to the PC. "Ethernet 2" is in the **Public** network profile (no domain on a camera-only cable). On 2026-11-25 the
station's Diagnostics reported the firewall as **OK** for the Cognex (the program opens the stream itself, which
Windows allows), so **no rule is needed today**. Add one only if the camera's Diagnostics shows
"Windows Firewall blocks the image stream", or after a Windows / security-software update.

The program that receives the packets (the socket owner) is the Python interpreter, not the launcher in the program
folder: `C:\Users\W4-E9\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\python.exe` (checked on the
running station). If Python is reinstalled elsewhere, check the path with
`Get-NetUDPEndpoint | ? LocalPort -gt 0 | % { (Get-Process -Id $_.OwningProcess).Path } | Sort -Unique`.

**Rule (PowerShell as administrator), limited to the camera card and the camera network:**

```powershell
New-NetFirewallRule -DisplayName "CLC Vision - GigE cameras (Ethernet 2)" -Direction Inbound -Action Allow `
  -Protocol UDP -InterfaceAlias "Ethernet 2" -RemoteAddress 169.254.0.0/16 `
  -Program "C:\Users\W4-E9\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\python.exe"
```

If request 5 gives the camera network a fixed range, use that range for `-RemoteAddress`.

**Check:** Cameras > Find cameras lists the Cognex as GigE Vision; its Diagnostics says "firewall OK".

**Not needed:** the station's web page (127.0.0.1:8780) and its PLC (Modbus) port (127.0.0.1:1502) listen on this PC
only; no inbound rule for them. When a real PLC is connected over the network later, the PLC port is opened to that PLC
only (`CLCV_MODBUS_HOST` set to the PC's address on the PLC network, plus an inbound TCP 1502 rule with
`-RemoteAddress <PLC IP>`) - that is a separate change with the controls engineer.

---

## 3. Network share for shift reports (and backups)

**Why.** The station writes a shift report two minutes after each shift ends (HTML, CSV, JSON and PDF) into its own data
folder and keeps them 90 days. Supervisors and Quality need them without walking to the station. Now: the extra folder
is **empty** (no share), automatic reports on, PDF on, time zone US Eastern Standard Time.

**IT:**
1. Create a share, for example `\\<file server>\Quality\Vision\CLC03-IT017\shift-reports` (one folder per station).
2. Give the Windows account the station runs under (**W4-E9** on CLC03-IT017 - the account that runs the "CLC Vision"
   scheduled task) **Modify** rights on that folder; everyone else Read.
3. Optional: a second folder for the station's backups (`...\CLC03-IT017\backups`, same rights).
4. Tell the engineer the exact UNC paths (use `\\server\share\...`, not a mapped drive letter: the station's task
   does not see drive letters mapped in another session).

**On the station (an engineer):**
- Reports > "Shifts and automatic reports" > "Also copy to folder (optional)": paste the UNC path > Save. Then
  "Save last shift now" once and check that the files appear on the share. If the share is down, the station keeps its
  own copy and copies the missing reports of the last 3 days when the share is back; nothing is lost.
- Backups (optional): Health > settings > "Extra backup folder (optional)": paste the second UNC path > Save. The
  daily backup (02:30) then also puts a copy of each backup there.

**Check:** the share shows the shift report files (HTML, CSV, JSON and PDF) after the next shift end.

---

## 4. Keep the station PC awake

**Why.** The station must answer the PLC at any time; sleep or hibernation stops inspections, and USB power saving can
drop the USB camera. Now: power plan **Balanced**.

**IT (administrator):**

```powershell
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /change monitor-timeout-ac 0          # optional: the operator screen stays on
# USB selective suspend off (plugged in):
powercfg /setacvalueindex SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
powercfg /setactive SCHEME_CURRENT
```

Windows Update: set active hours to cover the shifts, or schedule restarts outside production. The station starts again
by itself after a restart (scheduled task "CLC Vision": at log-on of the station user, and a repeating trigger that
starts it again if it stopped).

**Check:** `powercfg /query SCHEME_CURRENT SUB_SLEEP` shows 0 for sleep after (AC).

---

## 5. Optional: a fixed address for the camera network

**Why.** "Ethernet 2" has no DHCP and uses a self-assigned 169.254.x.x address (now 169.254.175.115/16); the Cognex has
169.254.7.11. This works today. A fixed range makes the setup predictable when a second camera or a replacement comes.

**IT:** "Ethernet 2" > IPv4 > fixed address, for example 192.168.50.1 / 255.255.255.0, no gateway, no DNS. Use a range
that is not used anywhere else in the plant.

**Engineer, afterwards:** Cameras > Find cameras: the Cognex shows "Wrong subnet" with a suggested address > Fix IP
(temporary) - and set the same address permanently in the camera's own settings (Cognex In-Sight Explorer or the
camera's GigE Vision persistent IP). Then update the firewall rule in request 2 (if one was added) to the new range.

---

## 6. Protect the station data folder

**Why.** `C:\Users\W4-E9\code\clc-vision-data` holds programs, results, pictures and the audit trail. IP camera and
In-Sight logins are kept in plain text in `fleet\network_cameras.json` and `fleet\insight_cameras.json` there (never
shown in the app, never in the audit trail).

**IT:** keep the folder readable only by the station account and administrators (it is under that user's profile
today, which already does this - check that no "Everyone" or "Users" entry was added). Include the folder in the PC
backup, or use the station's own backups (request 3).

---

## 7. Retire the original inspection app (when Casey decides)

The original app still runs in another Windows session (listening on 127.0.0.1:8765) without a camera. While it runs,
its own restart takes the USB "HD Camera" back from the station. When Casey signs off the new station: remove the
original app's auto-start (its own scheduled task / start-up entry) so it cannot take the camera after a reboot. Do not
delete its data; keep it as an archive.

---

## Not for IT (for reference)

- Nothing has to be installed: the station runs on its own Python environment; the GigE camera needs no maker software.
- The station's scheduled task "CLC Vision" is already set as recommended (log-on trigger + a repeating trigger with
  "-IfStopped", do not start a new instance, restart 3 times every minute on failure, no time limit, not stopped on
  battery) - checked 2026-11-26.
