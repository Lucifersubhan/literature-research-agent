"""Fixed, human-reviewable sample metadata for deterministic offline runs."""

from .models import Citation, SearchResult

PUBMED_BASE = "https://pubmed.ncbi.nlm.nih.gov"

FIXTURE_CITATIONS = (
    Citation(
        pmid="13054692",
        title=(
            "Molecular structure of nucleic acids; a structure for "
            "deoxyribose nucleic acid."
        ),
        authors=("Watson JD", "Crick FH"),
        journal="Nature",
        pubdate="1953 Apr 25",
        volume="171",
        issue="4356",
        pages="737-738",
        source_url=f"{PUBMED_BASE}/13054692/",
    ),
)

FIXTURE_RESULT = SearchResult(
    citations=FIXTURE_CITATIONS,
    query="Bundled offline sample (not a live search)",
    retrieved_at="Bundled sample; no retrieval performed",
    mode="offline sample",
    source_urls=tuple(citation.source_url for citation in FIXTURE_CITATIONS),
)
