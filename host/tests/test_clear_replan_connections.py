import json
import time
from threading import Thread,Event
from PySide6.QtWidgets import QApplication,QMessageBox

from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from .test_abandon_tasks import controller,ROOT
from .test_light_plc import Rig
from .test_light_plc_tcp import HslProcess,Peer,HSL
from .test_manual_workbench import wait_gui
from pallet_host.plc.light import LightService
import pytest


def test_buttons_restore_when_a_new_order_releases_stop(tmp_path):
    QApplication.instance() or QApplication([])
    c=controller(tmp_path)
    w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        c.request_dispatch_stop();w.refresh_workbench()
        assert not w.station_widgets[1]['buttons']['来料到位'].isEnabled()
        c._dispatch_stop.clear() # The transition performed by explicit new-order submission.
        w.refresh_workbench()
        for widgets in w.station_widgets.values():
            assert widgets['buttons']['来料到位'].isEnabled()
            assert widgets['buttons']['空托盘到位'].isEnabled()
    finally:w.close()


def test_stop_preserves_the_connected_plc_polling_worker(tmp_path):
    rig=Rig(tmp_path,auto_ready=False)
    service=rig.c.plc_service
    try:
        rig.c.request_dispatch_stop()
        rig.c.settle_dispatch_stop()
        assert rig.c.plc_service is service
        assert service.thread.is_alive() and not service.stop_event.is_set()
    finally:rig.close()


def test_old_plc_write_cannot_commit_after_pause_and_resume(tmp_path):
    rig=Rig(tmp_path,auto_ready=False)
    entered,release=Event(),Event()
    original=rig.transport.write_values
    replies=[]
    def hold(values):
        original(values)
        if 'target_length' in values and not entered.is_set():
            entered.set();release.wait(5)
    rig.transport.write_values=hold
    service=rig.c.plc_service
    try:
        service.submit(50,dict(target_length=300,target_width=200),lambda *x:replies.append(('old',x)))
        assert entered.wait(2)
        service.suspend_writes();service.resume_writes()
        service.submit(51,dict(target_length=320,target_width=210),lambda *x:replies.append(('new',x)))
        release.set()
        from .plc_fixture import wait_for
        wait_for(lambda:len(replies)==2)
        assert replies[0][0]=='old' and not replies[0][1][0]
        assert replies[1]==('new',(True,''))
        assert [value['tool_request_seq'] for value in rig.transport.writes if 'tool_request_seq' in value]==[51]
        assert service.thread.is_alive() and rig.c.plc_view()['connected']
    finally:release.set();rig.close()


