#!/usr/bin/env python3
import sys
if sys.version_info < (3, 9):
    sys.exit("This application requires Python 3.9+. Run with: python3 main.py")
# -*- coding: utf-8 -*-
"""
Automation Report Downloader

Web mode (default):
    python main.py
    python main.py --port 9000

CLI mode:
    python main.py cli download --base-url URL --report-name NAME
    python main.py cli save-cookies "cookie_string"
    python main.py cli clear-session
"""

import json
import os
import sys

import click
from rich.console import Console

console = Console()

BANNER = """
[bold blue]╔══════════════════════════════════════════════════╗
║      Automation Report Downloader                ║
║      QAP Report Extraction Tool                  ║
╚══════════════════════════════════════════════════╝[/bold blue]
"""


@click.group(invoke_without_command=True)
@click.option("--config", "-c", default="config.yaml", help="Config file path")
@click.option("--port", "-p", default=None, type=int, help="Web server port")
@click.option("--host", default="127.0.0.1", help="Web server host")
@click.pass_context
def main(ctx, config, port, host):
    """Automation Report Downloader — extract QAP test reports."""
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config

    # Catalyst sets X_ZOHO_CATALYST_LISTEN_PORT; fall back to 8000 otherwise
    if port is None:
        port = int(os.environ.get("X_ZOHO_CATALYST_LISTEN_PORT", 8000))

    ctx.obj["port"] = port
    ctx.obj["host"] = host

    if ctx.invoked_subcommand is None:
        launch_web(host, port)


def launch_web(host: str, port: int):
    import uvicorn
    console.print(BANNER)
    console.print(f"[bold green]Starting web server...[/bold green]")
    console.print(f"[bold]Open in browser:[/bold] http://{host}:{port}\n")
    uvicorn.run("app:app", host=host, port=port, reload=False, log_level="info")


# ── CLI sub-commands ───────────────────────────────────────────────────

@main.group()
@click.pass_context
def cli(ctx):
    """CLI mode — run commands from the terminal."""
    from src.config_loader import load_config
    ctx.obj["config"] = load_config(ctx.obj["config_path"])


@cli.command()
@click.option("--base-url", required=True, help="QAP server base URL (e.g. https://host:8443)")
@click.option("--report-name", required=True, help="Full report name")
@click.option("--cookies-from", default=None, help="Path to cookies JSON file")
@click.pass_context
def download(ctx, base_url, report_name, cookies_from):
    """Download a full report via API."""
    from src.auth import AuthManager
    from src.extractor import ReportExtractor
    from src.organizer import ReportOrganizer
    from src.qap_client import QAPClient

    config = ctx.obj["config"]
    console.print(BANNER)
    console.print(f"[bold]Server:[/bold] {base_url}")
    console.print(f"[bold]Report:[/bold] {report_name}\n")

    # Load cookies
    auth = AuthManager(config)
    if cookies_from:
        with open(cookies_from) as f:
            cookies = json.load(f)
        auth.save_cookies(cookies)
    else:
        cookies = auth.get_cookies()

    if not cookies:
        console.print("[bold red]No cookies found. Use 'cli save-cookies' first.[/bold red]")
        sys.exit(1)

    valid, msg = auth.validate_cookies(cookies)
    if not valid:
        console.print(f"[yellow]{msg}[/yellow]")

    client = QAPClient(base_url, cookies, verify_ssl=False)

    console.rule("[bold cyan]Step 1: Extracting Report Data")
    extractor = ReportExtractor(config)

    def on_progress(step, msg, pct):
        console.print(f"  [dim]{pct:.0f}%[/dim] {msg}")

    report = extractor.extract(client, report_name, on_progress)

    if not report.test_cases:
        console.print("[yellow]No test cases extracted.[/yellow]")
        console.print("[dim]Check raw API responses in the output directory.[/dim]")

    console.rule("[bold cyan]Step 2: Saving Report")
    organizer = ReportOrganizer(config)
    output_dir = organizer.save_report(report, client, on_progress)

    console.rule("[bold green]Done!")
    console.print(f"\n[bold green]Report saved![/bold green]")
    console.print(f"[bold]Location:[/bold] {output_dir.resolve()}")
    console.print(f"[bold]Test cases:[/bold] {len(report.test_cases)}")


@cli.command("save-cookies")
@click.argument("cookie_string")
@click.pass_context
def save_cookies(ctx, cookie_string):
    """Save authentication cookies from a raw cookie string."""
    from src.auth import AuthManager
    config = ctx.obj["config"]
    auth = AuthManager(config)
    cookies = auth.parse_cookie_string(cookie_string)

    if not cookies:
        console.print("[red]Could not parse any cookies from the input.[/red]")
        sys.exit(1)

    auth.save_cookies(cookies)
    valid, msg = auth.validate_cookies(cookies)
    console.print(f"[green]Saved {len(cookies)} cookies.[/green]")
    if not valid:
        console.print(f"[yellow]{msg}[/yellow]")


@cli.command("clear-session")
@click.pass_context
def clear_session(ctx):
    """Clear the saved authentication session."""
    from src.auth import AuthManager
    config = ctx.obj["config"]
    auth = AuthManager(config)
    auth.clear_session()
    console.print("[green]Session cleared.[/green]")


@cli.command("extract-browser-cookies")
@click.argument("domain")
@click.option("--browser", default="chrome", help="Browser name (chrome, edge, brave)")
@click.pass_context
def extract_browser_cookies(ctx, domain, browser):
    """Extract cookies from your browser for a domain."""
    from src.auth import AuthManager
    config = ctx.obj["config"]
    auth = AuthManager(config)
    cookies = auth.import_from_browser(domain, browser)

    if cookies:
        console.print(f"[green]Extracted {len(cookies)} cookies from {browser}.[/green]")
    else:
        console.print(f"[red]No cookies found in {browser} for {domain}.[/red]")


if __name__ == "__main__":
    main()
