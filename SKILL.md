---
name: ieee-xplore-downloader
description: Download authorized IEEE Xplore, Elsevier ScienceDirect, and ACM Digital Library papers to verified local PDFs. Use for title/DOI/URL searches, batches, resumable downloads, and browser-assisted publisher downloads; never bypass access controls.
---

# Authorized publisher PDF downloader

All publisher access stays inside the user's visible browser session; never inspect, export, print, or persist cookies, credentials, or tokens.

## Route by publisher

- For IEEE, prefer `scripts/ieee_parallel_downloader.py`. It supports document-number/title resolution, bounded parallelism, resumable state, and institutional-access detection.
- For mixed IEEE/Elsevier/ACM manifests, use `scripts/publisher_pdf_downloader.py`. Jobs accept `publisher`, `title`, `filename`, `expected_text`, and an optional official identifier: IEEE `arnumber`, Elsevier `doi` or `pii`, ACM `doi`, or an allowlisted official article `url`.
- If Elsevier or ACM refuses Selenium transfer, use the Browser skill on the official article page. Follow the visible `View PDF`, `PDF/eReader`, or `Download PDF` control and use the browser's media download capability on that official link. Then run `scripts/publisher_browser_finalize.py` to content-match, copy, and independently verify the new browser downloads.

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
