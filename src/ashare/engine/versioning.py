"""Deterministic strategy rule versioning separating decision-affecting rules from UI/news changes."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

# Explicit behavior versions for code-level matching, risk, and scoring logic.
# Bump whenever pure code behavior changes even if JSON config files are unchanged.
MATCHING_RULE_VER: str = "2"
RISK_RULE_VER: str = "2"
SCORING_RULE_VER: str = "1"
CODE_RULE_SEMVER: str = f"m{MATCHING_RULE_VER}-r{RISK_RULE_VER}-s{SCORING_RULE_VER}"

_DECISION_SLOT_KEYS: tuple[str, ...] = (
    "enabled",
    "confirm_cutoff_bj",
    "buy_cutoff_bj",
    "sell_cutoff_bj",
    "exec_start_bj",
    "exec_end_bj",
    "public_exec_buffer_sec",
    "forbid_before_bj",
)


def extract_decision_config_subset(
    settings_cfg: Mapping[str, Any] | None,
    account_cfg: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Extract ONLY fields that affect stock screening, ordering, execution, fees, or risk control."""
    sc = settings_cfg or {}
    ac = account_cfg or {}
    site_cfg = sc.get("site") or {}
    slots_in = sc.get("slots") or {}
    slots_subset: dict[str, Any] = {}
    for slot_name in ("midday", "close_decision", "afterhours"):
        slot_obj = slots_in.get(slot_name)
        if isinstance(slot_obj, Mapping):
            slots_subset[slot_name] = {
                k: slot_obj[k] for k in _DECISION_SLOT_KEYS if k in slot_obj
            }

    return {
        "filters": sc.get("filters") or {},
        "strategy": sc.get("strategy") or {},
        "slots": slots_subset,
        "public_track": {
            "max_positions": site_cfg.get("public_track_max_positions", 2),
            "slot_weight": site_cfg.get("public_track_slot_weight", 0.50),
        },
        "account": {
            "max_positions": ac.get("max_positions", 2),
            "lot_size": ac.get("lot_size", 100),
            "fees": ac.get("fees") or {},
            "rules": ac.get("rules") or {},
            "risk": ac.get("risk") or {},
        },
    }


def compute_strategy_rule_version(
    settings_cfg: Mapping[str, Any] | None,
    account_cfg: Mapping[str, Any] | None,
    *,
    code_rule_semver: str | None = None,
) -> dict[str, str]:
    """Return combined behavior + decision-config version string (UI/news edits leave it invariant)."""
    semver = str(code_rule_semver or CODE_RULE_SEMVER).strip()
    subset = extract_decision_config_subset(settings_cfg, account_cfg)
    canonical = json.dumps(subset, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    cfg_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    return {
        "strategy_rule_version": f"{semver}:{cfg_hash}",
        "code_rule_semver": semver,
        "config_rule_hash": cfg_hash,
    }
