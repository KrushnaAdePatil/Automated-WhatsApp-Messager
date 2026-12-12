# Automated WhatsApp Messenger

A Python automation platform for scheduling and dispatching WhatsApp text messages, recurring reminders, media attachments, and personalized bulk business notifications using **Selenium** or **PyWhatKit**.

## Key Features

- **Authentic WhatsApp Web UI & Data Analysis (HTML5, CSS3, Vanilla JS, Python)**:
  - WhatsApp Web 2-pane layout with Light/Dark theme toggle, doodle chat wallpaper, outgoing green message bubbles, delivery checkmarks (`🕒`, `✓`, blue `✓✓`), inline media previews, and expandable schedule/template/attachment compose bar.
  - Pure-Python Data Analysis module (`whatsapp_messenger/analytics.py`) + HTML5 `<canvas>` charts (14-day dispatch trend, delivery status donut, Selenium vs. PyWhatKit engine comparison, 24-hour activity histogram, and automated insights).
- **Dual Delivery Engines**:
  - **Selenium WebDriver (`selenium`)**: Automates WhatsApp Web in Chrome with a persistent `--user-data-dir` profile (scan the QR code once and stay logged in). Supports text, images, videos, audio, PDFs/documents, individual contacts, bulk broadcasts, and direct WhatsApp group chats.
  - **PyWhatKit (`pywhatkit`)**: Lightweight dispatch wrapper for instant text, image captions, and group messages.
  - **Mock (`mock`)**: Deterministic dry-run engine for testing and campaign verification without opening a browser.
- **Persistent Scheduling & Recurring Reminders**:
  - SQLite-backed job queue (`data/messenger.db`) survives restarts.
  - Supports one-time future timestamps and recurring cadences (`hourly`, `daily`, `weekly`, `monthly`, `interval_minutes:<N>`).
- **Bulk Recipient Groups & Business Notification Workflows**:
  - Contact management with E.164 phone normalization (`phonenumbers`), custom metadata fields, and **opt-out (DND)** protection.
  - CSV bulk contact import with automatic group assignment.
  - Built-in reusable business templates (`appointment_reminder`, `payment_due_alert`, `order_dispatched`, `team_daily_standup`) with `{variable}` interpolation.
  - Configurable anti-rate-limit delays, exponential-backoff retries on transient errors, and CSV delivery audit exports.
- **CLI & Web Dashboard**:
  - Full-featured CLI (`python -m whatsapp_messenger`) and dark-themed Flask Web Dashboard + REST API (`python -m whatsapp_messenger web`).

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

## Quick Start

### 1. Launch the Web Dashboard (with integrated background scheduler)
```powershell
.\.venv\Scripts\python.exe -m whatsapp_messenger web --host 127.0.0.1 --port 5000
```
Open `http://127.0.0.1:5000` in your browser. On the first live Selenium dispatch, Chrome opens WhatsApp Web—scan the QR code once and your session is persisted in `data/chrome_profile/`.

### 2. CLI Examples

Seed business templates:
```powershell
.\.venv\Scripts\python.exe -m whatsapp_messenger template seed
```

Import contacts from CSV into a bulk group:
```powershell
.\.venv\Scripts\python.exe -m whatsapp_messenger contact import-csv clients.csv --group "VIP Clients"
```

Send an immediate message with a PDF attachment via Selenium:
```powershell
.\.venv\Scripts\python.exe -m whatsapp_messenger send --to "+14155552671" --message "Here is your invoice." --media "invoice.pdf" --engine selenium
```

Schedule a recurring daily reminder for a bulk recipient group:
```powershell
.\.venv\Scripts\python.exe -m whatsapp_messenger schedule --title "Daily Renewal Reminder" --group "VIP Clients" --template payment_due_alert --at "2026-12-11 09:00" --recurrence daily --engine selenium
```

Run the persistent background scheduler worker (if not using `web`):
```powershell
.\.venv\Scripts\python.exe -m whatsapp_messenger worker
```

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
