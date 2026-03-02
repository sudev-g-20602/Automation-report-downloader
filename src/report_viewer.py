"""
Report viewer — generates a single self-contained HTML page that lets users
browse all downloaded test-case data (descriptions, failures, step screenshots,
videos, metadata) in one place.

The HTML is placed at the report root directory and references all downloaded
assets via relative paths.
"""

import json
import logging
import re
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Optional

from .extractor import ReportData, TestCaseData

logger = logging.getLogger(__name__)


def generate_report_html(
    report: ReportData,
    report_dir: Path,
    case_dir_names: dict[int, str],
) -> Optional[Path]:
    """
    Generate report.html at the report root.

    Args:
        report: The extracted report data.
        report_dir: Root directory of the saved report.
        case_dir_names: Mapping of test case index -> folder name under test_cases/.

    Returns:
        Path to the generated HTML file, or None on failure.
    """
    cases_dir = report_dir / "test_cases"

    status_counts = {}
    owner_counts = {}
    for tc in report.test_cases:
        s = tc.status or "unknown"
        status_counts[s] = status_counts.get(s, 0) + 1
        o = tc.owner or "unknown"
        owner_counts[o] = owner_counts.get(o, 0) + 1

    case_cards = []
    for tc in report.test_cases:
        dir_name = case_dir_names.get(tc.index, "")
        case_path = cases_dir / dir_name if dir_name else None
        card_html = _render_case_card(tc, dir_name, case_path)
        case_cards.append(card_html)

    status_badges_html = _render_status_summary(status_counts)
    owner_options = "".join(
        f'<option value="{escape(o)}">{escape(o)} ({c})</option>'
        for o, c in sorted(owner_counts.items(), key=lambda x: -x[1])
    )

    html = _HTML_TEMPLATE.replace("{{REPORT_NAME}}", escape(report.report_name))
    html = html.replace("{{DOWNLOAD_DATE}}", datetime.now().strftime("%Y-%m-%d %H:%M"))
    html = html.replace("{{TOTAL_CASES}}", str(len(report.test_cases)))
    html = html.replace("{{BASE_URL}}", escape(report.base_url))
    html = html.replace("{{STATUS_BADGES}}", status_badges_html)
    html = html.replace("{{OWNER_OPTIONS}}", owner_options)
    html = html.replace("{{CASE_CARDS}}", "\n".join(case_cards))

    out_path = report_dir / "report.html"
    out_path.write_text(html, encoding="utf-8")
    logger.info("Generated report viewer: %s", out_path)
    return out_path


def _render_status_summary(counts: dict[str, int]) -> str:
    parts = []
    for status, count in sorted(counts.items(), key=lambda x: -x[1]):
        cls = _status_css_class(status)
        parts.append(f'<span class="badge {cls}">{escape(status)} <b>{count}</b></span>')
    return " ".join(parts)


