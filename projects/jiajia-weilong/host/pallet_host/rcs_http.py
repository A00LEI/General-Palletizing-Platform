"""Synchronous HTTP transport; called only by the RCS worker, never Qt's GUI thread."""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
from uuid import uuid4


class RcsError(RuntimeError):
    def __init__(self,message,*,uncertain=False,response=None):
        super().__init__(message)
        self.uncertain=uncertain
        self.response=response


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


class RcsHttpClient:
    def call(self,profile,action,body):
        request_id=uuid4().hex[:16]
        path=profile['paths']['query' if action=='QUERY' else 'task_query' if action=='TASK_QUERY' else 'continue_task' if action=='CONTINUE' else 'submit']
        url=profile['base_url']+path
        if action=='RETURN' and profile['return_query_compat']:
            url+='?'+urlencode({'X-lr-version':profile['api_version'],'X-lr-request-id':request_id})
        request=Request(url,data=json.dumps(body,ensure_ascii=False,separators=(',',':')).encode('utf8'),
            headers={'Content-Type':'application/json;charset=UTF-8','X-lr-version':profile['api_version'],
                     'X-lr-request-id':request_id},method='POST')
        trace=dict(action=action,url=url,request_id=request_id,request_body=body)
        try:
            opener=build_opener(ProxyHandler({}),NoRedirect())
            try:
                response=opener.open(request,timeout=profile['timeout_seconds'])
            except HTTPError as error:
                response=error
            with response:
                status=response.code;raw=response.read(1024*1024+1)
            if len(raw)>1024*1024: raise ValueError('RCS响应超过1MiB')
            text=raw.decode('utf-8-sig');trace.update(http_status=status,response_text=text)
            data=json.loads(text)
            trace['response_body']=data
            if not isinstance(data,dict): raise ValueError('RCS响应不是JSON对象')
            if status!=200 or data.get('code')!='SUCCESS' or ('success' in data and data['success'] is not True):
                raise RcsError('RCS拒绝：HTTP {}，{} {}'.format(status,data.get('code',''),data.get('message','')),
                               uncertain=not bool(data.get('code')) or data.get('code')=='SUCCESS',response=trace)
            return trace
        except RcsError: raise
        except (OSError,URLError,ValueError) as error:
            raise RcsError('RCS请求结果不确定：'+str(error),uncertain=action not in {'QUERY','TASK_QUERY'},response=trace) from error
