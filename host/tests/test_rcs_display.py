"""Feedback must identify the affected task without exposing unrelated JSON by default."""
from copy import deepcopy
import json

import pytest
from PySide6.QtWidgets import QApplication,QScrollArea
from pallet_host.rcs_display import feedback,task_feedback,diagnostic,task_description
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from .test_rcs import rcs,ready,drain
from .test_abandon_tasks import controller,ROOT


@pytest.mark.parametrize('trace,error,expected',[
    ({'response_body':{'code':'CARRIER_NOT_FOUND','message':'料架不存在'}},'RCS拒绝','料架不存在（代码：CARRIER_NOT_FOUND）'),
    ({'response_body':{'code':'BUSY','message':'等待位置被占用'}},'RCS拒绝','等待位置被占用（代码：BUSY）'),
    ({'response_body':{'code':'SUCCESS','message':'成功'}},'响应任务号与原请求不一致','响应任务号与原请求不一致'),
    ({'action':'QUERY','response_body':{'code':'SUCCESS','data':{'siteName':'SIM002'}}},'','查询位置：SIM002；不代表已确认停妥'),
    ({},'连接超时\n请核对','连接超时 请核对'),
])
def test_feedback_preserves_real_reason_and_does_not_invent_completion(trace,error,expected):
    assert feedback(trace,error)==expected


def test_pending_retry_does_not_display_previous_rejection_as_current_result():
    job=dict(state='QUEUED',continue_state='NONE',physical='INBOUND',error='',
        events=[dict(response_body=dict(code='FAILED',message='old failure'))])
    assert task_feedback(job)=='排队中'
    job.update(state='ACCEPTED',continue_state='SENDING');assert task_feedback(job)=='发送中'


def test_query_success_is_debug_and_failures_have_carrier_and_station(rcs):
    s,_,mode,logs=rcs;ready(s);s.query('001768');drain(s)
    queries=[line for line,level in logs if level=='DEBUG' and '位置查询' in line]
    assert queries and '001768' in queries[-1]
    assert not any('位置查询' in line for line,level in logs if level=='INFO')
    mode['code']='CARRIER_NOT_FOUND';task=s.prepare(2,'B',manual=True);drain(s)
    errors=[line for line,level in logs if level=='ERROR']
    assert '工位2' in errors[-1] and '000008' in errors[-1] and 'CARRIER_NOT_FOUND' in errors[-1]
    assert task not in errors[-1]  # Full request IDs remain in diagnostics.
    assert s.jobs[task]['events'][-1]['response_body']['code']=='CARRIER_NOT_FOUND'


def test_task_feedback_stays_with_selection_after_another_query_and_json_is_collapsed(rcs,tmp_path):
    s,requests,mode,_=rcs;ready(s);first=s.prepare(1,'A',manual=True);drain(s)
    mode['code']='CARRIER_NOT_FOUND';second=s.prepare(2,'B',manual=True);drain(s)
    app=QApplication.instance() or QApplication([]);old_font=app.font()
    from PySide6.QtGui import QFont,QFontDatabase
    from pathlib import Path
    font=Path('C:/Windows/Fonts/msyh.ttc')
    if font.is_file():QFontDatabase.addApplicationFont(str(font));app.setFont(QFont('Microsoft YaHei',10))
    c=controller(tmp_path/'c');c.attach_rcs(s)
    w=LightHostWorkbenchWindow(c,c.config,root=ROOT,workdir=tmp_path/'gui',auto_prepare=False)
    try:
        page=w.rcs_page;page.select_task(second)
        assert not page.diagnostic_group.isChecked() and page.diagnostic_body.isHidden()
        assert page.ledger.isColumnHidden(0) and not page.ledger.isColumnHidden(12)
        row=page.ledger.currentRow();assert 'CARRIER_NOT_FOUND' in page.ledger.item(row,12).text()
        assert '工位2' in page.task_summary.text() and '000008' in page.task_summary.text()
        assert 'CARRIER_NOT_FOUND' in page.task_summary.text()
        before=deepcopy(s.jobs[second]);mode['code']='SUCCESS';s.query('001768');drain(s);page.refresh()
        assert s.jobs[second]==before and page.selected()['id']==second
        assert 'CARRIER_NOT_FOUND' in page.task_summary.text()
        assert '001768' in page.operation_feedback.text() and '位置查询' in page.operation_feedback.text()
        raw=json.loads(page.detail.toPlainText())
        assert raw['selected_task_response']['request_body']['robotTaskCode']==second
        assert first not in page.detail.toPlainText()
        page.diagnostic_group.setChecked(True);page.full_columns.setChecked(True)
        assert not page.ledger.isColumnHidden(0)
        page.detail_scope.setCurrentIndex(1);assert json.loads(page.detail.toPlainText())['last_request']['action']=='QUERY'
        assert 'CARRIER_NOT_FOUND' in page.task_summary.text()
        page.detail_scope.setCurrentIndex(0);page.full_columns.setChecked(False);page.diagnostic_group.setChecked(False)
        window_requests=len(requests);page.refresh();assert len(requests)==window_requests
        w.resize(1460,1000);w.tabs.setCurrentWidget(page);w.show();app.processEvents()
        scroll=page.findChild(QScrollArea);scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        app.processEvents();assert page.grab().save(str(tmp_path/'rcs_feedback.png'))
    finally:w.close();app.setFont(old_font)


def test_diagnostics_do_not_attach_other_task_response_or_mutate_original():
    job=dict(id='B',kind='DELIVERY',station=2,position='source',site='SIM004',carrier='000008',
        state='NOT_SENT',physical='INBOUND',needs_review=False,events=[],error='',binding=None)
    view=dict(jobs=[job],positions={'001768':{'data':{'siteName':'SIM002'}}},
        last_response={'request_body':{'robotTaskCode':'A'},'response_body':{'code':'FAILED','message':'other'}})
    original=deepcopy(view);raw=diagnostic(view,job)
    assert not raw['selected_task_response'] and raw['carrier_position'] is None
    assert 'other' not in task_description(job) and view==original
    raw['selected_task']['id']='changed';assert job['id']=='B'
