# IEEE Xplore Downloader Skill

A Codex skill and Python downloader for downloading IEEE Xplore PDFs that the user is authorized to access through an institutional Chrome session.

It keeps authentication in Chrome and does not export cookies, credentials, or API keys. It supports bounded parallelism, resumable state, isolated staging directories, and independent PDF title validation.

## Install

Copy or install this repository as a Codex skill, then install the Python requirements into the workspace's selected Python environment:

```powershell
python -m pip install -r requirements.txt
```

## Manifest

Create a JSON file like:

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

Use IEEE document numbers from official IEEE Xplore pages whenever available.

## Run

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

The browser window is visible. Complete `Institutional Sign In` only when the program explicitly reports that institutional access is missing. It automatically resumes once the page shows `Access provided by`.

Only download content that your institution and the publisher authorize you to access. This tool does not bypass authentication, paywalls, or site protection.
