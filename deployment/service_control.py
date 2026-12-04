"""Verified Windows algorithm start/stop/restart shared by source launchers.

Never kill by a process name, a bare PID file, or a port table alone. Windows
can hide a second SO_REUSEADDR listener; enumerate exact project commands too.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
FROZEN = getattr(sys, 'frozen', False)
if FROZEN:
    from palletizing_runtime import runtime_root, service_config, algorithm_exe, build_identity
    ROOT = runtime_root()
SAMPLES = ROOT / "test_data/integration"
KNOWN_CONFIGS = (ROOT / "algorithm/service_config.json", SAMPLES / "service_config.json")
if FROZEN:
    KNOWN_CONFIGS = (service_config(),)
RUN_DIR = ROOT / "runtime/processes"
LOG = ROOT / "runtime/logs/algorithm.log"


def _normal(path) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def _expected_images() -> set[str]:
    if FROZEN:
        return {_normal(algorithm_exe())}
    bases = (Path(sys.executable), Path(getattr(sys, "_base_executable", sys.executable)),
             ROOT / ".runtime/Scripts/python.exe")
    return {_normal(base.with_name(name)) for base in bases for name in ("python.exe", "pythonw.exe")}


def _kernel():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = (wintypes.DWORD,wintypes.BOOL,wintypes.DWORD)
    k.OpenProcess.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    k.TerminateProcess.argtypes = (wintypes.HANDLE,wintypes.UINT)
    k.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD))
    k.GetProcessTimes.argtypes = (wintypes.HANDLE,*[ctypes.POINTER(wintypes.FILETIME)]*4)
    k.CreateMutexW.argtypes = (wintypes.LPVOID,wintypes.BOOL,wintypes.LPCWSTR)
    k.CreateMutexW.restype = wintypes.HANDLE
    k.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    return k


def _identity(pid: int, *, terminate=False):
    k=_kernel()
    handle=k.OpenProcess(0x1000 | (1 if terminate else 0),False,int(pid))
    if not handle:
        return None
    keep=False
    try:
        image=ctypes.create_unicode_buffer(32768)
        size=wintypes.DWORD(len(image))
        times=[wintypes.FILETIME() for _ in range(4)]
        if not k.QueryFullProcessImageNameW(handle,0,image,ctypes.byref(size)):
            raise OSError(ctypes.get_last_error(),"无法核验服务可执行文件")
        if not k.GetProcessTimes(handle,*[ctypes.byref(t) for t in times]):
            raise OSError(ctypes.get_last_error(),"无法核验服务创建时间")
        creation=(int(times[0].dwHighDateTime)<<32)|int(times[0].dwLowDateTime)
        keep=terminate
        return (_normal(image.value),creation,int(handle))
    finally:
        if not keep:
            k.CloseHandle(handle)


def _argv(command: str) -> list[str]:
    shell=ctypes.WinDLL("shell32",use_last_error=True)
    shell.CommandLineToArgvW.argtypes=(wintypes.LPCWSTR,ctypes.POINTER(ctypes.c_int))
    shell.CommandLineToArgvW.restype=ctypes.POINTER(wintypes.LPWSTR)
    count=ctypes.c_int()
    pointer=shell.CommandLineToArgvW(command,ctypes.byref(count))
    if not pointer:
        return []
    k=_kernel()
    k.LocalFree.argtypes=(ctypes.c_void_p,)
    k.LocalFree.restype=ctypes.c_void_p
    try:
        return [pointer[i] for i in range(count.value)]
    finally:
        k.LocalFree(ctypes.cast(pointer,ctypes.c_void_p))


def _recognized(item: dict) -> bool:
    image=item.get("ExecutablePath")
    command=item.get("CommandLine")
    if not image or not command or _normal(image) not in _expected_images():
        return False
    args=_argv(command)
    if FROZEN:
        return (len(args) == 3 and args[1] == '--config'
                and _normal(args[2]) in {_normal(p) for p in KNOWN_CONFIGS})
    if len(args)>=5 and args[1:3]==["-m","palletizing_algorithm.service"]:
        try:
            config=args[args.index("--config")+1]
        except (ValueError,IndexError):
            return False
        return _normal(config) in {_normal(p) for p in KNOWN_CONFIGS}
    return (len(args)==4 and _normal(args[1])==_normal(ROOT/"快捷启动/background_runner.py")
            and args[2:]==["run","algorithm"])


def _snapshot(port: int) -> dict:
    port=int(port)
    if not 0<port<65536:
        raise ValueError("服务端口无效")
    script=("$ErrorActionPreference='Stop';[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
            "$owners=@(Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq "+str(port)+
            " | Select-Object -ExpandProperty OwningProcess -Unique);"
            "$items=@(Get-CimInstance Win32_Process | Where-Object {"
            "$_.Name -in @('python.exe','pythonw.exe','PalletAlgorithmService.exe') -or $_.ProcessId -in $owners}"
            " | Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine);"
            "@{listeners=$owners;processes=$items}|ConvertTo-Json -Depth 4 -Compress")
    powershell = str(Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe')
    result=subprocess.run([powershell,"-NoProfile","-NonInteractive","-Command",script],
                          capture_output=True,timeout=12,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    # Avoid a first-time encoding module import on the GUI monitor thread.
    # PowerShell output above is explicitly UTF-8; strip an optional BOM here.
    stdout = result.stdout.decode('utf-8').lstrip('\ufeff') if isinstance(result.stdout, bytes) else result.stdout
    stderr = result.stderr.decode('utf-8', errors='replace') if isinstance(result.stderr, bytes) else result.stderr
    if result.returncode:
        raise RuntimeError("无法核验9000服务身份，拒绝操作："+stderr.strip())
    return json.loads(stdout)


def _verified(snapshot: dict) -> dict[int,dict]:
    found={}
    excluded={os.getpid()}
    own=next((p for p in snapshot.get('processes',[]) if int(p['ProcessId'])==os.getpid()),None)
    if own is not None:
        parent=next((p for p in snapshot.get('processes',[]) if p['ProcessId']==own.get('ParentProcessId')),None)
        venv_images={_normal(ROOT/'.runtime/Scripts'/name) for name in ('python.exe','pythonw.exe')}
        if (parent and parent.get('ExecutablePath') and _normal(parent['ExecutablePath']) in venv_images
                and parent.get('CommandLine') and _argv(parent['CommandLine'])[1:]==_argv(own['CommandLine'])[1:]):
            excluded.add(int(parent['ProcessId']))
    for item in snapshot.get("processes",[]):
        if int(item["ProcessId"]) in excluded:
            continue  # The foreground 04 controller is not a listening server.
        if not _recognized(item):
            continue
        identity=_identity(int(item["ProcessId"]))
        if identity is not None and identity[0]==_normal(item["ExecutablePath"]):
            found[int(item["ProcessId"])]=dict(item,creation_filetime=identity[1])
    unknown=set(map(int,snapshot.get("listeners",[])))-set(found)
    if unknown:
        raise RuntimeError("算法端口被无法核验的进程占用，拒绝结束进程。PID："+str(sorted(unknown)))
    return found


def _instances(candidates: dict[int,dict]) -> set[int]:
    """A Windows venv launcher waits for its base interpreter, but never serves.

    Exempt it only with the exact venv executable, parent-child relationship
    and identical module/config arguments. Two actual interpreters still fail.
    """
    wrappers=set()
    venv_images={_normal(ROOT/".runtime/Scripts"/name) for name in ("python.exe","pythonw.exe")}
    # A controller may live in an isolated/installed layout while using the
    # invoking venv. Keep that interpreter's dependencies, and recognize its
    # exact launcher/child pair with the same command checks below.
    if _normal(sys.executable) != _normal(getattr(sys, '_base_executable', sys.executable)):
        venv_images.update(_normal(Path(sys.executable).with_name(name))
                           for name in ('python.exe', 'pythonw.exe'))
    for pid,item in candidates.items():
        if _normal(item['ExecutablePath']) not in venv_images:
            continue
        args=_argv(item['CommandLine'])
        if any(child.get('ParentProcessId')==pid and
               _argv(child['CommandLine'])[1:]==args[1:] for child in candidates.values()):
            wrappers.add(pid)
    return set(candidates)-wrappers


def _terminate_checked(item: dict,port: int=9000) -> None:
    pid=int(item["ProcessId"])
    identity=_identity(pid,terminate=True)
    if identity is None:
        return
    image,created,handle=identity
    k=_kernel()
    try:
        if image!=_normal(item["ExecutablePath"]) or created!=item["creation_filetime"]:
            raise RuntimeError(f"PID {pid}身份变化，拒绝停止")
        # Re-read the exact command while holding the verified process handle.
        current=next((p for p in _snapshot(port)["processes"] if int(p["ProcessId"])==pid),None)
        if current is None:
            return
        if not _recognized(current) or current["CommandLine"]!=item["CommandLine"]:
            raise RuntimeError(f"PID {pid}命令行变化，拒绝停止")
        if not k.TerminateProcess(handle,0):
            raise OSError(ctypes.get_last_error(),f"服务PID {pid}停止失败")
    finally:
        k.CloseHandle(handle)


def _port(config: Path) -> int:
    if _normal(config) not in {_normal(p) for p in KNOWN_CONFIGS}:
        raise ValueError("仅允许本项目已知的算法配置")
    return int(json.loads(config.read_text(encoding="utf-8")).get("port",9000))


def _package() -> Path:
    source=ROOT/"algorithm/src/palletizing_algorithm"
    if source.is_dir():
        return source.resolve()
    spec=importlib.util.find_spec("palletizing_algorithm")
    if spec is None or not spec.origin:
        raise RuntimeError("算法包未安装")
    return Path(spec.origin).resolve().parent


def _digest(package: Path) -> str:
    spec=importlib.util.spec_from_file_location("_runtime_identity_probe",package/"runtime_identity.py")
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.implementation_digest(package)


def _ping(port: int) -> dict:
    with socket.create_connection(("127.0.0.1",port),timeout=1) as connection:
        connection.settimeout(1)
        connection.sendall(b'{"protocol_version":3,"type":"ping"}\n')
        with connection.makefile("rb") as stream:
            return json.loads(stream.readline(131072).decode("utf-8"))


def probe(config: Path) -> dict:
    """Read-only heartbeat. Identity alone never authorizes process control."""
    response=_ping(_port(config))
    service=response.get("service",{})
    if FROZEN:
        expected = build_identity()
        valid = (response.get('type') == 'pong' and response.get('protocol_version') == 3
                 and service.get('build_id') == expected['build_id']
                 and service.get('implementation_digest') == expected['algorithm_digest']
                 and service.get('config_path') and _normal(service['config_path']) == _normal(config)
                 and service.get('code_source') and _normal(service['code_source']) == _normal(algorithm_exe()))
        if not valid:
            raise RuntimeError('算法服务版本或配置不匹配。请在当前任务完成后使用本部署目录的服务管理入口。')
        return service
    package=_package()
    if (response.get("type")!="pong" or response.get("protocol_version")!=3
            or not service.get("config_path") or _normal(service["config_path"])!=_normal(config)
            or not service.get("code_source") or _normal(service["code_source"])!=_normal(package/"service.py")
            or service.get("implementation_digest")!=_digest(package)
            or "strict_construction_height" not in service.get("capabilities",[])):
        raise RuntimeError("9000服务不是当前唯一源码/配置实例，或不支持严格施工高度。请使用12_重启算法服务.vbs。")
    return service


def verify(config: Path) -> dict:
    """Full read-only process/endpoint/source verification, including duplicates."""
    candidates=_verified(_snapshot(_port(config)))
    service=probe(config)
    if _instances(candidates)!={service.get("pid")}:
        raise RuntimeError("9000服务不是当前唯一源码/配置实例。请使用12_重启算法服务.vbs。")
    return service


def stop(config: Path) -> list[int]:
    port=_port(config)
    targets=_verified(_snapshot(port))
    if FROZEN:
        if not targets:
            return []
        service = verify(config)
        message = dict(protocol_version=3, type='release_shutdown', instance_id=service['instance_id'])
        with socket.create_connection(('127.0.0.1', port), timeout=3) as connection:
            connection.settimeout(3)
            connection.sendall((json.dumps(message) + '\n').encode('utf8'))
            response = json.loads(connection.makefile('rb').readline())
        if response.get('type') != 'release_stopping':
            raise RuntimeError(response.get('error', {}).get('message', '服务未确认停止，未结束任何进程。'))
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if not _verified(_snapshot(port)):
                return sorted(targets)
            time.sleep(.2)
        raise RuntimeError('服务尚未退出，未强制结束进程。请查看日志。')
    for item in targets.values():
        _terminate_checked(item,port)
    deadline=time.monotonic()+10
    while True:
        current=_snapshot(port)
        remaining=_verified(current)
        if not remaining and not current.get("listeners"):
            break
        if time.monotonic()>=deadline:
            raise RuntimeError("算法服务未完全停止，拒绝启动第二个服务")
        time.sleep(.2)
    record=RUN_DIR/"algorithm.json"
    if record.is_file():
        try:
            payload=json.loads(record.read_text(encoding="utf-8"))
        except (OSError,ValueError):
            payload={}  # Registry corruption must not defeat a verified stop.
        if payload.get("pid") in targets:
            record.unlink()
    return sorted(targets)


def start(config: Path, *, on_progress=None) -> dict:
    port=_port(config)
    existing=_verified(_snapshot(port))
    if existing:
        service=verify(config)  # Reuse only an exactly current, unique service.
        _record_service(service)
        return service
    if on_progress is not None:
        on_progress("starting")
    package = None if FROZEN else _package()
    environment=os.environ.copy()
    if package is not None and package== (ROOT/"algorithm/src/palletizing_algorithm").resolve():
        environment["PYTHONPATH"]=str(package.parent)+os.pathsep+environment.get("PYTHONPATH","")
    if FROZEN:
        command = [str(algorithm_exe()), '--config', str(config.resolve())]
    else:
        pythonw=ROOT/".runtime/Scripts/pythonw.exe"
        if not pythonw.is_file():
            pythonw=Path(sys.executable).with_name("pythonw.exe")
        command = [str(pythonw), '-m', 'palletizing_algorithm.service', '--config', str(config.resolve())]
    LOG.parent.mkdir(parents=True,exist_ok=True)
    with LOG.open("a",encoding="utf-8") as log:
        process=subprocess.Popen(command,
            cwd=str(ROOT),env=environment,stdin=subprocess.DEVNULL,stdout=log,stderr=log,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),close_fds=True)
    deadline=time.monotonic()+30
    while True:
        if process.poll() is not None:
            raise RuntimeError("算法服务启动失败；详情见 runtime/logs/algorithm.log")
        try:
            service=verify(config)
            break
        except (OSError,RuntimeError,ValueError) as error:
            if time.monotonic()>=deadline:
                raise RuntimeError("算法服务未通过启动核验："+str(error)) from error
            time.sleep(.2)
    _record_service(service)
    return service


def _record_service(service: dict) -> None:
    identity=_identity(service["pid"])
    if identity is None:
        raise RuntimeError("服务在登记前退出")
    RUN_DIR.mkdir(parents=True,exist_ok=True)
    record=dict(component="algorithm",pid=service["pid"],image=identity[0],creation_filetime=identity[1],
                instance_id=service["instance_id"],config_path=service["config_path"],code_source=service["code_source"])
    temporary=RUN_DIR/"algorithm.tmp"
    temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding="utf-8")
    temporary.replace(RUN_DIR/"algorithm.json")


def perform(action: str,config: Path, *, on_progress=None) -> object:
    """Serialize controls; an active computation may be interrupted by stop."""
    key=hashlib.sha256(str(ROOT.resolve()).casefold().encode("utf-8")).hexdigest()[:16]
    k=_kernel()
    ctypes.set_last_error(0)
    handle=k.CreateMutexW(None,True,"Local\\PalletizingServiceControl."+key)
    if not handle:
        raise OSError(ctypes.get_last_error(),"无法锁定服务控制")
    owned=ctypes.get_last_error()!=183
    try:
        if not owned:
            raise RuntimeError("另一个服务启动/停止操作尚未结束，请稍后重试")
        if action=="stop":
            return stop(config)
        if action=="restart":
            stop(config)
        if action in {"start","restart"}:
            return start(config, on_progress=on_progress)
        if action=="verify":
            return verify(config)
        raise ValueError("无效服务控制操作")
    finally:
        if owned:
            k.ReleaseMutex(handle)
        k.CloseHandle(handle)


def main() -> int:
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["start","stop","restart","verify"])
    parser.add_argument("--config",type=Path,default=ROOT/"algorithm/service_config.json")
    args=parser.parse_args()
    try:
        result=perform(args.action,args.config)
        print(json.dumps(result,ensure_ascii=False))
        if sys.executable.lower().endswith("pythonw.exe"):
            ctypes.windll.user32.MessageBoxW(0,"算法服务操作完成；当前源码、配置和功能已核验。","算法服务",0x40)
        return 0
    except Exception as error:
        LOG.parent.mkdir(parents=True,exist_ok=True)
        with LOG.open("a",encoding="utf-8") as log:
            log.write("\n服务控制失败："+str(error)+"\n")
        if sys.executable.lower().endswith("pythonw.exe"):
            ctypes.windll.user32.MessageBoxW(0,str(error),"算法服务操作失败",0x10)
        else:
            print(str(error),file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
