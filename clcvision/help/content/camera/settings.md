---
id: camera.settings
title: Camera settings
kind: camera
tip: What every camera setting in the live view does, typical values, and what goes wrong when it is too high or too low.
keywords: exposure, gain, focus, white balance, pixel format, packet size, trigger, frame rate, genicam, uvc, settings
path: /cameras
order: 10
---
The live view of a camera (Cameras page, **Live view**) lists the settings this camera reports, in this order. A setting the camera does not have is simply not shown. Every change is written to the camera at once and **read back**: if the camera reports another value, you see a warning. Settings are not part of a program until you press **Save settings to program** (or **Save as station default**).

Industrial cameras (GigE Vision, USB3 Vision) use the standard feature names below; USB webcams use their own controls, shown with the same plain names.

## Settings
### ExposureTime
tip: Exposure: how long the sensor collects light for one picture. Longer is brighter but blurs moving parts.
- Typical: 2-20 ms with good lighting. Industrial cameras show microseconds (us), USB cameras steps of 1/2 s.
- Too long: white areas clip (pure white, detail lost) and moving parts blur. Too short: dark, noisy picture.
- Fix exposure first, then gain. Keep auto exposure **off** for inspection: the brightness must not change from part to part.

### ExposureAuto
tip: Auto exposure: the camera chooses the exposure itself. Keep it off for inspection so every part is seen the same way.

### Gain
tip: Gain: electronic brightening of the picture. Brighter, but also noisier.
- Typical: 0 dB (off) up to about 6 dB. Prefer more light or a longer exposure.
- Too high: grainy picture, noisy measurements. Too low: dark picture.

### GainAuto
tip: Auto gain: the camera chooses the gain itself. Keep it off for inspection.

### BlackLevel
tip: Black level: the grey value of "no light". Raising it lifts dark areas but lowers contrast.
- Typical: the camera's default (often 0-10).

### Gamma
tip: Gamma: bends the brightness curve; above 1 brightens shadows, below 1 darkens them.
- Typical: 1.0 for measuring (straight brightness). Change only to see into dark areas.

### Brightness
tip: Brightness (USB cameras): shifts the whole picture lighter or darker after the sensor.
- Prefer exposure for brightness; this setting does not add detail.

### Contrast
tip: Contrast (USB cameras): how far apart dark and bright are pushed.
- Too high: clipped whites and blacks. Too low: flat, grey picture.

### Saturation
tip: Saturation (colour cameras): how strong the colours are. Keep it at the default for colour checks.
- Colour tools are taught with this setting: changing it later moves every colour.

### Sharpness
tip: Sharpness (USB cameras): extra edge sharpening done by the camera. Moderate values only; it adds halos to edges.
- Too high: false edges and halos that measurement tools take for real edges.

### Hue
tip: Hue (colour USB cameras): turns all colours around the colour wheel. Leave at the default.

### WhiteBalanceTemperature
tip: White balance: corrects the colour of the light so white looks white. Fix it for colour checks.
- Typical: 4000-6500 K for LED light. Use auto only while aiming the camera, then turn auto off.

### BalanceWhiteAuto
tip: Auto white balance: the camera adjusts the colours itself. Off for colour checks (colours would drift).

### BacklightCompensation
tip: Backlight compensation (USB cameras): brightens the middle of the picture when the background is bright. Usually off.

### Focus
tip: Focus: the distance the lens is sharp at (cameras with a focus motor). Use the focus meter to find the peak.
- Turn auto focus off for inspection so the focus does not hunt between parts.

### FocusAuto
tip: Auto focus: the camera focuses itself. Off for inspection; on only while aiming.

### Zoom
tip: Zoom (zoom and PTZ cameras): how close the camera looks. More zoom = more detail, smaller area.
- After changing zoom the scale (px/mm) changes: re-check measurements and re-teach.

### Pan
tip: Pan (PTZ cameras): turns the camera left and right. Use the PTZ panel arrows or click the extents map.

### Tilt
tip: Tilt (PTZ cameras): turns the camera up and down.

### Roll
tip: Roll: turns the picture around the lens axis (rare). Leave at 0.

### Iris
tip: Iris (cameras with a motor iris): how wide the lens opens. Wider is brighter but less depth of field.

### PixelFormat
tip: Pixel format: how each pixel is sent: Mono8 (grey), a colour format (BGR8, RGB8, Bayer...), or MJPG / YUY2 on USB cameras.
- Colour tools need a colour format. Mono is faster and enough for most measurement tools.
- MJPG on USB cameras allows high resolution at a good frame rate; YUY2 is uncompressed but slow at 4K.

### Width
tip: Width: picture width in pixels. Smaller pictures are faster but see less or show less detail.

### Height
tip: Height: picture height in pixels.

### BinningHorizontal
tip: Binning (horizontal): adds neighbouring pixels together. Brighter and faster, but half the detail.

### BinningVertical
tip: Binning (vertical): adds neighbouring rows together. Brighter and faster, but half the detail.

### AcquisitionFrameRate
tip: Frame rate: pictures per second the camera sends. Higher gives fresher pictures but more network or USB load.
- Typical: 5-30 fps. The station takes a fresh picture at each trigger.

### TriggerMode
tip: Trigger: Off = the camera streams continuously (the station picks the newest picture); On = one picture per trigger signal.
- Leave Off unless the line has a hardware trigger wired to the camera.

### TriggerSource
tip: Trigger input: where the trigger comes from (Software, Line0, Line1...).

### TriggerActivation
tip: Trigger edge: start the picture on the rising or falling edge of the trigger signal.

### TriggerDelay
tip: Trigger delay: wait (microseconds) between the trigger signal and the picture, for example until the part stops moving.

### GevSCPSPacketSize
tip: Packet size (GigE cameras): bytes per network packet. Must fit the network card; too big and no picture arrives.
- 1500-byte networks: 1400-1476. Jumbo frames (9000) only when the network card and switch allow it.
- Symptom of too big: the camera is found but every picture times out. Diagnostics tells you the right value.

### GevSCPD
tip: Packet delay (GigE cameras): pause between packets. Raise it when pictures arrive incomplete on a busy network.
- Typical: 0. Raise in small steps when Diagnostics reports packet loss; it lowers the frame rate.

### DeviceLinkThroughputLimit
tip: USB bandwidth limit (USB3 Vision): caps the data rate so several cameras share one USB bus.

### VideoMode
tip: Video mode (USB cameras): picture size, pixel format and frame rate in one choice. Auto picks the best mode.
- The chosen mode is remembered per camera.

## Common problems
- **A setting jumps back**: the camera refused the value (read-back differs); stay inside the range shown under the name.
- **Settings are greyed out**: your role cannot change them (Technician and above can), or auto is on for that setting.
- **"Not supported by this camera"**: the camera has no such feature; nothing is wrong.
- **IP cameras, Cognex In-Sight and watch folders** show no settings: set them on the device itself.
