from pathlib import Path
import argparse
import sys

from PySide6.QtWidgets import QApplication,QMessageBox

from .app import configure_logging
from .manual_logistics import ManualLogisticsAdapter
from .persistence import JsonStateStore
from .single_instance import SingleInstanceGuard
from .light_workbench_controller import LightWorkbenchController as WorkbenchController
from .light_workbench_ui import LightHostWorkbenchWindow as HostWorkbenchWindow
from .plc.light import migrate_connections
from .workbench_settings import validate_connections,validate_recipe


def main():
    parser=argparse.ArgumentParser(description='纸箱码垛上位机（手动设备联调）')
    parser.add_argument('--config',type=Path,help='显式使用旧版配置入口')
    args=parser.parse_args()
    if args.config is not None:
        from .app import main as legacy_main
        return legacy_main()
    root=next((p for anchor in (Path(__file__).resolve(),Path(sys.executable).resolve()) for p in anchor.parents
               if (p/'deployment/service_control.py').is_file()),Path(__file__).resolve().parents[2])
    if getattr(sys, 'frozen', False):
        from palletizing_runtime import runtime_root
        root = runtime_root()
    guard=SingleInstanceGuard('Local\\JiajiaWeilong.PalletHost','纸箱码垛上位机')
    if not guard.acquire():
        if not guard.activate_existing_window():
            app=QApplication.instance() or QApplication([])
            QMessageBox.information(None,'已有上位机运行','检测到旧版或尚在启动的Host。请保存并关闭旧窗口后重新打开；未自动中断任何任务。')
        return 0
    try:
        config=dict(application=dict(window_title='纸箱码垛上位机'),
            auto_start_on_blocked=False,algorithm_poll_seconds=.3,
            paths=dict(log='runtime/host_workbench/host.log'),
            timeouts=dict(algorithm_seconds=86400,vision_seconds=180,robot_seconds=180),
            recognition_retry_limit=3)
        configure_logging(root,config)
        app=QApplication.instance() or QApplication([])
        store=JsonStateStore(root/'runtime/host_workbench/state.json')
        context=(store.load() or {}).get('workbench_active')
        kwargs={}
        if context:
            context['connections']=migrate_connections(context['connections'])
            plc=validate_connections(context['connections'])
            catalog,tool=validate_recipe(context['recipe'],use_barcode_catalog=False)
            kwargs=dict(plc_config=plc,catalog=catalog,tool=tool)
        controller=WorkbenchController(config,store,ManualLogisticsAdapter(),
            viewer_status_path=root/'runtime/host_workbench/viewer_status.json',**kwargs)
        window=HostWorkbenchWindow(controller,config,root=root)
        window.show()
        return int(app.exec())
    finally:
        guard.release()
