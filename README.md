# IEEE, ACM & Elsevier Paper Downloader Skill

A Codex skill and Python downloader for saving IEEE Xplore, ACM Digital Library, and Elsevier ScienceDirect PDFs that the user is authorized to access through an institutional, campus-network, or open-access browser session.

The workflow deliberately keeps credentials, cookies, and institutional authorization inside the browser. It does not read, export, print, or persist browser credentials, cookies, or API keys. It supports bounded parallel downloads, resumable state, isolated staging folders, official-domain allowlisting, and independent PDF-title validation.

| Publisher | Identifiers | Preferred path |
| --- | --- | --- |
| IEEE Xplore | title, `arnumber`, official URL | Stable Selenium batch downloader |
| Elsevier ScienceDirect | title, `10.1016/...` DOI, PII, official URL | Dedicated Edge DevTools live-session fetcher; serial, same-session batch |
| ACM Digital Library | title, `10.1145/...` DOI, official URL | Codex Browser `PDF/eReader` → `Download PDF`, then verified finalizer |

Only official HTTPS article/PDF locations are accepted. The project never falls back to unofficial mirrors or attempts to evade paywalls, CAPTCHA, WAF, or publisher restrictions.

## Verified institutional-login workflow

This workflow has been tested against an active institutional IEEE Xplore session. It successfully completed batches of 10, 5, and 7 papers, including an independent random 7-paper stability run. Every completed file was independently checked for PDF structure, page count, and title text after downloading.

Institutional authorization is handled as follows:

1. The downloader opens a visible Chrome window using a dedicated local Chrome profile.
2. It checks the page for IEEE's visible `Access provided by` entitlement banner.
3. If that banner is already present, it reuses the active institutional session without prompting again.
4. Only when access is absent and IEEE shows `Institutional Sign In` or public-only access does it pause and tell the user to complete institutional sign-in in that visible Chrome window.
5. After the user finishes login and the banner appears, the program detects the change automatically and continues the same batch. No credentials are entered, copied, or stored by the program.

An AWS WAF or otherwise empty transient page is reported as a connectivity/verification condition, not automatically treated as a request to log in again. The tool does not bypass WAF, paywalls, publisher protections, or institutional controls.

## Publisher test status

- **IEEE:** institution-login and campus-IP authorization have been tested end to end, including completed batches of 10, 5, and 7 papers and a separate random 7-paper stability run.
- **ACM:** the browser-assisted path has been tested end to end on an official open-access ACM paper. The downloaded 304,472-byte PDF contained 14 pages, parsed as PDF 1.6, matched the requested title, and passed the independent validator.
- **Elsevier:** the ScienceDirect live-browser path has been tested end to end. A 5-paper batch completed after one targeted retry, and a later 10-paper continuous batch completed 10/10 on the first pass after one visible human verification. The 10 files totalled 141 pages and all passed independent structure, encryption-state, and title-text validation. The skill classifies CAPTCHA as human verification rather than institutional logout and never solves or bypasses it automatically.

## Requirements

