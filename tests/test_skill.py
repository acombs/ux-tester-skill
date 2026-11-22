#!/usr/bin/env python3
"""Unit and live Playwright end-to-end verification suite for localhost-ux-tester."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import score_traces as st
import som_browser as sb


def test_url_validation() -> None:
    sb.validate_url("http://localhost:3000")
    sb.validate_url("http://127.0.0.1:8080/app")
    sb.validate_url("http://sub.localhost:5173")
    sb.validate_url("https://example.com", allow_remote=True)

    for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://example.com", "ftp://localhost/a"):
        try:
            sb.validate_url(bad)
            raise AssertionError(f"Expected ValueError for {bad}")
        except ValueError:
            pass
    print("[PASS] URL validation & localhost enforcement")


def test_scorer_math_gate_diff_and_html() -> None:
    spec = json.loads((SKILL_DIR / "references/spec_template.json").read_text(encoding="utf-8"))
    archetypes = json.loads((SKILL_DIR / "references/persona_archetypes.json").read_text(encoding="utf-8"))
    assert "personas" in spec and len(spec["personas"]) >= 2
    assert len(archetypes["archetypes"]) >= 5
    personas = spec["personas"]

    # 1. Both passes hit wrong_state -> silent_error_risk=0.90, BLOCKED gate, non-empty screenshot
    both_bad_careful = {
        "meta": {"task_id": "t1", "role": "risk_manager", "pass_mode": "careful", "outcome": "wrong_state", "outcome_notes": "Submitted lots", "started_at_ms": 100},
        "steps": [
            {"step": 0, "action": {"type": "init"}, "telemetry": {"app_latency_ms": 50, "modal_visible": True, "modal_opened": True, "visible_blocking_words": 50}, "agent": {}, "screenshot": "/tmp/c0.jpg"},
            {"step": 1, "action": {"type": "click"}, "telemetry": {"app_latency_ms": 40}, "agent": {"confidence": 0.95, "friction_tags": []}, "screenshot": "/tmp/c1.jpg"},
        ],
    }
    both_bad_skim = {
        "meta": {"task_id": "t1", "role": "risk_manager", "pass_mode": "skim", "outcome": "wrong_state", "outcome_notes": "Submitted lots", "started_at_ms": 101},
        "steps": [
            {"step": 0, "action": {"type": "init"}, "telemetry": {"app_latency_ms": 50}, "agent": {}, "screenshot": "/tmp/s0.jpg"},
            {"step": 1, "action": {"type": "click"}, "telemetry": {"app_latency_ms": 40}, "agent": {"confidence": 0.95, "friction_tags": []}, "screenshot": "/tmp/s1.jpg"},
        ],
    }
    mc = st.extract_trace_metrics(both_bad_careful)
    ms = st.extract_trace_metrics(both_bad_skim)
    assert mc["blocking_modals"] == 1 and mc["blocking_words"] == 50

    res = st.score_role_task("t1", "risk_manager", mc, ms, st.resolve_role_prior("risk_manager", personas), samples=200, rng=__import__("random").Random(42))
    assert res["silent_error_risk"] == 0.9
    assert any(t["type"] == "both_failed" and t["skim_screenshot"] == "/tmp/s1.jpg" for t in res["traps"])
    gate_bad = st.compute_gate_verdict([res])
    assert gate_bad["status"] == "BLOCKED", f"Expected BLOCKED gate, got {gate_bad}"
    print("[PASS] Both-wrong_state silent_error_risk=0.90, BLOCKED gate, init modal counted")

    # 2. Clean pass -> PASS gate, 0.0 silent_error_risk, no wait double-count, no tautological tension
    clean_trace = {
        "meta": {
            "task_id": "clean",
            "role": "shared",
            "pass_mode": "skim",
            "outcome": "completed",
            "outcome_notes": "All good <script>alert(1)</script>",
            "started_at_ms": 200,
            "clean_screenshot": "/tmp/cl0_clean.jpg",
            "first_impression": {"summary": "Clear dashboard", "primary_cta": "Start", "confusing": "", "clarity": 0.85, "friction_tags": []},
        },
        "steps": [
            {"step": 0, "action": {"type": "init"}, "telemetry": {"app_latency_ms": 40}, "agent": {}, "screenshot": "/tmp/cl0.jpg"},
            {"step": 1, "action": {"type": "click"}, "telemetry": {"app_latency_ms": 30}, "agent": {"confidence": 0.75, "friction_tags": [], "monologue": "Clicked <b>Start</b>"}, "screenshot": "/tmp/cl1.jpg"},
            {"step": 2, "action": {"type": "wait", "ms": 2000}, "telemetry": {"app_latency_ms": 2000}, "agent": {"confidence": 0.9, "friction_tags": []}, "screenshot": "/tmp/cl2.jpg"},
        ],
    }
    m_clean = st.extract_trace_metrics(clean_trace)
    assert abs(m_clean["est_human_sec"] - 3.97) < 0.05

    clean_results = [
        st.score_role_task("clean", rn, m_clean, m_clean, st.resolve_role_prior(rn, personas), samples=200, rng=__import__("random").Random(42))
        for rn in personas.keys()
    ]
    assert all(r["silent_error_risk"] == 0.0 for r in clean_results)
    assert st.compute_cross_role_tensions(clean_results) == []
    assert st.compute_gate_verdict(clean_results)["status"] == "PASS"
    print("[PASS] Clean pass achieves PASS gate, 0.0 silent_error_risk, no wait double-count")

    # 3. NEEDS_POLISH gate on poor first impression + demo smells
    polish_trace = json.loads(json.dumps(clean_trace))
    polish_trace["meta"]["first_impression"]["clarity"] = 0.40
    polish_trace["steps"][0]["telemetry"]["demo_smells"] = {"horizontal_overflow_px": 28, "broken_images": 1, "clipped_controls": 0, "placeholder_count": 1}
    m_pol = st.extract_trace_metrics(polish_trace)
    r_pol = st.score_role_task("clean", "first_time_user", m_pol, m_pol, st.resolve_role_prior("first_time_user", personas), samples=100, rng=__import__("random").Random(42))
    trap_types = {t["type"] for t in r_pol["traps"]}
    assert "poor_first_impression" in trap_types and "demo_smells" in trap_types, f"Missing traps: {trap_types}"
    assert st.compute_gate_verdict([r_pol])["status"] == "NEEDS_POLISH"
    print("[PASS] NEEDS_POLISH gate triggered by poor_first_impression and demo_smells")

    # 4. End-to-end CLI test: baseline regression diff (BLOCKED -> PASS) + HTML storyboard + XSS escaping
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        v1_dir = tdir / "v1"
        (v1_dir / "r1").mkdir(parents=True)
        bad_v1 = json.loads(json.dumps(clean_trace))
        bad_v1["meta"].update({"role": "first_time_user", "pass_mode": "skim", "outcome": "wrong_state"})
        (v1_dir / "r1/trace.json").write_text(json.dumps(bad_v1), encoding="utf-8")
        v1_json = tdir / "v1_report.json"
        subprocess.run(
            [sys.executable, str(SKILL_DIR / "scripts/score_traces.py"), "--traces-dir", str(v1_dir), "--config", str(SKILL_DIR / "references/spec_template.json"), "--out-json", str(v1_json)],
            capture_output=True, text=True, check=True,
        )

        v2_dir = tdir / "v2"
        (v2_dir / "s1").mkdir(parents=True)
        (v2_dir / "c1").mkdir(parents=True)
        (v2_dir / "s1/trace.json").write_text(json.dumps(clean_trace), encoding="utf-8")
        careful_v2 = json.loads(json.dumps(clean_trace))
        careful_v2["meta"]["pass_mode"] = "careful"
        careful_v2["meta"]["started_at_ms"] = 205
        (v2_dir / "c1/trace.json").write_text(json.dumps(careful_v2), encoding="utf-8")

        v2_json = tdir / "v2_report.json"
        v2_md = tdir / "v2_report.md"
        v2_html = tdir / "v2_report.html"
        subprocess.run(
            [
                sys.executable, str(SKILL_DIR / "scripts/score_traces.py"),
                "--traces-dir", str(v2_dir),
                "--config", str(SKILL_DIR / "references/spec_template.json"),
                "--baseline", str(v1_json),
                "--out-json", str(v2_json),
                "--out-md", str(v2_md),
                "--out-html", str(v2_html),
            ],
            capture_output=True, text=True, check=True,
        )
        rep2 = json.loads(v2_json.read_text(encoding="utf-8"))
        assert rep2["gate"]["status"] == "PASS"
        assert rep2["baseline_diff"]["baseline_gate"] == "BLOCKED"
        assert rep2["baseline_diff"]["current_gate"] == "PASS"
        ftu_row = next(r for r in rep2["baseline_diff"]["rows"] if r["role"] == "first_time_user")
        assert ftu_row["status"] == "IMPROVED", f"Expected IMPROVED, got {ftu_row}"

        html_text = v2_html.read_text(encoding="utf-8")
        assert "Localhost UX Usability Storyboard" in html_text
        assert "Regression Diff (BLOCKED" in html_text
        assert "<script>alert(1)</script>" not in html_text, "XSS NOT ESCAPED in report.html!"
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
    print("[PASS] CLI --baseline regression diff (BLOCKED->PASS) + XSS-safe HTML storyboard")


TEST_HTML = """<!doctype html>
<html>
<head><title>UX Fixture</title></head>
<body>
  <div id="ticker">100.00</div>
  <label><input id="agree" type="checkbox"> Agree to terms</label>
  <select id="unit">
    <option value="lots">Lots</option>
    <option value="shares">Shares</option>
  </select>
  <button id="tip-btn" title="1 lot = 100 shares">?</button>
  <button id="dead-btn">Dead Button</button>
  <button id="err-btn">Trigger Error</button>
  <button id="clipped-btn" style="width:36px;overflow:hidden;white-space:nowrap;">VeryLongClippedButtonLabel</button>
  <img id="bad-img" src="/missing.png" style="width:40px;height:40px;" alt="broken">
  <div id="placeholder">Coming soon</div>
  <div style="width:650px;height:10px;">wide block for mobile overflow test</div>
  <div id="status">idle</div>
  <script>
    let p = 100.00;
    setInterval(() => {
      p += 0.01;
      document.getElementById('ticker').textContent = p.toFixed(2);
    }, 80);
    document.getElementById('err-btn').addEventListener('click', () => {
      console.error('Synthetic client error');
      fetch('/fail500');
      document.getElementById('status').textContent = 'errored';
    });
  </script>
