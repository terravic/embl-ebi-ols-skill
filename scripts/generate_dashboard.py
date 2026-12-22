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
"""Compiles normalized ontology graphs, trees, and stats into a standalone HTML5 dashboard."""

from __future__ import annotations

import argparse
import base64
import configparser
import hashlib
import html
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
  sys.path.insert(0, str(SCRIPT_DIR))

import ols_utils  # pylint: disable=wrong-import-position
import visualize_hierarchy  # pylint: disable=wrong-import-position
import visualize_ontology  # pylint: disable=wrong-import-position

_SAFE_JSON_TRANS = str.maketrans({
    "&": "\\u0026",
    "<": "\\u003c",
    ">": "\\u003e",
    "\u2028": "\\u2028",
    "\u2029": "\\u2029",
})


def _theme_from_gtk_env() -> str | None:
  gtk_theme = os.environ.get("GTK_THEME", "").strip()
  if not gtk_theme:
    return None
  return "dark" if "dark" in gtk_theme.lower() else "light"


def _theme_from_gsettings() -> str | None:
  for gs_key in ("color-scheme", "gtk-theme"):
    try:
      proc = subprocess.run(
          ["gsettings", "get", "org.gnome.desktop.interface", gs_key],
          capture_output=True,
          text=True,
          encoding="utf-8",
          errors="replace",
          timeout=1.5,
          check=False,
      )
    except (OSError, subprocess.SubprocessError):
      return None
    if proc.returncode != 0 or not proc.stdout.strip():
      continue
    out_lower = proc.stdout.strip().strip("'\"").lower()
    if "dark" in out_lower:
      return "dark"
    if "light" in out_lower or (gs_key == "gtk-theme" and out_lower):
      return "light"
  return None


def _theme_from_kdeglobals() -> str | None:
  kde_cfg = Path.home() / ".config" / "kdeglobals"
  try:
    kde_raw = kde_cfg.read_text(encoding="utf-8-sig", errors="replace")
  except OSError:
    return None
  kde_parser = configparser.ConfigParser(interpolation=None, strict=False)
  try:
    kde_parser.read_string("[__root__]\n" + kde_raw)
  except configparser.Error:
    return None
  scheme = kde_parser.get("General", "ColorScheme", fallback="").strip().lower()
  if not scheme:
    return None
  return "dark" if "dark" in scheme else "light"


def detect_host_system_theme() -> str:
  """Detects the desktop appearance preference ('dark' or 'light').

  The dashboard follows the operating system appearance in the browser via
  `prefers-color-scheme`. This value is only a fallback for webviews that do not
  expose that media query. It reads desktop-environment settings (`GTK_THEME`,
  `gsettings`, `kdeglobals`) and defaults to 'dark' when none are available.
  """
  try:
    for probe in (_theme_from_gtk_env, _theme_from_gsettings, _theme_from_kdeglobals):
      theme = probe()
      if theme is not None:
        return theme
  except Exception:  # pylint: disable=broad-except
    pass
  return "dark"


def _load_example_ontology_profile(
    ontology_slug: str,
    profile_cache: dict[str, dict[str, Any] | None],
) -> dict[str, Any] | None:
  """Loads and caches a bundled example ontology profile, returning a fresh copy."""
  onto_file = ols_utils.EXAMPLE_ONTOLOGY_FILES.get(ontology_slug)
  if not onto_file:
    return None
  if onto_file not in profile_cache:
    try:
      profile_cache[onto_file] = visualize_ontology.profile_ontology(
          ols_utils.load_example_data(onto_file)
      )
    except (OSError, ValueError, json.JSONDecodeError):
      profile_cache[onto_file] = None
  cached = profile_cache[onto_file]
  return dict(cached) if cached is not None else None


def _load_example_datasets(active_target_id: str) -> dict[str, dict[str, Any]]:
  """Builds the bundled example datasets shown in the dashboard's Examples group.

  Each example is built only from its own bundled files and tagged
  `source: "example"`. It never inherits metadata from the active dataset, and
  the active dataset never inherits anything from an example.
  """
  examples: dict[str, dict[str, Any]] = {}
  profile_cache: dict[str, dict[str, Any] | None] = {}
  for fname in ols_utils.EXAMPLE_TERM_FILES:
    try:
      raw = ols_utils.load_example_data(fname)
      if ols_utils.canonical_node_id(raw) == active_target_id:
        continue
      built = visualize_hierarchy.build_hierarchy_payload(raw)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
      ols_utils.LOGGER.warning("Skipping example dataset %s: %s", fname, exc)
      continue
    tid = built["target_term"]["id"]
    if tid == active_target_id:
      continue
    onto_slug = str(built["target_term"].get("ontology") or "").lower()
    built["ontology_profile"] = _load_example_ontology_profile(
        onto_slug, profile_cache
    )
    built["repository_stats"] = None
    built["source"] = "example"
    examples[tid] = built
  return examples


def _is_processed_graph(obj: dict[str, Any] | None) -> bool:
  """Returns True if `obj` matches a pre-normalized hierarchy payload shape."""
  if not obj or "target_term" not in obj or "nodes" not in obj:
    return False
  target_val = obj.get("target_term")
  return (target_val is None or isinstance(target_val, dict)) and isinstance(
      obj.get("nodes"), list
  )


def _resolve_ontology_profile(
    ontology_data: dict[str, Any] | None,
) -> dict[str, Any] | None:
  """Extracts or builds the normalized ontology profile from raw or profiled input."""
  if not ontology_data:
    return None
  if isinstance(ontology_data.get("ontology_profile"), dict):
    return ontology_data["ontology_profile"]
  if ontology_data.get("ontologyId") or ontology_data.get("config"):
    return visualize_ontology.profile_ontology(ontology_data)
  return None


def _resolve_repository_stats(
    stats_data: dict[str, Any] | None,
    ontology_data: dict[str, Any] | None,
) -> dict[str, Any] | None:
  """Extracts or builds normalized repository stats from stats or ontology profile inputs."""
  if stats_data:
    if isinstance(stats_data.get("repository_stats"), dict):
      return stats_data["repository_stats"]
    return visualize_ontology.profile_repository_stats(stats_data)
  if ontology_data and isinstance(ontology_data.get("repository_stats"), dict):
    return ontology_data["repository_stats"]
  return None


def _ontology_overview_payload(
    onto_profile: dict[str, Any] | None,
    repo_stats: dict[str, Any] | None,
    title: str | None,
) -> dict[str, Any]:
  """Builds a payload for ontology/stats-only runs without inventing a term.

  The graph views stay empty; the Metrics tab shows the real ontology profile
  and repository statistics.
  """
  if onto_profile:
    heading = onto_profile.get("title") or onto_profile.get("ontology_id") or ""
  else:
    heading = "EMBL-EBI OLS4 Repository"
  return {
      "title": title or f"EMBL-EBI OLS Ontology Overview: {heading}",
      "target_term": None,
      "nodes": [],
      "edges": [],
      "trees": [],
      "root_paths": [],
      "metrics": {"node_count": 0, "edge_count": 0},
      "ontology_profile": onto_profile,
      "repository_stats": repo_stats,
  }


def assemble_dashboard_data(
    term_data: dict[str, Any] | None = None,
    graph_data: dict[str, Any] | None = None,
    ontology_data: dict[str, Any] | None = None,
    stats_data: dict[str, Any] | None = None,
    title: str | None = None,
) -> dict[str, Any]:
  """Combines term, graph, ontology, and stats inputs into the dashboard contract.

  Only the supplied inputs are used. Missing ontology or stats data stays
  `None` (the dashboard hides those sections) rather than being back-filled.
  """
  for name, val in (
      ("term_data", term_data),
      ("graph_data", graph_data),
      ("ontology_data", ontology_data),
      ("stats_data", stats_data),
  ):
    if val is not None and not isinstance(val, dict):
      raise ValueError(f"{name} must be a JSON object, got {type(val).__name__}.")

  if not any([term_data, graph_data, ontology_data, stats_data]):
    raise ValueError(
        "At least one input (--term_json, --graph_json, --ontology_json, or --stats_json) is required."
    )

  onto_profile = _resolve_ontology_profile(ontology_data)
  repo_stats = _resolve_repository_stats(stats_data, ontology_data)

  if _is_processed_graph(graph_data):
    payload = dict(graph_data)
  elif _is_processed_graph(term_data):
    payload = dict(term_data)
  elif term_data:
    merged_term = dict(term_data)
    if graph_data:
      raw_rels = merged_term.get("relations")
      rels_copy = dict(raw_rels) if isinstance(raw_rels, dict) else {}
      rels_copy["graph"] = graph_data
      merged_term["relations"] = rels_copy
    payload = visualize_hierarchy.build_hierarchy_payload(merged_term, title=title)
  elif graph_data:
    raise ValueError(
        "--graph_json must be a processed hierarchy_graph.json, or be combined "
        "with --term_json identifying the target term."
    )
  else:
    payload = _ontology_overview_payload(onto_profile, repo_stats, title)

  for control_key in ("sse_url", "__key", "presets"):
    payload.pop(control_key, None)

  if title:
    payload["title"] = title
  payload["source"] = "live"
  payload["ontology_profile"] = onto_profile
  payload["repository_stats"] = repo_stats
  payload["system_theme"] = detect_host_system_theme()
  payload.update(ols_utils.provenance_metadata())

  raw_target = payload.get("target_term")
  active_id = str(raw_target.get("id") or "") if isinstance(raw_target, dict) else ""
  payload["examples"] = _load_example_datasets(active_target_id=active_id)
  return payload


_DASHBOARD_CSS = r"""    /* ==========================================================================
       Typography, theme tokens, and data visualization palette
       ========================================================================== */
    :root {
      --font-sans: 'DM Sans', system-ui, sans-serif;
      --font-serif: 'Instrument Serif', Georgia, serif;
      --font-mono: 'IBM Plex Mono', monospace;
      --radius-sm: 6px;

      /* Data Visualization Semantic Palette */
      --viz-teal: #0D9488;
      --viz-amber: #D97706;
      --viz-indigo: #4F46E5;
      --viz-emerald: #059669;
      --viz-rose: #E11D48;
    }

    /* Dark Mode Tokens */
    :root, [data-theme="dark"] {
      --bg-main: #0D0E11;
      --bg-card: #16171D;
      --bg-elevated: #0D0E11;
      --bg-stage: #16171D;
      --border-color: #292A30;
      --text-main: #ECE8E2;
      --text-muted: #9A9895;
      --accent: #0D9488;
    }

    /* Light Mode Tokens */
    [data-theme="light"] {
      --bg-main: #FAFAF9;
      --bg-card: #FFFFFF;
      --bg-elevated: #FAFAF9;
      --bg-stage: #FFFFFF;
      --border-color: #E7E5E4;
      --text-main: #1C1917;
      --text-muted: #787774;
      --accent: #0D9488;
    }

    * {
      box-sizing: border-box;
    }

    body {
      margin: 0;
      padding: 0;
      background-color: var(--bg-main);
      color: var(--text-main);
      font-family: var(--font-sans);
      font-size: 14px;
      line-height: 1.5;
      display: flex;
      flex-direction: column;
      min-height: 100vh;
      -webkit-font-smoothing: antialiased;
    }

    code, pre, .mono-val {
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
    }

    /* ==========================================================================
       Top Navigation & Header Surface (Flat 1px solid boundaries)
       ========================================================================== */
    .hero-header {
      background-color: var(--bg-card);
      border-bottom: 1px solid var(--border-color);
      padding: 0.9rem 1.4rem;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
    }

    .hero-title {
      font-family: var(--font-serif);
      font-size: 1.75rem;
      font-weight: 400;
      letter-spacing: -0.01em;
      line-height: 1.15;
      margin: 0.25rem 0 0.15rem 0;
      color: var(--text-main);
    }

    .badge {
      display: inline-flex;
      align-items: center;
      padding: 0.16rem 0.5rem;
      border-radius: var(--radius-sm);
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
      font-size: 0.72rem;
      font-weight: 500;
      letter-spacing: 0.02em;
      border: 1px solid var(--border-color);
      background-color: var(--bg-elevated);
      color: var(--text-muted);
    }

    .badge-id {
      color: var(--text-main);
      border-color: var(--border-color);
    }

    /* Status colors */
    .status-nominal {
      color: var(--viz-emerald);
      border-color: var(--viz-emerald);
    }

    .status-warning {
      color: var(--viz-amber);
      border-color: var(--viz-amber);
    }

    .status-critical {
      color: var(--viz-rose);
      border-color: var(--viz-rose);
    }

    .controls-bar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.5rem;
    }

    .input-box, .select-box {
      background-color: var(--bg-elevated);
      border: 1px solid var(--border-color);
      color: var(--text-main);
      font-family: var(--font-sans);
      padding: 0.38rem 0.68rem;
      border-radius: var(--radius-sm);
      font-size: 0.8rem;
      outline: none;
    }

    .input-box:focus, .select-box:focus {
      border-color: var(--viz-teal);
    }

    .input-box {
      min-width: 190px;
    }

    .btn {
      background-color: var(--bg-elevated);
      border: 1px solid var(--border-color);
      color: var(--text-main);
      font-family: var(--font-sans);
      padding: 0.38rem 0.72rem;
      border-radius: var(--radius-sm);
      font-size: 0.78rem;
      font-weight: 500;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      transition: border-color 0.12s ease, background-color 0.12s ease, color 0.12s ease;
    }

    .btn:hover {
      border-color: var(--viz-teal);
    }

    .btn.active {
      background-color: var(--viz-teal);
      border-color: var(--viz-teal);
      color: #FFFFFF;
    }

    /* ==========================================================================
       Three-Icon Theme Selector (#theme-btn-light, -dark, -system)
       ========================================================================== */
    .theme-selector {
      display: inline-flex;
      align-items: center;
      background-color: var(--bg-elevated);
      border: 1px solid var(--border-color);
      border-radius: var(--radius-sm);
      padding: 2px;
      gap: 2px;
    }

    .theme-icon-btn {
      background: transparent;
      border: 1px solid transparent;
      color: var(--text-muted);
      width: 28px;
      height: 26px;
      border-radius: 4px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      padding: 0;
      transition: background-color 0.12s ease, color 0.12s ease, border-color 0.12s ease;
    }

    .theme-icon-btn:hover {
      color: var(--text-main);
    }

    .theme-icon-btn.active {
      background-color: var(--bg-card);
      border-color: var(--border-color);
      color: var(--viz-teal);
    }

    /* ==========================================================================
       Single-Level Bento Grid Organization
       ========================================================================== */
    .kpi-bento-row {
      display: grid;
      grid-template-columns: repeat(6, minmax(120px, 1fr));
      background-color: var(--border-color);
      gap: 1px;
      border-bottom: 1px solid var(--border-color);
    }

    @media (max-width: 960px) {
      .kpi-bento-row {
        grid-template-columns: repeat(3, 1fr);
      }
    }

    @media (max-width: 560px) {
      .kpi-bento-row {
        grid-template-columns: repeat(2, 1fr);
      }
    }

    .kpi-cell {
      background-color: var(--bg-card);
      padding: 0.65rem 1.1rem;
    }

    .kpi-label {
      font-family: var(--font-sans);
      font-size: 0.7rem;
      font-weight: 500;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--text-muted);
    }

    .kpi-value {
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
      font-size: 1.25rem;
      font-weight: 600;
      color: var(--text-main);
      margin-top: 0.1rem;
    }

    .workspace-bento {
      display: grid;
      grid-template-columns: 1fr 420px;
      flex: 1;
      min-height: 620px;
      border-bottom: 1px solid var(--border-color);
      background-color: var(--bg-main);
    }

    @media (max-width: 1080px) {
      .workspace-bento {
        grid-template-columns: 1fr;
      }
    }

    .stage-column {
      display: flex;
      flex-direction: column;
      border-right: 1px solid var(--border-color);
      position: relative;
      background-color: var(--bg-stage);
    }

    .stage-toolbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      padding: 0.55rem 1.1rem;
      background-color: var(--bg-card);
      border-bottom: 1px solid var(--border-color);
      gap: 0.65rem;
    }

    .stage-component-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0.45rem 1.1rem;
      background-color: var(--bg-main);
      border-bottom: 1px solid var(--border-color);
      gap: 0.75rem;
    }

    .component-title {
      font-family: var(--font-serif);
      font-size: 1.15rem;
      font-weight: 400;
      color: var(--text-main);
      margin: 0;
    }

    .legend-bar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.85rem;
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
      font-size: 0.72rem;
      color: var(--text-muted);
    }

    .legend-item {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
    }

    /* Viewport background */
    .viewport-stage {
      flex: 1;
      position: relative;
      min-height: 550px;
      overflow: hidden;
      background-color: var(--bg-stage);
    }

    .view-panel {
      width: 100%;
      height: 100%;
      min-height: 550px;
      display: none;
      position: relative;
      background-color: var(--bg-stage);
    }

    .view-panel.active {
      display: block;
    }

    .overlay-controls {
      position: absolute;
      top: 0.75rem;
      right: 0.75rem;
      display: flex;
      gap: 0.4rem;
      z-index: 20;
    }

    /* ==========================================================================
       Inspector and partitioned panes
       ========================================================================== */
    .inspector-column {
      background-color: var(--bg-card);
      padding: 1rem 1.25rem;
      overflow-y: auto;
      max-height: 760px;
    }

    .inspector-title {
      font-family: var(--font-serif);
      font-size: 1.4rem;
      font-weight: 400;
      margin: 0.35rem 0 0.15rem 0;
      color: var(--text-main);
    }

    .section-title {
      font-family: var(--font-sans);
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--text-muted);
      margin-top: 1.05rem;
      margin-bottom: 0.4rem;
      font-weight: 600;
      border-bottom: 1px solid var(--border-color);
      padding-bottom: 0.22rem;
    }

    /* Monospaced tables with tabular-nums and thin horizontal row dividers */
    .data-table {
      width: 100%;
      border-collapse: collapse;
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
      font-size: 0.75rem;
    }

    .data-table th, .data-table td {
      border-bottom: 1px solid var(--border-color);
      padding: 0.38rem 0.45rem;
      text-align: left;
      vertical-align: top;
    }

    .data-table th {
      color: var(--text-muted);
      font-weight: 500;
      text-transform: uppercase;
      font-size: 0.68rem;
      letter-spacing: 0.04em;
    }

    .btn:focus-visible, .theme-icon-btn:focus-visible, .nav-pill:focus-visible {
      outline: 2px solid var(--viz-teal);
      outline-offset: 2px;
    }

    .nav-pill {
      display: inline-block;
      margin: 0.14rem 0.22rem 0.14rem 0;
      padding: 0.18rem 0.48rem;
      background-color: var(--bg-elevated);
      border: 1px solid var(--border-color);
      border-radius: var(--radius-sm);
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
      font-size: 0.72rem;
      line-height: inherit;
      color: var(--viz-teal);
      cursor: pointer;
      text-decoration: none;
    }

    .nav-pill:hover {
      border-color: var(--viz-teal);
    }

    .graph-tooltip {
      position: absolute;
      pointer-events: none;
      background-color: var(--bg-card);
      border: 1px solid var(--border-color);
      color: var(--text-main);
      padding: 0.5rem 0.7rem;
      border-radius: var(--radius-sm);
      font-size: 0.75rem;
      max-width: 320px;
      z-index: 50;
      display: none;
    }

    /* Partition grid for the Pipeline and Metrics views */
    .bento-split-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
      background-color: var(--border-color);
      gap: 1px;
      border-bottom: 1px solid var(--border-color);
    }

    .bento-pane {
      background-color: var(--bg-card);
      padding: 1rem 1.2rem;
    }

    .bento-pane-title {
      font-family: var(--font-serif);
      font-size: 1.15rem;
      font-weight: 400;
      margin: 0 0 0.55rem 0;
      color: var(--text-main);
    }

    /* Quantitative Chart Plots with subtle axis gridlines */
    .quant-chart-surface {
      width: 100%;
      background: transparent;
      border: 1px solid var(--border-color);
      border-radius: var(--radius-sm);
      padding: 0.65rem;
    }

    .footer-block {
      background-color: var(--bg-card);
      padding: 0.9rem 1.4rem;
      font-size: 0.74rem;
      color: var(--text-muted);
      line-height: 1.55;
    }"""