- Windows with Microsoft Edge for the Elsevier DevTools route and Google Chrome for the IEEE/ACM routes.
- Python 3.10+ (use the workspace's designated Python runtime when applicable).
- Valid publisher/institutional authorization for any selected PDFs that are not open access.
- The `sciencedirect-live-session-fetcher` skill installed beside this skill for the verified Elsevier Edge DevTools route.
- For ACM browser-assisted downloads inside Codex, the bundled Browser capability should be available.

Install dependencies:

```powershell
python -m pip install -r requirements.txt
```

## Campus networks and Clash Verge

Some institutions grant IEEE Xplore access by recognising the campus-network IP address. In that case, no individual institutional sign-in is required: a fresh Chrome profile can open IEEE Xplore and the downloader will detect the visible `Access provided by` banner automatically.

This project has been tested in that mode: with a new, otherwise empty Chrome profile on the campus network, IEEE Xplore automatically supplied institutional access and a subscription paper downloaded and passed independent PDF validation without any manual sign-in.

If you use Clash Verge, make sure IEEE traffic goes **DIRECT** through the campus network rather than through a proxy exit. A proxy may use a non-campus egress IP, preventing IEEE from recognising the institution and causing IEEE to ask for `Institutional Sign In`.

For a Clash Verge direct-routing setup, see [kshsong/Clash_academic_rules](https://github.com/kshsong/Clash_academic_rules). That project provides a Clash Verge global-extension script that adds `DIRECT` rules for academic sites, including IEEE. After applying its rules (or equivalent rules for your configuration), reload the Clash profile and run this downloader with a new or clean Chrome profile to verify that IEEE shows `Access provided by`.

Direct routing only preserves normal campus-IP authorisation. It does not grant access where the campus network has no entitlement, and it does not bypass authentication, paywalls, WAF, or publisher restrictions.

## Prepare a mixed-publisher manifest

Create `papers.json`. Exact official identifiers are preferred because they avoid ambiguous title searches. A title-only job is also supported.

```json
[
  {
    "publisher": "ieee",
    "title": "Paper title",
    "arnumber": "12345678",
    "filename": "ieee-paper.pdf",
    "expected_text": "distinctive title words"
  },
  {
    "publisher": "elsevier",
    "title": "Elsevier paper title",
    "doi": "10.1016/j.cose.2024.103928",
    "filename": "elsevier-paper.pdf",
    "expected_text": "distinctive title words"
  },
  {
    "publisher": "acm",
    "title": "ACM paper title",
    "doi": "10.1145/3442188.3445922",
    "filename": "acm-paper.pdf",
    "expected_text": "distinctive title words"
  }
]
```

`expected_text` should be a distinctive title fragment. It is normalized before comparison so ordinary differences in punctuation, case, and common PDF ligatures do not invalidate the file.

## Required mixed-publisher routing

Do not pass a three-publisher manifest directly to one Selenium browser. Split it before launching any browser:

```powershell
python scripts/prepare_publisher_batches.py `
  --manifest papers.json `
  --out-dir Publisher_Downloads\batch_1\routes
```

This produces `elsevier.csv`, an `elsevier.json` finalization manifest, `ieee.json`, `acm.json`, and `routing_plan.json` as applicable. It preserves the user's numbering and final filenames while enforcing this order:

1. Elsevier: dedicated Edge DevTools live session, serially in one contiguous block.
2. IEEE: the tested IEEE parallel downloader.
3. ACM: the official article → `PDF/eReader` → `Download PDF` route.

Do not interleave IEEE or ACM page navigation between Elsevier papers. Keeping the ScienceDirect work together reduces the chance of a second human-verification prompt caused by switching sites, profiles, or browser sessions.

The generic `publisher_pdf_downloader.py` entry point now refuses manifests containing Elsevier rows. This is intentional: it prevents the previous unstable behavior where a dead Selenium window caused every paper to be retried and recorded as a separate failure.

## Verified Elsevier live-session workflow

The stable ScienceDirect route is not manual address-bar control and not generic Selenium. It is `ScienceDirect Live Session Fetcher`:

1. Start one dedicated Edge window with remote debugging and open the first requested article.
2. Let the user complete a visible human-verification check only when ScienceDirect actually shows one; keep that exact window open.
3. Through DevTools, read the target page's PII and short-lived signed PDF route exposed by the authorized session. Cookies and credentials are not exported.
4. Download a one-row probe. If it reports `viewer_extract_failed`, retry that row once in the same session.
5. After the probe succeeds, download the remaining Elsevier rows serially with a 5–8 second interval in the same Edge session.
6. Independently validate the saved PDF structure, page count, and requested title.

This exact approach completed a 5/5 batch and a later 10/10 batch after one visible human verification. Always pass the first target URL to the probe; omitting `--url` may open the fetcher's unrelated sample article and invalidate the probe.

Full commands, session-recovery rules, and failure semantics are in [the strict Windows workflow](references/strict-windows-workflow.md). On the tested installation, the live-session scripts are under:

```text
%USERPROFILE%\.codex\skills\sciencedirect-live-session-fetcher\scripts
```

Run the prepared Elsevier CSV with the same live Edge session:

```powershell
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\.codex\skills\sciencedirect-live-session-fetcher\scripts\run_devtools_sciencedirect_fetch.ps1" `
  -InputCsv "Publisher_Downloads\batch_1\routes\elsevier.csv" `
  -OutDir "Publisher_Downloads\batch_1\elsevier" `
  -DownloadWaitSeconds 45 `
  -InterItemSleepSeconds 6
```

Then independently title-match the dedicated fetcher output and copy it to the requested final filenames:

```powershell
python scripts/publisher_browser_finalize.py `
  --manifest "Publisher_Downloads\batch_1\routes\elsevier.json" `
  --downloads-dir "Publisher_Downloads\batch_1\elsevier\pdfs" `
  --output-dir "Publisher_Downloads\batch_1\final" `
  --result "Publisher_Downloads\batch_1\elsevier.finalize.json"
```

Never print a complete signed `source_url` in user-visible logs or reports. These URLs are short lived and may contain temporary authorization parameters; keep any fetcher result CSV private and redact that field before sharing it.

## Run IEEE and ACM after Elsevier

For IEEE-only production batches, use `scripts/ieee_parallel_downloader.py`; it remains the preferred, extensively tested entry point. It may use bounded parallelism after reusing campus or institutional authorization.

The compatibility downloader can process the prepared IEEE or ACM input, but never Elsevier:

```powershell
python scripts/publisher_pdf_downloader.py `
  --manifest Publisher_Downloads\batch_1\routes\acm.json `
  --output-dir Publisher_Downloads\batch_1 `
  --state Publisher_Downloads\batch_1\batch.state.json `
  --chrome-profile .publisher_chrome_profile `
  --parallelism 2 `
  --timeout 600 `
  --retries 1 `
  --stalled-timeout 90
```

Use `--parallelism` between 1 and 3. Keeping it at 2 is the tested default; do not increase it beyond 3. If ordinary network connectivity requires a local proxy, pass it explicitly, for example:

```powershell
--proxy-server http://127.0.0.1:7897
```

This proxy option only supplies normal network routing to Chrome. It is not a mechanism for bypassing authorization or access restrictions.

## Browser-assisted ACM fallback

If ACM refuses scripted PDF transfer even though the visible browser is authorized, use the Browser capability on the official article page:

1. Verify the exact title, publisher domain, and visible access state.
2. Reuse an existing authorized session. Ask for institutional login only when the page explicitly reports missing access.
3. Open ACM `PDF/eReader`, then use its `Download PDF` link.
4. If a CAPTCHA appears, ask the user to complete it in the visible browser. Do not solve or bypass it automatically.
5. Before downloading, record `$batchStarted = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()`. After the browser downloads finish, collect only new PDFs whose extracted title matches the manifest:

```powershell
python scripts/publisher_browser_finalize.py `
  --manifest papers.json `
  --downloads-dir "$env:USERPROFILE\Downloads" `
  --output-dir Publisher_Downloads\batch_1 `
  --since-epoch $batchStarted `
  --result Publisher_Downloads\batch_1\batch.result.json
```

The finalizer copies matching files and preserves the browser's original Downloads-folder copy. It refuses unrelated PDFs and validates structure, page count, normalized title text, and SHA-256 after copying.

## What happens during download

For each paper, the downloader:

1. Opens the official publisher article in the authorized browser context.
2. Resolves only an allowlisted official PDF control or route.
3. Uses a separate staging directory for each paper and retry attempt.
4. Waits for the download to finish and rejects partial (`.crdownload`, `.part`, and similar) files.
5. Validates the PDF header, structure, page count, and expected title text.
6. Atomically archives verified PDFs into the requested output directory.

State/result files record only job metadata, progress, retries, validation results, and hashes. They contain no credentials or cookies.

## Resume and verify

Re-run the same command after an interruption. Verified output files are skipped, and pending/failed files are resumed from the state file.

The downloader validates files automatically. For an independent post-run check, use the same `expected_text` values with `validate_pdf`:

```powershell
python -c "from scripts.ieee_download_finalize import validate_pdf; print(validate_pdf('Publisher_Downloads\\batch_1\\paper-title.pdf', 'distinctive words from paper title'))"
```

If a PDF's text extractor inserts spacing inside a word because of the document font, inspect the downloaded PDF before retrying. A confirmed correct PDF may use a shorter, still-distinctive `expected_text` fragment for validation.

## Responsible use

Only download material that the publisher and your institution authorize you to access. This tool automates the normal official browser download path after legitimate authorization. It does not bypass authentication, paywalls, CAPTCHA, WAF, or publisher restrictions.
