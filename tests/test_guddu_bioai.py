import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import guddu_bioai as app

WORKSPACE = Path(__file__).resolve().parents[1]


def response(payload):
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


class PubMedClientTests(unittest.TestCase):
    def test_search_parses_metadata_and_records_provenance(self):
        search_payload = {"esearchresult": {"idlist": ["12345"]}}
        summary_payload = {
            "result": {
                "12345": {
                    "uid": "12345",
                    "title": "Metadata title",
                    "authors": [{"name": "Example A"}],
                    "fulljournalname": "Example Journal",
                    "pubdate": "2024",
                    "volume": "5",
                    "issue": "2",
                    "pages": "10-12",
                }
            }
        }
        with patch(
            "guddu_bioai.urllib.request.urlopen",
            side_effect=[response(search_payload), response(summary_payload)],
        ) as open_url:
            result = app.PubMedClient(minimum_interval=0).search("example", limit=3)

        self.assertEqual(len(result.citations), 1)
        citation = result.citations[0]
        self.assertEqual(citation.pmid, "12345")
        self.assertEqual(citation.title, "Metadata title")
        self.assertEqual(citation.authors, ("Example A",))
        self.assertEqual(citation.source_url, "https://pubmed.ncbi.nlm.nih.gov/12345/")
        self.assertEqual(len(result.source_urls), 2)
        self.assertIn("term=example", open_url.call_args_list[0].args[0].full_url)

    def test_timeout_is_retried_and_then_reported(self):
        with patch(
            "guddu_bioai.urllib.request.urlopen", side_effect=TimeoutError
        ) as open_url:
            with self.assertRaisesRegex(app.PubMedError, "timed out"):
                app.PubMedClient(
                    max_retries=1, minimum_interval=0, sleep=lambda _: None
                ).search("example")
        self.assertEqual(open_url.call_count, 2)

    def test_rate_limit_retries_then_reports_clear_error(self):
        error = urllib.error.HTTPError(
            "https://example.test", 429, "Too Many Requests", {"Retry-After": "0"}, None
        )
        with patch(
            "guddu_bioai.urllib.request.urlopen", side_effect=error
        ) as open_url:
            with self.assertRaisesRegex(app.PubMedError, "rate limit"):
                app.PubMedClient(
                    max_retries=1, minimum_interval=0, sleep=lambda _: None
                ).search("example")
        self.assertEqual(open_url.call_count, 2)

    def test_rate_limit_retry_can_succeed(self):
        error = urllib.error.HTTPError(
            "https://example.test", 429, "Too Many Requests", {"Retry-After": "0"}, None
        )
        with patch(
            "guddu_bioai.urllib.request.urlopen",
            side_effect=[error, response({"esearchresult": {"idlist": []}})],
        ) as open_url:
            result = app.PubMedClient(
                max_retries=1, minimum_interval=0, sleep=lambda _: None
            ).search("example")
        self.assertEqual(result.citations, ())
        self.assertEqual(len(result.source_urls), 1)
        self.assertEqual(open_url.call_count, 2)

    def test_malformed_json_is_reported(self):
        with patch(
            "guddu_bioai.urllib.request.urlopen",
            return_value=io.BytesIO(b"not json"),
        ):
            with self.assertRaisesRegex(app.PubMedError, "invalid JSON"):
                app.PubMedClient(minimum_interval=0).search("example")

    def test_blank_query_and_invalid_limit_are_rejected(self):
        client = app.PubMedClient(minimum_interval=0)
        for query, limit in (("  ", 1), ("valid", 0), ("valid", 101)):
            with self.subTest(query=query, limit=limit):
                with self.assertRaises(app.PubMedError):
                    client.search(query, limit)


class ExportAndCliTests(unittest.TestCase):
    def test_markdown_preserves_provenance_and_user_annotations(self):
        annotation = app.Annotation(app.SAMPLE_RESULT.citations[0], "Read later", "Verify")
        markdown = app.render_markdown(app.SAMPLE_RESULT, [annotation])
        self.assertIn("https://pubmed.ncbi.nlm.nih.gov/13054692/", markdown)
        self.assertIn("Bundled sample; no retrieval performed", markdown)
        self.assertIn("User note: Read later", markdown)
        self.assertIn("User-entered uncertainty / details to verify: Verify", markdown)
        self.assertIn("does not evaluate papers", markdown)

    def test_offline_cli_exports_selected_citation_without_network(self):
        with tempfile.TemporaryDirectory(dir=WORKSPACE) as directory:
            output_path = Path(directory) / "notes.md"
            user_input = io.StringIO("1\nA personal note\nOne detail to check\n")
            output = io.StringIO()
            with patch("guddu_bioai.urllib.request.urlopen") as open_url:
                status = app.main(
                    ["--offline", "--output", str(output_path)],
                    input_stream=user_input,
                    output_stream=output,
                )
            self.assertEqual(status, 0)
            open_url.assert_not_called()
            markdown = output_path.read_text(encoding="utf-8")
            self.assertIn("A personal note", markdown)
            self.assertIn("One detail to check", markdown)
            self.assertIn("PMID: [13054692]", markdown)

    def test_selection_reprompts_on_out_of_range_number(self):
        output = io.StringIO()
        selected = app.select_citations(
            app.SAMPLE_RESULT.citations,
            io.StringIO("2\n1\n"),
            output,
        )
        self.assertEqual([citation.pmid for citation in selected], ["13054692"])
        self.assertIn("Enter unique numbers", output.getvalue())


if __name__ == "__main__":
    unittest.main()
