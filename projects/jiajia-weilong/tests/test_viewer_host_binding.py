import json
import threading
import time
import os
from pathlib import Path
import subprocess
import sys

import pytest
from PySide6.QtWidgets import QApplication

from palletizing_viewer.host_link import HostLinkServer,request_binding
from palletizing_viewer.qt_app import WorkbenchWindow


def status(path):
    value=dict(schema_version='1.0',host_online=True,active_station_id=None,stations={
        str(i):dict(station_id=i,state='IDLE',placed_count=0,total_boxes=0) for i in (1,2)})
    path.write_text(json.dumps(value),encoding='utf8')
    return path


def test_explicit_rebind_preserves_single_viewer_and_rejects_active_plan(tmp_path):
    app=QApplication.instance() or QApplication([])
    window=WorkbenchWindow()
    try:
        a,b=status(tmp_path/'a.json'),status(tmp_path/'b.json')
        assert not window.follow_host_check.isChecked()
        window.bind_host(a)
        assert window.follow_host_check.isChecked() and window._host_status_path==a.resolve()
        original=window._host_status_monitor
        window.bind_host(b)
        assert window._host_status_monitor is not original and window._host_status_path==b.resolve()
        window._thread=object()
        with pytest.raises(ValueError,match='正在独立规划'):
            window.bind_host(a)
        assert window._host_status_path==b.resolve()
        window._thread=None
    finally:
        window.close()


def test_local_single_instance_binding_acknowledges_success_and_failure(tmp_path, monkeypatch):
    # Windows can allow several pipe listeners with the same name. Keep this
    # test's child process away from a Viewer the operator already has open.
    import uuid
    from palletizing_viewer import host_link
    ipc_name = 'PalletizingViewer.Test.' + uuid.uuid4().hex
    monkeypatch.setattr(host_link, 'SERVER_NAME', ipc_name)
    app=QApplication.instance() or QApplication([])
    window=WorkbenchWindow()
    server=HostLinkServer(window)
    if not server.server.isListening():
        window.close()
        pytest.fail('Host link IPC name occupied during isolated test')
    try:
        path=status(tmp_path/'host.json')
        def request():
            root=Path(__file__).resolve().parents[1]
            env=dict(os.environ,PYTHONPATH=os.pathsep.join([str(root/'viewer/src'),str(root/'algorithm/src')]),PYTHONIOENCODING='utf8')
            code='from PySide6.QtCore import QCoreApplication; from palletizing_viewer import host_link; import sys,json; host_link.SERVER_NAME=sys.argv[2]; app=QCoreApplication([]); print(json.dumps(host_link.request_binding(sys.argv[1])))'
            child=subprocess.Popen([sys.executable,'-c',code,str(path),ipc_name],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                   creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            end=time.monotonic()+8
            while child.poll() is None and time.monotonic()<end:
                app.processEvents()
                time.sleep(.01)
            out,err=child.communicate(timeout=3)
            assert child.returncode==0,err.decode('utf8')
            return json.loads(out.decode('utf8'))
        assert request()=='' and window._host_status_path==path.resolve()
        window._thread=object()
        assert '正在独立规划' in request()
        window._thread=None
    finally:
        server.server.close()
        window.close()
