"""Standalone, metadata-only literature research baseline."""

from .models import Annotation, Citation, SearchResult
from .providers import (
    FixtureProvider,
    PubMedClient,
    PubMedError,
    RateLimiter,
)
from .reports import (
    ReportPersistenceError,
    render_json,
    render_markdown,
    write_report,
    write_reports,
)
from .workflow import LiteratureWorkflow

__all__ = [
    "Annotation",
    "Citation",
    "FixtureProvider",
    "LiteratureWorkflow",
    "PubMedClient",
    "PubMedError",
    "RateLimiter",
    "ReportPersistenceError",
    "SearchResult",
    "render_json",
    "render_markdown",
    "write_report",
    "write_reports",
]
