from __future__ import annotations

import csv
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import publisher_pdf_downloader as multi
import prepare_publisher_batches as prepare


class PublisherManifestTests(unittest.TestCase):
    def test_mixed_manifest_accepts_all_three_publishers(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            manifest = Path(temp) / "papers.json"
            manifest.write_text(
                json.dumps(
                    [
                        {"publisher": "ieee", "title": "IEEE Paper", "arnumber": "123"},
                        {
                            "publisher": "elsevier",
                            "title": "Elsevier Paper",
                            "doi": "https://doi.org/10.1016/j.cose.2024.103000",
                        },
                        {"publisher": "acm", "title": "ACM Paper", "doi": "10.1145/123.456"},
                    ]
                ),
                encoding="utf-8",
            )
            jobs = multi.load_manifest(manifest)
        self.assertEqual([job.publisher for job in jobs], ["ieee", "elsevier", "acm"])
        self.assertEqual(jobs[1].doi, "10.1016/j.cose.2024.103000")

    def test_provider_specific_identifiers_are_enforced(self) -> None:
        with self.assertRaisesRegex(ValueError, "10.1145"):
            multi.PublisherJob.from_mapping(
                {"publisher": "acm", "title": "Wrong DOI", "doi": "10.1016/j.test.1"}
            )
        with self.assertRaisesRegex(ValueError, "arnumber"):
            multi.PublisherJob.from_mapping(
                {"publisher": "elsevier", "title": "Wrong ID", "arnumber": "123"}
            )

    def test_duplicate_output_filenames_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            manifest = Path(temp) / "papers.json"
            manifest.write_text(
                json.dumps(
                    [
                        {"publisher": "ieee", "title": "One", "filename": "same.pdf"},
                        {"publisher": "acm", "title": "Two", "filename": "SAME.pdf"},
                    ]
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "duplicate"):
                multi.load_manifest(manifest)

    def test_elsevier_jobs_are_grouped_before_other_publishers(self) -> None:
        jobs = [
            multi.PublisherJob.from_mapping({"publisher": "ieee", "title": "IEEE"}),
            multi.PublisherJob.from_mapping({"publisher": "elsevier", "title": "Elsevier One"}),
            multi.PublisherJob.from_mapping({"publisher": "acm", "title": "ACM"}),
            multi.PublisherJob.from_mapping({"publisher": "elsevier", "title": "Elsevier Two"}),
        ]
        ordered = multi.prioritize_elsevier_jobs(jobs)
        self.assertEqual(
            [job.title for job in ordered],
            ["Elsevier One", "Elsevier Two", "IEEE", "ACM"],
        )

    def test_title_resolution_leaves_elsevier_immediately_before_download_phase(self) -> None:
        jobs = [
            multi.PublisherJob.from_mapping({"publisher": "elsevier", "title": "Elsevier One"}),
            multi.PublisherJob.from_mapping({"publisher": "ieee", "title": "IEEE"}),
            multi.PublisherJob.from_mapping({"publisher": "acm", "title": "ACM"}),
            multi.PublisherJob.from_mapping({"publisher": "elsevier", "title": "Elsevier Two"}),
        ]
        ordered = multi.resolution_order_for_session_efficiency(jobs)
        self.assertEqual(
            [job.title for job in ordered],
            ["IEEE", "ACM", "Elsevier One", "Elsevier Two"],
        )

    def test_elsevier_retry_stays_inside_group(self) -> None:
        first = multi.PublisherJob.from_mapping({"publisher": "elsevier", "title": "First"})
        retry = multi.PublisherJob.from_mapping({"publisher": "elsevier", "title": "Retry"})
        ieee = multi.PublisherJob.from_mapping({"publisher": "ieee", "title": "IEEE"})
        queued = [(first, 0), (ieee, 0)]
        multi.enqueue_retry(queued, retry, 1)
        self.assertEqual([job.title for job, _ in queued], ["First", "Retry", "IEEE"])

    def test_mixed_manifest_is_split_into_mandatory_routes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest = root / "papers.json"
            manifest.write_text(
                json.dumps(
                    [
                        {"publisher": "ieee", "title": "IEEE", "arnumber": "123"},
                        {
                            "publisher": "elsevier",
                            "title": "Elsevier",
                            "doi": "10.1016/j.test.2026.1",
                        },
                        {"publisher": "acm", "title": "ACM", "doi": "10.1145/123.456"},
                    ]
                ),
                encoding="utf-8",
            )
            plan = prepare.prepare_batches(manifest, root / "routes")
            with (root / "routes" / "elsevier.csv").open(encoding="utf-8-sig") as stream:
                elsevier_rows = list(csv.DictReader(stream))
            elsevier_manifest = json.loads(
                (root / "routes" / "elsevier.json").read_text(encoding="utf-8")
            )
        self.assertEqual(plan["processing_order"], ["elsevier", "ieee", "acm"])
        self.assertEqual(elsevier_rows[0]["number"], "2")
        self.assertEqual(elsevier_manifest[0]["original_number"], 2)
        self.assertEqual(elsevier_manifest[0]["filename"], "Elsevier.pdf")
        self.assertEqual(
            plan["publishers"]["elsevier"]["route"],
            "sciencedirect_live_session_fetcher_edge_devtools_serial",
        )


class PublisherUrlTests(unittest.TestCase):
    def test_only_official_article_urls_are_allowed(self) -> None:
        self.assertTrue(
            multi.is_allowed_article_url(
                "elsevier", "https://www.sciencedirect.com/science/article/pii/S0167404824000012"
            )
        )
        self.assertTrue(multi.is_allowed_article_url("acm", "https://dl.acm.org/doi/10.1145/123.456"))
        self.assertFalse(
            multi.is_allowed_article_url("acm", "https://evil.example/doi/10.1145/123.456")
        )
        self.assertFalse(
            multi.is_allowed_article_url(
                "elsevier", "https://www.sciencedirect.com.evil.example/science/article/pii/ABC"
            )
        )

    def test_only_official_pdf_routes_are_allowed(self) -> None:
        self.assertTrue(
            multi.is_allowed_pdf_url(
                "elsevier", "https://www.sciencedirect.com/science/article/pii/S123/pdf?download=true"
            )
        )
        self.assertTrue(multi.is_allowed_pdf_url("acm", "https://dl.acm.org/doi/pdf/10.1145/123.456"))
        self.assertFalse(multi.is_allowed_pdf_url("acm", "https://dl.acm.org/doi/10.1145/123.456"))

    def test_known_identifiers_build_article_urls(self) -> None:
        elsevier = multi.PublisherJob.from_mapping(
            {"publisher": "elsevier", "title": "Paper", "pii": "S0167404824000012"}
        )
        acm = multi.PublisherJob.from_mapping(
            {"publisher": "acm", "title": "Paper", "doi": "10.1145/123.456"}
        )
        self.assertIn("/pii/S0167404824000012", multi.article_url(elsevier))
        self.assertEqual(multi.article_url(acm), "https://dl.acm.org/doi/10.1145/123.456")

    def test_pdf_url_derivation_is_limited_to_official_landing_urls(self) -> None:
        self.assertEqual(
            multi.derive_pdf_url(
                "elsevier", "https://www.sciencedirect.com/science/article/pii/S123"
            ),
            "https://www.sciencedirect.com/science/article/pii/S123/pdf",
        )
        self.assertEqual(
            multi.derive_pdf_url("acm", "https://dl.acm.org/doi/10.1145/123.456"),
            "https://dl.acm.org/doi/pdf/10.1145/123.456",
        )
        self.assertIsNone(multi.derive_pdf_url("acm", "https://evil.example/doi/10.1145/123.456"))


class AuthorizationTests(unittest.TestCase):
    class Driver:
        current_url = "https://dl.acm.org/doi/10.1145/123.456"

        def __init__(self, text: str, pdf: str | None = None) -> None:
            self.text = text
            self.pdf = pdf

        def execute_script(self, script: str, *_args):
            if "document.body ?" in script:
                return self.text
            return self.pdf

    def test_existing_pdf_control_is_authorized_without_prompt(self) -> None:
        driver = self.Driver("ACM Digital Library", "https://dl.acm.org/doi/pdf/10.1145/123.456")
        self.assertEqual(multi.authorization_status(driver, "acm"), "authorized")
        with patch("builtins.print") as output:
            result = multi.wait_for_manual_access(driver, "acm", timeout=0.01)
        self.assertEqual(result, "reused_existing_or_network_session")
        output.assert_not_called()

    def test_explicit_missing_access_triggers_manual_login_gate(self) -> None:
        driver = self.Driver("You do not have access. Access through your institution.")
        with patch.object(multi, "authorization_status", side_effect=["login_required", "authorized"]), patch(
            "builtins.print"
        ) as output:
            self.assertEqual(multi.wait_for_manual_access(driver, "acm", timeout=1), "manual_login_confirmed")
        output.assert_called_once()

    def test_transient_page_is_not_misreported_as_login_required(self) -> None:
        driver = self.Driver("Checking your browser. Verify you are human.")
        self.assertEqual(multi.authorization_status(driver, "acm"), "transient")

    def test_robot_challenge_is_a_transient_verification_not_login(self) -> None:
        driver = self.Driver("Are you a robot? Complete the CAPTCHA challenge below.")
        self.assertEqual(multi.authorization_status(driver, "elsevier"), "transient")

    def test_non_ieee_download_uses_real_official_link_click(self) -> None:
        class Switch:
            def window(self, _handle: str) -> None:
                return None

        class Anchor:
            def get_attribute(self, _name: str) -> str:
                return "https://dl.acm.org/doi/pdf/10.1145/123.456"

            def click(self) -> None:
                return None

        class ClickDriver:
            current_window_handle = "original"
            current_url = "https://dl.acm.org/doi/10.1145/123.456"
            window_handles = ["original", "download"]
            switch_to = Switch()

            def execute_script(self, script: str, *_args):
                if "window.open" in script:
                    return None
                return None

            def find_elements(self, *_args):
                return [Anchor()]

            def execute_cdp_cmd(self, *_args):
                return None

        job = multi.PublisherJob.from_mapping(
            {"publisher": "acm", "title": "Paper", "doi": "10.1145/123.456"}
        )
        with patch.object(multi, "navigate_with_retry"), patch.object(
            multi, "wait_for_manual_access", return_value="reused_existing_or_network_session"
        ), patch.object(
            multi, "discover_pdf_url", return_value="https://dl.acm.org/doi/pdf/10.1145/123.456"
        ), patch.object(multi, "fetch_ieee_pdf") as fetch, patch.object(
            multi, "click_pdf_viewer_download_button", return_value=True
        ), patch("selenium.webdriver.ActionChains") as actions:
            actions.return_value.move_to_element.return_value.pause.return_value.click.return_value.perform.return_value = None
            handles, _ = multi.trigger_download(ClickDriver(), job, Path("D:/tmp/acm"))
        self.assertEqual(handles, ["download"])
        fetch.assert_not_called()

    def test_acm_reader_hop_clicks_epdf_then_terminal_pdf(self) -> None:
        with patch.object(multi, "click_official_pdf_link", return_value=True) as click, patch.object(
            multi, "discover_pdf_url", return_value="https://dl.acm.org/doi/pdf/10.1145/123.456?download=true"
        ), patch.object(multi, "click_pdf_viewer_download_button", return_value=True) as viewer:
            multi.dispatch_click_download(
                object(), "acm", "https://dl.acm.org/doi/epdf/10.1145/123.456"
            )
        self.assertEqual(click.call_count, 2)
        self.assertIn("/doi/pdf/", click.call_args_list[1].args[2])
        viewer.assert_called_once()


class StateTests(unittest.TestCase):
    def test_fallback_mirror_accepts_only_new_title_matching_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fallback, staging = root / "Downloads", root / "stage"
            fallback.mkdir()
            wrong = fallback / "wrong.pdf"
            right = fallback / "doi.pdf"
            wrong.write_bytes(b"wrong")
            right.write_bytes(b"right")
            started_ns = min(wrong.stat().st_mtime_ns, right.stat().st_mtime_ns)
            job = multi.PublisherJob.from_mapping({"publisher": "acm", "title": "Right Paper"})

            def validate(path: Path, _expected: str):
                return {"expected_text_match": path.name == "doi.pdf"}

            with patch.object(multi, "validate_pdf", side_effect=validate), patch.object(
                multi.time, "monotonic", side_effect=[0, 0, 2, 2, 3, 3, 4, 4]
            ):
                multi.mirror_fallback_download(job, fallback, staging, started_ns, threading.Event())
            copies = list(staging.glob("*.pdf"))
            self.assertEqual(len(copies), 1)
            self.assertEqual(copies[0].read_bytes(), b"right")

    def test_resolved_url_is_reused_on_resume(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            job = multi.PublisherJob.from_mapping({"publisher": "acm", "title": "Paper"})
            store = multi.StateStore(root / "state.json", [job])
            store.update("Paper.pdf", "pending", url="https://dl.acm.org/doi/10.1145/123.456")
            self.assertEqual(store.pending_jobs(root)[0].url, "https://dl.acm.org/doi/10.1145/123.456")

    def test_parallelism_is_bounded_before_browser_launch(self) -> None:
        job = multi.PublisherJob.from_mapping({"publisher": "ieee", "title": "Paper", "arnumber": "1"})
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaisesRegex(ValueError, "parallelism"):
                multi.run_batch([job], root, root / "state.json", root / "stage", root / "profile", parallelism=4)

    def test_generic_selenium_batch_refuses_elsevier_before_browser_launch(self) -> None:
        job = multi.PublisherJob.from_mapping(
            {"publisher": "elsevier", "title": "Paper", "doi": "10.1016/j.test.2026.1"}
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaisesRegex(ValueError, "ScienceDirect Live Session Fetcher"):
                multi.run_batch([job], root, root / "state.json", root / "stage", root / "profile")


if __name__ == "__main__":
    unittest.main()
