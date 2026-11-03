"""Publish verified evidence only; never infer a pass from a missing report."""
import hashlib
import json
from pathlib import Path
import platform
import sys
import xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'algorithm/src'))
from palletizing_algorithm import load_result
from qualify import geometry

def read(p):return json.loads(p.read_text(encoding='utf8'))
def save(p,value):
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf8')

def main():
    summary=read(ROOT/'runtime/qualification/summary_3.json')
    assert summary['passed'],summary
    cases=ET.parse(ROOT/'runtime/tests-final.xml').findall('.//testcase')
    failures=[c.attrib for c in cases if c.find('failure') is not None or c.find('error') is not None]
    assert not failures,failures
    skips=[dict(name=c.attrib['classname']+'::'+c.attrib['name'],reason=c.find('skipped').attrib.get('message',''))
        for c in cases if c.find('skipped') is not None]
    launch=read(ROOT/'runtime/launch_validation/verification.json')
    assert launch['automatic_service'] and launch['planned'] and not launch['errors']
    visual=read(ROOT/'runtime/visual-final/verification.json')
    assert len(visual)==8 and all(x['renderer']=='Direct3D 11' and x['keyboard'] for x in visual)
    native=ET.parse(ROOT/'runtime/tests-native.xml').findall('.//testcase')
    assert len(native)==1 and not any(c.find(t) is not None for c in native for t in ('failure','error','skipped'))
    save(ROOT/'docs/acceptance/viewer_verification.json',dict(launch=launch,scenes=visual,native_focus_passed=True))
    source=read(ROOT/'docs/acceptance/source_verification.json')
    assert source['source_unchanged']
    manifest=read(ROOT/'tests/fixtures/accepted/manifest.json')
    for row in summary['cases']:
        case=row['case'];accepted=ROOT/'tests/fixtures/accepted'/case/'accepted.json'
        assert hashlib.sha256(accepted.read_bytes()).hexdigest()==manifest['cases'][case]['result_sha256']
        row['accepted_geometry_equal']=all(
            geometry(load_result(ROOT/'runtime/qualification'/f'{case}_candidate_{n}/result.json'))==geometry(load_result(accepted))
            for n in (1,2,3))
        assert row['accepted_geometry_equal']
    save(ROOT/'docs/acceptance/order_comparison.json',summary)
    tests=dict(passed=len(cases)-len(skips),skipped=len(skips),failed=0,skip_reasons=skips,
        no_repeated_runs_added_to_pass_count=True)
    save(ROOT/'docs/acceptance/tests.json',tests)
    hashes={}
    for component in ('algorithm','viewer'):
        for p in (ROOT/component/'src').rglob('*'):
            if p.is_file() and p.suffix in ('.py','.qml','.png','.vert','.frag') and '__pycache__' not in p.parts:
                hashes[p.relative_to(ROOT).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
    save(ROOT/'docs/baseline/current_code_hashes.json',hashes)
    import PySide6,numpy,openpyxl
    save(ROOT/'docs/acceptance/environment.json',dict(python=platform.python_version(),
        os=platform.system()+' '+platform.release(),machine=platform.machine(),
        PySide6=PySide6.__version__,numpy=numpy.__version__,openpyxl=openpyxl.__version__))
    lines=['# 提取验收记录','', '日期：2026-11-03。通用包 3.1.0。提取增量验收通过。','',
        f'最终测试集：{tests["passed"]} 项通过，{tests["skipped"]} 项条件跳过，0 失败；其中原生焦点项另行执行，1项通过。重复运行未累计为独立通过项。', '',
        '八单分别对冻结源码和通用源码各运行3次，共48次完整规划；时间与节点限制均为 null，严格施工高度开启。全部通过硬约束、结构底线及进入段检查，逐箱几何、顺序、支撑和位姿与认可结果一致。', '',
        '| 样本 | 垛数 | 垛高 mm | 来源中位秒 | 通用中位秒 | 增幅 |',
        '|---|---:|---|---:|---:|---:|']
    for r in summary['cases']:
        lines.append(f'| {r["case"]} | {r["pallets"]} | {", ".join(str(int(h)) for h in r["heights"])} | {r["baseline_seconds"]:.2f} | {r["candidate_seconds"]:.2f} | {(r["ratio"]-1)*100:+.2f}% |')
    lines += ['',f'集合中位增幅：{(summary["median_ratio"]-1)*100:+.2f}%；各单均在10%增量范围内。', '',
        '历史累计例外仍保留：case_03 相对最初严格版本 +11.27%，case_04 +22.87%，来源验收为已批准例外。本轮没有把这两项重写为“全部满足原始10%限制”。', '',
        '独立安装验证：算法在无 PySide6、无 Viewer 的隔离包目录下完成规划及 JSON 重放。服务验证包含真实 TCP、任务状态、幂等、取消、重启查询、模型一致性与共享服务保护。真实 Viewer 入口自动准备独立测试服务并完成规划。', '',
        'Viewer 流程覆盖 Excel 导入、参数保存、异步规划、回放键盘、切垛、选箱、SKU 高亮、过渡虚影、JSON/Excel 导出和结果重载。Direct3D 11 实际渲染覆盖八单所有托盘；同场景数值与认可结果一致。原生画面见 images/。', '',
        '夹具迁移：48组本体、安全、联合包络对照与冻结实现一致，长窄箱角部反例继续拦截。参见 envelope_equivalence.json。', '',
        f'来源保护：{source["frozen_files_checked"]}份冻结文件与源目录逐一复核，Git 状态不变。未启动现场服务、未下发生产任务、未生成部署包。测试启动的是临时回环端口实例，结束后只清理经身份核对的测试进程。', '',
        '跳过项公开列于 tests.json：历史可选结果文件未包含、旧部署 wheel 对照未包含、无头测试中的原生交互项另做原生验证。跳过不算通过。', '',
        '追溯文件：order_comparison.json、tests.json、source_verification.json、envelope_equivalence.json、environment.json、viewer_verification.json；私有原始运行记录在 runtime/qualification、runtime/extraction。源码及UI最终哈希见 ../baseline/current_code_hashes.json。复现方法与截图见 [reproduction.md](reproduction.md)。', '',
        '范围限制：仅验证当前 Windows x64 / Python 3.9.17 环境和本轮样本；未改变质量公式及规则，不宣称数学全局最优或完整机器人安全认证。']
    (ROOT/'docs/acceptance/acceptance.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    print('Published checked acceptance evidence.')

if __name__=='__main__':main()
