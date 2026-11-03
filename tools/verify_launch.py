"""Exercise the real Viewer entry and its automatic local service preparation."""
import json
import os
from pathlib import Path
import signal
import socket
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'runtime/launch_validation'


def main():
    if OUT.exists():raise RuntimeError('Launch evidence already exists; keep it and select a fresh directory.')
    OUT.mkdir(parents=True)
    config=OUT/'configs/service.json';config.parent.mkdir()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    config.write_text(json.dumps(dict(host='127.0.0.1',port=port,
        state_directory='../runtime/service',output_directory='../runtime/results')),encoding='utf8')
    os.environ['PALLETIZING_PLATFORM_ROOT']=str(OUT)
    os.environ['QT_QPA_PLATFORM']='offscreen'
    from PySide6.QtCore import QTimer
    from palletizing_viewer import qt_app as ui
    from palletizing_viewer.main import main as entry
    from palletizing_algorithm import Order,validate_result
    from palletizing_algorithm.local_service import probe
    original=ui.WorkbenchWindow
    evidence=dict(automatic_service=False,planned=False,errors=[])
    start=time.monotonic()
    class CheckedWindow(original):
        def __init__(self,**kwargs):
            super().__init__(**kwargs)
            self.orders=[Order('LAUNCH-A',200,150,100,2)]
            self._populate_orders()
            self.check_timer=QTimer(self);self.check_timer.timeout.connect(self.verify_step);self.check_timer.start(50)
            self.submitted=False
        def verify_step(self):
            if self._service_ready and not self.submitted:
                evidence['automatic_service']=True
                self.submitted=True;self.optimize_button.click()
            if self.result is not None and self._thread is None:
                evidence['errors']=validate_result(self.result)
                evidence['planned']=self.result.box_count==2 and not evidence['errors']
                self.check_timer.stop();self.close()
            elif time.monotonic()-start>60:
                evidence['errors'].append(str(self._service_state))
                self.check_timer.stop();self.close()
    ui.WorkbenchWindow=CheckedWindow
    ui.VIEWER_INSTANCE_NAME='Local\\PalletizingPlatform.ExtractionLaunchTest'
    ui.VIEWER_WINDOW_TITLE='Generic launch validation'
    sys.argv=['palletizing-viewer','--data-dir',str(OUT)]
    try:
        entry()
    finally:
        try:
            identity=probe(config)
            if Path(identity['config_path'])==config.resolve():
                os.kill(identity['pid'],signal.SIGTERM)
        except (OSError,RuntimeError):pass
        (OUT/'verification.json').write_text(json.dumps(evidence,indent=2),encoding='utf8')
    assert evidence['automatic_service'] and evidence['planned'],evidence
    print(json.dumps(evidence))

if __name__=='__main__':main()
