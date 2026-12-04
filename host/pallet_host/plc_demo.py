"""Isolated software rig: real TCP algorithm/vision/robot plus process Modbus PLC.

Imported only by the explicit simulation entry; normal Host has no algorithm dependency.
"""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import socketserver
import threading
import time

from .agv import SimulatedAGVAdapter
from .persistence import JsonStateStore
from .plc.config import read_json
from .plc.sim_process import SimulatorProcess
from .plc_factory import create_controller
from .plc_test_controller import PlcTestController
from .plc_test_settings import validate_settings

_SCAN_NAMES = dict(correct='正确码',other='其他SKU条码',unknown='未知码',failed='读码失败')


class SimulationRig:
    def __init__(self, directory, project_root, *, rows=None, pallet=None, interactive=False):
        from openpyxl import Workbook
        from palletizing_algorithm.service import AlgorithmTCPServer, ServiceConfig, TaskManager
        self.directory, self.root = Path(directory).resolve(), Path(project_root).resolve()
        if self.directory.exists():
            raise ValueError('联动仿真必须使用新的运行目录')
        self.directory.mkdir(parents=True)
        self.stop_event = threading.Event()
        self.servers, self.threads, self.clients = [], [], []
        self.errors, self.robot_tasks, self.completed = [], [], []
        self._fault_lock = threading.Lock()
        self.next_scan = ''
        self.automatic_scan = True
        self.pending_scan = None
        self.scan_notice = ''
        self.scan_events = []
        self._last_emitted = None
        self.controller = self.manager = self.plc = None
        try:
            orders, results = self.directory/'orders', self.directory/'results'
            orders.mkdir()
            results.mkdir()
            if not interactive or rows is not None:
                book = Workbook()
                book.active.append(['纸箱规格','长','宽','高','数量'])
                for row in rows or [('DEMO-A',100,80,60,2),('DEMO-B',120,90,80,1)]:
                    book.active.append(list(row))
                book.save(orders/'plc_demo.xlsx')
                book.close()
            self.plc = SimulatorProcess(self.directory/'plc')
            profile_root = self.root/'host'/'profiles'
            self.config = read_json(profile_root/'plc_simulation.json')
            self.config['order_exchange'] = dict(input_directory=str(orders),output_directory=str(results))
            self.config['timeouts'] = dict(vision_seconds=120,robot_seconds=120,algorithm_seconds=600)
            self.config['plc']['port'] = self.plc.ready['port']
            self.config['plc']['phase_seconds'] = 120
            self.config['paths'] = {k:str(self.directory/v) for k,v in
                                    dict(state='host_state.json',viewer_status='viewer_status.json',log='host.log').items()}
            defaults = dict(pallet=pallet or dict(length_mm=600,width_mm=500,max_height_mm=800),
                            gripper=dict(length_mm=300,width_mm=200,horizontal_clearance_mm=0,
                                         contact_height_mm=20,body_height_mm=20),
                            settings=dict(worker_count=1,time_limit_seconds=None,max_search_nodes=None))
            service_config = ServiceConfig(host='127.0.0.1',port=0,state_directory='algorithm_state',
                input_directory=str(orders),output_directory=str(results),material_master_path=None,
                max_workers=1,default_plan=defaults)
            self.manager = TaskManager(service_config,self.directory)
            algorithm = AlgorithmTCPServer(('127.0.0.1',0),self.manager)
            self._start_server(algorithm)
            self.config['pallet_algorithm'].update(port=algorithm.server_address[1],send_terminator='\n',receive_terminator='\n')
            self.controller = create_controller(self.config,JsonStateStore(self.directory/'host_state.json'),
                SimulatedAGVAdapter(),base_directory=profile_root,viewer_status_path=self.directory/'viewer_status.json',
                controller_class=PlcTestController)
            self.controller.interactive_only = interactive
            rig = self
            class Vision(socketserver.StreamRequestHandler):
                def handle(self):
                    for raw in self.rfile:
                        try:
                            station_id = int(raw.decode().strip().split(',')[-1])
                            time.sleep(0.03)  # Let the Host record the request before responding.
                            with rig.controller.lock:
                                op = rig.controller.vision_operation
                                if not op or op.get('station_id') != station_id:
                                    continue
                                station = rig.controller.stations[station_id]
                                box = station.plan.placements[op['target_index']]
                                spec = station.plan.specs[box.spec_code]
                                reply = '1,10,20,30,0,0,0,{:g},{:g}\n'.format(spec.length,spec.width)
                            self.wfile.write(reply.encode())
                            self.wfile.flush()
                        except Exception as error:
                            rig.errors.append('vision: '+str(error))
                            break
            class Robot(socketserver.StreamRequestHandler):
                def handle(self):
                    for raw in self.rfile:
                        try:
                            fields = raw.decode().strip().rstrip(';').split(',')
                            if len(fields) != 24:
                                raise ValueError('机器人任务必须24字段')
                            rig.robot_tasks.append(fields)
                            station_id = int(fields[0])
                            time.sleep(0.03)
                            rig.plc.control('picked')
                            self.wfile.write(('PICKED,{}\n'.format(station_id)).encode())
                            self.wfile.flush()
                            last_attempt = None
                            while not rig.stop_event.wait(0.02):
                                with rig.controller.lock:
                                    cycle = deepcopy(rig.controller.interlock.owner)
                                if not cycle or cycle.station != station_id:
                                    raise ValueError('机器人仿真丢失周期归属')
                                if cycle.phase == 'scan' and cycle.attempt != last_attempt:
                                    decision = rig.take_scan(cycle)
                                    if decision is not None:
                                        rig.plc.control('scan',**decision)
                                        last_attempt = cycle.attempt
                                state = rig.plc.control('status')['values']
                                if state['permit_consumed'] and state['permit_cycle'] == cycle.cycle:
                                    rig.plc.control('placed')
                                    self.wfile.write(('PLACED,{}\n'.format(station_id)).encode())
                                    self.wfile.flush()
                                    rig.completed.append(dict(station=station_id,cycle=cycle.cycle,sku=cycle.sku))
                                    break
                        except Exception as error:
                            if not rig.stop_event.is_set():
                                rig.errors.append('robot: '+str(error))
                            break
            class Server(socketserver.ThreadingTCPServer):
                daemon_threads = True
                allow_reuse_address = False
            for key, handler in [('vision',Vision),('robot',Robot)]:
                server = Server(('127.0.0.1',0),handler)
                self._start_server(server)
                self.config[key].update(port=server.server_address[1],send_terminator='\n' if key=='vision' else ';\n',receive_terminator='\n')
            (self.directory/'run_config.json').write_text(json.dumps(self.config,ensure_ascii=False,indent=2),encoding='utf8')
        except Exception:
            self.close()
            raise

    def _start_server(self, server):
        self.servers.append(server)
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        self.threads.append(thread)
        thread.start()

    def queue_scan(self,kind,*,sku='',barcode=''):
        if kind not in {'correct','other','unknown','failed'}:
            raise ValueError('未知扫码模拟方式')
        with self.controller.lock:
            owner = self.controller.interlock.owner
            identity = (owner.cycle,owner.attempt) if owner else None
            if owner and owner.phase not in {'vision','arm','picked','scan'}:
                raise ValueError('当前周期不能再发送扫码，请等待结果或先重读当前箱')
            if kind=='other':
                if barcode not in self.controller.catalog.materials.get(sku,[]):
                    raise ValueError('所选条码不属于当前测试生效的SKU目录')
                if owner and owner.sku==sku:
                    raise ValueError('错码测试必须选择不同于当前计划的SKU')
            with self._fault_lock:
                if identity and identity==self._last_emitted:
                    raise ValueError('本次扫码已发送，请等待校验结果；不能给下一箱遗留模拟指令')
                self.pending_scan = dict(kind=kind,sku=sku,barcode=barcode,identity=identity)
                self.scan_notice = '已准备下一次扫码：'+_SCAN_NAMES[kind]

    def take_scan(self,cycle):
        with self._fault_lock:
            legacy,self.next_scan = self.next_scan,''
            decision,self.pending_scan = self.pending_scan,None
            if legacy:
                decision = dict(kind='unknown' if legacy=='wrong' else legacy)
            if decision is None:
                if not self.automatic_scan:
                    return None
                decision = dict(kind='correct')
            kind = decision['kind']
            identity = (cycle.cycle,cycle.attempt)
            if decision.get('identity') and decision['identity']!=identity:
                self.scan_notice = '先前扫码指令已过期，请为当前箱重新选择；等待手动扫码'
                self.automatic_scan = False
                return None
            catalog = self.controller.catalog
            code = catalog.materials[cycle.sku][0]
            if kind=='other':
                if decision['sku']==cycle.sku or not catalog.match(decision['sku'],decision['barcode']):
                    self.scan_notice = '所选SKU不是当前箱的其他SKU，请重新选择；等待手动扫码'
                    self.automatic_scan = False
                    return None
                code = decision['barcode']
            elif kind=='unknown':
                code = 'UNKNOWN-DEMO'
                while code in catalog.by_barcode:
                    code += '-X'
            self.scan_notice = '已发送：'+_SCAN_NAMES[kind]+' · '+code
            self._last_emitted = identity
            self.scan_events.append(dict(cycle=cycle.cycle,attempt=cycle.attempt,expected=cycle.sku,
                                         barcode=code,kind=kind))
            return dict(barcode=code,failed=kind=='failed')

    def idle_for_settings(self):
        c = self.controller
        with c.lock:
            return (not c.interlock.owner and c.algorithm_operation is None
                    and not c._pending_pallet_plans and all(s.plan is None and s.state.value=='IDLE' for s in c.stations.values()))

    def start_prepared(self,prepared):
        """Apply a frozen test only when this private rig is completely idle."""
        from .controller import ControllerError
        # Validation and Excel I/O occur in prepare_test's worker, not the GUI thread.
        catalog,tool = validate_settings(prepared.settings,require_codes=True)
        c = self.controller
        with c.lock,self.manager._lock:
            if not self.idle_for_settings() or any(t.state in {'queued','running'} for t in self.manager._tasks.values()):
                raise ControllerError('当前测试尚未结束，设置仅保存供下次使用；请勿中断持箱周期')
            if not c._ready_plc() or not all(c.connections.get(k) for k in ['algorithm','vision','robot']):
                raise ControllerError('请等待算法、视觉、机器人和PLC全部就绪后开始测试')
            value = deepcopy(prepared.settings)
            self.manager.config.default_plan = dict(pallet=value['pallet'],gripper=value['gripper'],
                settings=dict(worker_count=1,time_limit_seconds=None,max_search_nodes=None))
            c.catalog,c.tool = catalog,tool
            c._scan_history = {}
            c.selected_test_order = prepared.order_path
            c.interactive_only = True
            self.config['plc']['tool'] = value['tool']
            self.config['plc']['material_catalog'] = str(Path(prepared.directory)/'materials.json')
            with self._fault_lock:
                self.automatic_scan = value['automatic_scan']
                self.pending_scan = None
                self.next_scan = ''
                self.scan_notice = ''
                self._last_emitted = None
            task_id = c.request_new_order()
            self.current_test = dict(task_id=task_id,directory=prepared.directory,order_path=prepared.order_path,settings=value)
            return task_id

    def connect_headless(self):
        """Use the same network adapter as the Qt Host, for automated software E2E."""
        from .network import ReconnectingLineClient
        c = self.controller
        for name,callback in [('vision',c.handle_vision_line),('robot',c.handle_robot_line),('algorithm',c.handle_algorithm_line)]:
            item = self.config['pallet_algorithm' if name=='algorithm' else name]
            client = ReconnectingLineClient(name,item['host'],item['port'],callback,c.set_connection,
                reconnect_seconds=0.1,send_terminator=item['send_terminator'],receive_terminator=item['receive_terminator'])
            self.clients.append(client)
        c.set_senders(*(x.send for x in self.clients))
        for client in self.clients:
            client.start()
        c.start_plc()

    def prepare_resources(self):
        """Synthetic logistics confirmations only; never talks to AGV/RCS/WMS."""
        c = self.controller
        with c.lock:
            owner = c.interlock.owner
            for station in c.stations.values():
                if owner and owner.station == station.station_id:
                    continue
                for field,method in [('source_clear_pending',c.mark_source_cleared),('output_clear_pending',c.mark_output_cleared),
                                     ('requested_source_spec',c.mark_source_ready),('requested_output_pallet',c.mark_output_ready)]:
                    if getattr(station,field,False):
                        method(station.station_id)

    def close(self):
        self.stop_event.set()
        for client in self.clients:
            client.stop()
        if self.controller:
            self.controller.shutdown()
        for server in self.servers:
            server.shutdown()
            server.server_close()
        for thread in self.threads:
            thread.join(timeout=2)
        if self.manager:
            self.manager.shutdown()
        if self.plc:
            self.plc.close()


def main():
    from PySide6.QtWidgets import QApplication
    from .app import configure_logging
    from .plc_test_ui import PlcTestWindow
    from .single_instance import SingleInstanceGuard
    root = Path(__file__).resolve().parents[2]
    title = '上位机 PLC本机仿真'
    guard = SingleInstanceGuard('Local\\JiajiaWeilong.PalletHost.PlcSimulation',title)
    if not guard.acquire():
        guard.activate_existing_window()
        return 0
    rig = None
    try:
        directory = root/'runtime'/'plc_simulation'/'runs'/datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        rig = SimulationRig(directory,root,interactive=True)
        configure_logging(directory,rig.config)
        app = QApplication.instance() or QApplication([])
        window = PlcTestWindow(rig,root)
        window.show()
        return int(app.exec())
    finally:
        if rig:
            rig.close()
        guard.release()
