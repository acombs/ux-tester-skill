---
name: localhost-ux-tester
description: Post-demo, persona-driven UI/UX usability testing against a live localhost web app. Asks for the app's end-user personas, dispatches source-code-blind Skim and Careful subagent testers using Playwright viewport-only Set-of-Mark (SoM) screenshots, checks 5-second cold-start clarity and visual demo smells, and outputs a Pass/Polish/Block usability gate, regression diff, and visual HTML storyboard with zero external API keys. Use after building a demo or whenever the user wants to test a localhost web app's usability by role or persona.
---

# localhost-ux-tester

Post-demo usability testing for web apps running on `localhost`. Elicits the app's real end-user personas from the user, dispatches source-code-blind testers (paired Skim + Careful passes with a 5-second cold-start check), detects visual "demo smells" and runtime console/HTTP errors, and produces a **PASS / NEEDS_POLISH / BLOCKED** usability gate, regression diff, and side-by-side HTML visual storyboard—with zero external API keys.

> **Why this harness instead of a generic browser agent?** `som_browser.py` intentionally withholds raw DOM text and unhovered tooltips, captures both a clean landing frame (`step_00_clean.jpg`) and numbered Set-of-Mark (SoM) viewport screenshots, and records KLM-GOMS, dead-click, demo-smell, and runtime-error telemetry into `trace.json`.

## Skill Paths

Resolve all script and template paths from this skill's installation directory (for a global install, `~/.gemini/config/skills/localhost-ux-tester`):

- Harness: `~/.gemini/config/skills/localhost-ux-tester/scripts/som_browser.py`
- Scorer & Storyboard: `~/.gemini/config/skills/localhost-ux-tester/scripts/score_traces.py`
- Spec template: `~/.gemini/config/skills/localhost-ux-tester/references/spec_template.json`
- Persona calibration packs: `~/.gemini/config/skills/localhost-ux-tester/references/persona_archetypes.json`

## When to Use

- Right after building a demo or prototype to verify that real usability is there before sharing or shipping.
- Whenever the user wants to evaluate a localhost web app (`http://localhost:3000`, `http://127.0.0.1:8080`, etc.) through the eyes of specific end-user personas.
- After fixing UX defects, to re-run with `--baseline` and prove measurable improvement without regressions.

## Prerequisites

- A running local web app reachable on `localhost` / `127.0.0.1`.
- Python 3.10+ with Playwright installed (`pip install playwright && playwright install chromium`). Verify before starting with `python3 -c "import playwright"`.
- Zero external API keys. Testers inspect screenshots directly via `read_file`, and scoring/HTML generation uses only Python's standard library.
- **Sandbox note:** `som_browser.py` binds an authenticated `127.0.0.1` control server and connects Chromium to `localhost`, so `serve` and `cmd` require loopback network access (`BypassSandbox: true` if sandbox blocks localhost).

## Workflow

### Step 1: Ask for End-User Personas & Confirm the Test Plan

**Always start by grounding the audit in the user's real end-user personas**—never assume generic or finance-specific roles unless the user asks for them.

1. **Ask the user** (unless they already gave them in the prompt):
   - **End-user personas (2 to 4, in plain language):** Who actually uses this app? (e.g., *"first-time patient booking on a phone"*, *"busy ops manager triaging queues on a laptop"*, *"skeptical finance admin auditing invoices"*).
   - **Target localhost URL** (and whether login / `--storage-state` or seed data is needed).
   - **Any must-test flows or viewports** (`desktop`, `laptop`, `tablet`, `mobile`).
2. **Translate plain-language personas into `./ux_audit/spec.json`** (copied from `references/spec_template.json`):
   - Give each persona a qualitative **Persona Card** (`summary`, `primary_question`, `jargon_tolerance`, `expectations`, `dealbreakers`, `viewport_preset`).
   - Auto-derive the 3-axis weights (`speed_urgency`, `verification_need`, `incumbent_rigidity`, `stress`) from `references/persona_archetypes.json`—**never ask the user to supply Gaussian numbers**.
3. **Propose a concise test suite** and get a quick thumbs-up before launching:
   - **5-second cold-start check** (`step_00_clean.jpg` via `impression`) on every persona's entry screen.
   - **1 primary happy-path task** per persona with an exact, visually verifiable `expected_end_state`.
   - **1 realistic mistake/recovery probe** (e.g., submitting invalid/empty input, cancelling mid-flow, editing a prior value, or checking a smaller viewport).
   - *Efficiency tip:* If multiple personas share the exact same task and viewport and you want a fast smoke pass first, you can run one `--role "shared"` Skim+Careful pair and let `score_traces.py` project across all personas in `spec.json`. For full post-demo validation, run distinct persona subagents so each persona's mental model, jargon tolerance, and viewport are genuinely tested!

### Step 2: Run Source-Code-Blind Persona Subagents (Skim-First)

