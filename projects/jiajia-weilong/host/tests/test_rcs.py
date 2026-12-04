"""Real HTTP on loopback only; no factory endpoints or equipment are contacted."""
from copy import deepcopy
from dataclasses import replace
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from threading import Thread,Event
from urllib.parse import urlsplit,parse_qs
import json
import time

import pytest
from openpyxl import Workbook
from PySide6.QtWidgets import QApplication
from pallet_host.rcs_config import rcs_defaults,validate_rcs_config,read_rack_mapping
from pallet_host.rcs_http import RcsError
from pallet_host.rcs_service import RcsService
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from .test_abandon_tasks import controller,ROOT
from .test_manual_workbench import wait_gui


def wait(predicate,timeout=5):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if predicate():return
        time.sleep(.01)
    raise AssertionError('RCS condition timeout')


@pytest.fixture
def rcs(tmp_path):
    requests=[];mode=dict(code='SUCCESS',status=200,site='warehouse',entered=None,release=None)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])).decode('utf8'))
            requests.append(dict(path=self.path,headers={k.lower():v for k,v in self.headers.items()},body=body))
            if mode['entered']:
                mode['entered'].set();mode['release'].wait(5)
            response=dict(code=mode['code'],success=mode['code']=='SUCCESS',message='test')
            if 'queryCarrierStatus' in self.path:
                response['data']=dict(carrierCode=body['carrierCode'],siteCode='0144420DD0119000',
                    siteName=mode['site'],carrierStatus='NORMAL',mapCode='DD',x='144420.0',y='119000.0')
                if mode.get('wrong_carrier'):response['data']['carrierCode']='wrong'
            elif mode.get('wrong_task'):response['data']=dict(robotTaskCode='other-task')
            data=json.dumps(response).encode() if not mode.get('malformed') else b'not-json'
            self.send_response(mode['status']);self.send_header('Content-Length',str(len(data)));self.end_headers()
            try:self.wfile.write(data)
            except OSError:pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    logs=[];service=RcsService(tmp_path,log=lambda *x:logs.append(x))
    config=rcs_defaults();config['base_url']='http://127.0.0.1:{}/rcs/rtas'.format(server.server_port)
    config['sku_racks']={'A':['001768'],'B':['000008'],'C':['000009']}
    service.save_config(config)
    try:yield service,requests,mode,logs
    finally:
        if mode['release']:mode['release'].set()
        service.close();server.shutdown();server.server_close();thread.join(2)


def ready(service):service.connect();service.allow_writes(True)
def drain(service):wait(lambda:service.queue.unfinished_tasks==0)


def test_default_is_no_network_and_no_implicit_rack(tmp_path):
    class Forbidden:
        def call(self,*a):raise AssertionError('Unexpected HTTP')
    s=RcsService(tmp_path,client=Forbidden())
    try:
        assert not s.snapshot()['online'] and not s.snapshot()['write_enabled']
        assert not s.config['auto_prepare'] and not s.config['auto_prefetch']
        assert not list(tmp_path.iterdir())
        with pytest.raises(ValueError,match='未配置'):s.prepare(1,'A')
        s.connect();assert s.queue.empty()
    finally:s.close()


def test_real_wire_delivery_continue_query_and_return(rcs):
    s,requests,mode,_=rcs;ready(s)
    task=s.prepare(1,'A');drain(s)
    assert s.prepare(1,'A')==task and len(requests)==1
    body=requests[0]['body']
    assert body['taskType']=='SIM002' and body['robotTaskCode']==task
    assert body['targetRoute']==[dict(autoStart=1,code='001768',operation='',seq=0,type='CARRIER'),
        dict(autoStart=1,code='SIM002',operation='',seq=1,type='SITE')]
    assert body['extra']==dict(carrierInfo=[dict(binCategory='A',carrierCode='001768',carrierType='F1')],values=dict(emptyStatus='0'))
    assert body['initPriority']==1 and body['interrupt']==0
    assert requests[0]['headers']['x-lr-version']=='4.3.4'
    mode['site']='SIM001';s.query('001768');drain(s)
    assert s.positions['001768']['data']['siteName']=='SIM001'
    assert s.jobs[task]['physical']=='INBOUND'  # Query never drives production readiness.
    with pytest.raises(ValueError):s.continue_delivery(task)
    s.continue_delivery(task,confirmed=True);drain(s)
    assert requests[-1]['body']==dict(triggerType='TASK',triggerCode=task)
    s.confirm_arrived(1,'A')
    withdrawal=s.request_return(1,'A');assert len(requests)==3
    with pytest.raises(ValueError):s.retry(withdrawal)
    s.retry(withdrawal,confirmed=True);drain(s)
    last=requests[-1];assert last['body']['taskType']=='SIM001'
    assert last['body']['targetRoute'][1]['type']=='ZONE' and last['body']['targetRoute'][1]['code']=='SIM_RETURN_ZONE'
    query=parse_qs(urlsplit(last['path']).query)
    assert query['X-lr-version']==['4.3.4']
    assert query['X-lr-request-id']==[last['headers']['x-lr-request-id']]
    assert len({r['headers']['x-lr-request-id'] for r in requests})==len(requests)
    s.confirm_departed(1,'A')
    assert s.jobs[task]['physical']=='DEPARTED'
    s.finish(withdrawal,confirmed=True)
    assert all(j['physical']=='RELEASED' for j in s.jobs.values())


