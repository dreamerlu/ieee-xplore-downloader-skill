"""Bounded, resumable IEEE Xplore batch downloads through a manual Chrome login.

The script deliberately keeps institution authentication inside Chrome.  It does
not export, inspect, or persist browser cookies, credentials, or API keys.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import ctypes
import json
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from ieee_download_finalize import atomic_copy_then_remove, validate_pdf
from ieee_manual_login_gate import IEEE_XPLORE_URL, find_chrome


STATE_SCHEMA = "ieee-parallel-download-v1"
PARTIAL_SUFFIXES = {".crdownload", ".part", ".download", ".tmp"}
# A stable, non-open-access IEEE article used only to verify the visible
# institutional entitlement before the batch dispatches any downloads.
IEEE_ACCESS_CHECK_URL = "https://ieeexplore.ieee.org/document/9069912"


class DownloadFailure(RuntimeError):
    """Base class for a download failure safe to record and retry."""


class StalledDownloadError(DownloadFailure):
    pass


class NonPdfResponseError(DownloadFailure):
    pass


class TruncatedPdfError(DownloadFailure):
    pass


class InvalidPdfError(DownloadFailure):
    pass


class PdfContentMismatchError(DownloadFailure):
    pass


def error_detail(exc: BaseException) -> dict[str, str]:
    return {"kind": type(exc).__name__, "message": str(exc)}


def normalized(value: str) -> str:
    # PDFs often encode fi/fl ligatures and split short all-caps acronyms
    # (for example "V ANETs") during text extraction.  Normalize those
    # presentation artifacts before comparing a requested title to the file.
    value = value.translate(str.maketrans({"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"}))
    value = re.sub(r"\b([A-Z])\s+([A-Z]{2,}[a-z]?)\b", r"\1\2", value)
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def safe_filename(title: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")[:120] or "ieee_paper"
    return f"{stem}.pdf"


@dataclass(frozen=True)
class DownloadJob:
    title: str
    arnumber: str | None
    filename: str
    expected_text: str

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> "DownloadJob":
        title = str(raw.get("title", "")).strip()
        if not title:
            raise ValueError("Each job requires a non-empty title")
        arnumber = raw.get("arnumber")
        if arnumber is not None:
            arnumber = str(arnumber).strip()
            if not arnumber.isdigit():
                raise ValueError(f"arnumber must contain digits only: {arnumber!r}")
        filename = Path(str(raw.get("filename") or safe_filename(title))).name
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"
        expected_text = str(raw.get("expected_text") or normalized(title)).strip()
        if not expected_text:
            raise ValueError(f"expected_text is empty for {title!r}")
        return cls(title, arnumber, filename, expected_text)


def load_manifest(path: Path) -> list[DownloadJob]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    records = raw["jobs"] if isinstance(raw, dict) else raw
    if not isinstance(records, list) or not records:
        raise ValueError("Manifest must be a non-empty JSON array or an object with jobs")
    jobs = [DownloadJob.from_mapping(record) for record in records]
    filenames = [job.filename.lower() for job in jobs]
    if len(filenames) != len(set(filenames)):
        raise ValueError("Manifest contains duplicate output filenames")
    expected_texts = [normalized(job.expected_text) for job in jobs]
    if len(expected_texts) != len(set(expected_texts)):
        raise ValueError("Manifest contains duplicate expected_text values")
    return jobs


class StateStore:
    """Atomic, non-sensitive batch state persisted next to the manifest."""

    def __init__(self, path: Path, jobs: list[DownloadJob]) -> None:
        self.path = path
        self.jobs = jobs
        self.lock = threading.Lock()
        self.data = self._load_or_create()

    def _load_or_create(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                backup = self.path.with_name(
                    f"{self.path.name}.corrupt.{int(time.time())}.{uuid.uuid4().hex[:8]}"
                )
                os.replace(self.path, backup)
                data = self._new_data()
                self._write(data)
                return data
            if data.get("schema") != STATE_SCHEMA:
                raise ValueError(f"Unsupported state schema: {self.path}")
            known = {item["filename"] for item in data.get("jobs", [])}
            expected = {job.filename for job in self.jobs}
            if known != expected:
                raise ValueError("State file does not match the supplied manifest")
            return data
        data = self._new_data()
        self._write(data)
        return data

    def _new_data(self) -> dict[str, Any]:
        return {
            "schema": STATE_SCHEMA,
            "created_at": time.time(),
            "updated_at": time.time(),
            "jobs": [
                {**asdict(job), "status": "pending", "error": None, "result": None}
                for job in self.jobs
            ],
        }

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.path)

    def pending_jobs(self, output_dir: Path) -> list[DownloadJob]:
        with self.lock:
            by_filename = {item["filename"]: item for item in self.data["jobs"]}
            pending: list[DownloadJob] = []
            changed = False
            for job in self.jobs:
                item = by_filename[job.filename]
                stored_arnumber = item.get("arnumber")
                if isinstance(stored_arnumber, str) and stored_arnumber.isdigit():
                    job = DownloadJob(job.title, stored_arnumber, job.filename, job.expected_text)
                destination = output_dir / job.filename
                if destination.is_file():
                    try:
                        result = validate_pdf(destination, job.expected_text)
                    except Exception as exc:
                        if item["status"] == "verified":
                            item.update(status="pending", result=None, error=error_detail(exc))
                            changed = True
                        pending.append(job)
                        continue
                    if result["expected_text_match"]:
                        if item["status"] != "verified" or item.get("result") != result:
                            item.update(status="verified", result=result, error=None)
                            changed = True
                        continue
                if item["status"] == "verified":
                    item.update(
                        status="pending",
                        result=None,
                        error={"kind": "OutputDrift", "message": "Verified output is missing or invalid"},
                    )
                    changed = True
                pending.append(job)
            if changed:
                self.data["updated_at"] = time.time()
                self._write(self.data)
            return pending

    def update(self, filename: str, status: str, **changes: Any) -> None:
        with self.lock:
            item = next(job for job in self.data["jobs"] if job["filename"] == filename)
            item["status"] = status
            item.update(changes)
            self.data["updated_at"] = time.time()
            self._write(self.data)


def stamp_url(arnumber: str) -> str:
    return f"https://ieeexplore.ieee.org/stamp/stamp.jsp?tp=&arnumber={arnumber}"


def raw_pdf_url(arnumber: str) -> str:
    return (
        "https://ieeexplore.ieee.org/stampPDF/getPDF.jsp?tp=&"
        f"arnumber={arnumber}&ref=#gsr=0"
    )


def xpath_literal(value: str) -> str:
    if "'" not in value:
        return f"'{value}'"
    if '"' not in value:
        return f'"{value}"'
    parts = value.split("'")
    return "concat(" + ", \"'\", ".join(f"'{part}'" for part in parts) + ")"


def find_cached_chromedriver() -> Path | None:
    """Use Selenium Manager's local cache before attempting any network access."""
    cache = Path.home() / ".cache" / "selenium" / "chromedriver"
    candidates = [path for path in cache.glob("**/chromedriver.exe") if path.is_file()]
    return max(candidates, key=lambda path: path.stat().st_mtime_ns) if candidates else None