**CRITICAL — Kill "Creator's Curse" & Context Contamination:**
If this conversation just built the demo (or has read its frontend code), **do NOT run the browser passes directly in this conversation if subagents are available.** Delegate each pass to a **fresh, source-code-blind subagent** via `invoke_subagent` (you can run multiple personas/passes in parallel—each gets its own `--run-dir` and auto-selected port!).

If subagents are unavailable, run **`skim` strictly BEFORE `careful`** in the main conversation.

#### Blind Tester Subagent Brief Template

Give each tester subagent **ONLY**:
- Target localhost URL, `--run-dir`, `--role`, `--task-id`, `--pass-mode` (`skim` or `careful`), `--viewport-preset`
- The persona's **Persona Card** (`summary`, `primary_question`, `jargon_tolerance`, `expectations`, `dealbreakers`)
- The **user task** and **verifiable expected end state**
- The `som_browser.py` commands below
- **Explicit prohibition:** *"Do NOT read workspace source code, HTML, or CSS. Act strictly from screenshots returned by `som_browser.py`."*

#### Pass Definitions

- **Skim pass (`skim`):** Simulate a rushed user acting on first visual scan. First inspect `step_00_clean.jpg` and call `impression`. Then act on salient visual cues (headings, button color/size, layout). Do **not** hover to discover hidden tooltips. Do **not** read prose blocks longer than one short sentence. Run to completion (do not hard-abort early) so downstream bugs remain visible.
- **Careful pass (`careful`):** Explore methodically from the persona's perspective, log `impression` on `step_00_clean.jpg`, read visible labels and modals, hover unclear controls to check custom or native `title` tooltips, and verify state before final confirmation.

#### Running a Session

1. Start the persistent Playwright server as a **background daemon** (`IsDaemon: true`, `WaitMsBeforeAsync: 500` — do **not** append shell `&`):

```bash
python3 ~/.gemini/config/skills/localhost-ux-tester/scripts/som_browser.py serve \
  --url "http://localhost:3000" \
  --run-dir "./ux_audit/first_time_user_skim" \
  --role "first_time_user" \
  --task-id "primary_happy_path" \
  --task "Create and submit a new project brief" \
  --pass-mode "skim" \
  --viewport-preset "desktop"
```

Optional `serve` flags: `--viewport-preset <desktop|laptop|tablet|mobile>` (or explicit `--width`/`--height`), `--storage-state <path>`, `--max-steps <N>` (default `25`), `--idle-timeout <sec>` (default `600`), `--headed`, `--allow-remote`.

2. Fetch initial state (`state` returns both `clean_screenshot` `step_00_clean.jpg` and SoM `screenshot` `step_00.jpg`):

```bash
python3 ~/.gemini/config/skills/localhost-ux-tester/scripts/som_browser.py cmd --run-dir "./ux_audit/first_time_user_skim" state
```

3. **5-Second Cold-Start Check:** Inspect `step_00_clean.jpg` (no red boxes!) with `read_file`, then log the persona's honest first impression (zero step cost):

```bash
python3 ~/.gemini/config/skills/localhost-ux-tester/scripts/som_browser.py cmd --run-dir "./ux_audit/first_time_user_skim" impression \
  --summary "Looks like a project tracker, though the main CTA is buried in the top-right." \
  --primary-cta "Blue '+ New' button in header" \
  --confusing "Unlabeled lightning icon and 'SLA Tier' acronym in the left sidebar" \
  --clarity 0.55 \
  --friction "jargon,missing_cue"
```

4. Now inspect `step_00.jpg` (SoM overlay) and drive the flow strictly via numbered tags, attaching telemetry on every step:

```bash
python3 ~/.gemini/config/skills/localhost-ux-tester/scripts/som_browser.py cmd --run-dir "./ux_audit/first_time_user_skim" click \
  --id 7 \
  --goal "Open new project form" \
  --noticed "Header '+ New' button [7], empty table in center" \
  --ambiguous "Unsure whether '+ New' creates a project or a team" \
  --confidence 0.65 \
  --friction "none" \
  --monologue "Clicking '+ New' since it's the brightest button above the fold."
```

#### Command Reference (`cmd --run-dir <dir> <action> ...`)

All interactive actions accept `--goal`, `--noticed`, `--ambiguous`, `--confidence <0..1>`, `--friction <csv>`, `--monologue`:

