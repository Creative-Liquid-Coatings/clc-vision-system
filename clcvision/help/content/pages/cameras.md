---
id: page.cameras
title: Cameras
kind: page
tip: Find and add cameras (USB, GigE Vision, IP, Cognex In-Sight, watch folders), bind them to station roles, live view and settings.
keywords: cameras, add camera, find cameras, gige, usb, onvif, rtsp, in-sight, live view, bind, role, diagnostics
page: cameras
path: /cameras
order: 5
---
Every program uses camera **roles** (main, side ...), never camera serial numbers. This page connects a real camera to each role of the station.

## Buttons
### Find cameras
tip: One scan for every kind of camera: USB, GigE Vision, USB3 Vision, IP / ONVIF, Cognex In-Sight and watch folders.

### Use for this station
tip: Binds the camera to a station role (Engineer). It starts PENDING: Test mode works at once; Production needs a qualified industrial camera.

### Live view
tip: The live picture with focus meter, exposure histogram, framing grid and all camera settings.
- See [Live view helpers](help:feature.live-view) and [Camera settings](help:camera.settings).

### Snapshot
tip: Takes one test picture with this camera.

### Diagnostics
tip: Checks the connection: network subnet, packet size, firewall, USB mode, frame age. Says what to fix.

### Fix IP
tip: For a GigE camera on the wrong subnet: gives it a temporary address the PC can reach (Engineer, confirmed, audited).

### Add network camera
tip: Adds an IP camera by its snapshot or MJPEG URL (development and trials only).

### IP camera (RTSP / HTTP)
tip: Adds an IP camera by its stream URL (RTSP or HTTP).

### ONVIF camera
tip: Finds an ONVIF IP camera and logs in to get its stream.

### Cognex In-Sight
tip: Adds a Cognex In-Sight smart camera by its IP address (Test mode only until proven).

### GigE Vision by IP
tip: Checks a known camera IPv4 address without saving it, or remembers it for future searches.

- Use **Check address** to confirm a GigE Vision reply and see the camera and host adapter addresses. It does not start acquisition.
- Use **Remember camera** when broadcasts cannot reach a GigE Vision camera (for example, across a routed camera VLAN). A reply is not proof that the image stream reaches this station.
- Cognex CIC GigE Vision cameras use **Find cameras** or **GigE Vision by IP**. Cognex In-Sight smart cameras using Native Mode use the separate **Cognex In-Sight** setup.
- **Fix IP** is temporary. Use your camera manufacturer's supported tool for persistent addresses or DHCP changes.

### Watch folder
tip: Uses the newest picture file in a folder as the camera (any device that saves or FTPs pictures).

### Replace
tip: Swaps the camera of a role for a new one through the replacement steps; the new camera must pass the acceptance check.

### Apply profile
tip: Writes the active program's camera settings to the camera and shows the read-back.

## Usual steps
1. Plug the camera in (USB) or connect it to the camera network (GigE), then press **Find cameras**.
2. **Use for this station** with the role the program uses (usually main).
3. **Test picture**, then **Live view**: frame the part, focus with the focus meter, set exposure.
4. **Save as station default** or **Save settings to program**.

## Common problems
- **Camera found but no picture (GigE)**: packet size too big or the firewall blocks it: press Diagnostics.
- **"In use by another program"**: another program on this PC holds the camera; close it.
- **USB3 Vision camera not found**: it needs its maker's USB driver installed by IT (What to install).