def test_current_plus_one_prefetch_and_global_rack_exclusion(rcs):
    s,requests,_,_=rcs
    config=deepcopy(s.config);config['stations']['2']['enabled']=True;config['sku_racks']['A2']=['001768']
    s.save_config(config);ready(s)
    a=s.prepare(1,'A');drain(s);s.confirm_arrived(1,'A')
    b=s.prepare(1,'B',role='PREFETCH');drain(s)
    with pytest.raises(ValueError,match='已有一批'):s.prepare(1,'C')
    with pytest.raises(ValueError,match='占用'):s.prepare(2,'A2')
    with pytest.raises(ValueError,match='占用'):s.continue_delivery(b,confirmed=True)
    s.confirm_departed(1,'A');s.continue_delivery(b,confirmed=True);drain(s)
    assert len(requests)==3
    with pytest.raises(ValueError,match='占用'):s.prepare(2,'A2')
    s.finish(a,confirmed=True);assert s.prepare(2,'A2')!=a
    drain(s)


def test_offline_intent_connect_never_replays_and_retry_uses_same_task(rcs):
    s,requests,_,_=rcs
    task=s.prepare(1,'A');assert s.jobs[task]['state']=='NOT_SENT'
    ready(s);time.sleep(.05);assert not requests
    s.retry(task);drain(s)
    assert [r['body']['robotTaskCode'] for r in requests]==[task]
    s.retry(task);drain(s);assert len(requests)==1


@pytest.mark.parametrize('mode_patch,expected',[
    (dict(code='BUSINESS_REJECT'),'REJECTED'),(dict(malformed=True),'UNCERTAIN'),
    (dict(status=503),'UNCERTAIN')])
def test_failed_or_unknown_submit_no_automatic_retry(rcs,mode_patch,expected):
    s,requests,mode,_=rcs;mode.update(mode_patch);ready(s)
    task=s.prepare(1,'A');drain(s)
    assert s.jobs[task]['state']==expected and s.jobs[task]['error']
    if expected=='UNCERTAIN':
        with pytest.raises(ValueError,match='不确定'):s.retry(task)
    assert len(requests)==1
    assert s.last_response['request_body']['robotTaskCode']==task


def test_restart_never_replays_and_marks_unresolved_for_review(rcs,tmp_path):
    s,requests,_,_=rcs;ready(s);task=s.prepare(1,'A');drain(s)
    s.close();other=RcsService(tmp_path)
    try:
        assert other.jobs[task]['needs_review'] and not other.online.is_set()
        other.connect();other.allow_writes(True);time.sleep(.05)
        assert len(requests)==1
        with pytest.raises(ValueError,match='核对'):other.prepare(1,'A')
        with pytest.raises(ValueError):other.continue_delivery(task,confirmed=True)
        other.review(task,confirmed=True);other.continue_delivery(task,confirmed=True);drain(other)
        assert len(requests)==2
    finally:other.close()


def test_stop_during_http_keeps_accepted_record_no_production_action(rcs):
    s,requests,mode,_=rcs;ready(s);mode.update(entered=Event(),release=Event())
    a=s.prepare(1,'A');assert mode['entered'].wait(2)
    # Pending second station can be discarded without closing query communications.
    s.confirm_arrived(1,'A');b=s.prepare(1,'B')
    start=time.monotonic();s.suspend_writes();s.mark_review();assert time.monotonic()-start<.5
    s.resume_writes();mode['release'].set();drain(s)
    assert len(requests)==1 and s.jobs[b]['state']=='STOPPED_NOT_SENT'
    assert s.jobs[a]['needs_review'] and s.jobs[a]['state']=='ACCEPTED'
    s.suspend_writes();s.query('001768');drain(s);assert len(requests)==2


