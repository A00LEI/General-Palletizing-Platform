"""Explicit Windows maintenance; automatic Viewer startup remains start-only."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from . import local_service
from .runtime_identity import implementation_digest


def _owned_identity(config):
    identity = local_service.probe(config)
    if (Path(identity.get('config_path') or '.').resolve() != config
            or Path(identity.get('code_source') or '.').resolve() != Path(__file__).with_name('service.py')
            or identity.get('config_sha256') != hashlib.sha256(config.read_bytes()).hexdigest()):
        raise RuntimeError('端口实例不属于当前源码目录和配置，或配置已修改；未关闭服务。')
    return identity


def inspect(config):
    config = Path(config).resolve()
    local_service.endpoint(config)
    local_service.check_storage(config)
    try:
        identity = _owned_identity(config)
    except ConnectionRefusedError:
        return dict(state='stopped', message='算法服务已关闭', service={})
    current = implementation_digest(Path(__file__).parent)
    matches = identity.get('implementation_digest') == current
    return dict(state='ready' if matches else 'outdated',
                message='算法就绪 · 版本已匹配' if matches else '算法版本已变更，请重启服务',
                service=identity, current_digest=current)


def _process_info(pid, port):
    # Only numeric values enter PowerShell source; paths arrive as JSON output.
    script = f'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$listener = @(Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction Stop |
    Where-Object {{ $_.LocalAddress -eq '127.0.0.1' -and $_.OwningProcess -eq {int(pid)} }})
if ($listener.Count -ne 1) {{ throw 'Service listener identity changed.' }}
$process = Get-CimInstance Win32_Process -Filter 'ProcessId = {int(pid)}'
if ($null -eq $process) {{ throw 'Service process disappeared.' }}
$process | Select-Object ExecutablePath,CommandLine | ConvertTo-Json -Compress
'''
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, encoding='utf-8', timeout=15,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError('无法核实端口所属进程；未关闭服务。' + result.stderr.strip())
    return json.loads(result.stdout)


def _command_arguments(command):
    shell = ctypes.WinDLL('shell32', use_last_error=True)
    shell.CommandLineToArgvW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    shell.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    count = ctypes.c_int()
    pointer = shell.CommandLineToArgvW(command, ctypes.byref(count))
    if not pointer:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return [pointer[i] for i in range(count.value)]
    finally:
        kernel.LocalFree(pointer)


class _WindowsProcess:
    """Hold an OS handle across identity checks, suspension and termination."""
    def __init__(self, pid):
        if os.name != 'nt':
            raise RuntimeError('关闭和重启入口目前只支持 Windows。')
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        signatures = {
            'OpenProcess': ([ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong], ctypes.c_void_p),
            'CloseHandle': ([ctypes.c_void_p], ctypes.c_bool),
            'WaitForSingleObject': ([ctypes.c_void_p, ctypes.c_ulong], ctypes.c_ulong),
            'QueryFullProcessImageNameW': ([ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p,
                                           ctypes.POINTER(ctypes.c_ulong)], ctypes.c_bool),
            'TerminateProcess': ([ctypes.c_void_p, ctypes.c_uint], ctypes.c_bool),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.kernel, name)
            function.argtypes, function.restype = arguments, result
        self.nt = ctypes.WinDLL('ntdll')
        for name in ('NtSuspendProcess', 'NtResumeProcess'):
            function = getattr(self.nt, name)
            function.argtypes, function.restype = [ctypes.c_void_p], ctypes.c_long
        # TERMINATE | SUSPEND_RESUME | QUERY_LIMITED_INFORMATION | SYNCHRONIZE
        self.handle = self.kernel.OpenProcess(0x1 | 0x800 | 0x1000 | 0x100000, False, int(pid))
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.suspended = False

    def executable(self):
        size = ctypes.c_ulong(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not self.kernel.QueryFullProcessImageNameW(self.handle, 0, buffer, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return Path(buffer.value).resolve()

    def suspend(self):
        if self.kernel.WaitForSingleObject(self.handle, 0) != 258:
            raise RuntimeError('服务进程已经退出，请刷新状态。')
        if self.nt.NtSuspendProcess(self.handle) < 0:
            raise RuntimeError('无法暂停服务接单以检查任务；未关闭服务。')
        self.suspended = True

    def terminate(self):
        if not self.kernel.TerminateProcess(self.handle, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        if self.kernel.WaitForSingleObject(self.handle, 5000) != 0:
            raise RuntimeError('等待服务退出超时，未启动新实例。')
        self.suspended = False

    def close(self):
        try:
            if self.suspended and self.kernel.WaitForSingleObject(self.handle, 0) == 258:
                if self.nt.NtResumeProcess(self.handle) < 0:
                    raise RuntimeError('恢复服务接单失败，请检查进程状态。')
        finally:
            self.kernel.CloseHandle(self.handle)


def _verify_process(process, info, config):
    executable = process.executable()
    allowed = {Path(value).resolve() for value in (sys.executable, getattr(sys, '_base_executable', sys.executable))}
    allowed |= {path.with_name('pythonw.exe') for path in allowed}
    allowed |= {path.with_name('python.exe') for path in allowed}
    if executable not in allowed or executable != Path(info.get('ExecutablePath') or '.').resolve():
        raise RuntimeError('端口进程不是本平台 Python 环境；未关闭服务。')
    arguments = _command_arguments(info.get('CommandLine') or '')
    # The maintained launcher always supplies exactly this module/config pair.
    expected = ['-m', 'palletizing_algorithm', '--config']
    if (len(arguments) < 5 or arguments[-4:-1] != expected
            or Path(arguments[-1]).resolve() != config):
        raise RuntimeError('进程启动命令不属于当前算法服务；未关闭服务。')


def _require_idle(config):
    settings = json.loads(config.read_text(encoding='utf8'))
    directory = Path(settings.get('state_directory', 'runtime/algorithm_service'))
    state_file = (directory if directory.is_absolute() else config.parent / directory) / 'tasks.json'
    # The service persists queued tasks BEFORE starting any planning child and
    # replaces this file atomically. Read only while its parent is suspended:
    # no task can be accepted between this check and termination (legacy too).
    data = json.loads(state_file.read_text(encoding='utf8'))
    rows = data.get('tasks')
    if data.get('protocol_version') != 3 or not isinstance(rows, list):
        raise RuntimeError('无法核实任务记录；未关闭服务。')
    states = [row.get('state') for row in rows]
    if any(state not in {'queued', 'running', 'succeeded', 'failed', 'cancelled'} for state in states):
        raise RuntimeError('任务记录存在未知状态；未关闭服务。')
    active = sum(state in {'queued', 'running'} for state in states)
    if active:
        raise RuntimeError(f'还有 {active} 个排队或运行中的任务，请等待完成后重试；未关闭服务。')


def _stop(config):
    try:
        identity = _owned_identity(config)
    except ConnectionRefusedError:
        return
    _, port = local_service.endpoint(config)
    process = _WindowsProcess(identity['pid'])
    try:
        info = _process_info(identity['pid'], port)
        _verify_process(process, info, config)
        # Re-probe after the OS lookup while holding the original process handle.
        again = _owned_identity(config)
        if (again.get('pid'), again.get('instance_id')) != (identity.get('pid'), identity.get('instance_id')):
            raise RuntimeError('服务实例已变化，请刷新状态；未关闭服务。')
        process.suspend()
        if hashlib.sha256(config.read_bytes()).hexdigest() != identity['config_sha256']:
            raise RuntimeError('检查期间配置发生变化；未关闭服务。')
        _require_idle(config)
        process.terminate()
    finally:
        process.close()


def perform(action, config, *, on_progress=lambda message: None):
    """Called only by an explicit maintenance button; never by auto startup."""
    if action not in {'start', 'stop', 'restart'}:
        raise ValueError('未知服务操作。')
    config = Path(config).resolve()
    local_service.endpoint(config)
    local_service.check_storage(config)
    if action in {'stop', 'restart'}:
        lock = config.with_suffix('.start.lock')
        try:
            descriptor = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise RuntimeError('另一服务操作正在进行，请稍后重试。')
        try:
            os.write(descriptor, str(os.getpid()).encode('ascii'))
            on_progress('正在核对服务身份和任务状态…')
            _stop(config)
        finally:
            os.close(descriptor)
            lock.unlink()
    if action in {'start', 'restart'}:
        on_progress('正在启动并核验算法服务…')
        local_service.perform('start', config)
        return inspect(config)
    return dict(state='stopped', message='算法服务已关闭', service={})
