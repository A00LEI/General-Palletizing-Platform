"""Submit an explicit order to an already-running generic service."""
import argparse
import json
from pathlib import Path
import time
import uuid
from palletizing_algorithm.client import AlgorithmServiceClient
from palletizing_algorithm import load_result,validate_result

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=19000)
    parser.add_argument('--request-id',default=None);args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    client=AlgorithmServiceClient('127.0.0.1',args.port)
    request=json.loads((root/'examples/order.json').read_text(encoding='utf8'))
    task=client.submit_plan(args.request_id or 'example-'+uuid.uuid4().hex,request)['task']
    while task['state'] in ('queued','running'):
        time.sleep(.2);task=client.get_task(task['task_id'])['task']
    if task['state']!='succeeded':raise RuntimeError(task)
    result=client.get_result(task['task_id'])['result']
    assert not validate_result(load_result(result))
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
