"""Resumable IEEE, Elsevier, and ACM PDF downloads through authorized Chrome.

Authentication and institutional entitlement remain inside a visible Chrome
profile.  The downloader accepts only official publisher URLs, follows the
normal article/PDF controls, and never reads or exports cookies or credentials.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus, urlparse

from ieee_parallel_downloader import (
    NonPdfResponseError,
    click_pdf_viewer_download_button,
    close_download_tab,
    create_chrome_driver,
    error_detail,
    navigate_with_retry,
    normalized,
    resolve_arnumber,
    safe_filename,
    wait_and_archive,
)
from ieee_download_finalize import validate_pdf


STATE_SCHEMA = "publisher-pdf-download-v1"
PUBLISHERS = {"ieee", "elsevier", "acm"}
SEARCH_URLS = {
    "elsevier": "https://www.sciencedirect.com/search?qs={query}",
    "acm": "https://dl.acm.org/action/doSearch?AllField={query}",
}
ACCESS_REQUIRED_PHRASES = {
    "ieee": ("institutional sign in", "need full text"),
    "elsevier": (
        "access through your institution",
        "sign in through your institution",
        "institutional sign in",
        "get access",
        "purchase pdf",
    ),
    "acm": (
        "you do not have access",
        "access through your institution",
        "sign in through your institution",
        "institutional login",
        "purchase this article",
    ),
}
TRANSIENT_PHRASES = (
    "checking your browser",
    "verify you are human",
    "are you a robot",
    "captcha challenge",
    "security verification",
    "temporarily unavailable",
    "aws waf",
)


class AccessRequiredError(RuntimeError):
    """The publisher explicitly reports that the current session lacks access."""


@dataclass(frozen=True)
class PublisherJob:
    publisher: str
    title: str
    filename: str
    expected_text: str
    arnumber: str | None = None
    doi: str | None = None
    pii: str | None = None
    url: str | None = None

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> "PublisherJob":
        publisher = str(raw.get("publisher", "ieee")).strip().lower()
        if publisher not in PUBLISHERS:
            raise ValueError(f"Unsupported publisher: {publisher!r}")
        title = str(raw.get("title", "")).strip()
        if not title:
            raise ValueError("Each job requires a non-empty title")
        filename = Path(str(raw.get("filename") or safe_filename(title))).name
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"
        expected_text = str(raw.get("expected_text") or normalized(title)).strip()
        if not expected_text:
            raise ValueError(f"expected_text is empty for {title!r}")

        arnumber = _clean_optional(raw.get("arnumber"))
        doi = _clean_optional(raw.get("doi"))
        pii = _clean_optional(raw.get("pii"))
        url = _clean_optional(raw.get("url"))
        if arnumber and not arnumber.isdigit():
            raise ValueError(f"arnumber must contain digits only: {arnumber!r}")
        if doi:
            doi = normalize_doi(doi)
        if pii and not re.fullmatch(r"[A-Za-z0-9._()-]+", pii):
            raise ValueError(f"Invalid Elsevier PII: {pii!r}")

        job = cls(publisher, title, filename, expected_text, arnumber, doi, pii, url)
        validate_identifiers(job)
        return job


def _clean_optional(value: Any) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def normalize_doi(value: str) -> str:
    value = value.strip()
    value = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value, flags=re.I)
    value = re.sub(r"^doi:\s*", "", value, flags=re.I)
    if not re.fullmatch(r"10\.\d{4,9}/\S+", value, flags=re.I):
        raise ValueError(f"Invalid DOI: {value!r}")
    return value.rstrip(".,; ")


def validate_identifiers(job: PublisherJob) -> None:
    if job.publisher == "ieee":
        if job.doi and not job.doi.lower().startswith("10.1109/"):
            raise ValueError("IEEE jobs may only use 10.1109 DOI values")
    elif job.publisher == "elsevier":
        if job.arnumber:
            raise ValueError("Elsevier jobs do not use arnumber")
        if job.doi and not job.doi.lower().startswith("10.1016/"):
            raise ValueError("Elsevier jobs may only use 10.1016 DOI values")
    elif job.publisher == "acm":
        if job.arnumber or job.pii:
            raise ValueError("ACM jobs do not use arnumber or pii")
        if job.doi and not job.doi.lower().startswith("10.1145/"):
            raise ValueError("ACM jobs may only use 10.1145 DOI values")
    if job.url and not is_allowed_article_url(job.publisher, job.url):
        raise ValueError(f"URL is not an allowed {job.publisher} article URL: {job.url}")


def load_manifest(path: Path) -> list[PublisherJob]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    records = raw["jobs"] if isinstance(raw, dict) else raw
    if not isinstance(records, list) or not records:
        raise ValueError("Manifest must be a non-empty JSON array or an object with jobs")
    jobs = [PublisherJob.from_mapping(record) for record in records]
    filenames = [job.filename.casefold() for job in jobs]
    if len(filenames) != len(set(filenames)):
        raise ValueError("Manifest contains duplicate output filenames")
    return jobs


def prioritize_elsevier_jobs(jobs: list[PublisherJob]) -> list[PublisherJob]:
    """Keep ScienceDirect work in one contiguous phase to reuse human verification."""
    elsevier = [job for job in jobs if job.publisher == "elsevier"]
    if not elsevier or len(elsevier) == len(jobs):
        return list(jobs)
    return elsevier + [job for job in jobs if job.publisher != "elsevier"]


def resolution_order_for_session_efficiency(jobs: list[PublisherJob]) -> list[PublisherJob]:
    """Leave title-only ScienceDirect resolution last, immediately before its download phase."""
    elsevier = [job for job in jobs if job.publisher == "elsevier"]
    if not elsevier or len(elsevier) == len(jobs):
        return list(jobs)
    return [job for job in jobs if job.publisher != "elsevier"] + elsevier


def enqueue_retry(
    queued: list[tuple[PublisherJob, int]], job: PublisherJob, attempt: int
) -> None:
    if job.publisher == "elsevier":
        first_other = next(
            (index for index, (candidate, _) in enumerate(queued) if candidate.publisher != "elsevier"),
            len(queued),
        )
        queued.insert(first_other, (job, attempt))
    else:
        queued.append((job, attempt))


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().rstrip(".")


def is_allowed_article_url(publisher: str, url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    host, path = _host(url), parsed.path.lower()
    if publisher == "ieee":
        return host == "ieeexplore.ieee.org" and bool(re.fullmatch(r"/document/\d+/?", path))
    if publisher == "elsevier":
        return (
            (host in {"www.sciencedirect.com", "sciencedirect.com"} and "/science/article/" in path)
            or (host in {"doi.org", "dx.doi.org"} and path.lower().startswith("/10.1016/"))
        )
    if publisher == "acm":
        return host == "dl.acm.org" and path.startswith("/doi/") and "/pdf/" not in path
    return False


def is_allowed_pdf_url(publisher: str, url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    host, path = _host(url), parsed.path.lower()
    if publisher == "ieee":
        return host == "ieeexplore.ieee.org" and path == "/stamppdf/getpdf.jsp"
    if publisher == "elsevier":
        return host in {"www.sciencedirect.com", "sciencedirect.com"} and (
            "/science/article/pii/" in path and path.rstrip("/").endswith("/pdf")
        )
    if publisher == "acm":
        return host == "dl.acm.org" and (path.startswith("/doi/pdf/") or path.startswith("/doi/epdf/"))
    return False


def article_url(job: PublisherJob) -> str | None:
    if job.url:
        return job.url
    if job.publisher == "ieee" and job.arnumber:
        return f"https://ieeexplore.ieee.org/document/{job.arnumber}"
    if job.publisher == "elsevier":
        if job.pii:
            return f"https://www.sciencedirect.com/science/article/pii/{quote(job.pii, safe='')}"
        if job.doi:
            return f"https://doi.org/{quote(job.doi, safe='/()') }"
    if job.publisher == "acm" and job.doi:
        return f"https://dl.acm.org/doi/{quote(job.doi, safe='/()') }"
    return None


def resolve_article_url(driver: Any, job: PublisherJob, timeout: float) -> PublisherJob:
    known = article_url(job)
    if known:
        return replace(job, url=known)
    if job.publisher == "ieee":
        number = resolve_arnumber(driver, job.title, timeout)
        return replace(job, arnumber=number, url=f"https://ieeexplore.ieee.org/document/{number}")

    navigate_with_retry(driver, SEARCH_URLS[job.publisher].format(query=quote_plus(job.title)))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        candidate = driver.execute_script(
            r"""
            const wanted = arguments[0];
            const publisher = arguments[1];
            const norm = value => (value || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
            for (const a of document.querySelectorAll('a[href]')) {
              if (norm(a.innerText || a.textContent) !== wanted) continue;
              try {
                const u = new URL(a.href, location.href);
                if (publisher === 'elsevier' && /(^|\.)sciencedirect\.com$/i.test(u.hostname)
                    && u.pathname.includes('/science/article/')) return u.href;
                if (publisher === 'acm' && u.hostname.toLowerCase() === 'dl.acm.org'
                    && u.pathname.startsWith('/doi/') && !u.pathname.startsWith('/doi/pdf/')) return u.href;
              } catch (_) {}
            }
            return null;
            """,
            normalized(job.title),
            job.publisher,
        )
        if candidate and is_allowed_article_url(job.publisher, str(candidate)):
            return replace(job, url=str(candidate))
        time.sleep(0.5)
    raise RuntimeError(f"Official {job.publisher} search did not return the exact title: {job.title}")


def visible_page_text(driver: Any) -> str:
    try:
        return normalized(str(driver.execute_script("return document.body ? document.body.innerText : '';")))
    except Exception:
        return ""


def authorization_status(driver: Any, publisher: str) -> str:
    text = visible_page_text(driver)
    if any(phrase in text for phrase in TRANSIENT_PHRASES):
        return "transient"
    if any(phrase in text for phrase in ACCESS_REQUIRED_PHRASES[publisher]):
        return "login_required"
    if publisher == "ieee" and "access provided by" in text:
        return "authorized"
    pdf_url = discover_pdf_url(driver, publisher)
    if pdf_url:
        return "authorized"
    return "unknown"


def wait_for_manual_access(driver: Any, publisher: str, timeout: float = 900) -> str:
    status = authorization_status(driver, publisher)
    if status == "transient":
        print(
            f"{publisher.upper()} 正在进行浏览器/真人验证。请在下载器打开的 Chrome 窗口完成可见验证；"
            "这不是机构登录，页面恢复后程序会自动继续。",
            flush=True,
        )
        deadline = time.monotonic() + min(timeout, 300)
        while time.monotonic() < deadline:
            status = authorization_status(driver, publisher)
            if status != "transient":
                break
            time.sleep(1)
        else:
            raise RuntimeError(f"{publisher} browser verification did not clear within 300 seconds")
    if status != "login_required":
        return "reused_existing_or_network_session" if status == "authorized" else status
    print(
        f"{publisher.upper()} 明确显示当前会话缺少全文访问。请在下载器打开的 Chrome 窗口完成机构登录；"
        "检测到可下载状态后程序会自动继续。",
        flush=True,
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = authorization_status(driver, publisher)
        if status in {"authorized", "unknown"}:
            return "manual_login_confirmed"
        time.sleep(1)
    raise AccessRequiredError(f"{publisher} institution login timed out after {timeout:.0f} seconds")


def discover_pdf_url(driver: Any, publisher: str) -> str | None:
    if publisher == "ieee":
        return None
    candidate = driver.execute_script(
        r"""
        const publisher = arguments[0];
        const anchors = [...document.querySelectorAll('a[href]')];
        const score = a => /^(view|download)?\s*pdf$/i.test((a.innerText || a.textContent || '').trim()) ? 0 : 1;
        anchors.sort((a, b) => score(a) - score(b));
        for (const a of anchors) {
          try {
            const u = new URL(a.href, location.href);
            const path = u.pathname.toLowerCase();
            if (publisher === 'elsevier' && /(^|\.)sciencedirect\.com$/i.test(u.hostname)
                && path.includes('/science/article/pii/') && path.replace(/\/$/, '').endsWith('/pdf')) return u.href;
            if (publisher === 'acm' && u.hostname.toLowerCase() === 'dl.acm.org'
                && (path.startsWith('/doi/pdf/') || path.startsWith('/doi/epdf/'))) return u.href;
          } catch (_) {}
        }
        return null;
        """,
        publisher,
    )
    if candidate and is_allowed_pdf_url(publisher, str(candidate)):
        return str(candidate)
    return derive_pdf_url(publisher, str(getattr(driver, "current_url", "")))


def derive_pdf_url(publisher: str, landing_url: str) -> str | None:
    if not is_allowed_article_url(publisher, landing_url):
        return None
    parsed = urlparse(landing_url)
    if publisher == "elsevier" and "/science/article/pii/" in parsed.path.lower():
        return f"https://www.sciencedirect.com{parsed.path.rstrip('/')}/pdf"
    if publisher == "acm":
        doi_part = re.sub(r"^/doi/(?:abs/|full/)?", "", parsed.path, flags=re.I).strip("/")
        if doi_part:
            return f"https://dl.acm.org/doi/pdf/{doi_part}"
    return None


def ieee_pdf_url(arnumber: str) -> str:
    return f"https://ieeexplore.ieee.org/stampPDF/getPDF.jsp?tp=&arnumber={arnumber}&ref=#gsr=0"


def click_official_pdf_link(driver: Any, publisher: str, pdf_url: str) -> bool:
    """Use the publisher's own visible link so Chrome performs a normal click download."""
    from selenium.webdriver import ActionChains
    from selenium.webdriver.common.by import By

    wanted = urlparse(pdf_url)
    for anchor in driver.find_elements(By.CSS_SELECTOR, "a[href]"):
        try:
            href = anchor.get_attribute("href") or ""
            candidate = urlparse(href)
            same_target = href == pdf_url or (
                candidate.hostname == wanted.hostname and candidate.path == wanted.path
            )
            if not same_target or not is_allowed_pdf_url(publisher, href):
                continue
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", anchor)
            ActionChains(driver).move_to_element(anchor).pause(0.2).click().perform()
            return True
        except Exception:
            continue
    return False


def is_terminal_pdf_url(publisher: str, url: str) -> bool:
    """True when clicking this URL should start a native PDF transfer."""
    path = urlparse(url).path.lower()
    if publisher == "acm":
        return path.startswith("/doi/pdf/")
    return is_allowed_pdf_url(publisher, url)


def dispatch_click_download(driver: Any, publisher: str, initial_url: str) -> None:
    """Follow at most two official viewer hops, then click the actual PDF link."""
    target = initial_url
    visited: set[str] = set()
    for _hop in range(3):
        if target in visited:
            raise RuntimeError(f"Publisher PDF controls formed a navigation loop: {target}")
        visited.add(target)
        if not is_allowed_pdf_url(publisher, target):
            raise RuntimeError(f"Refusing non-publisher PDF URL: {target}")
        handles_before = set(getattr(driver, "window_handles", []))
        clicked = click_official_pdf_link(driver, publisher, target)
        if not clicked:
            try:
                driver.get(target)
            except Exception:
                # Native Chrome downloads often interrupt WebDriver navigation.
                pass
        if is_terminal_pdf_url(publisher, target):
            # ACM and some Elsevier responses are rendered inline even when
            # their link says "Download PDF".  In that state, use Chrome's
            # own PDF-viewer download control—the same visible control a user
            # clicks—so the configured staging directory receives the file.
            spawned = [
                handle for handle in getattr(driver, "window_handles", []) if handle not in handles_before
            ]
            if spawned:
                try:
                    driver.switch_to.window(spawned[-1])
                except Exception:
                    pass
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    if click_pdf_viewer_download_button(driver):
                        break
                except Exception:
                    pass
                time.sleep(0.5)
            return

        # ACM's /epdf/ route is an authenticated reader.  Its toolbar exposes
        # the real /pdf/ download only after the reader has rendered.
        deadline = time.monotonic() + 20
        next_target: str | None = None
        while time.monotonic() < deadline:
            next_target = discover_pdf_url(driver, publisher)
            if next_target and next_target != target:
                break
            time.sleep(0.5)
        if not next_target or next_target == target:
            raise RuntimeError(f"{publisher} reader did not expose an official PDF download link")
        target = next_target
    raise RuntimeError(f"Too many {publisher} PDF viewer hops")


def fetch_ieee_pdf(driver: Any, pdf_url: str, filename: str) -> None:
    """IEEE's tested same-origin transfer path; other publishers use real clicks."""
    driver.set_script_timeout(120)
    result = driver.execute_async_script(
        """
        const [url, filename, done] = arguments;
        fetch(url, {credentials: 'include', redirect: 'follow'})
          .then(async response => {
            const contentType = response.headers.get('content-type') || '';
            const blob = await response.blob();
            const header = new Uint8Array(await blob.slice(0, 5).arrayBuffer());
            const pdfHeader = String.fromCharCode(...header) === '%PDF-';
            if (!response.ok || (!contentType.toLowerCase().includes('pdf') && !pdfHeader)) {
              done({ok: false, status: response.status, contentType, bytes: blob.size});
              return;
            }
            const link = document.createElement('a');
            link.href = URL.createObjectURL(blob);
            link.download = filename;
            link.style.display = 'none';
            document.body.appendChild(link);
            link.click();
            link.remove();
            setTimeout(() => URL.revokeObjectURL(link.href), 60000);
            done({ok: true, bytes: blob.size, contentType});
          })
          .catch(error => done({ok: false, error: String(error)}));
        """,
        pdf_url,
        filename,
    )
    if not isinstance(result, dict) or not result.get("ok"):
        raise NonPdfResponseError(f"IEEE did not return a downloadable PDF: {result!r}")


def mirror_fallback_download(
    job: PublisherJob,
    fallback_dir: Path,
    staging_dir: Path,
    started_ns: int,
    stop: threading.Event,
) -> None:
    """Mirror only a new, stable, title-matching browser download into staging."""
    seen: dict[Path, tuple[int, int, float]] = {}
    while not stop.is_set():
        if fallback_dir.is_dir():
            for candidate in fallback_dir.glob("*.pdf"):
                try:
                    stat = candidate.stat()
                except OSError:
                    continue
                if stat.st_mtime_ns < started_ns:
                    continue
                current = (stat.st_size, stat.st_mtime_ns)
                previous = seen.get(candidate)
                now = time.monotonic()
                if previous is None or previous[:2] != current:
                    seen[candidate] = (*current, now)
                    continue
                if now - previous[2] < 1:
                    continue
                try:
                    result = validate_pdf(candidate, job.expected_text)
                except Exception:
                    continue
                if not result.get("expected_text_match"):
                    continue
                staging_dir.mkdir(parents=True, exist_ok=True)
                temporary = staging_dir / f".fallback-{uuid.uuid4().hex}.tmp"
                mirrored = staging_dir / f"fallback-{uuid.uuid4().hex}.pdf"
                try:
                    shutil.copyfile(candidate, temporary)
                    os.replace(temporary, mirrored)
                finally:
                    if temporary.exists():
                        temporary.unlink()
                return
        stop.wait(0.5)


def wait_and_archive_with_fallback(
    job: PublisherJob,
    staging_dir: Path,
    output_dir: Path,
    started_ns: int,
    timeout: float,
    stalled_timeout: float,
    cancelled: threading.Event,
    fallback_dir: Path | None,
) -> dict[str, Any]:
    mirror_stop = threading.Event()
    mirror: threading.Thread | None = None
    if fallback_dir is not None:
        mirror = threading.Thread(
            target=mirror_fallback_download,
            args=(job, fallback_dir, staging_dir, started_ns, mirror_stop),
            daemon=True,
        )
        mirror.start()
    try:
        return wait_and_archive(
            job,
            staging_dir,
            output_dir,
            started_ns,
            timeout,
            stalled_timeout,
            cancelled,
        )
    finally:
        mirror_stop.set()
        if mirror is not None:
            mirror.join(timeout=2)


def trigger_download(driver: Any, job: PublisherJob, download_dir: Path) -> tuple[list[str], str]:
    landing = article_url(job)
    if not landing:
        raise ValueError(f"Job has no resolved article URL: {job.title}")
    original = driver.current_window_handle
    driver.execute_script("window.open('about:blank', '_blank')")
    driver.switch_to.window(driver.window_handles[-1])
    succeeded = False
    try:
        download_dir.mkdir(parents=True, exist_ok=True)
        driver.execute_cdp_cmd(
            "Page.setDownloadBehavior",
            {"behavior": "allow", "downloadPath": str(download_dir.resolve())},
        )
        navigate_with_retry(driver, landing)
        if not is_allowed_article_url(job.publisher, str(driver.current_url)):
            raise RuntimeError(f"Publisher redirected outside its official article site: {driver.current_url}")
        login_mode = wait_for_manual_access(driver, job.publisher)
        if job.publisher == "ieee":
            if not job.arnumber:
                raise ValueError("Resolved IEEE job has no arnumber")
            pdf_url = ieee_pdf_url(job.arnumber)
        else:
            pdf_url = discover_pdf_url(driver, job.publisher)
        if not pdf_url or not is_allowed_pdf_url(job.publisher, pdf_url):
            raise AccessRequiredError(
                f"No official {job.publisher} PDF control is available for {job.title!r}; "
                "the article may not be included in the current subscription"
            )

        if job.publisher == "ieee":
            fetch_ieee_pdf(driver, pdf_url, job.filename)
        else:
            dispatch_click_download(driver, job.publisher, pdf_url)
        succeeded = True
        return [handle for handle in driver.window_handles if handle != original], login_mode
    finally:
        if not succeeded:
            for handle in list(driver.window_handles):
                if handle == original:
                    continue
                try:
                    driver.switch_to.window(handle)
                    driver.close()
                except Exception:
                    pass
        driver.switch_to.window(original)


class StateStore:
    def __init__(self, path: Path, jobs: list[PublisherJob]) -> None:
        self.path, self.jobs, self.lock = path, jobs, threading.Lock()
        self.data = self._load_or_create()

    def _new(self) -> dict[str, Any]:
        now = time.time()
        return {
            "schema": STATE_SCHEMA,
            "created_at": now,
            "updated_at": now,
            "jobs": [{**asdict(job), "status": "pending", "error": None, "result": None} for job in self.jobs],
        }

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(self.data, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.path)

    def _load_or_create(self) -> dict[str, Any]:
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("schema") != STATE_SCHEMA:
                raise ValueError(f"Unsupported state schema: {self.path}")
            if {item["filename"] for item in data["jobs"]} != {job.filename for job in self.jobs}:
                raise ValueError("State file does not match the supplied manifest")
            return data
        self.data = self._new()
        self._write()
        return self.data

    def pending_jobs(self, output_dir: Path) -> list[PublisherJob]:
        with self.lock:
            records = {item["filename"]: item for item in self.data["jobs"]}
            pending: list[PublisherJob] = []
            changed = False
            for job in self.jobs:
                item = records[job.filename]
                for field in ("arnumber", "doi", "pii", "url"):
                    if item.get(field):
                        job = replace(job, **{field: item[field]})
                destination = output_dir / job.filename
                if destination.is_file():
                    try:
                        result = validate_pdf(destination, job.expected_text)
                    except Exception as exc:
                        item.update(status="pending", result=None, error=error_detail(exc))
                        changed = True
                    else:
                        if result["expected_text_match"]:
                            item.update(status="verified", result=result, error=None)
                            changed = True
                            continue
                pending.append(job)
            if changed:
                self.data["updated_at"] = time.time()
                self._write()
            return pending

    def update(self, filename: str, status: str, **changes: Any) -> None:
        with self.lock:
            item = next(record for record in self.data["jobs"] if record["filename"] == filename)
            item.update(status=status, **changes)
            self.data["updated_at"] = time.time()
            self._write()


@dataclass
class ActiveDownload:
    job: PublisherJob
    attempt: int
    future: concurrent.futures.Future[dict[str, Any]]
    cancel: threading.Event
    tab_handles: list[str]


def run_batch(
    jobs: list[PublisherJob],
    output_dir: Path,
    state_path: Path,
    staging_dir: Path,
    chrome_profile: Path,
    parallelism: int = 2,
    timeout: float = 900,
    retries: int = 1,
    stalled_timeout: float = 90,
    chromedriver: Path | None = None,
    proxy_server: str | None = None,
    browser_download_fallback: Path | None = None,
    elsevier_inter_item_sleep: float = 6,
) -> dict[str, Any]:
    if not 1 <= parallelism <= 3:
        raise ValueError("parallelism must be between 1 and 3")
    if any(job.publisher == "elsevier" for job in jobs):
        raise ValueError(
            "Elsevier jobs require the ScienceDirect Live Session Fetcher Edge DevTools route. "
            "Run prepare_publisher_batches.py and process elsevier.csv serially before IEEE/ACM."
        )
    if not 0 <= elsevier_inter_item_sleep <= 30:
        raise ValueError("elsevier_inter_item_sleep must be between 0 and 30 seconds")
    store = StateStore(state_path, jobs)
    pending = prioritize_elsevier_jobs(store.pending_jobs(output_dir))
    if not pending:
        return {"status": "already_complete", "state": str(state_path), "jobs": 0}
    staging_dir.mkdir(parents=True, exist_ok=True)
    driver = create_chrome_driver(staging_dir, chrome_profile, chromedriver, proxy_server)
    failures: dict[str, str] = {}
    login_modes: dict[str, str] = {}
    try:
        resolved_by_filename: dict[str, PublisherJob] = {}
        for job in resolution_order_for_session_efficiency(pending):
            try:
                store.update(job.filename, "resolving", error=None)
                job = resolve_article_url(driver, job, min(timeout, 45))
                store.update(
                    job.filename,
                    "pending",
                    arnumber=job.arnumber,
                    doi=job.doi,
                    pii=job.pii,
                    url=job.url,
                )
                resolved_by_filename[job.filename] = job
            except Exception as exc:
                failures[job.filename] = str(exc)
                store.update(job.filename, "failed", error=error_detail(exc))

        resolved = [resolved_by_filename[job.filename] for job in pending if job.filename in resolved_by_filename]
        queued: list[tuple[PublisherJob, int]] = [(job, 0) for job in resolved]
        active: list[ActiveDownload] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=parallelism) as pool:
            while queued or active:
                while queued and len(active) < parallelism:
                    next_job = queued[0][0]
                    if next_job.publisher == "elsevier" and active:
                        break
                    if any(item.job.publisher == "elsevier" for item in active):
                        break
                    job, attempt = queued.pop(0)
                    started_ns = time.time_ns()
                    cancel = threading.Event()
                    job_stage = staging_dir / Path(job.filename).stem / f"attempt-{attempt + 1}"
                    future = pool.submit(
                        wait_and_archive_with_fallback,
                        job,
                        job_stage,
                        output_dir,
                        started_ns,
                        timeout,
                        stalled_timeout,
                        cancel,
                        browser_download_fallback,
                    )
                    try:
                        store.update(job.filename, "dispatching", error=None, attempt=attempt + 1)
                        handles, login_mode = trigger_download(driver, job, job_stage)
                        login_modes[job.publisher] = login_mode
                        store.update(job.filename, "downloading")
                        active.append(ActiveDownload(job, attempt, future, cancel, handles))
                    except Exception as exc:
                        cancel.set()
                        if attempt < retries:
                            store.update(job.filename, "retrying", error=error_detail(exc))
                            enqueue_retry(queued, job, attempt + 1)
                        else:
                            failures[job.filename] = str(exc)
                            store.update(job.filename, "failed", error=error_detail(exc))
                if not active:
                    continue
                completed, _ = concurrent.futures.wait(
                    [item.future for item in active], return_when=concurrent.futures.FIRST_COMPLETED
                )
                item = next(item for item in active if item.future in completed)
                active.remove(item)
                try:
                    result = item.future.result()
                    store.update(item.job.filename, "verified", result=result, error=None)
                except Exception as exc:
                    if item.attempt < retries:
                        store.update(item.job.filename, "retrying", error=error_detail(exc))
                        enqueue_retry(queued, item.job, item.attempt + 1)
                    else:
                        failures[item.job.filename] = str(exc)
                        store.update(item.job.filename, "failed", error=error_detail(exc))
                finally:
                    for handle in item.tab_handles:
                        close_download_tab(driver, handle)
                if (
                    item.job.publisher == "elsevier"
                    and queued
                    and queued[0][0].publisher == "elsevier"
                    and elsevier_inter_item_sleep
                ):
                    time.sleep(elsevier_inter_item_sleep)
    finally:
        driver.quit()
    return {
        "status": "completed" if not failures else "completed_with_failures",
        "state": str(state_path),
        "staging_dir": str(staging_dir),
        "login_modes": login_modes,
        "verified": len(pending) - len(failures),
        "failed": failures,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download authorized IEEE and ACM PDFs through visible Chrome"
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("Publisher_Downloads"))
    parser.add_argument("--state", type=Path, default=None)
    parser.add_argument("--staging-dir", type=Path, default=None)
    parser.add_argument("--chrome-profile", type=Path, default=Path(".publisher_chrome_profile"))
    parser.add_argument("--chromedriver", type=Path, default=None)
    parser.add_argument("--proxy-server", default=None)
    parser.add_argument(
        "--browser-download-fallback",
        type=Path,
        default=Path.home() / "Downloads",
        help="Also detect new title-matching PDFs here when Chrome ignores its configured staging folder.",
    )
    parser.add_argument("--parallelism", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--retries", type=int, default=1)
    parser.add_argument("--stalled-timeout", type=float, default=90)
    parser.add_argument(
        "--elsevier-inter-item-sleep",
        type=float,
        default=6,
        help="Seconds between serial ScienceDirect items in a grouped Elsevier phase.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    jobs = load_manifest(args.manifest.resolve())
    output_dir = args.output_dir.resolve()
    state_path = (args.state or args.manifest.with_suffix(".state.json")).resolve()
    staging_dir = (args.staging_dir or output_dir / ".staging" / uuid.uuid4().hex).resolve()
    result = run_batch(
        jobs,
        output_dir,
        state_path,
        staging_dir,
        args.chrome_profile.resolve(),
        args.parallelism,
        args.timeout,
        args.retries,
        args.stalled_timeout,
        args.chromedriver.resolve() if args.chromedriver else None,
        args.proxy_server,
        args.browser_download_fallback.resolve() if args.browser_download_fallback else None,
        args.elsevier_inter_item_sleep,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"completed", "already_complete"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
