"""兼容入口：保留 `python -m handwritten_lab` 调用。"""

from inkdraft_core.legacy_cli import main

if __name__ == "__main__":
    raise SystemExit(main())