def test_stop_while_persisting_never_relabels_old_intent_generation(rcs,monkeypatch):
    s,requests,_,_=rcs;ready(s)
    original=s._persist;entered,release=Event(),Event();count=[0]
    def block():
        count[0]+=1
        if count[0]==2:entered.set();assert release.wait(3)
        original()
    monkeypatch.setattr(s,'_persist',block)
    thread=Thread(target=lambda:s.prepare(1,'A'));thread.start();assert entered.wait(2)
    s.suspend_writes();s.resume_writes();release.set();thread.join(3);drain(s)
    assert not requests
    assert next(iter(s.jobs.values()))['state']=='STOPPED_NOT_SENT'


def test_disk_failure_before_submit_prevents_http(rcs,monkeypatch):
    s,requests,_,_=rcs;ready(s)
    def fail(*a):raise OSError('disk full')
    monkeypatch.setattr(s.task_store,'save',fail)
    with pytest.raises(OSError):s.prepare(1,'A')
    assert not s.jobs and not requests and s.paused.is_set()


def test_bad_journal_preserved_no_overwrite(tmp_path):
    path=tmp_path/'rcs_tasks.json';path.write_text('{broken',encoding='utf8')
    original=path.read_bytes();s=RcsService(tmp_path)
    try:
        assert s.startup_error
        with pytest.raises(ValueError):s.connect()
        with pytest.raises(ValueError):s.save_config(rcs_defaults())
        assert path.read_bytes()==original
    finally:s.close()


