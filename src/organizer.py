"""
Output organizer — saves extracted report data into a clean folder structure.

Output:
    reports/
    └── <report_name>_<timestamp>/
        ├── summary.json
        ├── report_metadata.json
        ├── raw_api_responses/
        │   └── *.json
        └── test_cases/
            ├── 001_<feature>_<method_id>/
            │   ├── details.json
            │   ├── case_description.txt
            │   ├── failure_details.txt
            │   ├── links.json
            │   └── raw.json
            └── ...
"""

import json
import re
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from .extractor import ReportData, TestCaseData
from .qap_client import QAPClient
from .video_maker import create_steps_video
from .report_viewer import generate_report_html

logger = logging.getLogger(__name__)


class ReportOrganizer:
    """Organizes extracted report data into a structured folder."""

    def __init__(self, config: dict):
        self.config = config
        self.base_dir = Path(config.get("output", {}).get("base_dir", "reports"))
        self.save_raw = config.get("output", {}).get("save_raw_json", True)

    def save_report(
        self,
        report: ReportData,
        client: Optional[QAPClient] = None,
        on_progress: Optional[callable] = None,
    ) -> Path:
        def _progress(step: str, msg: str, pct: float):
            if on_progress:
                on_progress(step, msg, pct)

        short_name = _shorten_report_name(report.report_name)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_dir = self.base_dir / f"{short_name}_{timestamp}"
        report_dir.mkdir(parents=True, exist_ok=True)

        _progress("save", "Saving summary...", 80)

        # ── Summary ────────────────────────────────────────────────────
        summary = {
            "report_name": report.report_name,
            "base_url": report.base_url,
            "downloaded_at": datetime.now().isoformat(),
            "total_rows": report.total_rows,
            "extracted_cases": len(report.test_cases),
            "verified_count": report.verified_count,
            "distinct_statuses": report.distinct_statuses,
            "cases": [
                {
                    "index": tc.index,
                    "method_id": tc.method_id,
                    "feature": tc.feature_name,
                    "owner": tc.owner,
                    "status": tc.status,
                    "failure": tc.failure_message[:100] if tc.failure_message else "",
                }
                for tc in report.test_cases
            ],
        }
        _write_json(report_dir / "summary.json", summary)

        # ── Report metadata ────────────────────────────────────────────
        if report.report_metadata:
            _write_json(report_dir / "report_metadata.json", report.report_metadata)

        # ── Raw API responses ──────────────────────────────────────────
        if self.save_raw and report.raw_responses:
            raw_dir = report_dir / "raw_api_responses"
            raw_dir.mkdir(exist_ok=True)
            for name, data in report.raw_responses.items():
                _write_json(raw_dir / f"{name}.json", data)

        # ── Test cases ─────────────────────────────────────────────────
        cases_dir = report_dir / "test_cases"
        cases_dir.mkdir(exist_ok=True)

        total = len(report.test_cases)
        case_dir_names: dict[int, str] = {}
        for i, tc in enumerate(report.test_cases):
            pct = 82 + (11 * (i + 1) / max(total, 1))
            _progress("save", f"Saving case {i + 1}/{total} ({tc.feature_name})...", pct)

            dir_name = f"{tc.index:03d}_{sanitize_filename(tc.feature_name)}_{tc.method_id}"
            case_dir_names[tc.index] = dir_name
            case_dir = cases_dir / dir_name
            case_dir.mkdir(exist_ok=True)
            self._save_test_case(tc, case_dir, client)

        # ── Generate consolidated HTML report ────────────────────────
        _progress("save", "Generating HTML report...", 94)
        try:
            html_path = generate_report_html(report, report_dir, case_dir_names)
            if html_path:
                _progress("save", f"Report viewer: {html_path.name}", 96)
        except Exception as e:
            logger.warning("HTML report generation failed: %s", e)

        _progress("save", f"Saved {total} test case(s)", 97)
        logger.info("Report saved to %s", report_dir.resolve())
        return report_dir

    def _save_test_case(
        self, tc: TestCaseData, case_dir: Path, client: Optional[QAPClient]
    ) -> None:

        # ── details.json ───────────────────────────────────────────
        details = {
            "index": tc.index,
            "test_case_id": tc.test_case_id,
            "method_id": tc.method_id,
            "feature_name": tc.feature_name,
            "case_description": tc.case_description,
            "additional_info": tc.additional_info,
            "status": tc.status,
            "final_status": tc.final_status,
            "result": tc.result,
            "owner": tc.owner,
            "machine_name": tc.machine_name,
            "part_name": tc.part_name,
            "start_time": tc.start_time,
            "end_time": tc.end_time,
            "failure_time": tc.failure_time,
            "steps_count": tc.steps_count,
            "server_url": tc.server_url,
            "username": tc.username,
            "belongs_to": tc.belongs_to,
            "failure": {
                "message": tc.failure_message,
                "where_in_ui": tc.failure_where,
                "verification_based_on": tc.failure_verification,
                "reason": tc.failure_reason,
                "due_to": tc.failure_due_to,
                "trace": tc.failure_trace,
            },
            "tags": tc.tags,
            "auto_tags": tc.auto_tags,
            "dependency_tags": tc.dependency_tags,
            "video_player_url": tc.video_player_url,
            "screenshot_url": tc.screenshot_url,
            "reconstructed_dom_url": tc.reconstructed_dom_url,
            "bug_url": tc.bug_url,
            "bug_type": tc.bug_type,
            "bug_state": tc.bug_state,
        }
        _write_json(case_dir / "details.json", details)

        # ── case_description.txt ───────────────────────────────────
        if tc.case_description:
            desc_parts = [tc.case_description]
            if tc.additional_info:
                desc_parts.append(f"\nAdditional Specific Info:\n{tc.additional_info}")
            if tc.configuration:
                desc_parts.append(f"\nConfiguration:\n{tc.configuration}")
            (case_dir / "case_description.txt").write_text(
                "\n".join(desc_parts), encoding="utf-8"
            )

        # ── failure_details.txt ────────────────────────────────────
        if tc.failure_full:
            header = (
                f"Feature: {tc.feature_name}\n"
                f"Method ID: {tc.method_id}\n"
                f"Owner: {tc.owner}\n"
                f"Status: {tc.status}\n"
                f"{'=' * 60}\n\n"
            )
            (case_dir / "failure_details.txt").write_text(
                header + tc.failure_full, encoding="utf-8"
            )

        # ── links.json (all URLs in one place) ────────────────────
        all_links = {}
        if tc.video_player_url:
            all_links["video_player"] = tc.video_player_url
        if tc.screenshot_url:
            all_links["screenshot"] = tc.screenshot_url
        elif tc.screenshot_filename:
            all_links["screenshot_filename"] = tc.screenshot_filename
        if tc.reconstructed_dom_url:
            all_links["reconstructed_dom"] = tc.reconstructed_dom_url
        if tc.assets_base_url:
            all_links["assets_base"] = tc.assets_base_url
        if tc.case_links:
            all_links["case_links"] = tc.case_links
        if tc.file_links:
            all_links["file_links"] = tc.file_links
        if tc.log_urls:
            all_links["log_urls"] = tc.log_urls
        if all_links:
            _write_json(case_dir / "links.json", all_links)

        # ── other_info.json ────────────────────────────────────────
        if tc.other_info:
            _write_json(case_dir / "other_info.json", tc.other_info)

        # ── raw.json ──────────────────────────────────────────────
        if self.save_raw and tc.raw_data:
            _write_json(case_dir / "raw.json", tc.raw_data)

        # ── steps_to_reproduce.txt (from subtitle API) ──────────────
        if tc.steps:
            lines = []
            for s in tc.steps:
                if s.get("description"):
                    lines.append(f"Step {s['step_number']:>3d}: {s['description']}")
            if lines:
                (case_dir / "steps_to_reproduce.txt").write_text(
                    "\n".join(lines), encoding="utf-8"
                )

        # ── steps_log.html (from getStepsFromRemoteMachine API) ───
        if tc.steps_html:
            (case_dir / "steps_log.html").write_text(
                tc.steps_html, encoding="utf-8"
            )

        # ── Download step screenshots ──────────────────────────────
        if tc.steps and client and tc.assets_base_url:
            steps_dir = case_dir / "steps"
            steps_dir.mkdir(exist_ok=True)
            downloaded = 0
            for s in tc.steps:
                fname = s.get("filename", "")
                if not fname:
                    continue
                url = f"{tc.assets_base_url}/{fname}"
                num = s.get("step_number", 0)
                dest = steps_dir / f"{num:03d}_{fname}"
                if client.download_asset(url, str(dest)):
                    downloaded += 1
            logger.info("Downloaded %d/%d step screenshots for case %s", downloaded, len(tc.steps), tc.method_id)

            # Generate an HTML viewer for easy browsing
            self._generate_steps_viewer(tc, case_dir)

            # Generate MP4 video from the step screenshots
            video_title = f"{tc.feature_name} — {tc.method_id}"
            video_path = str(case_dir / "steps_video.mp4")
            result = create_steps_video(tc.steps, steps_dir, video_path, title=video_title)
            if result:
                logger.info("Generated steps video for case %s", tc.method_id)
            else:
                logger.warning("Video generation failed for case %s (steps=%d, downloaded=%d)", tc.method_id, len(tc.steps), downloaded)
        else:
            if not tc.steps:
                logger.debug("No steps for case %s — skipping screenshots/video", tc.method_id)
            elif not tc.assets_base_url:
                logger.warning("No assets_base_url for case %s — cannot download screenshots", tc.method_id)

        # ── Download failure screenshot ────────────────────────────
        if tc.screenshot_url and client:
            ext = _guess_ext(tc.screenshot_filename, ".png")
            if client.download_asset(tc.screenshot_url, str(case_dir / f"failure_screenshot{ext}")):
                logger.info("Downloaded failure screenshot for case %s", tc.method_id)

        # ── Download reconstructed DOM ─────────────────────────────
        if tc.reconstructed_dom_url and client:
            dom_path = case_dir / "reconstructed_dom.html"
            if client.download_asset(tc.reconstructed_dom_url, str(dom_path)):
                logger.info("Downloaded DOM for case %s", tc.method_id)

        # ── Download linked files (API details, etc.) ──────────────
        if tc.case_links and client:
            links_dir = case_dir / "linked_files"
            links_dir.mkdir(exist_ok=True)
            for name, url in tc.case_links.items():
                if not url or not isinstance(url, str):
                    continue
                ext = ".html" if url.endswith(".html") else ".json" if url.endswith(".json") else ".txt"
                fname = sanitize_filename(name) + ext
                client.download_asset(url, str(links_dir / fname))


    def _generate_steps_viewer(self, tc: TestCaseData, case_dir: Path) -> None:
        """Generate an HTML page that shows step screenshots with descriptions."""
        steps_with_desc = [s for s in tc.steps if s.get("description")]
        if not steps_with_desc:
            return

        rows = ""
        for s in steps_with_desc:
            num = s.get("step_number", 0)
            fname = s.get("filename", "")
            desc = s.get("description", "").replace("<", "&lt;").replace(">", "&gt;")
            img_path = f"steps/{num:03d}_{fname}"
            rows += f"""
        <div class="step">
            <div class="step-num">Step {num}</div>
            <div class="step-desc">{desc}</div>
            <img src="{img_path}" alt="Step {num}" loading="lazy" onclick="this.classList.toggle('zoomed')"/>
        </div>"""

        html = f"""<!DOCTYPE html>
<html><head>
    <meta charset="utf-8">
    <title>Steps - {tc.feature_name} ({tc.method_id})</title>
    <style>
        body {{ font-family: -apple-system, sans-serif; background: #111; color: #e0e0e0; padding: 2rem; }}
        h1 {{ font-size: 1.2rem; color: #8ab4f8; margin-bottom: 0.5rem; }}
        .meta {{ color: #888; font-size: 0.85rem; margin-bottom: 2rem; }}
        .step {{ margin-bottom: 2rem; border: 1px solid #333; border-radius: 8px; overflow: hidden; }}
        .step-num {{ background: #1a2233; padding: 0.5rem 1rem; font-weight: 700; color: #8ab4f8; font-size: 0.85rem; }}
        .step-desc {{ padding: 0.75rem 1rem; font-size: 0.9rem; border-bottom: 1px solid #333; }}
        img {{ width: 100%; display: block; cursor: pointer; transition: transform 0.2s; }}
        img.zoomed {{ transform: scale(1.5); transform-origin: top left; }}
    </style>
</head><body>
    <h1>{tc.feature_name} — {tc.method_id}</h1>
    <div class="meta">Owner: {tc.owner} | Status: {tc.status} | {len(steps_with_desc)} steps</div>
    {rows}
</body></html>"""

        (case_dir / "steps_viewer.html").write_text(html, encoding="utf-8")


# ── Helpers ────────────────────────────────────────────────────────────

def sanitize_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = re.sub(r"\s+", "_", name)
    name = name.strip("_.")
    return name[:120] if name else "unnamed"


def _guess_ext(filename: str, default: str = ".png") -> str:
    lower = filename.lower()
    for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".webm"):
        if lower.endswith(ext):
            return ext
    return default


def _shorten_report_name(name: str) -> str:
    name = sanitize_filename(name)
    return name[:80] if len(name) > 80 else name


def _write_json(path: Path, data) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, default=str)