@pytest.mark.skipif(not HSL.is_file(),reason='Hsl SDK not installed')
def test_gui_clear_replan_keeps_all_connections_and_completes_order(tmp_path,monkeypatch):
    from palletizing_algorithm.service import AlgorithmTCPServer,ServiceConfig,TaskManager
    QApplication.instance() or QApplication([])
    hsl=HslProcess(tmp_path/'hsl');vision=Peer();robot=Peer(b';')
    manager=TaskManager(ServiceConfig(host='127.0.0.1',port=0,state_directory='algorithm_state',
        input_directory=str(tmp_path/'orders'),output_directory=str(tmp_path/'results'),material_master_path=None,max_workers=1),tmp_path)
    server=AlgorithmTCPServer(('127.0.0.1',0),manager)
    worker=Thread(target=server.serve_forever,daemon=True);worker.start()
    c=controller(tmp_path)
    w=LightHostWorkbenchWindow(c,{},root=tmp_path,workdir=tmp_path,auto_prepare=False)
    monkeypatch.setattr(QMessageBox,'question',lambda *args:QMessageBox.Yes)
    ports=dict(algorithm=server.server_address[1],vision=vision.server_address[1],robot=robot.server_address[1])
    try:
        recipe=w.recipe
        recipe['pallet'].update(length_mm=100,width_mm=80,max_height_mm=60)
        recipe['gripper'].update(length_mm=100,width_mm=80,horizontal_clearance_mm=0)
        recipe['tool'].update(commissioned=True,min_l=100,min_w=80,offset_l=0,offset_w=0)
        recipe['settings'].update(worker_count=1)
        recipe['rows']=[dict(sku=sku,length_mm=100,width_mm=80,height_mm=60,quantity=1) for sku in ('A','B')]
        w._fill_rows()
        for name,port in ports.items():
            w.connection_fields[name]['port'].setValue(port)
            w.connection_fields[name]['receive_terminator'].setText('\\n')
            if name=='vision':w.connection_fields[name]['send_terminator'].setText('\\n')
            w.connect_endpoint(name);wait_gui(lambda:not w._busy)
        w.connection_fields['plc']['port'].setValue(hsl.ready['port'])
        w.connection_fields['plc']['write_enabled'].setChecked(True)
        w.connect_endpoint('plc');wait_gui(lambda:not w._busy and c.plc_view()['ready'])
        wait_gui(lambda:all(c.connections.values()))
        clients={name:ep.client for name,ep in w.endpoints.items()}
        service=c.plc_service
        def plan():
            w.start_order();wait_gui(lambda:not w._busy and c.algorithm_operation is None and any(s.plan for s in c.stations.values()),timeout=30)
            assert not c.jobs[-1].error,c.jobs[-1].error
            w.refresh_workbench()
            for sid in (1,2):
                assert w.station_widgets[sid]['buttons']['来料到位'].isEnabled()
                assert w.station_widgets[sid]['buttons']['空托盘到位'].isEnabled()
        plan()
        for repeat in range(2):
            w._clear_state();wait_gui(lambda:not w._stop_jobs)
            assert c.dispatch_stopped and all(c.connections.values())
            assert all(w.endpoints[name].client is client and client.connected for name,client in clients.items())
            assert c.plc_service is service and service.thread.is_alive() and c.plc_view()['ready']
            seq=2*(repeat+1)
            hsl.control([dict(address=133,bytes=list((seq-1).to_bytes(4,'big'))),
                         dict(address=129,bytes=[0,2]),dict(address=136,text='1020038889uKnUdV'),
                         dict(address=133,bytes=list(seq.to_bytes(4,'big')))])
            wait_gui(lambda:c.plc_view()['last_scan'].get('seq')==seq)
            assert c.plc_view()['last_scan']['barcode']=='1020038889uKnUdV'
            assert all(not widgets['buttons']['来料到位'].isEnabled() for widgets in w.station_widgets.values())
            plan()
            assert not c.dispatch_stopped and not service.write_inhibit.is_set()
        for sid in (1,2):
            n=len(vision.messages);tasks=len(robot.messages)
            w.station_widgets[sid]['buttons']['来料到位'].click()
            w.station_widgets[sid]['buttons']['空托盘到位'].click()
            wait_gui(lambda:len(vision.messages)>n)
            vision.send('1,10,20,30,0,0,0,100,80')
            wait_gui(lambda:len(robot.messages)>tasks)
            assert len(robot.messages[-1].split(','))==24
            robot.send('PICKED,'+str(sid));wait_gui(lambda:c.stations[sid].inflight_index==0)
            robot.send('PLACED,'+str(sid));wait_gui(lambda:c.stations[sid].cursor==1)
            w.station_widgets[sid]['buttons']['来料已清'].click()
            w.station_widgets[sid]['buttons']['成品已清'].click()
        wait_gui(lambda:c.jobs[-1].status=='DONE')
        assert all(c.connections.values()) and c.plc_service is service
        (tmp_path/'ui_repeat_evidence.json').write_text(json.dumps(dict(clears=2,plans=3,connections_retained=True,
            buttons_restored=True,placed=2,robot_fields=24)),encoding='utf8')
    finally:
        w.close();server.shutdown();server.server_close();manager.shutdown();worker.join(3)
        vision.close();robot.close();hsl.close()
