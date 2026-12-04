from copy import deepcopy
from pathlib import Path
import time

import pytest

from pallet_host.controller import ControllerError
from pallet_host.plc_demo import SimulationRig
from pallet_host.plc_test_settings import default_settings,fill_test_barcodes,prepare_test,import_excel
from .plc_fixture import wait_for
from .test_plc_workbench_settings import workbook

ROOT = Path(__file__).resolve().parents[2]


def wait_scan(rig):
    def ready():
        rig.prepare_resources()
        c = rig.controller.interlock.owner
        return c if c and c.phase=='scan' else None
    return wait_for(ready,timeout=30)


def finish_manual(rig,count):
    end = time.monotonic()+30
    last = None
    while time.monotonic()<end:
        rig.prepare_resources()
        c = rig.controller.interlock.owner
        if c and c.phase=='scan' and (c.cycle,c.attempt)!=last:
            rig.queue_scan('correct')
            last = c.cycle,c.attempt
        if len(rig.completed)==count and rig.idle_for_settings():
            return
        time.sleep(0.02)
    raise AssertionError((rig.controller.snapshot(),rig.errors))


def test_custom_order_known_other_sku_rejection_rescan_and_repeat(tmp_path):
    rig = SimulationRig(tmp_path/'run',ROOT,interactive=True)
    try:
        rig.connect_headless()
        c = rig.controller
        wait_for(lambda: c._ready_plc() and all(c.connections.get(x) for x in ['algorithm','vision','robot']))
        order = import_excel(workbook(tmp_path/'custom.xlsx'),tmp_path/'library')
        settings = fill_test_barcodes(default_settings(ROOT),order.orders)
        settings['automatic_scan'] = False
        settings['pallet'].update(length_mm=800,width_mm=600,max_height_mm=900)
        settings['tool'].update(offset_l=10,offset_w=5)
        prepared = prepare_test(order,settings,rig.directory/'tests')
        task = rig.start_prepared(prepared)
        owner = wait_scan(rig)
        with pytest.raises(ValueError,match='不同'):
            rig.queue_scan('other',sku=owner.sku,barcode=c.catalog.materials[owner.sku][0])
        other = next(o.order_id for o in order.orders if o.order_id!=owner.sku)
        wrong_code = c.catalog.materials[other][0]
        rig.queue_scan('other',sku=other,barcode=wrong_code)
        wait_for(lambda: c.interlock.owner.phase=='scan_rejected')
        assert c.plc_view()['scans'][str(owner.station)]['actual']==other
        assert not rig.plc.control('status')['values']['permit_consumed']
        assert not rig.completed
        changed = deepcopy(settings)
        changed['pallet']['length_mm']=1100
        changed['materials'][owner.sku]=['FUTURE-ONLY']
        candidate = prepare_test(order,changed,rig.directory/'tests')
        with pytest.raises(ControllerError,match='尚未结束'):
            rig.start_prepared(candidate)
        assert c.catalog.materials[owner.sku]==settings['materials'][owner.sku]
        assert rig.manager.config.default_plan['pallet']['length_mm']==800
        cycle = owner.cycle
        c.request_rescan(owner.station)
        owner2 = wait_scan(rig)
        assert owner2.cycle==cycle and owner2.attempt==2
        finish_manual(rig,3)
        assert c._job(task).status=='DONE'
        count = len(c.jobs)
        time.sleep(0.15)
        assert len(c.jobs)==count  # Does not automatically submit the built-in DEMO workbook.
        rig.start_prepared(prepare_test(order,settings,rig.directory/'tests'))
        finish_manual(rig,6)
        assert not rig.errors
        result = next(rig.manager.output_directory.glob('*.json'))
        import json
        payload = json.loads(result.read_text(encoding='utf8'))
        assert {o['order_id'] for o in payload['orders']}=={o.order_id for o in order.orders}
        assert payload['settings']['max_search_nodes'] is None
        assert payload['settings']['time_limit_seconds'] is None
        commands = rig.plc.control('status')['commands']
        actual = {(x['target_length'],x['target_width']) for x in commands if x['command_kind']==2}
        assert (170,105) in actual and (130,95) in actual
    finally:
        rig.close()


def test_future_wrong_sku_choice_cannot_accidentally_send_a_correct_code(tmp_path):
    from types import SimpleNamespace
    rig = SimulationRig(tmp_path/'run',ROOT)
    try:
        rig.queue_scan('other',sku='DEMO-A',barcode='00000001')
        assert rig.take_scan(SimpleNamespace(sku='DEMO-A',cycle=1,attempt=1)) is None
        assert not rig.automatic_scan
        assert not rig.scan_events
        rig.queue_scan('correct')
        assert rig.take_scan(SimpleNamespace(sku='DEMO-A',cycle=1,attempt=1))['barcode']=='00000001'
        with rig._fault_lock:
            rig.pending_scan = dict(kind='other',sku='DEMO-B',barcode='00000002',identity=(1,2))
        assert rig.take_scan(SimpleNamespace(sku='DEMO-A',cycle=2,attempt=1)) is None
        assert not rig.pending_scan
    finally:
        rig.close()
