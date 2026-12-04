from __future__ import annotations  # 延迟解析类型注解，兼容Python 3.9中的前向类型引用。

import hashlib  # 导入当前模块运行所需的标准库或第三方依赖。
import json
from dataclasses import replace
import math
import re  # 导入当前模块运行所需的标准库或第三方依赖。
from collections import Counter  # 从collections导入当前模块需要的类型、函数或类。
from pathlib import Path  # 从pathlib导入当前模块需要的类型、函数或类。
from typing import Dict, Iterable, List, Optional, Sequence, Tuple  # 从typing导入当前模块需要的类型、函数或类。

from openpyxl import load_workbook  # 从openpyxl导入当前模块需要的类型、函数或类。

from .models import BoxSpec, OrderPlan, PalletChunk, Placement, Pose6  # 从.models导入当前模块需要的类型、函数或类。


class PlanValidationError(ValueError):  # 定义PlanValidationError类，集中封装这一组相关状态和行为。
    pass  # 保留语法占位，本分支无需执行额外动作。


ORDER_HEADERS = ("纸箱规格", "长", "宽", "高", "数量")  # 把`("纸箱规格", "长", "宽", "高", "数量")`的结果写入代码中名为ORDER_HEADERS的数据（`ORDER_HEADERS`），供完成当前函数的既定步骤后续使用。
WEIGHT_HEADERS = {'重量(kg)', '单箱重量(kg)', '箱重(kg)', '重量kg', 'weight_kg', 'weight(kg)',
                  '重量', '单箱重量', '箱重'}


def _weight_column(headers):
    normalized = [str(h).lower().replace('（', '(').replace('）', ')').replace(' ', '') for h in headers]
    if any(h in {'重量(g)', '单箱重量(g)', '箱重(g)', 'weight_g', 'weight(g)', '重量(克)', '重量(斤)'} for h in normalized):
        raise PlanValidationError('重量单位必须为kg；请先转换为kg并将表头改为“重量(kg)”。')
    columns = [i for i, h in enumerate(normalized) if h in WEIGHT_HEADERS]
    if len(columns) > 1:
        raise PlanValidationError('订单只能有一个单箱重量列，单位kg。')
    return columns[0] if columns else None


def _weight(value, row_number):
    if value is None or isinstance(value, str) and not value.strip():
        return 0.0
    try:
        if isinstance(value, bool):
            raise ValueError('boolean weight')
        number = float(value)
        if not math.isfinite(number) or number < 0:
            raise ValueError('invalid weight')
        return number
    except (TypeError, ValueError) as exc:
        raise PlanValidationError('第{}行单箱重量必须是有限非负数（kg），空白或0表示未知。'.format(row_number)) from exc


RESULT_HEADERS = (
    "垛位",
    "序号",
    "纸箱规格",
    "过渡坐标(x,y,z,Rx,Ry,Rz)",
    "码放坐标(x,y,z,Rx,Ry,Rz)",
)  # V3正式结果：两点姿态相同，机器人依次MoveL至过渡点和码放点。
V2_RESULT_HEADERS = ("垛位", "序号", "纸箱规格", "码放坐标(x,y,z,Rx,Ry,Rz)")
LEGACY_RESULT_HEADERS = ("垛位", "序号", "纸箱规格", "码放坐标(x,y,z,Rz,Ry,Rx)")  # 仅保留旧文件字段顺序识别能力；欧拉角类型改变后不建议复用旧任务结果。
COORDINATE_PATTERN = re.compile(r"^\s*\(?\s*(.*?)\s*\)?\s*$")  # 把`re.compile(r"^\s*\(?\s*(.*?)\s*\)?\s*$")`的结果写入代码中名为COORDINATE_PATTERN的数据（`COORDINATE_PATTERN`），供完成当前函数的既定步骤后续使用。


def file_sha256(path: Path) -> str:  # 定义file_sha256，负责计算文件哈希以支持安全断点恢复。
    digest = hashlib.sha256()  # 把`hashlib.sha256()`的结果写入用于累计计算文件SHA-256的哈希器（`digest`），供计算文件哈希以支持安全断点恢复后续使用。
    with path.open("rb") as stream:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
        for block in iter(lambda: stream.read(1024 * 1024), b""):  # 遍历当前集合中的每个元素，逐项完成计算文件哈希以支持安全断点恢复。
            digest.update(block)  # 调用`digest.update`并传入所列参数，用于计算文件哈希以支持安全断点恢复。
    return digest.hexdigest()  # 将`digest.hexdigest()`作为计算文件哈希以支持安全断点恢复的最终结果返回给调用方。