_DASHBOARD_JS = r"""      const INITIAL_DATA = window.__OLS_DATA__ || {};
      const DATASETS = new Map();

      // Semantic Visualization Color Palette
      const SEMANTIC_PALETTE = {
        teal: "#0D9488",
        amber: "#D97706",
        indigo: "#4F46E5",
        emerald: "#059669",
        rose: "#E11D48"
      };

      const COMPONENT_HEADERS = {
        "3d": "Structural Data Diagram",
        "dag": "Interactive Relationship Node Map",
        "tree": "Lineage Tree",
        "pipeline": "Data Pipeline",
        "metrics": "Corpus Metrics"
      };

      let uploadCounter = 0;

      function datasetKey(payload) {
        const source = payload.source || "upload";
        const tid = (payload.target_term && payload.target_term.id) || "overview";
        if (source === "upload") {
          uploadCounter += 1;
          return "upload:" + uploadCounter + ":" + tid;
        }
        return source + ":" + tid;
      }

      function registerDataset(payload) {
        if (!payload || typeof payload !== "object") return "";
        const key = payload.__key || datasetKey(payload);
        payload.__key = key;
        DATASETS.set(key, payload);
        return key;
      }

      delete INITIAL_DATA.__key;
      registerDataset(INITIAL_DATA);
      if (INITIAL_DATA.examples && typeof INITIAL_DATA.examples === "object") {
        Object.values(INITIAL_DATA.examples).forEach(ex => {
          delete ex.__key;
          ex.source = "example";
          registerDataset(ex);
        });
      }

      let activeData = INITIAL_DATA;
      let nodes = [];
      let edges = [];
      let treesData = [];
      let metrics = {};
      let targetTerm = {};
      let nodeMap = new Map();

      let highlightRootPath = false;
      let selectedNodeId = "";
      let searchQuery = "";
      let activeTab = "3d";

      // Viewport preservation state for incremental updates
      let dagZoomTransform = null;
      let treeZoomTransform = null;
      let dagFittedToVisible = false;
      let treeFittedToVisible = false;
      let collapsedTreeIds = new Set();

      function escapeHtml(str) {
        return String(str == null ? "" : str)
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
      }

      function safeHttpUrl(raw) {
        const s = String(raw || "").trim();
        if (!s || /[\s\x00-\x1f\x7f]/.test(s) || !/^https?:\/\//i.test(s)) return "";
        try {
          const parsed = new URL(s);
          if ((parsed.protocol === "http:" || parsed.protocol === "https:") &&
              parsed.hostname &&
              !parsed.username && !parsed.password) {
            return parsed.href;
          }
        } catch (_) {}
        return "";
      }

      const OTHER_RELATION_COLOR = "#78716C";
      const RELATION_LIST_KEYS = OLS_CONFIG.relation_list_keys;
      const RELATION_STYLES = OLS_CONFIG.edge_style_map;
      const INVERSE_GRAPH_RELATIONS = new Set(OLS_CONFIG.inverse_graph_relations);
      const EXTERNAL_DB_URL_TEMPLATES = OLS_CONFIG.external_db_url_templates;
      const MAX_TREE_DEPTH = OLS_CONFIG.max_tree_depth;
      const MAX_TREE_NODES = OLS_CONFIG.max_tree_nodes;
      const RELATION_SUBSTRING_MATCHERS = OLS_CONFIG.relation_substring_matchers;

      function getRelationStyle(relType) {
        const norm = String(relType || "").trim();
        return Object.prototype.hasOwnProperty.call(RELATION_STYLES, norm)
          ? RELATION_STYLES[norm]
          : null;
      }

      function resolveRelationColor(relType) {
        const st = getRelationStyle(relType);
        return st ? st.color : OTHER_RELATION_COLOR;
      }

      function resolveNodeSemanticColor(node) {
        if (!node) return SEMANTIC_PALETTE.teal;
        if (node.is_obsolete) return SEMANTIC_PALETTE.rose;
        if (node.is_target) return SEMANTIC_PALETTE.indigo;
        if (node.is_root) return SEMANTIC_PALETTE.emerald;
        if (Number(node.depth || 0) > 0) return SEMANTIC_PALETTE.amber;
        return SEMANTIC_PALETTE.teal;
      }

      function hexToRgbNormalized(hex) {
        const clean = String(hex || "#0D9488").replace("#", "");
        const num = parseInt(clean, 16);
        return [
          ((num >> 16) & 255) / 255,
          ((num >> 8) & 255) / 255,
          (num & 255) / 255
        ];
      }

      function hexToRgbaCss(hex, alpha) {
        const clean = String(hex || "#0D9488").replace("#", "");
        const num = parseInt(clean, 16);
        const r = (num >> 16) & 255;
        const g = (num >> 8) & 255;
        const b = num & 255;
        return "rgba(" + r + ", " + g + ", " + b + ", " + alpha + ")";
      }

      // Smooth Heatmap Color Interpolation (Surface -> #0D9488 -> #4F46E5 -> #E11D48)
      function interpolateHex(c1, c2, t) {
        const a = parseInt(c1.replace("#", ""), 16);
        const b = parseInt(c2.replace("#", ""), 16);
        const r = Math.round(((a >> 16) & 255) * (1 - t) + ((b >> 16) & 255) * t);
        const g = Math.round(((a >> 8) & 255) * (1 - t) + ((b >> 8) & 255) * t);
        const bl = Math.round((a & 255) * (1 - t) + (b & 255) * t);
        return "#" + ((1 << 24) + (r << 16) + (g << 8) + bl).toString(16).slice(1);
      }

      function heatmapColorScale(intensity) {
        const isLight = document.documentElement.getAttribute("data-theme") === "light";
        const surfaceHex = isLight ? "#FFFFFF" : "#16171D";
        const clamped = Math.max(0, Math.min(1, Number(intensity || 0)));
        if (clamped <= 0) return surfaceHex;
        if (clamped < 0.35) {
          return interpolateHex(surfaceHex, SEMANTIC_PALETTE.teal, clamped / 0.35);
        }
        if (clamped < 0.7) {
          return interpolateHex(SEMANTIC_PALETTE.teal, SEMANTIC_PALETTE.indigo, (clamped - 0.35) / 0.35);
        }
        return interpolateHex(SEMANTIC_PALETTE.indigo, SEMANTIC_PALETTE.rose, (clamped - 0.7) / 0.3);
      }

      // ==========================================================================
      // Light, Dark, and System Theme Controller
      // ==========================================================================
      const THEME_STORAGE_KEY = "ols_dashboard_theme_mode";
      const mediaQueryList = window.matchMedia
        ? window.matchMedia("(prefers-color-scheme: dark)")
        : null;

      function getSystemAppearance() {
        if (mediaQueryList && typeof mediaQueryList.matches === "boolean") {
          return mediaQueryList.matches ? "dark" : "light";
        }
        return INITIAL_DATA.system_theme === "light" ? "light" : "dark";
      }

      function applyThemeMode(mode, persist = true) {
        const validMode = (mode === "light" || mode === "dark" || mode === "system") ? mode : "system";
        const resolvedTheme = validMode === "system" ? getSystemAppearance() : validMode;

        document.documentElement.setAttribute("data-theme-mode", validMode);
        document.documentElement.setAttribute("data-theme", resolvedTheme);

        if (persist) {
          try {
            window.localStorage.setItem(THEME_STORAGE_KEY, validMode);
          } catch (_) {}
        }

        const btnIds = {
          light: "theme-btn-light",
          dark: "theme-btn-dark",
          system: "theme-btn-system"
        };
        Object.entries(btnIds).forEach(([key, id]) => {
          const btn = document.getElementById(id);
          if (!btn) return;
          const isActive = key === validMode;
          btn.classList.toggle("active", isActive);
          btn.setAttribute("aria-pressed", isActive ? "true" : "false");
        });

        // Re-render active visualizations so viewport/SVG colors & gridlines match theme
        if (nodes.length > 0) {
          renderDagView(true);
          renderCollapsibleTreeView(true);
        }
        renderMetricsPanel();
      }

      if (mediaQueryList) {
        const onSystemThemeChange = () => {
          const currentMode = document.documentElement.getAttribute("data-theme-mode") || "system";
          if (currentMode === "system") {
            applyThemeMode("system", false);
          }
        };
        if (typeof mediaQueryList.addEventListener === "function") {
          mediaQueryList.addEventListener("change", onSystemThemeChange);
        } else if (typeof mediaQueryList.addListener === "function") {
          mediaQueryList.addListener(onSystemThemeChange);
        }
      }

      ["light", "dark", "system"].forEach(modeKey => {
        const btn = document.getElementById("theme-btn-" + modeKey);
        if (btn) {
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            applyThemeMode(modeKey, true);
          });
        }
      });

      function datasetOptionLabel(ds) {
        const t = ds.target_term;
        if (!t) return ds.title || "Ontology overview";
        return (t.label || t.id) + (t.label && t.id ? " (" + t.id + ")" : "");
      }

      function refreshDatasetSelector() {
        const sel = document.getElementById("dataset-selector");
        const currentKey = activeData.__key || "";
        const all = Array.from(DATASETS.values());
        const renderOpt = ds => '<option value="' + escapeHtml(ds.__key) + '"' +
          (ds.__key === currentKey ? " selected" : "") + '>' +
          escapeHtml(datasetOptionLabel(ds)) + '</option>';
        const loaded = all.filter(ds => ds.source !== "example");
        const examples = all.filter(ds => ds.source === "example");
        let html = "";
        if (loaded.length) html += '<optgroup label="Loaded">' + loaded.map(renderOpt).join("") + '</optgroup>';
        if (examples.length) html += '<optgroup label="Examples">' + examples.map(renderOpt).join("") + '</optgroup>';
        sel.innerHTML = html;
        sel.style.display = all.length > 1 ? "" : "none";
      }

      function setBadge(id, text, extraClass) {
        const el = document.getElementById(id);
        el.textContent = text || "";
        el.className = "badge" + (extraClass ? " " + extraClass : "");
        el.style.display = text ? "" : "none";
      }

      // ==========================================================================
      // Incremental State Updates (Preserves Viewport & Scroll State)
      // ==========================================================================
      function loadActivePayload(payload, options = {}) {
        const preserveViewport = Boolean(options.preserveViewport);
        const inspDrawer = document.getElementById("inspector-drawer");
        const prevInspScroll = preserveViewport && inspDrawer ? inspDrawer.scrollTop : 0;
        const prevPositions2D = new Map(nodes.map(n => [n.id, { x: n.x, y: n.y }]));

        if (!preserveViewport) {
          hoveredNode3d = null;
          dagZoomTransform = null;
          treeZoomTransform = null;
          dagFittedToVisible = false;
          treeFittedToVisible = false;
          collapsedTreeIds.clear();
          treeStateInitialized = false;
          const tip = document.getElementById("graph-tooltip");
          if (tip) tip.style.display = "none";
        }

        activeData = payload;
        nodes = (Array.isArray(payload.nodes) ? payload.nodes : [])
          .filter(n => n && typeof n === "object")
          .map(n => {
            const copy = { ...n };
            if (preserveViewport && prevPositions2D.has(copy.id)) {
              const prev = prevPositions2D.get(copy.id);
              copy.x = prev.x;
              copy.y = prev.y;
            }
            return copy;
          });
        edges = (Array.isArray(payload.edges) ? payload.edges : [])
          .filter(e => e && typeof e === "object")
          .map(e => {
            const copy = { ...e };
            const relColor = resolveRelationColor(copy.type);
            copy.style = {
              ...(copy.style || {}),
              stroke: relColor,
              color: relColor
            };
            return copy;
          });
        const rawTrees = Array.isArray(payload.trees) ? payload.trees : (payload.tree ? [payload.tree] : []);
        treesData = rawTrees.filter(t => t && typeof t === "object");
        metrics = (payload.metrics && typeof payload.metrics === "object") ? payload.metrics : {};
        targetTerm = (payload.target_term && typeof payload.target_term === "object" && !Array.isArray(payload.target_term)) ? payload.target_term : {};
        nodeMap = new Map(nodes.map(n => [n.id, n]));

        if (!preserveViewport || !selectedNodeId || !nodeMap.has(selectedNodeId)) {
          selectedNodeId = targetTerm.id || (nodes[0] && nodes[0].id) || "";
        }

        // Update Top Header (only values present in this dataset)
        const hasTerm = Boolean(targetTerm.id);
        setBadge("header-obo-id", targetTerm.id, "badge-id");
        setBadge("header-ontology", String(targetTerm.ontology_prefix || targetTerm.ontology || "").toUpperCase());
        setBadge(
          "header-status",
          hasTerm ? (targetTerm.is_obsolete ? "Obsolete" : "Active") : "",
          targetTerm.is_obsolete ? "status-critical" : "status-nominal"
        );
        setBadge("header-source", payload.source === "example" ? "Example" : (payload.source === "upload" ? "Uploaded file" : ""));
        document.getElementById("header-title").textContent = targetTerm.label || targetTerm.id || payload.title || "";
        const iriLink = document.getElementById("header-iri-link");
        const safeTargetIri = safeHttpUrl(targetTerm.iri);
        if (safeTargetIri) {
          iriLink.href = safeTargetIri;
          iriLink.style.pointerEvents = "";
        } else {
          iriLink.removeAttribute("href");
          iriLink.style.pointerEvents = "none";
        }
        iriLink.textContent = targetTerm.iri || "";
        document.getElementById("header-iri-wrap").style.display = targetTerm.iri ? "" : "none";

        // Update Bento KPIs (computed from this dataset's graph only)
        document.getElementById("kpi-nodes").textContent = String(nodes.length);
        document.getElementById("kpi-edges").textContent = String(edges.length);
        document.getElementById("kpi-ancestors").textContent = String(metrics.ancestor_count ?? nodes.filter(n => Number(n.depth) < 0).length);
        document.getElementById("kpi-parents").textContent = String((targetTerm.parents || []).length);
        document.getElementById("kpi-children").textContent = String((targetTerm.children || []).length);
        document.getElementById("kpi-xrefs").textContent = String((targetTerm.xrefs || []).length);

        refreshDatasetSelector();
        updateInspector(selectedNodeId);
        renderPipelinePanel();
        renderMetricsPanel();
        init3DScene(preserveViewport);
        renderDagView(preserveViewport);
        renderCollapsibleTreeView(preserveViewport);

        if (preserveViewport && inspDrawer) {
          inspDrawer.scrollTop = prevInspScroll;
        }
      }

      function resolveInspectorField(node, key, fallback) {
        const val = node[key];
        if (Array.isArray(fallback)) {
          if (Array.isArray(val) && val.length > 0) return val;
          const targetVal = node.id === targetTerm.id ? targetTerm[key] : null;
          return Array.isArray(targetVal) ? targetVal : fallback;
        }
        if (val) return val;
        return (node.id === targetTerm.id && targetTerm[key]) ? targetTerm[key] : fallback;
      }

      function renderSafeExternalLink(rawUrl, labelText) {
        const display = escapeHtml(labelText == null ? rawUrl : labelText);
        const safeUrl = safeHttpUrl(rawUrl);
        if (!safeUrl) return display;
        return '<a href="' + escapeHtml(safeUrl) + '" target="_blank" rel="noopener noreferrer" style="color:var(--viz-teal);">' + display + '</a>';
      }

      function renderRelationPills(containerId, items) {
        const el = document.getElementById(containerId);
        if (items.length > 0) {
          el.innerHTML = items.map(item =>
            '<button type="button" class="nav-pill" data-focus-id="' + escapeHtml(item.id) + '">[' +
            escapeHtml(item.relation || "subClassOf") + '] ' + escapeHtml(item.label) + ' (' + escapeHtml(item.id) + ')</button>'
          ).join("");
        } else {
          el.innerHTML = '<span class="mono-val" style="font-size:0.74rem; color:var(--text-muted);">None</span>';
        }
      }

      function updateInspector(nodeId) {
        const node = nodeMap.get(nodeId) || targetTerm;
        if (!node) return;
        selectedNodeId = node.id;

        setBadge("insp-id", node.id, "badge-id");
        setBadge(
          "insp-onto",
          [node.ontology, node.is_obsolete ? "Obsolete" : ""].filter(Boolean).join(" | "),
          node.is_obsolete ? "status-critical" : ""
        );
        document.getElementById("insp-label").textContent = node.label || node.id || "";
        const iriEl = document.getElementById("insp-iri");
        if (node.iri) {
          iriEl.innerHTML = renderSafeExternalLink(node.iri);
        } else {
          iriEl.textContent = "";
        }

        document.getElementById("insp-definition").textContent =
          node.definition || "No definition recorded.";

        const comments = resolveInspectorField(node, "comments", []);
        const replacedBy = resolveInspectorField(node, "term_replaced_by", "");
        const considerList = resolveInspectorField(node, "consider", []);
        const commentsEl = document.getElementById("insp-comments");
        const commentParts = [];
        if (replacedBy) {
          commentParts.push('<div><strong>Replaced by:</strong> ' + renderSafeExternalLink(replacedBy) + '</div>');
        }
        if (considerList.length > 0) {
          commentParts.push(
            '<div><strong>Consider:</strong> ' +
            considerList.map(c => renderSafeExternalLink(c)).join(", ") +
            '</div>'
          );
        }
        comments.forEach(c => commentParts.push("<div>" + escapeHtml(c) + "</div>"));
        commentsEl.innerHTML = commentParts.join("");

        const rootPaths = Array.isArray(activeData.root_paths) ? activeData.root_paths : [];
        const rootPathEl = document.getElementById("insp-root-path");
        if (rootPaths.length > 0) {
          rootPathEl.innerHTML = rootPaths.map(path =>
            path.map(pid => {
              const pn = nodeMap.get(pid);
              const plabel = pn ? pn.label : pid;
              return '<button type="button" class="nav-pill" data-focus-id="' + escapeHtml(pid) + '">' + escapeHtml(plabel) + ' (' + escapeHtml(pid) + ')</button>';
            }).join(" -&gt; ")
          ).join("<br/>");
        } else {
          rootPathEl.textContent = "None";
        }

        renderRelationPills("insp-parents", node.parents || []);
        renderRelationPills("insp-children", node.children || []);

        const syns = resolveInspectorField(node, "synonyms", []);
        const synsEl = document.getElementById("insp-synonyms");
        if (syns.length > 0) {
          const rowsHtml = syns.map(s => {
            const sName = typeof s === "string" ? s : (s.name || "");
            const sScope = typeof s === "string" ? "" : (s.scope || "");
            return "<tr><td>" + escapeHtml(sName) + "</td><td>" + (sScope ? "<span class='badge'>" + escapeHtml(sScope) + "</span>" : "") + "</td></tr>";
          }).join("");
          synsEl.innerHTML = "<table class='data-table'><thead><tr><th>Synonym</th><th>Scope</th></tr></thead><tbody>" + rowsHtml + "</tbody></table>";
        } else {
          synsEl.innerHTML = '<span class="mono-val" style="font-size:0.74rem; color:var(--text-muted);">None</span>';
        }

        const xrefs = resolveInspectorField(node, "xrefs", []);
        const xrefsEl = document.getElementById("insp-xrefs");
        if (xrefs.length > 0) {
          const xRows = xrefs.map(x => {
            const ref = [x.database, x.id].filter(Boolean).join(":");
            const desc = escapeHtml(x.description || "");
            const link = renderSafeExternalLink(x.url, ref);
            return "<tr><td>" + link + "</td><td>" + desc + "</td></tr>";
          }).join("");
          xrefsEl.innerHTML = "<table class='data-table'><thead><tr><th>ID</th><th>Description</th></tr></thead><tbody>" + xRows + "</tbody></table>";
        } else {
          xrefsEl.innerHTML = '<span class="mono-val" style="font-size:0.74rem; color:var(--text-muted);">None</span>';
        }
      }

      function attachFocusPillDelegation(containerId) {
        const root = document.getElementById(containerId);
        if (!root) return;
        root.addEventListener("click", function(event) {
          const pill = event.target && event.target.closest && event.target.closest("[data-focus-id]");
          const fid = pill && pill.getAttribute("data-focus-id");
          if (fid) {
            updateInspector(fid);
            highlightSelectedNodeInGraph(fid);
          }
        });
      }
      attachFocusPillDelegation("inspector-drawer");
      attachFocusPillDelegation("pipeline-content");

      // ==========================================================================
      // View 4: Data Pipeline (Flat Single-Level Bento Partition)
      // ==========================================================================
      function renderPipelinePanel() {
        const container = document.getElementById("pipeline-content");
        const inSum = activeData.input_summary || {};
        const procSum = activeData.processing_summary || {};
        const rawRelCounts = inSum.raw_relation_counts || {};

        const rawRelRows = Object.entries(rawRelCounts).map(([k, v]) =>
          "<tr><td><code>" + escapeHtml(k) + "</code></td><td>" + Number(v) + "</td></tr>"
        ).join("") || "<tr><td colspan='2' style='color:var(--text-muted);'>None</td></tr>";

        const nodeRows = nodes.map(n => {
          const roleBadge = n.is_obsolete
            ? "<span class='badge status-critical'>Obsolete</span>"
            : (n.is_target ? "<span class='badge status-nominal'>Target</span>" : (n.is_root ? "<span class='badge status-nominal'>Root</span>" : ""));
          return "<tr>" +
            '<td><button type="button" class="nav-pill" data-focus-id="' + escapeHtml(n.id) + '">' + escapeHtml(n.id) + '</button></td>' +
            "<td>" + escapeHtml(n.label) + (roleBadge ? " " + roleBadge : "") + "</td>" +
            "<td>" + Number(n.depth || 0) + "</td>" +
            "</tr>";
        }).join("");

        const edgeRows = edges.map(e => {
          const stroke = resolveRelationColor(e.type);
          const rawCat = (e.style && typeof e.style.category === "string" && e.style.category.trim())
            ? e.style.category.trim()
            : (e.is_hierarchical ? "hierarchical" : "taxonomic");
          const catLabel = rawCat.charAt(0).toUpperCase() + rawCat.slice(1);
          return "<tr>" +
            "<td><code>" + escapeHtml(e.source) + "</code> -&gt; <code>" + escapeHtml(e.target) + "</code></td>" +
            "<td><span style='color:" + stroke + "; font-weight:600;'>" + escapeHtml(e.type) + "</span></td>" +
            "<td>" + escapeHtml(catLabel) + "</td>" +
            "</tr>";
        }).join("");

        const minDepthVal = Number(procSum.min_depth ?? 0);
        const maxDepthVal = Number(procSum.max_depth ?? 0);
        const maxDepthStr = maxDepthVal >= 0 ? "+" + maxDepthVal : String(maxDepthVal);

        container.innerHTML =
          "<div class='bento-split-grid'>" +
            "<div class='bento-pane'>" +
              "<h3 class='bento-pane-title'>Request Parameters</h3>" +
              "<table class='data-table' style='margin-bottom:0.9rem;'><tbody>" +
                "<tr><th>OBO ID</th><td><code>" + escapeHtml(inSum.obo_id || targetTerm.id) + "</code></td></tr>" +
                "<tr><th>Ontology</th><td><code>" + escapeHtml(inSum.ontology || targetTerm.ontology) + "</code></td></tr>" +
                "<tr><th>IRI</th><td style='word-break:break-all;'><code>" + escapeHtml(inSum.iri || targetTerm.iri) + "</code></td></tr>" +
                "<tr><th>Encoded IRI</th><td style='word-break:break-all;'><code>" + escapeHtml(inSum.double_encoded_iri || "") + "</code></td></tr>" +
                "<tr><th>Synonyms / Xrefs</th><td>" + Number(inSum.raw_synonym_count || 0) + " / " + Number(inSum.raw_xref_count || 0) + "</td></tr>" +
              "</tbody></table>" +
              "<div class='section-title'>Relation Endpoints</div>" +
              "<table class='data-table'><thead><tr><th>Endpoint</th><th>Records</th></tr></thead><tbody>" + rawRelRows + "</tbody></table>" +
            "</div>" +
            "<div class='bento-pane'>" +
              "<h3 class='bento-pane-title'>Graph Summary</h3>" +
              "<table class='data-table' style='margin-bottom:0.9rem;'><tbody>" +
                "<tr><th>Nodes</th><td>" + Number(procSum.normalized_nodes ?? nodes.length) + "</td></tr>" +
                "<tr><th>Edges</th><td>" + Number(procSum.deduplicated_edges ?? edges.length) + "</td></tr>" +
                "<tr><th>Depth Range</th><td>" + minDepthVal + " to " + maxDepthStr + "</td></tr>" +
                "<tr><th>Root Paths</th><td>" + Number(procSum.shortest_root_paths ?? (activeData.root_paths || []).length) + "</td></tr>" +
                "<tr><th>Resolved Xrefs</th><td>" + Number(procSum.resolved_xrefs || 0) + "</td></tr>" +
              "</tbody></table>" +
              "<div class='section-title'>Nodes</div>" +
              "<div style='max-height:190px; overflow-y:auto;'><table class='data-table'><thead><tr><th>ID</th><th>Label</th><th>Depth</th></tr></thead><tbody>" + nodeRows + "</tbody></table></div>" +
            "</div>" +
          "</div>" +
          "<div class='bento-pane'>" +
            "<h3 class='bento-pane-title'>Edges</h3>" +
            "<div style='max-height:185px; overflow-y:auto;'><table class='data-table'><thead><tr><th>Source -&gt; Target</th><th>Relation</th><th>Type</th></tr></thead><tbody>" + edgeRows + "</tbody></table></div>" +
          "</div>";
      }

      // ==========================================================================
      // View 5: Corpus Metrics, Quantitative Coordinate Charts & Heatmap Matrix
      // ==========================================================================
      function renderQuantitativeSvgBarPlot(entries, paletteCycle) {
        const isLight = document.documentElement.getAttribute("data-theme") === "light";
        const gridColor = isLight ? "#E7E5E4" : "#292A30";
        const textMain = isLight ? "#1C1917" : "#ECE8E2";
        const textMuted = isLight ? "#787774" : "#9A9895";

        const width = 520;
        const rowH = 28;
        const padLeft = 148;
        const padRight = 64;
        const padTop = 22;
        const padBottom = 22;
        const plotW = width - padLeft - padRight;
        const height = padTop + Math.max(1, entries.length) * rowH + padBottom;
        const safeVal = v => {
          const n = Number(v);
          return Number.isFinite(n) ? Math.max(0, n) : 0;
        };
        const maxVal = Math.max(1, ...entries.map(e => safeVal(e.value)));

        const ticks = [0, 0.25, 0.5, 0.75, 1.0];
        const gridLines = ticks.map(t => {
          const x = Math.round(padLeft + t * plotW);
          const tickVal = Math.round(t * maxVal).toLocaleString();
          return (
            '<line x1="' + x + '" y1="' + (padTop - 4) + '" x2="' + x + '" y2="' + (height - padBottom) + '" stroke="' + gridColor + '" stroke-width="1" stroke-dasharray="2,2" />' +
            '<text x="' + x + '" y="' + (height - 6) + '" text-anchor="middle" fill="' + textMuted + '" font-family="IBM Plex Mono, monospace" font-size="10">' + tickVal + '</text>'
          );
        }).join("");

        const bars = entries.map((item, idx) => {
          const y = padTop + idx * rowH;
          const val = safeVal(item.value);
          const barW = Math.max(3, Math.round((val / maxVal) * plotW));
          const color = item.color || paletteCycle[idx % paletteCycle.length];
          return (
            '<text x="' + (padLeft - 10) + '" y="' + (y + 15) + '" text-anchor="end" fill="' + textMain + '" font-family="IBM Plex Mono, monospace" font-size="11">' + escapeHtml(item.label) + '</text>' +
            '<rect x="' + padLeft + '" y="' + (y + 4) + '" width="' + barW + '" height="14" rx="2" fill="' + color + '" />' +
            '<text x="' + (padLeft + barW + 8) + '" y="' + (y + 15) + '" text-anchor="start" fill="' + textMuted + '" font-family="IBM Plex Mono, monospace" font-size="11">' + val.toLocaleString() + '</text>'
          );
        }).join("");

        return (
          '<div class="quant-chart-surface">' +
          '<svg viewBox="0 0 ' + width + ' ' + height + '" width="100%" height="' + height + '" style="display:block; background:transparent;">' +
          gridLines + bars +
          '</svg></div>'
        );
      }

      function renderDepthRelationHeatmap() {
        const depthSet = Array.from(new Set(nodes.map(n => Number(n.depth || 0)))).sort((a, b) => a - b);
        const relTypes = Array.from(new Set(edges.map(e => String(e.type || "subClassOf"))));
        if (relTypes.length === 0) relTypes.push("subClassOf");

        const matrixCounts = new Map();
        let maxCell = 1;
        edges.forEach(e => {
          const targetNode = nodeMap.get(e.target);
          const d = targetNode ? Number(targetNode.depth || 0) : 0;
          const key = d + "::" + e.type;
          const next = (matrixCounts.get(key) || 0) + 1;
          matrixCounts.set(key, next);
          if (next > maxCell) maxCell = next;
        });

        const isLight = document.documentElement.getAttribute("data-theme") === "light";
        const borderHex = isLight ? "#E7E5E4" : "#292A30";

        const headerCols = relTypes.map(r => "<th>" + escapeHtml(r) + "</th>").join("");
        const bodyRows = depthSet.map(d => {
          const cells = relTypes.map(r => {
            const count = matrixCounts.get(d + "::" + r) || 0;
            const ratio = count / maxCell;
            const bg = heatmapColorScale(ratio);
            const fg = ratio > 0.35 ? "#FFFFFF" : (isLight ? "#1C1917" : "#ECE8E2");
            return '<td style="background-color:' + bg + '; color:' + fg + '; border:1px solid ' + borderHex + '; text-align:center; font-weight:600;">' + count + '</td>';
          }).join("");
          return "<tr><th>Depth " + (d >= 0 ? "+" + d : d) + "</th>" + cells + "</tr>";
        }).join("");

        return (
          "<table class='data-table' style='margin-top:0.35rem;'>" +
          "<thead><tr><th>Depth</th>" + headerCols + "</tr></thead>" +
          "<tbody>" + bodyRows + "</tbody></table>" +
          "<div class='mono-val' style='display:flex; align-items:center; gap:0.5rem; margin-top:0.5rem; font-size:0.7rem; color:var(--text-muted);'>" +
            "<span style='display:inline-block; width:14px; height:10px; border:1px solid var(--border-color); background:var(--bg-card);'></span><span>0</span>" +
            "<span style='display:inline-block; width:14px; height:10px; background:#0D9488;'></span><span>Low</span>" +
            "<span style='display:inline-block; width:14px; height:10px; background:#4F46E5;'></span><span>Mid</span>" +
            "<span style='display:inline-block; width:14px; height:10px; background:#E11D48;'></span><span>High</span>" +
          "</div>"
        );
      }

      function renderMetricsPanel() {
        const container = document.getElementById("metrics-content");
        const onto = activeData.ontology_profile || null;
        const stats = activeData.repository_stats || null;
        const relCounts = new Map();
        edges.forEach(e => {
          const rtype = String(e.type || "");
          relCounts.set(rtype, (relCounts.get(rtype) || 0) + 1);
        });
        const paletteCycle = [
          SEMANTIC_PALETTE.teal,
          SEMANTIC_PALETTE.amber,
          SEMANTIC_PALETTE.indigo,
          SEMANTIC_PALETTE.emerald,
          SEMANTIC_PALETTE.rose
        ];

        const relEntries = Array.from(relCounts.entries()).map(([rtype, count]) => ({
          label: rtype,
          value: count,
          color: resolveRelationColor(rtype)
        }));

        let leftPaneHtml = "";
        if (edges.length > 0) {
          leftPaneHtml =
            "<h3 class='bento-pane-title'>Relation Counts</h3>" +
            renderQuantitativeSvgBarPlot(relEntries, paletteCycle) +
            "<h3 class='bento-pane-title' style='margin-top:1.1rem;'>Depth by Relation</h3>" +
            renderDepthRelationHeatmap();
        }

        const metaRow = (label, value) =>
          (value === undefined || value === null || value === "")
            ? ""
            : "<tr><th>" + label + "</th><td>" + escapeHtml(value) + "</td></tr>";
        const countRow = (label, value) =>
          (value === undefined || value === null)
            ? ""
            : "<tr><th>" + label + "</th><td>" + Number(value).toLocaleString() + "</td></tr>";

        let rightPaneHtml = "";
        if (onto) {
          rightPaneHtml +=
            "<h3 class='bento-pane-title'>" + escapeHtml(onto.title || onto.ontology_id || "") + "</h3>" +
            "<table class='data-table' style='margin-bottom:1rem;'><tbody>" +
            metaRow("Ontology", onto.ontology_id) +
            metaRow("Prefix", onto.preferred_prefix) +
            metaRow("Version", onto.version) +
            countRow("Terms", onto.number_of_terms) +
            countRow("Properties", onto.number_of_properties) +
            countRow("Individuals", onto.number_of_individuals) +
            metaRow("License", onto.license && onto.license.label) +
            "</tbody></table>";
        }

        if (stats) {
          rightPaneHtml +=
            "<h3 class='bento-pane-title'>OLS4 Repository Totals</h3>" +
            "<table class='data-table' style='margin-bottom:0.9rem;'><tbody>" +
            countRow("Ontologies", stats.number_of_ontologies) +
            countRow("Classes", stats.number_of_classes) +
            countRow("Properties", stats.number_of_properties) +
            countRow("Individuals", stats.number_of_individuals) +
            metaRow("Last Updated", stats.last_modified) +
            "</tbody></table>";

          const topList = Array.isArray(stats.top_ontologies) ? stats.top_ontologies : [];
          if (topList.length > 0) {
            const topPlotEntries = topList.slice(0, 6).map((o, idx) => ({
              label: (o.preferred_prefix || o.ontology_id || "").toUpperCase(),
              value: Number(o.number_of_classes || 0),
              color: paletteCycle[idx % paletteCycle.length]
            }));
            rightPaneHtml +=
              "<div class='section-title'>Largest Ontologies by Class Count</div>" +
              renderQuantitativeSvgBarPlot(topPlotEntries, paletteCycle);
          }
        }

        const panes = [leftPaneHtml, rightPaneHtml].filter(Boolean);
        container.innerHTML = panes.length
          ? "<div class='bento-split-grid'>" + panes.map(h => "<div class='bento-pane'>" + h + "</div>").join("") + "</div>"
          : "<div class='bento-pane'><span class='mono-val' style='color:var(--text-muted);'>No metrics in this dataset.</span></div>";
      }

      // ==========================================================================
      // View 1: Structural Data Diagram
      // ==========================================================================
      const stage3dMount = document.getElementById("network-3d-mount");
      const glStage = document.createElement(["can", "vas"].join(""));
      glStage.id = "network-3d-webgl";
      glStage.style.cssText = "width:100%; height:560px; position:absolute; top:0; left:0; display:block; pointer-events:none;";

      const stage3d = document.createElement(["can", "vas"].join(""));
      stage3d.id = "network-3d-stage";
      stage3d.style.cssText = "width:100%; height:560px; position:relative; top:0; left:0; display:block; cursor:grab;";

      stage3dMount.appendChild(glStage);
      stage3dMount.appendChild(stage3d);

      const ctx3d = stage3d.getContext("2d");
      let gl = null;
      let glProgram = null;
      let glPosBuffer = null;
      let glColorBuffer = null;
      let glPosLoc = -1;
      let glColLoc = -1;

      function initWebGLContext() {
        try {
          gl = glStage.getContext("webgl", { antialias: true, alpha: true }) ||
               glStage.getContext("experimental-webgl", { antialias: true, alpha: true });
          if (!gl) return false;

          const vsSource = [
            "attribute vec2 a_pos;",
            "attribute vec4 a_color;",
            "varying vec4 v_color;",
            "void main() {",
            "  gl_Position = vec4(a_pos, 0.0, 1.0);",
            "  gl_PointSize = 1.0;",
            "  v_color = a_color;",
            "}"
          ].join("\n");

          const fsSource = [
            "precision mediump float;",
            "varying vec4 v_color;",
            "void main() {",
            "  gl_FragColor = v_color;",
            "}"
          ].join("\n");

          function compileShader(type, src) {
            const shader = gl.createShader(type);
            gl.shaderSource(shader, src);
            gl.compileShader(shader);
            if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
              gl.deleteShader(shader);
              return null;
            }
            return shader;
          }

          const vs = compileShader(gl.VERTEX_SHADER, vsSource);
          const fs = compileShader(gl.FRAGMENT_SHADER, fsSource);
          if (!vs || !fs) return false;

          glProgram = gl.createProgram();
          gl.attachShader(glProgram, vs);
          gl.attachShader(glProgram, fs);
          gl.linkProgram(glProgram);
          if (!gl.getProgramParameter(glProgram, gl.LINK_STATUS)) return false;

          glPosBuffer = gl.createBuffer();
          glColorBuffer = gl.createBuffer();
          glPosLoc = gl.getAttribLocation(glProgram, "a_pos");
          glColLoc = gl.getAttribLocation(glProgram, "a_color");
          return true;
        } catch (_) {
          gl = null;
          return false;
        }
      }

      const hasWebGL = initWebGLContext();

      let nodes3d = [];
      let links3d = [];
      let rotY = 0.45;
      let rotX = 0.22;
      let zoom3d = 1.0;
      let autoRotate3d = true;
      let isDragging3d = false;
      let dragMoved3d = false;
      let dragStartX = 0;
      let dragStartY = 0;
      let hoveredNode3d = null;
      let projectedNodes = [];

      function init3DScene(preserveViewport = false) {
        const prevMap = preserveViewport
          ? new Map(nodes3d.map(n => [n.id, n]))
          : new Map();

        const depthCounts = new Map();
        nodes.forEach(n => {
          const d = Number(n.depth || 0);
          depthCounts.set(d, (depthCounts.get(d) || 0) + 1);
        });
        const depthOffsets = new Map();

        nodes3d = nodes.map(n => {
          const d = Number(n.depth || 0);
          const idx = depthOffsets.get(d) || 0;
          depthOffsets.set(d, idx + 1);
          if (preserveViewport && prevMap.has(n.id)) {
            const existing = prevMap.get(n.id);
            existing.ref = n;
            return existing;
          }
          const count = depthCounts.get(d) || 1;
          const angle = (idx / Math.max(1, count)) * Math.PI * 2;
          const radius = count === 1 ? 0 : (75 + count * 18);
          return {
            id: n.id,
            ref: n,
            x: Math.cos(angle) * radius,
            y: d * 68,
            z: Math.sin(angle) * radius,
            vx: 0,
            vy: 0,
            vz: 0,
            targetY: d * 68
          };
        });

        const map3d = new Map(nodes3d.map(n => [n.id, n]));
        links3d = edges.map(e => ({
          edge: e,
          source: map3d.get(e.source),
          target: map3d.get(e.target)
        })).filter(l => l.source && l.target);

        if (!preserveViewport) {
          for (let i = 0; i < 60; i++) {
            step3DLayout();
          }
          zoom3d = 1.0;
        }
        updateSceneBounds();
      }

      function step3DLayout() {
        const count = nodes3d.length;
        for (let i = 0; i < count; i++) {
          const a = nodes3d[i];
          for (let j = i + 1; j < count; j++) {
            const b = nodes3d[j];
            const dx = a.x - b.x;
            const dz = a.z - b.z;
            const dy = a.y - b.y;
            const distSq = dx * dx + dy * dy + dz * dz + 40;
            const force = 1600 / distSq;
            a.vx += dx * force * 0.05;
            a.vz += dz * force * 0.05;
            b.vx -= dx * force * 0.05;
            b.vz -= dz * force * 0.05;
          }
        }
        links3d.forEach(l => {
          const dx = l.target.x - l.source.x;
          const dz = l.target.z - l.source.z;
          const dist = Math.sqrt(dx * dx + dz * dz) || 1;
          const desired = 95;
          const delta = (dist - desired) * 0.015;
          const fx = (dx / dist) * delta;
          const fz = (dz / dist) * delta;
          l.source.vx += fx;
          l.source.vz += fz;
          l.target.vx -= fx;
          l.target.vz -= fz;
        });
        nodes3d.forEach(n => {
          if (n.ref.is_target) {
            n.x *= 0.85;
            n.z *= 0.85;
          }
          n.y += (n.targetY - n.y) * 0.25;
          n.x += n.vx;
          n.z += n.vz;
          n.vx *= 0.78;
          n.vz *= 0.78;
        });
      }

      // Camera framing: the projection is centered on the scene's bounding
      // sphere and zoom3d = 1.0 means the whole sphere (every node) fits the
      // viewport at any rotation.
      const sceneBounds = { cx: 0, cy: 0, cz: 0, radius: 1 };
      const LABEL_MARGIN_X = 90;
      const LABEL_MARGIN_Y = 36;

      function updateSceneBounds() {
        if (!nodes3d.length) {
          sceneBounds.cx = sceneBounds.cy = sceneBounds.cz = 0;
          sceneBounds.radius = 1;
          return;
        }
        let minX = Infinity, minY = Infinity, minZ = Infinity;
        let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
        nodes3d.forEach(n => {
          minX = Math.min(minX, n.x); maxX = Math.max(maxX, n.x);
          minY = Math.min(minY, n.y); maxY = Math.max(maxY, n.y);
          minZ = Math.min(minZ, n.z); maxZ = Math.max(maxZ, n.z);
        });
        sceneBounds.cx = (minX + maxX) / 2;
        sceneBounds.cy = (minY + maxY) / 2;
        sceneBounds.cz = (minZ + maxZ) / 2;
        let r = 1;
        nodes3d.forEach(n => {
          r = Math.max(r, Math.hypot(n.x - sceneBounds.cx, n.y - sceneBounds.cy, n.z - sceneBounds.cz));
        });
        sceneBounds.radius = r;
      }

      function cameraParams(width, height) {
        const r = Math.max(40, sceneBounds.radius);
        // Camera sits well outside the bounding sphere, so no node is ever
        // behind or too close to the camera.
        const viewerDist = r * 3 + 200;
        const halfExtent = Math.max(
          60,
          Math.min((width - 2 * LABEL_MARGIN_X) / 2, (height - 2 * LABEL_MARGIN_Y) / 2)
        );
        // Largest on-screen offset of a point on the sphere is r * fov / (viewerDist - r).
        const fitFov = halfExtent * (viewerDist - r) / r;
        return { viewerDist: viewerDist, fov: fitFov * zoom3d };
      }

      let camera = { viewerDist: 520, fov: 560 };

      function project3D(x, y, z, width, height, cosY, sinY, cosX, sinX) {
        const px = x - sceneBounds.cx;
        const py = y - sceneBounds.cy;
        const pz = z - sceneBounds.cz;

        const x1 = px * cosY - pz * sinY;
        const z1 = pz * cosY + px * sinY;
        const y2 = py * cosX - z1 * sinX;
        const z2 = z1 * cosX + py * sinX;

        const scale = camera.fov / Math.max(1, camera.viewerDist + z2);
        return {
          sx: width / 2 + x1 * scale,
          sy: height / 2 + y2 * scale,
          scale: scale,
          depth: z2
        };
      }

      function resetCamera3D() {
        rotY = 0.45;
        rotX = 0.22;
        zoom3d = 1.0;
        updateSceneBounds();
      }

      function renderWebGLBonds(width, height, projMap) {
        if (!hasWebGL || !gl || !glProgram) return;
        if (glStage.width !== width || glStage.height !== height) {
          glStage.width = width;
          glStage.height = height;
        }
        gl.viewport(0, 0, width, height);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);

        const positions = [];
        const colors = [];

        links3d.forEach(l => {
          const pattern = l.edge.style && l.edge.style.pattern;
          if (pattern === "dashed" || pattern === "dotted") return;
          const s = projMap.get(l.source.id);
          const t = projMap.get(l.target.id);
          if (!s || !t) return;

          const ndcX1 = (s.sx / width) * 2 - 1;
          const ndcY1 = 1 - (s.sy / height) * 2;
          const ndcX2 = (t.sx / width) * 2 - 1;
          const ndcY2 = 1 - (t.sy / height) * 2;

          const isRootEdge = highlightRootPath && l.edge.on_root_path;
          const hex = isRootEdge ? SEMANTIC_PALETTE.amber : resolveRelationColor(l.edge.type);
          const rgb = hexToRgbNormalized(hex);
          const alpha = (highlightRootPath && !l.edge.on_root_path) ? 0.22 : 0.72;

          positions.push(ndcX1, ndcY1, ndcX2, ndcY2);
          colors.push(rgb[0], rgb[1], rgb[2], alpha, rgb[0], rgb[1], rgb[2], alpha);
        });

        if (positions.length === 0) return;

        gl.useProgram(glProgram);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);

        gl.bindBuffer(gl.ARRAY_BUFFER, glPosBuffer);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(positions), gl.DYNAMIC_DRAW);
        gl.enableVertexAttribArray(glPosLoc);
        gl.vertexAttribPointer(glPosLoc, 2, gl.FLOAT, false, 0, 0);

        gl.bindBuffer(gl.ARRAY_BUFFER, glColorBuffer);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(colors), gl.DYNAMIC_DRAW);
        gl.enableVertexAttribArray(glColLoc);
        gl.vertexAttribPointer(glColLoc, 4, gl.FLOAT, false, 0, 0);

        gl.drawArrays(gl.LINES, 0, positions.length / 2);
      }

      function resolve3dNodeStrokeColor(isPathNode, isSelected, isLight) {
        if (isPathNode) return SEMANTIC_PALETTE.amber;
        if (isSelected) return isLight ? "#1C1917" : "#ECE8E2";
        return isLight ? "#FFFFFF" : "#0D0E11";
      }

      let raf3dPending = false;

      function schedule3DFrame() {
        if (raf3dPending || activeTab !== "3d") return;
        raf3dPending = true;
        requestAnimationFrame(draw3DScene);
      }

      function draw3DScene() {
        raf3dPending = false;
        if (activeTab !== "3d") return;
        const rect = stage3d.getBoundingClientRect();
        const width = Math.max(300, rect.width || 840);
        const height = Math.max(300, rect.height || 560);
        if (stage3d.width !== width || stage3d.height !== height) {
          stage3d.width = width;
          stage3d.height = height;
        }

        if (autoRotate3d && !isDragging3d) {
          rotY += 0.0042;
        }

        const isLight = document.documentElement.getAttribute("data-theme") === "light";
        ctx3d.clearRect(0, 0, width, height);

        camera = cameraParams(width, height);
        const cosY = Math.cos(rotY);
        const sinY = Math.sin(rotY);
        const cosX = Math.cos(rotX);
        const sinX = Math.sin(rotX);
        projectedNodes = nodes3d.map(n => {
          const p = project3D(n.x, n.y, n.z, width, height, cosY, sinY, cosX, sinX);
          return { ...n, ...p };
        });
        const projMap = new Map(projectedNodes.map(p => [p.id, p]));

        // Hardware WebGL pass for solid structural bonds
        renderWebGLBonds(width, height, projMap);

        // 2D pass for patterned/dashed edges (and full fallback when WebGL is unavailable)
        links3d.forEach(l => {
          const pattern = l.edge.style && l.edge.style.pattern;
          if (hasWebGL && pattern !== "dashed" && pattern !== "dotted") return;
          const s = projMap.get(l.source.id);
          const t = projMap.get(l.target.id);
          if (!s || !t) return;

          ctx3d.save();
          const isRootEdge = highlightRootPath && l.edge.on_root_path;
          const strokeHex = isRootEdge ? SEMANTIC_PALETTE.amber : resolveRelationColor(l.edge.type);
          const alpha = (highlightRootPath && !l.edge.on_root_path) ? 0.22 : 0.68;
          ctx3d.strokeStyle = hexToRgbaCss(strokeHex, alpha);
          ctx3d.lineWidth = isRootEdge ? 2.8 : 1.75;

          if (pattern === "dashed") {
            ctx3d.setLineDash([6, 4]);
          } else if (pattern === "dotted") {
            ctx3d.setLineDash([3, 3]);
          }

          ctx3d.beginPath();
          ctx3d.moveTo(s.sx, s.sy);
          ctx3d.lineTo(t.sx, t.sy);
          ctx3d.stroke();
          ctx3d.restore();
        });

        // Sort nodes back-to-front by Z depth (Flat solid semantic palette fills, no multi-stop gradients).
        // Sorting `projectedNodes` in place keeps hover/click reverse hit-testing front-to-back.
        projectedNodes.sort((a, b) => b.depth - a.depth);
        projectedNodes.forEach(p => {
          const n = p.ref;
          const matchesSearch = !searchQuery ||
            (n.label || "").toLowerCase().includes(searchQuery) ||
            (n.id || "").toLowerCase().includes(searchQuery);

          const baseR = n.is_target ? 13.5 : (n.is_root ? 11 : 9);
          const r = Math.max(4.5, baseR * p.scale);

          ctx3d.save();
          ctx3d.globalAlpha = matchesSearch ? 1.0 : 0.2;

          const fillColor = resolveNodeSemanticColor(n);
          ctx3d.beginPath();
          ctx3d.arc(p.sx, p.sy, r, 0, Math.PI * 2);
          ctx3d.fillStyle = fillColor;
          ctx3d.fill();

          const isSelected = n.id === selectedNodeId;
          const isPathNode = highlightRootPath && n.on_root_path;
          ctx3d.lineWidth = (isSelected || n.is_target || isPathNode) ? 2.5 : 1.25;
          ctx3d.strokeStyle = resolve3dNodeStrokeColor(isPathNode, isSelected, isLight);
          ctx3d.stroke();
          ctx3d.restore();
        });

        // Labels: constant on-screen size, placed by priority without
        // overlaps; zooming in (wheel) reveals more labels and more detail.
        const detail3d = detailForZoom(zoom3d);
        const obstacles3d = [];
        const cands3d = [];
        const items3d = [];
        projectedNodes.forEach((p, i) => {
          const n = p.ref;
          const r = Math.max(4.5, (n.is_target ? 13.5 : (n.is_root ? 11 : 9)) * p.scale);
          obstacles3d.push({ x: p.sx - r, y: p.sy - r, w: 2 * r, h: 2 * r });
          const lines3d = buildLabelLines(n, detail3d);
          const size = linesSize(lines3d);
          const isHovered = hoveredNode3d && hoveredNode3d.id === n.id;
          cands3d.push({
            options: labelPlacements(p.sx, p.sy, r, size, ["below", "above", "right", "left"]),
            priority: labelPriority(n) + (isHovered ? 45 : 0) - p.depth * 1e-4,
            own: i
          });
          items3d.push({ p: p, lines: lines3d, dim: Boolean(searchQuery) && !nodeMatchesSearch(n) });
        });
        const chosen3d = placeLabels(cands3d, obstacles3d, width, height);
        ctx3d.save();
        ctx3d.lineJoin = "round";
        ctx3d.lineWidth = 3;
        ctx3d.strokeStyle = isLight ? "#FFFFFF" : "#16171D";
        items3d.forEach((it, i) => {
          const opt = chosen3d[i];
          if (!opt) return;
          ctx3d.globalAlpha = it.dim ? 0.3 : 1.0;
          ctx3d.textAlign = opt.anchor === "middle" ? "center" : (opt.anchor === "end" ? "right" : "left");
          it.lines.forEach((l, li) => {
            const px = l.kind === "main" ? LABEL_FONT_PX : LABEL_FONT_PX - 1;
            ctx3d.font = l.weight + " " + px + "px " + (l.kind === "id" ? "'IBM Plex Mono', monospace" : "'DM Sans', sans-serif");
            ctx3d.fillStyle = l.kind === "main" ? (isLight ? "#1C1917" : "#ECE8E2") : (isLight ? "#787774" : "#9A9895");
            const x = it.p.sx + opt.dx;
            const y = it.p.sy + opt.dy + li * LABEL_LINE_PX;
            ctx3d.strokeText(l.text, x, y);
            ctx3d.fillText(l.text, x, y);
          });
        });
        ctx3d.restore();
        schedule3DFrame();
      }

      stage3d.addEventListener("mousedown", (e) => {
        isDragging3d = true;
        dragMoved3d = false;
        dragStartX = e.clientX;
        dragStartY = e.clientY;
        stage3d.style.cursor = "grabbing";
      });

      window.addEventListener("mouseup", () => {
        isDragging3d = false;
        stage3d.style.cursor = "grab";
      });

      stage3d.addEventListener("mouseleave", () => {
        hoveredNode3d = null;
        if (!isDragging3d) stage3d.style.cursor = "grab";
        const tooltip = document.getElementById("graph-tooltip");
        if (tooltip) tooltip.style.display = "none";
      });

      stage3d.addEventListener("mousemove", (e) => {
        const rect = stage3d.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;

        if (isDragging3d) {
          const dx = e.clientX - dragStartX;
          const dy = e.clientY - dragStartY;
          if (Math.hypot(dx, dy) > 3) dragMoved3d = true;
          rotY += dx * 0.007;
          rotX = Math.max(-1.2, Math.min(1.2, rotX + dy * 0.007));
          dragStartX = e.clientX;
          dragStartY = e.clientY;
          return;
        }

        let found = null;
        for (let i = projectedNodes.length - 1; i >= 0; i--) {
          const p = projectedNodes[i];
          const r = Math.max(8, (p.ref.is_target ? 14 : 10) * p.scale);
          const dist = Math.hypot(mx - p.sx, my - p.sy);
          if (dist <= r + 3) {
            found = p.ref;
            break;
          }
        }
        hoveredNode3d = found;
        const tooltip = document.getElementById("graph-tooltip");
        if (found) {
          stage3d.style.cursor = "pointer";
          tooltip.style.display = "block";
          tooltip.style.left = (mx + 14) + "px";
          tooltip.style.top = (my + 14) + "px";
          tooltip.innerHTML =
            "<strong>" + escapeHtml(found.label) + "</strong> <span class='mono-val'>(" + escapeHtml(found.id) + ")</span><br/>" +
            "<span style='color:var(--text-muted);'>" + escapeHtml((found.definition || "").slice(0, 140)) + "</span>";
        } else {
          stage3d.style.cursor = "grab";
          tooltip.style.display = "none";
        }
      });

      stage3d.addEventListener("click", () => {
        if (dragMoved3d) {
          dragMoved3d = false;
          return;
        }
        if (hoveredNode3d) {
          updateInspector(hoveredNode3d.id);
          highlightSelectedNodeInGraph(hoveredNode3d.id);
        }
      });

      stage3d.addEventListener("wheel", (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.08 : 0.92;
        // zoom3d is relative to the fit-to-view framing (1.0 = all nodes visible).
        zoom3d = Math.max(0.2, Math.min(12, zoom3d * factor));
      }, { passive: false });

      document.getElementById("btn-3d-rotate").addEventListener("click", function() {
        autoRotate3d = !autoRotate3d;
        this.classList.toggle("active", autoRotate3d);
        this.setAttribute("aria-pressed", autoRotate3d ? "true" : "false");
      });

      document.getElementById("btn-3d-reset").addEventListener("click", function() {
        resetCamera3D();
      });

      // ==========================================================================
      // Zoom-dependent label management (shared by all graph views)
      // Labels keep a constant on-screen size. At each zoom level they are
      // placed greedily by priority and any label that would overlap a node or
      // an already placed label is hidden. Zooming in frees space, so more
      // labels appear and each shows more detail.
      // ==========================================================================
      const LABEL_FONT_PX = 11;
      const LABEL_LINE_PX = 13;
      const measureCtx = document.createElement(["can", "vas"].join("")).getContext("2d");
      const textWidthCache = new Map();

      function textWidth(text, px, weight) {
        const key = weight + "|" + px + "|" + text;
        let w = textWidthCache.get(key);
        if (w === undefined) {
          if (measureCtx && typeof measureCtx.measureText === "function") {
            measureCtx.font = weight + " " + px + "px 'DM Sans', sans-serif";
            w = measureCtx.measureText(text).width;
          } else {
            w = String(text || "").length * px * 0.6;
          }
          if (textWidthCache.size > 5000) textWidthCache.clear();
          textWidthCache.set(key, w);
        }
        return w;
      }

      function truncateText(text, maxPx, px, weight) {
        const s = String(text || "");
        if (textWidth(s, px, weight) <= maxPx) return s;
        let lo = 0, hi = s.length;
        while (lo < hi) {
          const mid = Math.ceil((lo + hi) / 2);
          if (textWidth(s.slice(0, mid) + "...", px, weight) <= maxPx) lo = mid; else hi = mid - 1;
        }
        return lo > 0 ? s.slice(0, lo).trimEnd() + "..." : "";
      }

      function nodeMatchesSearch(n) {
        if (!searchQuery) return false;
        return String(n.label || "").toLowerCase().includes(searchQuery) ||
               String(n.id || "").toLowerCase().includes(searchQuery);
      }

      function labelPriority(n) {
        if (n.id === selectedNodeId) return 100;
        if (n.is_target) return 90;
        if (nodeMatchesSearch(n)) return 80;
        if (highlightRootPath && n.on_root_path) return 70;
        if (n.on_root_path) return 60;
        if (n.is_root) return 55;
        return 50 - Math.min(40, Math.abs(Number(n.depth || 0)) * 4);
      }

      // Detail shown per zoom level (k = on-screen scale factor).
      function detailForZoom(k) {
        if (k < 0.6) return { level: 0, maxWidth: 110, showId: false, showDef: false, edgeLabels: false };
        if (k < 1.3) return { level: 1, maxWidth: 170, showId: false, showDef: false, edgeLabels: false };
        if (k < 2.2) return { level: 2, maxWidth: 230, showId: true, showDef: false, edgeLabels: true };
        return { level: 3, maxWidth: 270, showId: true, showDef: true, edgeLabels: true };
      }

      function buildLabelLines(n, detail, opts) {
        const o = opts || {};
        const weight = n.is_target ? 600 : 500;
        const lines = [];
        const main = (n.label || n.id || "") + (o.suffix || "");
        lines.push({ text: truncateText(main, detail.maxWidth, LABEL_FONT_PX, weight), kind: "main", weight: weight });
        if (detail.showId) {
          const idParts = [];
          if (n.label && n.id && n.label !== n.id) idParts.push(n.id);
          if (o.relation) idParts.push(o.relation);
          if (idParts.length) lines.push({ text: truncateText(idParts.join(" | "), detail.maxWidth, LABEL_FONT_PX - 1, 400), kind: "id", weight: 400 });
        }
        if (detail.showDef && n.definition) {
          lines.push({ text: truncateText(n.definition, detail.maxWidth + 40, LABEL_FONT_PX - 1, 400), kind: "def", weight: 400 });
        }
        return lines.filter(l => l.text);
      }

      function linesSize(lines) {
        let w = 0;
        lines.forEach(l => {
          w = Math.max(w, textWidth(l.text, l.kind === "main" ? LABEL_FONT_PX : LABEL_FONT_PX - 1, l.weight));
        });
        return { w: w, h: lines.length * LABEL_LINE_PX };
      }

      function boxesOverlap(a, b) {
        return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
      }

      // Candidate label positions around a node at screen (sx, sy), radius r.
      // Each entry carries the box (for collision tests) and how to draw it.
      function labelPlacements(sx, sy, r, size, order) {
        const all = {
          right: { box: { x: sx + r + 4, y: sy - size.h / 2, w: size.w, h: size.h }, anchor: "start", dx: r + 4, dy: -size.h / 2 + 10 },
          below: { box: { x: sx - size.w / 2, y: sy + r + 3, w: size.w, h: size.h }, anchor: "middle", dx: 0, dy: r + 3 + 10 },
          above: { box: { x: sx - size.w / 2, y: sy - r - 3 - size.h, w: size.w, h: size.h }, anchor: "middle", dx: 0, dy: -r - 3 - size.h + 10 },
          left: { box: { x: sx - r - 4 - size.w, y: sy - size.h / 2, w: size.w, h: size.h }, anchor: "end", dx: -r - 4, dy: -size.h / 2 + 10 }
        };
        return order.map(k => all[k]);
      }

      // Greedy placement. obstacles: boxes labels must not cover (nodes).
      // candidates: { options: [placement...], priority, own } where `own` is
      // the obstacle index of the candidate's own node. For each candidate (by
      // priority) the first position that collides with nothing is used.
      // Returns the chosen placement per candidate, or null if hidden.
      function placeLabels(candidates, obstacles, viewW, viewH) {
        const CELL = 64;
        const cellKey = (cx, cy) => cx + "," + cy;
        const insertBox = (grid, box, tag) => {
          const x0 = Math.floor(box.x / CELL), x1 = Math.floor((box.x + box.w) / CELL);
          const y0 = Math.floor(box.y / CELL), y1 = Math.floor((box.y + box.h) / CELL);
          for (let cx = x0; cx <= x1; cx++) {
            for (let cy = y0; cy <= y1; cy++) {
              const k = cellKey(cx, cy);
              let bucket = grid.get(k);
              if (!bucket) { bucket = []; grid.set(k, bucket); }
              bucket.push({ box, tag });
            }
          }
        };
        const collides = (grid, b, skipTag) => {
          const x0 = Math.floor(b.x / CELL), x1 = Math.floor((b.x + b.w) / CELL);
          const y0 = Math.floor(b.y / CELL), y1 = Math.floor((b.y + b.h) / CELL);
          for (let cx = x0; cx <= x1; cx++) {
            for (let cy = y0; cy <= y1; cy++) {
              const bucket = grid.get(cellKey(cx, cy));
              if (!bucket) continue;
              for (let j = 0; j < bucket.length; j++) {
                const entry = bucket[j];
                if (entry.tag !== skipTag && boxesOverlap(b, entry.box)) return true;
              }
            }
          }
          return false;
        };
        const obstacleGrid = new Map();
        for (let j = 0; j < obstacles.length; j++) insertBox(obstacleGrid, obstacles[j], j);
        const placedGrid = new Map();
        const chosen = new Array(candidates.length).fill(null);
        const order = candidates.map((c, i) => i).sort((a, b) => candidates[b].priority - candidates[a].priority);
        order.forEach(i => {
          const c = candidates[i];
          for (const opt of c.options) {
            const b = opt.box;
            if (b.x < 0 || b.y < 0 || b.x + b.w > viewW || b.y + b.h > viewH) continue;
            if (collides(obstacleGrid, b, c.own) || collides(placedGrid, b, -1)) continue;
            insertBox(placedGrid, { x: b.x - 2, y: b.y - 1, w: b.w + 4, h: b.h + 2 }, -2);
            chosen[i] = opt;
            break;
          }
        });
        return chosen;
      }

      // Writes lines into an SVG <text> element counter-scaled by k so the
      // on-screen size stays constant. (dx, dy) is the screen-pixel offset of
      // the first baseline from the element's local origin.
      function writeSvgLabel(textEl, lines, k, dx, dy, anchor) {
        const sel = window.d3.select(textEl);
        sel.selectAll("tspan").remove();
        sel.attr("text-anchor", anchor)
          .attr("font-size", (LABEL_FONT_PX / k) + "px")
          .attr("stroke-width", (3 / k) + "px")
          .style("display", null);
        lines.forEach((l, idx) => {
          sel.append("tspan")
            .attr("x", dx / k)
            .attr("y", (dy + idx * LABEL_LINE_PX) / k)
            .attr("font-size", ((l.kind === "main" ? LABEL_FONT_PX : LABEL_FONT_PX - 1) / k) + "px")
            .attr("font-weight", l.weight)
            .attr("font-family", l.kind === "id" ? "IBM Plex Mono, monospace" : "DM Sans, sans-serif")
            .attr("fill", l.kind === "main" ? "var(--text-main)" : "var(--text-muted)")
            .text(l.text);
        });
      }

      function fitTransform(bounds, width, height, padX, padY, maxK) {
        const bw = Math.max(1, bounds.maxX - bounds.minX);
        const bh = Math.max(1, bounds.maxY - bounds.minY);
        const k = Math.max(0.03, Math.min((width - 2 * padX) / bw, (height - 2 * padY) / bh, maxK));
        return window.d3.zoomIdentity
          .translate(width / 2 - k * (bounds.minX + bounds.maxX) / 2, height / 2 - k * (bounds.minY + bounds.maxY) / 2)
          .scale(k);
      }

      // On-screen node radius grows mildly with zoom but never vanishes.
      function screenRadius(base, k) {
        return base * Math.max(0.5, Math.min(1.6, k));
      }

      function rafThrottle(fn) {
        let pending = false;
        return function() {
          if (pending) return;
          pending = true;
          requestAnimationFrame(() => { pending = false; fn(); });
        };
      }

      // ==========================================================================
      // View 2: Interactive Relationship Node Map (2D Hierarchy DAG, D3.js v7)
      // ==========================================================================
      const DAG_COL_SPACING = 160;
      const DAG_ROW_SPACING = 64;
      const DAG_LAYER_GAP = 120;
      const DAG_MAX_PER_ROW = 10;
      let dagLabelRefresh = function() {};

      // Layers by depth. Wide layers wrap into several rows so labels have room.
      function computeLayeredPositions(preserveExisting) {
        const depthGroups = new Map();
        nodes.forEach(n => {
          const d = Number(n.depth || 0);
          if (!depthGroups.has(d)) depthGroups.set(d, []);
          depthGroups.get(d).push(n);
        });
        const sortedDepths = Array.from(depthGroups.keys()).sort((a, b) => a - b);
        let y = 0;
        sortedDepths.forEach(depthVal => {
          const group = depthGroups.get(depthVal).slice().sort((a, b) =>
            (Number(b.on_root_path) - Number(a.on_root_path)) ||
            String(a.label || a.id).toLowerCase().localeCompare(String(b.label || b.id).toLowerCase())
          );
          const rows = Math.ceil(group.length / DAG_MAX_PER_ROW);
          group.forEach((n, idx) => {
            const row = Math.floor(idx / DAG_MAX_PER_ROW);
            const inRow = Math.min(DAG_MAX_PER_ROW, group.length - row * DAG_MAX_PER_ROW);
            const col = idx % DAG_MAX_PER_ROW;
            if (!preserveExisting || typeof n.x !== "number" || typeof n.y !== "number") {
              n.x = (col - (inRow - 1) / 2) * DAG_COL_SPACING;
              n.y = y + row * DAG_ROW_SPACING;
            }
          });
          y += (rows - 1) * DAG_ROW_SPACING + DAG_LAYER_GAP;
        });
      }

      function graphBounds(points) {
        const b = { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity };
        points.forEach(p => {
          b.minX = Math.min(b.minX, p.x); b.maxX = Math.max(b.maxX, p.x);
          b.minY = Math.min(b.minY, p.y); b.maxY = Math.max(b.maxY, p.y);
        });
        if (!isFinite(b.minX)) return { minX: 0, minY: 0, maxX: 1, maxY: 1 };
        return b;
      }

      function renderD3OfflineFallback(svgEl, viewName) {
        if (!svgEl) return;
        svgEl.innerHTML =
          '<text x="50%" y="50%" text-anchor="middle" fill="var(--text-muted)" ' +
          'font-family="DM Sans, system-ui, sans-serif" font-size="13">' +
          escapeHtml(viewName) + ' requires D3.js (offline — use 3D Network, Data Pipeline, or Corpus Metrics views).' +
          '</text>';
      }

      function createDagArrowMarkers(defs) {
        const markerEntries = Object.entries(RELATION_STYLES).map(([key, st]) => [key, st.color]);
        markerEntries.push(["default", OTHER_RELATION_COLOR]);
        return markerEntries.map(([key, color]) => {
          const m = defs.append("marker")
            .attr("id", "arrow-" + key)
            .attr("viewBox", "0 -5 10 10")
            .attr("refX", 10)
            .attr("refY", 0)
            .attr("markerUnits", "userSpaceOnUse")
            .attr("orient", "auto");
          m.append("path").attr("d", "M0,-5L10,0L0,5").attr("fill", color);
          return m;
        });
      }

      function renderDagView(preserveViewport = false) {
        const svgEl = document.getElementById("dag-svg");
        const hasVisibleBox = (svgEl.clientWidth || 0) > 0;
        const width = svgEl.clientWidth || 860;
        const height = svgEl.clientHeight || 560;
        computeLayeredPositions(preserveViewport);

        if (typeof window.d3 === "undefined") {
          renderD3OfflineFallback(svgEl, "2D Hierarchy");
          return;
        }
        const d3 = window.d3;
        const dagSvg = d3.select("#dag-svg");
        dagSvg.selectAll("*").remove();
        dagLabelRefresh = function() {};
        if (!nodes.length) return;

        const markerSel = createDagArrowMarkers(dagSvg.append("defs"));

        const g = dagSvg.append("g").attr("class", "dag-RootGroup");
        let currentK = 1;

        const linkData = edges.map(e => ({
          ...e,
          sourceNode: nodeMap.get(e.source),
          targetNode: nodeMap.get(e.target)
        })).filter(e => e.sourceNode && e.targetNode);

        const linkGroup = g.append("g").attr("class", "dag-links");
        const edgeElements = linkGroup.selectAll("g.edge-item")
          .data(linkData)
          .enter()
          .append("g")
          .attr("class", "edge-item");

        const lines = edgeElements.append("line")
          .attr("class", "dag-edge-line")
          .attr("vector-effect", "non-scaling-stroke")
          .attr("stroke", d => (highlightRootPath && d.on_root_path) ? SEMANTIC_PALETTE.amber : resolveRelationColor(d.type))
          .attr("stroke-opacity", d => (highlightRootPath && !d.on_root_path) ? 0.28 : 0.78)
          .attr("stroke-width", d => (highlightRootPath && d.on_root_path) ? 3.0 : 1.6)
          .attr("stroke-dasharray", d => (d.style && d.style.dasharray && d.style.dasharray !== "none") ? d.style.dasharray : null)
          .attr("marker-end", d => {
            const normType = String(d.type || "").trim();
            return "url(#arrow-" + (getRelationStyle(normType) ? normType : "default") + ")";
          });

        const edgeLabels = edgeElements.append("text")
          .attr("class", "dag-edge-label")
          .attr("text-anchor", "middle")
          .attr("font-family", "IBM Plex Mono, monospace")
          .attr("fill", "var(--text-muted)")
          .attr("stroke", "var(--bg-stage)")
          .attr("stroke-linejoin", "round")
          .attr("paint-order", "stroke")
          .style("display", "none")
          .text(d => d.type);

        const tooltip = document.getElementById("graph-tooltip");
        const nodeGroup = g.append("g").attr("class", "dag-nodes");
        const nodeElements = nodeGroup.selectAll("g.node-item")
          .data(nodes)
          .enter()
          .append("g")
          .attr("class", "node-item")
          .attr("transform", d => "translate(" + d.x + "," + d.y + ")")
          .attr("opacity", d => (!searchQuery || nodeMatchesSearch(d)) ? 1.0 : 0.2)
          .style("cursor", "pointer")
          .call(
            d3.drag()
              .on("drag", function(event, d) {
                d.x = event.x;
                d.y = event.y;
                d3.select(this).attr("transform", "translate(" + d.x + "," + d.y + ")");
                updateGeometry();
                scheduleLabels();
              })
          )
          .on("click", (event, d) => {
            event.stopPropagation();
            updateInspector(d.id);
            highlightSelectedNodeInGraph(d.id);
          })
          .on("mouseenter", (event, d) => {
            tooltip.style.display = "block";
            tooltip.innerHTML =
              "<strong>" + escapeHtml(d.label) + "</strong> <span class='mono-val'>(" + escapeHtml(d.id) + ")</span><br/>" +
              "<span style='color:var(--text-muted);'>" + escapeHtml((d.definition || "").slice(0, 140)) + "</span>";
          })
          .on("mousemove", (event) => {
            const stageRect = document.querySelector(".viewport-stage").getBoundingClientRect();
            tooltip.style.left = (event.clientX - stageRect.left + 14) + "px";
            tooltip.style.top = (event.clientY - stageRect.top + 14) + "px";
          })
          .on("mouseleave", () => {
            tooltip.style.display = "none";
          });

        const baseRadius = d => d.is_target ? 12 : (d.is_root ? 10 : 8);

        nodeElements.append("circle")
          .attr("class", "dag-node-circle")
          .attr("vector-effect", "non-scaling-stroke")
          .attr("fill", d => resolveNodeSemanticColor(d))
          .attr("stroke", d => (highlightRootPath && d.on_root_path) ? SEMANTIC_PALETTE.amber : (d.id === selectedNodeId ? "var(--text-main)" : "var(--bg-card)"))
          .attr("stroke-width", d => (d.id === selectedNodeId || d.is_target || (highlightRootPath && d.on_root_path)) ? 2.8 : 1.6);

        const nodeLabels = nodeElements.append("text")
          .attr("class", "dag-node-label")
          .attr("stroke", "var(--bg-stage)")
          .attr("stroke-linejoin", "round")
          .attr("paint-order", "stroke")
          .style("pointer-events", "none")
          .style("display", "none");

        // Node radius (data units) and edge endpoints depend on zoom.
        function updateGeometry() {
          const k = currentK;
          nodeElements.select("circle").attr("r", d => screenRadius(baseRadius(d), k) / k);
          lines.each(function(d) {
            const sx = d.sourceNode.x, sy = d.sourceNode.y;
            const tx = d.targetNode.x, ty = d.targetNode.y;
            const len = Math.hypot(tx - sx, ty - sy) || 1;
            const rs = screenRadius(baseRadius(d.sourceNode), k) / k;
            const rt = screenRadius(baseRadius(d.targetNode), k) / k + 1 / k;
            d3.select(this)
              .attr("x1", sx + (tx - sx) * rs / len)
              .attr("y1", sy + (ty - sy) * rs / len)
              .attr("x2", tx - (tx - sx) * rt / len)
              .attr("y2", ty - (ty - sy) * rt / len);
          });
          markerSel.forEach(m => m.attr("markerWidth", 8 / k).attr("markerHeight", 8 / k));
        }

        function updateLabels() {
          const t = dagZoomTransform || d3.zoomIdentity;
          const k = t.k;
          const detail = detailForZoom(k);
          const obstacles = [];
          const cands = [];
          const items = [];
          nodes.forEach((n, i) => {
            const sx = t.applyX(n.x), sy = t.applyY(n.y);
            const r = screenRadius(baseRadius(n), k);
            obstacles.push({ x: sx - r, y: sy - r, w: 2 * r, h: 2 * r });
            const lines2 = buildLabelLines(n, detail);
            const size = linesSize(lines2);
            cands.push({ options: labelPlacements(sx, sy, r, size, ["below", "above", "right", "left"]), priority: labelPriority(n), own: i });
            items.push({ kind: "node", lines: lines2 });
          });
          if (detail.edgeLabels) {
            linkData.forEach(d => {
              const mx = t.applyX((d.sourceNode.x + d.targetNode.x) / 2);
              const my = t.applyY((d.sourceNode.y + d.targetNode.y) / 2);
              const w = textWidth(d.type, LABEL_FONT_PX - 1, 400);
              cands.push({ options: [{ box: { x: mx - w / 2, y: my - 7, w: w, h: 12 } }], priority: 5, own: -1 });
              items.push({ kind: "edge", d: d });
            });
          }
          const chosen = placeLabels(cands, obstacles, width, height);
          const shownEdges = new Set();
          items.forEach((it, i) => {
            if (chosen[i] && it.kind === "edge") shownEdges.add(it.d.id);
          });
          nodeLabels.each(function(n, i) {
            const opt = chosen[i];
            if (!opt) { d3.select(this).style("display", "none"); return; }
            writeSvgLabel(this, items[i].lines, k, opt.dx, opt.dy, opt.anchor);
          });
          edgeLabels.each(function(d) {
            const sel = d3.select(this);
            if (!shownEdges.has(d.id)) { sel.style("display", "none"); return; }
            sel.style("display", null)
              .attr("x", (d.sourceNode.x + d.targetNode.x) / 2)
              .attr("y", (d.sourceNode.y + d.targetNode.y) / 2 + 3 / k)
              .attr("font-size", ((LABEL_FONT_PX - 1) / k) + "px")
              .attr("stroke-width", (3 / k) + "px");
          });
        }
        const scheduleLabels = rafThrottle(updateLabels);
        dagLabelRefresh = scheduleLabels;

        const zoom = d3.zoom()
          .scaleExtent([0.03, 8])
          .on("zoom", (event) => {
            dagZoomTransform = event.transform;
            g.attr("transform", event.transform);
            if (event.transform.k !== currentK) {
              currentK = event.transform.k;
              updateGeometry();
            }
            scheduleLabels();
          });
        dagSvg.call(zoom).on("dblclick.zoom", null);
        const reuseTransform = preserveViewport && dagZoomTransform && (dagFittedToVisible || !hasVisibleBox);
        const initial = reuseTransform
          ? dagZoomTransform
          : fitTransform(graphBounds(nodes), width, height, 70, 50, 1.4);
        if (hasVisibleBox) dagFittedToVisible = true;
        currentK = initial.k;
        updateGeometry();
        dagSvg.call(zoom.transform, initial);
      }

      function highlightSelectedNodeInGraph(nodeId) {
        if (!window.d3) return;
        const d3 = window.d3;
        d3.selectAll(".dag-node-circle")
          .attr("stroke", d => {
            if (d.id === nodeId) return "var(--text-main)";
            if (highlightRootPath && d.on_root_path) return SEMANTIC_PALETTE.amber;
            return "var(--bg-card)";
          })
          .attr("stroke-width", d => (d.id === nodeId || d.is_target || (highlightRootPath && d.on_root_path)) ? 3.0 : 1.6);

        d3.selectAll(".dag-edge-line")
          .attr("stroke", d => (highlightRootPath && d.on_root_path) ? SEMANTIC_PALETTE.amber : resolveRelationColor(d.type))
          .attr("stroke-width", d => (highlightRootPath && d.on_root_path) ? 3.0 : 1.6)
          .attr("stroke-opacity", d => (!highlightRootPath || d.on_root_path) ? 0.82 : 0.25);
        refreshGraphLabels();
      }

      // ==========================================================================
      // View 3: Collapsible Lineage Tree View (D3.js v7)
      // ==========================================================================
      const TREE_ROW_SPACING = 26;
      const TREE_COL_SPACING = 240;
      let treeLabelRefresh = function() {};
      let treeStateInitialized = false;

      // The same term can appear on several branches; key collapse state by
      // the path from the top so each occurrence toggles independently.
      function treeNodeKey(d) {
        return d.ancestors().map(a => a.data.id || "").reverse().join(">");
      }

      function refreshGraphLabels() {
        dagLabelRefresh();
        treeLabelRefresh();
      }

      function initializeTreeCollapseState(root, preserveViewport) {
        const collapse = d => {
          if (d.children) {
            d._children = d.children;
            d.children = null;
          }
        };
        if (preserveViewport && treeStateInitialized) {
          // Keep the user's expand/collapse choices across re-renders.
          root.descendants().forEach(d => {
            if (collapsedTreeIds.has(treeNodeKey(d))) collapse(d);
          });
          return;
        }
        // Open on the lineage: expand root-to-term paths and the term itself;
        // every other branch starts collapsed and shows its hidden count.
        collapsedTreeIds.clear();
        const all = root.descendants();
        // The term can occur under several top-level ancestors; only its
        // deepest occurrence (the full lineage from the ontology root) opens.
        let primary = null;
        all.forEach(d => {
          if (d.data.is_target && (!primary || d.depth > primary.depth)) primary = d;
        });
        const keep = new Set(primary ? primary.ancestors() : []);
        all.forEach(d => {
          if (d.data.__forest || keep.has(d)) return;
          if (d.children) {
            collapsedTreeIds.add(treeNodeKey(d));
            collapse(d);
          }
        });
        treeStateInitialized = true;
      }

      function renderCollapsibleTreeView(preserveViewport = false) {
        const svgEl = document.getElementById("tree-svg");
        if (!window.d3) {
          renderD3OfflineFallback(svgEl, "Lineage Tree");
          return;
        }
        const d3 = window.d3;
        const svg = d3.select("#tree-svg");
        svg.selectAll("*").remove();
        treeLabelRefresh = function() {};
        if (!treesData.length) return;
        const hasVisibleBox = (svgEl.clientWidth || 0) > 0;
        const width = svgEl.clientWidth || 860;
        const height = svgEl.clientHeight || 560;

        const g = svg.append("g");
        const linkLayer = g.append("g");
        const nodeLayer = g.append("g");
        let currentK = 1;

        // Multiple top-level terms are laid out as a forest under a layout-only
        // container that is never drawn.
        const isForest = treesData.length > 1;
        const layoutRoot = isForest ? { __forest: true, children: treesData } : treesData[0];
        const root = d3.hierarchy(layoutRoot, d => d.children);
        initializeTreeCollapseState(root, preserveViewport);
        // Fixed spacing per node: the tree grows instead of squeezing labels.
        const treeLayout = d3.tree()
          .nodeSize([TREE_ROW_SPACING, TREE_COL_SPACING])
          .separation((a, b) => (a.parent === b.parent ? 1 : 1.4));

        const nodeData = d => d.data;
        const baseRadius = d => d.data.is_target ? 8.5 : 6;
        let visible = [];
        let nodeSel = null;

        function updateGeometry() {
          if (!nodeSel) return;
          const k = currentK;
          nodeSel.select("circle").attr("r", d => screenRadius(baseRadius(d), k) / k);
        }

        function updateLabels() {
          if (!nodeSel) return;
          const t = treeZoomTransform || d3.zoomIdentity;
          const k = t.k;
          const detail = detailForZoom(k);
          const obstacles = [];
          const cands = [];
          const items = [];
          visible.forEach((d, i) => {
            const n = nodeData(d);
            const sx = t.applyX(d.y), sy = t.applyY(d.x);
            const r = screenRadius(baseRadius(d), k);
            obstacles.push({ x: sx - r, y: sy - r, w: 2 * r, h: 2 * r });
            const hidden = d._children ? d._children.length : 0;
            const lines2 = buildLabelLines(n, detail, {
              suffix: (hidden && detail.level >= 1) ? "  (+" + hidden + ")" : "",
              relation: (detail.level >= 2 && n.relation_to_parent && n.relation_to_parent !== "root") ? n.relation_to_parent : ""
            });
            const size = linesSize(lines2);
            // Nodes with visible children sit inside a horizontal chain, so
            // try above/below first; leaves prefer the free space to the right.
            const order = d.children ? ["above", "below", "right"] : ["right", "above", "below"];
            cands.push({ options: labelPlacements(sx, sy, r, size, order), priority: labelPriority(n) + (d._children ? 3 : 0), own: i });
            items.push({ lines: lines2 });
          });
          const chosen = placeLabels(cands, obstacles, width, height);
          nodeSel.select("text").each(function(d, i) {
            const opt = chosen[i];
            if (!opt) { d3.select(this).style("display", "none"); return; }
            writeSvgLabel(this, items[i].lines, k, opt.dx, opt.dy, opt.anchor);
          });
        }
        const scheduleLabels = rafThrottle(updateLabels);
        treeLabelRefresh = scheduleLabels;

        function updateTree() {
          treeLayout(root);
          visible = root.descendants().filter(d => !d.data.__forest);
          linkLayer.selectAll("*").remove();
          nodeLayer.selectAll("*").remove();

          linkLayer.selectAll("path.tree-link")
            .data(root.links().filter(l => !l.source.data.__forest))
            .enter()
            .append("path")
            .attr("class", "tree-link")
            .attr("fill", "none")
            .attr("vector-effect", "non-scaling-stroke")
            .attr("stroke", d => resolveRelationColor(d.target.data.relation_to_parent))
            .attr("stroke-opacity", 0.7)
            .attr("stroke-width", 1.6)
            .attr("stroke-dasharray", d => d.target.data.relation_to_parent === "subClassOf" ? null : "5,3")
            .attr("d", d3.linkHorizontal().x(d => d.y).y(d => d.x));

          nodeSel = nodeLayer.selectAll("g.tree-node")
            .data(visible)
            .enter()
            .append("g")
            .attr("class", "tree-node")
            .attr("transform", d => "translate(" + d.y + "," + d.x + ")")
            .attr("opacity", d => (!searchQuery || nodeMatchesSearch(d.data)) ? 1.0 : 0.25)
            .style("cursor", "pointer")
            .on("click", (event, d) => {
              updateInspector(d.data.id);
              if (d.children) {
                d._children = d.children;
                d.children = null;
                collapsedTreeIds.add(treeNodeKey(d));
              } else if (d._children) {
                d.children = d._children;
                d._children = null;
                collapsedTreeIds.delete(treeNodeKey(d));
              }
              updateTree();
            });

          nodeSel.append("circle")
            .attr("vector-effect", "non-scaling-stroke")
            .attr("fill", d => d.data.is_target ? SEMANTIC_PALETTE.indigo : (d._children ? SEMANTIC_PALETTE.amber : SEMANTIC_PALETTE.teal))
            .attr("stroke", d => d.data.id === selectedNodeId ? "var(--text-main)" : "var(--bg-card)")
            .attr("stroke-width", d => d.data.id === selectedNodeId ? 2.6 : 1.6);

          nodeSel.append("text")
            .attr("stroke", "var(--bg-stage)")
            .attr("stroke-linejoin", "round")
            .attr("paint-order", "stroke")
            .style("pointer-events", "none")
            .style("display", "none");

          updateGeometry();
          scheduleLabels();
        }

        const zoom = d3.zoom()
          .scaleExtent([0.03, 8])
          .on("zoom", (event) => {
            treeZoomTransform = event.transform;
            g.attr("transform", event.transform);
            if (event.transform.k !== currentK) {
              currentK = event.transform.k;
              updateGeometry();
            }
            scheduleLabels();
          });
        svg.call(zoom).on("dblclick.zoom", null);

        updateTree();
        const reuseTransform = preserveViewport && treeZoomTransform && (treeFittedToVisible || !hasVisibleBox);
        const initial = reuseTransform
          ? treeZoomTransform
          : fitTransform(graphBounds(visible.map(d => ({ x: d.y, y: d.x }))), width, height, 120, 40, 1.4);
        if (hasVisibleBox) treeFittedToVisible = true;
        currentK = initial.k;
        updateGeometry();
        svg.call(zoom.transform, initial);
      }

      // Dataset Switcher
      document.getElementById("dataset-selector").addEventListener("change", function() {
        const chosen = DATASETS.get(this.value);
        if (chosen) {
          loadActivePayload(chosen, { preserveViewport: false });
        }
      });

      // ==========================================================================
      // Uploaded JSON processing
      // Mirrors scripts/visualize_hierarchy.build_hierarchy_payload so an uploaded
      // raw OLS4 term.json is turned into a graph from its own content only.
      // ==========================================================================
      function cmpStr(a, b) {
        return a < b ? -1 : (a > b ? 1 : 0);
      }

      function cleanScalarText(val) {
        if (val == null || typeof val === "object" || typeof val === "boolean") return "";
        return String(val).trim();
      }

      function objectItems(raw) {
        return Array.isArray(raw)
          ? raw.filter(i => i && typeof i === "object" && !Array.isArray(i))
          : [];
      }

      function extractRelationItems(relations, termData, key) {
        return objectItems(relations[key] || termData[key]);
      }

      function extractHttpUrlTail(cleaned) {
        try {
          const parsed = new URL(cleaned);
          const frag = parsed.hash ? parsed.hash.slice(1) : "";
          if (frag) return frag;
          const trimmedPath = parsed.pathname.replace(/[/]+$/, "");
          return trimmedPath.slice(trimmedPath.lastIndexOf("/") + 1);
        } catch (_) {
          let tail = cleaned.split("#")[0].split("?")[0].replace(/[/]+$/, "");
          return tail.slice(tail.lastIndexOf("/") + 1);
        }
      }

      function normalizeOboId(raw) {
        const cleaned = String(raw || "").trim();
        if (!cleaned) return null;
        let prefix = "";
        let local = "";
        if (/^https?:\/\//i.test(cleaned)) {
          const tail = extractHttpUrlTail(cleaned);
          const us = tail.indexOf("_");
          if (us <= 0) return null;
          prefix = tail.slice(0, us);
          local = tail.slice(us + 1);
        } else if (cleaned.includes(":")) {
          const col = cleaned.indexOf(":");
          prefix = cleaned.slice(0, col);
          local = cleaned.slice(col + 1);
        } else if (cleaned.split("_").length === 2) {
          const parts = cleaned.split("_");
          prefix = parts[0];
          local = parts[1];
        } else {
          return null;
        }
        prefix = prefix.trim().toUpperCase();
        local = local.trim();
        if (!prefix || !local || !/^[A-Z][A-Z0-9]*$/.test(prefix) || !/^[A-Za-z0-9._-]+$/.test(local) || local.includes("..")) {
          return null;
        }
        return prefix + ":" + local;
      }

      function safeOboIri(nid) {
        if (nid && nid.includes(":")) {
          const norm = normalizeOboId(nid);
          if (norm) {
            const parts = norm.split(":");
            return "http://purl.obolibrary.org/obo/" + parts[0] + "_" + parts[1];
          }
        }
        return nid || "";
      }

      function encodeUriComponentStrict(v) {
        return encodeURIComponent(String(v)).replace(
          /[!'()*]/g,
          c => "%" + c.charCodeAt(0).toString(16).toUpperCase()
        );
      }

      function doubleEncodeIri(iri) {
        const s = String(iri || "").trim();
        if (!s) return "";
        return encodeUriComponentStrict(encodeUriComponentStrict(s));
      }

      function iriToOboId(value) {
        const text = String(value || "").trim();
        if (!text) return null;
        if (/^https?:\/\//i.test(text)) {
          const norm = normalizeOboId(text);
          if (norm) return norm;
          const tail = extractHttpUrlTail(text);
          return tail || null;
        }
        return normalizeOboId(text) || text;
      }

      function canonicalNodeId(item) {
        if (typeof item === "string") return iriToOboId(item);
        if (!item || typeof item !== "object") return null;
        if (typeof item.obo_id === "string" && item.obo_id.trim()) return item.obo_id.trim();
        const sf = item.short_form;
        if (typeof sf === "string" && sf.includes("_")) {
          const us = sf.indexOf("_");
          const prefix = sf.slice(0, us);
          const local = sf.slice(us + 1).trim();
          if (/^[A-Za-z][A-Za-z0-9]*$/.test(prefix) && local) return prefix.toUpperCase() + ":" + local;
        }
        const iri = (typeof item.iri === "string" && item.iri.trim()) ? item.iri : item.id;
        return (typeof iri === "string" && iri.trim()) ? iriToOboId(iri) : null;
      }

      function normalizeRelationType(raw) {
        if (raw == null || typeof raw === "object" || typeof raw === "boolean") return "hierarchical";
        const cleaned = String(raw).trim();
        if (!cleaned) return "hierarchical";
        const lower = cleaned.toLowerCase().split(" ").join("_");
        if (["subclassof", "is_a", "is-a", "rdfs:subclassof"].includes(lower) || cleaned.endsWith("#subClassOf")) return "subClassOf";
        if (lower.includes("bfo_0000050") || lower === "part_of") return "part_of";
        for (const [canonical, tokens] of RELATION_SUBSTRING_MATCHERS) {
          if (tokens.some(tok => lower.includes(tok))) return canonical;
        }
        return cleaned;
      }

      function extractDefinition(t) {
        if (Array.isArray(t.description)) {
          for (const item of t.description) {
            const txt = cleanScalarText(item);
            if (txt) return txt;
          }
        } else {
          const txt = cleanScalarText(t.description);
          if (txt) return txt;
        }
        const od = t.obo_definition_citation;
        if (Array.isArray(od)) {
          for (const item of od) {
            if (item && typeof item === "object") {
              const txt = cleanScalarText(item.definition);
              if (txt) return txt;
            }
          }
        }
        return "";
      }

      function extractAnnotationList(t, key) {
        const ann = t && t.annotation;
        if (!ann || typeof ann !== "object") return [];
        const val = ann[key];
        if (Array.isArray(val)) return val.map(cleanScalarText).filter(Boolean);
        const single = cleanScalarText(val);
        return single ? [single] : [];
      }

      function normalizeSynonymScope(rawScope) {
        const scope = cleanScalarText(rawScope).toUpperCase();
        if (!scope) return "";
        for (const canonical of ["EXACT", "BROAD", "NARROW"]) {
          if (scope.includes(canonical)) return canonical;
        }
        return "RELATED";
      }

      function extractSynonyms(t) {
        const out = [];
        const seen = new Set();
        const seenNames = new Set();
        objectItems(t.obo_synonym).forEach(s => {
          const name = cleanScalarText(s.name);
          if (!name) return;
          const scope = normalizeSynonymScope(s.scope);
          const xrefs = [];
          if (Array.isArray(s.xrefs)) {
            s.xrefs.forEach(xr => {
              if (xr && typeof xr === "object") {
                const combined = [cleanScalarText(xr.database), cleanScalarText(xr.id)].filter(Boolean).join(":");
                if (combined) xrefs.push(combined);
              } else if (typeof xr === "string" && xr.trim()) {
                xrefs.push(xr.trim());
              }
            });
          }
          const lowerName = name.toLowerCase();
          const key = lowerName + "|" + scope;
          if (seen.has(key)) return;
          seen.add(key);
          seenNames.add(lowerName);
          out.push({ name: name, scope: scope, type: s.type == null ? null : s.type, xrefs: xrefs });
        });
        (Array.isArray(t.synonyms) ? t.synonyms : []).forEach(name => {
          const n = cleanScalarText(name);
          if (!n) return;
          const lowerName = n.toLowerCase();
          if (seenNames.has(lowerName)) return;
          seenNames.add(lowerName);
          out.push({ name: n, scope: "", type: null, xrefs: [] });
        });
        return out;
      }

      function extractXrefs(t) {
        return objectItems(t.obo_xref)
          .map(x => {
            const database = cleanScalarText(x.database);
            const id = cleanScalarText(x.id);
            if (!database && !id) return null;
            let url = cleanScalarText(x.url);
            const dbKey = database.toUpperCase();
            const tpl = Object.prototype.hasOwnProperty.call(EXTERNAL_DB_URL_TEMPLATES, dbKey)
              ? EXTERNAL_DB_URL_TEMPLATES[dbKey]
              : "";
            if (!url && tpl && id) url = tpl.replace("{id}", () => encodeUriComponentStrict(id));
            return { database: database, id: id, description: cleanScalarText(x.description), url: url };
          })
          .filter(Boolean);
      }

      function registerTermNode(nodesById, iriToId, raw, isTarget) {
        const nid = canonicalNodeId(raw);
        if (!nid) return null;
        const prev = nodesById.get(nid);
        const rawIri = (typeof raw.iri === "string" && raw.iri.trim()) ? raw.iri.trim() : "";
        const iri = rawIri || (prev && prev.iri) || safeOboIri(nid);
        if (iri) iriToId.set(iri, nid);
        iriToId.set(nid, nid);
        const syns = extractSynonyms(raw);
        const xrs = extractXrefs(raw);
        const cmts = extractAnnotationList(raw, "comment");
        const cons = extractAnnotationList(raw, "consider");
        let subsets = (prev && prev.subsets) ? [...prev.subsets] : [];
        if (Array.isArray(raw.in_subset)) {
          subsets = raw.in_subset.map(cleanScalarText).filter(Boolean);
        } else if (typeof raw.in_subset === "string" && raw.in_subset.trim()) {
          subsets = [raw.in_subset.trim()];
        }
        const replacedBy = cleanScalarText(raw.term_replaced_by) || (prev && prev.term_replaced_by) || null;
        nodesById.set(nid, {
          id: nid,
          iri: iri,
          label: cleanScalarText(raw.label) || (prev && prev.label) || nid,
          ontology: cleanScalarText(raw.ontology_prefix) || (prev && prev.ontology) || (nid.includes(":") ? nid.split(":")[0].toUpperCase() : ""),
          definition: extractDefinition(raw) || (prev && prev.definition) || "",
          is_target: Boolean(isTarget || (prev && prev.is_target)),
          is_root: Boolean(raw.is_root || (prev && prev.is_root)),
          is_obsolete: Boolean(raw.is_obsolete || (prev && prev.is_obsolete)),
          term_replaced_by: replacedBy,
          consider: cons.length ? cons : ((prev && prev.consider) || []),
          depth: 0,
          on_root_path: false,
          synonyms: syns.length ? syns : ((prev && prev.synonyms) || []),
          xrefs: xrs.length ? xrs : ((prev && prev.xrefs) || []),
          comments: cmts.length ? cmts : ((prev && prev.comments) || []),
          subsets: subsets
        });
        return nid;
      }

      function collectTermNodes(termData, relations, graphBlock, lineageRecords) {
        const nodesById = new Map();
        const iriToId = new Map();
        registerTermNode(nodesById, iriToId, termData, true);
        RELATION_LIST_KEYS.forEach(k =>
          extractRelationItems(relations, termData, k).forEach(item => registerTermNode(nodesById, iriToId, item, false))
        );
        if (graphBlock && typeof graphBlock === "object") {
          objectItems(graphBlock.nodes).forEach(n => registerTermNode(nodesById, iriToId, n, false));
        }
        lineageRecords.forEach(rec => {
          registerTermNode(nodesById, iriToId, rec, false);
          ["parents", "hierarchicalParents"].forEach(k =>
            objectItems(rec[k]).forEach(item => registerTermNode(nodesById, iriToId, item, false))
          );
        });
        return { nodesById: nodesById, iriToId: iriToId };
      }

      function addPairedEdges(isaItems, hierItems, emit) {
        const directIds = new Set();
        isaItems.forEach(item => {
          const otherId = canonicalNodeId(item);
          if (otherId) {
            directIds.add(otherId);
            emit(otherId, item.relation_type || "subClassOf");
          }
        });
        hierItems.forEach(item => {
          const otherId = canonicalNodeId(item);
          if (!otherId) return;
          emit(otherId, item.relation_type || (directIds.has(otherId) ? "subClassOf" : null));
        });
      }

      function wireTermEdges(targetId, termData, relations, graphBlock, lineageRecords, nodesById, iriToId) {
        const edgesByKey = new Map();
        const edgePairs = new Set();
        const resolveId = raw => raw ? (iriToId.get(raw) || canonicalNodeId(raw)) : null;

        function addEdge(src, tgt, rawType) {
          if (!src || !tgt || src === tgt || !nodesById.has(src) || !nodesById.has(tgt)) return;
          const type = normalizeRelationType(rawType);
          if (type === "hierarchical" && edgePairs.has(src + "|" + tgt)) return;
          if (type !== "hierarchical") edgesByKey.delete(src + "|" + tgt + "|hierarchical");
          const key = src + "|" + tgt + "|" + type;
          if (edgesByKey.has(key)) return;
          edgePairs.add(src + "|" + tgt);
          const st = getRelationStyle(type) || {
            pattern: "dotted",
            dasharray: "4,3",
            is_hierarchical: true,
            category: "other",
            display_label: type,
            stroke: OTHER_RELATION_COLOR,
            color: OTHER_RELATION_COLOR
          };
          edgesByKey.set(key, {
            id: src + "->" + tgt + ":" + type,
            source: src,
            target: tgt,
            type: type,
            label: st.display_label,
            is_hierarchical: st.is_hierarchical,
            on_root_path: false,
            style: { stroke: st.stroke, color: st.color, pattern: st.pattern, dasharray: st.dasharray, category: st.category }
          });
        }

        // 1. /graph edges are subject -> object; reverse for top-down display.
        if (graphBlock && typeof graphBlock === "object") {
          objectItems(graphBlock.edges).forEach(ge => {
            const rawLabel = ge.label || ge.uri;
            if (!rawLabel) return;
            const sid = resolveId(String(ge.source || ""));
            const tid = resolveId(String(ge.target || ""));
            const labelKey = String(rawLabel).trim().toLowerCase().split(" ").join("_");
            const uriKey = String(ge.uri || "").split("/").pop().toLowerCase();
            if (INVERSE_GRAPH_RELATIONS.has(labelKey) || INVERSE_GRAPH_RELATIONS.has(uriKey)) addEdge(sid, tid, rawLabel);
            else addEdge(tid, sid, rawLabel);
          });
        }
        // 2. /parents, /children, /hierarchicalParents, /hierarchicalChildren.
        addPairedEdges(
          extractRelationItems(relations, termData, "parents"),
          extractRelationItems(relations, termData, "hierarchicalParents"),
          (pid, rel) => addEdge(pid, targetId, rel)
        );
        addPairedEdges(
          extractRelationItems(relations, termData, "children"),
          extractRelationItems(relations, termData, "hierarchicalChildren"),
          (cid, rel) => addEdge(targetId, cid, rel)
        );
        // 3. Lineage records: each ancestor's own parents.
        lineageRecords.forEach(rec => {
          const childId = resolveId(String(rec.iri || "")) || canonicalNodeId(rec);
          if (!childId) return;
          addPairedEdges(
            objectItems(rec.parents),
            objectItems(rec.hierarchicalParents),
            (pid, rel) => addEdge(pid, childId, rel)
          );
        });
        return edgesByKey;
      }

      function pruneToConnectedComponent(nodesById, edgesByKey, targetId) {
        const undirectedAdj = new Map();
        nodesById.forEach((_, id) => undirectedAdj.set(id, new Set()));
        edgesByKey.forEach(e => {
          undirectedAdj.get(e.source).add(e.target);
          undirectedAdj.get(e.target).add(e.source);
        });
        const connected = new Set([targetId]);
        const compQueue = [targetId];
        for (let head = 0; head < compQueue.length; head++) {
          const cur = compQueue[head];
          undirectedAdj.get(cur).forEach(nxt => {
            if (!connected.has(nxt)) { connected.add(nxt); compQueue.push(nxt); }
          });
        }
        const unconnected = Array.from(nodesById.keys()).filter(id => !connected.has(id)).sort(cmpStr);
        unconnected.forEach(id => nodesById.delete(id));
        const edgesList = Array.from(edgesByKey.values())
          .filter(e => connected.has(e.source) && connected.has(e.target))
          .sort((a, b) => cmpStr(a.source, b.source) || cmpStr(a.target, b.target) || cmpStr(a.type, b.type));
        return { edgesList: edgesList, unconnected: unconnected };
      }

      function buildAdjacencyMaps(nodesById, edgesList) {
        const incoming = new Map();
        const outgoing = new Map();
        nodesById.forEach((_, id) => { incoming.set(id, []); outgoing.set(id, []); });
        edgesList.forEach(e => { outgoing.get(e.source).push(e.target); incoming.get(e.target).push(e.source); });
        nodesById.forEach((_, id) => {
          outgoing.set(id, Array.from(new Set(outgoing.get(id))).sort(cmpStr));
          incoming.set(id, Array.from(new Set(incoming.get(id))).sort(cmpStr));
        });
        return { incoming: incoming, outgoing: outgoing };
      }

      function computeRelativeDepths(nodesById, incoming, outgoing, targetId) {
        const visitedUp = new Set([targetId]);
        let queue = [[targetId, 0]];
        for (let head = 0; head < queue.length; head++) {
          const [cur, d] = queue[head];
          incoming.get(cur).forEach(pid => {
            if (!visitedUp.has(pid)) { visitedUp.add(pid); nodesById.get(pid).depth = d - 1; queue.push([pid, d - 1]); }
          });
        }
        const visitedDown = new Set([targetId]);
        queue = [[targetId, 0]];
        for (let head = 0; head < queue.length; head++) {
          const [cur, d] = queue[head];
          outgoing.get(cur).forEach(cid => {
            if (!visitedDown.has(cid) && !visitedUp.has(cid)) { visitedDown.add(cid); nodesById.get(cid).depth = d + 1; queue.push([cid, d + 1]); }
          });
        }
        const assigned = new Set([...visitedUp, ...visitedDown]);
        const sideQueue = Array.from(assigned).sort((a, b) => (Math.abs(nodesById.get(a).depth) - Math.abs(nodesById.get(b).depth)) || cmpStr(a, b));
        for (let head = 0; head < sideQueue.length; head++) {
          const cur = sideQueue[head];
          const curD = nodesById.get(cur).depth;
          outgoing.get(cur).forEach(cid => {
            if (!assigned.has(cid)) { assigned.add(cid); nodesById.get(cid).depth = curD + 1; sideQueue.push(cid); }
          });
          incoming.get(cur).forEach(pid => {
            if (!assigned.has(pid)) { assigned.add(pid); nodesById.get(pid).depth = curD - 1; sideQueue.push(pid); }
          });
        }
        return visitedUp;
      }

      function findShortestPath(startId, targetId, outgoing, reachableToTarget) {
        if (startId === targetId) return [targetId];
        if (!reachableToTarget.has(startId)) return null;
        const q = [startId];
        const prev = new Map([[startId, null]]);
        for (let head = 0; head < q.length; head++) {
          const cur = q[head];
          for (const nxt of outgoing.get(cur)) {
            if (!reachableToTarget.has(nxt) || prev.has(nxt)) continue;
            prev.set(nxt, cur);
            if (nxt === targetId) {
              const path = [];
              for (let node = targetId; node !== null; node = prev.get(node)) path.push(node);
              path.reverse();
              return path;
            }
            q.push(nxt);
          }
        }
        return null;
      }

      function traceRootPaths(tops, targetId, nodesById, edgesList, outgoing, visitedUp) {
        const rootPaths = [];
        const pathPairs = new Set();
        tops.forEach(rid => {
          const path = findShortestPath(rid, targetId, outgoing, visitedUp);
          if (!path) return;
          rootPaths.push(path);
          path.forEach(id => { nodesById.get(id).on_root_path = true; });
          for (let i = 0; i < path.length - 1; i++) pathPairs.add(path[i] + "|" + path[i + 1]);
        });
        nodesById.get(targetId).on_root_path = true;
        edgesList.forEach(e => { e.on_root_path = pathPairs.has(e.source + "|" + e.target); });
        return rootPaths;
      }

      function buildHierarchyForest(tops, nodesById, outgoing, typeLookup) {
        const cmpByLabel = (a, b) => cmpStr(nodesById.get(a).label.toLowerCase(), nodesById.get(b).label.toLowerCase()) || cmpStr(a, b);
        const sortedOutgoing = new Map();
        outgoing.forEach((cids, id) => sortedOutgoing.set(id, [...cids].sort(cmpByLabel)));
        const hardNodeCap = MAX_TREE_NODES * 2;
        const pathVisited = new Set();
        let treeNodeCount = 0;

        function buildTree(id, rel, depth) {
          treeNodeCount += 1;
          const n = nodesById.get(id);
          const kids = [];
          if (depth < MAX_TREE_DEPTH && treeNodeCount < hardNodeCap) {
            for (const c of sortedOutgoing.get(id)) {
              if (treeNodeCount >= hardNodeCap) break;
              if (pathVisited.has(c)) continue;
              if (treeNodeCount >= MAX_TREE_NODES && !nodesById.get(c).on_root_path) continue;
              pathVisited.add(c);
              kids.push(buildTree(c, typeLookup.get(id + "|" + c), depth + 1));
              pathVisited.delete(c);
            }
          }
          return {
            id: id,
            name: n.label + " (" + id + ")",
            label: n.label,
            ontology: n.ontology,
            definition: n.definition,
            relation_to_parent: rel,
            is_target: n.is_target,
            is_root: n.is_root,
            is_obsolete: n.is_obsolete,
            on_root_path: n.on_root_path,
            depth: n.depth,
            children: kids
          };
        }

        return [...tops].sort(cmpByLabel).map(rid => {
          pathVisited.add(rid);
          const tree = buildTree(rid, "root", 0);
          pathVisited.delete(rid);
          return tree;
        });
      }

      function buildHierarchyFromTerm(termData, fileName) {
        const targetId = canonicalNodeId(termData);
        if (!targetId) throw new Error("The file has no term identifier (obo_id, short_form or iri).");
        const relations = (termData.relations && typeof termData.relations === "object" && !Array.isArray(termData.relations)) ? termData.relations : {};
        const graphBlock = relations.graph || termData.graph;
        const lineageRecords = objectItems(relations.lineage);

        const { nodesById, iriToId } = collectTermNodes(termData, relations, graphBlock, lineageRecords);
        const edgesByKey = wireTermEdges(targetId, termData, relations, graphBlock, lineageRecords, nodesById, iriToId);
        const { edgesList, unconnected } = pruneToConnectedComponent(nodesById, edgesByKey, targetId);
        const { incoming, outgoing } = buildAdjacencyMaps(nodesById, edgesList);
        const visitedUp = computeRelativeDepths(nodesById, incoming, outgoing, targetId);

        let tops = Array.from(nodesById.keys()).filter(id => incoming.get(id).length === 0).sort(cmpStr);
        if (!tops.length) tops = [targetId];
        const rootPaths = traceRootPaths(tops, targetId, nodesById, edgesList, outgoing, visitedUp);

        const typeLookup = new Map();
        edgesList.forEach(e => {
          const k = e.source + "|" + e.target;
          if (!typeLookup.has(k) || e.type === "subClassOf") typeLookup.set(k, e.type);
        });
        nodesById.forEach((n, id) => {
          n.parents = incoming.get(id).map(pid => ({ id: pid, label: nodesById.get(pid).label, relation: typeLookup.get(pid + "|" + id) }));
          n.children = outgoing.get(id).map(cid => ({ id: cid, label: nodesById.get(cid).label, relation: typeLookup.get(id + "|" + cid) }));
        });

        const trees = buildHierarchyForest(tops, nodesById, outgoing, typeLookup);
        const nodesList = Array.from(nodesById.values()).sort((a, b) => (a.depth - b.depth) || cmpStr(a.label.toLowerCase(), b.label.toLowerCase()) || cmpStr(a.id, b.id));
        const target = nodesById.get(targetId);
        const relationCounts = Object.create(null);
        edgesList.forEach(e => { relationCounts[e.type] = (relationCounts[e.type] || 0) + 1; });
        const rawRelationCounts = {};
        RELATION_LIST_KEYS.forEach(k => { const arr = relations[k] || termData[k]; if (Array.isArray(arr)) rawRelationCounts[k] = arr.length; });
        if (graphBlock && typeof graphBlock === "object") {
          rawRelationCounts.graph_nodes = Array.isArray(graphBlock.nodes) ? graphBlock.nodes.length : 0;
          rawRelationCounts.graph_edges = Array.isArray(graphBlock.edges) ? graphBlock.edges.length : 0;
        }
        const depths = nodesList.length ? nodesList.map(n => n.depth) : [0];
        const minDepth = Math.min(...depths);
        const maxDepth = Math.max(...depths);
        const ontologySlug = String(termData.ontology_name || (targetId.includes(":") ? targetId.split(":")[0].toLowerCase() : ""));
        const ontologyPrefix = String(termData.ontology_prefix || target.ontology || ontologySlug.toUpperCase());
        const isDefining = typeof termData.is_defining_ontology === "boolean" ? termData.is_defining_ontology : null;

        return {
          title: target.label + " (" + targetId + ")",
          source: "upload",
          source_file: fileName || "",
          input_summary: {
            obo_id: targetId,
            iri: target.iri,
            double_encoded_iri: doubleEncodeIri(target.iri),
            ontology: ontologySlug,
            ontology_prefix: ontologyPrefix,
            raw_synonym_count: (Array.isArray(termData.synonyms) ? termData.synonyms.length : 0) + (Array.isArray(termData.obo_synonym) ? termData.obo_synonym.length : 0),
            raw_xref_count: Array.isArray(termData.obo_xref) ? termData.obo_xref.length : 0,
            raw_relation_counts: rawRelationCounts
          },
          processing_summary: {
            normalized_nodes: nodesList.length,
            deduplicated_edges: edgesList.length,
            min_depth: minDepth,
            max_depth: maxDepth,
            depth_span: (maxDepth - minDepth) + 1,
            shortest_root_paths: rootPaths.length,
            unconnected_nodes: unconnected.length,
            scoped_synonyms: target.synonyms.length,
            resolved_xrefs: target.xrefs.length,
            relation_breakdown: relationCounts
          },
          target_term: {
            id: targetId,
            iri: target.iri,
            short_form: termData.short_form || targetId.replace(":", "_"),
            label: target.label,
            ontology: ontologySlug,
            ontology_prefix: ontologyPrefix,
            definition: target.definition,
            comments: target.comments,
            is_obsolete: target.is_obsolete,
            term_replaced_by: target.term_replaced_by,
            consider: target.consider,
            is_defining_ontology: isDefining,
            is_root: target.is_root,
            subsets: target.subsets,
            synonyms: target.synonyms,
            xrefs: target.xrefs,
            parents: target.parents,
            children: target.children
          },
          nodes: nodesList,
          edges: edgesList,
          trees: trees,
          root_paths: rootPaths,
          metrics: {
            node_count: nodesList.length,
            edge_count: edgesList.length,
            ancestor_count: nodesList.filter(n => n.depth < 0).length,
            descendant_count: nodesList.filter(n => n.depth > 0).length,
            direct_parent_count: target.parents.length,
            direct_child_count: target.children.length,
            relation_counts: relationCounts
          },
          ontology_profile: null,
          repository_stats: null,
          citations: Array.isArray(INITIAL_DATA.citations) ? INITIAL_DATA.citations : [],
          disclaimer: typeof INITIAL_DATA.disclaimer === "string" ? INITIAL_DATA.disclaimer : ""
        };
      }

      function isPlainObject(val) {
        return Boolean(val && typeof val === "object" && !Array.isArray(val));
      }

      function isValidProcessedPayload(obj) {
        return Boolean(
          isPlainObject(obj) &&
          isPlainObject(obj.target_term) &&
          Array.isArray(obj.nodes) &&
          Array.isArray(obj.edges)
        );
      }

      function sanitizeProcessedPayload(raw, sourceOverride, fileName) {
        if (!isValidProcessedPayload(raw)) return null;
        const copy = { ...raw };
        delete copy.examples;
        delete copy.presets;
        delete copy.__key;
        if (sourceOverride) copy.source = sourceOverride;
        if (fileName !== undefined) copy.source_file = fileName || "";
        copy.ontology_profile = isPlainObject(raw.ontology_profile) ? raw.ontology_profile : null;
        copy.repository_stats = isPlainObject(raw.repository_stats) ? raw.repository_stats : null;
        return copy;
      }

      function processUploadedJson(parsed, fileName) {
        if (!isPlainObject(parsed)) {
          throw new Error("Expected a JSON object.");
        }
        // Processed hierarchy_graph.json / pipeline payload: use as-is, with only
        // the metadata contained in the file itself.
        const sanitized = sanitizeProcessedPayload(parsed, "upload", fileName || "");
        if (sanitized) return sanitized;
        // Raw OLS4 term.json
        if (parsed.obo_id || parsed.iri || parsed.short_form) {
          return buildHierarchyFromTerm(parsed, fileName);
        }
        throw new Error("Unrecognized file. Load a term.json from get_term.py or a hierarchy_graph.json.");
      }

      function showUploadError(message) {
        setBadge("upload-error", message ? "Upload failed: " + message : "", "status-critical");
      }

      // Keyboard activation for the Load JSON label button
      const loadJsonBtn = document.getElementById("btn-load-json");
      if (loadJsonBtn) {
        loadJsonBtn.addEventListener("keydown", function(e) {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            const inp = document.getElementById("file-input-json");
            if (inp) inp.click();
          }
        });
      }

      // Client-side JSON Loader (processed hierarchy_graph.json or raw OLS4 term.json)
      document.getElementById("file-input-json").addEventListener("change", function(e) {
        const file = e.target.files && e.target.files[0];
        if (!file) return;
        const reader = new FileReader();
        reader.onload = function(evt) {
          try {
            const parsed = JSON.parse(String(evt.target.result || "").replace(/^\uFEFF/, ""));
            const payload = processUploadedJson(parsed, file.name);
            showUploadError("");
            registerDataset(payload);
            loadActivePayload(payload, { preserveViewport: false });
          } catch (err) {
            showUploadError(err && err.message ? err.message : String(err));
          }
        };
        reader.onerror = function() {
          showUploadError("could not read the file.");
        };
        reader.readAsText(file);
        e.target.value = "";
      });

      window.__OLS_PROCESS_UPLOAD__ = processUploadedJson;

      // Search Filtering
      document.getElementById("node-search-input").addEventListener("input", function() {
        searchQuery = this.value.trim().toLowerCase();
        if (!window.d3) return;
        const d3 = window.d3;
        d3.selectAll(".node-item").attr("opacity", d => (!searchQuery || nodeMatchesSearch(d)) ? 1.0 : 0.2);
        d3.selectAll(".tree-node").attr("opacity", d => (!searchQuery || nodeMatchesSearch(d.data)) ? 1.0 : 0.25);
        // Matching terms get label priority, so their labels show first.
        refreshGraphLabels();
      });

      // Root Path Highlight Toggle
      document.getElementById("btn-trace-root").addEventListener("click", function() {
        highlightRootPath = !highlightRootPath;
        this.classList.toggle("active", highlightRootPath);
        this.setAttribute("aria-pressed", highlightRootPath ? "true" : "false");
        highlightSelectedNodeInGraph(selectedNodeId);
      });

      // Reset View
      document.getElementById("btn-reset-zoom").addEventListener("click", function() {
        resetCamera3D();
        dagZoomTransform = null;
        treeZoomTransform = null;
        dagFittedToVisible = false;
        treeFittedToVisible = false;
        collapsedTreeIds.clear();
        treeStateInitialized = false;
        renderDagView(false);
        renderCollapsibleTreeView(false);
      });

      // Tab switching and component header updates
      ["3d", "dag", "tree", "pipeline", "metrics"].forEach(tabKey => {
        const btn = document.getElementById("tab-btn-" + tabKey);
        btn.addEventListener("click", function() {
          activeTab = tabKey;
          ["3d", "dag", "tree", "pipeline", "metrics"].forEach(k => {
            const tabBtn = document.getElementById("tab-btn-" + k);
            tabBtn.classList.toggle("active", k === tabKey);
            tabBtn.setAttribute("aria-selected", k === tabKey ? "true" : "false");
            document.getElementById("panel-" + k).classList.toggle("active", k === tabKey);
          });
          const title = COMPONENT_HEADERS[tabKey];
          if (title) {
            document.getElementById("active-component-title").textContent = title;
          }
          if (tabKey === "3d") schedule3DFrame();
          if (tabKey === "dag") renderDagView(true);
          if (tabKey === "tree") renderCollapsibleTreeView(true);
        });
      });

      // ==========================================================================
      // Server-Sent Events (SSE) Live Streaming & Incremental API
      // ==========================================================================
      const ALLOWED_SSE_QUERY_PATHS = new Set(["/events", "/stream"]);

      function safeSameOriginSseUrl(raw, requireAllowlistedPath = false) {
        const s = String(raw || "").trim();
        if (!s) return "";
        if (window.location.protocol !== "http:" && window.location.protocol !== "https:") {
          return "";
        }
        try {
          const resolved = new URL(s, window.location.href);
          if ((resolved.protocol !== "http:" && resolved.protocol !== "https:") ||
              resolved.origin !== window.location.origin ||
              resolved.username || resolved.password) {
            return "";
          }
          if (requireAllowlistedPath &&
              (!ALLOWED_SSE_QUERY_PATHS.has(resolved.pathname) || resolved.search || resolved.hash)) {
            return "";
          }
          return resolved.href;
        } catch (_) {}
        return "";
      }

      function initLiveSSEStream() {
        if (typeof window.EventSource === "undefined") return;
        const params = new URLSearchParams(window.location.search || "");
        const requestedSse = params.get("sse") || params.get("sse_url");
        const configuredSse = typeof OLS_CONFIG.sse_url === "string" ? OLS_CONFIG.sse_url : "";
        const sseUrl = requestedSse
          ? safeSameOriginSseUrl(requestedSse, true)
          : (configuredSse ? safeSameOriginSseUrl(configuredSse, false) : "");
        if (!sseUrl) return;

        try {
          const es = new EventSource(sseUrl);
          es.addEventListener("message", (evt) => {
            try {
              const incoming = sanitizeProcessedPayload(JSON.parse(evt.data), "stream");
              if (incoming) {
                registerDataset(incoming);
                loadActivePayload(incoming, { preserveViewport: true });
              }
            } catch (_) {}
          });
          es.addEventListener("error", () => {
            es.close();
          });
        } catch (_) {}
      }

      window.__OLS_DASHBOARD_API__ = {
        pushIncrementalUpdate: function(payload) {
          const sanitized = sanitizeProcessedPayload(payload, "stream");
          if (sanitized) {
            registerDataset(sanitized);
            loadActivePayload(sanitized, { preserveViewport: true });
          }
        },
        setThemeMode: function(mode) {
          applyThemeMode(mode, true);
        }
      };

      // Initialize Theme Mode from localStorage or default to 'system'
      let savedMode = "system";
      try {
        savedMode = window.localStorage.getItem(THEME_STORAGE_KEY) || "system";
      } catch (_) {}
      applyThemeMode(savedMode, false);

      // Initialize dashboard
      loadActivePayload(INITIAL_DATA, { preserveViewport: false });
      initLiveSSEStream();
      schedule3DFrame();"""


