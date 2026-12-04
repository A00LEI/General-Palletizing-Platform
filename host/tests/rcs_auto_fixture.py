"""Independent local RCS with observable waiting, cleared and returned phases."""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from threading import Thread,RLock
import json
import time
from urllib.parse import urlsplit

from pallet_host.rcs_service import RcsService


class AutoRcsServer:
    def __init__(self):
        self.lock=RLock();self.requests=[];self.positions={};self.tasks={};self.routes={};self.mode={}
        owner=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*a):pass
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])).decode('utf8'))
                with owner.lock:
                    owner.requests.append(dict(path=self.path,body=body));result=owner.dispatch(urlsplit(self.path).path,body)
                delay=owner.mode.get('delay',0)
                if delay:time.sleep(delay)
                raw=json.dumps(result).encode();self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers()
                try:self.wfile.write(raw)
                except OSError:pass
        self.http=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.thread=Thread(target=self.http.serve_forever,daemon=True);self.thread.start()
        self.url='http://127.0.0.1:{}/rcs/rtas'.format(self.http.server_port)

    def dispatch(self,path,body):
        response=dict(code='SUCCESS',success=True,message='test')
        if path.endswith('/queryCarrierStatus'):
            carrier=body['carrierCode'];site=self.positions.get(carrier,'WAREHOUSE')
            for task in self.tasks.values():
                if task['carrier']==carrier and task['kind']=='RETURN' and task['taskStatus']=='EXECUTING' and time.monotonic()-task['created']>.7 and not self.mode.get('hold_return'):
                    site='R-'+task['site'];self.positions[carrier]=site;task['taskStatus']='FINISHED'
            response['data']=dict(carrierCode=carrier,siteName=site,siteCode=site,mapCode='DD',carrierStatus='NORMAL')
            response['data'].update(self.mode.get('position_override',{}))
        elif path.endswith('/task/query'):
            task=self.tasks.get(body['robotTaskCode'])
            if task is None:return dict(code='Err_TaskCodeNotFound',success=False,message='任务不存在')
            response['data']=dict(robotTaskCode=body['robotTaskCode'],taskStatus=task['taskStatus'])
            response['data'].update(self.mode.get('task_override',{}))
        elif path.endswith('/continue'):
            task=self.tasks[body['triggerCode']];carrier=task['carrier']
            if task['kind']=='DELIVERY':self.positions[carrier]=task['site'];task['taskStatus']='FINISHED'
            else:self.positions[carrier]='C-'+task['site'];task['taskStatus']='EXECUTING';task['created']=time.monotonic()
        else:
            task_id=body['robotTaskCode'];carrier=body['targetRoute'][0]['code'];destination=body['targetRoute'][1]
            if destination['type']=='SITE':
                site=destination['code'];kind='DELIVERY';self.routes[carrier]=site
                self.positions[carrier]='W-'+site;status='WAIT'
            else:
                site=self.routes.get(carrier,'SIM002');kind='RETURN';status='WAIT' if self.mode.get('return_wait') else 'EXECUTING'
                self.positions[carrier]=('RW-' if self.mode.get('return_wait') else 'C-')+site
            self.tasks[task_id]=dict(kind=kind,carrier=carrier,site=site,taskStatus=status,created=time.monotonic())
            response['data']=dict(robotTaskCode=task_id)
        return response

    def close(self):self.http.shutdown();self.http.server_close();self.thread.join(3)


def configure(service,server,*,production=False,task_query=False):
    cfg=deepcopy(service.config);cfg.update(base_url=server.url,auto_prepare=production,auto_output=production,
        sku_racks={'A':['A001','A002'],'B':['B001','B002']},empty_carriers=['E001','E002'],
        finished_return_type='SIM001',finished_return_zone='TEST_FINISHED')
    for slot in cfg['stations'].values():slot.update(enabled=True,output_enabled=True)
    auto=cfg['automation'];auto.update(poll_seconds=.1,timeout_seconds=.3,stable_samples=2,stable_seconds=.1,
        freshness_seconds=3.,stage_timeout_seconds=30.,production_auto=production,
        task_query_enabled=task_query,task_query_verified=task_query)
    for rule in auto['positions'].values():
        site=rule['arrival_site'];rule.update(map_code='DD',wait_sites=['W-'+site],clear_sites=['C-'+site],return_sites=['R-'+site],
            return_wait_sites=['RW-'+site],arrival_verified=True,wait_verified=True,clear_verified=True,
            return_verified=not task_query,return_wait_verified=True)
    service.save_config(cfg)
    for carrier in cfg['empty_carriers']:service.mark_empty_ready(carrier,confirmed=True)
    service.connect();service.allow_writes(True)
