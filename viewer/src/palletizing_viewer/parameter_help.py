"""Viewer parameter help, kept beside UI defaults rather than the algorithm."""
from html import escape

from palletizing_viewer.settings import DEFAULT_UI_SETTINGS


# key: (unit, purpose, adjustment/caveat). Defaults and input ranges are not
# duplicated here, so the descriptions cannot accidentally report saved values
# as factory defaults or disagree with the actual editor's limits.
PARAMETER_HELP = {
    "pallet_length": ("mm", "托盘可用平面沿用户坐标 X 轴的长度。",
                      "应填写实际可用尺寸；增大可扩大排布空间，但不能超过现场可用边界。"),
    "pallet_width": ("mm", "托盘可用平面沿用户坐标 Y 轴的宽度。",
                     "应填写实际可用尺寸；与托盘长共同限制箱体底面的排布范围。"),
    "pallet_height": ("mm", "从托盘码放平面 Z=0 到纸箱最高上表面的允许高度，不含托盘自身厚度。",
                      "增大可能容纳更多层；这不是机器人或工作站整体安全高度，过渡点可能高于此值。"),
    "box_gap": ("mm", "规划中相邻箱体的水平净距。",
                "增大通常减少单层容量；减小不代表实际抓放误差已被消除。它与挤压风险间距不是同一参数。"),
    "support_ratio": ("比例", "非底层纸箱底面积被下层箱体直接支撑的最低比例；0.90 表示 90%。",
                      "增大更严格，可能减少可行摆法；箱底中心受支撑仍为独立硬约束，不因降低比例而取消。"),
    "layer_threshold": ("比例", "单层纸箱总底面积除以托盘面积的打底资格门槛；间距不计入面积分子。",
                        "降低可让更多规格进入打底候选，但还需结合单层容量、同尺寸分组及整层/余数数量判断，不保证强制打底。"),
    "time_limit": ("秒", "整单搜索的可选时间预算；填 0 表示不设上限。",
                   "达到预算后在算法可中断位置返回当前最佳完整合法方案，不是精确到秒的强制终止；预算可能限制优化程度。"),
    "node_limit": ("个节点", "整单搜索允许扩展的节点预算；填 0 表示不设上限。",
                   "它不是订单箱数，也不等于毫秒或单个候选坐标数；较小预算可能错过更优垛型。与时间预算同时设置时先到者生效。"),
    "squeeze_risk_clearance": ("mm", "识别附近已码放纸箱对当前落箱造成侧向挤压风险的水平距离。",
                               "增大更保守，可能限制可用靠入方向；不是要求所有箱间净距达到该数值，也不替代连续扫掠碰撞检查。"),
    "transition_height_factor": ("倍", "过渡点与码放点的高度差 = 此系数 × 箱高，两点姿态一致。",
                                 "例如系数 1.2、箱高 200 mm，高差为 240 mm。增大会加长路径并提高过渡点，需考虑工作站实际行程。"),
    "transition_horizontal_factor": ("倍", "非垂直候选按旋转后 X/Y 对应的箱尺寸乘此系数计算水平偏移。",
                                     "对角候选分别在 X、Y 轴计算，方向由算法选择；0 代表无水平偏移。增大不保证更安全，无安全路径仍会拒绝方案。"),
    "gripper_length": ("mm", "夹具规划基准的外廓长，不含两侧水平余量；预览随纸箱方向旋转。",
                        "按规划输入约定填写。Viewer仅作基准示意，不表示设备实时尺寸；具体碰撞范围由算法模型确定。"),
    "gripper_width": ("mm", "夹具规划基准的外廓宽，不含两侧水平余量。",
                       "与基准长共同确定预览本体，切换SKU不会按纸箱尺寸放大本体；设备控制由外部执行系统负责。"),
    "gripper_clearance": ("mm", "夹具本体在水平方向每侧增加的安全余量。",
                           "具体校验范围按算法模型确定，可能随纸箱尺寸变化；红色范围与基准本体分别表达，填0仍检查几何。"),
    "gripper_contact_height": ("mm", "抓取时纸箱上表面到夹具本体下表面的垂直距离，即吸盘伸出高度。",
                                "请按实际抓取状态填写；增大表示本体离纸箱更高，不会改变码放点以上表面中心为基准的定义。"),
    "gripper_body_height": ("mm", "夹具本体自身的垂直厚度，不含下方吸盘伸出距离。",
                             "与吸盘伸出高度共同确定夹具的垂直包络；填小会低估干涉范围。本模型不替代完整机器人工作站仿真。"),
}


def parameter_tooltip(key, title, minimum, maximum):
    unit, purpose, caution = PARAMETER_HELP[key]
    default = DEFAULT_UI_SETTINGS[key]
    default_text = ("关闭" if not default else "开启") if isinstance(default, bool) else str(default)
    range_text = "关闭 / 开启" if isinstance(default, bool) else f"{minimum:g} ～ {maximum:g}"
    return (
        '<qt><table width="320"><tr><td>'
        f'<b>{escape(title)}</b><p>{escape(purpose)}</p>'
        f'<p>单位：{escape(unit)}　默认值：{escape(default_text)}<br>'
        f'界面允许范围：{range_text}</p>'
        f'<p>{escape(caution)}</p>'
        '<p>修改后须重新规划才影响结果。保存设置仅保存 Viewer 参数，不修改算法服务配置或其他调用方参数。</p>'
        '</td></tr></table></qt>'
    )
