"""Plan and independently validate a synthetic order using the installed project package."""
import argparse
import json
from pathlib import Path

from palletizing_algorithm import plan_order, validate_result
from palletizing_algorithm.contracts import parse_plan_request, result_to_contract


def main():
    project = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=project / 'runtime/results/example.json')
    args = parser.parse_args()
    request = json.loads((project / 'examples/order.json').read_text(encoding='utf-8'))
    pallet, orders, settings, gripper = parse_plan_request(request)
    result = plan_order(pallet, orders, settings=settings, gripper=gripper)
    errors = validate_result(result)
    if errors:
        raise SystemExit('\n'.join(errors))
    payload = result_to_contract(result)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'{result.box_count} cartons, {result.pallet_count} pallet(s): {args.output}')


if __name__ == '__main__':
    main()
