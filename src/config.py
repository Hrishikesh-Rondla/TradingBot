"""Configuration loader and validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT_DIR / "config.yaml"
DATA_DIR = ROOT_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"


def load_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = path or DEFAULT_CONFIG_PATH
    with cfg_path.open("r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    if not isinstance(cfg, dict):
        raise ValueError(f"Invalid config format in {cfg_path}")
    for section in ("project", "capital", "fx", "costs", "tax", "data", "strategies"):
        if section not in cfg:
            raise KeyError(f"Missing required config section: {section}")
    if cfg["capital"]["max_premium_per_trade_inr"] > cfg["capital"]["total_inr"]:
        raise ValueError("max_premium_per_trade_inr cannot exceed total_inr")
    if cfg["capital"]["lot_size_btc"] != 0.01:
        raise ValueError("Scope requires whole 0.01 BTC lots")
    if not (0.0 < cfg["strategies"]["holdout_oos_fraction"] < 1.0):
        raise ValueError("holdout_oos_fraction must be between 0 and 1")
    return cfg
