"""Real Hsl server DLL + real TCP algorithm / vision / robot integration.

Hsl SDK evidence is deliberately not described as a NetAssist GUI test.
"""
from copy import deepcopy
from pathlib import Path
import json
import os
import socket
import socketserver
import subprocess
import threading
import time

import pytest

from pallet_host.light_workbench_controller import LightWorkbenchController
from pallet_host.manual_logistics import ManualLogisticsAdapter
from pallet_host.persistence import JsonStateStore
from pallet_host.workbench_settings import (defaults,light_connection_defaults,validate_connections,
                                           validate_recipe,freeze_request,import_rows)
from pallet_host.workbench_network import ManualEndpoint
from pallet_host.plc.light import LightService
from pallet_host.plc import codec
from .plc_fixture import wait_for

HSL=Path(os.environ.get('PALLET_TEST_HSL_DLL','HslCommunication.dll'))


class HslProcess:
    def __init__(self,directory):
        self.directory=directory; directory.mkdir()
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0)); port=listener.getsockname()[1]
        self.log=(directory/'hsl.log').open('w',encoding='utf8')
        self.process=subprocess.Popen(['powershell.exe','-NoProfile','-File',str(Path(__file__).with_name('hsl_light_server.ps1')),
            '-Library',str(HSL),'-Directory',str(directory),'-Port',str(port)],stdout=self.log,stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.sequence=0
        def ready():
            if self.process.poll() is not None: raise RuntimeError((directory/'hsl.log').read_text(encoding='utf8'))
            p=directory/'ready.json'
            return json.loads(p.read_text()) if p.exists() else None
        self.ready=wait_for(ready)
    def control(self,writes=()):
        self.sequence+=1
        command=dict(id=str(self.sequence),writes=list(writes))
        p=self.directory/'command.tmp'; p.write_text(json.dumps(command),encoding='utf8')
        # Windows Get-Content briefly holds a non-delete-sharing read handle.
        deadline=time.monotonic()+2
        while True:
            try:p.replace(self.directory/'command.json');break
            except PermissionError:
                if time.monotonic()>=deadline:raise
                time.sleep(.01)
        def reply():
            p=self.directory/'reply.json'
            if p.exists():
                try:
                    value=json.loads(p.read_text(encoding='utf8'))
                    if value['id']==command['id']:return value
                except json.JSONDecodeError:pass
        return wait_for(reply)
    def close(self):
        (self.directory/'stop').touch()
        try:self.process.wait(5)
        except subprocess.TimeoutExpired:self.process.terminate();self.process.wait(5)
        self.log.close()


class Peer(socketserver.ThreadingTCPServer):
    allow_reuse_address=True
    daemon_threads=True
    def __init__(self,delimiter=b'\n'):
        outer=self
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                outer.peer=self.request
                data=b''
                while True:
                    chunk=self.request.recv(4096)
                    if not chunk:break
                    data+=chunk
                    while delimiter in data:
                        message,data=data.split(delimiter,1);outer.messages.append(message.decode())
        self.peer=None;self.messages=[]
        super().__init__(('127.0.0.1',0),Handler)
        self.thread=threading.Thread(target=self.serve_forever,daemon=True);self.thread.start()
    def send(self,line):self.peer.sendall((line+'\n').encode())
    def close(self):
        if self.peer:
            try:self.peer.shutdown(socket.SHUT_RDWR)
            except OSError:pass
            self.peer.close()
        self.shutdown();self.server_close();self.thread.join(3)


@pytest.mark.skipif(not HSL.is_file(),reason='Hsl SDK not installed on this host')
def test_excel_algorithm_two_stations_target_switch_and_scan_observation(tmp_path):
    from openpyxl import Workbook
    from palletizing_algorithm.service import AlgorithmTCPServer,ServiceConfig,TaskManager
    hsl=HslProcess(tmp_path/'hsl'); vision=Peer(); robot=Peer(b';'); endpoints=[]
    manager=TaskManager(ServiceConfig(host='127.0.0.1',port=0,state_directory='algorithm_state',
        input_directory=str(tmp_path/'orders'),output_directory=str(tmp_path/'results'),
        material_master_path=None,max_workers=1),tmp_path)
    server=AlgorithmTCPServer(('127.0.0.1',0),manager)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    data=light_connection_defaults();data['plc'].update(port=hsl.ready['port'],write_enabled=True)
    cfg=validate_connections(data)
    recipe=defaults();recipe['pallet'].update(length_mm=220,width_mm=180,max_height_mm=130)
    recipe['gripper'].update(length_mm=100,width_mm=80,horizontal_clearance_mm=0,geometry_mode='variable_minimum')
    recipe['tool'].update(min_l=100,min_w=80,offset_l=-5,offset_w=-5)
    recipe['settings'].update(worker_count=1)
    book=Workbook();book.active.append(['纸箱规格','长','宽','高','数量'])
    for row in [('A',100,80,60,8),('B',120,90,60,2)]:book.active.append(list(row))
    source=tmp_path/'own_order.xlsx';book.save(source);book.close()
    recipe['rows']=import_rows(source)
    cat,tool=validate_recipe(recipe,require_order=True)
    c=LightWorkbenchController(dict(auto_start_on_blocked=False,algorithm_poll_seconds=.1,
        timeouts=dict(algorithm_seconds=60,vision_seconds=30,robot_seconds=30)),
        JsonStateStore(tmp_path/'host.json'),ManualLogisticsAdapter(),plc_config=cfg,tool=tool,catalog=cat)
    try:
        c.plc_service=LightService(cfg,c._status_callback());c._plc_manual_enabled=True;c.start_plc()
        wait_for(lambda:c.plc_view()['ready']) # Zero initialization; no heartbeat/session.
        for name,port,receive in [('algorithm',server.server_address[1],c.handle_algorithm_line),
                                  ('vision',vision.server_address[1],c.handle_vision_line),
                                  ('robot',robot.server_address[1],c.handle_robot_line)]:
            ep=ManualEndpoint(name,receive,c.set_connection,lambda *_:None)
            ep.connect(dict(host='127.0.0.1',port=port,reconnect=False,send_terminator=';' if name=='robot' else '\n',receive_terminator='\n'))
            endpoints.append(ep)
        wait_for(lambda:all(c.connections.values()))
        c.set_senders(endpoints[1].send,endpoints[2].send,endpoints[0].send)
        prepared=freeze_request(recipe,tmp_path/'requests')
        c.set_recipe_request(prepared,cat,tool); task=c.request_new_order()
        wait_for(lambda:c.algorithm_operation is None,60)
        assert not c._job(task).error
        stations=[s for s in c.stations.values() if s.plan]
        assert len(stations)==2
        executed=[]; last_photo=0; last_task=0; scan_seq=0; target_keys=[]; photo_targets=[]; robot_frames=[]; placed_heights={}
        for _ in range(3000):
            for s in c.stations.values():
                if s.requested_source_spec and not s.source_ready:c.mark_source_ready(s.station_id)
                if s.requested_output_pallet and not s.output_ready:c.mark_output_ready(s.station_id)
                if s.state.value=='CLEARING':
                    if s.source_clear_pending:c.mark_source_cleared(s.station_id)
                    if s.output_clear_pending:c.mark_output_cleared(s.station_id)
            while last_photo<len(vision.messages):
                sid=c.vision_operation['station_id'];station=c.stations[sid]
                placement=station.plan.placements[c.vision_operation['target_index']]
                spec=station.plan.specs[placement.spec_code]
                # Check the Hsl memory BEFORE sending any vision result back to Host.
                photo_reply=hsl.control()
                photo_words=[int.from_bytes(bytes(photo_reply['targets'][i:i+2]),'big') for i in range(0,8,2)]
                before_photo=(codec.decode(photo_words[:2],cfg.points['target_length'],cfg),
                              codec.decode(photo_words[2:],cfg.points['target_width'],cfg))
                expected=tool.targets(spec,station.plan.execution_metadata.get('gripper'))
                assert before_photo==(expected['target_length'],expected['target_width'])
                assert int.from_bytes(bytes(photo_reply['trigger']),'big')>0
                photo_targets.append(dict(station=sid,sku=placement.spec_code,targets=before_photo,
                                          request_seq=c._target_applied['request_seq']))
                vision.send('1,10,20,30,0,0,0,{:g},{:g}'.format(spec.length,spec.width));last_photo+=1
            if last_task<len(robot.messages):
                line=robot.messages[last_task];fields=line.rstrip(';').split(',');assert len(fields)==24
                sid=int(fields[0]);station=c.stations[sid];sku=station.current_placement.spec_code
                spec=station.plan.specs[sku]
                assert tuple(map(float,fields[1:4]))==(spec.length,spec.width,spec.height)
                assert tuple(map(float,fields[5:11]))==(10,20,30,0,0,0)
                assert tuple(map(float,fields[11:17]))==station.current_placement.effective_transition_pose
                assert tuple(map(float,fields[17:23]))==station.current_placement.pose
                pallet_key=(sid,station.plan.task_id,station.current_placement.pallet_no)
                assert float(fields[23])==placed_heights.get(pallet_key,0.)
                robot_frames.append(dict(sku=sku,fields=fields,raw=line))
                # Read actual Hsl memory: a target request must precede every changed global batch.
                reply=hsl.control();words=[int.from_bytes(bytes(reply['targets'][i:i+2]),'big') for i in range(0,8,2)]
                targets=(codec.decode(words[:2],cfg.points['target_length'],cfg),codec.decode(words[2:],cfg.points['target_width'],cfg))
                target_keys.append((sid,sku,targets,c._target_applied['request_seq']))
                robot.send('PICKED,{}'.format(sid));wait_for(lambda:station.inflight_index is not None)
                scan_seq+=2
                def write(name,value):
                    p=cfg.points[name];w=codec.encode(value,p,cfg)
                    return dict(address=p.address,bytes=list(b''.join(n.to_bytes(2,'big') for n in w)))
                # Failed/unknown/repeated values are observational and do not gate PLACED.
                barcode=['1020038889uKnUdV','0000000000000001','ABCDefgh12345678'][last_task%3]
                previous_seq=c.plc_view()['last_scan'].get('seq')
                # 135 contains an arbitrary legacy value and is never maintained as length.
                hsl.control([dict(address=135,bytes=[0,231]),write('scan_seq',scan_seq-1),
                             write('scan_state',3 if last_task%2 else 2),
                             dict(address=cfg.points['barcode'].address,text=barcode)])
                wait_for(lambda:c.plc_view().get('monitor_values',{}).get('scan_seq')==scan_seq-1)
                assert c.plc_view()['last_scan'].get('seq')==previous_seq
                hsl.control([write('scan_seq',scan_seq)])
                wait_for(lambda:c.plc_view()['last_scan'].get('seq')==scan_seq)
                placed_heights[pallet_key]=max(placed_heights.get(pallet_key,0.),station.current_placement.pose[2])
                robot.send('PLACED,{}'.format(sid));executed.append((sid,sku));last_task+=1
            if c._job(task).status=='DONE':break
            time.sleep(.01)
        assert c._job(task).status=='DONE' and len(executed)==10
        assert {sid for sid,_ in executed}=={1,2}
        changes=sum(i==0 or row[1:3]!=target_keys[i-1][1:3] for i,row in enumerate(target_keys))
        assert len({row[3] for row in target_keys})==changes
        events=[json.loads(s) for s in c._scan_store.read_text(encoding='utf8').splitlines()]
        assert len(events)==10
        assert all(e['barcode']=='' for e in events if e['state']==3)
        assert {e['barcode'] for e in events if e['state']==2}=={'1020038889uKnUdV','0000000000000001','ABCDefgh12345678'}
        (tmp_path/'evidence.json').write_text(json.dumps(dict(hsl_dll=str(HSL),ports=dict(hsl=hsl.ready['port'],
            vision=vision.server_address[1],robot=robot.server_address[1],algorithm=server.server_address[1]),
            executed=executed,targets=target_keys,photo_targets=photo_targets,robot_frames=robot_frames,scans=events),ensure_ascii=False,indent=2),encoding='utf8')
    finally:
        for ep in endpoints:ep.stop()
        c.shutdown();hsl.close();vision.close();robot.close();server.shutdown();server.server_close();manager.shutdown()