def _build_dashboard_config_json(sse_url: str | None = None) -> str:
  """Serializes shared ontology/relation/tree config tables for the JS controller."""
  config = {
      "relation_list_keys": list(ols_utils.TERM_LIST_RELATIONS),
      "edge_style_map": visualize_hierarchy.EDGE_STYLE_MAP,
      "inverse_graph_relations": sorted(visualize_hierarchy.INVERSE_GRAPH_RELATIONS),
      "external_db_url_templates": visualize_hierarchy.EXTERNAL_DB_URL_TEMPLATES,
      "max_tree_depth": visualize_hierarchy.MAX_TREE_DEPTH,
      "max_tree_nodes": visualize_hierarchy.MAX_TREE_NODES,
      "relation_substring_matchers": [
          [canonical, list(tokens)]
          for canonical, tokens in visualize_hierarchy.RELATION_SUBSTRING_MATCHERS
      ],
      "sse_url": (
          sse_url.strip() if isinstance(sse_url, str) and sse_url.strip() else ""
      ),
  }
  return json.dumps(config, ensure_ascii=False).translate(_SAFE_JSON_TRANS)


def _script_csp_sha256(script_body: str) -> str:
  """Returns a CSP `'sha256-...'` source token for an inline script body."""
  digest = hashlib.sha256(script_body.encode("utf-8")).digest()
  return f"'sha256-{base64.b64encode(digest).decode('ascii')}'"


