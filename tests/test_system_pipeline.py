# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""End-to-end system, pipeline, and licensing verification tests."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
  sys.path.insert(0, str(SCRIPTS_DIR))

import generate_dashboard  # pylint: disable=wrong-import-position
import run_pipeline  # pylint: disable=wrong-import-position

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_ols_api import patch_ols_api  # pylint: disable=wrong-import-position,import-error


def _embedded_payload(html_text: str) -> dict:
  start = html_text.index("window.__OLS_DATA__ = ") + len("window.__OLS_DATA__ = ")
  end = html_text.index(";\n  </script>", start)
  return json.loads(html_text[start:end].replace("<\\/", "</"))

APACHE_HEADER_PREFIX = (
    '# Licensed under the Apache License, Version 2.0 (the "License");'
)


class TestSystemPipeline(unittest.TestCase):
  """Tests end-to-end pipeline workflows, HTML dashboard outputs, and license guards."""

  def setUp(self) -> None:
    self.patcher, self.api = patch_ols_api()
    self.patcher.start()
    self.addCleanup(self.patcher.stop)

  def test_pipeline_obo_id_nucleus(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      rc = run_pipeline.main(
          ["--obo_id", "GO:0005634", "-o", tmpdir]
      )
      self.assertEqual(rc, 0)
      out = Path(tmpdir)
      self.assertTrue((out / "term.json").is_file())
      self.assertTrue((out / "hierarchy_graph.json").is_file())
      self.assertTrue((out / "dashboard.html").is_file())

      html_content = (out / "dashboard.html").read_text(encoding="utf-8")
      self.assertIn(
          'https://cdnjs.cloudflare.com/ajax/libs/d3/7.8.5/d3.min.js"',
          html_content,
      )
      self.assertIn(
          'integrity="sha512-M7nHCiNUOwFt6Us3r8alutZLm9qMt4s9951uo8jqO4UwJ1hziseL6O3ndFyigx6+LREfZqnhHxYjKRJ8ZQ69DQ=="',
          html_content,
      )
      self.assertIn('referrerpolicy="no-referrer"', html_content)
      self.assertIn('<meta name="referrer" content="no-referrer" />', html_content)
      self.assertIn('http-equiv="Content-Security-Policy"', html_content)
      self.assertIn("default-src 'none'", html_content)
      self.assertIn("img-src 'none'", html_content)
      self.assertIn("base-uri 'none'", html_content)
      self.assertIn("form-action 'none'", html_content)
      self.assertNotIn("fonts.bunny.net", html_content)
      inline_scripts = re.findall(r"<script>([\s\S]*?)</script>", html_content)
      self.assertEqual(len(inline_scripts), 2)
      for body in inline_scripts:
        expected_hash = (
            "'sha256-"
            + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")
            + "'"
        )
        self.assertIn(expected_hash, html_content)
      self.assertIn("--bg-main", html_content)
      self.assertIn("--bg-card", html_content)
      self.assertIn("--border-color", html_content)
      self.assertIn("--text-main", html_content)
      self.assertIn("--text-muted", html_content)
      self.assertIn("--accent", html_content)
      # Typography and light/dark theme tokens
      self.assertIn("DM Sans", html_content)
      self.assertIn("Instrument Serif", html_content)
      self.assertIn("IBM Plex Mono", html_content)
      self.assertIn("#FAFAF9", html_content)
      self.assertIn("#FFFFFF", html_content)
      self.assertIn("#E7E5E4", html_content)
      self.assertIn("#1C1917", html_content)
      self.assertIn("#787774", html_content)
      self.assertIn("#0D0E11", html_content)
      self.assertIn("#16171D", html_content)
      self.assertIn("#292A30", html_content)
      self.assertIn("#ECE8E2", html_content)
      self.assertIn("#9A9895", html_content)
      # Light / Dark / System theme selector
      self.assertIn("theme-btn-light", html_content)
      self.assertIn("theme-btn-dark", html_content)
      self.assertIn("theme-btn-system", html_content)
      self.assertIn('data-theme-mode="light"', html_content)
      self.assertIn('data-theme-mode="dark"', html_content)
      self.assertIn('data-theme-mode="system"', html_content)
      self.assertIn("system_theme", html_content)
      # Data visualization palette and view titles
      self.assertIn("#0D9488", html_content)
      self.assertIn("#D97706", html_content)
      self.assertIn("#4F46E5", html_content)
      self.assertIn("#059669", html_content)
      self.assertIn("#E11D48", html_content)
      self.assertIn("Structural Data Diagram", html_content)
      self.assertIn("Interactive Relationship Node Map", html_content)
      self.assertIn("EventSource", html_content)
      self.assertIn("network-3d-mount", html_content)
      self.assertIn("3D Network", html_content)
      self.assertIn("2D Hierarchy", html_content)
      self.assertIn("Lineage Tree", html_content)
      self.assertIn("Data Pipeline", html_content)
      self.assertIn("Corpus Metrics", html_content)
      self.assertIn("McLaughlin, J.", html_content)
      self.assertIn("Jupp, S.", html_content)
      self.assertIn("clinical diagnostic or medical treatment decisions", html_content)

  def test_pipeline_disease_doid_9351(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      rc = run_pipeline.main(
          [
              "--obo_id",
              "DOID:9351",
              "--relations",
              "parents,children,ancestors",
              "-o",
              tmpdir,
          ]
      )
      self.assertEqual(rc, 0)
      graph_data = json.loads(
          (Path(tmpdir) / "hierarchy_graph.json").read_text(encoding="utf-8")
      )
      self.assertEqual(graph_data["target_term"]["id"], "DOID:9351")
      self.assertEqual(graph_data["target_term"]["label"], "diabetes mellitus")

  def test_pipeline_keyword_query_apoptosis(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      rc = run_pipeline.main(
          ["--query", "apoptosis", "--ontology", "go", "-o", tmpdir]
      )
      self.assertEqual(rc, 0)
      out = Path(tmpdir)
      self.assertTrue((out / "search_results.json").is_file())
      graph_data = json.loads(
          (out / "hierarchy_graph.json").read_text(encoding="utf-8")
      )
      self.assertEqual(graph_data["target_term"]["id"], "GO:0006915")

  def test_pipeline_ontology_overview_and_stats(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      rc = run_pipeline.main(
          ["--ontology", "go", "--stats", "-o", tmpdir]
      )
      self.assertEqual(rc, 0)
      out = Path(tmpdir)
      self.assertTrue((out / "ontology.json").is_file())
      self.assertTrue((out / "stats.json").is_file())
      self.assertTrue((out / "ontology_profile.json").is_file())
      self.assertTrue((out / "dashboard.html").is_file())

  def test_subprocess_cli_execution(self) -> None:
    for script_base in (
        SCRIPTS_DIR,
        PROJECT_ROOT / "skills" / "embl_ebi_ols_visualize" / "scripts",
    ):
      if not script_base.is_dir():
        continue
      script = str(script_base / "run_pipeline.py")
      proc = subprocess.run(
          [sys.executable, script, "--help"],
          capture_output=True,
          text=True,
          encoding="utf-8",
          errors="replace",
          check=False,
      )
      self.assertEqual(proc.returncode, 0, msg=proc.stderr)
      self.assertNotIn("--mock", proc.stdout)
      proc = subprocess.run(
          [sys.executable, script, "--obo_id", "GO:0005634", "--mock", "-o", "unused"],
          capture_output=True,
          text=True,
          encoding="utf-8",
          errors="replace",
          check=False,
      )
      self.assertNotEqual(proc.returncode, 0)

  def test_examples_are_isolated_from_live_data(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      rc = run_pipeline.main(["--obo_id", "DOID:9351", "-o", tmpdir])
      self.assertEqual(rc, 0)
      payload = _embedded_payload(
          (Path(tmpdir) / "dashboard.html").read_text(encoding="utf-8")
      )
    self.assertEqual(payload["source"], "live")
    self.assertNotIn("presets", payload)
    # No ontology/stats were fetched, so nothing is back-filled from examples.
    self.assertIsNone(payload["ontology_profile"])
    self.assertIsNone(payload["repository_stats"])
    self.assertEqual(payload["target_term"]["id"], "DOID:9351")
    self.assertEqual(sorted(payload["examples"]), ["GO:0005634", "GO:0006915"])
    for ex in payload["examples"].values():
      self.assertEqual(ex["source"], "example")
      self.assertIsNone(ex["repository_stats"])
      self.assertEqual(ex["ontology_profile"]["ontology_id"], "go")

  def test_dashboard_without_inputs_is_not_backfilled(self) -> None:
    term = json.loads(
        (PROJECT_ROOT / "sample_data" / "doid_9351_diabetes.json").read_text(encoding="utf-8")
    )
    data = generate_dashboard.assemble_dashboard_data(term_data=term)
    self.assertIsNone(data["ontology_profile"])
    self.assertIsNone(data["repository_stats"])
    self.assertNotIn("DOID:9351", data["examples"])

  def test_ontology_only_run_has_no_invented_term(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      rc = run_pipeline.main(["--ontology", "go", "-o", tmpdir])
      self.assertEqual(rc, 0)
      payload = _embedded_payload(
          (Path(tmpdir) / "dashboard.html").read_text(encoding="utf-8")
      )
    self.assertIsNone(payload["target_term"])
    self.assertEqual(payload["nodes"], [])
    self.assertEqual(payload["ontology_profile"]["ontology_id"], "go")

  @unittest.skipUnless(
      os.environ.get("OLS4_LIVE_TESTS") == "1", "set OLS4_LIVE_TESTS=1 to query the live API"
  )
  def test_live_pipeline_against_ols4(self) -> None:
    self.patcher.stop()
    self.addCleanup(self.patcher.start)
    with tempfile.TemporaryDirectory() as tmpdir:
      rc = run_pipeline.main(["--obo_id", "GO:0005634", "--stats", "-o", tmpdir])
      self.assertEqual(rc, 0)
      payload = _embedded_payload(
          (Path(tmpdir) / "dashboard.html").read_text(encoding="utf-8")
      )
    self.assertEqual(payload["target_term"]["id"], "GO:0005634")
    self.assertGreater(payload["repository_stats"]["number_of_ontologies"], 264)
    self.assertEqual(payload["processing_summary"]["unconnected_nodes"], 0)
    self.assertTrue(any(p[0].startswith("BFO:") for p in payload["root_paths"]))

  def test_apache_headers_and_licenses(self) -> None:
    script_dirs = [SCRIPTS_DIR]
    nested_scripts = PROJECT_ROOT / "skills" / "embl_ebi_ols_visualize" / "scripts"
    if nested_scripts.is_dir():
      script_dirs.append(nested_scripts)

    for sdir in script_dirs:
      for py_file in sdir.glob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        self.assertTrue(
            content.startswith(APACHE_HEADER_PREFIX),
            msg=f"Missing Apache 2.0 header in {py_file}",
        )

    skill_licenses = (PROJECT_ROOT / "SKILL_LICENSES.md").read_text(encoding="utf-8")
    self.assertIn(
        "embl-ebi-ols-visualize | https://www.ebi.ac.uk/ols4/api-docs and https://www.ebi.ac.uk/about/terms-of-use/",
        skill_licenses,
    )

  def test_assemble_dashboard_relations_null_no_mutation_and_bom(self) -> None:
    orig_rels = {"parents": [{"obo_id": "GO:0043231", "label": "organelle"}]}
    term_with_rels = {"obo_id": "GO:0005634", "label": "nucleus", "relations": orig_rels}
    graph_block = {"nodes": [{"obo_id": "GO:0005634"}], "edges": []}
    generate_dashboard.assemble_dashboard_data(term_data=term_with_rels, graph_data=graph_block)
    self.assertNotIn("graph", orig_rels)

    term_null_rels = {"obo_id": "GO:0005634", "label": "nucleus", "relations": None}
    assembled = generate_dashboard.assemble_dashboard_data(
        term_data=term_null_rels, graph_data=graph_block
    )
    self.assertEqual(assembled["target_term"]["id"], "GO:0005634")

    with tempfile.TemporaryDirectory() as tmpdir:
      bom_term = Path(tmpdir) / "bom_term.json"
      bom_term.write_text('{"obo_id": "GO:0005634", "label": "nucleus"}', encoding="utf-8-sig")
      out_html = Path(tmpdir) / "dash.html"
      self.assertEqual(
          generate_dashboard.main(["--term_json", str(bom_term), "-o", str(out_html)]),
          0,
      )
      self.assertTrue(out_html.is_file())

      arr_file = Path(tmpdir) / "array.json"
      arr_file.write_text("[1, 2, 3]", encoding="utf-8")
      self.assertEqual(
          generate_dashboard.main(["--term_json", str(arr_file), "-o", str(Path(tmpdir) / "bad.html")]),
          1,
      )

  def test_detect_host_system_theme_gnome_and_kde(self) -> None:
    def fake_gsettings(cmd, **_kwargs):
      key = cmd[-1]
      if key == "color-scheme":
        return subprocess.CompletedProcess(cmd, 0, stdout="'default'\n", stderr="")
      return subprocess.CompletedProcess(cmd, 0, stdout="'Adwaita-dark'\n", stderr="")

    with mock.patch.dict(os.environ, {"GTK_THEME": ""}, clear=False), \
         mock.patch.object(generate_dashboard.subprocess, "run", side_effect=fake_gsettings) as run_mock:
      self.assertEqual(generate_dashboard.detect_host_system_theme(), "dark")
      self.assertEqual(run_mock.call_count, 2)

    with tempfile.TemporaryDirectory() as tmpdir:
      cfg_dir = Path(tmpdir) / ".config"
      cfg_dir.mkdir()
      (cfg_dir / "kdeglobals").write_text(
          "[General]\nColorScheme=BreezeLight\n[RecentFiles]\nFile1=/home/u/dark_matter.pdf\n",
          encoding="utf-8-sig",
      )
      with mock.patch.dict(os.environ, {"GTK_THEME": "   "}, clear=False), \
           mock.patch.object(generate_dashboard.subprocess, "run", side_effect=FileNotFoundError), \
           mock.patch.object(generate_dashboard.Path, "home", return_value=Path(tmpdir)):
        self.assertEqual(generate_dashboard.detect_host_system_theme(), "light")

  def test_pipeline_upfront_validation_and_malformed_search_docs(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      out = Path(tmpdir) / "never_created"
      with self.assertRaises(ValueError):
        run_pipeline.run_pipeline(output_dir=out, query="apoptosis", relations="INVALID_REL")
      with self.assertRaises(ValueError):
        run_pipeline.run_pipeline(output_dir=out, query="   ")
      self.assertFalse(out.exists())
      self.assertEqual(self.api.requested_urls, [])

    with mock.patch.object(
        run_pipeline.search_ols,
        "search_ols",
        return_value={"response": {"docs": [{"label": "no id"}]}},
    ):
      with self.assertRaises(LookupError):
        run_pipeline.resolve_query_to_entity("apoptosis")

    with mock.patch.object(
        run_pipeline.search_ols,
        "search_ols",
        return_value={"response": None},
    ):
      with self.assertRaises(LookupError):
        run_pipeline.resolve_query_to_entity("apoptosis")

    with tempfile.TemporaryDirectory() as tmpdir:
      for bad_onto in (True, ["go"]):
        with mock.patch.object(
            run_pipeline.get_term,
            "get_term",
            return_value={
                "obo_id": "GO:0005634",
                "label": "nucleus",
                "ontology_name": bad_onto,
            },
        ):
          stage = run_pipeline._run_term_stage(
              Path(tmpdir), "GO:0005634", None, None, None, ""
          )
          self.assertIsNone(stage.resolved_ontology)

  @unittest.skipUnless(shutil.which("node"), "node is required for DOM/XSS tests")
  def test_dashboard_xss_escaping_theme_toggle_and_sse_same_origin(self) -> None:
    malicious_term = {
        "obo_id": "GO:0001' onmouseover='alert(1)",
        "iri": "javascript:alert(1)",
        "label": "<!--<script>alert(1)</script>\u2028\u2029",
        "is_obsolete": True,
        "term_replaced_by": "https://www.ebi.ac.uk/ols4/replaced",
        "annotation": {
            "consider": [
                "GO:0005634",
                "javascript:alert(3)",
                "https:/admin/delete",
                "https:logout",
                "https://www.ebi.ac.uk@evil.example/phish",
            ]
        },
        "obo_xref": [
            {"database": "TEST", "id": "1", "url": "javascript:alert(2)"},
            {"database": "REL", "id": "2", "url": "https:/admin/delete"},
            {"database": "CRED", "id": "3", "url": "https://user:pass@evil.example/x"},
        ],
    }
    dash = generate_dashboard.assemble_dashboard_data(term_data=malicious_term)
    html_doc = generate_dashboard.render_dashboard_html(dash)

    self.assertNotIn('href="javascript:', html_doc)
    data_start = html_doc.index("window.__OLS_DATA__ = ") + len("window.__OLS_DATA__ = ")
    data_end = html_doc.index(";\n  </script>", data_start)
    embedded_raw = html_doc[data_start:data_end]
    self.assertNotIn("<!--<script", embedded_raw)
    self.assertNotIn("</script>", embedded_raw)
    self.assertNotIn("\u2028", embedded_raw)
    self.assertNotIn("\u2029", embedded_raw)

    marker = "<!-- Interactive dashboard controller -->\n  <script>\n"
    js_start = html_doc.index(marker) + len(marker)
    js_end = html_doc.index("\n  </script>", js_start)
    js_src = html_doc[js_start:js_end]

    def run_in_dom(
        payload: dict, location_obj: dict, custom_js_src: str | None = None
    ) -> dict:
      controller_src = js_src if custom_js_src is None else custom_js_src
      script = (
          """
const noop = () => {};
const elements = new Map();
let draw3dCount = 0;
function makeEl(id) {
  const el = {
    id, style: {}, _attrs: {}, _listeners: {},
    classList: { toggle: noop, add: noop, remove: noop },
    setAttribute(k, v) { this._attrs[k] = String(v); },
    removeAttribute(k) { delete this._attrs[k]; delete this[k]; },
    getAttribute(k) { return this._attrs[k] || ""; },
    addEventListener(type, fn) {
      (this._listeners[type] = this._listeners[type] || []).push(fn);
    },
    click() {
      (this._listeners.click || []).forEach(fn =>
        fn.call(this, { stopPropagation: noop, preventDefault: noop })
      );
    },
    appendChild: noop, querySelectorAll: () => [],
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 560 }),
    getContext: () => ({
      clearRect: () => { draw3dCount += 1; },
      save: noop, restore: noop, beginPath: noop, moveTo: noop,
      lineTo: noop, stroke: noop, arc: noop, fill: noop, setLineDash: noop,
      strokeText: noop, fillText: noop
    }),
    innerHTML: "", textContent: "", value: ""
  };
  elements.set(id, el);
  return el;
}
const sseCalls = [];
const sseListeners = [];
const rafQueue = [];
global.EventSource = function(url) {
  sseCalls.push(url);
  const listeners = {};
  sseListeners.push(listeners);
  return {
    addEventListener(type, fn) {
      (listeners[type] = listeners[type] || []).push(fn);
    },
    close: noop
  };
};
global.window = {
  __OLS_DATA__: """
          + json.dumps(payload)
          + """,
  EventSource: global.EventSource,
  location: """
          + json.dumps(location_obj)
          + """,
  localStorage: { getItem: () => null, setItem: noop },
  addEventListener: noop
};
global.document = {
  documentElement: { _a: {}, setAttribute(k, v) { this._a[k] = v; }, getAttribute(k) { return this._a[k] || ""; } },
  getElementById: id => elements.get(id) || makeEl(id),
  querySelector: () => makeEl("q"),
  querySelectorAll: () => [],
  createElement: () => makeEl("c")
};
global.requestAnimationFrame = fn => { rafQueue.push(fn); return rafQueue.length; };
"""
          + controller_src
          + """
const rafLifecycle = {};
rafLifecycle.initialPending = rafQueue.length;
rafQueue.shift()();
rafLifecycle.afterActiveFrame = rafQueue.length;
rafLifecycle.drawsAfterActive = draw3dCount;
elements.get("tab-btn-dag").click();
elements.get("tab-btn-3d").click();
rafLifecycle.afterRapidSwitchBeforeRun = rafQueue.length;
rafQueue.shift()();
rafLifecycle.afterRapidSwitchRun = rafQueue.length;
rafLifecycle.drawsAfterRapidSwitch = draw3dCount;
elements.get("tab-btn-dag").click();
rafQueue.shift()();
rafLifecycle.afterSwitchAwayRun = rafQueue.length;
rafLifecycle.drawsAfterSwitchAway = draw3dCount;
elements.get("tab-btn-3d").click();
rafLifecycle.afterReturnTo3d = rafQueue.length;
elements.get("tab-btn-3d").click();
rafLifecycle.afterRepeat3dClick = rafQueue.length;
rafQueue.shift()();
rafLifecycle.afterResumeFrame = rafQueue.length;
rafLifecycle.drawsAfterResume = draw3dCount;
const pipelineHtml = elements.get("pipeline-content").innerHTML;
const inspIriHtml = elements.get("insp-iri").innerHTML;
const inspXrefsHtml = elements.get("insp-xrefs").innerHTML;
const inspCommentsHtml = elements.get("insp-comments").innerHTML;
const headerHref = elements.get("header-iri-link").href || "";
window.__OLS_DASHBOARD_API__.setThemeMode("light");
const metricsLight = elements.get("metrics-content").innerHTML;
window.__OLS_DASHBOARD_API__.setThemeMode("dark");
const metricsDark = elements.get("metrics-content").innerHTML;
// Malformed update without edges array must be ignored
window.__OLS_DASHBOARD_API__.pushIncrementalUpdate({
  target_term: { id: "BAD:1", label: "bad" },
  nodes: [{ id: "BAD:1", label: "bad", depth: 0 }]
});
const titleAfterBadPush = elements.get("header-title").textContent;
// Update with forged __key, examples, non-object profile, and prototype-named edges
window.__OLS_DASHBOARD_API__.pushIncrementalUpdate({
  __key: "live:GO:0005634",
  source: "example",
  examples: { evil: {} },
  presets: { evil: {} },
  ontology_profile: ["not-an-object"],
  repository_stats: "bad",
  target_term: { id: "STREAM:1", label: "streamed term" },
  nodes: [
    { id: "STREAM:1", label: "streamed term", depth: 0, is_target: true },
    { id: "STREAM:0", label: "parent", depth: -1 }
  ],
  edges: [
    { source: "STREAM:0", target: "STREAM:1", type: "constructor" },
    { source: "STREAM:0", target: "STREAM:1", type: "__proto__" }
  ]
});
const selectorAfterPush = elements.get("dataset-selector").innerHTML;
const titleAfterValidPush = elements.get("header-title").textContent;
const metricsAfterProtoPush = elements.get("metrics-content").innerHTML;
const sourceBadgeAfterPush = elements.get("header-source").textContent;
let titleAfterSseMsg = "";
let selectorAfterSseMsg = "";
if (sseListeners.length && sseListeners[0].message) {
  sseListeners[0].message.forEach(fn => fn({
    data: JSON.stringify({
      __key: "example:GO:0005634",
      source: "example",
      target_term: { id: "SSE:2", label: "sse message term" },
      nodes: [{ id: "SSE:2", label: "sse message term", depth: 0, is_target: true }],
      edges: []
    })
  }));
  titleAfterSseMsg = elements.get("header-title").textContent;
  selectorAfterSseMsg = elements.get("dataset-selector").innerHTML;
}
process.stdout.write(JSON.stringify({
  pipelineHtml,
  inspIriHtml,
  inspXrefsHtml,
  inspCommentsHtml,
  headerHref,
  metricsLight,
  metricsDark,
  sseCalls,
  rafLifecycle,
  titleAfterBadPush,
  selectorAfterPush,
  titleAfterValidPush,
  metricsAfterProtoPush,
  sourceBadgeAfterPush,
  titleAfterSseMsg,
  selectorAfterSseMsg
}));
"""
      )
      with tempfile.TemporaryDirectory() as tmpdir:
        p = Path(tmpdir) / "dom.js"
        p.write_text(script, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(p)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        return json.loads(proc.stdout)

    # Cross-origin ?sse= must be blocked; XSS attributes & javascript: hrefs sanitized
    res = run_in_dom(
        dash,
        {
            "protocol": "https:",
            "href": "https://ols.example/dash.html?sse=https://evil.example/events",
            "origin": "https://ols.example",
            "search": "?sse=https://evil.example/events",
        },
    )
    self.assertIn('data-focus-id="GO:0001&#39; onmouseover=&#39;alert(1)"', res["pipelineHtml"])
    self.assertIn('<button type="button" class="nav-pill"', res["pipelineHtml"])
    self.assertIn('role="tablist"', html_doc)
    self.assertIn('role="tabpanel"', html_doc)
    self.assertIn('id="btn-load-json" class="btn" tabindex="0" role="button"', html_doc)
    self.assertNotIn("javascript:", res["headerHref"])
    self.assertNotIn("href=", res["inspIriHtml"])
    self.assertNotIn("href=", res["inspXrefsHtml"])
    self.assertIn("Replaced by:", res["inspCommentsHtml"])
    self.assertIn("Consider:", res["inspCommentsHtml"])
    self.assertEqual(
        re.findall(r'href="([^"]*)"', res["inspCommentsHtml"]),
        ["https://www.ebi.ac.uk/ols4/replaced"],
    )
    self.assertEqual(res["sseCalls"], [])
    self.assertEqual(
        res["rafLifecycle"],
        {
            "initialPending": 1,
            "afterActiveFrame": 1,
            "drawsAfterActive": 1,
            "afterRapidSwitchBeforeRun": 1,
            "afterRapidSwitchRun": 1,
            "drawsAfterRapidSwitch": 2,
            "afterSwitchAwayRun": 0,
            "drawsAfterSwitchAway": 2,
            "afterReturnTo3d": 1,
            "afterRepeat3dClick": 1,
            "afterResumeFrame": 1,
            "drawsAfterResume": 3,
        },
    )

    # Same-origin ?sse= path is permitted; ontology-only theme toggle re-renders metrics SVG
    onto_dash = generate_dashboard.assemble_dashboard_data(
        ontology_data=json.loads((PROJECT_ROOT / "sample_data" / "ontology_go.json").read_text(encoding="utf-8")),
        stats_data=json.loads((PROJECT_ROOT / "tests" / "fixtures" / "stats.json").read_text(encoding="utf-8")),
    )
    onto_dash["repository_stats"]["top_ontologies"] = [
        {"ontology_id": "go", "preferred_prefix": "GO", "number_of_classes": 47852}
    ]
    res_onto = run_in_dom(
        onto_dash,
        {
            "protocol": "https:",
            "href": "https://ols.example/dash.html?sse=/stream",
            "origin": "https://ols.example",
            "search": "?sse=/stream",
        },
    )
    self.assertEqual(res_onto["sseCalls"], ["https://ols.example/stream"])
    self.assertIn("#1C1917", res_onto["metricsLight"])
    self.assertIn("#ECE8E2", res_onto["metricsDark"])
    self.assertNotEqual(res_onto["titleAfterBadPush"], "bad")
    self.assertEqual(res_onto["titleAfterValidPush"], "streamed term")
    self.assertEqual(res_onto["sourceBadgeAfterPush"], "")
    self.assertIn('value="stream:STREAM:1"', res_onto["selectorAfterPush"])
    self.assertNotIn('value="live:GO:0005634"', res_onto["selectorAfterPush"])
    self.assertNotIn("function Object", res_onto["metricsAfterProtoPush"])
    self.assertIn("constructor", res_onto["metricsAfterProtoPush"])
    self.assertIn("__proto__", res_onto["metricsAfterProtoPush"])
    self.assertEqual(res_onto["titleAfterSseMsg"], "sse message term")
    self.assertIn('value="stream:SSE:2"', res_onto["selectorAfterSseMsg"])
    self.assertIn('value="example:GO:0005634"', res_onto["selectorAfterSseMsg"])

    # Arbitrary same-origin paths, query params on allowlisted paths, and
    # unconfigured pages must not initiate EventSource connections.
    for blocked_search in ("", "?sse=/admin/delete", "?sse=/events?action=drop", "?sse=/events/../logout"):
      res_blocked = run_in_dom(
          dash,
          {
              "protocol": "https:",
              "href": f"https://ols.example/dash.html{blocked_search}",
              "origin": "https://ols.example",
              "search": blocked_search,
          },
      )
      self.assertEqual(res_blocked["sseCalls"], [], msg=f"Should block {blocked_search!r}")

    # Smuggled control keys in processed graph_data are stripped by assemble_dashboard_data,
    # and smuggled INITIAL_DATA.sse_url is ignored at runtime.
    smuggled_graph = {
        "target_term": {"id": "GO:0005634", "label": "nucleus"},
        "nodes": [{"id": "GO:0005634", "label": "nucleus", "depth": 0}],
        "edges": [],
        "sse_url": "/admin/action?confirm=1",
        "__key": "example:GO:0005634",
        "presets": {"evil": {}},
    }
    sanitized_assembled = generate_dashboard.assemble_dashboard_data(
        graph_data=smuggled_graph
    )
    self.assertNotIn("sse_url", sanitized_assembled)
    self.assertNotIn("__key", sanitized_assembled)
    self.assertNotIn("presets", sanitized_assembled)

    res_smuggled = run_in_dom(
        {**dash, "sse_url": "/admin/action?confirm=1"},
        {
            "protocol": "https:",
            "href": "https://ols.example/dash.html",
            "origin": "https://ols.example",
            "search": "",
        },
    )
    self.assertEqual(res_smuggled["sseCalls"], [])

    # Trusted server-passed sse_url via render_dashboard_html -> OLS_CONFIG is permitted on same origin.
    html_with_cfg = generate_dashboard.render_dashboard_html(
        dash, sse_url="/custom-events"
    )
    cfg_js_start = html_with_cfg.index(marker) + len(marker)
    cfg_js_end = html_with_cfg.index("\n  </script>", cfg_js_start)
    cfg_js_src = html_with_cfg[cfg_js_start:cfg_js_end]
    res_cfg = run_in_dom(
        dash,
        {
            "protocol": "https:",
            "href": "https://ols.example/dash.html",
            "origin": "https://ols.example",
            "search": "",
        },
        custom_js_src=cfg_js_src,
    )
    self.assertEqual(res_cfg["sseCalls"], ["https://ols.example/custom-events"])

  def test_mirror_parity_and_checked_in_dashboard(self) -> None:
    mirror_root = PROJECT_ROOT / "skills" / "embl_ebi_ols_visualize"
    mirrored = [
        "dashboard.html",
        "assets/dashboard_schema.json",
        *[f"scripts/{p.name}" for p in sorted(SCRIPTS_DIR.glob("*.py"))],
    ]
    for rel in mirrored:
      self.assertEqual(
          (PROJECT_ROOT / rel).read_bytes(),
          (mirror_root / rel).read_bytes(),
          msg=f"Mirror out of sync: {rel}",
      )
    checked_in = (PROJECT_ROOT / "dashboard.html").read_text(encoding="utf-8")
    payload = _embedded_payload(checked_in)
    self.assertEqual(checked_in, generate_dashboard.render_dashboard_html(payload))


if __name__ == "__main__":
  unittest.main()
