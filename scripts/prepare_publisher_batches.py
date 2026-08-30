from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from publisher_pdf_downloader import PublisherJob, article_url, load_manifest


PUBLISHER_ORDER = ("elsevier", "ieee", "acm")


def split_jobs(jobs: list[PublisherJob]) -> dict[str, list[tuple[int, PublisherJob]]]:
    groups = {publisher: [] for publisher in PUBLISHER_ORDER}
    for number, job in enumerate(jobs, 1):
        groups[job.publisher].append((number, job))
    return groups


def elsevier_row(number: int, job: PublisherJob) -> dict[str, Any]:
    if not job.doi:
        raise ValueError(
            f"Elsevier job {number} ({job.title!r}) needs a 10.1016 DOI before browser launch"
        )
    target = job.url or article_url(job) or f"https://doi.org/{job.doi}"
    return {
        "number": number,
        "doi": job.doi,
        "title": job.title,
        "note": target,
        "target_filename": job.filename,
        "expected_text": job.expected_text,
    }


def prepare_batches(manifest: Path, out_dir: Path) -> dict[str, Any]:
    jobs = load_manifest(manifest)
    groups = split_jobs(jobs)
    out_dir.mkdir(parents=True, exist_ok=True)
    plan: dict[str, Any] = {
        "source_manifest": str(manifest.resolve()),
        "processing_order": [],
        "total_jobs": len(jobs),
        "publishers": {},
    }

    elsevier = groups["elsevier"]
    if elsevier:
        path = out_dir / "elsevier.csv"
        rows = [elsevier_row(number, job) for number, job in elsevier]
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        finalize_path = out_dir / "elsevier.json"
        finalize_records = []
        for number, job in elsevier:
            record = asdict(job)
            record["original_number"] = number
            finalize_records.append(record)
        finalize_path.write_text(
            json.dumps(finalize_records, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        plan["processing_order"].append("elsevier")
        plan["publishers"]["elsevier"] = {
            "count": len(rows),
            "input": str(path.resolve()),
            "finalize_manifest": str(finalize_path.resolve()),
            "route": "sciencedirect_live_session_fetcher_edge_devtools_serial",
        }

    for publisher in ("ieee", "acm"):
        items = groups[publisher]
        if not items:
            continue
        path = out_dir / f"{publisher}.json"
        records = []
        for number, job in items:
            record = asdict(job)
            record["original_number"] = number
            records.append(record)
        path.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        plan["processing_order"].append(publisher)
        plan["publishers"][publisher] = {
            "count": len(records),
            "input": str(path.resolve()),
            "route": "ieee_parallel_downloader" if publisher == "ieee" else "acm_official_browser",
        }

    plan_path = out_dir / "routing_plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    plan["routing_plan"] = str(plan_path.resolve())
    return plan


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Split a publisher manifest into the required Elsevier, IEEE, and ACM routes"
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    plan = prepare_batches(args.manifest.resolve(), args.out_dir.resolve())
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
