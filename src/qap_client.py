"""
QAP API Client — makes HTTP calls to the Zoho QAP automation report system.

All report data is fetched via REST APIs at /Qap/reports/* using cookie-based
authentication (JSESSIONID + aalam_auth_key).
"""

import httpx
from urllib.parse import urlparse, urlencode
from typing import Any, Optional

import logging

logger = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(connect=30.0, read=180.0, write=30.0, pool=10.0)


class QAPResponseError(Exception):
    """Raised when the QAP API returns an unexpected response format."""


class AuthenticationError(QAPResponseError):
    """Raised when the API redirects to a login page (expired cookies)."""


class QAPClient:
    """HTTP client for the Zoho QAP Report APIs."""

    REPORT_API_BASE = "/Qap/reports"

    FULL_REPORT_DEFAULTS = {
        "belongsTo": "final",
        "pageNo": "0",
        "maxRow": "100",
        "owner": "",
        "searchType": "breakage",
        "diffView": "false",
        "caseId": "",
        "caseName": "",
        "methodId": "",
        "methodDetails": "",
        "failures": "",
        "failurerows": "All",
        "reportbugType": "All",
        "machineName": "",
        "userName": "",
        "partName": "",
        "diprediction": "All",
        "tagsearch": "tagscontains",
        "failureSearch": "failurecontains",
        "stabilitysearch": "all",
        "commonfailureSearch": "commonfailurecontains",
        "deptagsearch": "tagscontains",
        "autotagsearch": "tagcontains",
        "changeSets": "",
        "milestone": "",
        "starttimeCondition": "",
        "starttimestamp1": "",
        "starttimestamp2": "",
        "endtimeCondition": "",
        "endtimestamp1": "",
        "endtimestamp2": "",
        "searchedbugurl": "",
        "bugurlsearch": "bugurlcontains",
        "diBreakageRank": "true",
        "impactnewflow": "true",
    }

    ROW_COUNT_DEFAULTS = {
        "belongsTo": "final",
        "pageNo": "0",
        "maxRow": "100",
        "owner": "",
        "searchType": "breakage",
        "diffView": "false",
        "caseId": "",
        "caseName": "",
        "methodId": "",
        "methodDetails": "",
        "failures": "",
        "failurerows": "All",
        "reportbugType": "All",
        "machineName": "",
        "userName": "",
        "partName": "",
        "diprediction": "All",
        "tagsearch": "tagscontains",
        "failureSearch": "failurecontains",
        "commonfailureSearch": "commonfailurecontains",
        "stabilitysearch": "all",
        "deptagsearch": "tagscontains",
        "autotagsearch": "tagcontains",
        "changeSets": "",
        "milestone": "",
        "starttimeCondition": "",
        "starttimestamp1": "",
        "starttimestamp2": "",
        "endtimeCondition": "",
        "endtimestamp1": "",
        "endtimestamp2": "",
        "searchedbugurl": "",
        "bugurlsearch": "bugurlcontains",
        "impactnewflow": "true",
    }

    def __init__(self, base_url: str, cookies: dict[str, str], verify_ssl: bool = False, access_token: str = ""):
        self.base_url = base_url.rstrip("/")
        self.cookies = cookies
        self.verify_ssl = verify_ssl
        self.headers = {
            "Accept": "*/*",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{self.base_url}/Qap/",
        }
        if access_token:
            self.headers["Authorization"] = f"Bearer {access_token}"

    def _get(self, path: str, params: dict) -> Any:
        with httpx.Client(verify=self.verify_ssl, timeout=_TIMEOUT) as client:
            url = f"{self.base_url}{path}"
            logger.info("GET %s", url)
            resp = client.get(url, params=params, cookies=self.cookies, headers=self.headers)
            resp.raise_for_status()

            text = resp.text.strip()
            if not text:
                logger.warning("Empty response from %s", url)
                return {}

            content_type = resp.headers.get("content-type", "")

            # Detect login redirect / HTML error pages
            if "text/html" in content_type or text.startswith("<!") or text.startswith("<html"):
                snippet = text[:200]
                if "login" in text.lower() or "sign" in text.lower():
                    raise AuthenticationError(
                        f"Redirected to login page. Your cookies may have expired. "
                        f"Please save fresh cookies.\nResponse preview: {snippet}"
                    )
                raise QAPResponseError(
                    f"Expected JSON but got HTML from {path}.\nResponse preview: {snippet}"
                )

            try:
                return resp.json()
            except Exception:
                logger.error("Failed to parse JSON from %s: %s", url, text[:300])
                raise QAPResponseError(
                    f"Invalid JSON response from {path}.\nResponse preview: {text[:300]}"
                )

    def _get_raw(self, path: str, params: dict) -> httpx.Response:
        with httpx.Client(verify=self.verify_ssl, timeout=_TIMEOUT) as client:
            url = f"{self.base_url}{path}"
            logger.info("GET (raw) %s", url)
            return client.get(url, params=params, cookies=self.cookies, headers=self.headers)

    def _post_html(self, path: str, data: dict) -> str:
        """POST form data and return the response body as text (for HTML endpoints)."""
        with httpx.Client(verify=self.verify_ssl, timeout=_TIMEOUT) as client:
            url = f"{self.base_url}{path}"
            logger.info("POST %s", url)
            resp = client.post(url, data=data, cookies=self.cookies, headers=self.headers)
            resp.raise_for_status()
            text = resp.text.strip()
            if not text:
                return ""
            if "login" in text[:500].lower() and ("sign" in text[:500].lower() or "JSESSIONID" in text[:500]):
                raise AuthenticationError(
                    "Redirected to login page. Your cookies may have expired."
                )
            return text

    # ── Report APIs ────────────────────────────────────────────────────

    def get_automation_report_details(self, report_name: str) -> Any:
        """Fetch report header/metadata (build info, work item, dates, etc.)."""
        params = {"reportName": report_name}
        return self._get("/Qap/getautomationreportdetails", params)

    def get_video_subtitles(self, report_name: str, case_detail: str) -> dict:
        """
        Fetch step-by-step screenshots + descriptions for a test case.

        Args:
            report_name: The build/report name.
            case_detail: "{methodId}_{belongsTo}" e.g. "254_2"

        Returns:
            Dict mapping screenshot filenames to step descriptions.
        """
        params = {"reportName": report_name, "casedetail": case_detail}
        return self._get("/Qap/playvideosubtitles", params)

    def get_screenshot_url(self, report_name: str, case_detail: str, filename: str) -> str:
        """Build the direct URL for a step screenshot."""
        return f"{self.base_url}/AutomationReports/{report_name}/{case_detail}/{filename}"

    def get_steps_from_remote_machine(
        self, machine_name: str, build_name: str, method_id: str, run_count: str
    ) -> str:
        """
        Fetch the detailed steps-to-reproduce HTML log from the test machine.

        This is the same data shown in the QAP "Debug > Steps to Reproduce" panel.
        Returns raw HTML containing timestamped actions, failures, API calls, etc.
        """
        data = {
            "machineName": machine_name,
            "buildName": build_name,
            "methodId": method_id,
            "runCount": run_count,
        }
        return self._post_html("/Qap/getStepsFromRemoteMachine", data)

    def get_full_report_details(
        self,
        report_name: str,
        page_no: int = 0,
        max_row: int = 100,
        search_type: str = "breakage",
        **overrides,
    ) -> Any:
        """Fetch all test case rows with failure details."""
        params = {**self.FULL_REPORT_DEFAULTS}
        params["reportName"] = report_name
        params["pageNo"] = str(page_no)
        params["maxRow"] = str(max_row)
        params["searchType"] = search_type
        params.update({k: str(v) for k, v in overrides.items()})
        return self._get(f"{self.REPORT_API_BASE}/getFullReportDetails", params)

    def get_report_row_count(
        self,
        report_name: str,
        search_type: str = "breakage",
        **overrides,
    ) -> Any:
        """Get total number of rows matching the search criteria."""
        params = {**self.ROW_COUNT_DEFAULTS}
        params["reportName"] = report_name
        params["searchType"] = search_type
        params.update({k: str(v) for k, v in overrides.items()})
        return self._get(f"{self.REPORT_API_BASE}/getReportRowCount", params)

    def get_verified_rows_count(self, report_name: str) -> Any:
        """Get count of verified/unverified rows."""
        params = {
            "reportname": report_name,
            "diPredictionRan": "false",
            "automationPredBugFiling": "false",
        }
        return self._get(f"{self.REPORT_API_BASE}/getverifiedrowscountinreports", params)

    def get_distinct_status(self, report_name: str) -> Any:
        """Get all distinct status values present in the report."""
        params = {"buildName": report_name}
        return self._get(f"{self.REPORT_API_BASE}/getDistinctStatus", params)

    # ── Pagination helper ──────────────────────────────────────────────

    def get_all_report_details(
        self,
        report_name: str,
        search_type: str = "breakage",
        page_size: int = 100,
        **overrides,
    ) -> list[Any]:
        """Fetch all pages of report details and return the combined result.

        When overrides include case-specific filters (caseId, methodId, etc.),
        only matching rows are returned.
        """
        row_count_resp = self.get_report_row_count(
            report_name, search_type, **overrides,
        )
        total = _extract_count(row_count_resp)

        all_pages = []
        page = 0
        while page * page_size < max(total, 1):
            data = self.get_full_report_details(
                report_name,
                page_no=page,
                max_row=page_size,
                search_type=search_type,
                **overrides,
            )
            all_pages.append(data)
            page += 1
            if total == 0:
                break

        return all_pages

    # ── Video / asset download ─────────────────────────────────────────

    def download_asset(self, path_or_url: str, dest_path: str) -> bool:
        """Download a binary asset (video, image, etc.) to disk."""
        url = path_or_url if path_or_url.startswith("http") else f"{self.base_url}{path_or_url}"
        try:
            with httpx.Client(verify=self.verify_ssl, timeout=_TIMEOUT) as client:
                with client.stream("GET", url, cookies=self.cookies, headers=self.headers) as resp:
                    resp.raise_for_status()
                    with open(dest_path, "wb") as f:
                        for chunk in resp.iter_bytes(chunk_size=8192):
                            f.write(chunk)
            return True
        except Exception as e:
            logger.error("Asset download failed (%s): %s", url, e)
            return False


