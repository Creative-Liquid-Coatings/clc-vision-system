---
id: page.health
title: Health
kind: page
tip: Is the station itself well: uptime, restarts, disk, pictures kept, cameras lost and back, backups.
keywords: health, restart, watchdog, disk, space, retention, backup, restore, cameras lost, uptime
page: health
path: /health
order: 11
---
The Health page shows whether the station itself is in good shape. Green is fine, yellow needs a look soon, red needs action now.

- **Uptime and restarts**: how long the station has run and how often the watchdog had to restart it (it restarts the station by itself when it stops or stops answering for a minute).
- **Disk**: free space on the data drive. Below 15 % or 20 GB a yellow banner appears on every page; below 5 % or 5 GB the station is NOT READY until space is freed or the picture retention is lowered.
- **Pictures kept**: OK pictures are kept 30 days and NG pictures 180 days by default; pinned and challenge pictures are always kept. The results stay; only old pictures are removed, once an hour, never during an inspection.
- **Cameras**: each bound camera with its frame rate, the age of its last picture, and when it was lost and back (with the downtime). A lost camera makes the station NOT READY until it answers again; it comes back by itself.
- **Backups** (engineers): one click makes a backup of programs, drawings, camera settings and station settings; a daily backup keeps 14. Restore shows what will change first and makes a safety backup before it restores.
- **Recent errors and background jobs**: the last problems from the log and the jobs still running.

Technicians and above can open this page.
