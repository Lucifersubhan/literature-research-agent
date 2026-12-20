"""Bounded import, validation, and audit serialization for human screening."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .reports import REPORT_SCHEMA_VERSION

MAX_SCREENING_RECORDS = 100
MAX_SOURCE_REPORT_BYTES = 2 * 1024 * 1024
MAX_REASON_LENGTH = 1000
SCREENING_DECISIONS = ("include", "exclude", "uncertain")
_PMID_PATTERN = re.compile(r"[1-9][0-9]{0,31}\Z")
AUDIT_SCHEMA_VERSION = "1.0"
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")


class ScreeningInputError(ValueError):
    """An imported report or human screening response is invalid."""


@dataclass(frozen=True)
class ScreeningRecord:
    record_id: str
    title: str


@dataclass(frozen=True)
class ScreeningSource:
    sha256: str
    schema_version: str
    provenance: dict[str, object]
    records: tuple[ScreeningRecord, ...]


@dataclass(frozen=True)
class ScreeningDecision:
    record_id: str
    decision: str
    reason: str


@dataclass(frozen=True)
class ScreeningAuditSummary:
    source_sha256: str
    source_schema_version: str
    source_provenance: dict[str, object]
    decisions: tuple[ScreeningDecision, ...]
    titles: tuple[str, ...]


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ScreeningInputError(f"Imported report has duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ScreeningInputError(f"Imported report has invalid JSON constant: {value}")


def _validate_provenance(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ScreeningInputError(f"{label} provenance must be a JSON object.")
    for field in ("provider_mode", "query", "retrieved_at"):
        if not isinstance(value.get(field), str):
            raise ScreeningInputError(
                f"{label} provenance field {field} must be a string."
            )
    source_urls = value.get("source_urls")
    if not isinstance(source_urls, list) or not all(
        isinstance(url, str) for url in source_urls
    ):
        raise ScreeningInputError(
            f"{label} provenance source_urls must be a list of strings."
        )
    return value


def load_screening_source(path: Path) -> ScreeningSource:
    """Load a current-format JSON report while bounding its size and record count."""
    try:
        if not path.is_file():
            raise ScreeningInputError(f"Input report is not a regular file: {path}")
        with path.open("rb") as stream:
            raw = stream.read(MAX_SOURCE_REPORT_BYTES + 1)
    except OSError as error:
        raise ScreeningInputError(f"Could not read input report {path}: {error}") from error

    if len(raw) > MAX_SOURCE_REPORT_BYTES:
        raise ScreeningInputError(
            f"Input report exceeds the {MAX_SOURCE_REPORT_BYTES}-byte limit."
        )
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise ScreeningInputError(f"Input report is not valid UTF-8 JSON: {error}") from error

    if not isinstance(payload, dict):
        raise ScreeningInputError("Input report must contain a JSON object.")
    if payload.get("schema_version") != REPORT_SCHEMA_VERSION:
        raise ScreeningInputError(
            f"Unsupported input report schema; expected {REPORT_SCHEMA_VERSION}."
        )
    if payload.get("report_type") != "literature_metadata_and_user_notes":
        raise ScreeningInputError("Input is not a literature metadata report.")
    if not isinstance(payload.get("interpretation"), str):
        raise ScreeningInputError("Input report is missing its interpretation string.")

    provenance = _validate_provenance(payload.get("provenance"), "Report")
    citations = payload.get("selected_citations")
    count = payload.get("selected_record_count")
    if not isinstance(citations, list):
        raise ScreeningInputError("Input report is missing its selected citation list.")
    if type(count) is not int or count != len(citations):
        raise ScreeningInputError("Input report record count does not match its citations.")
    if len(citations) > MAX_SCREENING_RECORDS:
        raise ScreeningInputError(
            f"Input report exceeds the {MAX_SCREENING_RECORDS}-record screening limit."
        )

    records: list[ScreeningRecord] = []
    seen_ids: set[str] = set()
    for index, citation in enumerate(citations, start=1):
        if not isinstance(citation, dict):
            raise ScreeningInputError(f"Citation {index} must be a JSON object.")
        record_id = citation.get("pmid")
        title = citation.get("title")
        if not isinstance(record_id, str) or not _PMID_PATTERN.fullmatch(record_id):
            raise ScreeningInputError(
                f"Citation {index} must have a numeric PMID stable record identifier."
            )
        if record_id in seen_ids:
            raise ScreeningInputError(f"Duplicate stable record identifier: {record_id}")
        if not isinstance(title, str):
            raise ScreeningInputError(f"Citation {index} must have a string title.")
        authors = citation.get("authors")
        if not isinstance(authors, list) or not all(
            isinstance(author, str) for author in authors
        ):
            raise ScreeningInputError(
                f"Citation {index} authors must be a list of strings."
            )
        for field in (
            "journal",
            "publication_date",
            "volume",
            "issue",
            "pages",
            "source_url",
            "user_note",
            "user_uncertainty",
        ):
            if not isinstance(citation.get(field), str):
                raise ScreeningInputError(
                    f"Citation {index} field {field} must be a string."
                )
        seen_ids.add(record_id)
        records.append(ScreeningRecord(record_id=record_id, title=title))

    return ScreeningSource(
        sha256=hashlib.sha256(raw).hexdigest(),
        schema_version=REPORT_SCHEMA_VERSION,
        provenance=provenance,
        records=tuple(records),
    )


def load_screening_audit(path: Path) -> ScreeningAuditSummary:
    """Read and validate an audit produced by this project's screening workflow."""
    try:
        if not path.is_file():
            raise ScreeningInputError(f"Input audit is not a regular file: {path}")
        with path.open("rb") as stream:
            raw = stream.read(MAX_SOURCE_REPORT_BYTES + 1)
    except OSError as error:
        raise ScreeningInputError(f"Could not read input audit {path}: {error}") from error

    if len(raw) > MAX_SOURCE_REPORT_BYTES:
        raise ScreeningInputError(
            f"Input audit exceeds the {MAX_SOURCE_REPORT_BYTES}-byte limit."
        )
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise ScreeningInputError(f"Input audit is not valid UTF-8 JSON: {error}") from error

    if not isinstance(payload, dict):
        raise ScreeningInputError("Input audit must contain a JSON object.")
    if payload.get("audit_schema_version") != AUDIT_SCHEMA_VERSION:
        raise ScreeningInputError(
            f"Unsupported audit schema; expected {AUDIT_SCHEMA_VERSION}."
        )
    if payload.get("report_type") != "human_metadata_screening_audit":
        raise ScreeningInputError("Input is not a human metadata screening audit.")
    if not isinstance(payload.get("interpretation"), str):
        raise ScreeningInputError("Input audit is missing its interpretation string.")

    source = payload.get("source_report")
    raw_decisions = payload.get("decisions")
    if not isinstance(source, dict):
        raise ScreeningInputError("Input audit is missing its source_report object.")
    if not isinstance(raw_decisions, list):
        raise ScreeningInputError("Input audit is missing its decisions list.")
    source_count = source.get("record_count")
    if type(source_count) is not int or source_count != len(raw_decisions):
        raise ScreeningInputError("Audit record count does not match its decisions.")
    if source_count > MAX_SCREENING_RECORDS:
        raise ScreeningInputError(
            f"Input audit exceeds the {MAX_SCREENING_RECORDS}-record limit."
        )
    source_schema = source.get("schema_version")
    if source_schema != REPORT_SCHEMA_VERSION:
        raise ScreeningInputError(
            f"Audit references an unsupported report schema; "
            f"expected {REPORT_SCHEMA_VERSION}."
        )
    source_sha256 = source.get("sha256")
    if not isinstance(source_sha256, str) or not _SHA256_PATTERN.fullmatch(
        source_sha256
    ):
        raise ScreeningInputError("Audit source report SHA-256 is invalid.")
    source_provenance = _validate_provenance(
        source.get("provenance"), "Audit source"
    )

    decisions: list[ScreeningDecision] = []
    titles: list[str] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_decisions, start=1):
        if not isinstance(item, dict):
            raise ScreeningInputError(f"Audit decision {index} must be a JSON object.")
        record_id = item.get("record_id")
        title = item.get("title")
        decision = item.get("decision")
        reason = item.get("reason")
        if not isinstance(record_id, str) or not _PMID_PATTERN.fullmatch(record_id):
            raise ScreeningInputError(
                f"Audit decision {index} has an invalid stable record identifier."
            )
        if record_id in seen_ids:
            raise ScreeningInputError(
                f"Duplicate stable record identifier in audit: {record_id}"
            )
        if not isinstance(title, str):
            raise ScreeningInputError(f"Audit decision {index} must have a string title.")
        validated = validate_decision(record_id, decision, reason)
        if decision != validated.decision:
            raise ScreeningInputError(
                f"Audit decision {index} is not in canonical lowercase form."
            )
        seen_ids.add(record_id)
        decisions.append(validated)
        titles.append(title)

    return ScreeningAuditSummary(
        source_sha256=source_sha256,
        source_schema_version=source_schema,
        source_provenance=source_provenance,
        decisions=tuple(decisions),
        titles=tuple(titles),
    )


def validate_decision(
    record_id: str, decision: str, reason: str
) -> ScreeningDecision:
    if not isinstance(record_id, str) or not record_id:
        raise ScreeningInputError("A stable record identifier is required.")
    if not isinstance(decision, str):
        raise ScreeningInputError("Decision must be include, exclude, or uncertain.")
    if not isinstance(reason, str):
        raise ScreeningInputError("A non-empty reason is required for every decision.")
    normalized_decision = decision.strip().lower()
    if normalized_decision not in SCREENING_DECISIONS:
        raise ScreeningInputError(
            "Decision must be include, exclude, or uncertain."
        )
    normalized_reason = reason.rstrip("\r\n")
    if not normalized_reason.strip():
        raise ScreeningInputError("A non-empty reason is required for every decision.")
    if len(normalized_reason) > MAX_REASON_LENGTH:
        raise ScreeningInputError(
            f"Reason must be no more than {MAX_REASON_LENGTH} characters."
        )
    return ScreeningDecision(record_id, normalized_decision, normalized_reason)


def render_screening_audit(
    source: ScreeningSource, decisions: list[ScreeningDecision]
) -> str:
    """Serialize a complete, validated screening event in source-report order."""
    records_by_id = {record.record_id: record for record in source.records}
    decisions_by_id: dict[str, ScreeningDecision] = {}
    for decision in decisions:
        if not isinstance(decision, ScreeningDecision):
            raise ScreeningInputError("Every screening response must be a decision.")
        normalized = validate_decision(
            decision.record_id, decision.decision, decision.reason
        )
        if normalized.record_id not in records_by_id:
            raise ScreeningInputError(
                f"Decision references an unknown stable record identifier: "
                f"{normalized.record_id}"
            )
        if normalized.record_id in decisions_by_id:
            raise ScreeningInputError(
                "Duplicate decision for stable record identifier: "
                f"{normalized.record_id}"
            )
        decisions_by_id[normalized.record_id] = normalized
    if len(decisions_by_id) != len(source.records):
        raise ScreeningInputError("A decision is required for every imported record.")

    audit = {
        "audit_schema_version": AUDIT_SCHEMA_VERSION,
        "decisions": [
            {
                "record_id": record.record_id,
                "title": record.title,
                "decision": decisions_by_id[record.record_id].decision,
                "reason": decisions_by_id[record.record_id].reason,
            }
            for record in source.records
        ],
        "interpretation": (
            "Human-entered metadata screening decisions only; no research is "
            "automatically classified and no scientific claims are inferred."
        ),
        "report_type": "human_metadata_screening_audit",
        "source_report": {
            "provenance": source.provenance,
            "record_count": len(source.records),
            "schema_version": source.schema_version,
            "sha256": source.sha256,
        },
    }
    return json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
