"""Find AudioProbe.state/.speech without relying on a machine-specific path."""
import os
from pathlib import Path


def resolve_probe_state(root, explicit=None):
    env = explicit or os.environ.get('GAMESUB_PROBE_STATE', '')
    if env:
        return Path(env)
    root = Path(root).resolve()
    ancestors = (root, *root.parents)
    seen = set()
    # 1) an existing state file anywhere beside/above GtaSub (GtaSub + VODKA siblings)
    for anc in ancestors:
        for c in (anc / 'AudioProbe.state', anc / 'VODKA' / 'mods' / 'AudioProbe.state', anc / 'mods' / 'AudioProbe.state'):
            if c in seen:
                continue
            seen.add(c)
            if c.is_file():
                return c
    # 2) game not started yet: use an existing VODKA mods folder
    for anc in ancestors:
        for d in (anc, anc / 'VODKA' / 'mods', anc / 'mods'):
            if (d / 'AudioProbe.state').exists() or (d.name.lower() == 'mods' and d.is_dir()):
                return d / 'AudioProbe.state'
    # 3) last resort: sibling VODKA folder next to the GtaSub folder
    parent = root.parents[1] if len(root.parents) > 1 else root
    return parent / 'VODKA' / 'mods' / 'AudioProbe.state'