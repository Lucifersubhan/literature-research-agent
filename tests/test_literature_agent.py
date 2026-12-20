import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from literature_agent.cli import legacy_main, main
from literature_agent.fixtures import FIXTURE_RESULT
from literature_agent.models import Annotation
from literature_agent.providers import FixtureProvider, PubMedClient, PubMedError
from literature_agent.reports import (
    ReportPersistenceError,
    render_json,
    render_markdown,
    write_reports,
)

WORKSPACE = Path(__file__).resolve().parents[1]


def json_response(data):
    return io.BytesIO(json.dumps(data).encode("utf-8"))


class FixtureAndReportTests(unittest.TestCase):
    def test_fixture_search_is_repeatable_and_performs_no_network(self):
        with patch("urllib.request.urlopen") as open_url:
            first = FixtureProvider().search("ignored offline query")
            second = FixtureProvider().search("a different ignored query")
        open_url.assert_not_called()
        self.assertEqual(first, second)
        self.assertEqual(first, FIXTURE_RESULT)

    def test_json_is_deterministic_and_keeps_provenance_and_uncertainty(self):
        citation = FIXTURE_RESULT.citations[0]
        annotations = [Annotation(citation, "Read", "Check the source")]
        first = render_json(FIXTURE_RESULT, annotations)
        second = render_json(FIXTURE_RESULT, annotations)
        self.assertEqual(first, second)
        decoded = json.loads(first)
        self.assertEqual(decoded["provenance"]["provider_mode"], "offline sample")
        self.assertEqual(decoded["provenance"]["source_urls"], [citation.source_url])
        self.assertEqual(
            decoded["selected_citations"][0]["user_uncertainty"], "Check the source"
        )
        self.assertIn("no scientific claims", decoded["interpretation"])

    def test_markdown_preserves_notes_without_treating_them_as_claims(self):
        citation = FIXTURE_RESULT.citations[0]
        markdown = render_markdown(
            FIXTURE_RESULT,
            [Annotation(citation, "Review | later", "Line one\nLine two")],
        )
        self.assertIn("Review \\| later", markdown)
        self.assertIn("Line one<br>Line two", markdown)
        self.assertIn("User-entered uncertainty", markdown)
        self.assertIn("not a literature review", markdown)

    def test_offline_cli_writes_both_report_formats_without_network(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-agent-test-", dir=WORKSPACE
        ) as directory:
            markdown_path = Path(directory) / "report.md"
            json_path = Path(directory) / "report.json"
            output = io.StringIO()
            with patch("urllib.request.urlopen") as open_url:
                status = main(
                    [
                        "--offline",
                        "--markdown-output",
                        str(markdown_path),
                        "--json-output",
                        str(json_path),
                    ],
                    input_stream=io.StringIO("1\nPersonal note\nVerify source\n"),
                    output_stream=output,
                )
            open_url.assert_not_called()
            self.assertEqual(status, 0)
            self.assertTrue(markdown_path.is_file())
            self.assertTrue(json_path.is_file())
            self.assertIn("Personal note", markdown_path.read_text(encoding="utf-8"))
            report = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(report["selected_record_count"], 1)
            self.assertEqual(
                report["selected_citations"][0]["user_uncertainty"], "Verify source"
            )

    def test_report_write_error_is_returned_to_user(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-agent-test-", dir=WORKSPACE
        ) as directory:
            missing_parent = Path(directory) / "missing" / "report.md"
            output = io.StringIO()
            status = main(
                [
                    "--offline",
                    "--markdown-output",
                    str(missing_parent),
                    "--json-output",
                    str(Path(directory) / "report.json"),
                ],
                input_stream=io.StringIO("q\n"),
                output_stream=output,
            )
        self.assertEqual(status, 1)
        self.assertIn("Could not persist reports:", output.getvalue())

    def test_same_report_path_is_rejected(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-agent-test-", dir=WORKSPACE
        ) as directory:
            report_path = Path(directory) / "report.out"
            output = io.StringIO()
            status = main(
                [
                    "--offline",
                    "--markdown-output",
                    str(report_path),
                    "--json-output",
                    str(report_path),
                ],
                input_stream=io.StringIO("q\n"),
                output_stream=output,
            )
        self.assertEqual(status, 1)
        self.assertIn("paths must be different", output.getvalue())
        self.assertFalse(report_path.exists())

    def test_existing_reports_are_refused_without_modifying_either(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-agent-test-", dir=WORKSPACE
        ) as directory:
            markdown_path = Path(directory) / "report.md"
            json_path = Path(directory) / "report.json"
            markdown_path.write_text("existing markdown", encoding="utf-8")
            json_path.write_text("existing json", encoding="utf-8")
            with self.assertRaisesRegex(ReportPersistenceError, "Refusing to overwrite"):
                write_reports(
                    FIXTURE_RESULT,
                    [],
                    markdown_path,
                    json_path,
                )
            self.assertEqual(
                markdown_path.read_text(encoding="utf-8"), "existing markdown"
            )
            self.assertEqual(json_path.read_text(encoding="utf-8"), "existing json")

    def test_staging_write_failure_leaves_no_reports_or_temporary_files(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-agent-test-", dir=WORKSPACE
        ) as directory:
            folder = Path(directory)
            markdown_path = folder / "report.md"
            json_path = folder / "report.json"
            with patch("literature_agent.reports.os.fsync", side_effect=OSError("disk")):
                with self.assertRaisesRegex(ReportPersistenceError, "Could not stage"):
                    write_reports(FIXTURE_RESULT, [], markdown_path, json_path)
            self.assertFalse(markdown_path.exists())
            self.assertFalse(json_path.exists())
            self.assertEqual(list(folder.iterdir()), [])

    def test_second_publish_failure_rolls_back_first_report(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-agent-test-", dir=WORKSPACE
        ) as directory:
            folder = Path(directory)
            markdown_path = folder / "report.md"
            json_path = folder / "report.json"
            original_link = os.link
            calls = 0

            def fail_second_link(source, destination):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("simulated publish failure")
                return original_link(source, destination)

            with patch(
                "literature_agent.reports.os.link", side_effect=fail_second_link
            ):
                with self.assertRaisesRegex(
                    ReportPersistenceError, "Could not publish report set"
                ):
                    write_reports(FIXTURE_RESULT, [], markdown_path, json_path)
            self.assertFalse(markdown_path.exists())
            self.assertFalse(json_path.exists())
            self.assertEqual(list(folder.iterdir()), [])

    def test_overwrite_commit_failure_restores_both_originals(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-agent-test-", dir=WORKSPACE
        ) as directory:
            folder = Path(directory)
            markdown_path = folder / "report.md"
            json_path = folder / "report.json"
            markdown_path.write_text("original markdown", encoding="utf-8")
            json_path.write_text("original json", encoding="utf-8")
            original_replace = os.replace
            calls = 0

            def fail_second_publish(source, destination):
                nonlocal calls
                calls += 1
                if calls == 4:
                    raise OSError("simulated second replacement failure")
                return original_replace(source, destination)

            with patch(
                "literature_agent.reports.os.replace",
                side_effect=fail_second_publish,
            ):
                with self.assertRaisesRegex(
                    ReportPersistenceError, "Could not publish report set"
                ):
                    write_reports(
                        FIXTURE_RESULT,
                        [],
                        markdown_path,
                        json_path,
                        overwrite=True,
                    )
            self.assertEqual(
                markdown_path.read_text(encoding="utf-8"), "original markdown"
            )
            self.assertEqual(json_path.read_text(encoding="utf-8"), "original json")
            self.assertEqual(
                sorted(path.name for path in folder.iterdir()),
                ["report.json", "report.md"],
            )

    def test_cli_requires_explicit_overwrite_and_replaces_as_a_pair(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-agent-test-", dir=WORKSPACE
        ) as directory:
            folder = Path(directory)
            markdown_path = folder / "report.md"
            json_path = folder / "report.json"
            markdown_path.write_text("keep this markdown", encoding="utf-8")
            json_path.write_text("keep this json", encoding="utf-8")
            output = io.StringIO()
            status = main(
                [
                    "--offline",
                    "--markdown-output",
                    str(markdown_path),
                    "--json-output",
                    str(json_path),
                ],
                input_stream=io.StringIO("q\n"),
                output_stream=output,
            )
            self.assertEqual(status, 1)
            self.assertEqual(markdown_path.read_text(encoding="utf-8"), "keep this markdown")
            self.assertEqual(json_path.read_text(encoding="utf-8"), "keep this json")
            self.assertIn("--overwrite", output.getvalue())

            output = io.StringIO()
            status = main(
                [
                    "--offline",
                    "--markdown-output",
                    str(markdown_path),
                    "--json-output",
                    str(json_path),
                    "--overwrite",
                ],
                input_stream=io.StringIO("q\n"),
                output_stream=output,
            )
            self.assertEqual(status, 0)
            self.assertIn("# Literature research report", markdown_path.read_text(encoding="utf-8"))
            self.assertTrue(json.loads(json_path.read_text(encoding="utf-8")))

    def test_legacy_cli_also_refuses_existing_file_without_overwrite(self):
        with tempfile.TemporaryDirectory(
            prefix=".literature-agent-test-", dir=WORKSPACE
        ) as directory:
            report_path = Path(directory) / "notes.md"
            report_path.write_text("user content", encoding="utf-8")
            output = io.StringIO()
            status = legacy_main(
                ["--offline", "--output", str(report_path)],
                input_stream=io.StringIO("q\n"),
                output_stream=output,
            )
            self.assertEqual(status, 1)
            self.assertEqual(report_path.read_text(encoding="utf-8"), "user content")
            self.assertIn("--overwrite", output.getvalue())


