from __future__ import annotations  # 延迟解析类型注解，保持项目在Python 3.9环境中的兼容性。

import ctypes  # 调用Windows互斥量和窗口激活接口，实现无需第三方依赖的单实例运行。
import os  # 判断当前运行平台，避免在非Windows测试环境中访问不存在的Win32接口。
import time  # 在首次窗口尚未创建完成时短暂重试查找，保证快速双击也能唤醒原窗口。
from typing import Optional  # 为Windows句柄的可空状态提供明确类型注解。


ERROR_ALREADY_EXISTS = 183  # Windows在命名互斥量已经存在时写入的标准错误码。
SW_HIDE = 0  # 定义Win32隐藏窗口常量，仅用于完整记录ShowWindow常量空间。
SW_SHOW = 5  # 定义将普通窗口显示到桌面的Win32常量。
SW_RESTORE = 9  # 定义从最小化状态恢复窗口的Win32常量。
HWND_TOPMOST = -1  # 定义临时把目标窗口置顶的特殊窗口句柄。
HWND_NOTOPMOST = -2  # 定义取消临时置顶但保持窗口位于前方的特殊窗口句柄。
SWP_NOSIZE = 0x0001  # 激活窗口时保持客户当前窗口尺寸不变。
SWP_NOMOVE = 0x0002  # 激活窗口时保持客户当前窗口位置不变。
SWP_SHOWWINDOW = 0x0040  # 置顶操作同时确保目标窗口处于可见状态。


