from __future__ import annotations
import argparse
import os
from pathlib import Path

def main() -> int:
    parser = argparse.ArgumentParser(description='通用码垛工作台')
    parser.add_argument('--data-dir', type=Path, help='独立数据根目录')
    args = parser.parse_args()
    if args.data_dir is not None:
        os.environ['PALLETIZING_PLATFORM_ROOT'] = str(args.data_dir.resolve())
    from palletizing_algorithm.environment import data_root
    root = data_root()
    os.environ['QML_DISK_CACHE_PATH'] = str(root / 'runtime/cache/qml')
    os.environ['QSG_RHI_DISABLE_DISK_CACHE'] = '1'
    os.environ['QT_DISABLE_SHADER_DISK_CACHE'] = '1'
    config = root / 'configs/service.json'
    if not config.exists():
        import json
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps(dict(host='127.0.0.1', port=19000,
            state_directory='../runtime/service', output_directory='../runtime/results'), indent=2), encoding='utf8')
    from .qt_app import main as run
    return run()

if __name__ == '__main__':
    raise SystemExit(main())
