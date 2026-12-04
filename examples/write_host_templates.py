"""Create fresh loopback Host templates without reading any saved site data."""
import argparse
import json
from pathlib import Path

from pallet_host.rcs_config import rcs_defaults
from pallet_host.workbench_settings import defaults, light_connection_defaults


def main():
    project = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, nargs='?', default=project / 'runtime/host_workbench')
    directory = parser.parse_args().directory
    templates = {
        'connections.json': light_connection_defaults(),
        'recipe.json': defaults(),
        'rcs_config.json': rcs_defaults(),
    }
    paths = {directory / name: data for name, data in templates.items()}
    existing = [path for path in paths if path.exists()]
    if existing:
        parser.error('Template files already exist: ' + ', '.join(path.name for path in existing))
    directory.mkdir(parents=True, exist_ok=True)
    for path, data in paths.items():
        with path.open('x', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')


if __name__ == '__main__':
    main()
