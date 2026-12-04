from __future__ import annotations

import ctypes
from datetime import datetime
import faulthandler
import os
import sys
from pathlib import Path
import tempfile
import traceback

base = Path(__file__).resolve().parent
for path in (base / "src", base.parent / "algorithm" / "src", base.parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

LOG_PATH = base.parent / "runtime" / "logs" / "viewer_startup.log"


def _show_startup_error(message: str) -> None:
    """Show an error even when launched by pythonw without a console."""
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(0, message, "Viewer 启动失败", 0x10)
    else:
        print(message, file=sys.stderr)


def _open_startup_log():
    candidates = (
        LOG_PATH,
        Path(tempfile.gettempdir()) / "palletizing_viewer_startup.log",
    )
    last_error = None
    for path in candidates:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            return path.open("a", encoding="utf-8", buffering=1)
        except OSError as exc:
            last_error = exc
    assert last_error is not None
    raise last_error


def run(*, check_only: bool = False) -> int:
    try:
        log_file = _open_startup_log()
    except OSError as exc:
        _show_startup_error("无法创建 Viewer 启动日志：\n{}".format(exc))
        return 1
    with log_file as log:
        active_log_path = Path(log.name)
        faulthandler.enable(log, all_threads=True)
        log.write(
            "\n[{}] Viewer bootstrap; python={}; cwd={}\n".format(
                datetime.now().astimezone().isoformat(),
                sys.executable,
                Path.cwd(),
            )
        )
        try:
            import PySide6
            import openpyxl
            from PySide6 import QtQuick3D  # noqa: F401
            from palletizing_viewer.main import main

            log.write(
                "dependencies OK; PySide6={}; QtQuick3D=available; openpyxl={}\n".format(
                    PySide6.__version__,
                    openpyxl.__version__,
                )
            )
            if check_only:
                print("Viewer startup check passed")
                return 0
            exit_code = int(main())
            log.write("Viewer exited with code {}\n".format(exit_code))
            return exit_code
        except Exception as exc:
            traceback.print_exc(file=log)
            message = (
                "Viewer 未能启动。\n\n"
                "{}: {}\n\n"
                "完整错误日志：\n{}"
            ).format(type(exc).__name__, exc, active_log_path)
            _show_startup_error(message)
            return 1


if __name__ == "__main__":
    check_only = "--check" in sys.argv[1:]
    if check_only:
        sys.argv.remove("--check")
    raise SystemExit(run(check_only=check_only))
