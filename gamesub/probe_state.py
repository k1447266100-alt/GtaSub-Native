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
    ancestors = (root, *root.parents)
    # 1) 已生成 state：在 GtaSub 所在层及各级父目录下找，兼顾 VODKA mods 与 VISE plugins。
    for anc in ancestors:
        files = []
        for d in _probe_dirs(anc):
            c = d / 'AudioProbe.state'
            if c.is_file():
                files.append(c)
        if files:
            return _newest_state(files)
    # 2) 游戏还没启动、state 尚未生成：按 GtaSub.asi / AudioProbe.asi 的实际位置判断 sidecar 目录。
    for anc in ancestors:
        for d in _probe_dirs(anc):
            for name in ('GtaSub.asi', 'AudioProbe.asi'):
                if (d / name).is_file():
                    return d / 'AudioProbe.state'
    # 3) 只有目录存在：沿用原来的 mods 兜底，并补上 VISE 的 plugins 目录。
    for anc in ancestors:
        for d in _probe_dirs(anc):
            if (d / 'AudioProbe.state').exists():
                return d / 'AudioProbe.state'
            if d.is_dir() and (d.name.lower() == 'mods' or d == anc / 'plugins'):
                return d / 'AudioProbe.state'
    # 4) 最后兜底：同级加载器目录。
    parent = root.parents[1] if len(root.parents) > 1 else root
    if (parent / 'plugins').is_dir():
        return parent / 'plugins' / 'AudioProbe.state'
    return parent / 'VODKA' / 'mods' / 'AudioProbe.state'