def create_chrome_driver(
    download_dir: Path,
    chrome_profile: Path,
    chromedriver: Path | None = None,
    proxy_server: str | None = None,
):
    """Launch a visible Chrome controlled by Selenium; auth remains in Chrome."""
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except ImportError as exc:  # pragma: no cover - dependency error path
        raise RuntimeError("Install requirements-ieee.txt before running this command") from exc

    download_dir.mkdir(parents=True, exist_ok=True)
    chrome_profile.mkdir(parents=True, exist_ok=True)
    chrome = find_chrome()
    if chrome is None:
        raise RuntimeError("未找到 Google Chrome，无法启动 IEEE 批量下载。")
    driver_path = chromedriver or find_cached_chromedriver()
    if driver_path is not None and not driver_path.is_file():
        raise FileNotFoundError(f"ChromeDriver does not exist: {driver_path}")
    options = Options()
    options.binary_location = str(chrome)
    options.add_argument(f"--user-data-dir={chrome_profile.resolve()}")
    options.add_argument("--start-maximized")
    if proxy_server:
        options.add_argument(f"--proxy-server={proxy_server}")
    options.add_experimental_option(
        "prefs",
        {
            "download.default_directory": str(download_dir.resolve()),
            "download.prompt_for_download": False,
            "download.directory_upgrade": True,
            "plugins.always_open_pdf_externally": True,
            "safebrowsing.enabled": True,
        },
    )
    service = Service(executable_path=str(driver_path)) if driver_path else Service()
    driver = webdriver.Chrome(service=service, options=options)
    driver.execute_cdp_cmd(
        "Browser.setDownloadBehavior",
        {"behavior": "allow", "downloadPath": str(download_dir.resolve()), "eventsEnabled": True},
    )
    return driver


