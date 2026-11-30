#!/usr/bin/env python3
"""Create a Windows .url shortcut opening the IPPure local console (http://127.0.0.1:18766/)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Sequence

DEFAULT_URL = "http://127.0.0.1:18766/"
SHORTCUT_NAME = "IPPure 控制台.url"


def default_desktop_dir() -> Path:
    return Path.home() / "Desktop"


def default_start_menu_dir() -> Path:
    appdata = os.environ.get("APPDATA", "").strip()
    base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def create_url_shortcut(dest_dir: Path, url: str = DEFAULT_URL, name: str = SHORTCUT_NAME) -> Path:
    """Write a standard Windows [InternetShortcut] .url file."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / name
    content = f"[InternetShortcut]\r\nURL={url}\r\n"
    target.write_text(content, encoding="utf-8")
    return target


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 IPPure 本地控制台 .url 快捷方式")
    parser.add_argument("--url", default=DEFAULT_URL, help="控制台地址")
    parser.add_argument("--dest", type=Path, default=None, help="自定义输出目录")
    parser.add_argument("--start-menu", action="store_true", help="同时创建开始菜单快捷方式")
    args = parser.parse_args(argv)

    created: list[Path] = []
    if args.dest is not None:
        created.append(create_url_shortcut(args.dest, url=args.url))
    else:
        created.append(create_url_shortcut(default_desktop_dir(), url=args.url))
        if args.start_menu:
            created.append(create_url_shortcut(default_start_menu_dir(), url=args.url))

    for p in created:
        print(f"已生成快捷方式：{p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
