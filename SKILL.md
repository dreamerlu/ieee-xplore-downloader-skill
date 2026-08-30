---
name: ieee-acm-elsevier-downloader
description: Download authorized IEEE Xplore, ACM Digital Library, and Elsevier ScienceDirect papers to verified local PDFs. Use for title, DOI, or URL searches; single-publisher or mixed batches; resumable downloads; and browser-assisted publisher access. Never bypass access controls.
---

# IEEE, ACM, and Elsevier paper downloader

All publisher access stays inside the user's visible browser session; never inspect, export, print, or persist cookies, credentials, or tokens.

On Windows, read [references/strict-windows-workflow.md](references/strict-windows-workflow.md) completely before preparing a publisher batch or launching a browser. Its route selection is required, not an optional fallback.

## Route by publisher

- For IEEE, prefer `scripts/ieee_parallel_downloader.py`. It supports document-number/title resolution, bounded parallelism, resumable state, and institutional-access detection.
- For Elsevier, always use `ScienceDirect Live Session Fetcher`: a dedicated Edge DevTools session that reads the target PII and short-lived signed PDF from the authorized page, runs a one-row probe, downloads the remaining Elsevier rows serially in the same session, and validates every title. This is the primary route, not a fallback after Selenium or manual Edge control fails.
- For mixed IEEE/ACM/Elsevier manifests, first run `scripts/prepare_publisher_batches.py`. It creates publisher-specific inputs and an explicit routing plan. Never send Elsevier rows to `scripts/publisher_pdf_downloader.py`; that generic Selenium route is limited to IEEE/ACM compatibility work.
- For ACM, follow the official article page through `PDF/eReader` and `Download PDF`. If Chrome saves natively, run `scripts/publisher_browser_finalize.py` to content-match, copy, and independently verify the new browser downloads.

## Mixed-publisher scheduling

- When a task contains IEEE, ACM, and Elsevier papers, partition the manifest by publisher before dispatch. Process every pending Elsevier paper as one contiguous phase in the same visible browser profile; do not interleave IEEE or ACM page navigation inside that phase.
- Prefer running the Elsevier phase first. If an authorized ScienceDirect session is already open, continue that phase immediately instead of restarting the browser. Preserve the user's numbering and requested output order in filenames and reports even when processing order changes.
- Resolve title-only IEEE and ACM entries before entering the Elsevier phase. Resolve title-only ScienceDirect entries last so the browser remains on ScienceDirect when the contiguous Elsevier download phase begins.
- Run Elsevier serially with `5` to `8` seconds between items. Ask for a visible human verification only when ScienceDirect actually presents one, then keep the same browser window and PDF session open until all Elsevier items and their single allowed retries finish.
- Retry only failed Elsevier rows before leaving the Elsevier phase. After it completes, IEEE and ACM work may use bounded parallelism. This grouping minimizes repeated ScienceDirect CAPTCHA or Cloudflare verification without weakening access checks.
- Do not use desktop/computer control to operate the Edge address bar or discover Elsevier PDF URLs. Do not omit the target `--url` when probing the DevTools session; the probe script otherwise opens an unrelated sample article.
- Treat `NoSuchWindowException` or a dead DevTools port as one browser-session failure. Stop immediately and preserve pending rows instead of retrying every paper against the dead session.

## Authorization state

- Reuse existing campus-IP, institutional, or open-access entitlement when an official PDF control is available. Do not prompt merely because a generic account `Sign in` link exists.
- Prompt for institutional login only when the publisher explicitly reports missing full-text access. Continue automatically after access appears.
- Treat CAPTCHA, `Are you a robot?`, Cloudflare, WAF, and empty verification pages as human/network verification, not institutional logout. Ask the user to complete a visible CAPTCHA; never bypass it.
- Stop on paywalls, purchase requirements, or unavailable subscriptions. Never substitute an unofficial mirror.

## Batch safeguards

- Use the workspace's designated Python runtime, a dedicated Chrome profile, isolated output/staging folders, `--parallelism 1` to `3`, bounded timeout, and at most one retry.
- Accept only official HTTPS publisher URLs on IEEE Xplore, ScienceDirect/Elsevier DOI resolution, and ACM Digital Library.
- Preserve state files for resume. If Chrome saves a native publisher download to the system Downloads folder, collect only new files whose extracted title matches the current job; preserve the browser's source copy.

## Completion criteria

Independently validate every final file with `ieee_download_finalize.validate_pdf`. Require a nonempty parsable PDF, positive page count, PDF structure, and normalized title-fragment match. Report publisher, output folder, verified count, failures/retries, and any user action still required.
