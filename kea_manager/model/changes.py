"""Configuration snapshots and readable, deterministic JSON diffs."""

import copy
import difflib
import json
import os

from ..util import jsonc


def snapshot(project):
    if project is None:
        return {}
    result = {}
    for family in (4, 6):
        cfg = project.service(family)
        if cfg is not None and (family == 4 or cfg.configured):
            result[family] = copy.deepcopy(cfg.root)
    return result


def _lines(root):
    return [] if root is None else (json.dumps(root, ensure_ascii=False, indent=2,
                                             sort_keys=True) + "\n").splitlines(keepends=True)


def config_diff(before, after, label):
    return "".join(difflib.unified_diff(_lines(before), _lines(after),
                                        fromfile=label + " (before)", tofile=label + " (after)"))


def project_diff(before, project):
    # Disabled services are not written/deleted by the application.
    return "\n".join(config_diff(before.get(family), root, f"DHCPv{family}")
                     for family, root in snapshot(project).items()).strip()


def file_diff(project, directory):
    chunks = []
    for cfg, path in project.save_targets(directory):
        before = jsonc.load(path) if os.path.exists(path) else None
        chunks.append(config_diff(before, cfg.root, path))
    return "\n".join(chunks).strip()
