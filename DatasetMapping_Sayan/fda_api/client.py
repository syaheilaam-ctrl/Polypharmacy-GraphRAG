# Low-level HTTP client for the openFDA API (https://open.fda.gov).


from __future__ import annotations

import logging
import time
from typing import Any
import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

logger = logging.getLogger(__name__)

BASE_URL = "https://api.fda.gov"


DEFAULT_MIN_INTERVAL_S = 0.25
DEFAULT_TIMEOUT_S = (10, 60)
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)

FATAL_STATUS_CODES = frozenset({401, 403, 429})


class OpenFDAError(RuntimeError):
    # An openFDA request failed in a way that isn't simply "no matching records"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        fatal: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        
        self.fatal = fatal


class OpenFDAClient:
    # Small wrapper around requests.Session for api.fda.gov.

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = BASE_URL,
        timeout: float | tuple[float, float] = DEFAULT_TIMEOUT_S,
        min_interval_s: float = DEFAULT_MIN_INTERVAL_S,
        max_retries: int = 4,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.min_interval_s = min_interval_s
        self.request_count = 0
        self._last_request_at = 0.0

        retry = Retry(
            total=max_retries,
            backoff_factor=1.0,
            status_forcelist=RETRY_STATUS_CODES,
            allowed_methods=frozenset({"GET"}),
            respect_retry_after_header=True,
            raise_on_status=False,
        )
        self.session = requests.Session()
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.headers.update({"Accept": "application/json"})
        if api_key:

            # openFDA accepts the key as the HTTP Basic auth username. Unlike the
            # ?api_key= query parameter, this keeps it out of URLs, logs and error messages.

            self.session.auth = (api_key, "")

    def get(self, endpoint: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        #GET an endpoint such as "drug/label.json" and return the parsed JSON.

        #Returns None when openFDA answers 404, which is how it reports
        # "No matches found!" for a search. Raises OpenFDAError for any other failure.
        
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        self._respect_rate_limit()
        logger.debug("GET %s %s", url, params)
        self.request_count += 1
        try:
            response = self.session.get(url, params=params, timeout=self.timeout)
        except requests.RequestException as exc:
            # Only raised after urllib3 has used up its retries, so the network is likely down.
            raise OpenFDAError(f"Could not reach {url}: {exc}", fatal=True) from exc

        if response.status_code == 404:
            return None
        if not response.ok:
            error_code, message = _parse_error(response)
            raise OpenFDAError(
                f"openFDA returned HTTP {response.status_code} ({error_code}): {message}",
                status_code=response.status_code,
                error_code=error_code,
                fatal=response.status_code in FATAL_STATUS_CODES,
            )
        try:
            return response.json()
        except ValueError as exc:
            raise OpenFDAError(f"openFDA sent a response that isn't JSON: {url}") from exc

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> OpenFDAClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _respect_rate_limit(self) -> None:
        wait_s = self.min_interval_s - (time.monotonic() - self._last_request_at)
        if wait_s > 0:
            time.sleep(wait_s)
        self._last_request_at = time.monotonic()


def _parse_error(response: requests.Response) -> tuple[str, str]:

    # Extract openFDA's {"error": {"code": ..., "message": ...}} from a failed response.

    try:
        payload = response.json()
    except ValueError:
        return "UNKNOWN", response.text[:300]
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        return str(error.get("code", "UNKNOWN")), str(error.get("message", ""))
    return "UNKNOWN", response.text[:300]