def has_institutional_access(driver: Any, timeout: float = 15) -> bool:
    """Require a visible entitlement banner and reject the public-only page state."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            visible_text = driver.execute_script(
                "return document.body ? document.body.innerText : '';"
            )
        except Exception:
            visible_text = ""
        page_text = normalized(str(visible_text))
        if "institutional sign in" in page_text or "need full text" in page_text:
            return False
        if "access provided by" in page_text:
            return True
        time.sleep(0.5)
    return False


def navigate_with_retry(driver: Any, url: str, retries: int = 2) -> None:
    """Retry transient Chrome navigation failures without changing auth state."""
    if retries < 0:
        raise ValueError("retries must be zero or greater")
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            driver.get(url)
            return
        except Exception as exc:
            last_error = exc
            if attempt == retries:
                break
            time.sleep(min(4, 2**attempt))
    raise RuntimeError(f"Chrome could not load {url} after {retries + 1} attempt(s)") from last_error


def ensure_institutional_access(driver: Any, timeout: float = 15) -> str:
    """Reuse a live session or wait for the user to finish visible Chrome login."""
    if has_institutional_access(driver, timeout):
        return "reused_existing_session"
    print(
        '未检测到机构访问。请在当前下载器打开的 Chrome 窗口完成 Institutional Sign In；'
        '检测到 "Access provided by" 后将自动继续。',
        flush=True,
    )
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        if has_institutional_access(driver, timeout=2):
            return "manual_login_confirmed"
        time.sleep(1)
    raise RuntimeError('机构登录超时：900 秒内未检测到 "Access provided by"。')


def ensure_active_institutional_access(driver: Any) -> str:
    """Recheck a potentially expired session and prompt only when access is absent."""
    if has_institutional_access(driver, timeout=3):
        return "reused_existing_session"
    navigate_with_retry(driver, IEEE_ACCESS_CHECK_URL)
    return ensure_institutional_access(driver)


def resolve_arnumber(driver: Any, title: str, timeout: float) -> str:
    """Resolve one exact title through the authenticated IEEE Xplore UI."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait

    navigate_with_retry(
        driver,
        "https://ieeexplore.ieee.org/search/searchresult.jsp?newsearch=true&queryText="
        + quote_plus(title),
    )
    exact = WebDriverWait(driver, timeout).until(
        lambda current: current.find_elements(By.XPATH, f"//a[normalize-space()={xpath_literal(title)}]")
    )
    href = exact[0].get_attribute("href") or ""
    matched = re.search(r"/document/(\d+)", href)
    if not matched:
        raise RuntimeError(f"Exact title result did not contain an IEEE document id: {title}")
    return matched.group(1)


