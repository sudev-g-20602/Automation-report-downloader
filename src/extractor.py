"""
Report extractor — fetches report data via QAP APIs and structures it.

The QAP getFullReportDetails response has deeply nested JSON:
  - testCaseName: JSON-encoded array with case description, links, files
  - failures: JSON-encoded array with failure details, screenshots, DOM links
  - failureMsg inside failures: another JSON string with Failure, Where in UI, etc.
  - logurls: JSON-encoded dict with MI tool, JS error, local/access log URLs
  - otherInfo: JSON-encoded dict with ZGID, ZUID, session counts
"""

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from .qap_client import QAPClient

logger = logging.getLogger(__name__)


@dataclass
class TestCaseData:
    """All extracted data for a single test case."""

    index: int = 0

    # Identity
    test_case_id: str = ""
    method_id: str = ""
    feature_name: str = ""

    # Description (parsed from testCaseName JSON)
    case_description: str = ""
    additional_info: str = ""
    configuration: str = ""

    # Failure (parsed from failures -> failureMsg JSON)
    failure_message: str = ""
    failure_where: str = ""
    failure_verification: str = ""
    failure_reason: str = ""
    failure_due_to: str = ""
    failure_trace: str = ""
    failure_time: str = ""
    failure_full: str = ""

    # Status / metadata
    status: str = ""
    final_status: str = ""
    result: str = ""
    owner: str = ""
    machine_name: str = ""
    part_name: str = ""
    start_time: str = ""
    end_time: str = ""
    steps_count: int = 0
    server_url: str = ""
    username: str = ""
    build_name: str = ""
    belongs_to: str = ""
    case_details: str = ""

    # Tags
    tags: list[str] = field(default_factory=list)
    auto_tags: list[str] = field(default_factory=list)
    dependency_tags: list[str] = field(default_factory=list)

    # URLs and links
    video_player_url: str = ""
    screenshot_filename: str = ""
    screenshot_url: str = ""
    reconstructed_dom_url: str = ""
    case_links: dict = field(default_factory=dict)
    file_links: dict = field(default_factory=dict)
    log_urls: dict = field(default_factory=dict)
    other_info: dict = field(default_factory=dict)
    assets_base_url: str = ""

    # Bug tracking
    bug_url: str = ""
    bug_type: str = ""
    bug_state: str = ""
    bug_age: str = ""

    # Steps to reproduce (from playvideosubtitles API)
    steps: list[dict] = field(default_factory=list)

    # Detailed steps HTML (from getStepsFromRemoteMachine API)
    steps_html: str = ""

    # Raw
    raw_data: dict = field(default_factory=dict)


@dataclass
class ReportData:
    """Complete report extraction result."""

    report_name: str = ""
    base_url: str = ""
    total_rows: int = 0
    report_metadata: Any = None
    verified_count: Any = None
    distinct_statuses: Any = None
    test_cases: list[TestCaseData] = field(default_factory=list)
    raw_responses: dict = field(default_factory=dict)


