#!/usr/bin/env python3
"""
Local 3-axis UX telemetry scorer, usability gate, regression differ, and
HTML visual storyboard generator for Skim and Careful Playwright traces.

Pure Python standard library (zero external API keys, zero pip installs).
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import math
import os
import random
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any


# Built-in fallback 3-axis priors if a persona is not explicitly defined in --config.
DEFAULT_ROLE_PRIORS: dict[str, dict[str, Any]] = {
    "general_user": {
        "axes": {
            "speed_urgency": [0.55, 0.15],
            "verification_need": [0.45, 0.15],
            "incumbent_rigidity": [0.40, 0.15],
        },
        "stress": 0.0,
    },
    "first_time_user": {
        "axes": {
            "speed_urgency": [0.50, 0.15],
            "verification_need": [0.65, 0.12],
            "incumbent_rigidity": [0.25, 0.12],
        },
        "stress": 0.15,
    },
    "power_user": {
        "axes": {
            "speed_urgency": [0.85, 0.10],
            "verification_need": [0.45, 0.15],
            "incumbent_rigidity": [0.78, 0.10],
        },
        "stress": 0.25,
    },
    "compliance_reviewer": {
        "axes": {
            "speed_urgency": [0.25, 0.10],
            "verification_need": [0.92, 0.06],
            "incumbent_rigidity": [0.55, 0.15],
        },
        "stress": 0.10,
    },
    "executive": {
        "axes": {
            "speed_urgency": [0.78, 0.10],
            "verification_need": [0.60, 0.12],
            "incumbent_rigidity": [0.50, 0.15],
        },
        "stress": 0.25,
    },
    "trader": {
        "axes": {
            "speed_urgency": [0.90, 0.08],
            "verification_need": [0.35, 0.12],
            "incumbent_rigidity": [0.80, 0.10],
        },
        "stress": 0.35,
    },
    "risk_manager": {
        "axes": {
            "speed_urgency": [0.25, 0.10],
            "verification_need": [0.92, 0.06],
            "incumbent_rigidity": [0.60, 0.12],
        },
        "stress": 0.15,
    },
    "pm": {
        "axes": {
            "speed_urgency": [0.72, 0.12],
            "verification_need": [0.65, 0.12],
            "incumbent_rigidity": [0.55, 0.15],
        },
        "stress": 0.20,
    },
}

VERIFY_FRICTION_TAGS = {"unit_ambiguity", "missing_cue", "jargon", "unexpected_default"}
ERGO_FRICTION_TAGS = {"hidden_control", "clutter"}
SPEED_FRICTION_TAGS = {"slow_response"}
BROKEN_FRICTION_TAGS = {"broken_state"}
BLOCKER_TRAP_TYPES = {
    "both_failed",
    "outcome_divergence",
    "careful_regression",
    "silent_wrong_state",
    "skim_failed",
    "careful_failed",
    "runtime_errors",
}


def clamp(val: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, val))


def sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def resolve_role_prior(role: str, config_roles: dict[str, Any]) -> dict[str, Any]:
    spec = config_roles.get(role) or DEFAULT_ROLE_PRIORS.get(role.lower()) or DEFAULT_ROLE_PRIORS["general_user"]

    if "axes" in spec:
        axes = spec["axes"]
    elif "ocean" in spec:
        oc = spec["ocean"]
        o_mean = float(oc.get("O", 0.5))
        c_mean = float(oc.get("C", 0.5))
        a_mean = float(oc.get("A", 0.5))
        n_mean = float(oc.get("N", 0.5))
        std = float(oc.get("std", 0.12))
        axes = {
            "speed_urgency": [clamp(0.65 * (1.0 - c_mean) + 0.35 * (1.0 - a_mean)), std],
            "verification_need": [clamp(0.55 * c_mean + 0.45 * n_mean), std],
            "incumbent_rigidity": [clamp(0.75 * (1.0 - o_mean) + 0.25 * c_mean), std],
        }
    else:
        axes = DEFAULT_ROLE_PRIORS["general_user"]["axes"]

    return {
        "axes": axes,
        "stress": float(spec.get("stress", 0.0)),
        "summary": str(spec.get("summary") or spec.get("description") or ""),
        "primary_question": str(spec.get("primary_question") or ""),
        "jargon_tolerance": str(spec.get("jargon_tolerance") or ""),
    }


def _smell_summary(smells: dict[str, Any]) -> dict[str, int]:
    return {
        "horizontal_overflow_px": int(smells.get("horizontal_overflow_px", 0) or 0),
        "broken_images": int(smells.get("broken_images", 0) or 0),
        "clipped_controls": int(smells.get("clipped_controls", 0) or 0),
        "placeholder_count": int(smells.get("placeholder_count", 0) or 0),
    }


def _smell_issue_count(smells: dict[str, int]) -> int:
    return (
        (1 if smells["horizontal_overflow_px"] > 4 else 0)
        + smells["broken_images"]
        + smells["clipped_controls"]
        + smells["placeholder_count"]
    )


def extract_trace_metrics(trace: dict[str, Any]) -> dict[str, Any]:
    meta = trace.get("meta", {})
    steps = trace.get("steps", [])
    pass_mode = meta.get("pass_mode", "careful")
    first_impression = meta.get("first_impression")
    clean_screenshot = str(meta.get("clean_screenshot") or "")

    clicks = 0
    keystrokes = 0
    keyboard_actions = 0
    hotkey_actions = 0
    hovers = 0
    scrolls = 0
    backtracks = 0
    dead_clicks = 0
    blocking_modals = 0
    blocking_words_total = 0
    low_conf_steps = 0
    ambiguity_steps = 0
    ergo_friction_steps = 0
    slow_steps = 0
    broken_steps = 0
    runtime_error_count = 0
    low_conf_ambig_commit = False
    friction_tag_counts: dict[str, int] = defaultdict(int)
    est_human_sec = 0.0
    app_latency_sec = 0.0

    max_overflow_px = 0
    max_broken_images = 0
    max_clipped_controls = 0
    max_placeholders = 0
    first_smell_step: dict[str, Any] | None = None

    flagged_steps: list[dict[str, Any]] = []
    runtime_error_steps: list[dict[str, Any]] = []
    timeline: list[dict[str, Any]] = []

    last_step_num = 0
    last_screenshot = ""

    for s in steps:
        step_num = int(s.get("step", 0))
        shot = str(s.get("screenshot", "") or "")
        clean_shot = str(s.get("clean_screenshot", "") or "")
        if clean_shot and not clean_screenshot:
            clean_screenshot = clean_shot
        last_step_num = step_num
        if shot:
            last_screenshot = shot

        action = s.get("action", {})
        atype = action.get("type", "")
        tel = s.get("telemetry", {})
        agent = s.get("agent", {})

        lat_s = min(5.0, float(tel.get("app_latency_ms", 0)) / 1000.0)
        add_lat_s = lat_s if atype not in ("wait", "hover", "scroll") else 0.0
        app_latency_sec += add_lat_s

        # Track objective demo smells on every step (including step 0).
        smells = _smell_summary(tel.get("demo_smells") or {})
        max_overflow_px = max(max_overflow_px, smells["horizontal_overflow_px"])
        max_broken_images = max(max_broken_images, smells["broken_images"])
        max_clipped_controls = max(max_clipped_controls, smells["clipped_controls"])
        max_placeholders = max(max_placeholders, smells["placeholder_count"])
        step_smell_cnt = _smell_issue_count(smells)
        if step_smell_cnt > 0 and first_smell_step is None:
            first_smell_step = {
                "step": step_num,
                "screenshot": shot,
                "demo_smells": smells,
            }

        # Count runtime errors on EVERY step (including step 0 init).
        c_errs = list(tel.get("console_errors") or [])
        p_errs = list(tel.get("page_errors") or [])
        f_reqs = list(tel.get("failed_requests") or [])
        step_runtime_errs = len(c_errs) + len(p_errs) + len(f_reqs)
        runtime_error_count += step_runtime_errs
        if step_runtime_errs > 0:
            runtime_error_steps.append(
                {
                    "step": step_num,
                    "action": atype,
                    "screenshot": shot,
                    "console_errors": c_errs,
                    "page_errors": p_errs,
                    "failed_requests": f_reqs,
                }
            )

        conf = agent.get("confidence")
        amb = (agent.get("ambiguous") or "").strip()
        ftags = [str(t).strip() for t in (agent.get("friction_tags") or []) if str(t).strip()]

        timeline.append(
            {
                "step": step_num,
                "action": atype,
                "action_detail": action,
                "screenshot": shot,
                "clean_screenshot": clean_shot,
                "confidence": conf,
                "ambiguous": amb,
                "friction_tags": ftags,
                "dead_click": bool(tel.get("dead_click")),
                "backtrack": bool(tel.get("backtrack")),
                "runtime_errors": step_runtime_errs,
                "demo_smells": smells,
                "app_latency_ms": int(tel.get("app_latency_ms", 0) or 0),
                "monologue": str(agent.get("monologue") or ""),
                "goal_state": str(agent.get("goal_state") or ""),
            }
        )

        if atype == "init":
            est_human_sec += add_lat_s + 0.8
            if tel.get("modal_opened") or tel.get("modal_visible"):
                blocking_modals += 1
                words = int(tel.get("visible_blocking_words", 0))
                blocking_words_total += words
                read_sec = (words / 250.0) * 60.0
                if pass_mode == "skim":
                    read_sec = min(3.0, read_sec)
                est_human_sec += 1.2 + read_sec
            for tag in ftags:
                friction_tag_counts[tag] += 1
            continue

        if atype == "click":
            clicks += 1
            est_human_sec += 1.1
        elif atype == "type":
            chars = int(tel.get("char_count", action.get("text_len", 0)))
            clicks += 1
            keystrokes += chars
            keyboard_actions += 1
            est_human_sec += 1.1 + 0.20 * chars
        elif atype == "select":
            clicks += 1
            est_human_sec += 1.9
        elif atype == "key":
            keystrokes += 1
            keyboard_actions += 1
            hotkey_actions += 1
            est_human_sec += 0.25
        elif atype == "hover":
            hovers += 1
            est_human_sec += 0.9
        elif atype == "scroll":
            scrolls += 1
            est_human_sec += 0.6
        elif atype in ("back", "goto"):
            est_human_sec += 1.2
        elif atype == "wait":
            est_human_sec += min(5.0, float(action.get("ms", 0)) / 1000.0)

        if tel.get("dead_click"):
            dead_clicks += 1
            est_human_sec += 0.8
        if tel.get("backtrack"):
            backtracks += 1
        if tel.get("modal_opened"):
            blocking_modals += 1
            words = int(tel.get("visible_blocking_words", 0))
            blocking_words_total += words
            read_sec = (words / 250.0) * 60.0
            if pass_mode == "skim":
                read_sec = min(3.0, read_sec)
            est_human_sec += 1.2 + read_sec

        est_human_sec += add_lat_s

        is_low_conf = conf is not None and float(conf) < 0.60
        is_ambig = bool(amb) or any(t in VERIFY_FRICTION_TAGS for t in ftags)
        is_ergo = any(t in ERGO_FRICTION_TAGS for t in ftags)
        is_slow = any(t in SPEED_FRICTION_TAGS for t in ftags)
        is_broken = any(t in BROKEN_FRICTION_TAGS for t in ftags)

        if is_low_conf:
            low_conf_steps += 1
        if is_ambig:
            ambiguity_steps += 1
        if is_ergo:
            ergo_friction_steps += 1
        if is_slow:
            slow_steps += 1
        if is_broken:
            broken_steps += 1

        if (
            conf is not None
            and float(conf) < 0.50
            and is_ambig
            and atype in ("click", "type", "select", "key")
        ):
            low_conf_ambig_commit = True

        for tag in ftags:
            friction_tag_counts[tag] += 1

        if (
            is_low_conf
            or is_ambig
            or is_ergo
            or is_slow
            or is_broken
            or step_runtime_errs > 0
            or step_smell_cnt > 0
            or tel.get("dead_click")
            or tel.get("backtrack")
            or atype == "hover"
        ):
            flagged_steps.append(
                {
                    "step": step_num,
                    "action": atype,
                    "screenshot": shot,
                    "confidence": conf,
                    "ambiguous": amb,
                    "friction_tags": ftags,
                    "dead_click": bool(tel.get("dead_click")),
                    "backtrack": bool(tel.get("backtrack")),
                    "runtime_errors": step_runtime_errs,
                    "demo_smells": smells,
                    "monologue": agent.get("monologue", ""),
                }
            )

    demo_smells_agg = {
        "max_overflow_px": max_overflow_px,
        "max_broken_images": max_broken_images,
        "max_clipped_controls": max_clipped_controls,
        "max_placeholders": max_placeholders,
        "total_issues": (
            (1 if max_overflow_px > 4 else 0)
            + max_broken_images
            + max_clipped_controls
            + max_placeholders
        ),
        "first_step": first_smell_step,
    }

    return {
        "pass_mode": pass_mode,
        "outcome": meta.get("outcome", "unknown"),
        "outcome_notes": meta.get("outcome_notes", ""),
        "viewport": meta.get("viewport") or {},
        "task": meta.get("task", ""),
        "started_at_ms": int(meta.get("started_at_ms") or 0),
        "clean_screenshot": clean_screenshot,
        "first_impression": first_impression,
        "total_steps": max(0, len(steps) - 1),
        "last_step": last_step_num,
        "last_screenshot": last_screenshot,
        "clicks": clicks,
        "keystrokes": keystrokes,
        "keyboard_actions": keyboard_actions,
        "hotkey_actions": hotkey_actions,
        "hovers": hovers,
        "scrolls": scrolls,
        "backtracks": backtracks,
        "dead_clicks": dead_clicks,
        "blocking_modals": blocking_modals,
        "blocking_words": blocking_words_total,
        "low_conf_steps": low_conf_steps,
        "ambiguity_steps": ambiguity_steps,
        "ergo_friction_steps": ergo_friction_steps,
        "slow_steps": slow_steps,
        "broken_steps": broken_steps,
        "runtime_error_count": runtime_error_count,
        "demo_smells": demo_smells_agg,
        "low_conf_ambig_commit": low_conf_ambig_commit,
        "est_human_sec": round(est_human_sec, 2),
        "app_latency_sec": round(app_latency_sec, 2),
        "friction_tag_counts": dict(friction_tag_counts),
        "flagged_steps": flagged_steps,
        "runtime_error_steps": runtime_error_steps,
        "timeline": timeline,
    }


def compute_component_loads(m: dict[str, Any]) -> dict[str, float]:
    time_load = m["est_human_sec"] / 20.0
    click_load = m["clicks"] / 6.0
    modal_load = m["blocking_modals"] * 0.8 + (m["blocking_words"] / 80.0)
    speed_base = 0.45 * time_load + 0.35 * click_load + 0.20 * modal_load + 0.35 * m["slow_steps"]

    imp = m.get("first_impression") or {}
    imp_clarity = imp.get("clarity")
    cold_start_penalty = 0.8 if (imp_clarity is not None and float(imp_clarity) < 0.60) else 0.0
    verify_base = m["ambiguity_steps"] * 1.15 + m["low_conf_steps"] * 0.95 + m["hovers"] * 0.45 + cold_start_penalty

    smells = m.get("demo_smells") or {}
    smell_load = min(2.0, float(smells.get("total_issues", 0)) * 0.45)

    no_hotkey_penalty = 0.6 if (m["clicks"] >= 3 and m["hotkey_actions"] == 0) else 0.0
    ergo_base = (
        m["dead_clicks"] * 1.3
        + m["backtracks"] * 1.1
        + m["ergo_friction_steps"] * 0.85
        + smell_load
        + no_hotkey_penalty
    )

    outcome_fail = 3.0 if m["outcome"] in ("wrong_state", "stuck", "error") else 0.0
    failure_load = outcome_fail + m["broken_steps"] * 1.2 + min(3.0, m["runtime_error_count"] * 0.75)

    return {
        "speed_base": speed_base,
        "verify_base": verify_base,
        "ergo_base": ergo_base,
        "failure_load": failure_load,
    }


def _best_step_evidence(m: dict[str, Any]) -> tuple[int, str]:
    if m["flagged_steps"]:
        last_flag = m["flagged_steps"][-1]
        return int(last_flag.get("step", m["last_step"])), str(last_flag.get("screenshot") or m["last_screenshot"])
    return int(m["last_step"]), str(m["last_screenshot"])


def detect_divergence_traps(
    task_id: str,
    role: str,
    careful: dict[str, Any] | None,
    skim: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    traps: list[dict[str, Any]] = []

    # 1. Outcome-level traps.
    if careful and skim:
        c_ok = careful["outcome"] == "completed"
        s_ok = skim["outcome"] == "completed"
        if not c_ok and not s_ok:
            s_step, s_shot = _best_step_evidence(skim)
            c_step, c_shot = _best_step_evidence(careful)
            traps.append(
                {
                    "severity": "critical",
                    "type": "both_failed",
                    "task_id": task_id,
                    "role": role,
                    "summary": (
                        f"Both passes failed: Careful ended in '{careful['outcome']}' ({careful['outcome_notes']}) "
                        f"and Skim ended in '{skim['outcome']}' ({skim['outcome_notes']})."
                    ),
                    "careful_step": c_step,
                    "careful_screenshot": c_shot,
                    "skim_step": s_step,
                    "skim_screenshot": s_shot,
                }
            )
        elif c_ok and not s_ok:
            s_step, s_shot = _best_step_evidence(skim)
            traps.append(
                {
                    "severity": "critical",
                    "type": "outcome_divergence",
                    "task_id": task_id,
                    "role": role,
                    "summary": f"Careful pass completed cleanly, but Skim ended in '{skim['outcome']}' ({skim['outcome_notes']}).",
                    "skim_step": s_step,
                    "skim_screenshot": s_shot,
                    "careful_hovers": careful["hovers"],
                    "skim_hovers": skim["hovers"],
                }
            )
        elif not c_ok and s_ok:
            c_step, c_shot = _best_step_evidence(careful)
            traps.append(
                {
                    "severity": "high",
                    "type": "careful_regression",
                    "task_id": task_id,
                    "role": role,
                    "summary": f"Skim pass completed, but Careful ended in '{careful['outcome']}' ({careful['outcome_notes']}).",
                    "careful_step": c_step,
                    "careful_screenshot": c_shot,
                }
            )
    elif skim and skim["outcome"] != "completed":
        s_step, s_shot = _best_step_evidence(skim)
        traps.append(
            {
                "severity": "critical",
                "type": "silent_wrong_state" if skim["outcome"] == "wrong_state" else "skim_failed",
                "task_id": task_id,
                "role": role,
                "summary": f"Skim pass ended in '{skim['outcome']}': {skim['outcome_notes']}.",
                "skim_step": s_step,
                "skim_screenshot": s_shot,
            }
        )
    elif careful and careful["outcome"] != "completed":
        c_step, c_shot = _best_step_evidence(careful)
        traps.append(
            {
                "severity": "critical",
                "type": "careful_failed",
                "task_id": task_id,
                "role": role,
                "summary": f"Careful pass ended in '{careful['outcome']}': {careful['outcome_notes']}.",
                "careful_step": c_step,
                "careful_screenshot": c_shot,
            }
        )

    # 2. Hidden cue bypassed.
    if careful and skim and careful["hovers"] > skim["hovers"] and (careful["ambiguity_steps"] > 0 or skim["low_conf_steps"] > 0):
        careful_hover_steps = [f for f in careful["flagged_steps"] if f["action"] == "hover"]
        first_hover = careful_hover_steps[0] if careful_hover_steps else {}
        traps.append(
            {
                "severity": "high",
                "type": "hidden_cue_bypassed",
                "task_id": task_id,
                "role": role,
                "summary": (
                    f"Careful relied on {careful['hovers']} hover(s) to clarify labels/tooltips; "
                    f"Skim used {skim['hovers']} hover(s) and proceeded without seeing that cue."
                ),
                "careful_step": first_hover.get("step", careful["last_step"]),
                "careful_screenshot": first_hover.get("screenshot") or careful["last_screenshot"],
                "careful_note": first_hover.get("ambiguous") or first_hover.get("monologue", ""),
            }
        )

    # 3. Runtime browser/API errors.
    for pass_name, m in (("skim", skim), ("careful", careful)):
        if m and m["runtime_error_count"] > 0:
            first_err = m["runtime_error_steps"][0]
            examples = (
                first_err["page_errors"] + first_err["failed_requests"] + first_err["console_errors"]
            )[:2]
            traps.append(
                {
                    "severity": "high",
                    "type": "runtime_errors",
                    "task_id": task_id,
                    "role": role,
                    "summary": (
                        f"{pass_name.capitalize()} pass hit {m['runtime_error_count']} runtime error(s) "
                        f"(first at step {first_err['step']}: {'; '.join(examples)})."
                    ),
                    f"{pass_name}_step": first_err["step"],
                    f"{pass_name}_screenshot": first_err["screenshot"] or m["last_screenshot"],
                }
            )

    # 4. Objective visual demo smells (overflow, broken images, clipped controls, placeholder text).
    smell_emitted = False
    for pass_name, m in (("skim", skim), ("careful", careful)):
        if smell_emitted or not m:
            continue
        ds = m.get("demo_smells") or {}
        if int(ds.get("total_issues", 0)) > 0:
            smell_emitted = True
            parts = []
            if ds["max_overflow_px"] > 4:
                parts.append(f"horizontal overflow {ds['max_overflow_px']}px")
            if ds["max_broken_images"] > 0:
                parts.append(f"{ds['max_broken_images']} broken image(s)")
            if ds["max_clipped_controls"] > 0:
                parts.append(f"{ds['max_clipped_controls']} clipped button/tab label(s)")
            if ds["max_placeholders"] > 0:
                parts.append(f"{ds['max_placeholders']} visible placeholder/TODO string(s)")
            fs = ds.get("first_step") or {}
            sev = "high" if (ds["max_broken_images"] > 0 or ds["max_overflow_px"] > 20 or ds["max_placeholders"] > 0) else "medium"
            traps.append(
                {
                    "severity": sev,
                    "type": "demo_smells",
                    "task_id": task_id,
                    "role": role,
                    "summary": f"Visual/layout demo smells detected ({pass_name}): {', '.join(parts)}.",
                    f"{pass_name}_step": fs.get("step", 0),
                    f"{pass_name}_screenshot": fs.get("screenshot") or m["last_screenshot"],
                }
            )

    # 5. Cold-start 5-second first-impression clarity check.
    imp_source = skim if (skim and skim.get("first_impression")) else (careful if (careful and careful.get("first_impression")) else None)
    if imp_source:
        imp = imp_source["first_impression"]
        clarity = imp.get("clarity")
        if clarity is not None and float(clarity) < 0.60:
            sev = "high" if float(clarity) < 0.45 else "medium"
            traps.append(
                {
                    "severity": sev,
                    "type": "poor_first_impression",
                    "task_id": task_id,
                    "role": role,
                    "summary": (
                        f"Weak 5-second cold-start clarity ({float(clarity):.2f}): "
                        f"{imp.get('confusing') or imp.get('summary') or 'Landing screen unclear to persona.'}"
                    ),
                    "skim_step": 0,
                    "skim_screenshot": imp_source.get("clean_screenshot") or imp_source["last_screenshot"],
                }
            )

    # 6. Low-confidence blind commits in Skim.
    if skim:
        for fs in skim["flagged_steps"]:
            conf = fs.get("confidence")
            if conf is not None and float(conf) < 0.60 and fs["action"] in ("click", "type", "select", "key"):
                traps.append(
                    {
                        "severity": "medium",
                        "type": "low_confidence_commit",
                        "task_id": task_id,
                        "role": role,
                        "summary": f"Skim executed {fs['action']} at step {fs['step']} with confidence {float(conf):.2f}.",
                        "skim_step": fs["step"],
                        "skim_screenshot": fs["screenshot"] or skim["last_screenshot"],
                        "ambiguous": fs.get("ambiguous", ""),
                        "friction_tags": fs.get("friction_tags", []),
                        "monologue": fs.get("monologue", ""),
                    }
                )

    return traps


def score_role_task(
    task_id: str,
    role: str,
    careful: dict[str, Any] | None,
    skim: dict[str, Any] | None,
    prior: dict[str, Any],
    samples: int,
    rng: random.Random,
) -> dict[str, Any]:
    samples = max(1, int(samples))
    axes = prior["axes"]
    stress = prior["stress"]

    s_mu, s_sd = float(axes["speed_urgency"][0]), float(axes["speed_urgency"][1])
    v_mu, v_sd = float(axes["verification_need"][0]), float(axes["verification_need"][1])
    r_mu, r_sd = float(axes["incumbent_rigidity"][0]), float(axes["incumbent_rigidity"][1])

    c_loads = compute_component_loads(careful) if careful else None
    k_loads = compute_component_loads(skim) if skim else None

    hidden_cue_bypassed = bool(
        careful
        and skim
        and careful["hovers"] > skim["hovers"]
        and (careful["ambiguity_steps"] > 0 or skim["low_conf_steps"] > 0)
    )

    careful_err_rate = 0.90 if (careful and careful["outcome"] == "wrong_state") else 0.0
    if not skim:
        skim_err_rate = 0.0
    elif skim["outcome"] == "wrong_state":
        skim_err_rate = 0.90
    elif skim["outcome"] == "completed" and hidden_cue_bypassed:
        skim_err_rate = 0.35
    elif skim["outcome"] == "completed" and skim["low_conf_ambig_commit"]:
        skim_err_rate = 0.20
    else:
        skim_err_rate = 0.0

    frictions: list[float] = []
    abandons: list[float] = []
    speed_terms: list[float] = []
    verify_terms: list[float] = []
    silent_errors = 0.0

    for _ in range(samples):
        s = clamp(rng.gauss(s_mu, s_sd))
        v = clamp(rng.gauss(v_mu, v_sd))
        r = clamp(rng.gauss(r_mu, r_sd))

        def eval_loads(loads: dict[str, float]) -> tuple[float, float, float]:
            st = (0.5 + 1.5 * s) * loads["speed_base"]
            vt = (0.3 + 1.7 * v) * loads["verify_base"]
            et = (0.3 + 1.4 * r) * loads["ergo_base"]
            return st + vt + et + loads["failure_load"], st, vt

        if c_loads and k_loads:
            w_skim = clamp(0.15 + 0.70 * s + 0.15 * stress - 0.20 * v)
            f_c, st_c, vt_c = eval_loads(c_loads)
            f_k, st_k, vt_k = eval_loads(k_loads)
            f_val = (1.0 - w_skim) * f_c + w_skim * f_k
            st_val = (1.0 - w_skim) * st_c + w_skim * st_k
            vt_val = (1.0 - w_skim) * vt_c + w_skim * vt_k
            err_val = (1.0 - w_skim) * careful_err_rate + w_skim * skim_err_rate
        elif c_loads:
            f_val, st_val, vt_val = eval_loads(c_loads)
            err_val = careful_err_rate
        else:
            assert k_loads is not None
            f_val, st_val, vt_val = eval_loads(k_loads)
            err_val = skim_err_rate

        p_ab = sigmoid(0.90 * (f_val - 4.2))
        frictions.append(f_val)
        abandons.append(p_ab)
        speed_terms.append(st_val)
        verify_terms.append(vt_val)
        silent_errors += err_val

    traps = detect_divergence_traps(task_id, role, careful, skim)

    return {
        "task_id": task_id,
        "role": role,
        "role_summary": prior.get("summary", ""),
        "samples": samples,
        "careful": careful,
        "skim": skim,
        "mean_friction": round(statistics.mean(frictions), 2),
        "p90_friction": round(sorted(frictions)[int(0.90 * (samples - 1))], 2),
        "mean_p_abandon": round(statistics.mean(abandons), 3),
        "silent_error_risk": round(silent_errors / samples, 3),
        "mean_speed_friction": round(statistics.mean(speed_terms), 2),
        "mean_verify_friction": round(statistics.mean(verify_terms), 2),
        "est_human_sec_careful": careful["est_human_sec"] if careful else None,
        "est_human_sec_skim": skim["est_human_sec"] if skim else None,
        "traps": traps,
    }


def compute_gate_verdict(role_results: list[dict[str, Any]]) -> dict[str, Any]:
    blockers: list[str] = []
    polish: list[str] = []
    per_result: list[dict[str, Any]] = []

    for r in role_results:
        r_block: list[str] = []
        r_polish: list[str] = []
        label = f"{r['task_id']} / {r['role']}"

        for t in r["traps"]:
            if t["type"] in BLOCKER_TRAP_TYPES:
                r_block.append(f"[{t['type']}] {t['summary']}")
            elif t["type"] in ("hidden_cue_bypassed", "demo_smells", "poor_first_impression"):
                r_polish.append(f"[{t['type']}] {t['summary']}")

        if r["silent_error_risk"] >= 0.40 and not any("outcome_divergence" in b or "both_failed" in b or "wrong_state" in b for b in r_block):
            r_block.append(f"High silent error risk ({r['silent_error_risk']:.1%})")

        total_dead = (r["careful"]["dead_clicks"] if r["careful"] else 0) + (r["skim"]["dead_clicks"] if r["skim"] else 0)
        if total_dead > 0:
            r_polish.append(f"{total_dead} dead click(s) observed")

        if r["mean_friction"] >= 3.0:
            r_polish.append(f"Elevated friction index ({r['mean_friction']})")

        if r_block:
            status = "BLOCKED"
            blockers.extend([f"{label}: {b}" for b in r_block])
        elif r_polish:
            status = "NEEDS_POLISH"
            polish.extend([f"{label}: {p}" for p in r_polish])
        else:
            status = "PASS"

        per_result.append(
            {
                "task_id": r["task_id"],
                "role": r["role"],
                "status": status,
                "blockers": r_block,
                "polish": r_polish,
            }
        )

    if blockers:
        overall = "BLOCKED"
        reasons = blockers[:8]
    elif polish:
        overall = "NEEDS_POLISH"
        reasons = polish[:8]
    else:
        overall = "PASS"
        reasons = ["All persona flows completed with zero blockers, zero dead clicks, zero demo smells, and low friction."]

    return {
        "status": overall,
        "blocker_count": len(blockers),
        "polish_count": len(polish),
        "reasons": reasons,
        "per_result": per_result,
    }


def compute_baseline_diff(current_report: dict[str, Any], baseline_report: dict[str, Any]) -> dict[str, Any]:
    base_map: dict[tuple[str, str], dict[str, Any]] = {}
    for br in baseline_report.get("results", []):
        base_map[(br["task_id"], br["role"])] = br

    base_gate = (baseline_report.get("gate") or {}).get("status", "UNKNOWN")
    curr_gate = (current_report.get("gate") or {}).get("status", "UNKNOWN")

    rows: list[dict[str, Any]] = []
    for cr in current_report.get("results", []):
        key = (cr["task_id"], cr["role"])
        br = base_map.get(key)
        curr_traps = len(cr.get("traps", []))
        curr_dead = (cr["careful"]["dead_clicks"] if cr["careful"] else 0) + (cr["skim"]["dead_clicks"] if cr["skim"] else 0)
        curr_errs = (cr["careful"]["runtime_error_count"] if cr["careful"] else 0) + (cr["skim"]["runtime_error_count"] if cr["skim"] else 0)

        if not br:
            rows.append(
                {
                    "task_id": cr["task_id"],
                    "role": cr["role"],
                    "status": "NEW",
                    "delta_friction": None,
                    "delta_careful_sec": None,
                    "delta_skim_sec": None,
                    "delta_traps": None,
                    "delta_dead_clicks": None,
                    "delta_runtime_errors": None,
                }
            )
            continue

        base_traps = len(br.get("traps", []))
        base_dead = (br["careful"]["dead_clicks"] if br.get("careful") else 0) + (br["skim"]["dead_clicks"] if br.get("skim") else 0)
        base_errs = (br["careful"].get("runtime_error_count", 0) if br.get("careful") else 0) + (br["skim"].get("runtime_error_count", 0) if br.get("skim") else 0)

        d_fric = round(float(cr["mean_friction"]) - float(br["mean_friction"]), 2)
        d_traps = curr_traps - base_traps
        d_dead = curr_dead - base_dead
        d_errs = curr_errs - base_errs
        d_csec = (
            round(cr["est_human_sec_careful"] - br["est_human_sec_careful"], 2)
            if cr.get("est_human_sec_careful") is not None and br.get("est_human_sec_careful") is not None
            else None
        )
        d_ssec = (
            round(cr["est_human_sec_skim"] - br["est_human_sec_skim"], 2)
            if cr.get("est_human_sec_skim") is not None and br.get("est_human_sec_skim") is not None
            else None
        )

        if d_errs > 0 or d_traps > 0 or d_fric >= 0.35:
            status = "REGRESSED"
        elif d_errs < 0 or d_traps < 0 or d_dead < 0 or d_fric <= -0.35:
            status = "IMPROVED"
        else:
            status = "UNCHANGED"

        rows.append(
            {
                "task_id": cr["task_id"],
                "role": cr["role"],
                "status": status,
                "delta_friction": d_fric,
                "delta_careful_sec": d_csec,
                "delta_skim_sec": d_ssec,
                "delta_traps": d_traps,
                "delta_dead_clicks": d_dead,
                "delta_runtime_errors": d_errs,
            }
        )

    return {
        "baseline_gate": base_gate,
        "current_gate": curr_gate,
        "rows": rows,
    }


def compute_cross_role_tensions(role_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for res in role_results:
        by_task[res["task_id"]].append(res)

    tensions: list[dict[str, Any]] = []
    for task_id, items in by_task.items():
        if len(items) < 2:
            continue
        max_speed = max(items, key=lambda x: x["mean_speed_friction"])
        max_verify = max(items, key=lambda x: x["mean_verify_friction"])
        if max_speed["role"] == max_verify["role"]:
            continue

        speed_delta = max_speed["mean_speed_friction"] - max_verify["mean_speed_friction"]
        verify_delta = max_verify["mean_verify_friction"] - max_speed["mean_verify_friction"]
        if (
            max_speed["mean_speed_friction"] >= 1.0
            and max_verify["mean_verify_friction"] >= 1.0
            and speed_delta >= 0.35
            and verify_delta >= 0.35
        ):
            tensions.append(
                {
                    "task_id": task_id,
                    "speed_constrained_role": max_speed["role"],
                    "speed_friction": max_speed["mean_speed_friction"],
                    "speed_delta": round(speed_delta, 2),
                    "verify_constrained_role": max_verify["role"],
                    "verify_friction": max_verify["mean_verify_friction"],
                    "verify_delta": round(verify_delta, 2),
                    "summary": (
                        f"On '{task_id}', '{max_speed['role']}' is speed-constrained "
                        f"(speed friction {max_speed['mean_speed_friction']}, +{speed_delta:.2f} vs {max_verify['role']}) while "
                        f"'{max_verify['role']}' is verification-constrained "
                        f"(verify friction {max_verify['mean_verify_friction']}, +{verify_delta:.2f} vs {max_speed['role']}). "
                        "Adding blocking modals will hurt the former; stripping inline metadata will hurt the latter."
                    ),
                }
            )
    return tensions


def _fmt_delta(val: float | int | None, suffix: str = "") -> str:
    if val is None:
        return "-"
    sign = "+" if val > 0 else ""
    return f"{sign}{val}{suffix}"


def render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    gate = report["gate"]
    lines.append("# Localhost UX Usability Report")
    lines.append("")
    lines.append(f"## Usability Gate Verdict: **{gate['status']}**")
    lines.append("")
    for reason in gate["reasons"]:
        lines.append(f"- {reason}")
    lines.append("")
    lines.append(
        "> **Note on Indices:** `Friction Index`, `Abandon Index`, and `Silent Error Risk` are synthetic heuristic indices "
        f"computed by weighting single-pass traces (`n=1` per pass) across {report['samples_per_role']} role-prior draws. "
        "Use them for relative prioritization across flows and personas—not as calibrated empirical conversion or defect rates."
    )
    lines.append("")

    if report.get("warnings"):
        lines.append("## Warnings")
        lines.append("")
        for w in report["warnings"]:
            lines.append(f"- {w}")
        lines.append("")

    if report.get("baseline_diff"):
        bd = report["baseline_diff"]
        lines.append(f"## Regression Diff vs. Baseline (`{bd['baseline_gate']}` -> `{bd['current_gate']}`)")
        lines.append("")
        lines.append("| Task | Persona | Status | Δ Careful Sec | Δ Skim Sec | Δ Friction | Δ Traps | Δ Dead Clicks | Δ Runtime Errs |")
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|")
        for row in bd["rows"]:
            lines.append(
                f"| {row['task_id']} | {row['role']} | {row['status']} | "
                f"{_fmt_delta(row['delta_careful_sec'], 's')} | {_fmt_delta(row['delta_skim_sec'], 's')} | "
                f"{_fmt_delta(row['delta_friction'])} | {_fmt_delta(row['delta_traps'])} | "
                f"{_fmt_delta(row['delta_dead_clicks'])} | {_fmt_delta(row['delta_runtime_errors'])} |"
            )
        lines.append("")

    lines.append("## Persona Scorecard")
    lines.append("")
    lines.append(
        "| Task | Persona | Gate | Outcome (C/S) | Clarity | Careful Sec | Skim Sec | Clicks (C/S) | "
        "Dead/Back (C/S) | Smells | Runtime Errs (C/S) | Friction | Abandon | Silent Error |"
    )
    lines.append("|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")

    gate_map = {(g["task_id"], g["role"]): g["status"] for g in gate["per_result"]}
    tag_totals: dict[str, int] = defaultdict(int)
    seen_traces: set[tuple[str, str, int]] = set()

    for r in report["results"]:
        c = r["careful"]
        s = r["skim"]
        g_status = gate_map.get((r["task_id"], r["role"]), "-")
        outcome = f"{c['outcome'] if c else '-'}/{s['outcome'] if s else '-'}"
        imp = (s.get("first_impression") if s else None) or (c.get("first_impression") if c else None)
        clarity_str = f"{float(imp['clarity']):.2f}" if (imp and imp.get("clarity") is not None) else "-"
        c_sec = f"{c['est_human_sec']}s" if c else "-"
        s_sec = f"{s['est_human_sec']}s" if s else "-"
        clicks = f"{c['clicks'] if c else '-'}/{s['clicks'] if s else '-'}"
        c_db = f"{c['dead_clicks']}:{c['backtracks']}" if c else "-"
        s_db = f"{s['dead_clicks']}:{s['backtracks']}" if s else "-"
        db = f"{c_db}/{s_db}"
        smells = max(
            int((c.get("demo_smells") or {}).get("total_issues", 0)) if c else 0,
            int((s.get("demo_smells") or {}).get("total_issues", 0)) if s else 0,
        )
        r_err = f"{c['runtime_error_count'] if c else '-'}/{s['runtime_error_count'] if s else '-'}"
        lines.append(
            f"| {r['task_id']} | {r['role']} | {g_status} | {outcome} | {clarity_str} | {c_sec} | {s_sec} | "
            f"{clicks} | {db} | {smells} | {r_err} | {r['mean_friction']} | {r['mean_p_abandon']:.1%} | {r['silent_error_risk']:.1%} |"
        )
        for p_name, m in (("c", c), ("s", s)):
            if not m:
                continue
            key = (r["task_id"], p_name, m["started_at_ms"])
            if key not in seen_traces:
                seen_traces.add(key)
                for tag, cnt in m["friction_tag_counts"].items():
                    tag_totals[tag] += cnt

    lines.append("")
    lines.append("## Divergence Traps, Demo Smells & Runtime Errors")
    lines.append("")
    all_traps = [t for r in report["results"] for t in r["traps"]]
    if not all_traps:
        lines.append("No divergence traps, demo smells, or runtime errors detected.")
    else:
        for t in all_traps:
            step_ref = t.get("skim_step") if t.get("skim_step") is not None else t.get("careful_step", "-")
            shot = t.get("skim_screenshot") or t.get("careful_screenshot") or ""
            lines.append(
                f"- **[{t['severity'].upper()}] {t['type']}** (`{t['task_id']}` / `{t['role']}`, step {step_ref}): {t['summary']}"
            )
            if shot:
                lines.append(f"  Screenshot: `{shot}`")

    lines.append("")
    lines.append("## Friction Tag Counts (Unique Traces)")
    lines.append("")
    if not tag_totals:
        lines.append("No friction tags logged.")
    else:
        for tag, cnt in sorted(tag_totals.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"- `{tag}`: {cnt}")

    lines.append("")
    lines.append("## Cross-Persona Tensions")
    lines.append("")
    if not report["tensions"]:
        lines.append("No significant cross-persona tensions flagged.")
    else:
        for tn in report["tensions"]:
            lines.append(f"- **{tn['task_id']}:** {tn['summary']}")

    lines.append("")
    return "\n".join(lines)


def _img_src(shot_path: str, html_out_path: Path, embed: bool) -> str:
    if not shot_path:
        return ""
    p = Path(shot_path)
    if embed and p.exists():
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    try:
        rel = os.path.relpath(p, html_out_path.parent)
        return rel.replace("\\", "/")
    except Exception:
        return p.as_uri() if p.is_absolute() else shot_path


def render_html(report: dict[str, Any], html_out_path: Path, embed_images: bool = False) -> str:
    esc = html.escape
    gate = report["gate"]
    gate_cls = {"PASS": "gate-pass", "NEEDS_POLISH": "gate-polish", "BLOCKED": "gate-blocked"}.get(gate["status"], "gate-polish")
    gate_map = {(g["task_id"], g["role"]): g["status"] for g in gate["per_result"]}

    parts: list[str] = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<title>Localhost UX Usability Storyboard</title>",
        "<style>",
        "body{font-family:system-ui,-apple-system,sans-serif;margin:0;padding:24px;background:#f8fafc;color:#0f172a;line-height:1.45;}",
        ".wrap{max-width:1360px;margin:0 auto;}",
        "h1,h2,h3{margin:0 0 10px 0;}",
        ".banner{padding:18px 20px;border-radius:10px;margin-bottom:20px;border:1px solid #e2e8f0;}",
        ".gate-pass{background:#ecfdf5;border-color:#10b981;color:#065f46;}",
        ".gate-polish{background:#fffbeb;border-color:#f59e0b;color:#92400e;}",
        ".gate-blocked{background:#fef2f2;border-color:#ef4444;color:#991b1b;}",
        ".pill{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700;margin-right:6px;}",
        ".pill-pass{background:#d1fae5;color:#065f46;}.pill-polish{background:#fef3c7;color:#92400e;}.pill-blocked{background:#fee2e2;color:#991b1b;}",
        ".pill-warn{background:#ffedd5;color:#9a3412;}.pill-err{background:#fee2e2;color:#991b1b;}.pill-tag{background:#e2e8f0;color:#334155;}",
        "table{width:100%;border-collapse:collapse;background:#fff;border-radius:8px;overflow:hidden;box-shadow:0 1px 2px rgba(0,0,0,.05);margin-bottom:22px;font-size:13px;}",
        "th,td{padding:9px 10px;border-bottom:1px solid #e2e8f0;text-align:left;}th{background:#f1f5f9;font-weight:600;}",
        ".card{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:16px;margin-bottom:22px;box-shadow:0 1px 2px rgba(0,0,0,.04);}",
        ".cols{display:grid;grid-template-columns:1fr 1fr;gap:16px;}@media(max-width:960px){.cols{grid-template-columns:1fr;}}",
        ".step{border:1px solid #e2e8f0;border-radius:8px;padding:10px;margin-bottom:12px;background:#fcfcfd;}",
        ".step img{width:100%;height:auto;border-radius:6px;border:1px solid #cbd5e1;display:block;margin:8px 0;}",
        ".meta{font-size:12px;color:#475569;}.mono{font-family:ui-monospace,monospace;font-size:12px;}",
        ".note{font-size:12px;color:#475569;margin-bottom:16px;}",
        "</style></head><body><div class='wrap'>",
        "<h1>Localhost UX Usability Storyboard</h1>",
        f"<div class='banner {gate_cls}'><h2>Usability Gate: {esc(gate['status'])}</h2><ul>",
    ]
    for rsn in gate["reasons"]:
        parts.append(f"<li>{esc(rsn)}</li>")
    parts.append("</ul></div>")
    parts.append(
        "<p class='note'>Indices are synthetic heuristics over single-pass traces weighted by role priors—"
        "use them to prioritize defects and compare iterations, not as calibrated production conversion rates.</p>"
    )

    if report.get("baseline_diff"):
        bd = report["baseline_diff"]
        parts.append(
            f"<h2>Regression Diff ({esc(bd['baseline_gate'])} &rarr; {esc(bd['current_gate'])})</h2>"
            "<table><thead><tr><th>Task</th><th>Persona</th><th>Status</th><th>Δ Careful</th>"
            "<th>Δ Skim</th><th>Δ Friction</th><th>Δ Traps</th><th>Δ Dead Clicks</th><th>Δ Errors</th></tr></thead><tbody>"
        )
        for row in bd["rows"]:
            parts.append(
                f"<tr><td>{esc(row['task_id'])}</td><td>{esc(row['role'])}</td><td><strong>{esc(row['status'])}</strong></td>"
                f"<td>{esc(_fmt_delta(row['delta_careful_sec'], 's'))}</td><td>{esc(_fmt_delta(row['delta_skim_sec'], 's'))}</td>"
                f"<td>{esc(_fmt_delta(row['delta_friction']))}</td><td>{esc(_fmt_delta(row['delta_traps']))}</td>"
                f"<td>{esc(_fmt_delta(row['delta_dead_clicks']))}</td><td>{esc(_fmt_delta(row['delta_runtime_errors']))}</td></tr>"
            )
        parts.append("</tbody></table>")

    parts.append(
        "<h2>Persona Scorecard</h2><table><thead><tr><th>Task</th><th>Persona</th><th>Gate</th><th>Outcome (C/S)</th>"
        "<th>Clarity</th><th>Careful</th><th>Skim</th><th>Dead/Back (C/S)</th><th>Smells</th>"
        "<th>Runtime Errs</th><th>Friction</th><th>Silent Error</th></tr></thead><tbody>"
    )
    for r in report["results"]:
        c, s = r["careful"], r["skim"]
        gs = gate_map.get((r["task_id"], r["role"]), "PASS")
        p_cls = {"PASS": "pill-pass", "NEEDS_POLISH": "pill-polish", "BLOCKED": "pill-blocked"}.get(gs, "pill-polish")
        imp = (s.get("first_impression") if s else None) or (c.get("first_impression") if c else None)
        clarity_s = f"{float(imp['clarity']):.2f}" if (imp and imp.get("clarity") is not None) else "-"
        smells = max(
            int((c.get("demo_smells") or {}).get("total_issues", 0)) if c else 0,
            int((s.get("demo_smells") or {}).get("total_issues", 0)) if s else 0,
        )
        c_db = f"{c['dead_clicks']}:{c['backtracks']}" if c else "-"
        s_db = f"{s['dead_clicks']}:{s['backtracks']}" if s else "-"
        r_err = f"{c['runtime_error_count'] if c else '-'}/{s['runtime_error_count'] if s else '-'}"
        parts.append(
            f"<tr><td>{esc(r['task_id'])}</td><td><strong>{esc(r['role'])}</strong>"
            f"<div class='meta'>{esc(r.get('role_summary', ''))}</div></td>"
            f"<td><span class='pill {p_cls}'>{esc(gs)}</span></td>"
            f"<td>{esc(c['outcome'] if c else '-')}/{esc(s['outcome'] if s else '-')}</td>"
            f"<td>{esc(clarity_s)}</td>"
            f"<td>{esc(str(c['est_human_sec']) + 's' if c else '-')}</td>"
            f"<td>{esc(str(s['est_human_sec']) + 's' if s else '-')}</td>"
            f"<td>{esc(c_db)}/{esc(s_db)}</td><td>{smells}</td><td>{esc(r_err)}</td>"
            f"<td>{r['mean_friction']}</td><td>{r['silent_error_risk']:.1%}</td></tr>"
        )
    parts.append("</tbody></table>")

    all_traps = [t for r in report["results"] for t in r["traps"]]
    if all_traps:
        parts.append("<div class='card'><h2>Divergence Traps, Demo Smells &amp; Runtime Errors</h2><ul>")
        for t in all_traps:
            step_ref = t.get("skim_step") if t.get("skim_step") is not None else t.get("careful_step", "-")
            parts.append(
                f"<li><span class='pill pill-err'>{esc(t['severity'].upper())}</span> "
                f"<strong>{esc(t['type'])}</strong> ({esc(t['task_id'])} / {esc(t['role'])}, step {esc(str(step_ref))}): "
                f"{esc(t['summary'])}</li>"
            )
        parts.append("</ul></div>")

    parts.append("<h2>Side-by-Side Visual Filmstrip (Skim vs. Careful)</h2>")
    for r in report["results"]:
        parts.append(f"<div class='card'><h3>{esc(r['task_id'])} &mdash; {esc(r['role'])}</h3>")
        if r.get("role_summary"):
            parts.append(f"<p class='meta'>{esc(r['role_summary'])}</p>")
        parts.append("<div class='cols'>")
        for label, m in (("Skim Pass (Rushed / First Scan)", r["skim"]), ("Careful Pass (Methodical)", r["careful"])):
            parts.append(f"<div><h4>{esc(label)}</h4>")
            if not m:
                parts.append("<p class='meta'>Not recorded.</p></div>")
                continue
            parts.append(
                f"<p class='meta'>Outcome: <strong>{esc(m['outcome'])}</strong> &middot; "
                f"Est. Human Time: <strong>{m['est_human_sec']}s</strong> &middot; "
                f"Notes: {esc(m.get('outcome_notes', ''))}</p>"
            )
            if m.get("first_impression"):
                fi = m["first_impression"]
                c_src = _img_src(m.get("clean_screenshot", ""), html_out_path, embed_images)
                parts.append("<div class='step'><strong>5-Second Cold-Start Impression</strong>")
                if fi.get("clarity") is not None:
                    parts.append(f" <span class='pill pill-tag'>clarity {float(fi['clarity']):.2f}</span>")
                if c_src:
                    parts.append(f"<a href='{esc(c_src)}' target='_blank'><img src='{esc(c_src)}' alt='Cold start'></a>")
                parts.append(f"<p>{esc(fi.get('summary', ''))}</p>")
                if fi.get("confusing"):
                    parts.append(f"<p class='meta'><strong>Confusing:</strong> {esc(fi['confusing'])}</p>")
                parts.append("</div>")

            for st_item in m.get("timeline", []):
                badges = []
                if st_item.get("confidence") is not None:
                    badges.append(f"<span class='pill pill-tag'>conf {float(st_item['confidence']):.2f}</span>")
                if st_item.get("dead_click"):
                    badges.append("<span class='pill pill-err'>DEAD CLICK</span>")
                if st_item.get("backtrack"):
                    badges.append("<span class='pill pill-warn'>BACKTRACK</span>")
                if st_item.get("runtime_errors", 0) > 0:
                    badges.append(f"<span class='pill pill-err'>{st_item['runtime_errors']} ERR</span>")
                for ft in st_item.get("friction_tags") or []:
                    badges.append(f"<span class='pill pill-warn'>{esc(ft)}</span>")
                src = _img_src(st_item.get("screenshot", ""), html_out_path, embed_images)
                parts.append(
                    f"<div class='step'><div class='mono'>Step {st_item['step']} &middot; {esc(st_item['action'])} "
                    f"({st_item.get('app_latency_ms', 0)}ms) {''.join(badges)}</div>"
                )
                if src:
                    parts.append(f"<a href='{esc(src)}' target='_blank'><img src='{esc(src)}' alt='Step {st_item['step']}'></a>")
                if st_item.get("monologue"):
                    parts.append(f"<p>{esc(st_item['monologue'])}</p>")
                if st_item.get("ambiguous"):
                    parts.append(f"<p class='meta'><strong>Ambiguous:</strong> {esc(st_item['ambiguous'])}</p>")
                parts.append("</div>")
            parts.append("</div>")
        parts.append("</div></div>")

    parts.append("</div></body></html>")
    return "\n".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description="Score Skim/Careful Playwright traces using local 3-axis persona priors.")
    parser.add_argument("--traces-dir", required=True, help="Root directory containing run subfolders with trace.json")
    parser.add_argument("--config", default="", help="Optional JSON spec file defining persona priors")
    parser.add_argument("--baseline", default="", help="Optional previous report.json to compute regression diff")
    parser.add_argument("--samples", type=int, default=500, help="Monte Carlo persona draws per role")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed for reproducible scores")
    parser.add_argument(
        "--evaluate-all-roles",
        action="store_true",
        help="Project every task's traces against all roles defined in --config (also automatic when trace role is 'shared').",
    )
    parser.add_argument("--out-json", default="", help="Optional path to write full JSON report")
    parser.add_argument("--out-md", default="", help="Optional path to write Markdown report")
    parser.add_argument("--out-html", default="", help="Optional path to write standalone HTML visual storyboard")
    parser.add_argument("--embed-images", action="store_true", help="Base64-embed screenshots in --out-html for single-file sharing")
    args = parser.parse_args()

    samples = max(1, int(args.samples))
    traces_root = Path(args.traces_dir).resolve()
    trace_files = sorted(traces_root.rglob("trace.json"))
    if not trace_files:
        print(json.dumps({"ok": False, "error": f"No trace.json files found under {traces_root}"}))
        return 1

    config_roles: dict[str, Any] = {}
    if args.config:
        with open(args.config, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            config_roles = cfg.get("personas") or cfg.get("roles") or {}

    warnings: list[str] = []
    grouped: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    grouped_paths: dict[tuple[str, str, str], Path] = {}

    for tf in trace_files:
        with open(tf, "r", encoding="utf-8") as f:
            raw = json.load(f)
        meta = raw.get("meta", {})
        task_id = str(meta.get("task_id") or "task_1")
        role = str(meta.get("role") or "general_user")
        pass_mode = str(meta.get("pass_mode") or "careful")
        metrics = extract_trace_metrics(raw)

        dup_key = (task_id, role, pass_mode)
        if pass_mode in grouped[(task_id, role)]:
            prev = grouped[(task_id, role)][pass_mode]
            prev_path = grouped_paths[dup_key]
            if metrics["started_at_ms"] >= prev["started_at_ms"]:
                warnings.append(
                    f"Duplicate trace for ({task_id}, {role}, {pass_mode}): using newer {tf} over {prev_path}."
                )
                grouped[(task_id, role)][pass_mode] = metrics
                grouped_paths[dup_key] = tf
            else:
                warnings.append(
                    f"Duplicate trace for ({task_id}, {role}, {pass_mode}): keeping newer {prev_path} over {tf}."
                )
        else:
            grouped[(task_id, role)][pass_mode] = metrics
            grouped_paths[dup_key] = tf

    eval_pairs: list[tuple[str, str, dict[str, dict[str, Any]]]] = []
    for (task_id, role), passes in sorted(grouped.items()):
        if (role.lower() == "shared" or args.evaluate_all_roles) and config_roles:
            for cfg_role in config_roles.keys():
                eval_pairs.append((task_id, cfg_role, passes))
        else:
            eval_pairs.append((task_id, role, passes))

    rng = random.Random(args.seed)
    results: list[dict[str, Any]] = []
    for task_id, role, passes in eval_pairs:
        if "careful" not in passes or "skim" not in passes:
            missing = "skim" if "careful" in passes else "careful"
            warnings.append(f"Only one pass found for ({task_id}, {role}); missing '{missing}' pass.")
        prior = resolve_role_prior(role, config_roles)
        results.append(
            score_role_task(
                task_id=task_id,
                role=role,
                careful=passes.get("careful"),
                skim=passes.get("skim"),
                prior=prior,
                samples=samples,
                rng=rng,
            )
        )

    report: dict[str, Any] = {
        "traces_scored": len(trace_files),
        "samples_per_role": samples,
        "warnings": warnings,
        "gate": compute_gate_verdict(results),
        "results": results,
        "tensions": compute_cross_role_tensions(results),
    }

    if args.baseline:
        base_path = Path(args.baseline).resolve()
        if base_path.exists():
            baseline_data = json.loads(base_path.read_text(encoding="utf-8"))
            report["baseline_diff"] = compute_baseline_diff(report, baseline_data)
        else:
            warnings.append(f"Baseline file not found: {base_path}")

    md = render_markdown(report)

    if args.out_json:
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)

    if args.out_md:
        Path(args.out_md).parent.mkdir(parents=True, exist_ok=True)
        with open(args.out_md, "w", encoding="utf-8") as f:
            f.write(md)

    if args.out_html:
        html_path = Path(args.out_html).resolve()
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_content = render_html(report, html_out_path=html_path, embed_images=args.embed_images)
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_content)

    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