def click_pdf_viewer_download_button(driver: Any) -> bool:
    """Click Chrome's own PDF-viewer download control across its open shadow DOM."""
    return bool(
        driver.execute_script(
            """
            const visited = new Set();
            const roots = [document];
            while (roots.length) {
              const root = roots.pop();
              if (!root || visited.has(root)) continue;
              visited.add(root);
              const candidates = root.querySelectorAll(
                '#download, #download-button, [aria-label*="Download" i], [title*="Download" i]'
              );
              for (const button of candidates) {
                if (button.disabled) continue;
                button.click();
                return true;
              }
              for (const element of root.querySelectorAll('*')) {
                if (element.shadowRoot) roots.push(element.shadowRoot);
              }
            }
            return false;
            """
        )
    )


def open_pdf_viewer_for_toolbar_download(driver: Any, arnumber: str) -> None:
    """Give the official PDF viewer a bounded chance to render its toolbar."""
    try:
        driver.set_page_load_timeout(20)
    except Exception:
        pass
    try:
        # Unlike the asynchronous URL hand-off, this bounded navigation is a
        # fallback specifically for IEEE PDFs that render in Chrome's viewer.
        driver.get(raw_pdf_url(arnumber))
    except Exception:
        # A native browser download can intentionally interrupt navigation.
        pass
    finally:
        try:
            driver.set_page_load_timeout(300)
        except Exception:
            pass


def click_native_save_dialog() -> bool:
    """Confirm only a visible Windows Save As dialog created by Chrome's PDF viewer."""
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    matching_dialogs: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def visit(hwnd: int, _parameter: int) -> bool:
        class_name = ctypes.create_unicode_buffer(256)
        title = ctypes.create_unicode_buffer(512)
        user32.GetClassNameW(hwnd, class_name, len(class_name))
        user32.GetWindowTextW(hwnd, title, len(title))
        visible = bool(user32.IsWindowVisible(hwnd))
        title_text = title.value.lower()
        if (
            visible
            and class_name.value == "#32770"
            and ("save" in title_text or "保存" in title.value or "另存为" in title.value)
        ):
            matching_dialogs.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    if len(matching_dialogs) != 1:
        return False
    save_button = user32.GetDlgItem(matching_dialogs[0], 1)  # IDOK, the standard Save button.
    if not save_button or not user32.IsWindowEnabled(save_button):
        return False
    user32.SendMessageW(save_button, 0x00F5, 0, 0)  # BM_CLICK
    return True


def trigger_pdf_viewer_save_shortcut(driver: Any) -> bool:
    """Use the standard PDF-viewer Save shortcut, then confirm its native dialog."""
    try:
        # DevTools input is delivered to Chrome's internal PDF target, while
        # WebDriver Actions can remain focused on the outer document.
        driver.execute_cdp_cmd(
            "Input.dispatchKeyEvent",
            {
                "type": "rawKeyDown",
                "windowsVirtualKeyCode": 83,
                "code": "KeyS",
                "key": "s",
                "modifiers": 2,
            },
        )
        driver.execute_cdp_cmd(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "windowsVirtualKeyCode": 83, "code": "KeyS", "key": "s", "modifiers": 2},
        )
        time.sleep(0.8)
        return click_native_save_dialog()
    except Exception:
        return False