class ReportExtractor:
    """Extracts report data using QAP REST APIs."""

    def __init__(self, config: dict):
        self.config = config

    def extract(
        self,
        client: QAPClient,
        report_name: str,
        on_progress: Optional[callable] = None,
        case_filters: Optional[dict] = None,
    ) -> ReportData:
        result = ReportData(report_name=report_name, base_url=client.base_url)
        filters = case_filters or {}
        is_single_case = bool(filters.get("methodId") or filters.get("caseId"))

        # For single-case URLs, default searchType to empty so we don't
        # accidentally filter out the case by status.
        api_filters = dict(filters)
        if is_single_case and "searchType" not in api_filters:
            api_filters["searchType"] = ""

        def _progress(step: str, msg: str, pct: float):
            if on_progress:
                on_progress(step, msg, pct)

        # Step 0: Report metadata
        _progress("extract", "Fetching report metadata...", 20)
        try:
            metadata_resp = client.get_automation_report_details(report_name)
            result.raw_responses["report_metadata"] = metadata_resp
            result.report_metadata = metadata_resp
        except Exception as e:
            logger.warning("Report metadata fetch failed: %s", e)
            _progress("extract", f"Warning: metadata fetch failed ({e})", 22)

        search_type = api_filters.pop("searchType", "breakage")

        # Step 1: Row count
        _progress("extract", "Fetching report row count...", 25)
        try:
            row_count_resp = client.get_report_row_count(
                report_name, search_type=search_type, **api_filters,
            )
            result.raw_responses["row_count"] = row_count_resp
            result.total_rows = _safe_int(row_count_resp)
        except Exception as e:
            logger.warning("Row count fetch failed: %s", e)

        # Step 2: Verified rows count
        _progress("extract", "Fetching verified rows count...", 30)
        try:
            verified_resp = client.get_verified_rows_count(report_name)
            result.raw_responses["verified_count"] = verified_resp
            result.verified_count = verified_resp
        except Exception as e:
            logger.warning("Verified count fetch failed: %s", e)

        # Step 3: Distinct statuses
        _progress("extract", "Fetching status values...", 33)
        try:
            status_resp = client.get_distinct_status(report_name)
            result.raw_responses["distinct_status"] = status_resp
            result.distinct_statuses = status_resp
        except Exception as e:
            logger.warning("Distinct status fetch failed: %s", e)

        # Step 4: Full report details (paginated, with case filters)
        label = "Fetching single case details..." if is_single_case else "Fetching full report details..."
        _progress("extract", label, 35)
        try:
            all_pages = client.get_all_report_details(
                report_name, search_type=search_type, **api_filters,
            )
            result.raw_responses["full_report"] = all_pages
            result.test_cases = self._parse_test_cases(all_pages, client.base_url, _progress)
        except Exception as e:
            logger.error("Failed to fetch report details: %s", e)
            _progress("extract", f"Error fetching report details: {e}", 40)
            raise

        # Step 5: Fetch subtitles (steps to reproduce) for each case
        _progress("extract", "Fetching steps to reproduce...", 65)
        for i, tc in enumerate(result.test_cases):
            if tc.build_name and tc.method_id and tc.belongs_to:
                case_detail = f"{tc.method_id}_{_strip_belongs_to(tc.belongs_to)}"
                try:
                    subs = client.get_video_subtitles(report_name, case_detail)
                    tc.steps = _parse_subtitles(subs, report_name)
                    _progress(
                        "extract",
                        f"Steps for case {i + 1}/{len(result.test_cases)} "
                        f"({len(tc.steps)} steps)",
                        65 + (10 * (i + 1) / max(len(result.test_cases), 1)),
                    )
                except Exception as e:
                    logger.warning("Subtitle fetch failed for %s: %s", case_detail, e)

        # Step 6: Fetch detailed steps HTML from remote machines
        _progress("extract", "Fetching detailed steps logs...", 76)
        for i, tc in enumerate(result.test_cases):
            if tc.machine_name and tc.build_name and tc.method_id and tc.belongs_to:
                try:
                    html = client.get_steps_from_remote_machine(
                        tc.machine_name, tc.build_name, tc.method_id, tc.belongs_to,
                    )
                    if html:
                        tc.steps_html = html
                    _progress(
                        "extract",
                        f"Steps log for case {i + 1}/{len(result.test_cases)}",
                        76 + (4 * (i + 1) / max(len(result.test_cases), 1)),
                    )
                except Exception as e:
                    logger.warning("Steps HTML fetch failed for %s: %s", tc.method_id, e)

        _progress("extract", f"Extracted {len(result.test_cases)} test case(s)", 80)
        return result

    def _parse_test_cases(self, api_pages: list[Any], base_url: str, _progress) -> list[TestCaseData]:
        all_cases = []
        case_index = 0

        for page_data in api_pages:
            rows = _extract_rows(page_data)
            total = len(rows)
            for row in rows:
                case_index += 1
                tc = self._parse_single_case(row, case_index, base_url)
                all_cases.append(tc)

                if case_index % 3 == 0 or case_index == total:
                    _progress(
                        "extract",
                        f"Parsing case {case_index}/{total}...",
                        35 + min(40, 40 * case_index / max(total, 1)),
                    )

        return all_cases

    def _parse_single_case(self, row: dict, index: int, base_url: str = "") -> TestCaseData:
        tc = TestCaseData(index=index, raw_data=row)

        # ── Direct fields ──────────────────────────────────────────
        tc.test_case_id = row.get("testCaseId", "")
        tc.method_id = str(row.get("methodId", ""))
        tc.feature_name = row.get("featureName", "")
        tc.status = row.get("status", "")
        tc.final_status = row.get("finalStatus", "")
        tc.result = row.get("result", "")
        tc.owner = row.get("owner", "")
        tc.machine_name = row.get("machineName", "")
        tc.part_name = row.get("partName", "")
        tc.start_time = row.get("startTime", "")
        tc.end_time = row.get("endTime", "")
        tc.failure_time = row.get("failure_time", "")
        tc.steps_count = row.get("stepsCount", 0)
        tc.server_url = row.get("server_URL", "")
        tc.username = row.get("userName", "")
        tc.build_name = row.get("buildName", "")
        tc.belongs_to = row.get("belongsTo", "")
        tc.case_details = row.get("caseDetails", "")
        tc.bug_url = row.get("bugurl", "") or row.get("bugurl_new", "")
        tc.bug_type = row.get("bugType", "") or row.get("bugtype_new", "")
        tc.bug_state = row.get("bugstate", "")
        tc.bug_age = row.get("bugAge", "")

        # Tags
        tc.tags = _split_tags(row.get("tags", ""))
        tc.auto_tags = _split_tags(row.get("autotagging_tags", ""))
        tc.dependency_tags = _split_tags(row.get("dependency_tags", ""))

        # ── Parse testCaseName (JSON array string) ─────────────────
        self._parse_test_case_name(tc, row.get("testCaseName", ""))

        # ── Parse failures (JSON array string) ─────────────────────
        self._parse_failures(tc, row.get("failures", ""))

        # ── Parse logurls (JSON string) ────────────────────────────
        tc.log_urls = _safe_json_parse(row.get("logurls", ""), {})

        # ── Parse otherInfo (JSON string) ──────────────────────────
        tc.other_info = _safe_json_parse(row.get("otherInfo", ""), {})

        # ── Construct URLs ──────────────────────────────────────────
        if base_url and tc.build_name and tc.method_id and tc.belongs_to:
            case_detail = f"{tc.method_id}_{_strip_belongs_to(tc.belongs_to)}"

            # Video/image player URL
            tc.video_player_url = (
                f"{base_url}/Qap/#/imageplayer"
                f"?buildname={tc.build_name}&casedetail={case_detail}"
            )

            # Direct assets base path (for screenshots, files)
            tc.assets_base_url = (
                f"{base_url}/AutomationReports/{tc.build_name}/{case_detail}"
            )

            # Screenshot direct URL
            if tc.screenshot_filename:
                tc.screenshot_url = f"{tc.assets_base_url}/{tc.screenshot_filename}"

        # Build combined failure text
        tc.failure_full = _build_failure_text(tc)

        return tc

    def _parse_test_case_name(self, tc: TestCaseData, raw: str) -> None:
        """
        Parse the testCaseName field.

        Format: JSON array of objects:
        [
          {"Case Description": ["text..."]},
          {"Additional Specific Info": ["text..."]},
          {"Configuration": ""},
          {"List of file(s) used": {"filename": "url", ...}},
          {"Links": {"API_DETAILS": "url", "CREATE_RECORD": "url", ...}}
        ]
        """
        items = _safe_json_parse(raw, [])
        if not isinstance(items, list):
            tc.case_description = str(raw) if raw else ""
            return

        for item in items:
            if not isinstance(item, dict):
                continue

            if "Case Description" in item:
                val = item["Case Description"]
                if isinstance(val, list):
                    tc.case_description = "\n".join(str(v) for v in val)
                else:
                    tc.case_description = str(val)
                # Clean up HTML tags
                tc.case_description = tc.case_description.replace("<br>", "\n").replace("<br/>", "\n")

            elif "Additional Specific Info" in item:
                val = item["Additional Specific Info"]
                if isinstance(val, list):
                    tc.additional_info = "\n".join(str(v) for v in val if v)
                else:
                    tc.additional_info = str(val) if val else ""

            elif "Configuration" in item:
                tc.configuration = str(item["Configuration"]) if item["Configuration"] else ""

            elif "List of file(s) used" in item:
                val = item["List of file(s) used"]
                if isinstance(val, dict):
                    tc.file_links = val

            elif "Links" in item:
                val = item["Links"]
                if isinstance(val, dict):
                    tc.case_links = val

    def _parse_failures(self, tc: TestCaseData, raw: str) -> None:
        """
        Parse the failures field.

        Format: JSON array of failure objects:
        [{
          "trace": "[Class_line, ...]",
          "failureTime": "Sat Feb 28 14:35:35 IST 2026",
          "screenshot": "FAILPart2463_1772269533630.png",
          "failureMsg": "{\"Failure\":\"...\", \"Where in UI: \":\"...\", ...}"
        }]
        """
        failures = _safe_json_parse(raw, [])
        if not isinstance(failures, list) or not failures:
            return

        # Use the first failure (primary)
        f = failures[0] if isinstance(failures[0], dict) else {}

        tc.failure_trace = f.get("trace", "")
        tc.failure_time = f.get("failureTime", "") or tc.failure_time
        tc.screenshot_filename = f.get("screenshot", "")

        # Parse the nested failureMsg JSON string
        failure_msg_raw = f.get("failureMsg", "")
        msg = _safe_json_parse(failure_msg_raw, {})

        if isinstance(msg, dict):
            tc.failure_message = msg.get("Failure", "")
            tc.failure_where = msg.get("Where in UI: ", "") or msg.get("Where in UI", "")
            tc.failure_verification = (
                msg.get("Verification Based On: ", "")
                or msg.get("Verification Based On", "")
            )
            tc.failure_reason = (
                msg.get("Expected functionality failed. Reason :", "")
                or msg.get("Expected functionality failed. Reason", "")
            )
            tc.failure_due_to = msg.get("Due to  ", "") or msg.get("Due to", "")

            # Reconstructed DOM URL from Links inside failureMsg
            links = msg.get("Links", {})
            if isinstance(links, dict):
                tc.reconstructed_dom_url = links.get("ReConstructed DOM", "")
        elif isinstance(msg, str) and msg:
            tc.failure_message = msg