def _normalized_headers(values: Sequence[object]) -> Tuple[str, ...]:  # 定义_normalized_headers，负责执行名称所描述的单一职责。
    return tuple("" if value is None else str(value).strip() for value in values)  # 将`tuple("" if value is None else str(value).strip() for value in values)`作为完成当前函数的既定步骤的最终结果返回给调用方。


def _positive_float(value: object, label: str, row: int) -> float:  # 定义_positive_float，负责执行名称所描述的单一职责。
    try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
        result = float(value)  # 把`float(value)`的结果写入当前函数逐步构造并最终返回的结果（`result`），供完成当前函数的既定步骤后续使用。
    except (TypeError, ValueError) as exc:  # 捕获指定异常，阻止错误直接终止上位机进程。
        raise PlanValidationError("第{}行{}不是数值。".format(row, label)) from exc  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    if result <= 0:  # 检查条件`result <= 0`；成立时进入该保护或业务分支。
        raise PlanValidationError("第{}行{}必须大于0。".format(row, label))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    return result  # 将`result`作为完成当前函数的既定步骤的最终结果返回给调用方。


def _positive_int(value: object, label: str, row: int) -> int:  # 定义_positive_int，负责执行名称所描述的单一职责。
    try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
        number = float(value)  # 把`float(value)`的结果写入代码中名为number的数据（`number`），供完成当前函数的既定步骤后续使用。
    except (TypeError, ValueError) as exc:  # 捕获指定异常，阻止错误直接终止上位机进程。
        raise PlanValidationError("第{}行{}不是整数。".format(row, label)) from exc  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    if not number.is_integer() or number <= 0:  # 检查条件`not number.is_integer() or number <= 0`；成立时进入该保护或业务分支。
        raise PlanValidationError("第{}行{}必须是正整数。".format(row, label))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    return int(number)  # 将`int(number)`作为完成当前函数的既定步骤的最终结果返回给调用方。


