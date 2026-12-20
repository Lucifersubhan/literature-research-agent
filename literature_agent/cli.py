"""Command-line presentation and report-writing layer."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TextIO

from .models import Annotation, Citation
from .providers import FixtureProvider, PubMedClient, PubMedError
from .reports import (
    ReportPersistenceError,
    render_markdown,
    validate_report_destination,
    write_report,
    write_reports,
)
from .screening import (
    MAX_REASON_LENGTH,
    SCREENING_DECISIONS,
    ScreeningInputError,
    ScreeningSource,
    ScreeningDecision,
    load_screening_audit,
    load_screening_source,
    render_screening_audit,
    validate_decision,
)
from .workflow import LiteratureWorkflow


def select_citations(
    citations: tuple[Citation, ...], input_stream: TextIO, output_stream: TextIO
) -> list[Citation]:
    if not citations:
        return []
    while True:
        output_stream.write(
            "Select citation numbers separated by commas (or 'q' to quit): "
        )
        answer = input_stream.readline()
        if answer == "":
            return []
        answer = answer.strip()
        if answer.lower() == "q":
            return []
        try:
            indexes = [int(value.strip()) for value in answer.split(",")]
            if not indexes or any(
                index < 1 or index > len(citations) for index in indexes
            ):
                raise ValueError
            if len(set(indexes)) != len(indexes):
                raise ValueError
        except ValueError:
            output_stream.write(
                f"Enter unique numbers from 1 to {len(citations)}, or 'q'.\n"
            )
            continue
        return [citations[index - 1] for index in indexes]


def collect_annotations(
    citations: list[Citation], input_stream: TextIO, output_stream: TextIO
) -> list[Annotation]:
    annotations = []
    for citation in citations:
        output_stream.write(f"\nPMID {citation.pmid} - {citation.title}\n")
        output_stream.write("Your note (optional): ")
        note = input_stream.readline().rstrip("\r\n")
        output_stream.write("Your uncertainty / details to verify (optional): ")
        uncertainty = input_stream.readline().rstrip("\r\n")
        annotations.append(Annotation(citation, note, uncertainty))
    return annotations


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Standalone literature metadata and note-taking CLI; "
            "no biological inference."
        ),
        epilog=(
            "For human metadata screening, run: "
            "python -m literature_agent screen --help\n"
            "For read-only report validation, run: "
            "python -m literature_agent inspect --help"
        ),
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true", help="Use fixed local fixtures")
    mode.add_argument("--query", help="Explicit PubMed query; makes NCBI requests")
    parser.add_argument("--limit", type=int, default=10, help="Results (1-100)")
    parser.add_argument(
        "--timeout", type=float, default=10.0, help="Per-request timeout in seconds"
    )
    parser.add_argument(
        "--markdown-output",
        type=Path,
        default=Path("literature-report.md"),
    )
    parser.add_argument(
        "--json-output",
        type=Path,
        default=Path("literature-report.json"),
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace existing report files after staging succeeds",
    )
    return parser


def _screen_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m literature_agent screen",
        description="Record human metadata-screening decisions for an existing report.",
    )
    parser.add_argument(
        "--input-report",
        type=Path,
        required=True,
        help="Existing literature metadata JSON report",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("literature-screening-audit.json"),
        help="Audit JSON path (refuses existing files unless --overwrite)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing audit file after staging succeeds",
    )
    return parser


def _inspect_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m literature_agent inspect",
        description=(
            "Read-only validation and summary for this project's JSON reports "
            "and screening audits."
        ),
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="Existing literature metadata JSON report",
    )
    parser.add_argument(
        "--audit",
        type=Path,
        help="Existing human screening audit JSON",
    )
    return parser


def _format_provenance(provenance: dict[str, object]) -> str:
    return json.dumps(
        provenance, ensure_ascii=False, indent=2, sort_keys=True
    )


def inspect_main(
    argv: list[str] | None = None,
    output_stream: TextIO | None = None,
) -> int:
    parser = _inspect_parser()
    args = parser.parse_args(argv)
    output_stream = output_stream or sys.stdout
    if args.report is None and args.audit is None:
        parser.error("provide at least one of --report or --audit")

    try:
        report = load_screening_source(args.report) if args.report else None
        audit = load_screening_audit(args.audit) if args.audit else None

        if report is not None and audit is not None:
            if audit.source_sha256 != report.sha256:
                raise ScreeningInputError(
                    "Audit source SHA-256 does not match the supplied report."
                )
            if audit.source_schema_version != report.schema_version:
                raise ScreeningInputError(
                    "Audit source schema does not match the supplied report."
                )
            if audit.source_provenance != report.provenance:
                raise ScreeningInputError(
                    "Audit source provenance does not match the supplied report."
                )
            report_records = tuple(
                (record.record_id, record.title) for record in report.records
            )
            audit_records = tuple(
                (item.record_id, title)
                for item, title in zip(audit.decisions, audit.titles)
            )
            if audit_records != report_records:
                raise ScreeningInputError(
                    "Audit record identifiers or titles do not match the supplied report."
                )

        if report is not None:
            output_stream.write("Report: valid\n")
            output_stream.write(f"  Schema: {report.schema_version}\n")
            output_stream.write(f"  Records: {len(report.records)}\n")
            output_stream.write(
                "  Provenance:\n"
                + _format_provenance(report.provenance)
                + "\n"
            )

        if audit is not None:
            counts = {decision: 0 for decision in SCREENING_DECISIONS}
            for item in audit.decisions:
                counts[item.decision] += 1
            output_stream.write("Screening audit: valid\n")
            output_stream.write(
                f"  Source report schema: {audit.source_schema_version}\n"
                f"  Records reviewed: {len(audit.decisions)}\n"
                f"  Decisions: include={counts['include']}, "
                f"exclude={counts['exclude']}, uncertain={counts['uncertain']}\n"
                f"  Source report SHA-256: {audit.source_sha256}\n"
                "  Source provenance:\n"
                + _format_provenance(audit.source_provenance)
                + "\n"
            )

        if report is not None and audit is not None:
            output_stream.write("  Compatibility: audit matches supplied report\n")
        return 0
    except (ScreeningInputError, OSError, RuntimeError) as error:
        output_stream.write(f"Could not inspect input: {error}\n")
        return 1


def _collect_screening_decisions(
    source: ScreeningSource, input_stream: TextIO, output_stream: TextIO
) -> list[ScreeningDecision]:
    decisions = []
    for index, record in enumerate(source.records, start=1):
        output_stream.write(
            f"\nRecord {index}/{len(source.records)} | PMID {record.record_id}\n"
            f"Title: {record.title}\n"
        )
        while True:
            output_stream.write("Decision (include/exclude/uncertain): ")
            answer = input_stream.readline()
            if answer == "":
                raise ScreeningInputError(
                    "Input ended before all records received a decision."
                )
            decision = answer.strip().lower()
            if decision in SCREENING_DECISIONS:
                break
            output_stream.write("Enter include, exclude, or uncertain.\n")

        while True:
            output_stream.write(f"Reason (required, up to {MAX_REASON_LENGTH} chars): ")
            reason = input_stream.readline(MAX_REASON_LENGTH + 3)
            if reason == "":
                raise ScreeningInputError(
                    "Input ended before all records received a reason."
                )
            if "\n" not in reason and len(reason) == MAX_REASON_LENGTH + 3:
                while True:
                    remainder = input_stream.readline(1024)
                    if not remainder or "\n" in remainder:
                        break
            try:
                decisions.append(
                    validate_decision(record.record_id, decision, reason)
                )
            except ScreeningInputError as error:
                output_stream.write(f"{error}\n")
                continue
            break
    return decisions


def screening_main(
    argv: list[str] | None = None,
    input_stream: TextIO | None = None,
    output_stream: TextIO | None = None,
) -> int:
    parser = _screen_parser()
    args = parser.parse_args(argv)
    input_stream = input_stream or sys.stdin
    output_stream = output_stream or sys.stdout

    try:
        if args.input_report.resolve() == args.output.resolve():
            raise ScreeningInputError(
                "Audit output must not overwrite the imported source report."
            )
        source = load_screening_source(args.input_report)
        validate_report_destination(args.output, overwrite=args.overwrite)
        decisions = _collect_screening_decisions(source, input_stream, output_stream)
        audit = render_screening_audit(source, decisions)
        write_report(args.output, audit, overwrite=args.overwrite)
        output_stream.write(f"\nScreening audit written to {args.output}\n")
        return 0
    except (ScreeningInputError, ReportPersistenceError, OSError, RuntimeError) as error:
        output_stream.write(f"Could not complete screening: {error}\n")
        return 1


def main(
    argv: list[str] | None = None,
    input_stream: TextIO | None = None,
    output_stream: TextIO | None = None,
) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments and arguments[0] == "screen":
        return screening_main(arguments[1:], input_stream, output_stream)
    if arguments and arguments[0] == "inspect":
        return inspect_main(arguments[1:], output_stream)

    parser = _parser()
    args = parser.parse_args(arguments)
    input_stream = input_stream or sys.stdin
    output_stream = output_stream or sys.stdout
    if not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100")
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")

    try:
        provider = (
            FixtureProvider()
            if args.offline
            else PubMedClient(timeout=args.timeout)
        )
        query = "" if args.offline else args.query
        result = LiteratureWorkflow(provider).search(query, args.limit)
        for index, citation in enumerate(result.citations, start=1):
            authors = ", ".join(citation.authors) or "Authors not supplied"
            output_stream.write(
                f"{index}. PMID {citation.pmid} | {citation.title} | "
                f"{authors} | {citation.journal} | {citation.pubdate}\n"
            )
        if not result.citations:
            output_stream.write("No citation metadata found.\n")

        selected = select_citations(result.citations, input_stream, output_stream)
        annotations = collect_annotations(selected, input_stream, output_stream)
        write_reports(
            result,
            annotations,
            args.markdown_output,
            args.json_output,
            overwrite=args.overwrite,
        )
        output_stream.write(
            f"\nMarkdown report written to {args.markdown_output}\n"
            f"JSON report written to {args.json_output}\n"
        )
        return 0
    except PubMedError as error:
        output_stream.write(f"Error: {error}\n")
        return 1
    except ReportPersistenceError as error:
        output_stream.write(f"Could not persist reports: {error}\n")
        return 1
    except ValueError as error:
        output_stream.write(f"Invalid report configuration: {error}\n")
        return 1
    except OSError as error:
        output_stream.write(f"Could not write reports: {error}\n")
        return 1


def legacy_main(
    argv: list[str] | None = None,
    input_stream: TextIO | None = None,
    output_stream: TextIO | None = None,
) -> int:
    """Compatibility CLI preserving the original command and Markdown output."""
    parser = argparse.ArgumentParser(
        description="Search PubMed metadata and export selected citation notes."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--query", help="PubMed search query (uses NCBI E-utilities)")
    mode.add_argument(
        "--offline", action="store_true", help="Use bundled sample; do not connect"
    )
    parser.add_argument("--limit", type=int, default=10, help="Maximum results (1-100)")
    parser.add_argument(
        "--timeout", type=float, default=10.0, help="Per-request timeout in seconds"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("literature-notes.md"),
        help="Markdown export path (default: literature-notes.md)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace the existing Markdown report after staging succeeds",
    )
    args = parser.parse_args(argv)
    input_stream = input_stream or sys.stdin
    output_stream = output_stream or sys.stdout
    if not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100")
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")

    try:
        provider = FixtureProvider() if args.offline else PubMedClient(args.timeout)
        result = provider.search("" if args.offline else args.query, args.limit)
        for index, citation in enumerate(result.citations, start=1):
            authors = ", ".join(citation.authors) or "Authors not supplied"
            output_stream.write(
                f"{index}. PMID {citation.pmid} | {citation.title} | "
                f"{authors} | {citation.journal} | {citation.pubdate}\n"
            )
        if not result.citations:
            output_stream.write("No citation metadata found.\n")
        selected = select_citations(result.citations, input_stream, output_stream)
        annotations = collect_annotations(selected, input_stream, output_stream)
        write_report(
            args.output,
            render_markdown(result, annotations),
            overwrite=args.overwrite,
        )
        output_stream.write(f"\nMarkdown export written to {args.output}\n")
        return 0
    except PubMedError as error:
        output_stream.write(f"Error: {error}\n")
        return 1
    except ReportPersistenceError as error:
        output_stream.write(f"Could not persist export: {error}\n")
        return 1
    except OSError as error:
        output_stream.write(f"Could not write export: {error}\n")
        return 1

