"""Read-only commissioning guidance, never a bypass or feedback writer."""
from .plc import codec


POINT_LABELS={
    'host_protocol':'Host协议版本','host_session':'Host会话号','command_id':'命令号','command_kind':'命令类别',
    'command_station':'命令工位','command_cycle':'命令箱周期','command_attempt':'命令扫码尝试','command_result':'命令扫码版本',
    'command_decision':'条码判定（0拒绝／1允许）','box_length':'原始箱长','box_width':'原始箱宽','box_height':'原始箱高',
    'target_length':'吸盘第一轴目标','target_width':'吸盘第二轴目标','commit_id':'最后提交号','host_heartbeat':'Host心跳',
    'snapshot_version':'PLC快照序号','plc_protocol':'PLC协议版本','plc_boot':'PLC启动号','plc_heartbeat':'PLC心跳',
    'accepted_session':'PLC接受的Host会话','safe_adjust':'允许空手调整','robot_empty':'夹具为空','motion_idle':'机器人停稳',
    'adjust_busy':'吸盘调整中','accepted_command':'已接收命令号','done_command':'已完成命令号','command_error':'命令错误码',
    'actual_length':'吸盘第一轴实际尺寸','actual_width':'吸盘第二轴实际尺寸','cycle':'当前箱周期','station':'当前工位',
    'attempt':'当前扫码尝试','armed_cycle':'已准备的箱周期','at_scan':'已到扫码等待点','scan_state':'扫码状态（2成功／3失败）',
    'scan_cycle':'扫码结果箱周期','scan_attempt':'扫码结果尝试号','scan_version':'扫码结果版本','barcode_length':'条码字节长度',
    'barcode':'条码文本','permit_cycle':'已消费许可的箱周期','permit_result':'已消费许可的扫码版本',
    'permit_consumed':'许可已消费','picked_cycle':'物理抓取完成周期','placed_cycle':'物理码放完成周期',
    'adjust_done':'吸盘调整完成命令号','fault_code':'PLC公共故障码','cycle_active':'箱周期仍活动'}


def feedback_guide(view,config,catalog,readback):
    owner=view.get('owner') or {}
    values=view.get('values') or {}
    command=owner.get('pending_command') or readback.get('command_id',{}).get('value',0)
    cycle=owner.get('cycle',0)
    attempt=owner.get('attempt',1)
    phase=owner.get('phase','idle')
    groups=[]
    if not owner:
        groups.append(('初始化（先真实确认空手、停稳；PLC启动号重启后需改变）',
            dict(plc_protocol=1,plc_boot=values.get('plc_boot') or 1,robot_empty=True,motion_idle=True,
                 safe_adjust=True,adjust_busy=False,fault_code=0,cycle_active=False)))
        if readback.get('command_kind',{}).get('value')==1 and command:
            groups.append(('收到OPEN_SESSION后回显',dict(accepted_session=view['session'],accepted_command=command,done_command=command,command_error=0)))
    elif phase=='gripper':
        groups.append(('实际调整完成后回显（实际尺寸必须来自设备）',dict(accepted_command=command,done_command=command,
            adjust_done=command,command_error=0,adjust_busy=False,
            actual_length=owner['targets']['target_length'],actual_width=owner['targets']['target_width'])))
    elif phase=='vision':
        groups.append(('当前等待NetAssist视觉回复，PLC暂无新增完成反馈',{}))
    elif phase=='arm':
        groups.append(('收到ARM并准备本箱后',dict(accepted_command=command,done_command=command,command_error=0,
            cycle=cycle,station=owner['station'],attempt=attempt,armed_cycle=cycle,cycle_active=True,
            robot_empty=True,scan_state=0,scan_version=0,permit_consumed=False,permit_cycle=0,permit_result=0,
            picked_cycle=0,placed_cycle=0,at_scan=False)))
    elif phase=='picked':
        groups.append(('物理抓取并到扫码点后；NetAssist另发PICKED,工位',
            dict(cycle=cycle,station=owner['station'],picked_cycle=cycle,robot_empty=False,at_scan=True,motion_idle=True)))
    elif phase=='scan':
        codes=catalog.materials.get(owner['sku'],[]) if catalog else []
        version=max(1,values.get('scan_version',0)+1)
        base=dict(scan_cycle=cycle,scan_attempt=attempt,scan_version=version,at_scan=True,robot_empty=False)
        if codes:
            groups.append(('正确扫码填写示例',dict(base,scan_state=2,barcode=codes[0],barcode_length=len(codes[0].encode(config.encoding)))))
        other=next((code for sku,codes in (catalog.materials.items() if catalog else []) if sku!=owner['sku'] for code in codes),None)
        if other:
            groups.append(('其他SKU错码填写示例（与正确示例二选一）',dict(base,scan_state=2,barcode=other,barcode_length=len(other.encode(config.encoding)))))
        groups.append(('读码失败填写示例（独立测试）',dict(base,scan_state=3,barcode='',barcode_length=0)))
    elif phase in {'permit','reject_pending','rescan','finish'}:
        data=dict(accepted_command=command,done_command=command,command_error=0)
        if phase=='permit' and owner.get('approved'):
            data.update(permit_cycle=cycle,permit_result=owner['result_version'],permit_consumed=True)
        elif phase=='rescan':
            data.update(attempt=attempt,scan_state=0,scan_version=0,barcode='',barcode_length=0)
        elif phase=='finish':
            data.update(cycle_active=False,robot_empty=True,motion_idle=True)
        groups.append(('设备实际完成当前命令后回显',data))
    elif phase=='placed':
        groups.append(('物理码放完成后；NetAssist另发PLACED,工位',
            dict(placed_cycle=cycle,robot_empty=True,motion_idle=True,at_scan=False)))
    else:
        groups.append(('当前被拦截／需要恢复；核对后使用Host的重读或恢复按钮，不伪造放行',{}))
    lines=['当前阶段：'+phase,'所有下列字段均由外部Modbus服务端维护，Host不会代写。',
        '一组状态先把snapshot_version改为新的奇数，填写后改为新的偶数；PLC心跳需独立持续变化。',
        'Hex是寄存器字节内容；holding布尔字段使用ushort的0／1，不能用bool写入线圈来代替。','']
    for title,data in groups:
        lines.append(title)
        for name,value in data.items():
            point=config.points[name]
            words=codec.encode(value,point,config)
            hex_text=' '.join('{:04X}'.format(word) for word in words)
            lines.append('{} ({}) | {}:{} | {} | 值={} | Hex={}'.format(POINT_LABELS[name],name,point.area,point.address,point.kind,value,hex_text))
        lines.append('')
    return '\n'.join(lines)
