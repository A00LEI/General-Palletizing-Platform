"""Explicit application data root. No project or user-home fallback."""
import os
from pathlib import Path


def data_root() -> Path:
    configured = os.environ.get('PALLETIZING_PLATFORM_ROOT')
    if configured:
        return Path(configured).resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / '.palletizing-platform').is_file():
            return parent
    raise RuntimeError('请通过 --data-dir 或 PALLETIZING_PLATFORM_ROOT 指定平台数据目录。')
