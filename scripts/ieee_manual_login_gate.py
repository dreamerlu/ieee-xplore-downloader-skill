from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable


IEEE_XPLORE_URL = "https://ieeexplore.ieee.org/Xplore/home.jsp"
CONFIRMATION_TOKEN = "LOGGED_IN"
CANCEL_TOKENS = {"q", "quit", "exit"}


class LoginGateError(RuntimeError):
    """Raised when the manual institutional-login gate cannot complete."""


def _registry_chrome_candidates() -> list[Path]:
    if not sys.platform.startswith("win"):
        return []
    try:
        import winreg
    except ImportError:
        return []

    key_name = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
    candidates: list[Path] = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (0, winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(
                    hive, key_name, 0, winreg.KEY_READ | view
                ) as key:
                    value, _ = winreg.QueryValueEx(key, None)
            except OSError:
                continue
            if value:
                candidates.append(Path(os.path.expandvars(value.strip('"'))))
    return candidates


def find_chrome() -> Path | None:
    """Return a real Google Chrome executable; never select another browser."""
    candidates = _registry_chrome_candidates()
    for env_name, fallback in (
        ("LOCALAPPDATA", ""),
        ("PROGRAMFILES", r"C:\Program Files"),
        ("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
    ):
        root = os.environ.get(env_name, fallback)
        if root:
            candidates.append(
                Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"
            )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def open_ieee_xplore_in_chrome() -> Path:
    chrome = find_chrome()
    if chrome is None:
        raise LoginGateError(
            "未找到 Google Chrome；不会回退到其他浏览器。请安装 Chrome 或使用 --no-open。"
        )
    try:
        subprocess.Popen(
            [str(chrome), "--new-window", IEEE_XPLORE_URL],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise LoginGateError(f"无法启动 Google Chrome：{exc}") from exc
    return chrome


def require_manual_institutional_login(
    open_browser: bool = True,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> dict[str, str]:
    """Fail closed until the user manually confirms institutional access.

    This function does not inspect the Chrome DOM and does not read or persist
    credentials, cookies, passwords, or API keys. The returned result records
    only the user's explicit confirmation.
    """
    chrome = open_ieee_xplore_in_chrome() if open_browser else None
    output_fn("请先在 Chrome 中完成 IEEE Xplore 机构登录：")
    output_fn(f"1. 打开 {IEEE_XPLORE_URL}")
    output_fn('2. 点击页面顶部的 "Institutional Sign In" 并完成机构登录。')
    output_fn('3. 确认页面顶部显示 "Access provided by" 和正确的机构名称。')
    output_fn(
        f"完成后精确输入 {CONFIRMATION_TOKEN}；输入 q、quit 或 exit 可取消。"
    )
    output_fn("程序不会读取或保存账号、密码、Cookie 或 API 密钥，也不会自动验证 DOM。")

    while True:
        try:
            answer = input_fn("机构登录确认：")
        except (EOFError, KeyboardInterrupt) as exc:
            raise LoginGateError("输入流已结束，无法获得人工登录确认。") from exc
        if not isinstance(answer, str):
            raise LoginGateError("未获得有效的人工登录确认。")
        if answer.lower() in CANCEL_TOKENS:
            return {
                "status": "cancelled",
                "url": IEEE_XPLORE_URL,
                "method": "manual_user_confirmation",
            }
        if answer == CONFIRMATION_TOKEN:
            result = {
                "status": "success",
                "url": IEEE_XPLORE_URL,
                "method": "manual_user_confirmation",
                "confirmation": "Access provided by",
            }
            if chrome is not None:
                result["chrome"] = str(chrome)
            return result
        output_fn(f"输入无效；必须精确输入 {CONFIRMATION_TOKEN}，或输入 q/quit/exit 取消。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="开始 IEEE 下载批次前，强制要求用户在 Chrome 中人工完成机构登录。"
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="不启动新的 Chrome 窗口，只执行人工确认门禁。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = require_manual_institutional_login(open_browser=not args.no_open)
    except LoginGateError as exc:
        print(
            json.dumps({"status": "error", "reason": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
    stream = sys.stdout if result["status"] == "success" else sys.stderr
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), file=stream)
    return 0 if result["status"] == "success" else 2


if __name__ == "__main__":
    raise SystemExit(main())
