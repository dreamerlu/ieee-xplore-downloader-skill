# Strict Windows publisher workflow

Read this before launching any browser for an IEEE, ACM, or Elsevier batch on Windows.

## Route before browser launch

1. Normalize the complete request into one manifest with stable output filenames and exact titles.
2. Resolve official identifiers before downloading whenever possible:
   - IEEE: `arnumber` and `document/<arnumber>`
   - ACM: `10.1145/...` DOI
   - Elsevier: `10.1016/...` DOI and, when available, a ScienceDirect PII URL
3. Run `scripts/prepare_publisher_batches.py` to create publisher-specific inputs, including `elsevier.csv` for the live fetch and `elsevier.json` for final filename/title validation. Do not send a three-publisher manifest directly to one Selenium browser.
4. Process the complete Elsevier block first, then IEEE, then ACM. Keep the user's original numbering and filenames in the final report.

## Mandatory Elsevier route

The proven Elsevier workflow is `ScienceDirect Live Session Fetcher`, not manual Edge control and not the generic Selenium downloader.

It must:

- start one dedicated Edge window with a DevTools port
- open the first target article, not a generic or hard-coded sample article
- read the target PII and short-lived signed PDF exposed by the authorized ScienceDirect page
- let the user complete a visible human check only when one is actually shown
- download all Elsevier rows serially in the same session
- independently validate every saved PDF against its requested title

On the tested Windows setup, use the scripts under:

`C:\Users\Administrator\.codex\skills\sciencedirect-live-session-fetcher\scripts`

Initial launch:

```powershell
& "$env:USERPROFILE\.codex\skills\sciencedirect-live-session-fetcher\scripts\launch_edge_clone_remote_debug.ps1" `
  -DirectConnection -DisableExtensions -OneShotProfile `
  -RemoteDebuggingPort 9222 -Url $firstTargetUrl
```

Omit `-DirectConnection` only when authorized access depends on a configured proxy or VPN. Do not open another browser while port 9222 from the current batch is alive.

Probe the actual first target and always pass `--url`; omitting it opens the probe script's unrelated sample article:

```powershell
& 'D:\Research\.venv-pytorch\Scripts\python.exe' `
  "$env:USERPROFILE\.codex\skills\sciencedirect-live-session-fetcher\scripts\attach_sciencedirect_remote_debug.py" `
  --browser edge --debugger-address 127.0.0.1:9222 --url $firstTargetUrl
```

If the probe reports a challenge, ask the user to complete it, click `View PDF` once, and keep that exact Edge window open. Do not ask for institutional login unless ScienceDirect explicitly reports missing access.

After user confirmation:

1. Confirm the same DevTools port is alive.
2. If it closed, relaunch the same reported Edge user-data directory; do not create a fresh one-shot profile and discard the completed verification.
3. Run only the first CSV row as a real download probe.
4. If it returns `viewer_extract_failed`, retry that same row once in the same session.
5. After the probe succeeds, run every remaining Elsevier row serially with a 5–8 second interval. Do not re-probe, switch publishers, use the address bar through desktop control, or open another Edge window.
6. Retry only failed rows once before leaving the Elsevier phase.

Do not print complete `source_url` fields from DevTools result CSVs. ScienceDirect URLs may contain short-lived signed parameters; report only status, DOI/PII, filename, page count, and validation results.

## IEEE and ACM

- After Elsevier is complete, use `scripts/ieee_parallel_downloader.py` for IEEE. Reuse campus or institutional authorization and prompt only when access is explicitly absent.
- Process ACM after IEEE through the official ACM article and `PDF/eReader` path. Use `scripts/publisher_browser_finalize.py` when Chrome saves the PDF natively.
- Never use desktop address-bar automation as the normal route for any publisher.

## Session-level failures

`NoSuchWindowException`, a dead DevTools port, or a closed browser is a session failure, not many independent paper failures. Stop the phase immediately, preserve pending rows, restore or relaunch the intended session once, and resume. Do not retry every row against the same dead window.

## Completion

Copy only title-matched PDFs into the requested final directory, preserve browser source copies, and independently run `ieee_download_finalize.validate_pdf` for every item. Report per-publisher counts, probe/retry outcomes, total pages and bytes, and any remaining user action.