class MockedProviderTests(unittest.TestCase):
    def test_mocked_pubmed_search_records_exact_source_urls(self):
        search_payload = {"esearchresult": {"idlist": ["9876"]}}
        summary_payload = {
            "result": {
                "9876": {
                    "title": "Fixture response title",
                    "authors": [{"name": "Author A"}],
                    "fulljournalname": "Journal",
                    "pubdate": "2025",
                }
            }
        }
        with patch(
            "urllib.request.urlopen",
            side_effect=[json_response(search_payload), json_response(summary_payload)],
        ) as open_url:
            result = PubMedClient(minimum_interval=0).search("test query", limit=2)
        self.assertEqual(result.citations[0].pmid, "9876")
        self.assertEqual(result.citations[0].title, "Fixture response title")
        self.assertEqual(len(result.source_urls), 2)
        self.assertEqual(open_url.call_count, 2)
        self.assertIn("term=test+query", open_url.call_args_list[0].args[0].full_url)

    def test_http_server_error_exhaustion_is_clear(self):
        error = urllib.error.HTTPError(
            "https://example.test", 503, "Unavailable", {}, None
        )
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(PubMedError, "HTTP 503"):
                PubMedClient(
                    max_retries=0, minimum_interval=0, sleep=lambda _: None
                ).search("test")

    def test_invalid_search_payload_is_rejected(self):
        with patch(
            "urllib.request.urlopen",
            return_value=json_response({"esearchresult": {"idlist": [123]}}),
        ):
            with self.assertRaisesRegex(PubMedError, "invalid ID list"):
                PubMedClient(minimum_interval=0).search("test")


if __name__ == "__main__":
    unittest.main()