def _render_case_card(tc: TestCaseData, dir_name: str, case_path: Optional[Path]) -> str:
    idx = tc.index
    status_cls = _status_css_class(tc.status)
    feature_esc = escape(tc.feature_name or "unnamed")
    method_esc = escape(tc.method_id)
    owner_esc = escape(tc.owner or "")
    status_esc = escape(tc.status or "")

    base = f"test_cases/{dir_name}" if dir_name else ""

    # ── Overview tab (Description + Failure + Video) ────────────
    overview_html = ""

    # Description section
    if tc.case_description:
        overview_html += f'<div class="desc-block"><h4>Case Description</h4><p>{_nl2br(escape(tc.case_description))}</p></div>'
    if tc.additional_info:
        overview_html += f'<div class="desc-block"><h4>Additional Info</h4><p>{_nl2br(escape(tc.additional_info))}</p></div>'
    if tc.configuration:
        overview_html += f'<div class="desc-block"><h4>Configuration</h4><p>{_nl2br(escape(tc.configuration))}</p></div>'

    # Failure section
    has_failure = tc.failure_message or tc.failure_where or tc.failure_reason
    if has_failure:
        overview_html += '<div class="section-divider"></div>'
    if tc.failure_message:
        overview_html += f'<div class="fail-msg"><strong>Failure:</strong> {_nl2br(escape(tc.failure_message))}</div>'
    if tc.failure_where:
        overview_html += f'<div class="fail-row"><strong>Where in UI:</strong> {escape(tc.failure_where)}</div>'
    if tc.failure_verification:
        overview_html += f'<div class="fail-row"><strong>Verification Based On:</strong> {escape(tc.failure_verification)}</div>'
    if tc.failure_reason:
        overview_html += f'<div class="fail-row"><strong>Reason:</strong> {_nl2br(escape(tc.failure_reason))}</div>'
    if tc.failure_due_to:
        overview_html += f'<div class="fail-row"><strong>Due to:</strong> {escape(tc.failure_due_to)}</div>'
    if tc.failure_time:
        overview_html += f'<div class="fail-row"><strong>Failure Time:</strong> {escape(tc.failure_time)}</div>'

    # Failure screenshot
    if case_path and (case_path / "failure_screenshot.png").exists():
        overview_html += f'<div class="fail-screenshot"><h4>Failure Screenshot</h4><img src="{base}/failure_screenshot.png" alt="Failure" loading="lazy" onclick="openLightbox(this.src)"/></div>'

    if tc.failure_trace:
        trace_esc = escape(tc.failure_trace)
        overview_html += f'<details class="trace"><summary>Stack Trace</summary><pre>{trace_esc}</pre></details>'

    # Reconstructed DOM link
    has_dom = case_path and (case_path / "reconstructed_dom.html").exists()
    if has_dom:
        overview_html += f'<div class="desc-block"><h4>Reconstructed DOM</h4><a href="{base}/reconstructed_dom.html" target="_blank">Open Reconstructed DOM</a></div>'

    # Failure video (steps_video.mp4)
    has_video = case_path and (case_path / "steps_video.mp4").exists()
    if has_video:
        overview_html += '<div class="section-divider"></div>'
        overview_html += f'<div class="desc-block"><h4>Failure Video</h4></div>'
        overview_html += f'<div class="video-wrap"><video controls preload="metadata"><source src="{base}/steps_video.mp4" type="video/mp4"></video></div>'

    if not overview_html:
        overview_html = '<p class="empty">No description or failure data available.</p>'

    # ── Steps to Reproduce tab (HTML log from remote machine) ───
    steps_log_html = ""
    has_steps_log = case_path and (case_path / "steps_log.html").exists()
    if has_steps_log:
        raw_html = (case_path / "steps_log.html").read_text(encoding="utf-8", errors="replace")
        sanitized = _sanitize_steps_html(raw_html)
        steps_log_html += '<div class="steps-log-toolbar">'
        steps_log_html += f'<button class="slide-btn" onclick="goToFailure({idx})">Go To Failure</button>'
        steps_log_html += f'<button class="slide-btn" onclick="toggleLogGrouping({idx})">Group Steps</button>'
        steps_log_html += '</div>'
        steps_log_html += f'<div class="steps-log-wrap" id="stepslog-{idx}">{sanitized}</div>'
    elif tc.steps:
        steps_log_html += '<ol class="steps-text-list">'
        for s in tc.steps:
            if s.get("description"):
                steps_log_html += f'<li>{escape(s["description"])}</li>'
        steps_log_html += '</ol>'

    if not steps_log_html:
        steps_log_html = '<p class="empty">No steps log available.</p>'

    # ── Screenshots tab (image slideshow, no video) ─────────────
    screenshots_html = ""
    steps_with_imgs = []
    if tc.steps and case_path:
        for s in tc.steps:
            fname = s.get("filename", "")
            num = s.get("step_number", 0)
            if not fname:
                continue
            img_file = case_path / "steps" / f"{num:03d}_{fname}"
            if img_file.exists():
                steps_with_imgs.append({
                    "num": num,
                    "desc": s.get("description", ""),
                    "src": f"{base}/steps/{num:03d}_{fname}",
                })

    if steps_with_imgs:
        screenshots_html += f'<div class="slideshow" data-case="{idx}">'
        screenshots_html += '<div class="slide-controls">'
        screenshots_html += f'<button onclick="slideNav({idx},-1)" class="slide-btn">&larr; Prev</button>'
        screenshots_html += f'<span class="slide-counter" id="counter-{idx}">1 / {len(steps_with_imgs)}</span>'
        screenshots_html += f'<button onclick="slideNav({idx},1)" class="slide-btn">Next &rarr;</button>'
        screenshots_html += f'<button onclick="toggleAutoPlay({idx})" class="slide-btn auto-btn" id="auto-{idx}">Auto Play</button>'
        screenshots_html += '</div>'
        first_desc = escape(steps_with_imgs[0]["desc"]) if steps_with_imgs[0].get("desc") else ""
        screenshots_html += f'<div class="slide-caption" id="caption-{idx}"><span class="cap-step">Step {steps_with_imgs[0]["num"]}</span> {first_desc}</div>'
        screenshots_html += f'<div class="slide-stack">'
        for si, st in enumerate(steps_with_imgs):
            active = " active" if si == 0 else ""
            screenshots_html += f'<div class="slide{active}" data-idx="{si}" data-step="{st["num"]}" data-desc="{escape(st.get("desc",""))}">'
            screenshots_html += f'<img src="{st["src"]}" alt="Step {st["num"]}" onclick="openLightbox(this.src)"/>'
            screenshots_html += '</div>'
        screenshots_html += '</div>'
        screenshots_html += '</div>'

    if not screenshots_html:
        screenshots_html = '<p class="empty">No screenshots available.</p>'

    # ── Details tab ─────────────────────────────────────────────
    detail_rows = [
        ("Method ID", tc.method_id),
        ("Test Case ID", tc.test_case_id),
        ("Status", tc.status),
        ("Final Status", tc.final_status),
        ("Result", tc.result),
        ("Owner", tc.owner),
        ("Machine", tc.machine_name),
        ("Part", tc.part_name),
        ("Start Time", tc.start_time),
        ("End Time", tc.end_time),
        ("Steps Count", str(tc.steps_count) if tc.steps_count else ""),
        ("Server URL", tc.server_url),
        ("Username", tc.username),
    ]
    details_html = '<table class="detail-table">'
    for label, val in detail_rows:
        if val:
            details_html += f"<tr><td>{escape(label)}</td><td>{escape(str(val))}</td></tr>"
    details_html += "</table>"

    all_tags = tc.tags + tc.auto_tags + tc.dependency_tags
    if all_tags:
        tag_spans = " ".join(f'<span class="tag">{escape(t)}</span>' for t in all_tags)
        details_html += f'<div class="tags-row"><h4>Tags</h4>{tag_spans}</div>'

    if tc.bug_url:
        details_html += f'<div class="desc-block"><h4>Bug</h4><a href="{escape(tc.bug_url)}" target="_blank">{escape(tc.bug_url)}</a>'
        if tc.bug_type:
            details_html += f' <span class="tag">{escape(tc.bug_type)}</span>'
        if tc.bug_state:
            details_html += f' <span class="tag">{escape(tc.bug_state)}</span>'
        details_html += "</div>"

    if tc.video_player_url:
        details_html += f'<div class="desc-block"><h4>Video Player (QAP)</h4><a href="{escape(tc.video_player_url)}" target="_blank">Open in QAP</a></div>'

    if tc.other_info:
        info_json = json.dumps(tc.other_info, indent=2, default=str)
        details_html += f'<details class="trace"><summary>Other Info (JSON)</summary><pre>{escape(info_json)}</pre></details>'

    local_files = []
    if case_path:
        for f in sorted(case_path.iterdir()):
            if f.name in ("raw.json",):
                continue
            rel = f"test_cases/{dir_name}/{f.name}"
            local_files.append((f.name, rel))
    if local_files:
        details_html += '<div class="desc-block"><h4>Downloaded Files</h4><ul>'
        for fname, rel in local_files:
            details_html += f'<li><a href="{rel}" target="_blank">{escape(fname)}</a></li>'
        details_html += '</ul></div>'

    # Build tab labels with counts
    screenshots_label = f"Screenshots ({len(steps_with_imgs)})" if steps_with_imgs else "Screenshots"

    return f"""
    <div class="case-card" data-status="{escape(tc.status or '')}" data-owner="{owner_esc}" data-feature="{feature_esc}" id="case-{idx}">
      <div class="case-header" onclick="toggleCase({idx})">
        <span class="case-idx">{idx}</span>
        <span class="badge {status_cls}">{status_esc}</span>
        <span class="case-feature">{feature_esc}</span>
        <span class="case-meta">#{method_esc} &middot; {owner_esc}</span>
        <span class="chevron" id="chev-{idx}">&#9654;</span>
      </div>
      <div class="case-body" id="body-{idx}" style="display:none" data-collapsed="true">
        <div class="tab-bar">
          <button class="tab active" onclick="switchTab({idx},'overview',this)">Overview</button>
          <button class="tab" onclick="switchTab({idx},'screenshots',this)">{screenshots_label}</button>
          <button class="tab" onclick="switchTab({idx},'details',this)">Details</button>
          <button class="tab tab-popup" onclick="openStepsPopup({idx})">Steps to Reproduce &#8599;</button>
        </div>
        <div class="tab-panel" id="panel-overview-{idx}">{overview_html}</div>
        <div class="tab-panel" id="panel-screenshots-{idx}" style="visibility:hidden;height:0;overflow:hidden">{screenshots_html}</div>
        <div class="tab-panel" id="panel-details-{idx}" style="visibility:hidden;height:0;overflow:hidden">{details_html}</div>
        <div id="steps-data-{idx}" style="display:none">{steps_log_html}</div>
      </div>
    </div>"""


