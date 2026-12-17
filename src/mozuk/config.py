# SPDX-License-Identifier: AGPL-3.0-or-later
import os
import tomllib
from pathlib import Path


def load_config():
    home = Path.home()
    cfg = {
        "data_dir": home / ".mozuk" / "data",
        "projects_root": home / ".claude" / "projects",
        "claude_home": home / ".claude",
        "images": "keep",
        "zstd_level": 3,
        "backup_repo": "C:/mozuk-backup",
        "backup_backend": "local",
        "backup_s3_url": "",
        "handoff": {"enabled": True},
    }
    path = Path(os.environ.get("MOZUK_CONFIG") or home / ".mozuk" / "config.toml")
    if path.is_file():
        with open(path, "rb") as f:
            cfg.update(tomllib.load(f))
    for key, var in (("data_dir", "MOZUK_DATA"), ("projects_root", "MOZUK_PROJECTS"), ("claude_home", "MOZUK_CLAUDE_HOME"),
                     ("backup_repo", "MOZUK_BACKUP_REPO")):
        if os.environ.get(var):
            cfg[key] = os.environ[var]
        cfg[key] = Path(cfg[key]).expanduser()
    return cfg


FORGE_WEIGHTS = {
    "start": 0.5, "commit_or_tests": 0.2, "correction": -0.2, "correction_cap": -0.4, "rollback": -0.3,
    "abandoned": -0.2, "error_loop": -0.1, "clean_finish": 0.0,  # clean_finish: recorded, no signal
    "delegation_start": 0.5, "report_as_is": 0.3, "report_redone": -0.3, "report_corrected": -0.2,
    "tokens_cheaper": 0.05, "tokens_costlier": -0.05, "duration_cheaper": 0.05, "duration_costlier": -0.05,
}


# per correction by frustration score 1-3, 4-6, 7-8, 9-10; used only with forge.intensity_weighting
INTENSITY_WEIGHTS = {"intensity_mild": -0.1, "intensity_annoyed": -0.2, "intensity_angry": -0.3,
                     "intensity_furious": -0.4, "intensity_cap": -0.6}


def forge_weights(cfg=None):
    """Defaults overridden by [forge.weights] in config.toml. [forge] intensity_weighting = true adds
    INTENSITY_WEIGHTS, which replace the flat correction weight and cap."""
    cfg = cfg if cfg is not None else load_config()
    forge = cfg.get("forge", {})
    extra = INTENSITY_WEIGHTS if forge.get("intensity_weighting", False) else {}
    return {**FORGE_WEIGHTS, **extra, **forge.get("weights", {})}
