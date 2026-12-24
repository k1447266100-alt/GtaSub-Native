# -*- coding: utf-8 -*-
"""低开销内存采样器（只在 GameSub\\mem-trace.on 存在时启用）。

每隔几秒记一次进程私有内存，每分钟做一次对象普查（按类型统计个数和 sys.getsizeof
总量），用来定位「跑热之后多出来的那几百 MB」到底是什么对象。

输出：GameSub\\mem-trace.log（追加写，单行一条整数/类型表）。
关掉：删掉 GameSub\\mem-trace.on，下次启动就不再采样。
"""
import ctypes
import ctypes.wintypes as wt
import gc
import os
import sys
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARK = ROOT / 'mem-trace.on'
LOG = ROOT / 'mem-trace.log'

_INTERVAL_FAST = 5.0    # 私有内存采样间隔
_INTERVAL_CENSUS = 60.0  # 对象普查间隔


class _PMC(ctypes.Structure):
    _fields_ = [('cb', wt.DWORD), ('PageFaultCount', wt.DWORD),
                ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
                ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t),
                ('PrivateUsage', ctypes.c_size_t)]


def _mem():
    try:
        k32 = ctypes.WinDLL('kernel32')
        fn = k32.K32GetProcessMemoryInfo
        fn.argtypes = [wt.HANDLE, ctypes.POINTER(_PMC), wt.DWORD]
        fn.restype = wt.BOOL
        h = wt.HANDLE(k32.GetCurrentProcess())
        c = _PMC()
        c.cb = ctypes.sizeof(_PMC)
        if fn(h, ctypes.byref(c), c.cb):
            return c.WorkingSetSize / 1048576.0, c.PrivateUsage / 1048576.0
    except Exception:
        pass
    return -1.0, -1.0


def _census(top=12):
    counts = Counter()
    sizes = Counter()
    total = 0
    for obj in gc.get_objects():
        name = type(obj).__name__
        counts[name] += 1
        total += 1
        try:
            sizes[name] += sys.getsizeof(obj)
        except Exception:
            pass
    return counts.most_common(top), sizes.most_common(top), total


def _loop():
    pid = os.getpid()
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write('\n===== pid %d 开始采样 %s =====\n' % (pid, time.strftime('%H:%M:%S')))
        f.flush()
        t0 = time.time()
        next_census = 0.0
        while True:
            try:
                if not MARK.exists():
                    f.write('%.0fs 标记文件已删除，采样结束\n' % (time.time() - t0))
                    f.flush()
                    return
                ws, pv = _mem()
                elapsed = time.time() - t0
                f.write('t=%5.0fs  WS=%6.0f MB  私有=%6.0f MB' % (elapsed, ws, pv))
                if elapsed >= next_census:
                    next_census = elapsed + _INTERVAL_CENSUS
                    gc.collect()
                    counts, sizes, total = _census()
                    f.write('  对象总数=%d\n' % total)
                    f.write('    个数 top: %s\n' % ', '.join(
                        '%s=%d' % kv for kv in counts))
                    f.write('    体积 top: %s\n' % ', '.join(
                        '%s=%.1fMB' % (k, v / 1048576.0) for k, v in sizes))
                else:
                    f.write('\n')
                f.flush()
            except Exception as exc:  # 采样绝不能影响识别
                try:
                    f.write('采样异常: %r\n' % (exc,))
                    f.flush()
                except Exception:
                    return
            time.sleep(_INTERVAL_FAST)


_started = False
_start_lock = threading.Lock()


def start():
    """存在标记文件时开一个守护线程采样；返回是否真的开了。

    同一个进程里 _run 会被多路识别各调一次，这里必须幂等：
    否则一个进程里会叠好几条采样线，日志每拍重复好几行。
    """
    global _started
    with _start_lock:
        if _started:
            return False
        try:
            if not MARK.exists():
                return False
            _started = True
            threading.Thread(target=_loop, name='memwatch', daemon=True).start()
            return True
        except Exception:
            return False
# ── 空闲交还工作集 ────────────────────────────────────────────────