def _sanitize_steps_html(raw_html: str) -> str:
    """Transform QAP steps HTML into clean, readable output.

    The raw HTML from getStepsFromRemoteMachine contains:
      - <script> / <style> / <link> tags (strip completely)
      - <b class='show_hide'>Read More</b> + <pre class='content'> or <div class='content'>
        blocks with huge API responses (convert to collapsible <details>)
      - <img src='copy1.png' onclick='copyfun(...)'> buttons (remove)
      - onclick/onload attributes (remove for safety)
      - <font> tags for coloring actions/locators (keep for readability)
      - <div class=AutomationLogging> for internal log lines (keep)
      - <failure> tags marking failure points (keep)
    """
    cleaned = raw_html

    # 1. Strip script, style, link, head, meta, title tags and their content
    for tag in ("script", "style", "link", "head", "meta", "title"):
        cleaned = re.sub(rf'<{tag}[^>]*>.*?</{tag}>', '', cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(rf'<{tag}[^>]*/?\s*>', '', cleaned, flags=re.IGNORECASE)
    for tag in ("html", "body"):
        cleaned = re.sub(rf'</?{tag}[^>]*>', '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'<!DOCTYPE[^>]*>', '', cleaned, flags=re.IGNORECASE)

    # 2. Remove <img> tags (copy icons, etc. that reference QAP-local assets)
    cleaned = re.sub(r'<img[^>]*/?>', '', cleaned, flags=re.IGNORECASE)

    # 3. Convert "Read More" + content blocks into collapsible <details>
    #    Pattern: <b class='show_hide'> Read More </b><pre class='content'...>...</pre>
    #    Also:    <b class='show_hide'> Read More </b><div class='content'>...</div>
    def _collapse_content(m):
        content = m.group(1).strip()
        if len(content) > 500:
            content = content[:500] + "\n... (truncated)"
        return f'<details class="steps-detail"><summary>Read More</summary><pre class="steps-content-pre">{content}</pre></details>'

    cleaned = re.sub(
        r"""<b\s+class=['"]show_hide['"][^>]*>\s*Read\s+More\s*</b>\s*<(?:pre|div)\s+class=['"]content['"][^>]*>(.*?)</(?:pre|div)>""",
        _collapse_content,
        cleaned,
        flags=re.DOTALL | re.IGNORECASE,
    )

    # 4. Remove remaining onclick / onload attributes (quoted and unquoted)
    cleaned = re.sub(r'\s+(?:onclick|onload|onmouseover|onmouseout)\s*=\s*(?:["\'][^"\']*["\']|\S+)', '', cleaned, flags=re.IGNORECASE)

    return cleaned.strip()


def _status_css_class(status: str) -> str:
    s = (status or "").lower()
    if s in ("fail", "failed", "failure", "breakage"):
        return "st-fail"
    if s in ("pass", "passed", "success"):
        return "st-pass"
    if s in ("skip", "skipped", "not_executed"):
        return "st-skip"
    return "st-other"


def _nl2br(text: str) -> str:
    return text.replace("\n", "<br>")


# ── HTML Template ─────────────────────────────────────────────────────────

_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Report: {{REPORT_NAME}}</title>
<script>
(function(){var t=localStorage.getItem('report-theme');if(t==='light'||t==='dark')document.documentElement.setAttribute('data-theme',t);})();
</script>
<style>
:root { --radius: 8px; }

[data-theme="dark"] {
  --bg:        #0d1117;
  --surface:   #161b22;
  --surface2:  #1c2333;
  --border:    #30363d;
  --text:      #e6edf3;
  --text2:     #8b949e;
  --accent:    #58a6ff;
  --accent2:   #388bfd;
  --fail:      #f85149;
  --fail-bg:   #3d1214;
  --pass:      #3fb950;
  --pass-bg:   #122117;
  --skip:      #d29922;
  --skip-bg:   #2d2000;
  --img-bg:    #111;
  --steps-bg:  #fff;
  --steps-text:#222;
}

[data-theme="light"] {
  --bg:        #f0f2f5;
  --surface:   #ffffff;
  --surface2:  #f6f8fa;
  --border:    #d0d7de;
  --text:      #1f2328;
  --text2:     #656d76;
  --accent:    #0969da;
  --accent2:   #0550ae;
  --fail:      #cf222e;
  --fail-bg:   #ffebe9;
  --pass:      #1a7f37;
  --pass-bg:   #dafbe1;
  --skip:      #9a6700;
  --skip-bg:   #fff8c5;
  --img-bg:    #e8e8e8;
  --steps-bg:  #fff;
  --steps-text:#222;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, sans-serif;
  background: var(--bg); color: var(--text); line-height: 1.6;
}
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }

/* Header */
.header {
  background: var(--surface); border-bottom: 1px solid var(--border);
  padding: 1.5rem 2rem; position: sticky; top: 0; z-index: 100;
}
.header h1 { font-size: 1.1rem; font-weight: 600; color: var(--accent); margin-bottom: 0.25rem; word-break: break-all; }
.header-meta { font-size: 0.8rem; color: var(--text2); }
.stats { display: flex; gap: 0.5rem; flex-wrap: wrap; margin-top: 0.75rem; align-items: center; }

/* Toolbar */
.toolbar {
  display: flex; gap: 0.75rem; padding: 1rem 2rem; flex-wrap: wrap;
  background: var(--bg); border-bottom: 1px solid var(--border);
  position: sticky; top: 80px; z-index: 99;
}
.toolbar input, .toolbar select {
  background: var(--surface); border: 1px solid var(--border); color: var(--text);
  padding: 0.5rem 0.75rem; border-radius: var(--radius); font-size: 0.85rem;
}
.toolbar input { flex: 1; min-width: 200px; }
.toolbar select { min-width: 140px; }
.toolbar input:focus, .toolbar select:focus { outline: none; border-color: var(--accent); }
.match-count { font-size: 0.8rem; color: var(--text2); align-self: center; }

/* Badges */
.badge {
  display: inline-block; padding: 0.15rem 0.6rem; border-radius: 20px;
  font-size: 0.75rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.03em;
}
.st-fail { background: var(--fail-bg); color: var(--fail); border: 1px solid var(--fail); }
.st-pass { background: var(--pass-bg); color: var(--pass); border: 1px solid var(--pass); }
.st-skip { background: var(--skip-bg); color: var(--skip); border: 1px solid var(--skip); }
.st-other { background: var(--surface2); color: var(--text2); border: 1px solid var(--border); }
.badge b { margin-left: 0.25rem; }

/* Case cards */
.cases { padding: 1rem 2rem 3rem; }
.case-card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); margin-bottom: 0.5rem; overflow: hidden; }
.case-card.expanded { border-color: var(--accent); }
.case-header {
  display: flex; align-items: center; gap: 0.6rem; padding: 0.7rem 1rem;
  cursor: pointer; user-select: none; transition: background 0.15s;
}
.case-header:hover { background: var(--surface2); }
.case-idx { font-size: 0.75rem; color: var(--text2); min-width: 2rem; text-align: right; }
.case-feature { flex: 1; font-weight: 500; font-size: 0.9rem; word-break: break-word; }
.case-meta { font-size: 0.78rem; color: var(--text2); white-space: nowrap; }
.chevron { font-size: 0.7rem; color: var(--text2); transition: transform 0.2s; }
.chevron.open { transform: rotate(90deg); }

