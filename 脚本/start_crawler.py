#!/usr/bin/env python3
"""Simple CLI menu for the refactored crawler."""

import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
BASE_DIR = SCRIPT_DIR.parent


def run_command(args: list[str]) -> int:
    return subprocess.call([sys.executable, *args], cwd=str(BASE_DIR))


def show_menu() -> None:
    print("=" * 50)
    print("游戏行业信息收集 - 启动器")
    print("=" * 50)
    print("1. 运行全流程 (爬虫 + Markdown + 邮件)")
    print("2. 仅运行爬虫 (daily)")
    print("3. 列出站点")
    print("4. 测试模式 (限制抓取数量)")
    print("5. 退出")


def main() -> int:
    if len(sys.argv) > 1:
        return run_command([str(SCRIPT_DIR / "test_extended_spider.py"), *sys.argv[1:]])

    while True:
        show_menu()
        choice = input("请选择(1-5): ").strip()
        if choice == "1":
            return run_command([str(SCRIPT_DIR / "auto_run.py"), "--all"])
        if choice == "2":
            return run_command(
                [str(SCRIPT_DIR / "test_extended_spider.py"), "run", "--mode", "daily", "--since-days", "3"]
            )
        if choice == "3":
            return run_command([str(SCRIPT_DIR / "test_extended_spider.py"), "list-sites"])
        if choice == "4":
            return run_command(
                [str(SCRIPT_DIR / "test_extended_spider.py"), "run", "--mode", "test", "--since-days", "3"]
            )
        if choice == "5":
            return 0
        print("Invalid option, try again.")


if __name__ == "__main__":
    raise SystemExit(main())
