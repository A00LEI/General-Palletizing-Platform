"""Six-point target-only / fixed ASCII scan adapter (no machine handshake)."""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from queue import Queue, Empty
from threading import Event, Thread, current_thread
import time

from .config import Point, integer, positive
from .transport import ModbusTransport

PROTOCOL = 'light_v2'
BARCODE_BYTES = 16
BARCODE_REGISTERS = BARCODE_BYTES // 2
FIELDS = dict(target_length='dimension', target_width='dimension', tool_request_seq='u32',
              scan_seq='u32', scan_state='u16', barcode='text')
WRITE_FIELDS = {'target_length', 'target_width', 'tool_request_seq'}
LABELS = dict(target_length='变距目标长（mm）', target_width='变距目标宽（mm）',
              tool_request_seq='变距请求序号', scan_seq='扫码提交序号', scan_state='读码状态',
              barcode='条码原文（固定16位ASCII）')


def point_map():
    addresses = dict(target_length=19, target_width=21, tool_request_seq=40,
                     scan_seq=133, scan_state=129, barcode=136)
    return dict(protocol_version=PROTOCOL, byte_order='big', word_order='big', encoding='ascii',
                dimension_scale=10., points={name:dict(area='holding', address=addresses[name],
                kind=kind, direction='write' if name in WRITE_FIELDS else 'read',
                count=BARCODE_REGISTERS if kind=='text' else 2 if kind in {'u32','dimension'} else 1)
                for name,kind in FIELDS.items()})


def migrate_point_map(old):
    """Upgrade known point maps without relocating any retained point."""
    version=old.get('protocol_version')
    if version==PROTOCOL:
        return deepcopy(old)
    if version not in {1,'light_v1'}:
        raise ValueError('未知PLC点表版本，不能自动迁移')
    mapping = point_map()
    for key in ('byte_order','word_order','dimension_scale'):
        if key in old: mapping[key] = old[key]
    aliases=dict(tool_request_seq='commit_id',scan_seq='scan_version') if version==1 else {}
    for name in FIELDS:
        source=aliases.get(name,name)
        if source not in old.get('points',{}):
            raise ValueError('旧PLC点表缺少字段：'+source)
        item=deepcopy(old['points'][source])
        if name=='barcode': item['count']=BARCODE_REGISTERS
        mapping['points'][name]=item
    return mapping


def migrate_connections(value):
    """In-memory migration; keep files intact and require explicit write enable."""
    result = deepcopy(value)
    if result.get('points',{}).get('protocol_version') == PROTOCOL:
        return result
    result['points'] = migrate_point_map(result.get('points',{}))
    result['plc']['write_enabled'] = False
    for key in ('heartbeat_seconds','command_seconds','phase_seconds'):
        result['plc'].pop(key,None)
    return result


@dataclass(frozen=True)
class LightConfig:
    host: str
    port: int
    unit_id: int
    poll_seconds: float
    response_seconds: float
    stale_seconds: float
    write_enabled: bool
    points: dict
    dimension_scale: float
    byte_order: str
    word_order: str
    encoding: str
    fingerprint: str
    mode: str = 'light'

    @classmethod
    def parse(cls,payload,mapping):
        if mapping.get('protocol_version') != PROTOCOL or set(mapping.get('points',{})) != set(FIELDS):
            raise ValueError('固定16位PLC点表必须且只能包含6个核心点')
        host=payload.get('host')
        if not isinstance(host,str) or not host.strip(): raise ValueError('PLC IP不能为空')
        if not isinstance(payload.get('write_enabled'),bool): raise ValueError('写入开关必须为布尔值')
        points={}; occupied=set()
        for name,kind in FIELDS.items():
            item=mapping['points'][name]; area=item.get('area')
            direction='write' if name in WRITE_FIELDS else 'read'
            count=integer(item.get('count'),name+'.count',1,125)
            address=integer(item.get('address'),name+'.address')
            if (item.get('kind')!=kind or item.get('direction')!=direction or item.get('bit') is not None
                or area not in ({'holding'} if direction=='write' else {'holding','input'})
                or address+count>65536 or count!=(BARCODE_REGISTERS if kind=='text' else 2 if kind in {'dimension','u32'} else 1)):
                raise ValueError('PLC点类型、区域、宽度或方向无效：'+name)
            span={(area,n) for n in range(address,address+count)}
            if span & occupied: raise ValueError('PLC点地址重叠：'+name)
            occupied |= span
            points[name]=Point(name,area,address,kind,direction,count)
        if mapping.get('byte_order') not in {'big','little'} or mapping.get('word_order') not in {'big','little'}:
            raise ValueError('字节序／字序无效')
        if mapping.get('encoding')!='ascii': raise ValueError('本协议条码固定为16字节ASCII')
        fingerprint=hashlib.sha256(json.dumps([payload,mapping],sort_keys=True).encode()).hexdigest()
        return cls(host.strip(),integer(payload.get('port'),'port',1),integer(payload.get('unit_id'),'unit',1,247),
                   positive(payload.get('poll_seconds'),'poll'),positive(payload.get('response_seconds'),'response'),
                   positive(payload.get('stale_seconds',5),'stale'),payload['write_enabled'],points,
                   positive(mapping.get('dimension_scale'),'scale'),mapping['byte_order'],mapping['word_order'],mapping['encoding'],fingerprint)