/* Case body */
.case-body { border-top: 1px solid var(--border); }
.tab-bar {
  display: flex; border-bottom: 1px solid var(--border); background: var(--surface2);
  overflow-x: auto;
}
.tab {
  padding: 0.6rem 1.2rem; border: none; background: none; color: var(--text2);
  font-size: 0.82rem; cursor: pointer; white-space: nowrap; border-bottom: 2px solid transparent;
  transition: color 0.15s, border-color 0.15s;
}
.tab:hover { color: var(--text); }
.tab.active { color: var(--accent); border-bottom-color: var(--accent); }
.tab-panel { padding: 1.25rem; }

/* Section divider inside overview */
.section-divider { border-top: 1px solid var(--border); margin: 1rem 0; }

/* Description */
.desc-block { margin-bottom: 1rem; }
.desc-block h4 { font-size: 0.8rem; color: var(--accent); margin-bottom: 0.4rem; text-transform: uppercase; letter-spacing: 0.05em; }
.desc-block p { font-size: 0.9rem; color: var(--text); white-space: pre-wrap; }
.desc-block ul { padding-left: 1.5rem; font-size: 0.85rem; }
.desc-block li { margin-bottom: 0.3rem; }
.empty { color: var(--text2); font-style: italic; font-size: 0.85rem; }

