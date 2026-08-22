---
name: ieee-xplore-downloader
description: Download IEEE Xplore papers to local PDF files using the user's authorized institutional Chrome session. Use for requested IEEE Xplore searches, batches, resumable downloads, and verification; do not use to bypass access controls.
---

# IEEE Xplore downloader

Run `scripts/ieee_parallel_downloader.py` from this skill's directory. Downloads occur only through Chrome's authenticated IEEE Xplore session; never read, export, print, or alter browser credentials or cookies.

## Before downloading

- Use the workspace's designated Python runtime. Install `requirements.txt` when `selenium` or `pypdf` is missing.
- Create a JSON manifest containing `title`, `arnumber`, `filename`, and a short robust `expected_text` fragment. Prefer an IEEE document number from an official IEEE Xplore URL or DOI redirect.
- Give every batch an isolated output directory and state file. Preserve existing output and state so interrupted batches can resume.
- Start a visible Chrome flow with a dedicated local profile, `--parallelism 1` to `3`, a bounded timeout, and at most one retry. Use a local proxy only when it is needed for normal network connectivity; it is not an access-control workaround.

## Authorization and transient pages

- The program checks for the IEEE `Access provided by` banner before dispatching. If it displays `Institutional Sign In` or public-only access, clearly ask the user to complete institutional login in the visible Chrome window, then let the program continue automatically.
- Do not ask the user to log in merely because an AWS WAF page or empty transient page appears. Report a transient network/verification condition and wait or retry within configured bounds. Do not bypass WAF or access restrictions.

## Completion criteria

- Monitor `batch.state.json`; treat `verified` only as a preliminary result.
- Independently run `ieee_download_finalize.validate_pdf` for every output using its manifest `expected_text`. Require a nonempty PDF, positive page count, parsable structure, and title-text match.
- If extraction inserts typography-dependent spacing into a word, inspect the downloaded PDF before retrying. Narrow the expected title fragment only when the PDF is confirmed to be the requested document; do not redownload a confirmed file solely because of an extraction artifact.
- Report the output folder, verified count, failures/retries, and any state that requires user action.
