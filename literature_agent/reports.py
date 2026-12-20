"""Deterministic JSON and Markdown serialization for human-reviewed reports."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .models import Annotation, Citation, SearchResult

REPORT_SCHEMA_VERSION = "1.0"


class ReportPersistenceError(Exception):
    """A report could not be validated, staged, or safely published."""


def _citation_data(annotation: Annotation) -> dict[str, object]:
    citation = annotation.citation
    return {
        "pmid": citation.pmid,
        "title": citation.title,
        "authors": list(citation.authors),
        "journal": citation.journal,
        "publication_date": citation.pubdate,
        "volume": citation.volume,
        "issue": citation.issue,
        "pages": citation.pages,
        "source_url": citation.source_url,
        "user_note": annotation.note,
        "user_uncertainty": annotation.uncertainty,
    }


def report_data(
    result: SearchResult, annotations: list[Annotation]
) -> dict[str, object]:
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "report_type": "literature_metadata_and_user_notes",
        "interpretation": (
            "Metadata and user-entered notes only; no scientific claims are "
            "inferred or assessed."
        ),
        "provenance": {
            "provider_mode": result.mode,
            "query": result.query,
            "retrieved_at": result.retrieved_at,
            "source_urls": list(result.source_urls),
        },
        "selected_record_count": len(annotations),
        "selected_citations": [_citation_data(item) for item in annotations],
    }


def render_json(result: SearchResult, annotations: list[Annotation]) -> str:
    return json.dumps(
        report_data(result, annotations),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    ) + "\n"


def _md_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r", "").replace(
        "\n", "<br>"
    )


def _markdown_citation(citation: Citation) -> list[str]:
    author_text = ", ".join(citation.authors) or "Authors not supplied"
    journal_details = citation.journal
    if citation.pubdate:
        journal_details += f", {citation.pubdate}"
    volume_issue = citation.volume
    if citation.issue:
        volume_issue += f"({citation.issue})" if volume_issue else citation.issue
    if volume_issue:
        journal_details += f", {volume_issue}"
    if citation.pages:
        journal_details += f":{citation.pages}"
    return [
        f"### {_md_text(citation.title)}",
        "",
        f"- Citation metadata: {_md_text(author_text)}. "
        f"{_md_text(journal_details)}.",
        f"- PMID: [{_md_text(citation.pmid)}]({citation.source_url})",
        f"- PubMed source: {citation.source_url}",
    ]


def render_markdown(result: SearchResult, annotations: list[Annotation]) -> str:
    lines = [
        "# Literature research report",
        "",
        "> Metadata and user-entered notes only. This report does not evaluate "
        "papers or make scientific claims.",
        "",
        "## Provenance",
        "",
        f"- Provider mode: {_md_text(result.mode)}",
        f"- Query: {_md_text(result.query)}",
        f"- Retrieved at: {_md_text(result.retrieved_at)}",
        "- Source URLs:",
    ]
    lines.extend(f"  - {url}" for url in result.source_urls)
    if not result.source_urls:
        lines.append("  - No external source URLs supplied.")
    lines.extend(["", "## Selected citations", ""])
    if not annotations:
        lines.append("No citations selected.")
    for annotation in annotations:
        lines.extend(_markdown_citation(annotation.citation))
        lines.extend(
            [
                f"- User note: {_md_text(annotation.note) or 'None provided'}",
                "- User-entered uncertainty / details to verify: "
                f"{_md_text(annotation.uncertainty) or 'None provided'}",
                "",
            ]
        )
    lines.extend(
        [
            "## Limitations",
            "",
            "Citation fields are provider metadata. Notes and uncertainty are "
            "user-entered and are not independently checked. This report is "
            "not a literature review, evidence assessment, or scientific "
            "interpretation.",
            "",
        ]
    )
    return "\n".join(lines)


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _identity(path: Path) -> tuple[int, int]:
    stat = path.lstat()
    return stat.st_dev, stat.st_ino


def _validate_destinations(
    destinations: list[Path], overwrite: bool
) -> dict[Path, tuple[bool, tuple[int, int] | None]]:
    try:
        if len({path.resolve() for path in destinations}) != len(destinations):
            raise ReportPersistenceError("Report output paths must be different.")
    except (OSError, RuntimeError) as error:
        raise ReportPersistenceError(f"Could not resolve report paths: {error}") from error

    states: dict[Path, tuple[bool, tuple[int, int] | None]] = {}
    existing_paths: list[Path] = []
    for path in destinations:
        if not path.parent.exists() or not path.parent.is_dir():
            raise ReportPersistenceError(
                f"Report directory does not exist: {path.parent}"
            )
        present = _exists(path)
        if present and path.is_dir():
            raise ReportPersistenceError(f"Report destination is a directory: {path}")
        if present and not path.is_file() and not path.is_symlink():
            raise ReportPersistenceError(
                f"Report destination is not a regular file: {path}"
            )
        identity = _identity(path) if present else None
        states[path] = (present, identity)
        if present:
            existing_paths.append(path)

    if existing_paths and not overwrite:
        paths = ", ".join(str(path) for path in existing_paths)
        raise ReportPersistenceError(
            f"Refusing to overwrite existing report(s): {paths}. "
            "Pass --overwrite to replace them."
        )
    return states


def _create_temporary_file(destination: Path, suffix: str) -> Path:
    descriptor, name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=suffix, dir=destination.parent
    )
    temporary = Path(name)
    try:
        os.close(descriptor)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _stage_file(destination: Path, contents: str) -> Path:
    descriptor, name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    staged = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
    except (OSError, UnicodeError) as error:
        try:
            staged.unlink(missing_ok=True)
        except OSError as cleanup_error:
            raise ReportPersistenceError(
                f"Could not stage {destination}: {error}; "
                f"temporary file remains at {staged} ({cleanup_error})."
            ) from error
        raise ReportPersistenceError(
            f"Could not stage report for {destination}: {error}"
        ) from error
    return staged


def _cleanup_staged(staged_paths: dict[Path, Path]) -> list[str]:
    failures = []
    for staged in staged_paths.values():
        try:
            staged.unlink(missing_ok=True)
        except OSError as error:
            failures.append(f"temporary file {staged} remains ({error})")
    return failures


def _rollback(
    published: dict[Path, tuple[int, int]],
    backups: dict[Path, Path],
    contents: dict[Path, str],
) -> list[str]:
    failures = []
    for destination, identity in reversed(list(published.items())):
        try:
            if (
                _exists(destination)
                and _identity(destination) == identity
                and destination.read_bytes() == contents[destination].encode("utf-8")
            ):
                destination.unlink()
            else:
                failures.append(
                    f"left changed report untouched at {destination}"
                )
        except OSError as error:
            failures.append(f"could not remove incomplete report {destination}: {error}")

    for destination, backup in reversed(list(backups.items())):
        try:
            if _exists(backup):
                if _exists(destination):
                    failures.append(
                        f"original report backup retained at {backup}; "
                        f"destination is occupied: {destination}"
                    )
                else:
                    os.replace(backup, destination)
        except OSError as error:
            failures.append(
                f"original report backup retained at {backup}; "
                f"could not restore {destination}: {error}"
            )
    return failures


def _write_group(
    files: list[tuple[Path, str]], overwrite: bool
) -> None:
    destinations = [path for path, _ in files]
    contents = dict(files)
    states = _validate_destinations(destinations, overwrite)
    staged_paths: dict[Path, Path] = {}
    try:
        for destination, text in files:
            staged_paths[destination] = _stage_file(destination, text)
    except ReportPersistenceError as error:
        cleanup_failures = _cleanup_staged(staged_paths)
        detail = "; ".join([str(error)] + cleanup_failures)
        raise ReportPersistenceError(detail) from error

    backups: dict[Path, Path] = {}
    published: dict[Path, tuple[int, int]] = {}
    try:
        for destination, (existed, original_identity) in states.items():
            if not existed:
                continue
            if _identity(destination) != original_identity:
                raise ReportPersistenceError(
                    f"Report changed during write preflight: {destination}"
                )
            backup = _create_temporary_file(destination, ".backup")
            try:
                os.replace(destination, backup)
            except OSError:
                backup.unlink(missing_ok=True)
                raise
            backups[destination] = backup
            if _identity(backup) != original_identity:
                raise ReportPersistenceError(
                    f"Report changed during overwrite: {destination}"
                )

        for destination, _ in files:
            staged = staged_paths[destination]
            if destination in backups:
                os.replace(staged, destination)
            else:
                os.link(staged, destination)
            published[destination] = _identity(destination)
    except (OSError, ReportPersistenceError) as error:
        rollback_failures = _rollback(published, backups, contents)
        rollback_failures.extend(_cleanup_staged(staged_paths))
        detail = "; ".join([str(error)] + rollback_failures)
        raise ReportPersistenceError(
            f"Could not publish report set: {detail}"
        ) from error

    cleanup_failures = _cleanup_staged(staged_paths)
    for backup in backups.values():
        try:
            backup.unlink(missing_ok=True)
        except OSError as error:
            cleanup_failures.append(f"old report backup remains at {backup} ({error})")
    if cleanup_failures:
        raise ReportPersistenceError(
            "Reports were written, but cleanup was incomplete: "
            + "; ".join(cleanup_failures)
        )


def write_report(path: Path, contents: str, overwrite: bool = False) -> None:
    """Safely write one report, refusing existing files unless opted in."""
    _write_group([(path, contents)], overwrite)


def validate_report_destination(path: Path, overwrite: bool = False) -> None:
    """Preflight a report destination before collecting user input."""
    _validate_destinations([path], overwrite)


def write_reports(
    result: SearchResult,
    annotations: list[Annotation],
    markdown_path: Path,
    json_path: Path,
    overwrite: bool = False,
) -> None:
    """Stage both reports before publishing either destination."""
    _write_group(
        [
            (markdown_path, render_markdown(result, annotations)),
            (json_path, render_json(result, annotations)),
        ],
        overwrite,
    )
