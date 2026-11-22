#!/usr/bin/env python3
"""
Viewport-only Set-of-Mark (SoM) Playwright browser server and CLI client
for agent-driven localhost UX testing.

Requires: Python 3.10+, playwright (`pip install playwright && playwright install chromium`).
Zero external API keys or extra dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any


MAX_BODY_BYTES = 1_048_576
LOCALHOST_HOSTS = {"localhost", "127.0.0.1", "::1"}
VIEWPORT_PRESETS: dict[str, tuple[int, int]] = {
    "desktop": (1280, 800),
    "laptop": (1280, 720),
    "tablet": (1024, 768),
    "mobile": (390, 844),
}
STREAMING_URL_HINTS = (
    "/@vite",
    "__webpack_hmr",
    "webpack-hmr",
    "sockjs-node",
    "hot-update",
    "/events",
    "/stream",
)


def validate_url(url: str, allow_remote: bool = False) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme '{parsed.scheme}'. Only http:// and https:// are allowed.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError(f"URL is missing a hostname: {url}")
    if not allow_remote and not (host in LOCALHOST_HOSTS or host.endswith(".localhost")):
        raise ValueError(
            f"Refusing non-localhost URL '{url}'. Pass --allow-remote to serve if you intentionally want to test a remote host."
        )


def redact_url(url: str) -> str:
    try:
        parsed = urllib.parse.urlparse(url)
        clean = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        return clean[:200]
    except Exception:
        return url[:200]


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


SOM_INJECT_JS = r"""
() => {
  const existing = document.getElementById('__ux_som_overlay__');
  if (existing) existing.remove();

  const vw = window.innerWidth;
  const vh = window.innerHeight;

  const selector = [
    'a[href]',
    'button',
    'input:not([type="hidden"])',
    'select',
    'textarea',
    '[role="button"]',
    '[role="link"]',
    '[role="tab"]',
    '[role="menuitem"]',
    '[role="checkbox"]',
    '[role="radio"]',
    '[role="switch"]',
    '[role="combobox"]',
    '[role="option"]',
    '[contenteditable="true"]',
    '[tabindex]:not([tabindex="-1"])'
  ].join(',');

  // Recursively collect elements across Document and open ShadowRoots.
  function collectRoots(root, out) {
    out.push(root);
    const all = root.querySelectorAll('*');
    for (const el of all) {
      if (el.shadowRoot) {
        collectRoots(el.shadowRoot, out);
      }
    }
  }

  const roots = [];
  collectRoots(document, roots);

  const raw = [];
  for (const root of roots) {
    for (const el of root.querySelectorAll(selector)) {
      raw.push(el);
    }
    for (const el of root.querySelectorAll('div, span, li, label, svg')) {
      const cs = window.getComputedStyle(el);
      if (cs.cursor === 'pointer') raw.push(el);
    }
  }

  // Detect visible blocking modals first so we can prioritize interactive elements inside them.
  let modalVisible = false;
  let blockingWords = 0;
  const visibleModals = [];
  const modalSelectors = '[role="dialog"], [role="alertdialog"], dialog[open], [aria-modal="true"]';
  for (const root of roots) {
    for (const m of root.querySelectorAll(modalSelectors)) {
      const cs = window.getComputedStyle(m);
      if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) < 0.05) continue;
      const r = m.getBoundingClientRect();
      if (r.width < 40 || r.height < 40) continue;
      if (r.bottom <= 0 || r.top >= vh || r.right <= 0 || r.left >= vw) continue;
      modalVisible = true;
      visibleModals.push(m);
      const text = (m.innerText || '').trim();
      if (text) {
        blockingWords += text.split(/\s+/).length;
      }
    }
  }

  function isInVisibleModal(el) {
    for (const m of visibleModals) {
      if (m === el || m.contains(el)) return true;
    }
    return false;
  }

  function getFingerprint(el) {
    const tag = el.tagName.toLowerCase();
    const id = el.id ? `#${el.id}` : '';
    const name = el.getAttribute('name') ? `[name="${el.getAttribute('name')}"]` : '';
    const aria = el.getAttribute('aria-label') ? `[aria="${el.getAttribute('aria-label').slice(0, 32)}"]` : '';
    const ph = el.getAttribute('placeholder') ? `[ph="${el.getAttribute('placeholder').slice(0, 32)}"]` : '';
    const type = el.getAttribute('type') ? `[type="${el.getAttribute('type')}"]` : '';
    return `${tag}${id}${name}${type}${aria}${ph}`;
  }

  function deepElementFromPoint(x, y) {
    let hit = document.elementFromPoint(x, y);
    let guard = 0;
    while (hit && hit.shadowRoot && guard < 10) {
      const inner = hit.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === hit) break;
      hit = inner;
      guard++;
    }
    return hit;
  }

  const seen = new Set();
  const candidates = [];

  for (const el of raw) {
    if (seen.has(el)) continue;
    seen.add(el);

    const cs = window.getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) < 0.05) {
      continue;
    }
    if (cs.pointerEvents === 'none') continue;

    const rect = el.getBoundingClientRect();
    if (rect.width < 6 || rect.height < 6) continue;
    if (rect.bottom <= 0 || rect.top >= vh || rect.right <= 0 || rect.left >= vw) continue;

    const left = Math.max(0, rect.left);
    const top = Math.max(0, rect.top);
    const right = Math.min(vw, rect.right);
    const bottom = Math.min(vh, rect.bottom);
    const w = right - left;
    const h = bottom - top;
    if (w < 6 || h < 6) continue;

    const cx = left + w / 2;
    const cy = top + h / 2;
    const hit = deepElementFromPoint(cx, cy);
    if (!hit) continue;
    if (hit !== el && !el.contains(hit) && !hit.contains(el)) continue;

    candidates.push({
      el,
      left,
      top,
      right,
      bottom,
      width: w,
      height: h,
      cx,
      cy,
      inModal: isInVisibleModal(el),
      tag: el.tagName.toLowerCase(),
      inputType: (el.getAttribute('type') || '').toLowerCase(),
      fingerprint: getFingerprint(el)
    });
  }

  // Deduplicate tightly nested boxes (keep semantic interactive tag over generic wrapper).
  const filtered = candidates.filter((a, i) => {
    for (let j = 0; j < candidates.length; j++) {
      if (i === j) continue;
      const b = candidates[j];
      const nearlySame =
        Math.abs(a.cx - b.cx) < 8 &&
        Math.abs(a.cy - b.cy) < 8 &&
        Math.abs(a.width - b.width) < 12 &&
        Math.abs(a.height - b.height) < 12;
      if (nearlySame) {
        const aSem = ['button', 'a', 'input', 'select', 'textarea'].includes(a.tag);
        const bSem = ['button', 'a', 'input', 'select', 'textarea'].includes(b.tag);
        if (!aSem && bSem) return false;
        if (aSem === bSem && i > j) return false;
      }
      if (['button', 'a'].includes(b.tag) && b.el.contains(a.el) && !['input', 'select', 'textarea', 'button', 'a'].includes(a.tag)) {
        return false;
      }
    }
    return true;
  });

  // Sort: modal elements first (when a modal is open), then top-to-bottom (12px buckets), then left-to-right.
  filtered.sort((a, b) => {
    if (modalVisible && a.inModal !== b.inModal) {
      return a.inModal ? -1 : 1;
    }
    const rowDiff = Math.round(a.top / 12) - Math.round(b.top / 12);
    if (rowDiff !== 0) return rowDiff;
    return a.left - b.left;
  });

  const maxTags = 150;
  const totalCandidates = filtered.length;
  const truncatedCount = Math.max(0, totalCandidates - maxTags);

  const overlay = document.createElement('div');
  overlay.id = '__ux_som_overlay__';
  overlay.style.position = 'fixed';
  overlay.style.left = '0';
  overlay.style.top = '0';
  overlay.style.width = '100vw';
  overlay.style.height = '100vh';
  overlay.style.pointerEvents = 'none';
  overlay.style.zIndex = '2147483647';

  const placedBadges = [];
  function overlapsExisting(l, t, r, b) {
    for (const p of placedBadges) {
      if (l < p[2] && r > p[0] && t < p[3] && b > p[1]) return true;
    }
    return false;
  }

  const items = [];
  filtered.slice(0, maxTags).forEach((item, idx) => {
    const id = idx + 1;
    const badgeW = id >= 100 ? 28 : (id >= 10 ? 22 : 16);
    const badgeH = 14;

    const box = document.createElement('div');
    box.style.position = 'fixed';
    box.style.left = `${item.left}px`;
    box.style.top = `${item.top}px`;
    box.style.width = `${item.width}px`;
    box.style.height = `${item.height}px`;
    box.style.border = '1.5px solid #e11d48';
    box.style.boxSizing = 'border-box';
    box.style.pointerEvents = 'none';

    // Try 4 candidate positions to reduce badge stacking on dense controls.
    const candidatesPos = [
      [Math.max(0, Math.min(vw - badgeW, item.left)), Math.max(0, item.top - badgeH)],
      [Math.max(0, Math.min(vw - badgeW, item.right - badgeW)), Math.max(0, item.top - badgeH)],
      [Math.max(0, Math.min(vw - badgeW, item.left)), Math.min(vh - badgeH, item.bottom)],
      [Math.max(0, Math.min(vw - badgeW, item.left + 1)), Math.max(0, Math.min(vh - badgeH, item.top + 1))]
    ];

    let chosen = candidatesPos[0];
    for (const pos of candidatesPos) {
      if (!overlapsExisting(pos[0], pos[1], pos[0] + badgeW, pos[1] + badgeH)) {
        chosen = pos;
        break;
      }
    }
    placedBadges.push([chosen[0], chosen[1], chosen[0] + badgeW, chosen[1] + badgeH]);

    const badge = document.createElement('div');
    badge.textContent = String(id);
    badge.style.position = 'fixed';
    badge.style.left = `${chosen[0]}px`;
    badge.style.top = `${chosen[1]}px`;
    badge.style.background = '#e11d48';
    badge.style.color = '#ffffff';
    badge.style.fontFamily = 'monospace';
    badge.style.fontSize = '11px';
    badge.style.fontWeight = '700';
    badge.style.lineHeight = '14px';
    badge.style.padding = '0 4px';
    badge.style.borderRadius = '2px';
    badge.style.pointerEvents = 'none';

    overlay.appendChild(box);
    overlay.appendChild(badge);

    items.push({
      id,
      cx: Math.round(item.cx),
      cy: Math.round(item.cy),
      width: Math.round(item.width),
      height: Math.round(item.height),
      tag: item.tag,
      input_type: item.inputType,
      fingerprint: item.fingerprint
    });
  });

  document.documentElement.appendChild(overlay);

  // Measure page scroll percentage, falling back to largest visible scrollable container on SPA shells.
  let scrollPct = 0.0;
  const docMax = document.documentElement.scrollHeight - vh;
  if (docMax > 20) {
    scrollPct = Math.round((window.scrollY / docMax) * 1000) / 10;
  } else {
    let bestArea = 0;
    let bestPct = 0.0;
    for (const el of document.querySelectorAll('main, section, div')) {
      const cs = window.getComputedStyle(el);
      if (cs.overflowY !== 'auto' && cs.overflowY !== 'scroll') continue;
      const maxS = el.scrollHeight - el.clientHeight;
      if (maxS <= 20) continue;
      const r = el.getBoundingClientRect();
      const area = Math.max(0, r.width) * Math.max(0, r.height);
      if (area > bestArea) {
        bestArea = area;
        bestPct = Math.round((el.scrollTop / maxS) * 1000) / 10;
      }
    }
    scrollPct = bestPct;
  }

  return {
    items,
    total_candidates: totalCandidates,
    truncated_count: truncatedCount,
    modal_visible: modalVisible,
    visible_blocking_words: blockingWords,
    scroll_pct: scrollPct,
    viewport: { width: vw, height: vh }
  };
}
"""

SOM_REMOVE_JS = r"""
() => {
  const existing = document.getElementById('__ux_som_overlay__');
  if (existing) existing.remove();
  const tip = document.getElementById('__ux_som_native_tooltip__');
  if (tip) tip.remove();
}
"""

NATIVE_TOOLTIP_INJECT_JS = r"""
([cx, cy]) => {
  const old = document.getElementById('__ux_som_native_tooltip__');
  if (old) old.remove();

  // If a visible custom tooltip already exists, do not draw a synthetic native tooltip.
  for (const t of document.querySelectorAll('[role="tooltip"]')) {
    const cs = window.getComputedStyle(t);
    const r = t.getBoundingClientRect();
    if (cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity) >= 0.05 && r.width > 4 && r.height > 4) {
      return false;
    }
  }

  let hit = document.elementFromPoint(cx, cy);
  let titleText = '';
  let hops = 0;
  while (hit && hops < 5) {
    const t = hit.getAttribute && hit.getAttribute('title');
    if (t && t.trim()) {
      titleText = t.trim();
      break;
    }
    hit = hit.parentElement;
    hops++;
  }
  if (!titleText) return false;

  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const tip = document.createElement('div');
  tip.id = '__ux_som_native_tooltip__';
  tip.textContent = titleText.slice(0, 240);
  tip.style.position = 'fixed';
  tip.style.left = `${Math.max(8, Math.min(vw - 260, cx + 12))}px`;
  tip.style.top = `${Math.max(8, Math.min(vh - 48, cy + 16))}px`;
  tip.style.maxWidth = '250px';
  tip.style.background = '#fefce8';
  tip.style.color = '#18181b';
  tip.style.border = '1px solid #a1a1aa';
  tip.style.borderRadius = '3px';
  tip.style.padding = '3px 6px';
  tip.style.fontFamily = 'system-ui, sans-serif';
  tip.style.fontSize = '12px';
  tip.style.boxShadow = '0 2px 6px rgba(0,0,0,0.18)';
  tip.style.pointerEvents = 'none';
  tip.style.zIndex = '2147483647';
  document.documentElement.appendChild(tip);
  return true;
}
"""

CLICK_PROBE_START_JS = r"""
([cx, cy]) => {
  if (window.__ux_click_observer__) {
    try { window.__ux_click_observer__.disconnect(); } catch (e) {}
  }
  window.__ux_click_mutated__ = false;

  const attrFilter = [
    'class', 'style', 'open', 'disabled', 'checked', 'selected',
    'aria-expanded', 'aria-pressed', 'aria-checked', 'aria-selected',
    'aria-current', 'aria-invalid', 'data-state', 'hidden'
  ];

  const obs = new MutationObserver((records) => {
    for (const r of records) {
      if (r.target && (r.target.id === '__ux_som_overlay__' || r.target.id === '__ux_som_native_tooltip__')) continue;
      if (r.type === 'childList') {
        for (const n of r.addedNodes) {
          if (n.nodeType === 1 && n.id !== '__ux_som_overlay__' && n.id !== '__ux_som_native_tooltip__') {
            window.__ux_click_mutated__ = true;
            return;
          }
          if (n.nodeType === 3 && /[a-zA-Z]/.test(n.textContent || '')) {
            window.__ux_click_mutated__ = true;
            return;
          }
        }
        for (const n of r.removedNodes) {
          if (n.nodeType === 1 && n.id !== '__ux_som_overlay__' && n.id !== '__ux_som_native_tooltip__') {
            window.__ux_click_mutated__ = true;
            return;
          }
        }
      }
      if (r.type === 'attributes') {
        window.__ux_click_mutated__ = true;
        return;
      }
    }
  });
  if (document.body) {
    obs.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: attrFilter });
  }
  window.__ux_click_observer__ = obs;

  let hit = document.elementFromPoint(cx, cy);
  let guard = 0;
  while (hit && hit.shadowRoot && guard < 10) {
    const inner = hit.shadowRoot.elementFromPoint(cx, cy);
    if (!inner || inner === hit) break;
    hit = inner;
    guard++;
  }
  window.__ux_click_target__ = hit || null;

  function snapEl(el) {
    if (!el) return 'none';
    const attrs = [
      el.tagName,
      el.id || '',
      el.className ? String(el.className).slice(0, 80) : '',
      String(Boolean(el.checked)),
      String(Boolean(el.disabled)),
      el.value !== undefined ? String(el.value).slice(0, 40) : '',
      el.getAttribute('aria-checked') || '',
      el.getAttribute('aria-pressed') || '',
      el.getAttribute('aria-expanded') || '',
      el.getAttribute('aria-selected') || '',
      el.getAttribute('data-state') || ''
    ];
    return attrs.join('|');
  }

  const active = document.activeElement;
  const dialogs = document.querySelectorAll('[role="dialog"], [role="alertdialog"], dialog[open], [aria-modal="true"]').length;
  return {
    href: location.href,
    scrollY: Math.round(window.scrollY),
    dialogs,
    active: snapEl(active),
    targetTag: hit ? hit.tagName.toLowerCase() : '',
    targetSnap: snapEl(hit)
  };
}
"""

CLICK_PROBE_END_JS = r"""
() => {
  const mutated = Boolean(window.__ux_click_mutated__);
  if (window.__ux_click_observer__) {
    try { window.__ux_click_observer__.disconnect(); } catch (e) {}
    window.__ux_click_observer__ = null;
  }

  function snapEl(el) {
    if (!el) return 'none';
    if (!el.isConnected) return 'DETACHED';
    const attrs = [
      el.tagName,
      el.id || '',
      el.className ? String(el.className).slice(0, 80) : '',
      String(Boolean(el.checked)),
      String(Boolean(el.disabled)),
      el.value !== undefined ? String(el.value).slice(0, 40) : '',
      el.getAttribute('aria-checked') || '',
      el.getAttribute('aria-pressed') || '',
      el.getAttribute('aria-expanded') || '',
      el.getAttribute('aria-selected') || '',
      el.getAttribute('data-state') || ''
    ];
    return attrs.join('|');
  }

  const target = window.__ux_click_target__;
  window.__ux_click_target__ = null;
  const active = document.activeElement;
  const activeTag = active ? active.tagName.toLowerCase() : '';
  const activeRole = active ? (active.getAttribute('role') || '').toLowerCase() : '';
  const activeEditable =
    ['input', 'textarea', 'select'].includes(activeTag) ||
    ['textbox', 'combobox', 'searchbox', 'spinbutton'].includes(activeRole) ||
    Boolean(active && active.isContentEditable);
  const dialogs = document.querySelectorAll('[role="dialog"], [role="alertdialog"], dialog[open], [aria-modal="true"]').length;
  return {
    mutated,
    href: location.href,
    scrollY: Math.round(window.scrollY),
    dialogs,
    active: snapEl(active),
    activeEditable,
    targetSnap: snapEl(target)
  };
}
"""

TAG_SELECT_AT_POINT_JS = r"""
([cx, cy]) => {
  for (const prev of document.querySelectorAll('[data-ux-select-target="1"]')) {
    prev.removeAttribute('data-ux-select-target');
  }
  let el = document.elementFromPoint(cx, cy);
  let hops = 0;
  while (el && hops < 5) {
    if (el.tagName && el.tagName.toLowerCase() === 'select') {
      el.setAttribute('data-ux-select-target', '1');
      return true;
    }
    el = el.parentElement;
    hops++;
  }
  return false;
}
"""

UNTAG_SELECT_JS = r"""
() => {
  for (const prev of document.querySelectorAll('[data-ux-select-target="1"]')) {
    prev.removeAttribute('data-ux-select-target');
  }
}
"""

DEMO_SMELLS_JS = r"""
() => {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const overflowPx = Math.max(0, Math.round(document.documentElement.scrollWidth - vw));

  let brokenImages = 0;
  for (const img of document.querySelectorAll('img')) {
    const cs = window.getComputedStyle(img);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) < 0.05) continue;
    const r = img.getBoundingClientRect();
    if (r.bottom <= 0 || r.top >= vh || r.right <= 0 || r.left >= vw) continue;
    if (img.complete && img.naturalWidth === 0) {
      brokenImages++;
    }
  }

  let clippedControls = 0;
  for (const el of document.querySelectorAll('button, a[href], [role="tab"], [role="button"]')) {
    const cs = window.getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) < 0.05) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 12 || r.height < 12) continue;
    if (r.bottom <= 0 || r.top >= vh || r.right <= 0 || r.left >= vw) continue;
    if ((cs.overflowX === 'hidden' || cs.overflowX === 'clip') && el.scrollWidth > el.clientWidth + 6) {
      clippedControls++;
    }
  }

  let placeholderCount = 0;
  const phRegex = /\b(lorem ipsum|todo:|fixme|placeholder|coming soon|tbd)\b/i;
  if (document.body) {
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node;
    let checked = 0;
    while ((node = walker.nextNode()) && checked < 1500) {
      checked++;
      const txt = (node.textContent || '').trim();
      if (!txt || txt.length > 300) continue;
      if (!phRegex.test(txt)) continue;
      const parent = node.parentElement;
      if (!parent) continue;
      const cs = window.getComputedStyle(parent);
      if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) < 0.05) continue;
      const r = parent.getBoundingClientRect();
      if (r.width < 4 || r.height < 4) continue;
      if (r.bottom <= 0 || r.top >= vh || r.right <= 0 || r.left >= vw) continue;
      placeholderCount++;
    }
  }

  return {
    horizontal_overflow_px: overflowPx,
    broken_images: brokenImages,
    clipped_controls: clippedControls,
    placeholder_count: placeholderCount
  };
}
"""


class BrowserSession:
    def __init__(
        self,
        url: str,
        run_dir: Path,
        role: str,
        task_id: str,
        task: str,
        pass_mode: str,
        width: int,
        height: int,
        headed: bool,
        max_steps: int,
        allow_remote: bool = False,
        storage_state: str = "",
    ) -> None:
        from playwright.sync_api import sync_playwright

        validate_url(url, allow_remote=allow_remote)

        self.allow_remote = allow_remote
        self.width = width
        self.height = height
        self.run_dir = run_dir
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.max_steps = max_steps
        self.step_num = 0
        self.last_som_map: dict[int, dict[str, Any]] = {}
        self.last_modal_visible = False
        self.edited_fields: set[str] = set()
        self.started_at_ms = int(time.time() * 1000)

        self._in_flight: dict[int, float] = {}
        self._request_counter = 0
        self._pending_console_errors: list[str] = []
        self._pending_page_errors: list[str] = []
        self._pending_failed_requests: list[str] = []

        self.trace: dict[str, Any] = {
            "meta": {
                "url": url,
                "role": role,
                "task_id": task_id,
                "task": task,
                "pass_mode": pass_mode,
                "viewport": {"width": width, "height": height},
                "started_at_ms": self.started_at_ms,
                "ended_at_ms": None,
                "outcome": "in_progress",
                "outcome_notes": "",
            },
            "steps": [],
        }

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=not headed)

        context_kwargs: dict[str, Any] = {"viewport": {"width": width, "height": height}}
        if storage_state:
            state_path = Path(storage_state).expanduser().resolve()
            if not state_path.exists():
                self._browser.close()
                self._pw.stop()
                raise FileNotFoundError(f"storage_state file not found: {state_path}")
            context_kwargs["storage_state"] = str(state_path)

        self._context = self._browser.new_context(**context_kwargs)
        self.page = self._context.new_page()
        self.page.set_default_timeout(10000)
        self._attach_listeners()

        t0 = time.perf_counter()
        self.page.goto(url, wait_until="domcontentloaded")
        init_latency_ms = self._settle_after_action(t0, max_wait_ms=2500)

        # Capture an unannotated landing screenshot for the 5-second cold-start impression check.
        clean_path = self.run_dir / "step_00_clean.jpg"
        self.page.screenshot(path=str(clean_path), type="jpeg", quality=82, full_page=False)
        self.trace["meta"]["clean_screenshot"] = str(clean_path)

        snap = self._capture_som(step_index=0)
        errors = self._drain_runtime_errors()
        self.last_modal_visible = snap["modal_visible"]
        self.trace["steps"].append(
            {
                "step": 0,
                "timestamp_ms": int(time.time() * 1000),
                "action": {"type": "init", "url": url},
                "telemetry": {
                    "app_latency_ms": init_latency_ms,
                    "dead_click": False,
                    "backtrack": False,
                    "modal_visible": snap["modal_visible"],
                    "modal_opened": snap["modal_visible"],
                    "visible_blocking_words": snap["visible_blocking_words"],
                    "scroll_pct": snap["scroll_pct"],
                    "tag_count": len(snap["items"]),
                    "truncated_count": snap["truncated_count"],
                    "used_keyboard": False,
                    "char_count": 0,
                    "console_errors": errors["console_errors"],
                    "page_errors": errors["page_errors"],
                    "failed_requests": errors["failed_requests"],
                    "demo_smells": snap["demo_smells"],
                },
                "agent": {},
                "screenshot": snap["screenshot"],
                "clean_screenshot": str(clean_path),
            }
        )
        self._flush_trace()

    def _is_trackable_request(self, request: Any) -> bool:
        try:
            rtype = request.resource_type
            if rtype not in ("xhr", "fetch", "document"):
                return False
            u = request.url.lower()
            if any(hint in u for hint in STREAMING_URL_HINTS):
                return False
            return True
        except Exception:
            return False

    def _attach_listeners(self) -> None:
        def on_request(req: Any) -> None:
            if self._is_trackable_request(req):
                self._in_flight[id(req)] = time.monotonic()
                self._request_counter += 1

        def on_request_done(req: Any) -> None:
            self._in_flight.pop(id(req), None)

        def on_response(resp: Any) -> None:
            try:
                if resp.status >= 400:
                    u = redact_url(resp.url)
                    if not u.endswith("/favicon.ico"):
                        self._pending_failed_requests.append(f"{resp.status} {u}")
            except Exception:
                pass

        def on_console(msg: Any) -> None:
            try:
                if msg.type == "error":
                    self._pending_console_errors.append(str(msg.text)[:200])
            except Exception:
                pass

        def on_pageerror(err: Any) -> None:
            try:
                self._pending_page_errors.append(str(err)[:200])
            except Exception:
                pass

        self.page.on("request", on_request)
        self.page.on("requestfinished", on_request_done)
        self.page.on("requestfailed", on_request_done)
        self.page.on("response", on_response)
        self.page.on("console", on_console)
        self.page.on("pageerror", on_pageerror)

    def _drain_runtime_errors(self) -> dict[str, list[str]]:
        out = {
            "console_errors": self._pending_console_errors[:5],
            "page_errors": self._pending_page_errors[:5],
            "failed_requests": self._pending_failed_requests[:5],
        }
        self._pending_console_errors = []
        self._pending_page_errors = []
        self._pending_failed_requests = []
        return out

    def _wait_two_frames(self) -> None:
        try:
            self.page.evaluate(
                "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))"
            )
        except Exception:
            self.page.wait_for_timeout(32)

    def _settle_after_action(self, action_start_perf: float, max_wait_ms: int = 1500) -> int:
        # Flush 2 animation frames so synchronous SPA updates render without waiting on HMR/WebSockets.
        self._wait_two_frames()
        deadline = time.monotonic() + (max_wait_ms / 1000.0)
        while time.monotonic() < deadline:
            now = time.monotonic()
            # Prune long-lived requests (>2s) so polling/streaming never stalls settling.
            active_short = [rid for rid, ts in list(self._in_flight.items()) if (now - ts) < 2.0]
            if not active_short:
                break
            self.page.wait_for_timeout(40)
        self._wait_two_frames()
        return max(0, int((time.perf_counter() - action_start_perf) * 1000))

    def _capture_som(self, step_index: int) -> dict[str, Any]:
        smells = self.page.evaluate(DEMO_SMELLS_JS)
        info = self.page.evaluate(SOM_INJECT_JS)
        filename = f"step_{step_index:02d}.jpg"
        shot_path = self.run_dir / filename
        self.page.screenshot(path=str(shot_path), type="jpeg", quality=80, full_page=False)
        self.page.evaluate(SOM_REMOVE_JS)

        self.last_som_map = {item["id"]: item for item in info["items"]}
        return {
            "items": info["items"],
            "total_candidates": info["total_candidates"],
            "truncated_count": info["truncated_count"],
            "modal_visible": info["modal_visible"],
            "visible_blocking_words": info["visible_blocking_words"],
            "scroll_pct": info["scroll_pct"],
            "screenshot": str(shot_path),
            "demo_smells": smells,
        }

    def _smell_count(self, smells: dict[str, Any]) -> int:
        return (
            (1 if int(smells.get("horizontal_overflow_px", 0)) > 4 else 0)
            + int(smells.get("broken_images", 0))
            + int(smells.get("clipped_controls", 0))
            + int(smells.get("placeholder_count", 0))
        )

    def _flush_trace(self) -> None:
        tmp = self.run_dir / "trace.json.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.trace, f, indent=2)
        os.replace(tmp, self.run_dir / "trace.json")

    def current_state(self) -> dict[str, Any]:
        latest = self.trace["steps"][-1]
        tel = latest["telemetry"]
        smells = tel.get("demo_smells") or {}
        out: dict[str, Any] = {
            "ok": True,
            "step": self.step_num,
            "max_steps": self.max_steps,
            "url": self.page.url,
            "screenshot": latest["screenshot"],
            "tag_count": tel["tag_count"],
            "truncated_count": tel.get("truncated_count", 0),
            "modal_visible": tel["modal_visible"],
            "scroll_pct": tel["scroll_pct"],
            "console_errors": len(tel.get("console_errors", [])),
            "page_errors": len(tel.get("page_errors", [])),
            "failed_requests": len(tel.get("failed_requests", [])),
            "demo_smell_count": self._smell_count(smells),
            "runaway_warning": self.step_num >= max(1, self.max_steps - 5),
        }
        if self.step_num == 0 and latest.get("clean_screenshot"):
            out["clean_screenshot"] = latest["clean_screenshot"]
        return out

    def execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        action_type = payload.get("action")
        if action_type == "state":
            return self.current_state()

        if action_type == "impression":
            clarity_val = payload.get("clarity")
            clarity = float(clarity_val) if clarity_val is not None else None
            raw_friction = str(payload.get("friction", "none") or "none")
            ftags = [t.strip() for t in raw_friction.split(",") if t.strip() and t.strip().lower() != "none"]
            imp = {
                "summary": str(payload.get("summary", "")),
                "primary_cta": str(payload.get("primary_cta", "")),
                "confusing": str(payload.get("confusing", "")),
                "clarity": clarity,
                "friction_tags": ftags,
            }
            self.trace["meta"]["first_impression"] = imp
            if self.trace["steps"]:
                self.trace["steps"][0]["agent"] = {
                    "goal_state": "5-second cold-start first impression",
                    "visually_noticed": imp["primary_cta"],
                    "ambiguous": imp["confusing"],
                    "confidence": clarity,
                    "friction_tags": ftags,
                    "monologue": imp["summary"],
                }
            self._flush_trace()
            return {"ok": True, "recorded": True, "first_impression": imp}

        if action_type == "close":
            self.trace["meta"]["outcome"] = payload.get("outcome", "completed")
            self.trace["meta"]["outcome_notes"] = payload.get("notes", "")
            self.trace["meta"]["ended_at_ms"] = int(time.time() * 1000)
            self._flush_trace()
            return {
                "ok": True,
                "closed": True,
                "trace_path": str(self.run_dir / "trace.json"),
                "outcome": self.trace["meta"]["outcome"],
                "total_steps": self.step_num,
            }

        if self.step_num >= self.max_steps:
            return {
                "ok": False,
                "error": f"Reached max_steps ({self.max_steps}). Call close with outcome stuck or error.",
            }

        # Drain any background noise that occurred between steps so errors belong to this step.
        self._drain_runtime_errors()
        self.step_num += 1
        before_modal = self.last_modal_visible
        req_count_before = self._request_counter

        dead_click = False
        backtrack = False
        used_keyboard = False
        char_count = 0
        app_latency_ms = 0
        action_record: dict[str, Any] = {"type": action_type}
        click_probe_before: dict[str, Any] | None = None

        try:
            if action_type == "click":
                if payload.get("id") is not None:
                    tag_id = int(payload["id"])
                    target = self.last_som_map.get(tag_id)
                    if not target:
                        self.step_num -= 1
                        return {"ok": False, "error": f"Unknown SoM tag id {tag_id}. Inspect latest screenshot."}
                    cx, cy = target["cx"], target["cy"]
                    action_record["id"] = tag_id
                elif payload.get("x") is not None and payload.get("y") is not None:
                    cx, cy = int(payload["x"]), int(payload["y"])
                else:
                    self.step_num -= 1
                    return {"ok": False, "error": "click requires either --id or both --x and --y."}

                action_record["coords"] = [cx, cy]
                click_probe_before = self.page.evaluate(CLICK_PROBE_START_JS, [cx, cy])
                t0 = time.perf_counter()
                self.page.mouse.click(cx, cy)
                app_latency_ms = self._settle_after_action(t0)

            elif action_type == "type":
                tag_id = int(payload["id"])
                text = str(payload.get("text", ""))
                clear = bool(payload.get("clear", False))
                press_enter = bool(payload.get("enter", False))
                target = self.last_som_map.get(tag_id)
                if not target:
                    self.step_num -= 1
                    return {"ok": False, "error": f"Unknown SoM tag id {tag_id}. Inspect latest screenshot."}

                field_key = target.get("fingerprint") or f"{target['cx'] // 10}:{target['cy'] // 10}"
                if clear and field_key in self.edited_fields:
                    backtrack = True
                self.edited_fields.add(field_key)

                action_record.update(
                    {
                        "id": tag_id,
                        "coords": [target["cx"], target["cy"]],
                        "text_len": len(text),
                        "clear": clear,
                        "enter": press_enter,
                    }
                )
                char_count = len(text) + (1 if press_enter else 0)
                used_keyboard = True

                self.page.mouse.click(target["cx"], target["cy"])
                if clear:
                    mod = "Meta" if sys.platform == "darwin" else "Control"
                    self.page.keyboard.press(f"{mod}+a")
                    self.page.keyboard.press("Backspace")
                if text:
                    self.page.keyboard.type(text, delay=15)
                t0 = time.perf_counter()
                if press_enter:
                    self.page.keyboard.press("Enter")
                app_latency_ms = self._settle_after_action(t0)

            elif action_type == "select":
                tag_id = int(payload["id"])
                target = self.last_som_map.get(tag_id)
                if not target:
                    self.step_num -= 1
                    return {"ok": False, "error": f"Unknown SoM tag id {tag_id}. Inspect latest screenshot."}
                opt_val = payload.get("value")
                opt_label = payload.get("label")
                if opt_val is None and opt_label is None:
                    self.step_num -= 1
                    return {"ok": False, "error": "select requires --value or --label."}

                found = self.page.evaluate(TAG_SELECT_AT_POINT_JS, [target["cx"], target["cy"]])
                if not found:
                    self.step_num -= 1
                    return {"ok": False, "error": f"Tag id {tag_id} is not a native <select> element."}

                action_record.update(
                    {
                        "id": tag_id,
                        "coords": [target["cx"], target["cy"]],
                        "value": opt_val,
                        "label": opt_label,
                    }
                )
                t0 = time.perf_counter()
                try:
                    loc = self.page.locator('[data-ux-select-target="1"]')
                    if opt_val is not None:
                        loc.select_option(value=str(opt_val))
                    else:
                        loc.select_option(label=str(opt_label))
                finally:
                    self.page.evaluate(UNTAG_SELECT_JS)
                app_latency_ms = self._settle_after_action(t0)

            elif action_type == "hover":
                tag_id = int(payload["id"])
                target = self.last_som_map.get(tag_id)
                if not target:
                    self.step_num -= 1
                    return {"ok": False, "error": f"Unknown SoM tag id {tag_id}. Inspect latest screenshot."}
                action_record["id"] = tag_id
                action_record["coords"] = [target["cx"], target["cy"]]
                self.page.mouse.move(target["cx"], target["cy"])
                self.page.wait_for_timeout(350)
                # Render native title="..." tooltips visibly on hover (headless Chromium omits OS tooltips).
                self.page.evaluate(NATIVE_TOOLTIP_INJECT_JS, [target["cx"], target["cy"]])
                app_latency_ms = 0

            elif action_type == "key":
                combo = str(payload["combo"])
                action_record["combo"] = combo
                used_keyboard = True
                char_count = 1
                t0 = time.perf_counter()
                self.page.keyboard.press(combo)
                app_latency_ms = self._settle_after_action(t0)

            elif action_type == "scroll":
                dy = int(payload.get("dy", 500))
                action_record["dy"] = dy
                if payload.get("id") is not None:
                    tag_id = int(payload["id"])
                    target = self.last_som_map.get(tag_id)
                    if not target:
                        self.step_num -= 1
                        return {"ok": False, "error": f"Unknown SoM tag id {tag_id}. Inspect latest screenshot."}
                    action_record["id"] = tag_id
                    self.page.mouse.move(target["cx"], target["cy"])
                else:
                    self.page.mouse.move(self.width // 2, self.height // 2)
                self.page.mouse.wheel(0, dy)
                self.page.wait_for_timeout(200)
                app_latency_ms = 0

            elif action_type == "back":
                backtrack = True
                t0 = time.perf_counter()
                self.page.go_back(wait_until="domcontentloaded")
                app_latency_ms = self._settle_after_action(t0)

            elif action_type == "goto":
                dest = str(payload["url"])
                validate_url(dest, allow_remote=self.allow_remote)
                action_record["url"] = dest
                t0 = time.perf_counter()
                self.page.goto(dest, wait_until="domcontentloaded")
                app_latency_ms = self._settle_after_action(t0, max_wait_ms=2500)

            elif action_type == "wait":
                ms = min(5000, max(50, int(payload.get("ms", 800))))
                action_record["ms"] = ms
                self.page.wait_for_timeout(ms)
                app_latency_ms = 0

            else:
                self.step_num -= 1
                return {"ok": False, "error": f"Unsupported action: {action_type}"}

        except Exception as exc:
            self.step_num -= 1
            return {"ok": False, "error": f"Action {action_type} failed: {exc}"}

        errors = self._drain_runtime_errors()
        requests_triggered = self._request_counter - req_count_before

        if action_type == "click" and click_probe_before is not None:
            try:
                click_probe_after = self.page.evaluate(CLICK_PROBE_END_JS)
                focus_entered_editable = (
                    click_probe_after["active"] != click_probe_before["active"]
                    and bool(click_probe_after.get("activeEditable"))
                )
                state_changed = (
                    click_probe_after["mutated"]
                    or click_probe_after["href"] != click_probe_before["href"]
                    or click_probe_after["scrollY"] != click_probe_before["scrollY"]
                    or click_probe_after["dialogs"] != click_probe_before["dialogs"]
                    or focus_entered_editable
                    or click_probe_after["targetSnap"] != click_probe_before["targetSnap"]
                    or requests_triggered > 0
                    or bool(errors["console_errors"] or errors["page_errors"] or errors["failed_requests"])
                )
                if click_probe_before.get("targetTag") != "canvas" and not state_changed:
                    dead_click = True
            except Exception:
                # Navigation destroyed execution context, which proves the click was NOT dead.
                dead_click = False

        snap = self._capture_som(step_index=self.step_num)

        modal_opened = (not before_modal) and snap["modal_visible"]
        if before_modal and (not snap["modal_visible"]) and action_type == "key" and payload.get("combo", "").lower() == "escape":
            backtrack = True

        self.last_modal_visible = snap["modal_visible"]

        raw_friction = str(payload.get("friction", "none") or "none")
        friction_tags = [t.strip() for t in raw_friction.split(",") if t.strip() and t.strip().lower() != "none"]

        confidence_val = payload.get("confidence")
        confidence = float(confidence_val) if confidence_val is not None else None

        agent_record = {
            "goal_state": payload.get("goal", ""),
            "visually_noticed": payload.get("noticed", ""),
            "ambiguous": payload.get("ambiguous", ""),
            "confidence": confidence,
            "friction_tags": friction_tags,
            "monologue": payload.get("monologue", ""),
        }

        self.trace["steps"].append(
            {
                "step": self.step_num,
                "timestamp_ms": int(time.time() * 1000),
                "action": action_record,
                "telemetry": {
                    "app_latency_ms": app_latency_ms,
                    "dead_click": dead_click,
                    "backtrack": backtrack,
                    "modal_visible": snap["modal_visible"],
                    "modal_opened": modal_opened,
                    "visible_blocking_words": snap["visible_blocking_words"],
                    "scroll_pct": snap["scroll_pct"],
                    "tag_count": len(snap["items"]),
                    "truncated_count": snap["truncated_count"],
                    "used_keyboard": used_keyboard,
                    "char_count": char_count,
                    "requests_triggered": requests_triggered,
                    "console_errors": errors["console_errors"],
                    "page_errors": errors["page_errors"],
                    "failed_requests": errors["failed_requests"],
                    "demo_smells": snap["demo_smells"],
                },
                "agent": agent_record,
                "screenshot": snap["screenshot"],
            }
        )
        self._flush_trace()

        return {
            "ok": True,
            "step": self.step_num,
            "max_steps": self.max_steps,
            "url": self.page.url,
            "screenshot": snap["screenshot"],
            "tag_count": len(snap["items"]),
            "truncated_count": snap["truncated_count"],
            "dead_click": dead_click,
            "backtrack": backtrack,
            "modal_visible": snap["modal_visible"],
            "modal_opened": modal_opened,
            "scroll_pct": snap["scroll_pct"],
            "app_latency_ms": app_latency_ms,
            "console_errors": len(errors["console_errors"]),
            "page_errors": len(errors["page_errors"]),
            "failed_requests": len(errors["failed_requests"]),
            "demo_smell_count": self._smell_count(snap["demo_smells"]),
            "runaway_warning": self.step_num >= max(1, self.max_steps - 5),
        }

    def shutdown(self) -> None:
        try:
            self._context.close()
            self._browser.close()
            self._pw.stop()
        except Exception:
            pass


class ControlServer(HTTPServer):
    def __init__(self, server_address: tuple[str, int], session: BrowserSession, auth_token: str) -> None:
        super().__init__(server_address, RequestHandler)
        self.session = session
        self.auth_token = auth_token
        self.should_stop = False
        self.last_activity = time.monotonic()
        self.timeout = 1.0


class RequestHandler(BaseHTTPRequestHandler):
    server: ControlServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        # Reject cross-origin browser requests and unauthenticated local callers.
        if self.headers.get("Origin"):
            self._send_json(403, {"ok": False, "error": "Cross-origin requests are forbidden."})
            return

        token = self.headers.get("X-UX-Token", "")
        if not secrets.compare_digest(token, self.server.auth_token):
            self._send_json(403, {"ok": False, "error": "Invalid or missing X-UX-Token."})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"ok": False, "error": "Invalid Content-Length."})
            return

        if length < 0 or length > MAX_BODY_BYTES:
            self._send_json(413, {"ok": False, "error": f"Request body exceeds {MAX_BODY_BYTES} bytes."})
            return

        body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            self._send_json(400, {"ok": False, "error": "Invalid JSON body"})
            return

        self.server.last_activity = time.monotonic()
        result = self.server.session.execute(payload)
        self._send_json(200, result)
        if result.get("closed"):
            self.server.should_stop = True

    def _send_json(self, status: int, data: dict[str, Any]) -> None:
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def run_serve(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    meta_file = run_dir / "server.json"

    if meta_file.exists():
        try:
            existing = json.loads(meta_file.read_text(encoding="utf-8"))
            old_pid = int(existing.get("pid", 0))
            if is_pid_alive(old_pid):
                print(json.dumps({"ok": False, "error": f"Active server (pid {old_pid}) already running for {run_dir}"}))
                return 1
        except Exception:
            pass
        meta_file.unlink(missing_ok=True)

    preset_w, preset_h = VIEWPORT_PRESETS.get(args.viewport_preset, (1280, 800))
    width = args.width if args.width is not None else preset_w
    height = args.height if args.height is not None else preset_h

    try:
        session = BrowserSession(
            url=args.url,
            run_dir=run_dir,
            role=args.role,
            task_id=args.task_id,
            task=args.task,
            pass_mode=args.pass_mode,
            width=width,
            height=height,
            headed=args.headed,
            max_steps=args.max_steps,
            allow_remote=args.allow_remote,
            storage_state=args.storage_state,
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1

    auth_token = secrets.token_hex(16)
    server = ControlServer(("127.0.0.1", args.port), session, auth_token=auth_token)
    actual_port = server.server_address[1]

    tmp_meta = run_dir / "server.json.tmp"
    with open(tmp_meta, "w", encoding="utf-8") as f:
        json.dump(
            {"host": "127.0.0.1", "port": actual_port, "pid": os.getpid(), "token": auth_token},
            f,
            indent=2,
        )
    os.chmod(tmp_meta, 0o600)
    os.replace(tmp_meta, meta_file)

    def _handle_stop(signum: int, _frame: Any) -> None:
        server.should_stop = True

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    print(json.dumps({"ok": True, "serving": True, "port": actual_port, "run_dir": str(run_dir)}))
    sys.stdout.flush()

    idle_timeout = max(0, int(args.idle_timeout))
    try:
        while not server.should_stop:
            server.handle_request()
            if idle_timeout > 0 and (time.monotonic() - server.last_activity) > idle_timeout:
                if session.trace["meta"]["outcome"] == "in_progress":
                    session.trace["meta"]["outcome"] = "error"
                    session.trace["meta"]["outcome_notes"] = f"Server auto-closed after {idle_timeout}s idle timeout."
                    session.trace["meta"]["ended_at_ms"] = int(time.time() * 1000)
                    session._flush_trace()
                break
    finally:
        server.server_close()
        session.shutdown()
        meta_file.unlink(missing_ok=True)
    return 0


def run_cmd(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    meta_file = run_dir / "server.json"

    payload: dict[str, Any] = {
        "action": args.action,
        "goal": getattr(args, "goal", ""),
        "noticed": getattr(args, "noticed", ""),
        "ambiguous": getattr(args, "ambiguous", ""),
        "confidence": getattr(args, "confidence", None),
        "friction": getattr(args, "friction", "none"),
        "monologue": getattr(args, "monologue", ""),
    }

    for field in (
        "id", "x", "y", "text", "clear", "enter", "value", "label", "combo",
        "dy", "url", "ms", "outcome", "notes", "summary", "primary_cta", "confusing", "clarity",
    ):
        if hasattr(args, field):
            val = getattr(args, field)
            if val is not None:
                payload[field] = val

    deadline = time.time() + 12.0
    last_error = f"No active server found in {run_dir}"

    while time.time() < deadline:
        if not meta_file.exists():
            time.sleep(0.15)
            continue

        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            time.sleep(0.15)
            continue

        pid = int(meta.get("pid", 0))
        if pid and not is_pid_alive(pid):
            last_error = f"Server process (pid {pid}) in {run_dir} is no longer running."
            time.sleep(0.15)
            continue

        headers = {"Content-Type": "application/json"}
        if meta.get("token"):
            headers["X-UX-Token"] = str(meta["token"])

        req = urllib.request.Request(
            f"http://{meta['host']}:{meta['port']}/",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                out = resp.read().decode("utf-8")
                print(out)
                parsed = json.loads(out)
                return 0 if parsed.get("ok") else 1
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            print(err_body or json.dumps({"ok": False, "error": f"HTTP {exc.code}: {exc.reason}"}))
            return 1
        except urllib.error.URLError as exc:
            last_error = f"Server request failed: {exc}"
            time.sleep(0.2)

    print(json.dumps({"ok": False, "error": last_error}))
    return 1


def add_agent_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--goal", default="", help="Immediate step goal")
    parser.add_argument("--noticed", default="", help="Key visual elements noticed on screen")
    parser.add_argument("--ambiguous", default="", help="Anything unclear, hidden, or ambiguous")
    parser.add_argument("--confidence", type=float, default=None, help="Confidence in [0.0, 1.0]")
    parser.add_argument("--friction", default="none", help="Comma-separated friction tags")
    parser.add_argument("--monologue", default="", help="Short first-person thought trace")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Viewport-only SoM Playwright harness for localhost UX testing.")
    sub = parser.add_subparsers(dest="mode", required=True)

    p_serve = sub.add_parser("serve", help="Start a persistent Playwright session for one test pass.")
    p_serve.add_argument("--url", required=True, help="Localhost URL to open")
    p_serve.add_argument("--run-dir", required=True, help="Directory for screenshots and trace.json")
    p_serve.add_argument("--role", required=True, help="Role identifier (e.g., shared, trader, pm, admin)")
    p_serve.add_argument("--task-id", default="task_1", help="Short task identifier")
    p_serve.add_argument("--task", required=True, help="Human-readable task description")
    p_serve.add_argument("--pass-mode", choices=["careful", "skim"], required=True)
    p_serve.add_argument(
        "--viewport-preset",
        choices=list(VIEWPORT_PRESETS.keys()),
        default="desktop",
        help="Viewport preset (desktop=1280x800, laptop=1280x720, tablet=1024x768, mobile=390x844)",
    )
    p_serve.add_argument("--width", type=int, default=None, help="Explicit viewport width override")
    p_serve.add_argument("--height", type=int, default=None, help="Explicit viewport height override")
    p_serve.add_argument("--port", type=int, default=0, help="Control port (0 auto-selects free port)")
    p_serve.add_argument("--max-steps", type=int, default=25, help="Runaway step guard")
    p_serve.add_argument("--idle-timeout", type=int, default=600, help="Auto-shutdown after N idle seconds (0 disables)")
    p_serve.add_argument("--storage-state", default="", help="Optional Playwright storage_state JSON path for pre-auth")
    p_serve.add_argument("--allow-remote", action="store_true", help="Allow non-localhost http(s) URLs")
    p_serve.add_argument("--headed", action="store_true", help="Show Chromium window")

    p_cmd = sub.add_parser("cmd", help="Send a command to an active browser session.")
    p_cmd.add_argument("--run-dir", required=True, help="Run directory passed to serve")
    act = p_cmd.add_subparsers(dest="action", required=True)

    act.add_parser("state", help="Return latest screenshot path and viewport metadata")

    p_imp = act.add_parser("impression", help="Log 5-second cold-start impression from step_00_clean.jpg (no step cost)")
    p_imp.add_argument("--summary", required=True, help="What this persona thinks the app/screen does")
    p_imp.add_argument("--primary-cta", default="", help="Where this persona would look/click first")
    p_imp.add_argument("--confusing", default="", help="Anything unclear, cluttered, or jargony above the fold")
    p_imp.add_argument("--clarity", type=float, default=None, help="First-impression clarity score in [0.0, 1.0]")
    p_imp.add_argument("--friction", default="none", help="Comma-separated friction tags")

    p_click = act.add_parser("click", help="Click center of a numbered SoM tag or fallback (x, y) viewport coordinates")
    p_click.add_argument("--id", type=int, default=None)
    p_click.add_argument("--x", type=int, default=None)
    p_click.add_argument("--y", type=int, default=None)
    add_agent_flags(p_click)

    p_type = act.add_parser("type", help="Focus a numbered SoM tag and type text")
    p_type.add_argument("--id", type=int, required=True)
    p_type.add_argument("--text", required=True)
    p_type.add_argument("--clear", action="store_true")
    p_type.add_argument("--enter", action="store_true")
    add_agent_flags(p_type)

    p_select = act.add_parser("select", help="Choose an option from a native <select> element by value or label")
    p_select.add_argument("--id", type=int, required=True)
    p_select.add_argument("--value", default=None)
    p_select.add_argument("--label", default=None)
    add_agent_flags(p_select)

    p_hover = act.add_parser("hover", help="Hover over a numbered SoM tag to reveal visual/native tooltips")
    p_hover.add_argument("--id", type=int, required=True)
    add_agent_flags(p_hover)

    p_key = act.add_parser("key", help="Press a keyboard key or shortcut (for example Enter, Escape, Control+k)")
    p_key.add_argument("--combo", required=True)
    add_agent_flags(p_key)

    p_scroll = act.add_parser("scroll", help="Scroll viewport or a specific container vertically by dy pixels")
    p_scroll.add_argument("--dy", type=int, default=500)
    p_scroll.add_argument("--id", type=int, default=None, help="Optional SoM tag inside scrollable container")
    add_agent_flags(p_scroll)

    p_back = act.add_parser("back", help="Navigate browser back")
    add_agent_flags(p_back)

    p_goto = act.add_parser("goto", help="Navigate to a localhost URL")
    p_goto.add_argument("--url", required=True)
    add_agent_flags(p_goto)

    p_wait = act.add_parser("wait", help="Wait for UI updates")
    p_wait.add_argument("--ms", type=int, default=800)
    add_agent_flags(p_wait)

    p_close = act.add_parser("close", help="Record outcome and close session")
    p_close.add_argument("--outcome", choices=["completed", "wrong_state", "stuck", "error"], required=True)
    p_close.add_argument("--notes", default="")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.mode == "serve":
        return run_serve(args)
    return run_cmd(args)


if __name__ == "__main__":
    raise SystemExit(main())
