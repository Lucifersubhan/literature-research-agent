"""Compatibility entry point for the original Guddu BioAI literature CLI.

The standalone literature-agent implementation lives in ``literature_agent``.
This module preserves the original import names and Markdown-only command.
"""

import urllib.request

from literature_agent.cli import (
    collect_annotations,
    legacy_main as main,
    select_citations,
)
from literature_agent.fixtures import FIXTURE_RESULT as SAMPLE_RESULT
from literature_agent.models import Annotation, Citation, SearchResult
from literature_agent.providers import (
    EUTILS_BASE,
    PUBMED_BASE,
    USER_AGENT,
    PubMedClient,
    PubMedError,
    RateLimiter,
    _parse_summaries,
    _string_field,
    _utc_now,
)
from literature_agent.reports import render_markdown

__all__ = [
    "Annotation",
    "Citation",
    "PubMedClient",
    "PubMedError",
    "RateLimiter",
    "SAMPLE_RESULT",
    "SearchResult",
    "collect_annotations",
    "main",
    "render_markdown",
    "select_citations",
]


if __name__ == "__main__":
    raise SystemExit(main())
