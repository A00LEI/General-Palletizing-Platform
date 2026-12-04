from copy import deepcopy
from threading import Event,RLock,Thread
import time
import pytest

from pallet_host.workbench_network import ManualEndpoint,refresh_grip_endpoints
from .test_light_plc import Rig
from .test_light_plc_tcp import Peer
from .test_plc_controller import wait_for


def test_real_tcp_refresh_rejects_old_session_callbacks_and_keeps_original_wire(tmp_path):
    r=Rig(tmp_path,auto_ready=False);vision=Peer();robot=Peer(b';');endpoints={}
    try:
        for name,server,receive in [('vision',vision,r.c.handle_vision_line),('robot',robot,r.c.handle_robot_line)]:
            endpoint=ManualEndpoint(name,receive,r.c.set_connection,lambda *_:None)
            endpoint.connect(dict(host='127.0.0.1',port=server.server_address[1],reconnect=False,
                send_terminator=';' if name=='robot' else '\n',receive_terminator='\n'));endpoints[name]=endpoint
        wait_for(lambda:all(ep.connected for ep in endpoints.values()))
        r.c.set_senders(endpoints['vision'].send,endpoints['robot'].send,lambda _:True)
        r.c.set_grip_link_reset(lambda cancelled:refresh_grip_endpoints(endpoints,cancelled))
        r.resources_ready();wait_for(lambda:len(vision.messages)==1)
        vision.send('1,10,20,30,0,0,0,100,80');wait_for(lambda:len(robot.messages)==1)
        robot.send('PICKED,1');wait_for(lambda:len(vision.messages)==2)
        robot.send('PICK_FAILED,1,VACUUM_LOST');wait_for(lambda:r.c.grip_blocked)
        callbacks={n:ep.client.line_callback for n,ep in endpoints.items()}
        sessions={n:ep._session for n,ep in endpoints.items()};options={n:deepcopy(ep.options) for n,ep in endpoints.items()}
        plc=r.c.plc_service;r.c.request_grip_retry(1,confirmed=True)
        wait_for(lambda:len(vision.messages)==3)
        assert all(ep._session is not sessions[n] and ep.options==options[n] for n,ep in endpoints.items())
        callbacks['robot']('PICKED,1');callbacks['robot']('PLACED,1')
        callbacks['vision']('1,999,999,999,0,0,0,100,80')
        assert r.c.stations[1].cursor==0 and len(robot.messages)==1
        vision.send('1,15,25,35,0,0,0,100,80');wait_for(lambda:len(robot.messages)==2)
        assert all(x=='d,1' for x in vision.messages)
        assert all(len(x.split(','))==24 for x in robot.messages)
        assert list(map(float,robot.messages[-1].split(',')[5:8]))==[15,25,35]
        robot.send('PLACED,1');time.sleep(.05);assert r.c.stations[1].cursor==0
        robot.send('PICKED,1');robot.send('PLACED,1');robot.send('PLACED,1')
        wait_for(lambda:r.c.stations[1].cursor==1)
        assert r.c.plc_service is plc and all(ep.connected for ep in endpoints.values())
    finally:
        for ep in endpoints.values():ep.stop()
        r.close();vision.close();robot.close()


def test_old_incoming_callback_rechecks_session_after_controller_lock():
    class Receiver:
        def __init__(self):self.lock=RLock();self.received=[]
        def receive(self,line):self.received.append(line)
    receiver=Receiver();peer=Peer();endpoint=ManualEndpoint('robot',receiver.receive,lambda *_:None,lambda *_:None)
    try:
        endpoint.connect(dict(host='127.0.0.1',port=peer.server_address[1],reconnect=False,send_terminator=';',receive_terminator='\n'))
        wait_for(lambda:endpoint.connected);callback=endpoint.client.line_callback;started=Event()
        def late():started.set();callback('PLACED,1')
        with receiver.lock:
            worker=Thread(target=late);worker.start();assert started.wait(1)
            endpoint._session=object() # Equivalent to invalidating old sessions at reset entry.
        worker.join(2);assert not worker.is_alive() and not receiver.received
    finally:endpoint.stop();peer.close()


def test_cancelled_refresh_does_not_open_new_connections():
    class Endpoint:
        def __init__(self):self.options={'host':'saved'};self._session=object();self.stops=0;self.opens=0
        def stop(self):self.stops+=1
        def connect(self,options):self.opens+=1
    endpoints={name:Endpoint() for name in ['robot','vision']}
    assert not refresh_grip_endpoints(endpoints,lambda:True)
    assert all(ep.opens==0 and ep.options=={'host':'saved'} for ep in endpoints.values())


def test_clear_during_refresh_keeps_new_communication_but_denies_retry():
    state={'cancelled':False}
    class Endpoint:
        def __init__(self):self.options={'host':'saved'};self._session=object();self.connected=True;self.opens=0
        def stop(self):self.connected=False;state['cancelled']=True
        def connect(self,value):self.opens+=1;self.connected=True;self.options=value
    endpoints={name:Endpoint() for name in ['robot','vision']}
    assert not refresh_grip_endpoints(endpoints,lambda:state['cancelled'])
    assert all(ep.connected and ep.opens==1 for ep in endpoints.values())


def test_shutdown_during_refresh_never_reopens_clients():
    class Endpoint:
        def __init__(self):self.options={'host':'saved'};self._session=object();self.connected=True;self.opens=0
        def stop(self):self.connected=False
        def connect(self,value):self.opens+=1
    endpoints={name:Endpoint() for name in ['robot','vision']}
    assert not refresh_grip_endpoints(endpoints,lambda:False,closing=lambda:True)
    assert all(not ep.connected and ep.opens==0 for ep in endpoints.values())
