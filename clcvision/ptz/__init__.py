"""Pan/tilt/zoom cameras that know their extents (2026-11-25, lane PTZ).

- control:  PtzControl for an open camera handle (ranges, pose, move with settle detection, home); adapters for USB
            (DirectShow controls) and the simulator; ONVIF PTZ in onvif_ptz.
- sim:      the "ptzsim" development camera (pinhole view of a workshop scene).
- model:    the extents model of one camera (zoom -> field of view, pan/tilt units -> degrees, backlash, settle time),
            measured by the calibration job; data_dir/ptz/<serial>.json.
- panorama: everything the camera can reach as one picture (capture kind "panorama", extra.ptz_map).
- scour:    "look at this area": zoomed tiles over a drawn polygon stitched into one sharp mosaic (kind "mosaic").
- service:  per-station access (fleet handles under their locks, station guards, jobs).
"""