def read_order_specs(path: Path) -> Dict[str, BoxSpec]:  # 定义read_order_specs，负责解析订单工作簿中的纸箱规格。
    workbook = load_workbook(str(path), read_only=True, data_only=True)  # 把`load_workbook(str(path), read_only=True, data_only=True)`的结果写入由openpyxl打开的Excel工作簿（`workbook`），供解析订单工作簿中的纸箱规格后续使用。
    try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
        sheet = workbook.active  # 把`workbook.active`的结果写入代码中名为sheet的数据（`sheet`），供解析订单工作簿中的纸箱规格后续使用。
        rows = sheet.iter_rows(values_only=True)  # 把`sheet.iter_rows(values_only=True)`的结果写入代码中名为rows的数据（`rows`），供解析订单工作簿中的纸箱规格后续使用。
        try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
            headers = _normalized_headers(next(rows))  # 把`_normalized_headers(next(rows))`的结果写入Excel首行读取到的列标题（`headers`），供解析订单工作簿中的纸箱规格后续使用。
        except StopIteration as exc:  # 捕获指定异常，阻止错误直接终止上位机进程。
            raise PlanValidationError("订单文件为空。") from exc  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        if headers[: len(ORDER_HEADERS)] != ORDER_HEADERS:  # 检查条件`headers[: len(ORDER_HEADERS)] != ORDER_HEADERS`；成立时进入该保护或业务分支。
            raise PlanValidationError("订单表头必须为：{}。".format("、".join(ORDER_HEADERS)))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        specs: Dict[str, BoxSpec] = {}
        weight_column = _weight_column(headers)
        for row_number, values in enumerate(rows, start=2):  # 遍历当前集合中的每个元素，逐项完成解析订单工作簿中的纸箱规格。
            if not any(value is not None and str(value).strip() for value in values):  # 检查条件`not any(value is not None and str(value).strip() for value in values)`；成立时进入该保护或业务分支。
                continue  # 跳过本轮剩余逻辑，继续处理下一个元素。
            code = "" if values[0] is None else str(values[0]).strip()  # 把`"" if values[0] is None else str(values[0]).strip()`的结果写入代码中名为code的数据（`code`），供解析订单工作簿中的纸箱规格后续使用。
            if not code:  # 检查条件`not code`；成立时进入该保护或业务分支。
                raise PlanValidationError("订单第{}行纸箱规格为空。".format(row_number))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            if code in specs:  # 检查条件`code in specs`；成立时进入该保护或业务分支。
                raise PlanValidationError("订单中纸箱规格{}重复。".format(code))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            specs[code] = BoxSpec(  # 把`BoxSpec(`的结果写入代码中名为specs[code]的数据（`specs[code]`），供解析订单工作簿中的纸箱规格后续使用。
                code=code,  # 把`code,`的结果写入代码中名为code的数据（`code`），供解析订单工作簿中的纸箱规格后续使用。
                length=_positive_float(values[1], "长", row_number),  # 把`_positive_float(values[1], "长", row_number),`的结果写入代码中名为length的数据（`length`），供解析订单工作簿中的纸箱规格后续使用。
                width=_positive_float(values[2], "宽", row_number),  # 把`_positive_float(values[2], "宽", row_number),`的结果写入代码中名为width的数据（`width`），供解析订单工作簿中的纸箱规格后续使用。
                height=_positive_float(values[3], "高", row_number),  # 把`_positive_float(values[3], "高", row_number),`的结果写入代码中名为height的数据（`height`），供解析订单工作簿中的纸箱规格后续使用。
                quantity=_positive_int(values[4], "数量", row_number),
                weight_kg=_weight(values[weight_column] if weight_column is not None and weight_column < len(values) else None,
                                  row_number),
            )  # 结束当前多行参数、集合或表达式。
        if not specs:  # 检查条件`not specs`；成立时进入该保护或业务分支。
            raise PlanValidationError("订单中没有纸箱数据。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        return specs  # 将`specs`作为解析订单工作簿中的纸箱规格的最终结果返回给调用方。
    finally:  # 无论前述操作成功或失败都执行资源清理。
        workbook.close()  # 调用`workbook.close`并传入所列参数，用于解析订单工作簿中的纸箱规格。


def parse_pose(value: object, row_number: int) -> Pose6:  # 定义parse_pose，负责把Excel坐标文本转换为六维数值坐标。
    if value is None:  # 检查条件`value is None`；成立时进入该保护或业务分支。
        raise PlanValidationError("结果第{}行码放坐标为空。".format(row_number))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    match = COORDINATE_PATTERN.match(str(value))  # 把`COORDINATE_PATTERN.match(str(value))`的结果写入代码中名为match的数据（`match`），供把Excel坐标文本转换为六维数值坐标后续使用。
    if match is None:  # 检查条件`match is None`；成立时进入该保护或业务分支。
        raise PlanValidationError("结果第{}行码放坐标格式错误。".format(row_number))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    parts = [part.strip() for part in match.group(1).split(",")]  # 把`[part.strip() for part in match.group(1).split(",")]`的结果写入代码中名为parts的数据（`parts`），供把Excel坐标文本转换为六维数值坐标后续使用。
    if len(parts) != 6:  # 检查条件`len(parts) != 6`；成立时进入该保护或业务分支。
        raise PlanValidationError("结果第{}行码放坐标必须包含6个数值。".format(row_number))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
        pose = tuple(float(part) for part in parts)  # 六维机器人姿态顺序为 x、y、z、Rx、Ry、Rz（XYZ 内旋）。
    except ValueError as exc:  # 捕获指定异常，阻止错误直接终止上位机进程。
        raise PlanValidationError("结果第{}行码放坐标含非数值字段。".format(row_number)) from exc  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    return pose  # type: ignore[return-value]；将`pose`作为把Excel坐标文本转换为六维数值坐标的最终结果返回给调用方。


def read_placements(
    path: Path,
    task_id: str,
    specs: Dict[str, BoxSpec],
    require_pallets_from_one: bool = True,
) -> List[Placement]:
    """读取正式V3五列结果，并兼容导入旧四列结果。"""
    workbook = load_workbook(str(path), read_only=True, data_only=True)
    try:
        rows = workbook.active.iter_rows(values_only=True)
        try:
            headers = _normalized_headers(next(rows))
        except StopIteration as exc:
            raise PlanValidationError("码垛结果文件为空。") from exc
        if headers[: len(RESULT_HEADERS)] == RESULT_HEADERS:
            result_version, legacy_angle_order = 3, False
        elif headers[: len(V2_RESULT_HEADERS)] == V2_RESULT_HEADERS:
            result_version, legacy_angle_order = 2, False
        elif headers[: len(LEGACY_RESULT_HEADERS)] == LEGACY_RESULT_HEADERS:
            result_version, legacy_angle_order = 1, True
        else:
            raise PlanValidationError(
                "结果表头必须为：{}（仅导入时兼容旧四列格式）。".format("、".join(RESULT_HEADERS))
            )
        raw: List[Tuple[int, int, str, Pose6, Pose6]] = []
        for row_number, values in enumerate(rows, start=2):
            if not any(value is not None and str(value).strip() for value in values):
                continue
            pallet_no = _positive_int(values[0], "垛位", row_number)
            sequence = _positive_int(values[1], "序号", row_number)
            spec_code = "" if values[2] is None else str(values[2]).strip()
            if spec_code not in specs:
                raise PlanValidationError("结果第{}行规格{}不在订单中。".format(row_number, spec_code))
            if result_version == 3:
                transition_pose = parse_pose(values[3], row_number)
                placement_pose = parse_pose(values[4], row_number)
                if transition_pose[3:] != placement_pose[3:]:
                    raise PlanValidationError("结果第{}行过渡点与码放点姿态必须完全一致。".format(row_number))
            else:
                placement_pose = parse_pose(values[3], row_number)
                transition_pose = placement_pose
            if legacy_angle_order:
                x, y, z, rz, ry, rx = placement_pose
                placement_pose = (x, y, z, rx, ry, rz)
                transition_pose = placement_pose
            raw.append((pallet_no, sequence, spec_code, transition_pose, placement_pose))
        if not raw:
            raise PlanValidationError("码垛结果中没有纸箱数据。")
        raw.sort(key=lambda item: (item[0], item[1]))
        pallet_numbers = sorted({item[0] for item in raw})
        if require_pallets_from_one and pallet_numbers != list(range(1, pallet_numbers[-1] + 1)):
            raise PlanValidationError("垛位编号必须从1连续递增。")
        for pallet_no in pallet_numbers:
            sequences = [item[1] for item in raw if item[0] == pallet_no]
            if sequences != list(range(1, len(sequences) + 1)):
                raise PlanValidationError("垛位{}内序号必须从1连续递增且不能重复。".format(pallet_no))
        return [
            Placement(
                pallet_no=pallet_no,
                sequence=sequence,
                spec_code=spec_code,
                pose=placement_pose,
                transition_pose=transition_pose,
                placement_id="{}:{}:{}".format(task_id, pallet_no, sequence),
            )
            for pallet_no, sequence, spec_code, transition_pose, placement_pose in raw
        ]
    finally:
        workbook.close()


def load_order_plan(order_path: str, result_path: str, task_id: str) -> OrderPlan:  # 定义load_order_plan，负责读取订单和码垛结果并生成可执行规划。
    order = Path(order_path).resolve()  # 把`Path(order_path).resolve()`的结果写入代码中名为order的数据（`order`），供读取订单和码垛结果并生成可执行规划后续使用。
    result = Path(result_path).resolve()  # 把`Path(result_path).resolve()`的结果写入当前函数逐步构造并最终返回的结果（`result`），供读取订单和码垛结果并生成可执行规划后续使用。
    if not order.is_file():  # 检查条件`not order.is_file()`；成立时进入该保护或业务分支。
        raise PlanValidationError("订单文件不存在：{}".format(order))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    if not result.is_file():  # 检查条件`not result.is_file()`；成立时进入该保护或业务分支。
        raise PlanValidationError("码垛结果文件不存在：{}".format(result))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    specs = read_order_specs(order)  # 把`read_order_specs(order)`的结果写入按规格编码索引的订单规格表（`specs`），供读取订单和码垛结果并生成可执行规划后续使用。
    placements = read_placements(result, task_id, specs)  # 把`read_placements(result, task_id, specs)`的结果写入按垛号和序号排列的逐箱码放记录（`placements`），供读取订单和码垛结果并生成可执行规划后续使用。
    actual = Counter(placement.spec_code for placement in placements)  # 把`Counter(placement.spec_code for placement in placements)`的结果写入代码中名为actual的数据（`actual`），供读取订单和码垛结果并生成可执行规划后续使用。
    expected = Counter({code: spec.quantity for code, spec in specs.items()})  # 把`Counter({code: spec.quantity for code, spec in specs.items()})`的结果写入代码中名为expected的数据（`expected`），供读取订单和码垛结果并生成可执行规划后续使用。
    if actual != expected:  # 检查条件`actual != expected`；成立时进入该保护或业务分支。
        details = []  # 把`[]`的结果写入代码中名为details的数据（`details`），供读取订单和码垛结果并生成可执行规划后续使用。
        for code in sorted(set(expected) | set(actual)):  # 遍历当前集合中的每个元素，逐项完成读取订单和码垛结果并生成可执行规划。
            if expected[code] != actual[code]:  # 检查条件`expected[code] != actual[code]`；成立时进入该保护或业务分支。
                details.append("{}计划{}/结果{}".format(code, expected[code], actual[code]))  # 把当前结果加入集合，供后续调度、显示或校验使用。
        raise PlanValidationError("订单与码垛结果数量不一致：{}。".format("，".join(details)))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    delivery_sequence: List[str] = []  # 把`[]`的结果写入代码中名为delivery_sequence的数据（`delivery_sequence`），供读取订单和码垛结果并生成可执行规划后续使用。
    for placement in placements:  # 遍历当前集合中的每个元素，逐项完成读取订单和码垛结果并生成可执行规划。
        if placement.spec_code not in delivery_sequence:  # 检查条件`placement.spec_code not in delivery_sequence`；成立时进入该保护或业务分支。
            delivery_sequence.append(placement.spec_code)  # 把当前结果加入集合，供后续调度、显示或校验使用。
    return OrderPlan(  # 将`OrderPlan(`作为读取订单和码垛结果并生成可执行规划的最终结果返回给调用方。
        task_id=task_id,  # 把`task_id,`的结果写入一次订单任务的唯一编号（`task_id`），供读取订单和码垛结果并生成可执行规划后续使用。
        order_path=str(order),  # 把`str(order),`的结果写入原始订单Excel的绝对路径（`order_path`），供读取订单和码垛结果并生成可执行规划后续使用。
        result_path=str(result),  # 把`str(result),`的结果写入视觉生成的码垛结果Excel路径（`result_path`），供读取订单和码垛结果并生成可执行规划后续使用。
        order_sha256=file_sha256(order),  # 把`file_sha256(order),`的结果写入代码中名为order_sha256的数据（`order_sha256`），供读取订单和码垛结果并生成可执行规划后续使用。
        result_sha256=file_sha256(result),  # 把`file_sha256(result),`的结果写入代码中名为result_sha256的数据（`result_sha256`），供读取订单和码垛结果并生成可执行规划后续使用。
        specs=specs,  # 把`specs,`的结果写入按规格编码索引的订单规格表（`specs`），供读取订单和码垛结果并生成可执行规划后续使用。
        placements=placements,  # 把`placements,`的结果写入按垛号和序号排列的逐箱码放记录（`placements`），供读取订单和码垛结果并生成可执行规划后续使用。
        delivery_sequence=delivery_sequence,  # 把`delivery_sequence,`的结果写入代码中名为delivery_sequence的数据（`delivery_sequence`），供读取订单和码垛结果并生成可执行规划后续使用。
        total_pallets=max(placement.pallet_no for placement in placements),  # 把`max(placement.pallet_no for placement in placements),`的结果写入代码中名为total_pallets的数据（`total_pallets`），供读取订单和码垛结果并生成可执行规划后续使用。
    )  # 结束当前多行参数、集合或表达式。


def verify_plan_files(plan: OrderPlan) -> bool:  # 定义verify_plan_files，负责核对恢复时订单和结果文件是否被修改。
    order = Path(plan.order_path)  # 把`Path(plan.order_path)`的结果写入代码中名为order的数据（`order`），供核对恢复时订单和结果文件是否被修改后续使用。
    result = Path(plan.result_path)  # 把`Path(plan.result_path)`的结果写入当前函数逐步构造并最终返回的结果（`result`），供核对恢复时订单和结果文件是否被修改后续使用。
    if not order.is_file() or not result.is_file():  # 检查条件`not order.is_file() or not result.is_file()`；成立时进入该保护或业务分支。
        return False  # 返回False，明确告诉调用方当前校验或就绪条件尚未满足。
    return file_sha256(order) == plan.order_sha256 and file_sha256(result) == plan.result_sha256  # 将`file_sha256(order) == plan.order_sha256 and file_sha256(result) == plan.result_sha256`作为核对恢复时订单和结果文件是否被修改的最终结果返回给调用方。


def validate_strict_result_payload(payload: dict) -> None:
    """Independent production admission; do not trust just a true mode flag."""
    settings = payload.get("settings", {})
    if (settings.get("strict_construction_height") is not True
            or settings.get("construction_height_rule") != "top_ge_max_bottom_v2"):
        raise PlanValidationError("生产结果必须启用当前严格施工高度规则，历史非严格结果仅供回放。")
    for plan in payload.get("pallets", []):
        floor = 0.0
        for box in sorted(plan.get("placements", []), key=lambda b: b["sequence"]):
            bottom, height = float(box["origin"][2]), float(box["size"][2])
            if not math.isfinite(bottom) or not math.isfinite(height) or height <= 0:
                raise PlanValidationError("施工高度数据必须为有限数且箱高大于0。")
            if bottom + height + 1e-7 < floor:
                raise PlanValidationError("垛{}第{}箱违反严格施工高度：箱顶{}低于已放箱最高底面{}。".format(
                    plan["pallet_id"], box["sequence"], bottom + height, floor))
            floor = max(floor, bottom)


def validate_restored_strict_plan(plan: OrderPlan) -> None:
    """Admit cached execution only against an unchanged strict result file."""
    source=Path(plan.result_path)
    if not source.is_file() or file_sha256(source)!=plan.result_sha256:
        raise PlanValidationError("恢复结果文件缺失或摘要变化，必须重新核对并规划。")
    payload=json.loads(source.read_text(encoding='utf8'))
    validate_strict_result_payload(payload)
    originals={(int(p['pallet_id']),int(b['sequence'])):b
               for p in payload.get('pallets',[]) for b in p.get('placements',[])}
    specs={o['order_id']:o for o in payload.get('orders',[])}
    for box in plan.placements:
        raw=originals.get((box.pallet_no,box.sequence))
        if (raw is None or raw['order_id']!=box.spec_code
                or tuple(float(v) for v in raw['placement_pose'])!=box.pose
                or tuple(float(v) for v in raw['transition_pose'])!=box.effective_transition_pose):
            raise PlanValidationError("恢复快照中的箱体/位姿与严格结果文件不一致。")
        spec=plan.specs[box.spec_code]
        raw_spec=specs[box.spec_code]
        if (spec.length,spec.width,spec.height)!=tuple(float(raw_spec[k]) for k in ('length','width','height')):
            raise PlanValidationError("恢复快照中的规格尺寸与严格结果文件不一致。")


def load_order_plan_json(
    result_path: str,
    task_id: str,
    order_path: str = "",
) -> OrderPlan:
    """把算法V3标准JSON结果转换为上位机可调度的完整整单规划。"""
    result = Path(result_path).resolve()
    if not result.is_file():
        raise PlanValidationError("码垛JSON结果文件不存在：{}".format(result))
    try:
        payload = json.loads(result.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PlanValidationError("码垛JSON结果无法读取：{}".format(exc)) from exc
    if str(payload.get("schema_version")) != "1.0":
        raise PlanValidationError("仅支持schema_version=1.0的码垛结果。")
    validate_strict_result_payload(payload)
    specs: Dict[str, BoxSpec] = {}
    for item in payload.get("orders", []):
        code = str(item.get("order_id", item.get("sku", ""))).strip()
        if not code:
            raise PlanValidationError("JSON结果包含空SKU。")
        specs[code] = BoxSpec(
            code=code,
            length=float(item.get("length", item.get("length_mm"))),
            width=float(item.get("width", item.get("width_mm"))),
            height=float(item.get("height", item.get("height_mm"))),
            quantity=int(item["quantity"]),
        )
    # Weight is Host order metadata; the unchanged algorithm returns geometry only.
    if order_path and Path(order_path).is_file() and Path(order_path).suffix.lower() == '.xlsx':
        source_specs = read_order_specs(Path(order_path))
        for code, spec in list(specs.items()):
            source = source_specs.get(code)
            if source is None:
                raise PlanValidationError('结果SKU不在原订单中：' + code)
            if (spec.length, spec.width, spec.height) != (source.length, source.width, source.height):
                raise PlanValidationError('结果纸箱尺寸与原订单不一致：' + code)
            specs[code] = replace(spec, weight_kg=source.weight_kg)
    placements: List[Placement] = []
    for pallet in payload.get("pallets", []):
        pallet_no = int(pallet["pallet_id"])
        for item in pallet.get("placements", []):
            sequence = int(item["sequence"])
            code = str(item["order_id"])
            if code not in specs:
                raise PlanValidationError("JSON结果中的规格{}未在orders中声明。".format(code))
            transition = tuple(float(value) for value in item["transition_pose"])
            placement = tuple(float(value) for value in item["placement_pose"])
            if len(transition) != 6 or len(placement) != 6:
                raise PlanValidationError("JSON结果中的过渡点和码放点必须各包含6个数值。")
            if transition[3:] != placement[3:]:
                raise PlanValidationError("JSON结果中的过渡点与码放点姿态必须完全一致。")
            placements.append(
                Placement(
                    pallet_no=pallet_no,
                    sequence=sequence,
                    spec_code=code,
                    pose=placement,  # type: ignore[arg-type]
                    transition_pose=transition,  # type: ignore[arg-type]
                    placement_id="{}:{}:{}".format(task_id, pallet_no, sequence),
                )
            )
    placements.sort(key=lambda value: (value.pallet_no, value.sequence))
    if not placements:
        raise PlanValidationError("JSON结果中没有可执行纸箱。")
    actual = Counter(item.spec_code for item in placements)
    expected = Counter({code: spec.quantity for code, spec in specs.items()})
    if actual != expected:
        raise PlanValidationError("JSON结果中订单数量与逐箱位置不一致。")
    delivery_sequence: List[str] = []
    for placement in placements:
        if placement.spec_code not in delivery_sequence:
            delivery_sequence.append(placement.spec_code)
    order_source = Path(order_path).resolve() if order_path else result
    if not order_source.is_file():
        order_source = result
    return OrderPlan(
        task_id=task_id,
        order_path=str(order_source),
        result_path=str(result),
        order_sha256=file_sha256(order_source),
        result_sha256=file_sha256(result),
        specs=specs,
        placements=placements,
        delivery_sequence=delivery_sequence,
        total_pallets=max(item.pallet_no for item in placements),
        execution_metadata={"gripper": dict(payload.get("settings", {}).get("gripper", {})),
                            "schema_version": payload.get("schema_version")},
    )


def load_pallet_chunk(
    order_path: str,
    result_path: str,
    run_id: str,
    revision: int,
    expected_sha256: str,
    expected_pallet_no: Optional[int] = None,
    predecessor_chunk_id: Optional[str] = None,
) -> PalletChunk:
    """读取一个不可变分垛文件，不要求其箱数等于整张订单。"""
    order = Path(order_path).resolve()
    result = Path(result_path).resolve()
    if not order.is_file():
        raise PlanValidationError("订单文件不存在：{}".format(order))
    if not result.is_file():
        raise PlanValidationError("分垛结果文件不存在：{}".format(result))
    actual_sha256 = file_sha256(result)
    if actual_sha256.lower() != expected_sha256.lower():
        raise PlanValidationError("分垛文件SHA256不一致：{}。".format(result))
    specs = read_order_specs(order)
    placements = read_placements(
        result,
        "{}:chunk".format(run_id),
        specs,
        require_pallets_from_one=False,
    )
    pallet_numbers = {item.pallet_no for item in placements}
    if len(pallet_numbers) != 1:
        raise PlanValidationError("分垛文件只能包含一个垛位。")
    pallet_no = next(iter(pallet_numbers))
    if expected_pallet_no is not None and pallet_no != expected_pallet_no:
        raise PlanValidationError(
            "分垛文件中的垛位编号{}与pallet_ready声明的{}不一致。".format(
                pallet_no,
                expected_pallet_no,
            )
        )
    chunk_id = "{}:pallet:{}".format(run_id, pallet_no)
    normalized = tuple(
        Placement(
            pallet_no=item.pallet_no,
            sequence=item.sequence,
            spec_code=item.spec_code,
            pose=item.pose,
            placement_id="{}:{}:{}".format(
                chunk_id,
                item.sequence,
                item.spec_code,
            ),
        )
        for item in placements
    )
    return PalletChunk(
        run_id=run_id,
        pallet_no=pallet_no,
        placements=normalized,
        result_path=str(result),
        result_sha256=actual_sha256,
        revision=revision,
        chunk_id=chunk_id,
        predecessor_chunk_id=predecessor_chunk_id,
        estimated_work=float(len(normalized)),
    )
