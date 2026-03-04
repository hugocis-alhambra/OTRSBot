"""
Stellar Cyber REST API v1 client for OTRS BOT.
Uses Scoped API Key (Bearer token) authentication.
Only v1 REST endpoints.
"""

import time
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

log = logging.getLogger(__name__)


class StellarCyberAPI:
    """Client for the Stellar Cyber REST API v1."""

    TOKEN_MARGIN = 60  # refresh 60s before expiry

    def __init__(self, base_url: str, username: str, api_key: str):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.api_key = api_key
        self._token: str | None = None
        self._token_expiry: float = 0
        self._session = requests.Session()

    # ── Authentication ───────────────────────────────────────────

    def _authenticate(self):
        url = f"{self.base_url}/connect/api/v1/access_token"
        resp = self._session.post(
            url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        self._token = data.get("access_token") or data.get("token")
        expires_in = data.get("expires_in", 600)
        self._token_expiry = time.time() + expires_in - self.TOKEN_MARGIN
        log.info("Stellar Cyber token obtained (expires in %ss)", expires_in)

    def _ensure_token(self):
        if self._token is None or time.time() >= self._token_expiry:
            self._authenticate()

    def _headers(self) -> dict:
        self._ensure_token()
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    # ── HTTP helpers ─────────────────────────────────────────────

    def _get(self, path: str, params: dict | None = None):
        url = f"{self.base_url}/connect/api{path}"
        resp = self._session.get(url, headers=self._headers(), params=params, timeout=60)
        resp.raise_for_status()
        return resp.json()

    def _put(self, path: str, payload: dict):
        url = f"{self.base_url}/connect/api{path}"
        resp = self._session.put(url, headers=self._headers(), json=payload, timeout=60)
        resp.raise_for_status()
        return resp.json()

    def _post(self, path: str, payload: dict):
        url = f"{self.base_url}/connect/api{path}"
        resp = self._session.post(url, headers=self._headers(), json=payload, timeout=60)
        resp.raise_for_status()
        return resp.json()

    # ── Cases ────────────────────────────────────────────────────

    def get_case(self, case_id: str) -> dict:
        """GET /v1/cases/{case_id} — returns case data dict."""
        data = self._get(f"/v1/cases/{case_id}")
        return data.get("data", data)

    def get_case_alerts(self, case_id: str, limit: int = 200, skip: int = 0) -> list:
        """GET /v1/cases/{case_id}/alerts — returns list of alert docs."""
        params = {"skip": skip, "limit": limit}
        data = self._get(f"/v1/cases/{case_id}/alerts", params=params)
        # Try multiple response shapes
        docs = data.get("data", {})
        if isinstance(docs, dict):
            docs = docs.get("docs", docs.get("alerts", []))
        if isinstance(docs, list):
            log.info("get_case_alerts(%s): got %d alerts", case_id, len(docs))
            return docs
        log.warning("get_case_alerts(%s): unexpected response shape: %s", case_id, type(data))
        return []

    def update_case(self, case_id: str, updates: dict) -> dict:
        """PUT /v1/cases/{case_id}.

        Supported fields:
          status: "New" | "In Progress" | "Resolved" | "Cancelled" | "Escalated"
          resolution: "" | "False Positive" | "Benign" | "True Positive"
          assignee: "<user_id>" | ""
        """
        data = self._put(f"/v1/cases/{case_id}", updates)
        return data.get("data", data)

    def add_comment(self, case_id: str, comment: str) -> dict:
        """POST /v1/cases/{case_id}/comments — add a comment to the case."""
        payload = {"comment": comment}
        try:
            data = self._post(f"/v1/cases/{case_id}/comments", payload)
            return data.get("data", data)
        except Exception as e:
            log.warning("add_comment failed (endpoint may not exist): %s", e)
            return {}

    # ── Alerts (update_ser) ──────────────────────────────────────

    def update_alert_status(self, index: str, alert_id: str, status: str,
                            comments: str | None = None) -> dict:
        """POST /connect/api/update_ser — update status/comments for an alert.

        Statuses: "New" | "In Progress" | "Ignored" | "Closed"
        """
        payload: dict = {"index": index, "_id": alert_id, "status": status}
        if comments:
            payload["comments"] = comments
        url = f"{self.base_url}/connect/api/update_ser"
        resp = self._session.post(url, headers=self._headers(), json=payload, timeout=60)
        resp.raise_for_status()
        return resp.json()

    def assign_case_alerts(self, case_id: str, status: str = "In Progress",
                            max_workers: int = 8):
        """Set status on all alerts belonging to a case via update_ser (parallel)."""
        alerts = self.get_case_alerts(case_id)
        log.info("assign_case_alerts(%s): %d alerts, status=%s",
                 case_id, len(alerts), status)
        tasks = []
        for alert in alerts:
            alert_id = alert.get("_id") or alert.get("id", "")
            index = alert.get("_index", "")
            if not alert_id or not index:
                log.warning("Alert missing _id or _index, keys: %s", list(alert.keys()))
                continue
            tasks.append((index, alert_id))

        if not tasks:
            return

        workers = min(max_workers, len(tasks))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(self.update_alert_status, idx, aid, status): aid
                for idx, aid in tasks
            }
            for future in as_completed(futures):
                aid = futures[future]
                try:
                    future.result()
                    log.info("Updated alert %s status -> %s", aid[:40], status)
                except Exception as e:
                    log.warning("Failed to update alert %s: %s", aid[:40], e)
