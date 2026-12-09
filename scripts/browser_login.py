#!/usr/bin/env python3
"""Open Playwright Chrome for Testing visibly for agent profile login (stdlib only).

Never launches the user's personal Google Chrome installation. Uses isolated
Playwright user-data directories under ~/.cache/playwright-claudeberg[-agy|-codex].
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

_PROFILES = {
    "claude": "playwright-claudeberg",
    "agy": "playwright-claudeberg-agy",
    "codex": "playwright-claudeberg-codex",
}

_RE_CHROMIUM_DIR = re.compile(r"^chromium-(\d+)$")


def _user_home(env: dict[str, str] | None = None, platform: str | None = None) -> Path:
    env_map = env if env is not None else os.environ
    plat = platform or sys.platform
    if plat.startswith("win"):
        home = env_map.get("USERPROFILE") or env_map.get("HOME") or os.path.expanduser("~")
    else:
        home = env_map.get("HOME") or env_map.get("USERPROFILE") or os.path.expanduser("~")
    return Path(home)


def profile_dir(profile: str, env: dict[str, str] | None = None, platform: str | None = None) -> Path:
    if profile not in _PROFILES:
        raise ValueError(f"Unknown profile: {profile}")
    return _user_home(env=env, platform=platform) / ".cache" / _PROFILES[profile]


def playwright_cache_dirs(env: dict[str, str] | None = None, platform: str | None = None) -> list[Path]:
    env_map = env if env is not None else os.environ
    plat = platform or sys.platform
    home = _user_home(env=env_map, platform=plat)
    dirs: list[Path] = []

    custom = env_map.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if custom and custom != "0":
        dirs.append(Path(os.path.expandvars(custom)).expanduser())

    if plat == "darwin":
        dirs.append(home / "Library" / "Caches" / "ms-playwright")
    elif plat.startswith("win"):
        local_app = env_map.get("LOCALAPPDATA", "").strip()
        if local_app:
            dirs.append(Path(local_app) / "ms-playwright")
        dirs.append(home / "AppData" / "Local" / "ms-playwright")
    else:
        xdg_cache = env_map.get("XDG_CACHE_HOME", "").strip()
        if xdg_cache:
            dirs.append(Path(xdg_cache) / "ms-playwright")
        dirs.append(home / ".cache" / "ms-playwright")

    # Deduplicate while preserving order.
    unique: list[Path] = []
    seen: set[str] = set()
    for d in dirs:
        key = str(d)
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def _candidate_relpaths(platform: str) -> list[str]:
    if platform == "darwin":
        return [
            "chrome-mac-arm64/Google Chrome for Testing.app",
            "chrome-mac-x64/Google Chrome for Testing.app",
            "chrome-mac/Google Chrome for Testing.app",
            "chrome-mac-arm64/Chromium.app",
            "chrome-mac-x64/Chromium.app",
            "chrome-mac/Chromium.app",
        ]
    if platform.startswith("win"):
        return [
            "chrome-win64/chrome.exe",
            "chrome-win/chrome.exe",
        ]
    return [
        "chrome-linux64/chrome",
        "chrome-linux/chrome",
    ]


def find_chromium(env: dict[str, str] | None = None, platform: str | None = None) -> Path | None:
    """Locate the newest Playwright Chrome for Testing build in ms-playwright cache."""
    plat = platform or sys.platform
    relpaths = _candidate_relpaths(plat)

    for cache_dir in playwright_cache_dirs(env=env, platform=plat):
        if not cache_dir.is_dir():
            continue
        revisions: list[tuple[int, Path]] = []
        try:
            entries = list(cache_dir.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            m = _RE_CHROMIUM_DIR.match(entry.name)
            if m:
                revisions.append((int(m.group(1)), entry))
        revisions.sort(key=lambda item: item[0], reverse=True)
        for _, rev_dir in revisions:
            for rel in relpaths:
                candidate = rev_dir / Path(rel)
                if candidate.exists():
                    return candidate
    return None


def build_launch_command(
    chromium_path: Path,
    user_data_dir: Path,
    url: str,
    platform: str | None = None,
) -> list[str]:
    plat = platform or sys.platform
    if plat == "darwin" and chromium_path.name.endswith(".app"):
        return [
            "open",
            "-na",
            str(chromium_path),
            "--args",
            f"--user-data-dir={user_data_dir}",
            "--use-mock-keychain",
            "--no-first-run",
            url,
        ]
    return [
        str(chromium_path),
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        url,
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="regista browser-login",
        description=(
            "Launch Playwright Chrome for Testing visibly with the isolated "
            "agent profile so you can sign in once."
        ),
    )
    parser.add_argument(
        "--profile",
        choices=("claude", "agy", "codex"),
        default="claude",
        help="Agent browser profile to open (default: claude).",
    )
    parser.add_argument(
        "url",
        nargs="?",
        default="about:blank",
        help="Optional URL to open (default: about:blank).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resolved launch command without starting the browser.",
    )
    args = parser.parse_args(argv)

    chromium = find_chromium()
    if chromium is None:
        sys.stderr.write(
            "Playwright Chrome for Testing was not found in the ms-playwright cache.\n"
            "Install it with:\n"
            "  npx -y playwright install chromium\n"
        )
        return 1

    pdir = profile_dir(args.profile)
    cmd = build_launch_command(chromium, pdir, args.url)

    if args.dry_run:
        print(f"Profile: {pdir}")
        print(f"Browser: {chromium}")
        print(f"Command: {' '.join(cmd)}")
        return 0

    os.makedirs(pdir, exist_ok=True)
    popen_kwargs: dict = {}
    if sys.platform.startswith("win"):
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if flags:
            popen_kwargs["creationflags"] = flags
    else:
        popen_kwargs["start_new_session"] = True

    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, **popen_kwargs)
    except OSError as exc:
        sys.stderr.write(f"Failed to launch Playwright Chrome for Testing: {exc}\n")
        return 1

    print(f"Opened Playwright Chrome for Testing ({args.profile} profile: {pdir})")
    print("Sign in and close the window when done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
