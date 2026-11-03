"""Pure algorithm example. No Viewer import and no service required."""
import json
from pathlib import Path
from palletizing_algorithm import parse_plan_request,plan_order,validate_result,result_to_contract,load_result

def main():
    root=Path(__file__).resolve().parents[1]
    request=json.loads((root/'examples/order.json').read_text(encoding='utf8'))
    pallet,orders,settings,gripper=parse_plan_request(request)
    result=plan_order(pallet,orders,settings=settings,gripper=gripper)
    assert not validate_result(result)
    payload=result_to_contract(result)
    assert not validate_result(load_result(payload))
    path=root/'runtime/examples/result.json';path.parent.mkdir(parents=True,exist_ok=True)
    index=2
    while path.exists():
        path=path.parent/f'result_{index:03d}.json';index+=1
    with path.open('x',encoding='utf8') as stream:
        json.dump(payload,stream,ensure_ascii=False,indent=2)
    print(path)

if __name__=='__main__':main()
