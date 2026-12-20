"""Metadata provider adapters: deterministic fixture and optional PubMed client."""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Protocol

from .fixtures import FIXTURE_CITATIONS, PUBMED_BASE
from .models import Citation, SearchResult

EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
USER_AGENT = "Standalone-Literature-Agent/0.1 (standard-library CLI)"


class LiteratureProviderError(Exception):
    """An expected, user-displayable provider or response error."""


# Kept as a compatibility name for the original command and tests.
PubMedError = LiteratureProviderError


class LiteratureProvider(Protocol):
    def search(self, query: str, limit: int = 10) -> SearchResult: ...


class FixtureProvider:
    """Return a fixed bundled record without any I/O or runtime timestamps."""

    def search(self, query: str = "", limit: int = 10) -> SearchResult:
        if not 1 <= limit <= 100:
            raise LiteratureProviderError("Result limit must be between 1 and 100.")
        return SearchResult(
            citations=FIXTURE_CITATIONS[:limit],
            query="Bundled offline sample (not a live search)",
            retrieved_at="Bundled sample; no retrieval performed",
            mode="offline sample",
            source_urls=tuple(
                citation.source_url for citation in FIXTURE_CITATIONS[:limit]
            ),
        )


class RateLimiter:
    """Ensure requests from one client are spaced to at most 3 per second."""

    def __init__(
        self,
        minimum_interval: float = 1 / 3,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.minimum_interval = minimum_interval
        self.clock = clock
        self.sleep = sleep
        self._last_request: float | None = None

    def wait(self) -> None:
        now = self.clock()
        if self._last_request is not None:
            delay = self.minimum_interval - (now - self._last_request)
            if delay > 0:
                self.sleep(delay)
        self._last_request = self.clock()


class PubMedClient:
    def __init__(
        self,
        timeout: float = 10.0,
        max_retries: int = 2,
        minimum_interval: float = 1 / 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        if max_retries < 0:
            raise ValueError("max_retries cannot be negative")
        self.timeout = timeout
        self.max_retries = max_retries
        self.sleep = sleep
        self.rate_limiter = RateLimiter(
            minimum_interval=minimum_interval, sleep=sleep
        )

    def _get_json(self, url: str) -> dict[str, object]:
        for attempt in range(self.max_retries + 1):
            self.rate_limiter.wait()
            request = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict):
                    raise PubMedError("NCBI returned an unexpected JSON response.")
                return payload
            except urllib.error.HTTPError as error:
                if error.code == 429 or 500 <= error.code < 600:
                    if attempt < self.max_retries:
                        self.sleep(self._retry_delay(error, attempt))
                        continue
                    if error.code == 429:
                        raise PubMedError(
                            "NCBI rate limit persisted after retries; try again later."
                        ) from error
                raise PubMedError(
                    f"NCBI request failed with HTTP {error.code}."
                ) from error
            except (TimeoutError, socket.timeout) as error:
                if attempt < self.max_retries:
                    self.sleep(min(2**attempt, 10))
                    continue
                raise PubMedError(
                    f"NCBI request timed out after {self.timeout:g} seconds."
                ) from error
            except urllib.error.URLError as error:
                reason = error.reason
                if isinstance(reason, (TimeoutError, socket.timeout)):
                    if attempt < self.max_retries:
                        self.sleep(min(2**attempt, 10))
                        continue
                    raise PubMedError(
                        f"NCBI request timed out after {self.timeout:g} seconds."
                    ) from error
                raise PubMedError(f"Could not reach NCBI: {reason}.") from error
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise PubMedError("NCBI returned invalid JSON.") from error
            except OSError as error:
                if attempt < self.max_retries:
                    self.sleep(min(2**attempt, 10))
                    continue
                raise PubMedError(f"NCBI request failed: {error}.") from error
        raise PubMedError("NCBI request failed after retries.")

    @staticmethod
    def _retry_delay(error: urllib.error.HTTPError, attempt: int) -> float:
        retry_after = error.headers.get("Retry-After") if error.headers else None
        if retry_after:
            try:
                return min(max(float(retry_after), 0.0), 10.0)
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(retry_after)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    return min(
                        max((retry_at - datetime.now(timezone.utc)).total_seconds(), 0),
                        10.0,
                    )
                except (TypeError, ValueError, OverflowError):
                    pass
        return min(2**attempt, 10)

    def search(self, query: str, limit: int = 10) -> SearchResult:
        if not query.strip():
            raise PubMedError("Search query cannot be blank.")
        if not 1 <= limit <= 100:
            raise PubMedError("Result limit must be between 1 and 100.")

        search_params = urllib.parse.urlencode(
            {
                "db": "pubmed",
                "term": query,
                "retmax": limit,
                "retmode": "json",
                "tool": "StandaloneLiteratureAgent",
            }
        )
        search_url = f"{EUTILS_BASE}/esearch.fcgi?{search_params}"
        search_payload = self._get_json(search_url)
        try:
            search_result = search_payload["esearchresult"]
            if not isinstance(search_result, dict):
                raise TypeError
            id_list = search_result["idlist"]
        except (KeyError, TypeError) as error:
            raise PubMedError("NCBI search response is missing its ID list.") from error
        if not isinstance(id_list, list) or not all(
            isinstance(pmid, str) and pmid for pmid in id_list
        ):
            raise PubMedError("NCBI search response contains an invalid ID list.")
        if not id_list:
            return SearchResult(
                citations=(),
                query=query,
                retrieved_at=_utc_now(),
                mode="NCBI E-utilities",
                source_urls=(search_url,),
            )

        summary_params = urllib.parse.urlencode(
            {
                "db": "pubmed",
                "id": ",".join(id_list),
                "retmode": "json",
                "tool": "StandaloneLiteratureAgent",
            }
        )
        summary_url = f"{EUTILS_BASE}/esummary.fcgi?{summary_params}"
        summary_payload = self._get_json(summary_url)
        citations = _parse_summaries(summary_payload, id_list)
        return SearchResult(
            citations=tuple(citations),
            query=query,
            retrieved_at=_utc_now(),
            mode="NCBI E-utilities",
            source_urls=(search_url, summary_url),
        )


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_summaries(
    payload: dict[str, object], id_list: list[str]
) -> list[Citation]:
    try:
        result = payload["result"]
        if not isinstance(result, dict):
            raise TypeError
    except (KeyError, TypeError) as error:
        raise PubMedError("NCBI summary response is missing its records.") from error

    citations: list[Citation] = []
    for pmid in id_list:
        raw = result.get(pmid)
        if not isinstance(raw, dict):
            raise PubMedError(f"NCBI summary response is missing PMID {pmid}.")
        authors_raw = raw.get("authors", [])
        authors = (
            tuple(
                author["name"]
                for author in authors_raw
                if isinstance(author, dict) and isinstance(author.get("name"), str)
            )
            if isinstance(authors_raw, list)
            else ()
        )
        citation_url = f"{PUBMED_BASE}/{urllib.parse.quote(pmid, safe='')}/"
        citations.append(
            Citation(
                pmid=pmid,
                title=_string_field(raw, "title"),
                authors=authors,
                journal=_string_field(raw, "fulljournalname"),
                pubdate=_string_field(raw, "pubdate"),
                volume=_string_field(raw, "volume"),
                issue=_string_field(raw, "issue"),
                pages=_string_field(raw, "pages"),
                source_url=citation_url,
            )
        )
    return citations


def _string_field(record: dict[str, object], field: str) -> str:
    value = record.get(field, "")
    return value if isinstance(value, str) else ""
