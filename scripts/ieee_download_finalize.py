from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from pypdf import PdfReader


def normalized(text: str) -> str:
    text = text.translate(str.maketrans({"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"}))
    text = re.sub(r"\b([A-Z])\s+([A-Z]{2,}[a-z]?)\b", r"\1\2", text)
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_pdf(path: Path, expected_text: str = "") -> dict[str, object]:
    with path.open("rb") as stream:
        header = stream.read(8)
    if not header.startswith(b"%PDF-"):
        raise ValueError(f"Not a PDF file: {path}")

    reader = PdfReader(str(path))
    if reader.is_encrypted and reader.decrypt("") == 0:
        raise ValueError(f"Encrypted PDF cannot be validated: {path}")
    if not reader.pages:
        raise ValueError(f"PDF has no pages: {path}")

    scanned_parts: list[str] = []
    for page in reader.pages[: min(3, len(reader.pages))]:
        try:
            scanned_parts.append(page.extract_text() or "")
        except Exception:
            scanned_parts.append("")
    scanned_text = " ".join(scanned_parts)
    expected = normalized(expected_text)
    haystack = normalized(scanned_text)
    title_match = not expected or expected in haystack

    return {
        "path": str(path.resolve()),
        "bytes": path.stat().st_size,
        "pages": len(reader.pages),
        "pdf_version": header.decode("latin-1"),
        "encrypted": reader.is_encrypted,
        "expected_text_match": title_match,
        "sha256": sha256(path),
    }


def fingerprint(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def snapshot(downloads: Path) -> dict[str, tuple[int, int]]:
    return {
        path.name: fingerprint(path)
        for path in downloads.iterdir()
        if path.is_file()
    }


def wait_for_pdf(
    downloads: Path,
    baseline: dict[str, tuple[int, int]],
    timeout: float,
    expected_text: str,
) -> Path:
    deadline = time.time() + timeout
    observed: dict[Path, tuple[tuple[int, int], float]] = {}
    partial_suffixes = {".crdownload", ".part", ".download", ".tmp"}

    while time.time() < deadline:
        files = [path for path in downloads.iterdir() if path.is_file()]
        changed = [
            path
            for path in files
            if baseline.get(path.name) != fingerprint(path)
        ]
        partials = [p for p in changed if p.suffix.lower() in partial_suffixes]
        candidates = [p for p in changed if p.suffix.lower() == ".pdf"]
        stable: list[Path] = []

        now = time.time()
        for candidate in candidates:
            current = fingerprint(candidate)
            previous = observed.get(candidate)
            if previous is None or previous[0] != current:
                observed[candidate] = (current, now)
                continue
            unchanged_for = now - previous[1]
            age = now - candidate.stat().st_mtime
            if current[0] > 0 and unchanged_for >= 2 and age >= 2:
                stable.append(candidate)

        if stable:
            matching: list[Path] = []
            for candidate in stable:
                try:
                    result = validate_pdf(candidate, expected_text)
                except Exception:
                    continue
                if result["expected_text_match"]:
                    matching.append(candidate)

            if len(matching) == 1:
                return matching[0]
            if len(matching) > 1:
                digests = {sha256(path) for path in matching}
                if len(digests) == 1:
                    return max(matching, key=lambda path: path.stat().st_mtime_ns)
                raise RuntimeError(
                    f"Ambiguous completed downloads: {[p.name for p in matching]}"
                )
            if not expected_text and len(stable) > 1:
                raise RuntimeError(
                    f"Ambiguous completed downloads: {[p.name for p in stable]}"
                )

        # A browser may rename the partial file when it completes, so the
        # presence of a changed partial is informational rather than blocking.
        _ = partials

        time.sleep(1)

    raise TimeoutError(f"No completed PDF appeared in {downloads} within {timeout}s")


def atomic_copy_then_remove(source: Path, destination: Path) -> None:
    temporary = destination.with_name(
        f".{destination.name}.{os.getpid()}.{time.time_ns()}.tmp"
    )
    source_digest = sha256(source)
    try:
        with source.open("rb") as input_stream, temporary.open("xb") as output_stream:
            shutil.copyfileobj(input_stream, output_stream, length=1024 * 1024)
            output_stream.flush()
            os.fsync(output_stream.fileno())
        if sha256(temporary) != source_digest:
            raise OSError("Copied PDF differs from the validated source")
        os.link(temporary, destination)
        temporary.unlink()
        source.unlink()
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Wait for an IEEE PDF download, validate it, and archive it."
    )
    parser.add_argument("--downloads", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--filename", required=True)
    parser.add_argument("--expected-text", default="")
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="Finalize a known completed PDF instead of waiting for a new download.",
    )
    parser.add_argument("--timeout", type=float, default=900)
    args = parser.parse_args()

    downloads = args.downloads.resolve()
    output_dir = args.output_dir.resolve()
    if not downloads.is_dir():
        raise FileNotFoundError(f"Download directory does not exist: {downloads}")
    output_dir.mkdir(parents=True, exist_ok=True)

    filename = Path(args.filename).name
    if not filename.lower().endswith(".pdf"):
        filename += ".pdf"
    destination = output_dir / filename
    if destination.exists():
        raise FileExistsError(f"Destination already exists: {destination}")

    if args.source is not None:
        source = args.source.resolve()
        if not source.is_file():
            raise FileNotFoundError(f"Source PDF does not exist: {source}")
    else:
        baseline = snapshot(downloads)
        source = wait_for_pdf(downloads, baseline, args.timeout, args.expected_text)
    result = validate_pdf(source, args.expected_text)
    if args.expected_text and not result["expected_text_match"]:
        raise ValueError(
            f"Downloaded PDF did not contain expected text: {args.expected_text!r}"
        )

    atomic_copy_then_remove(source, destination)
    result = validate_pdf(destination, args.expected_text)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
