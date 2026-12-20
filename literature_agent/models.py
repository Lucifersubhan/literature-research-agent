"""Domain models shared by providers, workflow, and report serializers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Citation:
    pmid: str
    title: str
    authors: tuple[str, ...]
    journal: str
    pubdate: str
    volume: str = ""
    issue: str = ""
    pages: str = ""
    source_url: str = ""


@dataclass(frozen=True)
class SearchResult:
    citations: tuple[Citation, ...]
    query: str
    retrieved_at: str
    mode: str
    source_urls: tuple[str, ...]


@dataclass(frozen=True)
class Annotation:
    citation: Citation
    note: str
    uncertainty: str