@pytest.mark.parametrize('bad_job',[{'physical':'INBOUND'},None])
def test_invalid_journal_fields_do_not_prevent_host_window_open(tmp_path,bad_job):
    path=tmp_path/'rcs_tasks.json'
    path.write_text(json.dumps(dict(version=1,jobs=dict(broken=bad_job))),encoding='utf8')
    original=path.read_bytes();app=QApplication.instance() or QApplication([]);c=controller(tmp_path)
    window=LightHostWorkbenchWindow(c,c.config,root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        assert c.rcs.startup_error and not c.rcs.jobs
        assert '无效' in window.rcs_page.status.text()
        with pytest.raises(ValueError):c.rcs.prepare(1,'A','001768')
        assert path.read_bytes()==original
        c.request_dispatch_stop();c.abandon_all_tasks(confirmed=True)
        assert path.read_bytes()==original
    finally:window.close()


def test_active_profile_frozen_but_future_mapping_editable(rcs):
    s,_,_,_=rcs;task=s.prepare(1,'A')
    config=deepcopy(s.config);config['base_url']='http://127.0.0.1:9999'
    with pytest.raises(ValueError,match='占用'):s.save_config(config)
    config=deepcopy(s.config);config['sku_racks']['A']=['001999'];s.save_config(config)
    assert s.jobs[task]['carrier']=='001768'


@pytest.mark.parametrize('suffix',['.csv','.json','.xlsx'])
def test_import_mapping_preserves_leading_zero_and_multiple_racks(tmp_path,suffix):
    path=tmp_path/('mapping'+suffix)
    if suffix=='.csv':path.write_text('SKU,料架号\nA,001768\nA,000008\n',encoding='utf-8-sig')
    elif suffix=='.json':path.write_text(json.dumps({'A':['001768','000008']}),encoding='utf8')
    else:
        book=Workbook();book.active.append(['SKU','料架号']);book.active.append(['A','001768']);book.active.append(['A','000008'])
        book.save(path);book.close()
    assert read_rack_mapping(path)=={'A':['001768','000008']}


def test_numeric_excel_rack_rejected_not_padded(tmp_path):
    path=tmp_path/'numeric.xlsx';book=Workbook();book.active.append(['SKU','料架号']);book.active.append(['A',1768]);book.save(path);book.close()
    with pytest.raises(ValueError,match='文本'):read_rack_mapping(path)


@pytest.mark.parametrize('mutation',[
    lambda c:c.update(base_url='http://u:p@localhost'),lambda c:c.update(timeout_seconds=float('nan')),
    lambda c:c.update(auto_prefetch=True),lambda c:c['stations']['2'].update(enabled=True,source_site='SIM001'),
    lambda c:c['sku_racks'].update(A=[1768]),lambda c:c['paths'].update(query='/query?x=1')])
def test_bad_config_rejected(mutation):
    c=rcs_defaults();mutation(c)
    with pytest.raises(ValueError):validate_rcs_config(c)


def test_formal_host_page_saves_and_reloads_without_auto_connect(tmp_path):
    app=QApplication.instance() or QApplication([]);c=controller(tmp_path)
    window=LightHostWorkbenchWindow(c,c.config,root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        page=window.rcs_page
        assert window.tabs.tabText(window.tabs.count()-1)=='RCS来料调度'
        page.fields['base_url'].setText('http://127.0.0.1:9876/rcs/rtas')
        page.add_mapping('A','001768');page.save()
        assert c.rcs.config['sku_racks']=={'A':['001768']}
        assert not c.rcs.online.is_set() and not c.rcs.write_enabled.is_set()
        c.rcs.prepare(1,'A');page.refresh();assert page.ledger.rowCount()==1
    finally:window.close()
    other=RcsService(tmp_path)
    try:
        assert other.config['sku_racks']=={'A':['001768']}
        assert list(other.jobs.values())[0]['needs_review']
    finally:other.close()


def test_host_clear_keeps_connections_ledger_and_blocks_old_continuation(rcs,tmp_path):
    s,requests,_,_=rcs;ready(s);task=s.prepare(1,'A');drain(s)
    c=controller(tmp_path/'controller');c.attach_rcs(s)
    try:
        c.request_dispatch_stop();assert s.paused.is_set()
        c.abandon_all_tasks(confirmed=True)
        assert s.online.is_set() and task in s.jobs and s.jobs[task]['needs_review']
        with pytest.raises(ValueError):s.continue_delivery(task,confirmed=True)
        assert len(requests)==1
    finally:c.shutdown()


def test_same_sku_replenishment_does_not_adopt_departed_rack_or_release_new_lease(rcs):
    s,_,_,_=rcs
    config=deepcopy(s.config);config['sku_racks']['A']=['001768','000008'];s.save_config(config)
    a=s.prepare(1,'A');s.confirm_arrived(1,'A');s.confirm_departed(1,'A')
    b=s.prepare(1,'A');assert b!=a and s.jobs[b]['carrier']=='000008'
    s.finish(a,confirmed=True)
    s.finish(b,confirmed=True)
    c=s.prepare(1,'A');assert s.jobs[c]['carrier']=='001768'
    s.finish(a,confirmed=True)
    assert s.jobs[c]['physical']=='INBOUND'  # Old record cannot release a newer reservation.


def test_host_two_skus_real_http_prefetch_return_continue_and_robot_progress(rcs,tmp_path):
    """RCS uses real HTTP; regression rig exercises the real Host/PLC state machines."""
    from .test_light_plc import Rig
    s,requests,_,_=rcs
    config=deepcopy(s.config);config.update(auto_prepare=True,auto_prefetch=True);s.save_config(config);ready(s)
    directory=tmp_path/'production';directory.mkdir()
    rig=Rig(directory,auto_ready=False)
    c=rig.c;station=c.stations[1]
    # Same valid two-box geometry, distinct execution SKUs; no production algorithm changes.
    station.plan.specs={'A':replace(station.plan.specs['A'],quantity=1,weight_kg=5.25),
                        'B':replace(station.plan.specs['A'],code='B',quantity=1,weight_kg=12.5)}
    station.plan.placements[1]=replace(station.plan.placements[1],spec_code='B')
    station.plan.delivery_sequence=['A','B'];station.requested_source_spec=None
    c.attach_rcs(s)
    try:
        with c.lock:c._sync_resources_locked(station)
        drain(s);a=next(j for j in s.jobs.values() if j['kind']=='DELIVERY' and j['sku']=='A')
        assert not rig.vision and not rig.robot
        s.continue_delivery(a['id'],confirmed=True);drain(s)
        c.mark_source_ready(1);drain(s)
        b=next(j for j in s.jobs.values() if j['kind']=='DELIVERY' and j['sku']=='B')
        assert b['role']=='PREFETCH' and b['continue_state']=='NONE'
        c.mark_output_ready(1);wait(lambda:rig.vision)
        rig.detect();wait(lambda:rig.robot)
        fields=rig.robot[0].rstrip(';').split(',')
        assert len(fields)==24 and float(fields[4])==5.25
        c.handle_robot_line('PICKED,1');assert station.cursor==0
        c.handle_robot_line('PLACED,1');assert station.cursor==1
        withdrawal=next(j for j in s.jobs.values() if j['kind']=='RETURN')
        assert withdrawal['state']=='AWAIT_OPERATOR' and len(requests)==3
        with pytest.raises(ValueError,match='占用'):s.continue_delivery(b['id'],confirmed=True)
        s.retry(withdrawal['id'],confirmed=True);drain(s)
        c.mark_source_cleared(1)
        assert station.requested_source_spec=='B'
        assert sum(r['body'].get('robotTaskCode')==b['id'] for r in requests)==1
        s.continue_delivery(b['id'],confirmed=True);drain(s)
        c.mark_source_ready(1);wait(lambda:len(rig.vision)==2)
        rig.detect();wait(lambda:len(rig.robot)==2)
        assert float(rig.robot[1].split(',')[4])==12.5
        c.handle_robot_line('PICKED,1');c.handle_robot_line('PLACED,1');assert station.cursor==2
        assert s.jobs[a['id']]['physical']=='DEPARTED'
        assert s.jobs[b['id']]['physical']=='AT_SOURCE'
        # Keep complete software wire evidence alongside the pytest temporary state.
        (tmp_path/'http_requests.json').write_text(json.dumps(requests,ensure_ascii=False,indent=2),encoding='utf8')
    finally:rig.close()


def test_rcs_page_visual_and_selection(tmp_path):
    from PySide6.QtGui import QFontDatabase,QFont
    app=QApplication.instance() or QApplication([]);c=controller(tmp_path)
    old_font=app.font()
    font=Path('C:/Windows/Fonts/msyh.ttc')
    if font.is_file():
        QFontDatabase.addApplicationFont(str(font));app.setFont(QFont('Microsoft YaHei',10))
    window=LightHostWorkbenchWindow(c,c.config,root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        page=window.rcs_page;page.add_mapping('SKU-A','001768');page.save()
        task=c.rcs.prepare(1,'SKU-A');page.refresh();page.ledger.selectRow(0)
        assert page.carrier.text()=='001768' and page.sku.text()=='SKU-A'
        assert page.selected()['id']==task
        window.resize(1460,1000);window.tabs.setCurrentWidget(page);window.show();app.processEvents()
        scroll=page.findChild(__import__('PySide6.QtWidgets',fromlist=['QScrollArea']).QScrollArea)
        assert page.grab().save(str(tmp_path/'rcs_configuration.png'))
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum());app.processEvents()
        assert page.grab().save(str(tmp_path/'rcs_operations.png'))
    finally:window.close();app.setFont(old_font)


def test_real_timeout_keeps_unknown_task_and_no_retry(rcs):
    s,requests,mode,_=rcs
    config=deepcopy(s.config);config['timeout_seconds']=.2;s.save_config(config);ready(s)
    mode.update(entered=Event(),release=Event())
    task=s.prepare(1,'A');assert mode['entered'].wait(2);drain(s)
    assert s.jobs[task]['state']=='UNCERTAIN' and len(requests)==1
    with pytest.raises(ValueError):s.retry(task)
    assert s.jobs[task]['events'][-1]['request_body']['robotTaskCode']==task


def test_query_wrong_carrier_does_not_update_position_or_arrive(rcs):
    s,_,mode,_=rcs;ready(s);mode['wrong_carrier']=True;s.query('001768');drain(s)
    assert not s.positions and '不一致' in s.error


def test_submit_wrong_task_response_is_uncertain(rcs):
    s,_,mode,_=rcs;ready(s);mode['wrong_task']=True;task=s.prepare(1,'A');drain(s)
    assert s.jobs[task]['state']=='UNCERTAIN' and '任务号' in s.jobs[task]['error']


@pytest.mark.parametrize('numeric',[False,True])
def test_mapping_import_worker_reports_success_or_error_on_rcs_page(tmp_path,monkeypatch,numeric):
    from PySide6.QtWidgets import QFileDialog
    path=tmp_path/'rack.xlsx';book=Workbook();book.active.append(['SKU','料架号'])
    book.active.append(['A',1768 if numeric else '001768']);book.save(path);book.close()
    app=QApplication.instance() or QApplication([]);c=controller(tmp_path)
    window=LightHostWorkbenchWindow(c,c.config,root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *a,**k:(str(path),''))
        page=window.rcs_page;page.import_mapping();wait_gui(lambda:not window._busy)
        if numeric:assert '导入失败' in page.notice.text() and page.mapping.rowCount()==0
        else:
            assert page.mapping.item(0,1).text()=='001768'
            assert not c.rcs.config['sku_racks']  # Import is reviewable before Save.
    finally:window.close()
