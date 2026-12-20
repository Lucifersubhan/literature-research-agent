"""Small orchestration layer; no scientific interpretation or claim generation."""

from __future__ import annotations

from .models import SearchResult
from .providers import FixtureProvider, LiteratureProvider


class LiteratureWorkflow:
    def __init__(self, provider: LiteratureProvider) -> None:
        self.provider = provider

    def search(self, query: str, limit: int = 10) -> SearchResult:
        return self.provider.search(query, limit)


def offline_workflow() -> LiteratureWorkflow:
    return LiteratureWorkflow(FixtureProvider())