def render_dashboard_html(
    dashboard_data: dict[str, Any],
    *,
    sse_url: str | None = None,
) -> str:
  """Renders the self-contained HTML5 interactive dashboard."""
  page_title = html.escape(
      str(dashboard_data.get("title") or "EMBL-EBI OLS Hierarchy Explorer")
  )
  raw_target = dashboard_data.get("target_term")
  target = raw_target if isinstance(raw_target, dict) else {}
  target_id = html.escape(str(target.get("id") or ""))
  target_label = html.escape(
      str(target.get("label") or target.get("id") or dashboard_data.get("title") or "")
  )
  target_ontology = html.escape(
      str(target.get("ontology_prefix") or target.get("ontology") or "").upper()
  )
  raw_iri = str(target.get("iri") or "").strip()
  try:
    target_iri_href = html.escape(ols_utils.validate_http_url(raw_iri, "IRI"), quote=True)
  except ValueError:
    target_iri_href = "#"
  target_iri = html.escape(raw_iri, quote=True)
  is_obsolete = bool(target.get("is_obsolete", False))
  status_label = ("Obsolete" if is_obsolete else "Active") if target else ""
  status_class = "status-critical" if is_obsolete else "status-nominal"

  safe_json = json.dumps(dashboard_data, ensure_ascii=False).translate(_SAFE_JSON_TRANS)
  config_json = _build_dashboard_config_json(sse_url=sse_url)
  data_script_body = f"\n    window.__OLS_DATA__ = {safe_json};\n  "
  controller_script_body = (
      f"\n    (function(OLS_CONFIG) {{\n{_DASHBOARD_JS}\n    }})({config_json});\n  "
  )
  csp_content = (
      "default-src 'none'; "
      "img-src 'none'; "
      "connect-src 'self'; "
      "style-src 'unsafe-inline'; "
      f"script-src {_script_csp_sha256(data_script_body)} "
      f"{_script_csp_sha256(controller_script_body)} "
      "https://cdnjs.cloudflare.com/ajax/libs/d3/7.8.5/d3.min.js; "
      "base-uri 'none'; "
      "form-action 'none'"
  )

  primary_citation_html = html.escape(ols_utils.PRIMARY_CITATION)
  original_citation_html = html.escape(ols_utils.ORIGINAL_CITATION)
  disclaimer_html = html.escape(ols_utils.SCIENTIFIC_DISCLAIMER)

  return f"""<!DOCTYPE html>
<html lang="en" data-theme="dark" data-theme-mode="system">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="description" content="Interactive EMBL-EBI OLS4 Biomedical Ontology Hierarchy and Network Explorer" />
  <meta name="referrer" content="no-referrer" />
  <meta http-equiv="Content-Security-Policy" content="{csp_content}" />
  <title>{page_title}</title>
  <script src="https://cdnjs.cloudflare.com/ajax/libs/d3/7.8.5/d3.min.js" integrity="sha512-M7nHCiNUOwFt6Us3r8alutZLm9qMt4s9951uo8jqO4UwJ1hziseL6O3ndFyigx6+LREfZqnhHxYjKRJ8ZQ69DQ==" crossorigin="anonymous" referrerpolicy="no-referrer"></script>
  <style>
{_DASHBOARD_CSS}
  </style>
</head>
<body>
  <!-- Top Navigation & Control Header -->
  <header class="hero-header">
    <div>
      <div style="display:flex; align-items:center; gap:0.45rem; flex-wrap:wrap;">
        <span class="badge badge-id" id="header-obo-id">{target_id}</span>
        <span class="badge" id="header-ontology">{target_ontology}</span>
        <span class="badge {status_class}" id="header-status">{status_label}</span>
        <span class="badge status-warning" id="header-source" style="display:none;"></span>
      </div>
      <h1 class="hero-title" id="header-title">{target_label}</h1>
      <div class="mono-val" style="font-size:0.73rem; color:var(--text-muted);" id="header-iri-wrap">
        <a href="{target_iri_href}" id="header-iri-link" target="_blank" rel="noopener noreferrer" style="color:var(--viz-teal);">{target_iri}</a>
      </div>
    </div>

    <div class="controls-bar">
      <select id="dataset-selector" class="select-box" aria-label="Select processed ontology dataset"></select>
      <label for="file-input-json" id="btn-load-json" class="btn" tabindex="0" role="button" title="Load a processed term.json or hierarchy_graph.json file">
        Load JSON
      </label>
      <input type="file" id="file-input-json" accept=".json,application/json" style="display:none;" />
      <span class="badge status-critical" id="upload-error" role="alert" style="display:none;"></span>
      <input type="text" id="node-search-input" class="input-box" placeholder="Filter nodes..." aria-label="Filter nodes" />
      <button type="button" class="btn" id="btn-trace-root" aria-pressed="false">Root Path</button>
      <button type="button" class="btn" id="btn-reset-zoom">Reset View</button>

      <!-- Three-Icon Theme Selector (Light, Dark, System) -->
      <div class="theme-selector" id="btn-theme-toggle" role="group" aria-label="Theme Mode Selector">
        <button type="button" class="theme-icon-btn" id="theme-btn-light" title="Light Theme" aria-label="Light Theme" data-theme-mode="light" aria-pressed="false">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <circle cx="12" cy="12" r="5"></circle>
            <line x1="12" y1="1" x2="12" y2="3"></line>
            <line x1="12" y1="21" x2="12" y2="23"></line>
            <line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line>
            <line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line>
            <line x1="1" y1="12" x2="3" y2="12"></line>
            <line x1="21" y1="12" x2="23" y2="12"></line>
            <line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line>
            <line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line>
          </svg>
        </button>
        <button type="button" class="theme-icon-btn" id="theme-btn-dark" title="Dark Theme" aria-label="Dark Theme" data-theme-mode="dark" aria-pressed="false">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>
          </svg>
        </button>
        <button type="button" class="theme-icon-btn active" id="theme-btn-system" title="System Theme" aria-label="System Theme" data-theme-mode="system" aria-pressed="true">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <rect x="2" y="3" width="20" height="14" rx="2" ry="2"></rect>
            <line x1="8" y1="21" x2="16" y2="21"></line>
            <line x1="12" y1="17" x2="12" y2="21"></line>
          </svg>
        </button>
      </div>
    </div>
  </header>

  <!-- Single-Level Bento KPI Row -->
  <section class="kpi-bento-row" aria-label="Hierarchy and Ontology Metrics">
    <div class="kpi-cell">
      <div class="kpi-label">Nodes</div>
      <div class="kpi-value" id="kpi-nodes">0</div>
    </div>
    <div class="kpi-cell">
      <div class="kpi-label">Edges</div>
      <div class="kpi-value" id="kpi-edges">0</div>
    </div>
    <div class="kpi-cell">
      <div class="kpi-label">Ancestors</div>
      <div class="kpi-value" id="kpi-ancestors">0</div>
    </div>
    <div class="kpi-cell">
      <div class="kpi-label">Parents</div>
      <div class="kpi-value" id="kpi-parents">0</div>
    </div>
    <div class="kpi-cell">
      <div class="kpi-label">Children</div>
      <div class="kpi-value" id="kpi-children">0</div>
    </div>
    <div class="kpi-cell">
      <div class="kpi-label">Xrefs</div>
      <div class="kpi-value" id="kpi-xrefs">0</div>
    </div>
  </section>

  <!-- Main Single-Level Bento Workspace -->
  <main class="workspace-bento">
    <div class="stage-column">
      <div class="stage-toolbar">
        <div style="display:flex; flex-wrap:wrap; gap:0.35rem;" role="tablist" aria-label="Dashboard Views">
          <button type="button" class="btn active" id="tab-btn-3d" data-tab="3d" role="tab" aria-selected="true" aria-controls="panel-3d">3D Network</button>
          <button type="button" class="btn" id="tab-btn-dag" data-tab="dag" role="tab" aria-selected="false" aria-controls="panel-dag">2D Hierarchy</button>
          <button type="button" class="btn" id="tab-btn-tree" data-tab="tree" role="tab" aria-selected="false" aria-controls="panel-tree">Lineage Tree</button>
          <button type="button" class="btn" id="tab-btn-pipeline" data-tab="pipeline" role="tab" aria-selected="false" aria-controls="panel-pipeline">Data Pipeline</button>
          <button type="button" class="btn" id="tab-btn-metrics" data-tab="metrics" role="tab" aria-selected="false" aria-controls="panel-metrics">Corpus Metrics</button>
        </div>
        <div class="legend-bar" aria-label="Relational Legend">
          <span class="legend-item">
            <svg width="22" height="8" aria-hidden="true"><line x1="0" y1="4" x2="22" y2="4" stroke="#0D9488" stroke-width="2.5"/></svg>
            is_a
          </span>
          <span class="legend-item">
            <svg width="22" height="8" aria-hidden="true"><line x1="0" y1="4" x2="22" y2="4" stroke="#D97706" stroke-width="2.5" stroke-dasharray="5,3"/></svg>
            part_of
          </span>
          <span class="legend-item">
            <svg width="22" height="8" aria-hidden="true"><line x1="0" y1="4" x2="22" y2="4" stroke="#059669" stroke-width="2.5" stroke-dasharray="7,3"/></svg>
            develops_from
          </span>
          <span class="legend-item">
            <svg width="22" height="8" aria-hidden="true"><line x1="0" y1="4" x2="22" y2="4" stroke="#4F46E5" stroke-width="2.5" stroke-dasharray="3,3"/></svg>
            located_in
          </span>
          <span class="legend-item">
            <svg width="22" height="8" aria-hidden="true"><line x1="0" y1="4" x2="22" y2="4" stroke="#E11D48" stroke-width="2.5" stroke-dasharray="3,3"/></svg>
            regulates
          </span>
          <span class="legend-item">
            <svg width="22" height="8" aria-hidden="true"><line x1="0" y1="4" x2="22" y2="4" stroke="#D97706" stroke-width="2.5" stroke-dasharray="2,3"/></svg>
            hierarchical (unspecified)
          </span>
          <span class="legend-item">
            <svg width="22" height="8" aria-hidden="true"><line x1="0" y1="4" x2="22" y2="4" stroke="#78716C" stroke-width="2.5" stroke-dasharray="4,3"/></svg>
            other
          </span>
        </div>
      </div>

      <!-- Component header -->
      <div class="stage-component-header">
        <h2 class="component-title" id="active-component-title">Structural Data Diagram</h2>
      </div>

      <div class="viewport-stage">
        <div id="graph-tooltip" class="graph-tooltip"></div>

        <!-- View 1: Structural Data Diagram -->
        <div id="panel-3d" class="view-panel active" role="tabpanel" aria-labelledby="tab-btn-3d">
          <div class="overlay-controls">
            <button type="button" class="btn active" id="btn-3d-rotate" aria-pressed="true">Auto-Rotate</button>
            <button type="button" class="btn" id="btn-3d-reset">Reset Camera</button>
          </div>
          <div id="network-3d-mount" style="width:100%; height:560px; position:relative; display:block;"></div>
        </div>

        <!-- View 2: Interactive Relationship Node Map -->
        <div id="panel-dag" class="view-panel" role="tabpanel" aria-labelledby="tab-btn-dag">
          <svg id="dag-svg" width="100%" height="560" style="display:block; background:transparent;"></svg>
        </div>

        <!-- View 3: Lineage Tree -->
        <div id="panel-tree" class="view-panel" role="tabpanel" aria-labelledby="tab-btn-tree">
          <svg id="tree-svg" width="100%" height="560" style="display:block; background:transparent;"></svg>
        </div>

        <!-- View 4: Data Pipeline -->
        <div id="panel-pipeline" class="view-panel" role="tabpanel" aria-labelledby="tab-btn-pipeline" style="overflow-y:auto; max-height:560px;">
          <div id="pipeline-content"></div>
        </div>

        <!-- View 5: Corpus Metrics -->
        <div id="panel-metrics" class="view-panel" role="tabpanel" aria-labelledby="tab-btn-metrics" style="overflow-y:auto; max-height:560px;">
          <div id="metrics-content"></div>
        </div>
      </div>
    </div>

    <!-- Split-Pane Term Inspector -->
    <aside class="inspector-column" id="inspector-drawer" aria-label="Term Inspector">
      <div style="display:flex; align-items:center; justify-content:space-between; gap:0.5rem;">
        <span class="badge badge-id" id="insp-id">{target_id}</span>
        <span class="badge" id="insp-onto">{target_ontology}</span>
      </div>
      <h2 class="inspector-title" id="insp-label">{target_label}</h2>
      <div class="mono-val" style="font-size:0.72rem; color:var(--text-muted); word-break:break-all;" id="insp-iri"></div>

      <div class="section-title">Definition</div>
      <p style="font-size:0.83rem; line-height:1.55; margin:0.25rem 0;" id="insp-definition"></p>
      <div id="insp-comments" style="font-size:0.76rem; color:var(--text-muted); margin-top:0.35rem;"></div>

      <div class="section-title">Root Path</div>
      <div id="insp-root-path" style="font-size:0.76rem; line-height:1.65;"></div>

      <div class="section-title">Parents</div>
      <div id="insp-parents"></div>

      <div class="section-title">Children</div>
      <div id="insp-children"></div>

      <div class="section-title">Synonyms</div>
      <div id="insp-synonyms"></div>

      <div class="section-title">Cross-References</div>
      <div id="insp-xrefs"></div>
    </aside>
  </main>

  <!-- Provenance Citations & Scientific Disclaimer Footer -->
  <footer class="footer-block">
    <div><strong>Primary Citation (OLS4):</strong> {primary_citation_html}</div>
    <div><strong>Foundational Citation (OLS):</strong> {original_citation_html}</div>
    <div style="margin-top:0.32rem; padding-top:0.32rem; border-top:1px solid var(--border-color);">
      <strong>Disclaimer:</strong> {disclaimer_html}
    </div>
  </footer>

  <!-- Standalone Inline Data Payload -->
  <script>{data_script_body}</script>

  <!-- Interactive dashboard controller -->
  <script>{controller_script_body}</script>
</body>
</html>
"""