/* Failure */
.fail-msg { background: var(--fail-bg); border: 1px solid var(--fail); padding: 1rem; border-radius: var(--radius); margin-bottom: 0.75rem; font-size: 0.9rem; word-break: break-word; opacity: 0.95; }
.fail-row { padding: 0.4rem 0; font-size: 0.88rem; border-bottom: 1px solid var(--border); }
.fail-row:last-of-type { border-bottom: none; }
.fail-screenshot { margin-top: 1rem; }
.fail-screenshot img { max-width: 100%; border-radius: var(--radius); border: 1px solid var(--border); cursor: pointer; }
.trace { margin-top: 0.75rem; }
.trace summary { cursor: pointer; color: var(--text2); font-size: 0.82rem; padding: 0.5rem 0; }
.trace pre { background: var(--surface2); padding: 1rem; border-radius: var(--radius); overflow-x: auto; font-size: 0.78rem; color: var(--text2); max-height: 300px; overflow-y: auto; margin-top: 0.5rem; white-space: pre-wrap; word-break: break-all; }

/* Video */
.video-wrap { margin-bottom: 0.75rem; }
.video-wrap video { width: 100%; max-height: 380px; border-radius: var(--radius); background: #000; }

/* Steps text list (fallback when no steps log) */
.steps-text-list { padding-left: 2rem; font-size: 0.82rem; }
.steps-text-list li { margin-bottom: 0.25rem; }

/* Screenshots slideshow */
.slideshow { margin-bottom: 0.75rem; }
.slide-controls { display: flex; gap: 0.5rem; align-items: center; margin-bottom: 0.5rem; }
.slide-btn {
  background: var(--surface2); border: 1px solid var(--border); color: var(--text);
  padding: 0.35rem 0.75rem; border-radius: var(--radius); cursor: pointer; font-size: 0.78rem;
}
.slide-btn:hover { background: var(--border); }
.slide-btn.playing { background: var(--accent2); color: #fff; border-color: var(--accent2); }
.slide-counter { font-size: 0.78rem; color: var(--text2); min-width: 4rem; text-align: center; }
.slide-caption {
  background: var(--surface2); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 0.4rem 0.7rem; margin-bottom: 0.5rem; font-size: 0.8rem; color: var(--text2);
}
.cap-step { color: var(--accent); font-weight: 600; }
.slide-stack {
  position: relative; border: 1px solid var(--border); border-radius: var(--radius);
  overflow: hidden; background: var(--img-bg);
}
.slide-stack .slide {
  position: absolute; top: 0; left: 0; width: 100%;
  opacity: 0; transition: opacity 0.25s ease; pointer-events: none;
}
.slide-stack .slide.active {
  position: relative; opacity: 1; pointer-events: auto;
}
.slide-stack .slide img { width: 100%; max-height: 420px; object-fit: contain; display: block; cursor: pointer; }

/* Details table */
.detail-table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
.detail-table td { padding: 0.45rem 0.75rem; border-bottom: 1px solid var(--border); }
.detail-table td:first-child { color: var(--text2); width: 140px; white-space: nowrap; }
.tags-row { margin-top: 0.75rem; }
.tags-row h4 { font-size: 0.8rem; color: var(--accent); margin-bottom: 0.4rem; }
.tag { display: inline-block; background: var(--surface2); border: 1px solid var(--border); padding: 0.15rem 0.5rem; border-radius: 4px; font-size: 0.75rem; margin: 0.15rem 0.2rem; }

/* Lightbox */
.lightbox {
  display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.92);
  z-index: 1000; justify-content: center; align-items: center; cursor: zoom-out;
}
.lightbox.open { display: flex; }
.lightbox img { max-width: 95vw; max-height: 95vh; border-radius: 4px; }

/* Steps popup tab button */
.tab-popup { margin-left: auto; color: var(--accent) !important; font-weight: 500; }
.tab-popup:hover { background: var(--surface2) !important; }

/* Steps modal */
.steps-modal {
  display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.7);
  z-index: 900; justify-content: center; align-items: center; padding: 2rem;
}
.steps-modal.open { display: flex; }
.steps-modal-content {
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
  width: 90vw; max-width: 1100px; height: 85vh; display: flex; flex-direction: column;
  overflow: hidden; box-shadow: 0 8px 32px rgba(0,0,0,0.5);
}
.steps-modal-header {
  display: flex; align-items: center; justify-content: space-between; gap: 0.75rem;
  padding: 0.75rem 1rem; border-bottom: 1px solid var(--border); background: var(--surface2);
  flex-shrink: 0;
}
.steps-modal-header h3 { margin: 0; font-size: 0.9rem; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.steps-modal-actions { display: flex; gap: 0.4rem; align-items: center; flex-shrink: 0; }
.steps-modal-close {
  background: none; border: none; color: var(--text2); font-size: 1.5rem;
  cursor: pointer; padding: 0 0.4rem; line-height: 1;
}
.steps-modal-close:hover { color: var(--fail); }
.steps-modal-body {
  flex: 1; overflow-y: auto; padding: 1rem;
  background: var(--steps-bg); color: var(--steps-text); font-size: 0.8rem; line-height: 1.5;
}
.steps-modal-body .AutomationLogging { color: #888; font-size: 0.78rem; margin: 0.3rem 0; padding: 0.2rem 0.4rem; border-left: 3px solid var(--border); }
.steps-modal-body.grouped .AutomationLogging { display: none; }
.steps-modal-body failure { background: #fdd; padding: 2px 6px; border-radius: 3px; font-weight: bold; color: #c00; }
.steps-modal-body .content { display: none; }
.steps-modal-body img { max-width: 100%; height: auto; }
.steps-modal-body table { max-width: 100%; font-size: 0.75rem; }
.steps-modal-body font[color] { font-weight: 500; }
.steps-modal-body > div { margin: 0.15rem 0; line-height: 1.5; }
.steps-detail { margin: 0.25rem 0 0.5rem 1rem; }
.steps-detail summary {
  cursor: pointer; color: var(--accent); font-size: 0.78rem; font-weight: 600;
  padding: 0.15rem 0;
}
.steps-content-pre {
  background: var(--surface2); border: 1px solid var(--border); border-radius: 4px;
  padding: 0.5rem; margin: 0.25rem 0; font-size: 0.72rem; line-height: 1.4;
  max-height: 200px; overflow: auto; white-space: pre-wrap; word-break: break-all;
}

/* Theme toggle */
.theme-toggle {
  background: var(--surface2); border: 1px solid var(--border); color: var(--text);
  padding: 0.3rem 0.7rem; border-radius: var(--radius); cursor: pointer; font-size: 0.82rem;
  display: flex; align-items: center; gap: 0.35rem; white-space: nowrap;
  transition: background 0.2s, border-color 0.2s;
}
.theme-toggle:hover { border-color: var(--accent); }
.theme-toggle-icon { font-size: 1rem; line-height: 1; }

/* Responsive */
@media (max-width: 700px) {
  .header, .toolbar, .cases { padding-left: 1rem; padding-right: 1rem; }
  .case-meta { display: none; }
}
</style>
</head>
<body>

<div class="header">
  <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:1rem">
    <div style="flex:1;min-width:0">
      <h1>{{REPORT_NAME}}</h1>
      <div class="header-meta">{{BASE_URL}} &middot; Downloaded {{DOWNLOAD_DATE}} &middot; {{TOTAL_CASES}} test cases</div>
    </div>
    <button class="theme-toggle" onclick="toggleTheme()" title="Toggle light/dark mode">
      <span class="theme-toggle-icon" id="themeIcon">&#9790;</span>
      <span id="themeLabel">Light</span>
    </button>
  </div>
  <div class="stats">{{STATUS_BADGES}}</div>
</div>

<div class="toolbar">
  <input type="text" id="search" placeholder="Search by feature name, method ID, or owner..." oninput="filterCases()"/>
  <select id="statusFilter" onchange="filterCases()">
    <option value="">All Statuses</option>
  </select>
  <select id="ownerFilter" onchange="filterCases()">
    <option value="">All Owners</option>
    {{OWNER_OPTIONS}}
  </select>
  <span class="match-count" id="matchCount"></span>
</div>

<div class="cases" id="cases">
{{CASE_CARDS}}
</div>

<div class="lightbox" id="lightbox" onclick="closeLightbox()">
  <img id="lightbox-img" src="" alt="Full size"/>
</div>

<div class="steps-modal" id="stepsModal">
  <div class="steps-modal-content">
    <div class="steps-modal-header">
      <h3 id="stepsModalTitle">Steps to Reproduce</h3>
      <div class="steps-modal-actions">
        <button class="slide-btn" onclick="stepsModalAction('failure')">Go To Failure</button>
        <button class="slide-btn" onclick="stepsModalAction('group')">Group Steps</button>
        <button class="slide-btn" onclick="stepsModalAction('ungroup')">Ungroup Steps</button>
        <button class="steps-modal-close" onclick="closeStepsPopup()">&times;</button>
      </div>
    </div>
    <div class="steps-modal-body" id="stepsModalBody"></div>
  </div>
</div>

<script>
/* ── Theme toggle ── */
function _applyThemeUI() {
  var isDark = document.documentElement.getAttribute('data-theme') !== 'light';
  document.getElementById('themeIcon').innerHTML = isDark ? '&#9790;' : '&#9728;';
  document.getElementById('themeLabel').textContent = isDark ? 'Light' : 'Dark';
}
function toggleTheme() {
  var cur = document.documentElement.getAttribute('data-theme');
  var next = cur === 'light' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', next);
  localStorage.setItem('report-theme', next);
  _applyThemeUI();
}
_applyThemeUI();

/* ── Populate status filter from actual data ── */
(function() {
  const cards = document.querySelectorAll('.case-card');
  const statuses = {};
  cards.forEach(c => { const s = c.dataset.status || 'unknown'; statuses[s] = (statuses[s]||0)+1; });
  const sel = document.getElementById('statusFilter');
  Object.entries(statuses).sort((a,b) => b[1]-a[1]).forEach(([s,c]) => {
    const o = document.createElement('option');
    o.value = s; o.textContent = s + ' (' + c + ')';
    sel.appendChild(o);
  });
})();

/* ── Toggle case expand/collapse ── */
function toggleCase(idx) {
  const body = document.getElementById('body-'+idx);
  const chev = document.getElementById('chev-'+idx);
  const card = document.getElementById('case-'+idx);
  const isHidden = body.dataset.collapsed !== 'false';
  if (isHidden) {
    body.style.display = '';
    body.dataset.collapsed = 'false';
  } else {
    body.style.display = 'none';
    body.dataset.collapsed = 'true';
  }
  chev.classList.toggle('open', isHidden);
  card.classList.toggle('expanded', isHidden);
}

/* ── Tab switching ── */
function switchTab(idx, tab, btn) {
  ['overview','screenshots','details'].forEach(t => {
    const p = document.getElementById('panel-'+t+'-'+idx);
    if (!p) return;
    if (t === tab) {
      p.style.display = '';
      p.style.visibility = '';
      p.style.height = '';
      p.style.overflow = '';
    } else {
      p.style.visibility = 'hidden';
      p.style.height = '0';
      p.style.overflow = 'hidden';
    }
  });
  btn.parentElement.querySelectorAll('.tab:not(.tab-popup)').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
}

/* ── Search & filter ── */
function filterCases() {
  const q = document.getElementById('search').value.toLowerCase();
  const sf = document.getElementById('statusFilter').value;
  const of = document.getElementById('ownerFilter').value;
  let visible = 0;
  document.querySelectorAll('.case-card').forEach(card => {
    const feature = (card.dataset.feature || '').toLowerCase();
    const status = card.dataset.status || '';
    const owner = card.dataset.owner || '';
    const text = card.querySelector('.case-header').textContent.toLowerCase();
    const matchQ = !q || text.includes(q) || feature.includes(q);
    const matchS = !sf || status === sf;
    const matchO = !of || owner === of;
    const show = matchQ && matchS && matchO;
    card.style.display = show ? '' : 'none';
    if (show) visible++;
  });
  const total = document.querySelectorAll('.case-card').length;
  document.getElementById('matchCount').textContent = visible < total ? visible + ' / ' + total : '';
}

/* ── Steps to Reproduce popup ── */
function openStepsPopup(caseIdx) {
  const src = document.getElementById('steps-data-'+caseIdx);
  const body = document.getElementById('stepsModalBody');
  if (!src || !body) return;
  body.innerHTML = src.innerHTML;
  body.className = 'steps-modal-body';
  const card = document.getElementById('case-'+caseIdx);
  const feature = card ? (card.dataset.feature || '') : '';
  document.getElementById('stepsModalTitle').textContent = 'Steps to Reproduce — ' + feature;
  document.getElementById('stepsModal').classList.add('open');
  document.body.style.overflow = 'hidden';
}
function closeStepsPopup() {
  document.getElementById('stepsModal').classList.remove('open');
  document.body.style.overflow = '';
}
function stepsModalAction(action) {
  const body = document.getElementById('stepsModalBody');
  if (!body) return;
  if (action === 'failure') {
    const f = body.querySelector('failure');
    if (f) {
      f.scrollIntoView({behavior:'smooth', block:'center'});
      f.style.outline = '3px solid #f85149';
      setTimeout(() => f.style.outline = '', 3000);
    }
  } else if (action === 'group') {
    body.classList.add('grouped');
  } else if (action === 'ungroup') {
    body.classList.remove('grouped');
  }
}

/* ── Slideshow navigation ── */
const slideState = {};
function slideNav(caseIdx, dir) {
  const wrap = document.querySelector('.slideshow[data-case="'+caseIdx+'"]');
  if (!wrap) return;
  const slides = wrap.querySelectorAll('.slide');
  const total = slides.length;
  if (!slideState[caseIdx]) slideState[caseIdx] = {current: 0, timer: null};
  const st = slideState[caseIdx];
  st.current = (st.current + dir + total) % total;
  slides.forEach((s,i) => s.classList.toggle('active', i === st.current));
  const counter = document.getElementById('counter-'+caseIdx);
  if (counter) counter.textContent = (st.current+1) + ' / ' + total;
  const cur = slides[st.current];
  const cap = document.getElementById('caption-'+caseIdx);
  if (cap && cur) cap.innerHTML = '<span class="cap-step">Step '+cur.dataset.step+'</span> '+(cur.dataset.desc||'');
}

function toggleAutoPlay(caseIdx) {
  if (!slideState[caseIdx]) slideState[caseIdx] = {current: 0, timer: null};
  const st = slideState[caseIdx];
  const btn = document.getElementById('auto-'+caseIdx);
  if (st.timer) {
    clearInterval(st.timer);
    st.timer = null;
    btn.classList.remove('playing');
    btn.textContent = 'Auto Play';
  } else {
    st.timer = setInterval(() => slideNav(caseIdx, 1), 2000);
    btn.classList.add('playing');
    btn.textContent = 'Pause';
  }
}

/* ── Lightbox ── */
function openLightbox(src) {
  document.getElementById('lightbox-img').src = src;
  document.getElementById('lightbox').classList.add('open');
}
function closeLightbox() {
  document.getElementById('lightbox').classList.remove('open');
  document.getElementById('lightbox-img').src = '';
}

/* ── Keyboard shortcuts ── */
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { closeLightbox(); closeStepsPopup(); }
  if (e.key === '/' && !e.ctrlKey && !e.metaKey) {
    e.preventDefault();
    document.getElementById('search').focus();
  }
});
/* Close modal on backdrop click */
document.getElementById('stepsModal').addEventListener('click', function(e) {
  if (e.target === this) closeStepsPopup();
});
</script>
</body>
</html>"""
