# localhost-ux-tester

Post-demo, persona-driven UI/UX usability testing skill for live `localhost` web apps—with zero external API keys.

## What It Does

1. **Starts with your app's real end-user personas:** Asks in plain language who uses the app and auto-calibrates qualitative Persona Cards + 3-axis role priors (`speed_urgency`, `verification_need`, `incumbent_rigidity`) without requiring hand-tuned math.
2. **Eliminates "Creator's Curse":** Dispatches source-code-blind tester subagents running **Skim-first** and **Careful** passes strictly from Playwright viewport-only Set-of-Mark (SoM) screenshots (`scripts/som_browser.py`).
3. **Captures cold-start clarity, visual demo smells & runtime errors:**
   - Clean landing frame (`step_00_clean.jpg`) + `impression` command for 5-second cold-start comprehension.
   - Objective visual "demo smells": horizontal overflow, broken images, clipped buttons/tabs, and visible `TODO`/`Lorem ipsum`/`Coming soon` placeholders.
   - Live browser `console.error`, uncaught `pageerror`, and `4xx`/`5xx` network failure capture.
   - Accurate post-action settle latency (immune to Vite/Next.js HMR & WebSocket `networkidle` stalls) and live-ticker-safe dead-click detection.
   - Viewport presets (`desktop`, `laptop`, `tablet`, `mobile`), open Shadow DOM support, native `<select>` support, native `title` tooltip rendering on `hover`, and `--storage-state` pre-auth.
4. **Closes the Demo → Fix → Re-Test loop (`scripts/score_traces.py`):**
   - Outputs an explicit **`PASS` / `NEEDS_POLISH` / `BLOCKED`** usability gate.
   - Supports `--baseline prev/report.json` regression diffs (`BLOCKED → PASS`, `IMPROVED`, `REGRESSED`).
   - Generates a self-contained side-by-side **HTML visual storyboard** (`--out-html`, optional `--embed-images`) alongside Markdown and JSON reports.

## Prerequisites

- Python 3.10+
- Playwright with Chromium installed:

```bash
pip install playwright
playwright install chromium
```

Zero external API keys or additional Python packages are required (`score_traces.py` uses only the Python standard library).

## Install as a Global Antigravity Skill

Clone directly into `~/.gemini/config/skills/localhost-ux-tester`:

```bash
git clone https://github.com/acombs/ux-tester-skill.git ~/.gemini/config/skills/localhost-ux-tester
```

## Quick CLI Usage

Start a persistent browser pass:

```bash
python3 scripts/som_browser.py serve \
  --url "http://localhost:3000" \
  --run-dir "./ux_audit/first_time_user_skim" \
  --role "first_time_user" \
  --task-id "primary_happy_path" \
  --task "Complete onboarding and create a first project" \
  --pass-mode "skim" \
  --viewport-preset "desktop"
```

Inspect landing state, log 5-second cold-start impression, drive via SoM tags, and close:

```bash
python3 scripts/som_browser.py cmd --run-dir "./ux_audit/first_time_user_skim" state
python3 scripts/som_browser.py cmd --run-dir "./ux_audit/first_time_user_skim" impression \
  --summary "Clear onboarding screen" --primary-cta "Get Started" --clarity 0.85
python3 scripts/som_browser.py cmd --run-dir "./ux_audit/first_time_user_skim" click --id 1 --confidence 0.9
python3 scripts/som_browser.py cmd --run-dir "./ux_audit/first_time_user_skim" close --outcome completed --notes "Verified project created"
```

Score traces, evaluate the usability gate, and build the HTML visual storyboard:

```bash
python3 scripts/score_traces.py \
  --traces-dir "./ux_audit" \
  --config "./ux_audit/spec.json" \
  --out-json "./ux_audit/report.json" \
  --out-md "./ux_audit/report.md" \
  --out-html "./ux_audit/report.html"
```

Re-run after fixes to compute a regression diff:

```bash
python3 scripts/score_traces.py \
  --traces-dir "./ux_audit_v2" \
  --config "./ux_audit/spec.json" \
  --baseline "./ux_audit/report.json" \
  --out-json "./ux_audit_v2/report.json" \
  --out-md "./ux_audit_v2/report.md" \
  --out-html "./ux_audit_v2/report.html"
```

## Running Tests

```bash
python3 tests/test_skill.py
```

## Repository Structure

```text
.
├── SKILL.md                             # Main skill instructions and blind-tester workflow
├── references/
│   ├── spec_template.json               # Domain-agnostic persona & task spec template
│   └── persona_archetypes.json          # Calibration archetypes for plain-English personas
├── scripts/
│   ├── som_browser.py                   # Authenticated localhost SoM Playwright harness
│   └── score_traces.py                  # Telemetry scorer, usability gate, diff & HTML storyboard
└── tests/
    └── test_skill.py                    # Unit + live Playwright end-to-end verification suite
```