# ── Private helpers ────────────────────────────────────────────────────

def _strip_belongs_to(val: str) -> str:
    """Strip B/b prefix from belongsTo values for URL construction.
    The QAP API returns belongsTo as 'B2' or '2'; image/subtitle endpoints need '2'."""
    return val.replace("B", "").replace("b", "")


def _extract_rows(data: Any) -> list:
    """Pull test-case rows out of the API response (handles [[...]] nesting)."""
    if isinstance(data, list):
        # Response is [[row1, row2, ...]] — unwrap the outer list
        if data and isinstance(data[0], list):
            return data[0]
        # Response is [row1, row2, ...]
        if data and isinstance(data[0], dict):
            return data
    if isinstance(data, dict):
        for key in ("rows", "data", "cases", "testCases", "results", "content"):
            if key in data and isinstance(data[key], list):
                return data[key]
    return []


def _safe_json_parse(raw: Any, default: Any = None):
    """Parse a JSON string, returning default on failure."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except (json.JSONDecodeError, TypeError):
        return default


def _split_tags(val: str) -> list[str]:
    if not val or not isinstance(val, str):
        return []
    return [t.strip() for t in val.split(",") if t.strip()]


def _safe_int(val: Any) -> int:
    if isinstance(val, int):
        return val
    if isinstance(val, dict):
        for k in ("count", "rowCount", "totalCount", "total"):
            if k in val:
                try:
                    return int(val[k])
                except (ValueError, TypeError):
                    pass
    try:
        return int(val)
    except (ValueError, TypeError):
        return 0


def _parse_subtitles(subs: Any, report_name: str) -> list[dict]:
    """
    Parse the playvideosubtitles response into an ordered list of steps.

    Input: {"Part3527_1772268920826.png": "Login\"==>From ==>user###buildName", ...}
    Output: [{"filename": "...", "step": "Login", "full": "..."}, ...]

    Steps are ordered by the timestamp embedded in the filename.
    """
    if not isinstance(subs, dict):
        return []

    steps = []
    for filename, raw_desc in subs.items():
        if not filename or not isinstance(filename, str):
            continue

        # Extract timestamp from filename for sorting (e.g. Part3527_1772268920826.png)
        ts = 0
        parts = filename.replace(".png", "").replace(".jpg", "").split("_")
        for p in reversed(parts):
            try:
                ts = int(p)
                break
            except ValueError:
                continue

        # Clean up the description
        desc = ""
        if raw_desc and raw_desc != "null":
            desc = str(raw_desc)
            # Remove the ###buildName suffix
            if "###" in desc:
                desc = desc.split("###")[0]
            # Extract the action (before ==>From ==>)
            action = desc
            if "==>From ==>" in desc:
                action = desc.split("==>From ==>")[0]
            # Clean leading/trailing whitespace and quotes
            action = action.strip().strip('"').strip("\\").strip()
            if action.startswith("\n"):
                action = action[1:]
            desc = action

        steps.append({
            "filename": filename,
            "description": desc,
            "timestamp": ts,
        })

    steps.sort(key=lambda s: s["timestamp"])

    # Add step numbers
    step_num = 0
    for s in steps:
        if s["description"]:
            step_num += 1
            s["step_number"] = step_num
        else:
            s["step_number"] = 0

    return steps


def _build_failure_text(tc: TestCaseData) -> str:
    parts = []
    if tc.failure_message:
        parts.append(f"Failure: {tc.failure_message}")
    if tc.failure_where:
        parts.append(f"Where in UI: {tc.failure_where}")
    if tc.failure_verification:
        parts.append(f"Verification Based On: {tc.failure_verification}")
    if tc.failure_reason:
        parts.append(f"Expected functionality failed. Reason: {tc.failure_reason}")
    if tc.failure_due_to:
        parts.append(f"Due to: {tc.failure_due_to}")
    if tc.failure_trace:
        parts.append(f"Trace: {tc.failure_trace}")
    if tc.failure_time:
        parts.append(f"Failure Time: {tc.failure_time}")
    return "\n".join(parts)
