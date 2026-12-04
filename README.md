> [!NOTE]
> **AI-Built Project Disclaimer:** This entire project was designed, written, and maintained **entirely by AI**. It is built and tested **only on macOS (Apple Silicon) with Alfred 6** and is not guaranteed to work on other setups. Review the source and install at your own discretion.

# Antigravity Limits (Alfred Workflow)

An **Alfred 6** native Alfred UI (`.alfredui`) workflow that displays your **Google Antigravity (`agy`)** model quota limits and remaining AI credits at a glance.

## What It Does

- **Native Alfred 6 UI** — renders quota cards with colour-coded linear progress bars (green / orange / red) directly inside Alfred's window (`blur` + automatic light/dark appearance).
- **Clean CLI quota checks** — fetches 5-hour and weekly quota pools via `agy usage --json` (introduced in `agy 1.5.22`, no conversation started) and remaining AI credits via `agy --print /credits --output-format json` in parallel.
- **Instant cached load + background refresh** — shows the last cached snapshot immediately on open (`preload`), then refreshes asynchronously when the cache TTL expires (`launched`) under a single-flight file lock.
- **Reset countdowns & timestamps** — displays used percentage (`0–100%`), relative countdown (`resets in 2h 42m`), and local reset time for every quota bucket.
- **Keyboard-first controls** — `⌘R` to force a live refresh, `⌘C` to copy a plain-text summary to the clipboard, `Esc` to close.

## Requirements

- macOS (tested on Apple Silicon)
- **Alfred 6+** with Powerpack (uses the native `alfredui` object)
- **Google Antigravity CLI (`agy`) `>= 1.5.22`** signed in (`agy usage --json` must work from your terminal)
- Python 3 (stdlib only, no third-party dependencies)

## Install

### Option 1: Download the `.alfredworkflow` release

1. Download `Antigravity-Limits.alfredworkflow` from the [latest GitHub Release](https://github.com/Gallardo994/alfred-agy-limits/releases/latest).
2. Double-click the file to import it into Alfred 6.

### Option 2: Build from source

```bash
git clone https://github.com/Gallardo994/alfred-agy-limits.git
cd alfred-agy-limits
./build.sh
open Antigravity-Limits.alfredworkflow
```

## Usage

- Type **`usage`** or **`limits`** in Alfred and press Enter.
- **`⌘R`** — force a live refresh from `agy`.
- **`⌘C`** — copy a plain-text quota summary to the clipboard.
- **`Esc`** — close the panel.

## Configuration

Open **Alfred Preferences → Workflows → Antigravity Limits → Configure Workflow…**:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `agy_bin` | `~/.local/bin/agy` | Path to the `agy` CLI binary (falls back to `PATH`, `~/.local/bin/agy`, `/opt/homebrew/bin/agy`, `/usr/local/bin/agy`). |
| `cache_ttl` | `180` | Auto-refresh interval in seconds when opening the UI (`0` = always refresh). |
