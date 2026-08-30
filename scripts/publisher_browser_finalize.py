"""Safely collect browser-downloaded publisher PDFs into a verified batch folder."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from ieee_download_finalize import validate_pdf
from publisher_pdf_downloader import PublisherJob, load_manifest


def atomic_copy_preserve_source(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with source.open("rb") as reader, temporary.open("xb") as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()


def candidate_pdfs(downloads_dir: Path, since_epoch: float | None) -> list[Path]:
    candidates: list[Path] = []
    for path in downloads_dir.glob("*.pdf"):
        try:
            if since_epoch is not None and path.stat().st_mtime < since_epoch:
                continue
        except OSError:
            continue
        candidates.append(path)
    return sorted(candidates, key=lambda path: path.stat().st_mtime_ns, reverse=True)


def match_candidate(job: PublisherJob, candidates: list[Path], claimed: set[Path]) -> tuple[Path, dict[str, Any]] | None:
    for candidate in candidates:
        if candidate in claimed:
            continue
        try:
            result = validate_pdf(candidate, job.expected_text)
        except Exception:
            continue
        if result.get("expected_text_match"):
            return candidate, result
    return None


def finalize_browser_batch(
    jobs: list[PublisherJob],
    downloads_dir: Path,
    output_dir: Path,
    since_epoch: float | None = None,
) -> dict[str, Any]:
    candidates = candidate_pdfs(downloads_dir, since_epoch)
    claimed: set[Path] = set()
    results: list[dict[str, Any]] = []
    for job in jobs:
        destination = output_dir / job.filename
        if destination.is_file():
            try:
                existing = validate_pdf(destination, job.expected_text)
            except Exception:
                pass
            else:
                if existing.get("expected_text_match"):
                    results.append(
                        {
                            "publisher": job.publisher,
                            "filename": job.filename,
                            "status": "already_verified",
                            "source": None,
                            "validation": existing,
                        }
                    )
                    continue
        matched = match_candidate(job, candidates, claimed)
        if matched is None:
            results.append(
                {
                    "publisher": job.publisher,
                    "filename": job.filename,
                    "status": "not_found",
                    "source": None,
                    "validation": None,
                }
            )
            continue
        source, preliminary = matched
        claimed.add(source)
        if destination.exists():
            backup = destination.with_name(
                f"{destination.name}.invalid.{int(time.time())}.{uuid.uuid4().hex[:8]}"
            )
            os.replace(destination, backup)
        atomic_copy_preserve_source(source, destination)
        final = validate_pdf(destination, job.expected_text)
        results.append(
            {
                "publisher": job.publisher,
                "filename": job.filename,
                "status": "verified",
                "source": str(source),
                "validation": final,
                "preliminary_validation": preliminary,
            }
        )
    return {
        "output_dir": str(output_dir),
        "verified": sum(item["status"] in {"verified", "already_verified"} for item in results),
        "total": len(jobs),
        "results": results,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Collect and validate PDFs downloaded by the browser")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--downloads-dir", type=Path, default=Path.home() / "Downloads")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--since-epoch",
        type=float,
        default=None,
        help="Ignore browser downloads older than this Unix timestamp.",
    )
    parser.add_argument("--result", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = finalize_browser_batch(
        load_manifest(args.manifest.resolve()),
        args.downloads_dir.resolve(),
        args.output_dir.resolve(),
        args.since_epoch,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.result:
        args.result.resolve().parent.mkdir(parents=True, exist_ok=True)
        args.result.resolve().write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["verified"] == report["total"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
