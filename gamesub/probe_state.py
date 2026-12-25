"""Find AudioProbe.state/.speech without relying on a machine-specific path."""
import os
from pathlib import Path


def _probe_dirs(anc):
    """音频探针 sidecar 可能落盘的目录：直放、VODKA mods、VISE plugins 及子目录。"""
    return (
        anc,
        anc / 'plugins',
        anc / 'plugins' / 'GtaSub',
        anc / 'VODKA' / 'mods',
        anc / 'VODKA' / 'mods' / 'GtaSub',
        anc / 'mods',
        anc / 'mods' / 'GtaSub',
    )


def _ancestors(root, max_up=3):
    """只看安装层附近，避免把同盘/同父目录下另一个 VODKA 的旧 state 当成自己的。"""
    out = [root]
    for p in root.parents[:max_up]:
        out.append(p)
    return out


def _newest_state(files):
    best = None
    best_mtime = None
    for p in files:
        try:
            mt = p.stat().st_mtime
        except OSError:
            mt = -1.0
        if best is None or mt > best_mtime:
            best, best_mtime = p, mt
    return best


def resolve_probe_state(root, explicit=None):
    env = explicit or os.environ.get('GAMESUB_PROBE_STATE', '')
    if env:
        return Path(env)
    root = Path(root).resolve()
    ancestors = _ancestors(root)
    # GtaSub 文件夹里也自带一份 GtaSub.asi（发布包原样），它不是加载入口；
    # 真正的入口在上一级 mods 或运行器的 plugins，因此从再上一级开始找。
    loader_levels = ancestors[2:] if len(ancestors) > 2 else ancestors
    # 1) 先按实际加载入口定位状态目录：ASI 在哪，AudioProbe.state 就写在哪。
    #    不能先扫所有祖先的已有 state，否则旁边 VODKA/Larp 遗留的 state 会被误认。
    for anc in loader_levels:
        for d in _probe_dirs(anc):
            for name in ('GtaSub.asi', 'AudioProbe.asi'):
                if (d / name).is_file():
                    return d / 'AudioProbe.state'
    # 2) 没有入口文件时，再取离 GtaSub 最近的已生成 state。
    for anc in loader_levels:
        files = []
        for d in _probe_dirs(anc):
            c = d / 'AudioProbe.state'
            if c.is_file():
                files.append(c)
        if files:
            return _newest_state(files)
    # 3) state 还没生成：按存在的 mods / plugins 目录推断。
    for anc in loader_levels:
        for d in _probe_dirs(anc):
            if d.is_dir() and (d.name.lower() == 'mods' or d == anc / 'plugins'):
                return d / 'AudioProbe.state'
    # 4) 最后兜底：运行器目录（GtaSub 的上一级）下的 plugins 或 mods。
    parent = root.parents[1] if len(root.parents) > 1 else root
    if (parent / 'plugins').is_dir():
        return parent / 'plugins' / 'AudioProbe.state'
    if (parent / 'mods').is_dir():
        return parent / 'mods' / 'AudioProbe.state'
    return parent / 'VODKA' / 'mods' / 'AudioProbe.state'