class SingleInstanceGuard:  # 使用Windows命名互斥量保证同一上位机配置只启动一个主进程。
    def __init__(self, instance_name: str, window_title: str) -> None:  # 保存唯一实例名和需要被唤醒的主窗口标题。
        cleaned_name = instance_name.strip()  # 清除配置中可能误输入的首尾空白。
        cleaned_title = window_title.strip()  # 清除标题首尾空白以便FindWindow执行精确匹配。
        if not cleaned_name:  # 空实例名无法在多个进程之间引用同一命名互斥量。
            raise ValueError("application.instance_name不能为空。")  # 在程序启动阶段报告明确的配置错误。
        if not cleaned_title:  # 空标题无法定位已经运行的主窗口。
            raise ValueError("application.window_title不能为空。")  # 阻止重复启动时只能退出却无法唤醒旧窗口的配置。
        self.instance_name = cleaned_name  # 保存经过校验的命名互斥量名称。
        self.window_title = cleaned_title  # 保存经过校验的主窗口精确标题。
        self._handle: Optional[int] = None  # 保存当前进程持有的Windows互斥量句柄，关闭应用时再释放。

    def acquire(self) -> bool:  # 尝试成为唯一主实例并返回是否获得运行资格。
        if self._handle is not None:  # 同一个守卫对象重复调用时已经持有互斥量。
            return True  # 保持幂等，不创建第二个Windows句柄。
        if os.name != "nt":  # 非Windows环境没有客户现场所用的窗口和命名互斥量接口。
            self._handle = -1  # 使用内部哨兵表示当前测试进程已经取得运行资格。
            return True  # 允许开发测试环境正常启动应用。
        kernel32 = ctypes.windll.kernel32  # 获取Windows内核接口以创建跨进程命名互斥量。
        kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)  # 声明CreateMutexW参数，避免64位句柄调用被错误截断。
        kernel32.CreateMutexW.restype = ctypes.c_void_p  # 声明CreateMutexW返回原生句柄指针。
        kernel32.GetLastError.restype = ctypes.c_ulong  # 声明错误码使用无符号长整型。
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)  # 声明CloseHandle接收一个原生句柄。
        kernel32.CloseHandle.restype = ctypes.c_bool  # 声明CloseHandle返回是否释放成功。
        handle = kernel32.CreateMutexW(None, False, self.instance_name)  # 创建或打开固定名称的进程互斥量。
        if not handle:  # 返回空句柄表示Windows无法创建互斥量。
            raise ctypes.WinError()  # 抛出包含系统错误码的异常供启动日志记录。
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:  # 已存在同名互斥量说明旧上位机进程仍在运行。
            kernel32.CloseHandle(handle)  # 第二个进程不保留仅用于探测的句柄。
            return False  # 告诉入口程序退出新实例并改为唤醒原窗口。
        self._handle = int(handle)  # 保存唯一主实例持有的句柄直到应用退出。
        return True  # 允许当前进程继续创建控制器和主窗口。

    def activate_existing_window(self, timeout_seconds: float = 3.0) -> bool:  # 查找并恢复旧主窗口，返回是否成功定位窗口。
        if os.name != "nt":  # 非Windows平台没有FindWindow和前台窗口概念。
            return False  # 明确返回未执行窗口激活。
        user32 = ctypes.windll.user32  # 获取Windows用户界面接口以查找、恢复和置前窗口。
        user32.FindWindowW.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p)  # 声明按类名和标题查找窗口的参数类型。
        user32.FindWindowW.restype = ctypes.c_void_p  # 声明查找结果为原生窗口句柄。
        user32.IsIconic.argtypes = (ctypes.c_void_p,)  # 声明检测最小化状态的窗口句柄参数。
        user32.IsIconic.restype = ctypes.c_bool  # 声明最小化检测结果为布尔值。
        user32.ShowWindow.argtypes = (ctypes.c_void_p, ctypes.c_int)  # 声明显示或恢复窗口的参数类型。
        user32.ShowWindow.restype = ctypes.c_bool  # 声明ShowWindow返回此前可见状态。
        user32.SetWindowPos.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint)  # 声明不移动不缩放的置顶调用参数。
        user32.SetWindowPos.restype = ctypes.c_bool  # 声明SetWindowPos返回执行结果。
        user32.BringWindowToTop.argtypes = (ctypes.c_void_p,)  # 声明把窗口提升到Z序顶部的句柄参数。
        user32.BringWindowToTop.restype = ctypes.c_bool  # 声明BringWindowToTop返回执行结果。
        user32.SetForegroundWindow.argtypes = (ctypes.c_void_p,)  # 声明请求前台焦点的窗口句柄参数。
        user32.SetForegroundWindow.restype = ctypes.c_bool  # 声明SetForegroundWindow返回操作结果。
        deadline = time.monotonic() + max(0.0, timeout_seconds)  # 计算最多等待多久以覆盖旧进程刚启动但窗口尚未创建的情况。
        while True:  # 在截止时间前循环查找精确标题的主窗口。
            handle = user32.FindWindowW(None, self.window_title)  # 按配置标题定位已经运行的上位机顶层窗口。
            if handle:  # 找到窗口后立即执行恢复和置前操作。
                show_command = SW_RESTORE if user32.IsIconic(handle) else SW_SHOW  # 最小化窗口需要恢复，普通窗口只需确保可见。
                user32.ShowWindow(handle, show_command)  # 显示窗口并从最小化状态恢复原有尺寸。
                flags = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW  # 保留客户窗口位置和大小，仅改变可见性及前后顺序。
                user32.SetWindowPos(handle, HWND_TOPMOST, 0, 0, 0, 0, flags)  # 临时置顶以绕过被其他生产软件遮挡的情况。
                user32.SetWindowPos(handle, HWND_NOTOPMOST, 0, 0, 0, 0, flags)  # 立即取消永久置顶，避免影响操作员使用其他软件。
                user32.BringWindowToTop(handle)  # 将恢复后的窗口提升到普通窗口Z序顶部。
                user32.SetForegroundWindow(handle)  # 请求Windows把键盘输入焦点交回原上位机窗口。
                return True  # 表示旧窗口已经找到并执行唤醒动作。
            if time.monotonic() >= deadline:  # 超过等待时间仍未找到标题匹配的窗口。
                return False  # 让第二个进程正常退出，避免形成真正的多开实例。
            time.sleep(0.1)  # 每100毫秒重试一次，兼顾响应速度和CPU占用。

    def release(self) -> None:  # 在主窗口退出后关闭本进程持有的命名互斥量句柄。
        if self._handle is None:  # 未获得运行资格或已经释放时没有资源需要处理。
            return  # 保持释放操作幂等。
        if os.name == "nt" and self._handle != -1:  # Windows真实句柄必须交给内核接口关闭。
            kernel32 = ctypes.windll.kernel32  # 获取关闭内核对象所需的Windows接口。
            kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)  # 声明CloseHandle接收原生互斥量句柄。
            kernel32.CloseHandle.restype = ctypes.c_bool  # 声明释放结果为布尔值。
            kernel32.CloseHandle(self._handle)  # 释放互斥量，使应用完全关闭后可以再次启动。
        self._handle = None  # 清除内部句柄，避免重复释放已经失效的Windows对象。

    def __enter__(self) -> "SingleInstanceGuard":  # 支持使用with语句确保异常启动时也会释放互斥量。
        if not self.acquire():  # 上下文管理入口要求当前进程确实取得唯一实例资格。
            raise RuntimeError("上位机已经在运行。")  # 阻止误用上下文管理器继续创建第二个实例。
        return self  # 返回守卫本身供调用方读取窗口标题或主动释放。

    def __exit__(self, _exc_type: object, _exc_value: object, _traceback: object) -> None:  # 无论主程序正常退出还是异常都释放互斥量。
        self.release()  # 统一调用幂等释放方法完成资源清理。