class LightTransport(ModbusTransport):
    def __init__(self,config,recorder=None):
        super().__init__(config)
        self.recorder=recorder

    def _barcode_byte_length(self,values):
        return BARCODE_BYTES

    def snapshot(self):
        # Scan publication consistency is independent of target delivery / robot motion.
        with self.lock:
            values=self.read_points(list(WRITE_FIELDS))
            before=self.read_points(['scan_seq'])['scan_seq']
            scan_error=''
            scan={}
            try:
                scan=self.read_points(['scan_seq','scan_state','barcode'])
            except (ValueError,UnicodeError) as exc:
                scan=self.read_points(['scan_seq','scan_state'])
                scan['barcode']='解码失败：'+str(exc)
                scan_error='扫码数据无效：'+str(exc)
            after=self.read_points(['scan_seq'])['scan_seq']
            stable=(not before%2 and before==after==scan.get('scan_seq'))
            state=scan.get('scan_state')
            text=scan.get('barcode','')
            if state==2 and not scan_error and (len(text)!=BARCODE_BYTES or '\0' in text):
                scan_error='扫码数据无效：成功结果必须为完整16字节ASCII，不能含空字节'
            if state in {0,3}:
                # Failure/idle payload may be stale or undecodable; never reuse it.
                scan_error=''
            elif state!=2:
                scan_error='扫码数据无效：未知读码状态{}'.format(state)
            complete=stable and not scan_error and state in {2,3}
            live=dict(scan,scan_seq=after,barcode=text.replace('\0','␀'))
            monitor_values=dict(values,**live)
            if complete:
                values.update(dict(scan,barcode='' if state==3 else text))
            elif not stable:
                scan_error='扫码正在更新（尚未提交）；点表实时刷新，完整记录保留上一条'
            if self.recorder:
                self.recorder.record({name:monitor_values[name] for name in WRITE_FIELDS},'读取',is_write=False)
                self.recorder.record(live,'读取' if stable and not scan_error else '实时读取（未提交）',is_write=False)
                if complete:
                    self.recorder.record({'barcode':live['barcode']},
                        '读取（固定16字节）' if state==2 else '读码失败（仅显示寄存器残留）',is_write=False)
            return dict(values=values,monitor_values=monitor_values,scan_error=scan_error)

    def write_values(self,values):
        if self.recorder: self.recorder.record(values,'准备写入')
        try: super().write_values(values)
        except Exception:
            if self.recorder: self.recorder.record(values,'写入结果不确定')
            raise
        if self.recorder: self.recorder.record(values,'写入成功（非机械完成）')


class LightService:
    """One I/O worker: dimensions first, trigger last; no application-level retry."""
    def __init__(self,config,callback,transport_factory=LightTransport):
        self.config,self.callback,self.factory=config,callback,transport_factory
        self.stop_event=Event(); self.queue=Queue(maxsize=1); self.thread=None
        self.write_inhibit=Event(); self._write_generation=0

    def start(self):
        self.thread=Thread(target=self._run,daemon=True,name='PLC-light')
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread and self.thread is not current_thread(): self.thread.join(3)

    def suspend_writes(self):
        if not self.write_inhibit.is_set():
            self.write_inhibit.set()
            self._write_generation+=1

    def resume_writes(self):
        # Never replay a pre-stop queued target after the operator starts a new order.
        while True:
            try:
                item=self.queue.get_nowait()
                item[-1](False,'旧变距请求已中止，未重新下发')
            except Empty: break
        self.write_inhibit.clear()

    def submit(self,seq,targets,done):
        if self.write_inhibit.is_set(): raise RuntimeError('Host已停止业务写入，PLC通讯监视保持连接')
        self.queue.put_nowait((self._write_generation,seq,targets,done))

    def _write_cancelled(self,generation):
        return self.stop_event.is_set() or self.write_inhibit.is_set() or generation!=self._write_generation

    def _run(self):
        transport=None
        try:
            transport=self.factory(self.config); transport.connect()
            while not self.stop_event.is_set():
                snap=transport.snapshot()
                self.callback(dict(connected=True,ready=self.config.write_enabled,read_only=not self.config.write_enabled,
                                   read_at=time.monotonic(),error='',**snap))
                try: generation,seq,targets,done=self.queue.get_nowait()
                except Empty:
                    self.stop_event.wait(self.config.poll_seconds); continue
                if self.stop_event.is_set(): done(False,'PLC连接已关闭'); break
                if self._write_cancelled(generation): done(False,'Host已中止旧变距请求，PLC通讯保持'); continue
                try:
                    transport.write_values({key:targets[key] for key in ('target_length','target_width')})
                    if self._write_cancelled(generation):
                        done(False,'旧写入已中止，未提交变距请求序号；PLC通讯保持')
                        continue
                    transport.write_values({'tool_request_seq':seq})
                except Exception as exc:
                    done(False,str(exc)); raise
                done(True,'')
        except Exception as exc:
            self.callback(dict(connected=False,ready=False,read_only=not self.config.write_enabled,
                               values={},read_at=0,error=str(exc)))
        finally:
            if transport: transport.close()
            while True:
                try: item=self.queue.get_nowait(); item[-1](False,'PLC连接已关闭')
                except Empty: break
