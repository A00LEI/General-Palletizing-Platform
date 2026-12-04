"""双工位纸箱码垛上位机。"""  # 执行`"""双工位纸箱码垛上位机。"""`，完成完成当前函数的既定步骤中的这一项明确操作。

from .controller import MasterController  # 从.controller导入当前模块需要的类型、函数或类。
from .excel_io import PlanValidationError, load_order_plan  # 从.excel_io导入当前模块需要的类型、函数或类。
from .models import BoxSpec, OrderPlan, Placement, StationContext, StationState  # 从.models导入当前模块需要的类型、函数或类。
from .persistence import JsonStateStore  # 从.persistence导入当前模块需要的类型、函数或类。

__all__ = [  # 把`[`的结果写入代码中名为__all__的数据（`__all__`），供完成当前函数的既定步骤后续使用。
    "BoxSpec",  # 向上一行的函数调用或集合构造继续传入`"BoxSpec"`。
    "JsonStateStore",  # 向上一行的函数调用或集合构造继续传入`"JsonStateStore"`。
    "MasterController",  # 向上一行的函数调用或集合构造继续传入`"MasterController"`。
    "OrderPlan",  # 向上一行的函数调用或集合构造继续传入`"OrderPlan"`。
    "Placement",  # 向上一行的函数调用或集合构造继续传入`"Placement"`。
    "PlanValidationError",  # 向上一行的函数调用或集合构造继续传入`"PlanValidationError"`。
    "StationContext",  # 向上一行的函数调用或集合构造继续传入`"StationContext"`。
    "StationState",  # 向上一行的函数调用或集合构造继续传入`"StationState"`。
    "load_order_plan",  # 向上一行的函数调用或集合构造继续传入`"load_order_plan"`。
]  # 结束当前多行参数、集合或表达式。
