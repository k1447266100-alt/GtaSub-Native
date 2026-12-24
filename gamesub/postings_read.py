# -*- coding: utf-8 -*-
"""按需读取 posting 数组：大索引不再整块 mmap 进进程。

np.load(..., mmap_mode='r') 会把自己碰过的文件页长期挂在进程工作集里：
警察库的 postings.packed(727MB) 与 track-postings.packed(1.2GB) 实测把
worker 工作集从 ~340MB 抬到 ~1130MB。这里改成按偏移读文件（Windows 没有
os.pread，用 kernel32.ReadFile + OVERLAPPED 显式偏移），读过的页只留在
系统文件缓存里，进程工作集只保留 counts/offsets 这些小表。
切片返回值与 mmap 切片逐字节一致（同 dtype，小端 uint32）。
"""
import ctypes
import os
import sys
import threading
from ctypes import wintypes

import numpy as np

_READ_CHUNK = 1 << 30  # ReadFile 单次上限，避免 DWORD 溢出


if sys.platform == 'win32':
    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                              ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    _k32.ReadFile.restype = wintypes.BOOL

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [('Internal', ctypes.c_void_p), ('InternalHigh', ctypes.c_void_p),
                    ('Offset', wintypes.DWORD), ('OffsetHigh', wintypes.DWORD),
                    ('hEvent', wintypes.HANDLE)]
else:
    _k32 = None


def read_npy_header(path):
    """返回 (data_offset, shape, dtype)，不读数据区。"""
    with open(path, 'rb') as f:
        version = np.lib.format.read_magic(f)
        if version == (1, 0):
            shape, fortran, dtype = np.lib.format.read_array_header_1_0(f)
        elif version == (2, 0):
            shape, fortran, dtype = np.lib.format.read_array_header_2_0(f)
        else:
            raise ValueError('unsupported npy version %r' % (version,))
        if fortran:
            raise ValueError('fortran order npy unsupported: %s' % path)
        return f.tell(), tuple(shape), np.dtype(dtype)


class SliceReader:
    """只支持一维切片读取的只读数组替身（接口对齐 np.ndarray 的常用子集）。"""

    def __init__(self, path):
        self.path = path
        self.data_offset, self.shape, self.dtype = read_npy_header(path)
        if len(self.shape) != 1:
            raise ValueError('expected 1-D npy: %s' % path)
        self.size = int(self.shape[0])
        self.itemsize = self.dtype.itemsize
        self._lock = threading.Lock()
        self._fd = None
        self._handle = None
        if sys.platform == 'win32':
            import msvcrt
            self._fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
            self._handle = msvcrt.get_osfhandle(self._fd)
            # 保留 fd 防止 python 层关闭；句柄由 os.close 统一释放
            self._msvcrt = msvcrt
        else:
            self._fd = os.open(path, os.O_RDONLY)
        self._closed = False

    # -- 基础属性 ---------------------------------------------------------
    @property
    def ndim(self):
        return 1

    def __len__(self):
        return self.size

    # -- 读取 -------------------------------------------------------------
    def _read_into(self, address, nbytes, file_offset):
        if sys.platform == 'win32':
            done = 0
            while done < nbytes:
                step = min(nbytes - done, _READ_CHUNK)
                off = file_offset + done
                ov = _OVERLAPPED()
                ov.Offset = off & 0xFFFFFFFF
                ov.OffsetHigh = (off >> 32) & 0xFFFFFFFF
                got = wintypes.DWORD(0)
                ok = _k32.ReadFile(self._handle, ctypes.c_void_p(address + done),
                                   step, ctypes.byref(got), ctypes.byref(ov))
                if not ok:
                    raise ctypes.WinError(ctypes.get_last_error())
                if got.value == 0:
                    raise OSError('short read at %d in %s' % (off, self.path))
                done += int(got.value)
        else:
            done = 0
            while done < nbytes:
                chunk = os.pread(self._fd, nbytes - done, file_offset + done)
                if not chunk:
                    raise OSError('short read at %d in %s' % (file_offset + done, self.path))
                ctypes.memmove(address + done, chunk, len(chunk))
                done += len(chunk)

    def read(self, begin, end):
        n = end - begin
        if n <= 0:
            return np.empty(0, dtype=self.dtype)
        out = np.empty(n, dtype=self.dtype)
        with self._lock:
            if self._closed or self._fd is None:
                raise ValueError('I/O operation on closed SliceReader')
            self._read_into(out.ctypes.data, n * self.itemsize,
                            self.data_offset + begin * self.itemsize)
        return out

    # -- 兼容 mmap 切片常用子集 -------------------------------------------
    def __getitem__(self, key):
        if isinstance(key, slice):
            if key.step not in (None, 1):
                raise ValueError('SliceReader only supports unit-step slices')
            begin, end, _ = key.indices(self.size)
            if end <= begin:
                return np.empty(0, dtype=self.dtype)
            return self.read(begin, end)
        if isinstance(key, (int, np.integer)):
            k = int(key)
            if k < 0:
                k += self.size
            if not 0 <= k < self.size:
                raise IndexError('index %d out of range' % k)
            return self.read(k, k + 1)[0]
        raise TypeError('SliceReader supports int or slice indexing only')

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            fd, self._fd, self._handle = self._fd, None, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass