"""Minimal, resilient DHIS2 Web API client (read-only).

Retries with exponential backoff on network errors, HTTP 429 and 5xx: links to regional
DHIS2 servers are often unstable. Authentication uses a Personal Access Token (preferred) or
basic auth.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from ethhealth.logging import get_logger

log = get_logger(__name__)


class Dhis2Error(RuntimeError):
    pass


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return False


class Dhis2Client:
    def __init__(
        self,
        base_url: str,
        *,
        pat: str | None = None,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 120.0,
        max_attempts: int = 5,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        headers = {"Accept": "application/json"}
        auth: httpx.Auth | None = None
        if pat:
            headers["Authorization"] = f"ApiToken {pat}"
        elif username and password:
            auth = httpx.BasicAuth(username, password)
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/api/",
            headers=headers,
            auth=auth,
            timeout=timeout,
            transport=transport,
        )
        self._get = retry(
            retry=retry_if_exception(_retryable),
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential_jitter(initial=1, max=60),
            reraise=True,
        )(self._get_once)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Dhis2Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get_once(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = self._http.get(path, params=params)
        if resp.status_code in (401, 403):
            raise Dhis2Error(f"DHIS2 rejected credentials for {path} ({resp.status_code})")
        resp.raise_for_status()
        return resp.json()

    # -- metadata -----------------------------------------------------------------
    def iter_metadata(
        self,
        resource: str,
        *,
        fields: str = ":owner",
        filters: list[str] | None = None,
        page_size: int = 500,
    ) -> Iterator[dict[str, Any]]:
        """Yield every object of a metadata resource (e.g. ``organisationUnits``), page by page."""
        page = 1
        while True:
            params: dict[str, Any] = {
                "fields": fields,
                "paging": "true",
                "page": page,
                "pageSize": page_size,
                "order": "id:asc",
            }
            if filters:
                params["filter"] = filters
            body = self._get(resource, params)
            yield from body.get(resource, [])
            pager = body.get("pager") or {}
            if page >= int(pager.get("pageCount", 1)):
                return
            page += 1

    def org_units_at_level(self, level: int, root: str) -> list[dict[str, Any]]:
        return list(
            self.iter_metadata(
                "organisationUnits",
                fields="id,name,level",
                filters=[f"level:eq:{level}", f"path:like:{root}"],
            )
        )

    # -- data values -----------------------------------------------------------------
    def data_values(
        self,
        data_set: str,
        org_unit: str,
        *,
        last_updated: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """Aggregate data values for a data set under an org unit (children included).

        Use ``last_updated`` for incremental loads, or ``start_date``/``end_date`` for backfills.
        """
        params: dict[str, Any] = {"dataSet": data_set, "orgUnit": org_unit, "children": "true"}
        if last_updated:
            params["lastUpdated"] = last_updated
        if start_date and end_date:
            params["startDate"], params["endDate"] = start_date, end_date
        if not (last_updated or (start_date and end_date)):
            raise ValueError("give last_updated or start_date+end_date")
        return self._get("dataValueSets", params).get("dataValues", [])