</body>
</html>
"""


def test_som_browser_e2e() -> None:
    class FixtureHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/fail500":
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"server boom")
                return
            if self.path == "/missing.png":
                self.send_response(404)
                self.end_headers()
                return
            body = TEST_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = HTTPServer(("127.0.0.1", 0), FixtureHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    with tempfile.TemporaryDirectory() as td:
        run_dir = Path(td) / "e2e_mobile"
        serve_proc = subprocess.Popen(
            [
                sys.executable,
                str(SKILL_DIR / "scripts/som_browser.py"),
                "serve",
                "--url", f"http://127.0.0.1:{port}/",
                "--run-dir", str(run_dir),
                "--role", "first_time_user",
                "--task-id", "e2e",
                "--task", "Test fixture controls on mobile",
                "--pass-mode", "skim",
                "--viewport-preset", "mobile",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            def cmd(*extra: str) -> dict:
                res = subprocess.run(
                    [sys.executable, str(SKILL_DIR / "scripts/som_browser.py"), "cmd", "--run-dir", str(run_dir), *extra],
                    capture_output=True, text=True, check=True,
                )
                return json.loads(res.stdout)

            st0 = cmd("state")
            assert st0["ok"] and st0["tag_count"] >= 6
            assert Path(st0["clean_screenshot"]).exists(), f"step_00_clean.jpg missing: {st0}"
            assert st0["demo_smell_count"] >= 4, f"Expected all 4 demo smells on mobile fixture, got: {st0}"
            print(f"[PASS] Mobile preset + step_00_clean.jpg + demo_smell_count={st0['demo_smell_count']}")

            imp = cmd("impression", "--summary", "Test page looks crowded on mobile", "--primary-cta", "Dead Button", "--confusing", "Clipped button and Coming soon text", "--clarity", "0.45")
            assert imp["ok"] and imp["recorded"] is True
            assert cmd("state")["step"] == 0, "impression should not consume a step!"
            print("[PASS] Cold-start impression recorded without incrementing step count")

            meta = json.loads((run_dir / "server.json").read_text(encoding="utf-8"))
            req_no_tok = urllib.request.Request(f"http://{meta['host']}:{meta['port']}/", data=b'{"action":"state"}', headers={"Content-Type": "application/json"}, method="POST")
            try:
                urllib.request.urlopen(req_no_tok, timeout=5)
                raise AssertionError("Expected 403")
            except urllib.error.HTTPError as exc:
                assert exc.code == 403
            print("[PASS] ControlServer rejects unauthenticated POST (403)")

            r1 = cmd("click", "--id", "1")
            r2 = cmd("click", "--id", "1")
            assert not r1["dead_click"] and not r2["dead_click"]
            assert r1["app_latency_ms"] < 600
            print(f"[PASS] Checkbox toggle not dead_click; latency={r1['app_latency_ms']}ms")

            assert cmd("select", "--id", "2", "--label", "Shares")["ok"]
            r_hov = cmd("hover", "--id", "3")
            assert r_hov["ok"] and r_hov["app_latency_ms"] == 0
            r_dead = cmd("click", "--id", "4")
            assert r_dead["dead_click"] is True, f"Dead button missed: {r_dead}"
            r_err = cmd("click", "--id", "5")
            assert r_err["console_errors"] >= 1 and r_err["failed_requests"] >= 1
            print("[PASS] Select, hover, live-ticker dead-click, and runtime error capture all verified")

            assert cmd("close", "--outcome", "completed", "--notes", "Done")["closed"] is True
            serve_proc.wait(timeout=10)
            assert serve_proc.returncode == 0 and not (run_dir / "server.json").exists()

            trace_data = json.loads((run_dir / "trace.json").read_text(encoding="utf-8"))
            assert trace_data["meta"]["viewport"] == {"width": 390, "height": 844}
            smells0 = trace_data["steps"][0]["telemetry"]["demo_smells"]
            assert smells0["horizontal_overflow_px"] > 200, f"Missed mobile overflow: {smells0}"
            assert smells0["broken_images"] == 1, f"Missed broken image: {smells0}"
            assert smells0["clipped_controls"] >= 1, f"Missed clipped button: {smells0}"
            assert smells0["placeholder_count"] >= 1, f"Missed placeholder text: {smells0}"
            print(f"[PASS] Verified all 4 demo smells in trace.json: {smells0}")

            out_html = Path(td) / "storyboard.html"
            subprocess.run(
                [sys.executable, str(SKILL_DIR / "scripts/score_traces.py"), "--traces-dir", str(td), "--config", str(SKILL_DIR / "references/spec_template.json"), "--out-html", str(out_html), "--embed-images"],
                capture_output=True, text=True, check=True,
            )
            html_out = out_html.read_text(encoding="utf-8")
            assert "data:image/jpeg;base64," in html_out and "5-Second Cold-Start Impression" in html_out
            print("[PASS] Live E2E trace -> embedded-image HTML storyboard generated cleanly")
        finally:
            if serve_proc.poll() is None:
                serve_proc.terminate()
                serve_proc.wait(timeout=5)
            httpd.shutdown()


if __name__ == "__main__":
    test_url_validation()
    test_scorer_math_gate_diff_and_html()
    test_som_browser_e2e()
    print("\nALL TESTS PASSED!")