- `state` — Returns latest `screenshot` (and `clean_screenshot` at step 0), URL, `tag_count`, `truncated_count`, `modal_visible`, `scroll_pct`, `demo_smell_count`, and runtime error counts.
- `impression --summary "<str>" [--primary-cta "<str>"] [--confusing "<str>"] [--clarity <0..1>] [--friction <csv>]` — Records step-0 cold-start comprehension without incrementing step count.
- `click --id <N>` (or fallback `click --x <px> --y <px>` for `<canvas>` or truncated elements) — Clicks target and evaluates dead-click telemetry.
- `type --id <N> --text "<str>" [--clear] [--enter]` — Clicks field, optionally selects-all + deletes, types text, optionally presses Enter.
- `select --id <N> (--value "<v>" | --label "<text>")` — Chooses an option from a native `<select>` dropdown.
- `hover --id <N>` — Hovers over tag for 350ms and renders native `title="..."` tooltips visibly in headless Chromium.
- `key --combo "<combo>"` — Presses keyboard key or shortcut (e.g., `Enter`, `Escape`, `Control+k`, `Meta+k`).
- `scroll --dy <px> [--id <N>]` — Scrolls viewport center (or the specific scrollable container at `--id <N>`) vertically by `dy` pixels.
- `back` — Browser Back (recorded as a backtrack).
- `goto --url "<localhost-url>"` — Navigate to another localhost URL.
- `wait --ms <50..5000>` — Explicit wait for async UI transitions.
- `close --outcome <completed|wrong_state|stuck|error> --notes "<summary>"` — Records final outcome, writes `trace.json`, and shuts down Chromium cleanly.

Valid `--friction` tags (comma-separated): `none`, `unit_ambiguity`, `missing_cue`, `hidden_control`, `unexpected_default`, `jargon`, `clutter`, `slow_response`, `broken_state`.

Valid `--outcome` values: `completed`, `wrong_state`, `stuck`, `error`. Use `wrong_state` whenever the UI technically succeeded but violated the task goal.

### Step 3: Score, Usability Gate, Diff & Visual Storyboard

After all passes complete, run the scorer to produce JSON, Markdown, and a side-by-side visual HTML storyboard:

```bash
python3 ~/.gemini/config/skills/localhost-ux-tester/scripts/score_traces.py \
  --traces-dir "./ux_audit" \
  --config "./ux_audit/spec.json" \
  --samples 500 \
  --out-json "./ux_audit/report.json" \
  --out-md "./ux_audit/report.md" \
  --out-html "./ux_audit/report.html"
```

Useful flags:
- `--baseline ./ux_audit_v1/report.json` — Computes a **Before → After Regression Diff** (`IMPROVED`, `REGRESSED`, `UNCHANGED`) across personas and gate verdicts after fixing issues.
- `--embed-images` — Base64-embeds screenshots directly into `report.html` for single-file sharing.
- `--evaluate-all-roles` — Projects traces across every persona in `spec.json` (also automatic when `--role "shared"`).

Usability Gate rules:
- **BLOCKED:** Any `both_failed`, `outcome_divergence`, `careful_regression`, `wrong_state`, `stuck`, `error`, `runtime_errors` (console/page/HTTP `4xx`/`5xx`), or `silent_error_risk >= 40%`.
- **NEEDS_POLISH:** No blockers, but has `hidden_cue_bypassed`, `demo_smells` (horizontal overflow, broken images, clipped buttons, placeholder text), `poor_first_impression` (`clarity < 0.60`), `dead_clicks > 0`, or `mean_friction >= 3.0`.
- **PASS:** Clean completion across personas with zero blockers, zero dead clicks, zero demo smells, and low friction.

### Step 4: Deliver Usability Verdict & Close the Fix → Re-Test Loop

Read `./ux_audit/report.md` and `./ux_audit/report.json`, then present a crisp diagnostic report:

1. **Usability Gate Verdict (`PASS` / `NEEDS_POLISH` / `BLOCKED`)** + clickable link to `./ux_audit/report.html` (and regression diff table if `--baseline` was used).
2. **Persona Scorecard:** Per-persona outcomes, 5-second cold-start clarity, KLM human time, dead clicks, demo smells, runtime errors, and heuristic friction/error indices.
3. **Priority Defects (Cold-Start, Divergence Traps, Demo Smells & Runtime Errors):** Exact persona, step ID, screenshot path, and what went wrong.
4. **Ranked Fix List:** Concrete frontend changes ordered by severity and persona impact, each citing at least one step ID and screenshot path.
5. **Close the loop:** If the gate is `BLOCKED` or `NEEDS_POLISH`, offer to fix the top usability defects in the demo and re-run into `./ux_audit_v2` with `--baseline ./ux_audit/report.json` to verify the gate flips to `PASS` with zero regressions.

## Gotchas

- **Never read raw HTML or source code during a pass.** Keep tester subagents strictly blind to implementation files so they experience the demo like real end users.
- **Check `truncated_count` on dense screens.** SoM caps at 150 tags (prioritizing active modals first). If `truncated_count > 0`, scroll closer to your target or use `click --x <px> --y <px>`.
- **Fight carefulness bias during Skim passes.** Commit to acting on salient visual cues (color, size, position, headings) and ignore muted footnotes or unhovered icons.
- **Keep vision context lean.** Only keep the previous and current screenshots in working focus rather than re-reading every historical frame.
- **Always call `close`.** Cleanly shuts down headless Chromium and deletes `server.json` (`SIGTERM` and `--idle-timeout` also protect against leaks).
- **Validate the end state honestly.** A green "Success" toast does not equal `--outcome completed` if defaults silently produced the wrong result.
