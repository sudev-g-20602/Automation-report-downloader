# QAP Report Downloader

A web application that downloads and organizes QAP automation test failure reports from Zoho's internal report system.

## What it does

Given a QAP report URL, this tool:

1. **Authenticates** using your browser cookies (or Zoho SSO)
2. **Fetches** all test case data via QAP REST APIs
3. **Downloads** failure videos, screenshots, steps to reproduce
4. **Generates** a self-contained HTML report with all details
5. **Packages** everything as a ZIP for download

Supports both full report URLs and single-case URLs.

## Server Deployment (Docker)

### Prerequisites

- A Linux server with Docker and Docker Compose installed
- Network access from the server to the QAP machines (`crmqa-*.csez.zohocorpin.com`)

### 1. Clone and configure

```bash
git clone <repo-url> /opt/report-downloader
cd /opt/report-downloader

# Create your .env from the example
cp .env.example .env
```

Edit `.env`:

```bash
# Generate a secret key
python3 -c "import secrets; print(secrets.token_urlsafe(32))"

# Set the values
APP_SECRET_KEY=<paste-generated-key>
APP_PORT=80

# Zoho OAuth (optional — skip if using manual cookie paste only)
ZOHO_CLIENT_ID=1000.YOUR_CLIENT_ID
ZOHO_CLIENT_SECRET=YOUR_SECRET
ZOHO_REDIRECT_URI=http://your-server-hostname/auth/callback
ZOHO_ACCOUNTS_URL=https://accounts.zoho.in
```

### 2. Start the server

```bash
docker compose up -d --build
```

The app is now accessible at `http://<server-ip>/` (or whatever port you set in `APP_PORT`).

### 3. Verify it's running

```bash
# Check container status
docker compose ps

# Check health
curl http://localhost/health

# View logs
docker compose logs -f app
```

### Management commands

```bash
# Stop
docker compose down

# Restart after config changes
docker compose up -d --build

# View live logs
docker compose logs -f

# Back up the database
docker compose cp app:/app/data/app.db ./backup_app.db
```

### Zoho OAuth setup (optional)

If you want team members to sign in via Zoho instead of pasting cookies manually:

1. Go to [Zoho API Console](https://api-console.zoho.com)
2. Create a **Server-based Application**
3. Set the **Redirect URI** to `http://<your-server>/auth/callback`
4. Copy the Client ID and Client Secret into `.env`
5. Restart: `docker compose up -d --build`

## Zoho Catalyst Deployment (AppSail)

### Prerequisites

- [Catalyst CLI](https://docs.catalyst.zoho.com/en/cli/v1/install-cli/) installed
- A Catalyst project created in the [Catalyst Console](https://console.catalyst.zoho.com)

### 1. Initialize and link

```bash
cd /path/to/report-downloader
catalyst init    # select your project when prompted
```

This fills in `catalyst-config.json` with your project ID and key.

### 2. Configure environment variables

In the Catalyst Console, go to **AppSail > Environment Variables** and set:

| Variable | Value |
|---|---|
| `APP_SECRET_KEY` | A random string (generate with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`) |
| `ZOHO_CLIENT_ID` | Your Zoho OAuth client ID (optional) |
| `ZOHO_CLIENT_SECRET` | Your Zoho OAuth client secret (optional) |
| `ZOHO_REDIRECT_URI` | `https://your-app.catalystserverless.com/auth/callback` (optional) |
| `ZOHO_ACCOUNTS_URL` | `https://accounts.zoho.com` (or `.zoho.in`) (optional) |

### 3. Deploy

```bash
catalyst deploy
```

Your app will be live at the URL shown in the Catalyst Console.

### Important notes for Catalyst

- **Network access**: The app needs to reach internal QAP machines (`crmqa-*.csez.zohocorpin.com:8443`). Verify that your Catalyst project has network access to these hosts. If not, you may need an internal server deployment instead (see Docker section above).
- **Video generation**: If `opencv` system libraries (`libgl1`, `libglib2.0`) are not available on Catalyst, MP4 video generation will be skipped automatically. The image slideshow and all other features still work.
- **Storage**: Files (SQLite DB, reports) are ephemeral on AppSail -- they reset on redeployment. Downloaded reports should be fetched promptly.
- **Port**: The app automatically reads `X_ZOHO_CATALYST_LISTEN_PORT` from the environment.

---

## Local Development

### Install dependencies

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Run locally

```bash
python main.py
```

Opens at **http://127.0.0.1:8000**.

### CLI Mode

```bash
# Save cookies first
python main.py cli save-cookies "JSESSIONID=...; aalam_auth_key=..."

# Download a report
python main.py cli download \
  --base-url https://crmqa-u22-20.csez.zohocorpin.com:8443 \
  --report-name "Feb_26_2026_Feature_..."

# Clear saved session
python main.py cli clear-session
```

## How Authentication Works

The QAP APIs use cookie-based auth. To get cookies:

1. Open the QAP report in your browser
2. Open DevTools (Cmd+Option+I / F12) -> Network tab
3. Right-click any request -> Copy as cURL
4. Paste the cookie value into the app

Key cookies: `JSESSIONID`, `aalam_auth_key`

## Architecture

```
main.py              -> Entry point (web server or CLI)
app.py               -> FastAPI backend (REST API + WebSocket)
templates/index.html -> Web UI
src/
├── qap_client.py    -> HTTP client for QAP REST APIs
├── auth.py          -> Cookie-based authentication management
├── extractor.py     -> Report data extraction and parsing
├── organizer.py     -> Folder structure and file organization
├── report_viewer.py -> Self-contained HTML report generator
├── video_maker.py   -> Screenshot-to-MP4 video generator
├── jobs.py          -> Background job management with progress
├── database.py      -> SQLite storage for users/jobs
├── zoho_oauth.py    -> Zoho OAuth 2.0 client
├── config_loader.py -> YAML config reader
└── cookie_bridge.py -> Browser cookie extraction (local only)
Dockerfile           -> Container image
docker-compose.yml   -> Production deployment (app + nginx)
nginx.conf           -> Reverse proxy config
config.yaml          -> App configuration
```
