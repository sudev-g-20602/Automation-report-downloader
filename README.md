# QAP Report Downloader

A web application that downloads and organizes QAP automation test failure reports from Zoho's internal report system.

## What it does

Given a QAP report name and server URL, this tool:

1. **Authenticates** using your browser cookies (from an active QAP session)
2. **Fetches** all test case data via QAP REST APIs
3. **Organizes** everything into a clean downloadable folder structure
4. **Packages** the output as a ZIP for easy download

## Output Structure

```
reports/
└── <report_name>_<timestamp>/
    ├── summary.json
    ├── raw_api_responses/
    │   ├── full_report.json
    │   ├── row_count.json
    │   ├── verified_count.json
    │   └── distinct_status.json
    └── test_cases/
        ├── 001_<case_name>/
        │   ├── details.json
        │   ├── case_description.txt
        │   ├── failure_details.txt
        │   ├── additional_info.txt
        │   └── raw.json
        ├── 002_<case_name>/
        │   └── ...
        └── ...
```

## Setup

### 1. Install Python dependencies

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Usage

### Web Application (recommended)

```bash
python main.py
```

Opens at **http://127.0.0.1:8000** where you can:

1. **Paste your cookies** from the QAP report page (via DevTools)
2. Enter the **QAP server URL** and **report name**
3. Click **Download Report**
4. Watch real-time progress
5. Download the completed report as a ZIP

### CLI Mode

```bash
# Save cookies first
python main.py cli save-cookies "JSESSIONID=...; aalam_auth_key=..."

# Download a report
python main.py cli download \
  --base-url https://crmqa-u22-20.csez.zohocorpin.com:8443 \
  --report-name "Feb_26_2026_Feature_..."

# Extract cookies from Chrome automatically
python main.py cli extract-browser-cookies crmqa-u22-20.csez.zohocorpin.com

# Clear saved session
python main.py cli clear-session
```

## How Authentication Works

The QAP APIs use cookie-based auth. To get cookies:

1. Open the QAP report in your browser
2. Open DevTools (Cmd+Option+I) → Network tab
3. Right-click any request → Copy as cURL
4. Paste the cookie value into the app

Key cookies: `JSESSIONID`, `aalam_auth_key`

## Architecture

```
main.py              → Entry point (web server or CLI)
app.py               → FastAPI backend (REST API + WebSocket)
templates/index.html → Web UI
src/
├── qap_client.py    → HTTP client for QAP REST APIs
├── auth.py          → Cookie-based authentication management
├── extractor.py     → Report data extraction and parsing
├── organizer.py     → Folder structure and file organization
├── downloader.py    → Filename utilities
├── jobs.py          → Background job management with progress
├── config_loader.py → YAML config reader
└── cookie_bridge.py → Browser cookie extraction (local only)
config.yaml          → Configuration
```

## Catalyst Deployment

This app is designed to run on Zoho Catalyst AppSail (Python 3.9).
No browser binaries required — uses pure HTTP API calls.
