import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from literature_agent.cli import main
from literature_agent.screening import (
    MAX_REASON_LENGTH,
    MAX_SOURCE_REPORT_BYTES,
    ScreeningDecision,
    ScreeningInputError,
    load_screening_source,
    render_screening_audit,
    validate_decision,
)

WORKSPACE = Path(__file__).resolve().parents[1]
FIXTURE = WORKSPACE / "tests" / "fixtures" / "screening-report.json"


class HumanScreeningTests(unittest.TestCase):
    def _write_fixture_audit(self, report_path: Path, audit_path: Path) -> None:
        source = load_screening_source(report_path)
        choices = ("include", "exclude", "uncertain")
        decisions = [
            ScreeningDecision(
                record.record_id,
                choices[index % len(choices)],
                f"Human-entered reason {index + 1}",
            )
            for index, record in enumerate(source.records)
        ]
        audit_path.write_text(
            render_screening_audit(source, decisions), encoding="utf-8"
        )

    def test_inspect_validates_and_summarizes_report_only(self):
        output = io.StringIO()
        status = main(["inspect", "--report", str(FIXTURE)], output_stream=output)
        self.assertEqual(status, 0)
        self.assertIn("Report: valid", output.getvalue())
        self.assertIn("Records: 3", output.getvalue())
        self.assertIn('"provider_mode": "deterministic synthetic fixture"', output.getvalue())

    def test_inspect_validates_audit_only_and_counts_decisions(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            audit_path = Path(directory) / "audit.json"
            self._write_fixture_audit(FIXTURE, audit_path)
            output = io.StringIO()
            status = main(["inspect", "--audit", str(audit_path)], output_stream=output)
            self.assertEqual(status, 0)
            self.assertIn("Screening audit: valid", output.getvalue())
            self.assertIn("include=1, exclude=1, uncertain=1", output.getvalue())
            self.assertIn('"provider_mode": "deterministic synthetic fixture"', output.getvalue())

    def test_inspect_confirms_matching_audit_and_report_without_modification(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            report_path = Path(directory) / "report.json"
            audit_path = Path(directory) / "audit.json"
            report_path.write_bytes(FIXTURE.read_bytes())
            self._write_fixture_audit(report_path, audit_path)
            originals = (report_path.read_bytes(), audit_path.read_bytes())
            output = io.StringIO()
            status = main(
                [
                    "inspect",
                    "--report",
                    str(report_path),
                    "--audit",
                    str(audit_path),
                ],
                output_stream=output,
            )
            self.assertEqual(status, 0)
            self.assertIn("Compatibility: audit matches supplied report", output.getvalue())
            self.assertEqual(
                (report_path.read_bytes(), audit_path.read_bytes()), originals
            )

    def test_inspect_rejects_mismatched_audit_and_malformed_audit(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            folder = Path(directory)
            report_path = folder / "report.json"
            audit_path = folder / "audit.json"
            report_path.write_bytes(FIXTURE.read_bytes())
            self._write_fixture_audit(FIXTURE, audit_path)

            changed_report = json.loads(report_path.read_text(encoding="utf-8"))
            changed_report["selected_citations"][0]["title"] = "Changed title"
            report_path.write_text(json.dumps(changed_report), encoding="utf-8")
            output = io.StringIO()
            status = main(
                [
                    "inspect",
                    "--report",
                    str(report_path),
                    "--audit",
                    str(audit_path),
                ],
                output_stream=output,
            )
            self.assertEqual(status, 1)
            self.assertIn("SHA-256 does not match", output.getvalue())

            audit_path.write_text('{"audit_schema_version":"999"}', encoding="utf-8")
            output = io.StringIO()
            status = main(
                ["inspect", "--audit", str(audit_path)], output_stream=output
            )
            self.assertEqual(status, 1)
            self.assertIn("Unsupported audit schema", output.getvalue())

    def test_inspect_rejects_malformed_report_fields_and_duplicate_audit_ids(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            folder = Path(directory)
            report_path = folder / "report.json"
            audit_path = folder / "audit.json"

            malformed_report = json.loads(FIXTURE.read_text(encoding="utf-8"))
            malformed_report["selected_citations"][0]["authors"] = "not-a-list"
            report_path.write_text(json.dumps(malformed_report), encoding="utf-8")
            output = io.StringIO()
            status = main(
                ["inspect", "--report", str(report_path)], output_stream=output
            )
            self.assertEqual(status, 1)
            self.assertIn("authors must be a list of strings", output.getvalue())

            self._write_fixture_audit(FIXTURE, audit_path)
            malformed_audit = json.loads(audit_path.read_text(encoding="utf-8"))
            malformed_audit["decisions"][1]["record_id"] = "90000001"
            audit_path.write_text(json.dumps(malformed_audit), encoding="utf-8")
            output = io.StringIO()
            status = main(
                ["inspect", "--audit", str(audit_path)], output_stream=output
            )
            self.assertEqual(status, 1)
            self.assertIn("Duplicate stable record identifier", output.getvalue())

    def test_inspect_requires_an_input_and_rejects_malformed_report(self):
        output = io.StringIO()
        with self.assertRaises(SystemExit) as raised:
            main(["inspect"], output_stream=output)
        self.assertEqual(raised.exception.code, 2)

        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            report_path = Path(directory) / "malformed.json"
            report_path.write_text("{", encoding="utf-8")
            output = io.StringIO()
            status = main(
                ["inspect", "--report", str(report_path)], output_stream=output
            )
            self.assertEqual(status, 1)
            self.assertIn("not valid UTF-8 JSON", output.getvalue())

    def test_human_decisions_export_ordered_provenance_audit_offline(self):
        source_bytes = FIXTURE.read_bytes()
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            audit_path = Path(directory) / "audit.json"
            output = io.StringIO()
            scripted_input = io.StringIO(
                "INCLUDE\nReason A\nexclude\nReason B\nuncertain\nReason C\n"
            )
            with patch("urllib.request.urlopen") as open_url:
                status = main(
                    [
                        "screen",
                        "--input-report",
                        str(FIXTURE),
                        "--output",
                        str(audit_path),
                    ],
                    input_stream=scripted_input,
                    output_stream=output,
                )
            open_url.assert_not_called()

            self.assertEqual(status, 0)
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
            self.assertEqual(
                [item["decision"] for item in audit["decisions"]],
                ["include", "exclude", "uncertain"],
            )
            self.assertEqual(
                [item["record_id"] for item in audit["decisions"]],
                ["90000001", "90000002", "90000003"],
            )
            self.assertEqual(
                [item["reason"] for item in audit["decisions"]],
                ["Reason A", "Reason B", "Reason C"],
            )
            self.assertEqual(
                audit["source_report"]["sha256"],
                hashlib.sha256(source_bytes).hexdigest(),
            )
            self.assertEqual(
                audit["source_report"]["provenance"]["provider_mode"],
                "deterministic synthetic fixture",
            )
            self.assertIn("no scientific claims", audit["interpretation"])
            self.assertIn("Screening audit written", output.getvalue())

    def test_audit_rendering_is_deterministic_and_source_ordered(self):
        source = load_screening_source(FIXTURE)
        decisions = [
            ScreeningDecision("90000003", "uncertain", "Reason C"),
            ScreeningDecision("90000001", "include", "Reason A"),
            ScreeningDecision("90000002", "exclude", "Reason B"),
        ]
        first = render_screening_audit(source, decisions)
        self.assertEqual(first, render_screening_audit(source, decisions))
        audit = json.loads(first)
        self.assertEqual(
            [item["record_id"] for item in audit["decisions"]],
            ["90000001", "90000002", "90000003"],
        )

    def test_decision_normalizes_status_and_preserves_reason_text(self):
        decision = validate_decision("90000001", " INCLUDE ", "  Reason A  \n")
        self.assertEqual(decision.decision, "include")
        self.assertEqual(decision.reason, "  Reason A  ")

    def test_invalid_decision_blank_reason_and_long_reason_reprompt(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            audit_path = Path(directory) / "audit.json"
            scripted_input = io.StringIO(
                "maybe\ninclude\n   \n"
                + ("x" * (MAX_REASON_LENGTH + 1))
                + "\nValid reason A\n"
                "exclude\nReason B\nuncertain\nReason C\n"
            )
            output = io.StringIO()
            status = main(
                [
                    "screen",
                    "--input-report",
                    str(FIXTURE),
                    "--output",
                    str(audit_path),
                ],
                input_stream=scripted_input,
                output_stream=output,
            )
            self.assertEqual(status, 0)
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
            self.assertEqual(audit["decisions"][0]["reason"], "Valid reason A")
            self.assertIn("Enter include, exclude, or uncertain", output.getvalue())
            self.assertIn("non-empty reason is required", output.getvalue())
            self.assertIn("no more than 1000 characters", output.getvalue())

    def test_duplicate_record_identifier_is_rejected_before_prompting(self):
        report = json.loads(FIXTURE.read_text(encoding="utf-8"))
        report["selected_citations"][1]["pmid"] = "90000001"
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            source_path = Path(directory) / "duplicate.json"
            audit_path = Path(directory) / "audit.json"
            source_path.write_text(json.dumps(report), encoding="utf-8")
            output = io.StringIO()
            status = main(
                [
                    "screen",
                    "--input-report",
                    str(source_path),
                    "--output",
                    str(audit_path),
                ],
                input_stream=io.StringIO(""),
                output_stream=output,
            )
            self.assertEqual(status, 1)
            self.assertIn("Duplicate stable record identifier", output.getvalue())
            self.assertFalse(audit_path.exists())

    def test_invalid_json_and_duplicate_json_keys_are_rejected(self):
        for contents, expected in (
            ("not json", "not valid UTF-8 JSON"),
            ('{"schema_version":"1.0","schema_version":"1.0"}', "duplicate JSON key"),
        ):
            with self.subTest(contents=contents):
                with tempfile.TemporaryDirectory(
                    prefix=".literature-screening-test-", dir=WORKSPACE
                ) as directory:
                    source_path = Path(directory) / "input.json"
                    source_path.write_text(contents, encoding="utf-8")
                    with self.assertRaisesRegex(ScreeningInputError, expected):
                        load_screening_source(source_path)

    def test_incomplete_review_and_overwrite_refusal_do_not_write_audit(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            folder = Path(directory)
            audit_path = folder / "audit.json"
            output = io.StringIO()
            status = main(
                [
                    "screen",
                    "--input-report",
                    str(FIXTURE),
                    "--output",
                    str(audit_path),
                ],
                input_stream=io.StringIO("include\n"),
                output_stream=output,
            )
            self.assertEqual(status, 1)
            self.assertIn("before all records received a reason", output.getvalue())
            self.assertFalse(audit_path.exists())

            audit_path.write_text("keep this file", encoding="utf-8")
            output = io.StringIO()
            status = main(
                [
                    "screen",
                    "--input-report",
                    str(FIXTURE),
                    "--output",
                    str(audit_path),
                ],
                input_stream=io.StringIO(""),
                output_stream=output,
            )
            self.assertEqual(status, 1)
            self.assertEqual(audit_path.read_text(encoding="utf-8"), "keep this file")
            self.assertIn("--overwrite", output.getvalue())
            self.assertNotIn("Record 1/3", output.getvalue())

    def test_source_report_cannot_be_used_as_audit_destination(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            source_path = Path(directory) / "source.json"
            source_path.write_bytes(FIXTURE.read_bytes())
            before = source_path.read_bytes()
            output = io.StringIO()
            status = main(
                [
                    "screen",
                    "--input-report",
                    str(source_path),
                    "--output",
                    str(source_path),
                    "--overwrite",
                ],
                input_stream=io.StringIO(""),
                output_stream=output,
            )
            self.assertEqual(status, 1)
            self.assertEqual(source_path.read_bytes(), before)
            self.assertIn("must not overwrite", output.getvalue())

    def test_record_limit_and_missing_decision_are_rejected(self):
        source = load_screening_source(FIXTURE)
        with self.assertRaisesRegex(ScreeningInputError, "every imported record"):
            render_screening_audit(source, [])

        report = json.loads(FIXTURE.read_text(encoding="utf-8"))
        report["selected_citations"] *= 34
        report["selected_record_count"] = len(report["selected_citations"])
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            source_path = Path(directory) / "too-many.json"
            source_path.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(ScreeningInputError, "100-record"):
                load_screening_source(source_path)

    def test_import_byte_limit_is_enforced(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-screening-test-", dir=WORKSPACE
        ) as directory:
            source_path = Path(directory) / "oversized.json"
            source_path.write_bytes(b" " * (MAX_SOURCE_REPORT_BYTES + 1))
            with self.assertRaisesRegex(ScreeningInputError, "byte limit"):
                load_screening_source(source_path)


if __name__ == "__main__":
    unittest.main()