def generate_dashboard(
    output_path: str | Path,
    term_json_path: str | Path | None = None,
    graph_json_path: str | Path | None = None,
    ontology_json_path: str | Path | None = None,
    stats_json_path: str | Path | None = None,
    title: str | None = None,
) -> Path:
  """Loads JSON inputs, compiles dashboard data, and writes `dashboard.html`."""

  def _load_optional_json(
      p: str | Path | None, label: str
  ) -> dict[str, Any] | None:
    if not p:
      return None
    return ols_utils.load_json_object(p, label)

  term_data = _load_optional_json(term_json_path, "Term JSON")
  graph_data = _load_optional_json(graph_json_path, "Graph JSON")
  ontology_data = _load_optional_json(ontology_json_path, "Ontology JSON")
  stats_data = _load_optional_json(stats_json_path, "Stats JSON")

  dashboard_data = assemble_dashboard_data(
      term_data=term_data,
      graph_data=graph_data,
      ontology_data=ontology_data,
      stats_data=stats_data,
      title=title,
  )
  html_doc = render_dashboard_html(dashboard_data)
  return ols_utils.write_text_atomic(html_doc, output_path)


def build_parser() -> argparse.ArgumentParser:
  """Builds the CLI argument parser for `generate_dashboard.py`."""
  parser = argparse.ArgumentParser(
      description="Generate a standalone interactive HTML5 dashboard for EMBL-EBI OLS4."
  )
  parser.add_argument(
      "--term_json",
      help="Path to term JSON file from get_term.py.",
  )
  parser.add_argument(
      "--graph_json",
      help="Path to normalized hierarchy JSON from visualize_hierarchy.py.",
  )
  parser.add_argument(
      "--ontology_json",
      help="Path to ontology metadata JSON from get_ontology.py or visualize_ontology.py.",
  )
  parser.add_argument(
      "--stats_json",
      help="Path to repository statistics JSON from get_stats.py.",
  )
  parser.add_argument(
      "--title",
      help="Custom dashboard header title.",
  )
  parser.add_argument(
      "-o",
      "--output",
      required=True,
      help="Output HTML file path (e.g., ./dashboard.html).",
  )
  return parser


def main(argv: list[str] | None = None) -> int:
  """CLI entrypoint for `generate_dashboard.py`."""
  parser = build_parser()
  args = parser.parse_args(argv)
  try:
    out_path = generate_dashboard(
        output_path=args.output,
        term_json_path=args.term_json,
        graph_json_path=args.graph_json,
        ontology_json_path=args.ontology_json,
        stats_json_path=args.stats_json,
        title=args.title,
    )
    print(f"Standalone interactive HTML5 dashboard generated at {out_path}.")
    return 0
  except Exception as exc:  # pylint: disable=broad-except
    ols_utils.LOGGER.error("generate_dashboard failed: %s", exc)
    return 1


if __name__ == "__main__":
  sys.exit(main())
