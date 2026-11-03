import os
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent
for component in ('algorithm', 'viewer'):
    sys.path.insert(0, str(ROOT / component / 'src'))
os.environ['PALLETIZING_PLATFORM_ROOT'] = str(ROOT)
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ['QML_DISK_CACHE_PATH'] = str(ROOT / 'runtime/cache/qml')
os.environ['QSG_RHI_DISABLE_DISK_CACHE'] = '1'
os.environ['QT_DISABLE_SHADER_DISK_CACHE'] = '1'
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
os.environ['PYTHONIOENCODING'] = 'utf-8'
os.environ['TEMP'] = os.environ['TMP'] = str(ROOT / 'runtime/temp')
(ROOT / 'runtime/temp').mkdir(parents=True, exist_ok=True)
