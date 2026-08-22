# IEEE Xplore Downloader Skill

A Codex skill and Python downloader for saving IEEE Xplore PDFs that the user is authorized to access through an institutional Chrome session.

The workflow deliberately keeps credentials, cookies, and institutional authorization inside Chrome. It does not read, export, print, or persist browser credentials, cookies, or API keys. It supports bounded parallel downloads, resumable state, isolated staging folders, and independent PDF-title validation.

## Verified institutional-login workflow

This workflow has been tested against an active institutional IEEE Xplore session. It successfully completed batches of 10, 5, and 7 papers, including an independent random 7-paper stability run. Every completed file was independently checked for PDF structure, page count, and title text after downloading.

Institutional authorization is handled as follows:

1. The downloader opens a visible Chrome window using a dedicated local Chrome profile.
2. It checks the page for IEEE's visible `Access provided by` entitlement banner.
3. If that banner is already present, it reuses the active institutional session without prompting again.
4. Only when access is absent and IEEE shows `Institutional Sign In` or public-only access does it pause and tell the user to complete institutional sign-in in that visible Chrome window.
5. After the user finishes login and the banner appears, the program detects the change automatically and continues the same batch. No credentials are entered, copied, or stored by the program.

An AWS WAF or otherwise empty transient page is reported as a connectivity/verification condition, not automatically treated as a request to log in again. The tool does not bypass WAF, paywalls, publisher protections, or institutional controls.

## Requirements

- Windows with Google Chrome installed.
- Python 3.10+ (use the workspace's designated Python runtime when applicable).
- A valid IEEE Xplore institutional authorization, if the selected PDFs are not open access.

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

## Prepare a paper manifest

Create `papers.json`. Use a document number (`arnumber`) taken from an official IEEE Xplore URL whenever possible; it avoids ambiguous title searches.

```json
[
  {
    "title": "Paper title",
    "arnumber": "12345678",
    "filename": "paper-title.pdf",
    "expected_text": "distinctive words from paper title"
  }
]
```

`expected_text` should be a distinctive title fragment. It is normalized before comparison so ordinary differences in punctuation, case, and common PDF ligatures do not invalidate the file.

## Run a batch

Run the following from the repository root. The Chrome window remains visible so the user can perform institutional sign-in if requested.

```powershell
python scripts/ieee_parallel_downloader.py `
  --manifest papers.json `
  --output-dir IEEE_Downloads\batch_1 `
  --state IEEE_Downloads\batch_1\batch.state.json `
  --chrome-profile .ieee_chrome_profile `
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

## What happens during download

For each paper, the downloader:

1. Opens the official IEEE Xplore document in the authenticated Chrome context.
2. Retrieves the official PDF through Chrome's normal download flow.
3. Uses a separate staging directory for each paper and retry attempt.
4. Waits for the download to finish and rejects partial (`.crdownload`, `.part`, and similar) files.
5. Validates the PDF header, structure, page count, and expected title text.
6. Atomically archives verified PDFs into the requested output directory.

`batch.state.json` records only job metadata, progress, retries, validation results, and hashes. It contains no credentials or cookies.

## Resume and verify

Re-run the same command after an interruption. Verified output files are skipped, and pending/failed files are resumed from the state file.

The downloader validates files automatically. For an independent post-run check, use the same `expected_text` values with `validate_pdf`:

```powershell
python -c "from scripts.ieee_download_finalize import validate_pdf; print(validate_pdf('IEEE_Downloads\\batch_1\\paper-title.pdf', 'distinctive words from paper title'))"
```

If a PDF's text extractor inserts spacing inside a word because of the document font, inspect the downloaded PDF before retrying. A confirmed correct PDF may use a shorter, still-distinctive `expected_text` fragment for validation.

## Responsible use

Only download material that your institution and IEEE authorize you to access. This tool is intended to automate the normal browser download path after a user completes legitimate institutional authentication. It does not bypass authentication, paywalls, WAF, or publisher restrictions.