def trigger_chrome_download(driver: Any, arnumber: str, download_dir: Path) -> str:
    """Start one official PDF transfer in the authenticated IEEE page context."""
    original = driver.current_window_handle
    driver.execute_script("window.open('about:blank', '_blank')")
    driver.switch_to.window(driver.window_handles[-1])
    succeeded = False
    try:
        download_dir.mkdir(parents=True, exist_ok=True)
        # Page.setDownloadBehavior is target-scoped, so each parallel PDF gets
        # an isolated directory instead of relying on guessed Chrome filenames.
        driver.execute_cdp_cmd(
            "Page.setDownloadBehavior",
            {"behavior": "allow", "downloadPath": str(download_dir.resolve())},
        )
        navigate_with_retry(driver, f"https://ieeexplore.ieee.org/document/{arnumber}")
        driver.set_script_timeout(120)
        result = driver.execute_async_script(
            """
            const [url, filename, done] = arguments;
            fetch(url, {credentials: 'include'})
              .then(async response => {
                const contentType = response.headers.get('content-type') || '';
                if (!response.ok || !contentType.toLowerCase().includes('pdf')) {
                  done({ok: false, status: response.status, contentType});
                  return;
                }
                const blob = await response.blob();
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
            raw_pdf_url(arnumber),
            f"{arnumber}.pdf",
        )
        if not isinstance(result, dict) or not result.get("ok"):
            raise NonPdfResponseError(f"IEEE did not return a downloadable PDF: {result!r}")
        succeeded = True
        return driver.current_window_handle
    finally:
        if not succeeded and driver.current_window_handle != original:
            try:
                driver.close()
            except Exception:
                pass
        driver.switch_to.window(original)


def close_download_tab(driver: Any, handle: str) -> None:
    """Close an agent-created tab only after its download worker has finished."""
    try:
        if handle not in driver.window_handles:
            return
        original = driver.current_window_handle
        driver.switch_to.window(handle)
        driver.close()
        if original in driver.window_handles:
            driver.switch_to.window(original)
    except Exception:
        # Download cleanup must never hide a validated or retryable job result.
        return


def has_pdf_trailer(path: Path) -> bool:
    """Reject a still-growing/truncated PDF even if its header is present."""
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 1024))
            return b"%%EOF" in stream.read()
    except OSError:
        return False


def has_pdf_header(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            return stream.read(8).startswith(b"%PDF-")
    except OSError:
        return False


def backup_invalid_output(path: Path) -> Path:
    """Preserve a bad final artifact before allowing a verified replacement."""
    if not path.is_file():
        raise FileNotFoundError(path)
    backup = path.with_name(f"{path.name}.invalid.{int(time.time())}.{uuid.uuid4().hex[:8]}")
    os.replace(path, backup)
    return backup


def wait_and_archive(
    job: DownloadJob,
    staging_dir: Path,
    output_dir: Path,
    started_ns: int,
    timeout: float,
    stalled_timeout: float,
    cancelled: threading.Event,
) -> dict[str, Any]:
    """Claim the matching stable PDF, verify it, and atomically publish it."""
    deadline = time.monotonic() + timeout
    seen: dict[Path, tuple[int, int, float]] = {}
    partial_seen: dict[Path, tuple[int, int, float]] = {}
    native_artifact_seen = False
    no_artifact_started = time.monotonic()
    destination = output_dir / job.filename
    while time.monotonic() < deadline:
        if cancelled.is_set():
            raise RuntimeError("Download dispatch was cancelled")
        now = time.monotonic()
        for candidate in staging_dir.glob("*"):
            if not candidate.is_file():
                continue
            if candidate.stat().st_mtime_ns < started_ns:
                continue
            native_artifact_seen = True
            if candidate.suffix.lower() in PARTIAL_SUFFIXES:
                current = (candidate.stat().st_size, candidate.stat().st_mtime_ns)
                previous = partial_seen.get(candidate)
                if previous is None or previous[:2] != current:
                    partial_seen[candidate] = (*current, now)
                elif now - previous[2] >= stalled_timeout:
                    raise StalledDownloadError(
                        f"Chrome transfer stalled for {now - previous[2]:.0f}s: {candidate.name}"
                    )
                continue
            if candidate.suffix.lower() != ".pdf" or candidate.stat().st_mtime_ns < started_ns:
                continue
            current = (candidate.stat().st_size, candidate.stat().st_mtime_ns)
            previous = seen.get(candidate)
            if previous is None or previous[:2] != current:
                seen[candidate] = (*current, now)
                continue
            if now - previous[2] < 2:
                continue
            if not has_pdf_header(candidate):
                raise NonPdfResponseError(f"Expected a PDF but received another response: {candidate.name}")
            if not has_pdf_trailer(candidate):
                raise TruncatedPdfError(f"PDF has no %%EOF trailer after stabilizing: {candidate.name}")
            try:
                result = validate_pdf(candidate, job.expected_text)
            except Exception as exc:
                raise InvalidPdfError(f"PDF validation failed: {candidate.name}: {exc}") from exc
            if not result["expected_text_match"]:
                raise PdfContentMismatchError(
                    f"Downloaded PDF did not match the requested title: {candidate.name}"
                )
            output_dir.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                try:
                    existing = validate_pdf(destination, job.expected_text)
                except Exception:
                    backup_invalid_output(destination)
                else:
                    if existing["expected_text_match"]:
                        raise FileExistsError(f"Refusing to overwrite verified PDF: {destination}")
                    backup_invalid_output(destination)
            atomic_copy_then_remove(candidate, destination)
            return validate_pdf(destination, job.expected_text)
        if not native_artifact_seen and now - no_artifact_started >= stalled_timeout:
            raise StalledDownloadError(
                f"Chrome did not create a download artifact within {now - no_artifact_started:.0f}s"
            )
        time.sleep(1)
    raise TimeoutError(f"Timed out waiting for {job.filename} in {staging_dir}")


@dataclass
class ActiveDownload:
    job: DownloadJob
    attempt: int
    future: concurrent.futures.Future[dict[str, Any]]
    cancel: threading.Event
    tab_handle: str


def pop_next_completed(active: list[ActiveDownload]) -> ActiveDownload:
    """Return whichever active job completes first, avoiding queue head blocking."""
    completed, _ = concurrent.futures.wait(
        [item.future for item in active], return_when=concurrent.futures.FIRST_COMPLETED
    )
    index = next(index for index, item in enumerate(active) if item.future in completed)
    return active.pop(index)


def run_batch(
    jobs: list[DownloadJob],
    output_dir: Path,
    state_path: Path,
    staging_dir: Path,
    chrome_profile: Path,
    parallelism: int,
    timeout: float,
    retries: int,
    stalled_timeout: float,
    chromedriver: Path | None = None,
    proxy_server: str | None = None,
) -> dict[str, Any]:
    if not 1 <= parallelism <= 3:
        raise ValueError("parallelism must be between 1 and 3 to respect IEEE service limits")
    if retries < 0:
        raise ValueError("retries must be zero or greater")
    if stalled_timeout <= 0:
        raise ValueError("stalled_timeout must be greater than zero")
    store = StateStore(state_path, jobs)
    pending = store.pending_jobs(output_dir)
    if not pending:
        return {"status": "already_complete", "state": str(state_path), "jobs": 0}

    staging_dir.mkdir(parents=True, exist_ok=True)
    driver = create_chrome_driver(staging_dir, chrome_profile, chromedriver, proxy_server)
    failures: dict[str, str] = {}
    login_mode = ""
    try:
        navigate_with_retry(driver, IEEE_ACCESS_CHECK_URL)
        login_mode = ensure_active_institutional_access(driver)

        resolved_jobs: list[DownloadJob] = []
        for job in pending:
            if job.arnumber is None:
                try:
                    store.update(job.filename, "resolving", error=None)
                    resolved = resolve_arnumber(driver, job.title, timeout=min(timeout, 45))
                    job = DownloadJob(job.title, resolved, job.filename, job.expected_text)
                    store.update(job.filename, "pending", arnumber=resolved)
                except Exception as exc:
                    failures[job.filename] = str(exc)
                    store.update(job.filename, "failed", error=str(exc))
                    continue
            resolved_jobs.append(job)

        pending = resolved_jobs
        queued: list[tuple[DownloadJob, int]] = [(job, 0) for job in pending]
        active: list[ActiveDownload] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=parallelism) as pool:
            while queued or active:
                while queued and len(active) < parallelism:
                    job, attempt = queued.pop(0)
                    started_ns = time.time_ns()
                    cancel = threading.Event()
                    job_staging_dir = staging_dir / Path(job.filename).stem / f"attempt-{attempt + 1}"
                    future = pool.submit(
                        wait_and_archive, job, job_staging_dir, output_dir, started_ns, timeout, stalled_timeout, cancel
                    )
                    try:
                        if not has_institutional_access(driver, timeout=3):
                            login_mode = ensure_active_institutional_access(driver)
                        store.update(job.filename, "dispatching", error=None, attempt=attempt + 1)
                        tab_handle = trigger_chrome_download(driver, job.arnumber or "", job_staging_dir)
                        store.update(job.filename, "downloading")
                        active.append(ActiveDownload(job, attempt, future, cancel, tab_handle))
                    except Exception as exc:
                        cancel.set()
                        if attempt < retries:
                            store.update(job.filename, "retrying", error=error_detail(exc))
                            time.sleep(min(4, 2**attempt))
                            queued.append((job, attempt + 1))
                        else:
                            failures[job.filename] = str(exc)
                            store.update(job.filename, "failed", error=error_detail(exc))
                if not active:
                    continue
                completed = pop_next_completed(active)
                try:
                    store.update(completed.job.filename, "verified", result=completed.future.result(), error=None)
                except Exception as exc:
                    if completed.attempt < retries:
                        store.update(completed.job.filename, "retrying", error=error_detail(exc))
                        time.sleep(min(4, 2**completed.attempt))
                        queued.append((completed.job, completed.attempt + 1))
                    else:
                        failures[completed.job.filename] = str(exc)
                        store.update(completed.job.filename, "failed", error=error_detail(exc))
                finally:
                    close_download_tab(driver, completed.tab_handle)
    finally:
        driver.quit()
    return {
        "status": "completed" if not failures else "completed_with_failures",
        "state": str(state_path),
        "staging_dir": str(staging_dir),
        "login_mode": login_mode,
        "verified": len(pending) - len(failures),
        "failed": failures,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Bounded IEEE Xplore batch downloader via manual Chrome login")
    parser.add_argument("--manifest", type=Path, required=True, help="JSON jobs: title, optional arnumber, filename, expected_text")
    parser.add_argument("--output-dir", type=Path, default=Path("IEEE_Downloads"))
    parser.add_argument("--state", type=Path, default=None, help="Default: <manifest>.state.json")
    parser.add_argument("--staging-dir", type=Path, default=None, help="Default: output/.staging/<run id>")
    parser.add_argument("--chrome-profile", type=Path, default=Path(".ieee_chrome_profile"))
    parser.add_argument(
        "--chromedriver",
        type=Path,
        default=None,
        help="Optional local ChromeDriver path; otherwise Selenium's local cache is preferred.",
    )
    parser.add_argument(
        "--proxy-server",
        default=None,
        help="Optional Chrome proxy, for example http://127.0.0.1:7897.",
    )
    parser.add_argument("--parallelism", type=int, default=2, help="1-3 concurrent native Chrome downloads")
    parser.add_argument("--timeout", type=float, default=900, help="Per-PDF wait timeout in seconds")
    parser.add_argument("--retries", type=int, default=1, help="Retries per failed PDF dispatch (default: 1)")
    parser.add_argument(
        "--stalled-timeout",
        type=float,
        default=90,
        help="Retry when a Chrome partial file stops growing for this many seconds (default: 90).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    jobs = load_manifest(args.manifest.resolve())
    output_dir = args.output_dir.resolve()
    state_path = (args.state or args.manifest.with_suffix(".state.json")).resolve()
    staging_dir = (args.staging_dir or output_dir / ".staging" / uuid.uuid4().hex).resolve()
    result = run_batch(
        jobs, output_dir, state_path, staging_dir, args.chrome_profile.resolve(), args.parallelism, args.timeout,
        args.retries, args.stalled_timeout, args.chromedriver.resolve() if args.chromedriver else None,
        args.proxy_server,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"completed", "already_complete"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
