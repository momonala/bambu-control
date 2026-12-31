# Bambu Control

Status, control and alerts for a Bambu Lab P2S, for the BambuControl mini app in Hub. Runs on the Pi as
`bambu-control.mnalavadi.org`, behind Cloudflare Access.

The printer must be in LAN Only and Developer Mode. The camera also needs LAN live view switched on.
Bambu's cloud and the Handy app do not work in this mode.

## Command line

Runs on a Mac on the printer's network, with Bambu Studio installed for slicing. It reads the
`bambu-p2s-*` Keychain items.

```bash
uv run bambu-control status
uv run bambu-control slice model.3mf --slot 2     # fitted nozzle and the spool in the slot
uv run bambu-control check job.gcode.3mf --slot 2
uv run bambu-control print job.gcode.3mf --slot 2 # checks, asks, uploads, waits for the first layer
```

A print is refused if the printer is busy, has no USB drive, or the job is for another printer or
nozzle, has more than one plate or filament, is damaged, reaches off the plate, or doesn't match the
slot's material. Low filament, an unusual plate or temperature, active errors and walls thinner than
the nozzle only warn. Reprinting from the app applies the same checks, apart from wall thickness.

## Setup on the Pi

```bash
sudo apt install ffmpeg
cp .env.example .env    # fill in, see below
bash install/install.sh
```

In Cloudflare Access, allow Hub's service token on `bambu-control.mnalavadi.org` with a "Service Auth" policy.
Reserve the printer's IP address in the router.

| `.env` key | Value |
| --- | --- |
| `PRINTER_HOST`, `PRINTER_SERIAL`, `PRINTER_ACCESS_CODE` | The Mac's Keychain has them as `bambu-p2s-*` |
| `HUB_TOKEN` | Hub's Cloudflare Access client secret |
| `APNS_KEY`, `APNS_KEY_ID`, `APNS_TEAM_ID` | As in inspector-detector |

## Test

```bash
uv run pytest
```

## API

Every request needs `Authorization: Bearer $HUB_TOKEN`.

| Request | Does |
| --- | --- |
| `GET /api/status`, `GET /api/events` | Status now, and as server-sent events |
| `GET /api/diagnostics` | Errors, job history, temperatures, firmware |
| `POST /api/command` | One of the commands in `src/commands.py`; refused when unsafe in the current state |
| `GET /api/files`, `POST /api/print` | Sliced jobs on the USB drive, and printing one again |
| `GET /api/files/<name>/render` | The slicer's picture of a job, as neutral shading |
| `GET /api/camera` | The newest camera frame |
| `POST /api/push-token` | Hub's device and Live Activity tokens |
