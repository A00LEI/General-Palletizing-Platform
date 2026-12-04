"""Explicit local simulation entry. All endpoints are owned, ephemeral loopback ports."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'algorithm'/'src'))

if __name__ == '__main__':
    try:
        from pallet_host.plc_demo import main
        status = main()
    except Exception:
        import ctypes
        import traceback
        log = ROOT/'runtime'/'plc_simulation_start_error.log'
        log.parent.mkdir(parents=True,exist_ok=True)
        log.write_text(traceback.format_exc(),encoding='utf8')
        ctypes.windll.user32.MessageBoxW(None,'PLC本机仿真启动失败。详细信息：\n'+str(log),
                                       'PLC联动仿真',0x10)
        status = 1
    raise SystemExit(status)
