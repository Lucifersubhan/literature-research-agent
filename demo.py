"""Run the standalone agent through an offline citation-and-report example."""

import io
import tempfile
from pathlib import Path

from literature_agent.cli import main


def run_demo() -> int:
    workspace = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(
        prefix=".literature-agent-demo-", dir=workspace
    ) as directory:
        markdown_path = Path(directory) / "demo-report.md"
        json_path = Path(directory) / "demo-report.json"
        audit_path = Path(directory) / "screening-audit.json"
        scripted_input = io.StringIO(
            "1\nExample note: revisit this citation.\n"
            "Example uncertainty: confirm the bibliographic details.\n"
        )
        status = main(
            [
                "--offline",
                "--markdown-output",
                str(markdown_path),
                "--json-output",
                str(json_path),
            ],
            input_stream=scripted_input,
        )
        if status == 0:
            print("\n--- Generated Markdown report ---\n")
            print(markdown_path.read_text(encoding="utf-8"))
            print("--- Generated JSON report ---")
            print(json_path.read_text(encoding="utf-8"))
            screening_status = main(
                [
                    "screen",
                    "--input-report",
                    str(json_path),
                    "--output",
                    str(audit_path),
                ],
                input_stream=io.StringIO(
                    "uncertain\nExample reason: confirm citation metadata manually.\n"
                ),
            )
            if screening_status != 0:
                return screening_status
            print("--- Generated human-screening audit ---")
            print(audit_path.read_text(encoding="utf-8"))
        return status


if __name__ == "__main__":
    raise SystemExit(run_demo())
