"""Explicit connection lifecycle and timestamped diagnostics for manual commissioning."""
from datetime import datetime
from copy import deepcopy
from threading import RLock
import time

from .network import ReconnectingLineClient
from .plc.transport import ModbusTransport
from .plc.protocol import COMMAND_FIELDS


class ManualEndpoint:
    def __init__(self,name,receive,status,trace):
        self.name,self.receive,self.status,self.trace=name,receive,status,trace
        self.client=None
        self.options=None
        self._session=None

    @property
    def connected(self):
        return bool(self.client and self.client.connected)

    def start(self):
        pass  # Construction never connects to external equipment.

    def connect(self,options):
        if self.connected and self.options==options:
            return
        self.stop()
        self.options=deepcopy(options)
        session=object()
        self._session=session
        def incoming(line):
            controller=getattr(self.receive,'__self__',None)
            lock=getattr(controller,'lock',None)
            if lock is None:
                if self._session is session:
                    self.trace(self.name,'接收',line);self.receive(line)
            else:
                # Recheck after acquiring the controller lock: callbacks queued on
                # an old socket must not enter a new recovery attempt.
                with lock:
                    if self._session is not session:return
                    self.trace(self.name,'接收',line);self.receive(line)
        def status(name,connected,detail):
            if self._session is session: self.status(name,connected,detail)
        self.client=ReconnectingLineClient(self.name,options['host'],options['port'],incoming,status,
            reconnect_seconds=1,send_terminator=options['send_terminator'],
            receive_terminator=options['receive_terminator'],auto_reconnect=options['reconnect'])
        self.client.start()

    def reconnect(self):
        self.status(self.name,False,'请在通讯设置中手动连接')

    def stop(self):
        self._session=None
        client=self.client
        self.client=None
        if client: client.stop()
        self.status(self.name,False,'用户断开')

    def send(self,line):
        ok=bool(self.client and self.client.send(line))
        self.trace(self.name,'发送成功' if ok else '发送失败',line)
        return ok


def refresh_grip_endpoints(endpoints,cancelled,timeout=8.,closing=lambda:False):
    """Replace only robot/vision clients, retaining their actual frozen options."""
    peers=[endpoints[name] for name in ['robot','vision']]
    if any(not peer.options for peer in peers):raise ValueError('请先在通讯设置连接机器人和视觉，再重新识别')
    if cancelled():return False
    options=[deepcopy(peer.options) for peer in peers]
    for peer in peers:peer._session=None
    for peer in peers:
        peer.stop()
    for peer,value in zip(peers,options):
        if closing():
            for item in peers:item.stop()
            return False
        peer.connect(value)
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if closing():
            for peer in peers:peer.stop()
            return False
        # A concurrent clear cancels business, not communication. Finish replacing
        # these two clients, but do not authorize the cancelled retry.
        if all(peer.connected for peer in peers):return not cancelled()
        time.sleep(.02)
    raise TimeoutError('机器人／视觉TCP未在8秒内重新连通；保留原订单与箱号')


class PointRecorder:
    def __init__(self):
        self.lock=RLock()
        self.values={}
        self.events=[]

    def record(self,values,state,*,is_write=None):
        if is_write is None:
            is_write=state!='读取'
        now=time.monotonic()
        stamp=datetime.now().strftime('%H:%M:%S.%f')[:-3]
        with self.lock:
            for name,value in values.items():
                prior=self.values.get(name,{})
                entry=dict(value=value,state=state,time=stamp,at=now)
                if 'last_write' in prior:
                    entry['last_write']=dict(prior['last_write'])
                if is_write:
                    entry['last_write']=dict(value=value,state=state,time=stamp)
                self.values[name]=entry
            if is_write:
                self.events.append(dict(time=stamp,state=state,values=dict(values)))
                self.events=self.events[-100:]

    def snapshot(self):
        with self.lock:
            return {k:dict(v) for k,v in self.values.items()}


class ObservedTransport(ModbusTransport):
    def __init__(self,config,recorder):
        super().__init__(config)
        self.recorder=recorder

    def snapshot(self):
        values=super().snapshot()
        self.recorder.record(values,'读取')
        # Command readback is diagnostic only; never used to infer mechanical completion.
        self.recorder.record(self.read_points(list(COMMAND_FIELDS)+['commit_id','host_heartbeat']),'读取')
        return values

    def write_values(self,values):
        self.recorder.record(values,'准备写入')
        try:
            super().write_values(values)
        except Exception:
            self.recorder.record(values,'写入结果不确定')
            raise
        self.recorder.record(values,'写入成功（非机械完成）')
