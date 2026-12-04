"""Human-readable RCS feedback; raw traces and state remain authoritative."""
from copy import deepcopy

ACTION_NAMES={'DELIVERY':'送料','RETURN':'撤料','CONTINUE':'继续送料','QUERY':'位置查询','REGISTERED':'现场登记'}
STATE_NAMES={'NEW':'待发送','NONE':'未请求','NOT_SENT':'未发送','QUEUED':'排队中','SENDING':'发送中',
    'ACCEPTED':'接口已受理','REJECTED':'接口拒绝','UNCERTAIN':'受理结果不确定','STOPPED_NOT_SENT':'已停止，未发送',
    'REGISTERED':'现场登记','AWAIT_OPERATOR':'等待人工允许撤料'}
PHYSICAL_NAMES={'INBOUND':'尚未确认到位','AT_SOURCE':'已登记在拆垛位','AT_OUTPUT':'已登记在码垛位',
    'DEPARTED':'已登记离位，尚未解除占用','RELEASED':'已解除占用'}


def one_line(value):return ' '.join(str(value or '').split())


def context(job):
    return '工位{} · {}{}｜料架{}'.format(job['station'],
        '码垛位' if job.get('position','source')=='output' else '拆垛位',
        ' '+job['site'] if job.get('site') else '',job['carrier'])


def feedback(trace,error=''):
    trace=trace or {};body=trace.get('response_body') or {}
    if not isinstance(body,dict):body={}
    code=body.get('code');message=one_line(body.get('message'))
    if code and code!='SUCCESS':
        return (message or '接口拒绝')+'（代码：'+str(code)+'）'
    if error:return one_line(error)
    if trace.get('action')=='QUERY':
        data=body.get('data') or {}
        if isinstance(data,dict):
            return '查询位置：'+str(data.get('siteName') or data.get('siteCode') or '未返回位置')+'；不代表已确认停妥'
    return message or '接口已受理；不代表动作已完成'


def task_feedback(job):
    if job.get('error'):
        events=job.get('events') or []
        return feedback(events[-1] if events else None,job['error'])
    stage=job.get('continue_state','NONE')
    if stage=='NONE':stage=job['state']
    if stage!='ACCEPTED':return STATE_NAMES.get(stage,stage)
    return '接口已受理；'+PHYSICAL_NAMES.get(job['physical'],job['physical'])


def selected_trace(view,job):
    """Do not attach another task's most recent response to the selection."""
    if job is None:return view.get('last_response') or {}
    events=job.get('events') or []
    return events[-1] if events else {}


def diagnostic(view,job):
    carrier=job['carrier'] if job else ''
    return dict(selected_task=deepcopy(job),carrier_position=deepcopy(view.get('positions',{}).get(carrier)),
        selected_task_response=deepcopy(selected_trace(view,job)))


def task_description(job):
    if job is None:return '请选择一条任务查看反馈；查询结果见最近操作反馈。'
    binding=job.get('binding');production=(binding['order_id']+'／第'+str(binding['pallet_no'])+'垛') if binding else '未关联生产'
    lines=[context(job)+'｜'+ACTION_NAMES.get(job['kind'],job['kind'])+('｜SKU '+job['sku'] if job.get('sku') else ''),
        '当前登记：'+PHYSICAL_NAMES.get(job['physical'],job['physical'])+'｜'+production+
            ('｜旧任务待核对' if job['needs_review'] else ''),
        '最近反馈：'+task_feedback(job)]
    return '\n'.join(lines)


def operation_description(view):
    trace=view.get('last_response') or {}
    if not trace:return '最近操作反馈：尚无接口响应'
    body=trace.get('request_body') or {};action=trace.get('action')
    task=body.get('robotTaskCode') or body.get('triggerCode')
    job=next((j for j in view.get('jobs',[]) if j['id']==task),None)
    label=context(job) if job else '料架'+str(body.get('carrierCode') or '—')
    return '最近操作反馈：'+label+'｜'+ACTION_NAMES.get(action,'请求')+'｜'+feedback(trace,view.get('error',''))
