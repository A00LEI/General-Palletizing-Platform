"""Pending material requests acknowledged only by explicit operator actions."""
from .agv import AGVAdapter,AGVCommand


class ManualLogisticsAdapter(AGVAdapter):
    def __init__(self):
        self.history=[]
        self.pending={}
        self.acknowledged=set()

    def record(self,command):
        if command.command_id in self.pending:
            if self.pending[command.command_id]!=command:
                raise ValueError('物料请求ID冲突')
            return False
        self.history.append(command)
        if command.command_id:
            self.pending[command.command_id]=command
        return True

    def request_source(self,station_id,spec_code,command_id=None,run_id=''):
        return self.record(AGVCommand('REQUEST_SOURCE',station_id,spec_code,command_id=command_id or '',run_id=run_id))

    def release_source(self,station_id,spec_code,reason):
        self.record(AGVCommand('RELEASE_SOURCE',station_id,spec_code,reason))

    def request_output_pallet(self,station_id,pallet_no):
        self.record(AGVCommand('REQUEST_OUTPUT',station_id,str(pallet_no)))

    def release_output_pallet(self,station_id,pallet_no,reason):
        self.record(AGVCommand('RELEASE_OUTPUT',station_id,str(pallet_no),reason))

    def transfer_source(self,from_station_id,to_station_id,spec_code,command_id=None,run_id=''):
        return self.record(AGVCommand('TRANSFER_SOURCE',from_station_id,spec_code,command_id=command_id or '',
            run_id=run_id,target_station_id=to_station_id))

    def request_full_pallet(self,task_id,spec_code,quantity,run_id=''):
        return self.record(AGVCommand('REQUEST_FULL_PALLET',0,spec_code,command_id=task_id,run_id=run_id,metadata={'quantity':quantity}))

    def acknowledge(self,command_id):
        if command_id not in self.pending:
            raise ValueError('未知物料请求')
        self.acknowledged.add(command_id)

    def is_acknowledged(self,command_id):
        return command_id in self.acknowledged

    def pending_commands(self):
        return [v for k,v in self.pending.items() if k not in self.acknowledged]

    def reset(self):
        self.history.clear()
        self.pending.clear()
        self.acknowledged.clear()
