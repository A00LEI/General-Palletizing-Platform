from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def main() -> int:
    repository_root = Path(__file__).resolve().parents[3]
    if getattr(sys, 'frozen', False):
        from palletizing_runtime import runtime_root
        repository_root = runtime_root()
    algorithm_source = repository_root / "algorithm" / "src"
    for path in (repository_root, algorithm_source):
        value = str(path)
        if value not in sys.path:
            sys.path.insert(0, value)
    from palletizing_viewer.qt_app import main as qt_main

    parser = argparse.ArgumentParser(description="纸箱码垛三维Viewer")
    parser.add_argument(
        "--host-status",
        type=Path,
        default=(
            Path(os.environ["PALLETIZING_HOST_STATUS"])
            if os.environ.get("PALLETIZING_HOST_STATUS")
            else repository_root / 'runtime' / 'host_workbench' / 'viewer_status.json'
        ),
        help="Host发布的viewer_status.json路径",
    )
    parser.add_argument(
        "--follow-host",
        action="store_true",
        help="启动后自动跟随Host当前工位",
    )
    args = parser.parse_args()
    return int(
        qt_main(
            host_status_path=args.host_status,
            follow_host=args.follow_host,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