# ── Helpers ────────────────────────────────────────────────────────────

def _extract_count(resp: Any) -> int:
    """Best-effort extraction of a row count from varied response shapes."""
    if isinstance(resp, int):
        return resp
    if isinstance(resp, dict):
        for key in ("count", "rowCount", "totalCount", "total", "rows"):
            if key in resp:
                try:
                    return int(resp[key])
                except (ValueError, TypeError):
                    pass
    if isinstance(resp, str):
        try:
            return int(resp)
        except ValueError:
            pass
    return 0


# Only the params needed to identify a specific case/run.
# Display-only params (diffView, diprediction, reportbugType, milestone, etc.)
# are intentionally excluded — they can alter the API response format
# and are not needed when caseId/methodId/belongsTo pinpoint the case.
_CASE_FILTER_KEYS = {
    "caseId", "methodId", "belongsTo", "searchType",
    "caseName", "methodDetails",
}


def parse_report_input(url_or_name: str) -> dict:
    """
    Parse user input into a dict with base_url, report_name, and case_filters.

    Returns: {"base_url": str, "report_name": str, "case_filters": dict}

    When a URL targets a specific case (has methodId / caseId in its params),
    the relevant filter params are extracted into case_filters so the API
    calls fetch only that case instead of the entire report.

    Accepts:
      - Full hash URL: https://host:port/Qap/#/reportsnew/REPORT_NAME?params
      - Full hash URL: https://host:port/Qap/#/reports/REPORT_NAME?params
      - Query URL:     https://host:port/Qap/...?reportName=NAME
      - Just a report name (returns empty base_url)
    """
    url_or_name = url_or_name.strip()
    if not url_or_name.startswith("http"):
        return {"base_url": "", "report_name": url_or_name, "case_filters": {}}

    parsed = urlparse(url_or_name)
    base_url = f"{parsed.scheme}://{parsed.netloc}"

    from urllib.parse import parse_qs

    report_name = ""
    case_filters: dict[str, str] = {}

    # Strategy 1: Hash-based SPA routing
    if parsed.fragment:
        frag = parsed.fragment
        if "?" in frag:
            frag_path, frag_query = frag.split("?", 1)
        else:
            frag_path, frag_query = frag, ""

        # Extract report name from fragment path
        frag_parts = [p for p in frag_path.split("/") if p]
        if len(frag_parts) >= 2 and frag_parts[0] in ("reportsnew", "reports", "report"):
            report_name = frag_parts[1]

        # Extract filter params from fragment query string
        frag_qs = parse_qs(frag_query)

        if not report_name:
            for key in ("reportName", "reportname", "buildName", "name"):
                if key in frag_qs:
                    report_name = frag_qs[key][0]
                    break

        for key in _CASE_FILTER_KEYS:
            if key in frag_qs and frag_qs[key][0]:
                case_filters[key] = frag_qs[key][0]

    # Strategy 2: Standard query parameters
    if not report_name:
        qs = parse_qs(parsed.query)
        for key in ("reportName", "reportname", "buildName", "name"):
            if key in qs:
                report_name = qs[key][0]
                break
        if not case_filters:
            for key in _CASE_FILTER_KEYS:
                if key in qs and qs[key][0]:
                    case_filters[key] = qs[key][0]

    # Strategy 3: Path-based
    if not report_name:
        path_parts = [
            p for p in parsed.path.split("/")
            if p and p not in ("Qap", "reports", "reportsnew", "getFullReportDetails")
        ]
        if path_parts:
            candidate = path_parts[-1]
            if len(candidate) > 20:
                report_name = candidate

    return {"base_url": base_url, "report_name": report_name, "case_filters": case_filters}
