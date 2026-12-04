"""Normal manual-commissioning Host entry; never starts equipment simulators."""
from pathlib import Path


if __name__=='__main__':
    try:
        from pallet_host.workbench import main
        result=main()
    except Exception:
        import ctypes
        import traceback
        root=Path(__file__).resolve().parents[1]
        path=root/'runtime/logs/host_workbench_startup.log'
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(traceback.format_exc(),encoding='utf8')
        ctypes.windll.user32.MessageBoxW(None,'上位机启动失败，详情见：\n'+str(path),'上位机',0x10)
        result=1
    raise SystemExit(result)
