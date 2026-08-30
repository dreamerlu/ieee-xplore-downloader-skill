from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import publisher_browser_finalize as finalize
from publisher_pdf_downloader import PublisherJob


class BrowserFinalizeTests(unittest.TestCase):
    def test_matches_by_pdf_content_and_preserves_browser_source(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            downloads, output = root / "Downloads", root / "output"
            downloads.mkdir()
            wrong, right = downloads / "wrong.pdf", downloads / "doi.pdf"
            wrong.write_bytes(b"wrong")
            right.write_bytes(b"right")
            job = PublisherJob.from_mapping(
                {"publisher": "acm", "title": "Right Paper", "filename": "right-paper.pdf"}
            )

            def validate(path: Path, _expected: str):
                content = path.read_bytes()
                return {"expected_text_match": content == b"right", "pages": 1}

            with patch.object(finalize, "validate_pdf", side_effect=validate):
                report = finalize.finalize_browser_batch([job], downloads, output)
            self.assertEqual(report["verified"], 1)
            self.assertEqual((output / "right-paper.pdf").read_bytes(), b"right")
            self.assertTrue(right.exists())

    def test_since_epoch_excludes_older_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old = root / "old.pdf"
            old.write_bytes(b"old")
            self.assertEqual(finalize.candidate_pdfs(root, old.stat().st_mtime + 1), [])


if __name__ == "__main__":
    unittest.main()
