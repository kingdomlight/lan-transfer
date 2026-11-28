<div align="center">

# LAN File Transfer

**Move files between your phone and PC — no cable, no account, no cloud.**

[![Release](https://img.shields.io/badge/Download-latest-blue)](https://github.com/kingdomlight/lan-transfer/releases/latest)
[![Tests](https://img.shields.io/badge/tests-29%20passing-brightgreen)](#for-developers)

[中文](README.md) | English

</div>

---

## What is this?

A little tool that lives on your PC: double-click it, scan the QR code on the page with your phone, and—

- Push photos, videos, any file **from your phone to your PC** with a couple of taps
- Push files **from your PC to your phone** the same way (tap to download on the phone)
- Share a snippet of text (a link, a verification code, a chunk of code) — the other side copies it with one tap

Everything you transfer shows up in the transfer history. Select items and **save them all to any folder on the PC**, or **delete them in bulk**.

## Download

Grab `lan-transfer.exe` (~28 MB) from [Releases](https://github.com/kingdomlight/lan-transfer/releases/latest).
**Just double-click** — no Python, no configuration.

> Windows 10 / 11 (64-bit). The first launch may trigger a SmartScreen warning because the exe is not code-signed —
> click "More info → Run anyway".

## What happens on first run?

1. A window asks you to **pick a folder** that will hold: the transfer database, received files, and logs.
   Any normal location (Documents, D: drive…) works. The only file created next to the exe is a tiny `data-dir.txt` remembering your choice.
2. The app window opens with an address and a QR code on the page.
3. Connect your phone to the **same Wi-Fi** as the PC, scan the QR (or type the address) — that's the transfer page.

If you cancel the folder picker, data simply stays next to the exe for now; you can change it later (see [FAQ](#faq)).

## How do I transfer things?

| I want to… | Do this |
|---|---|
| Phone → PC files | Tap the upload area on the phone page (multi-select supported), hit Upload |
| Phone → PC text | Paste into the text box on the phone page, hit Send |
| PC → phone files | Pick files on the PC page; they appear on the phone instantly |
| PC → phone text | Same, via the text box |
| Save received files to a folder | Tick items in the history (or "select all" on a batch), tap **Save selected to folder**, pick a destination, wait for the completion popup |
| Bulk download as ZIP | Same, but tap **Download all (ZIP)** or **Download selected** |
| Delete unneeded records | Tick items, tap **Delete selected** (asks first; files and records go together, not to the recycle bin) |

Uploads run **one file at a time in order**, each with its own progress bar, speed and status. Failures are obvious per file, retryable individually, and the whole batch can be cancelled mid-way.

## FAQ

**The page won't open on my phone?**
- Phone and PC must be on the **same Wi-Fi** (PC on Ethernet is fine as long as the phone uses the same router)
- Click "Allow access" on the Windows firewall prompt shown at first launch
- Try the alternate addresses under "More connection options" (handy when the PC has several network adapters)

**Transfers are slow?**
- Wi-Fi-to-Wi-Fi is inherently limited; a wired PC plus a 5 GHz Wi-Fi phone is much faster
- Switch between the listed addresses (hotspot, virtual adapters…) and keep whichever is fastest

**Where are received files stored?**
- In the `uploads` folder inside your **data directory** (the folder you picked on first run)
- Forgot which one? The `data-dir.txt` next to the exe contains the path
- To organize them: tick items and use "Save selected to folder"

**I want to move the data somewhere else?**
- Close the app → delete `data-dir.txt` next to the exe → start again → pick the new folder
- To relocate existing data: cut `transfers.db` and `uploads` from the data directory to the new place,
  and update `data-dir.txt` accordingly (or delete it and pick again)

**Complete uninstall?**
- Delete the exe and the data directory (the folder written in `data-dir.txt`). Nothing in the registry, nothing elsewhere.

**The port is taken by another app?**
- It automatically falls back to 7392–7395 and the on-page address updates accordingly.

**Is it safe? Does anything leave my network?**
- Files travel **only inside your LAN** — no external servers, no accounts
- However: **every device on the same Wi-Fi can open this page, see and download your files** —
  treat it like sharing a folder with the whole network. Fine at home; avoid on public Wi-Fi (cafés, airports)
- Built-in protections: cross-site write blocking (other websites can't touch your records), origin checks on the
  local control endpoint, filename sanitization, and no-overwrite concurrent uploads

**How large can a single file be?**
- 2 GB per file; selecting multiple files into a ZIP has no total size limit (streamed while packing, no extra disk usage)

## No browser? Command line works too (Linux / SSH)

Can't open a browser on that Linux box? curl is enough (copyable commands are also on the page):

```bash
# List transfers (ID / type / size / filename)
curl -s http://192.168.x.x:7391/api/list.txt

# Download by ID (-OJ keeps the original filename)
curl -OJ http://192.168.x.x:7391/api/download/<ID>

# Linux → PC file upload (PC pops a notification within 3 seconds)
curl -F files=@report.pdf http://192.168.x.x:7391/api/upload

# Linux → PC text
curl -F text="some content" http://192.168.x.x:7391/api/text
```

## For developers

**Run from source** (needs [uv](https://docs.astral.sh/uv/) and Python 3.11+):

```bash
git clone https://github.com/kingdomlight/lan-transfer.git
cd lan-transfer
uv sync
uv run lan-file-transfer                # desktop mode
uv run lan-file-transfer --server-only  # headless server mode
```

**Project layout**:

```
lan-transfer/
├── backend/src/lan_transfer/   # backend package: app.py (FastAPI + data layer), main.py (desktop entry / process supervision)
├── frontend/                   # single-page frontend index.html (inlined styles, works offline) + tailwind config
├── assets/                     # icons
├── tests/                      # pytest, 29 cases
├── lan-transfer.spec           # PyInstaller packaging config (single source of truth)
└── build_exe.bat               # one-click build → dist/lan-transfer.exe
```

**Run the tests**:

```bash
uv run pytest tests -v
```

**After changing frontend styles**, regenerate the inlined CSS (the page works offline, no CDN):

```bash
cd frontend
npx -y tailwindcss@3.4.17 -c tailwind.config.js -i tailwind.input.css -o tailwind.gen.css --minify
# Replace the first <style>…</style> block in index.html with tailwind.gen.css, then delete the generated file
```

**Process model** (why it doesn't leave zombie processes behind like many small tools do):
a slim GUI process owns the window; a supervisor process handles desktop capabilities and watchdog duty;
a service process runs the HTTP server. The three watch each other — normal close, force kill, or a mid-layer
crash all clean up within seconds, leaving no orphan processes or locked ports.

## Changelog

See [Releases](https://github.com/kingdomlight/lan-transfer/releases) — every version has notes; the exe is attached.

## License

Free for personal use. The code currently ships without an open-source license — contact the author before redistributing.
