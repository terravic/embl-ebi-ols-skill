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
"""Unit tests for `visualize_hierarchy.py` and `visualize_ontology.py`."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
if str(SCRIPTS_DIR) not in sys.path:
  sys.path.insert(0, str(SCRIPTS_DIR))

import generate_dashboard  # pylint: disable=wrong-import-position
import ols_utils  # pylint: disable=wrong-import-position
import visualize_hierarchy  # pylint: disable=wrong-import-position
import visualize_ontology  # pylint: disable=wrong-import-position


def _assert_matches_schema(
    tc: unittest.TestCase, value: object, schema: dict, path: str = "$"
) -> None:
  """Validates `value` against the JSON Schema subset used in `dashboard_schema.json`."""
  if "type" in schema:
    expected = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    type_ok = False
    for t in expected:
      if t == "null" and value is None:
        type_ok = True
      elif t == "boolean" and isinstance(value, bool):
        type_ok = True
      elif t == "integer" and isinstance(value, int) and not isinstance(value, bool):
        type_ok = True
      elif t == "string" and isinstance(value, str):
        type_ok = True
      elif t == "array" and isinstance(value, list):
        type_ok = True
      elif t == "object" and isinstance(value, dict):
        type_ok = True
    tc.assertTrue(
        type_ok, msg=f"{path}: expected type {expected}, got {type(value).__name__} ({value!r})"
    )
  if "enum" in schema:
    tc.assertIn(value, schema["enum"], msg=f"{path}: value {value!r} not in {schema['enum']}")
  if isinstance(value, dict):
    for req in schema.get("required", ()):
      tc.assertIn(req, value, msg=f"{path}: missing required key '{req}'")
    props = schema.get("properties", {})
    for k, sub_schema in props.items():
      if k in value:
        _assert_matches_schema(tc, value[k], sub_schema, f"{path}.{k}")
    addl = schema.get("additionalProperties")
    if isinstance(addl, dict):
      for k, v in value.items():
        if k not in props:
          _assert_matches_schema(tc, v, addl, f"{path}.{k}")
  elif isinstance(value, list) and "items" in schema:
    for idx, item in enumerate(value):
      _assert_matches_schema(tc, item, schema["items"], f"{path}[{idx}]")


class TestVisualizersUnit(unittest.TestCase):
  """Tests DAG extraction, semantic edge classification, root paths, and ontology profiling."""

  def test_nucleus_hierarchy_and_partonomic_edges(self) -> None:
    term_data = ols_utils.load_example_data("go_0005634_nucleus.json")
    payload = visualize_hierarchy.build_hierarchy_payload(term_data)

    self.assertEqual(payload["target_term"]["id"], "GO:0005634")
    self.assertEqual(payload["target_term"]["label"], "nucleus")
    self.assertGreater(len(payload["nodes"]), 10)
    self.assertGreater(len(payload["edges"]), 10)

    edge_types = {e["type"] for e in payload["edges"]}
    self.assertIn("subClassOf", edge_types)
    self.assertIn("part_of", edge_types)

    for edge in payload["edges"]:
      if edge["type"] == "subClassOf":
        self.assertFalse(edge["is_hierarchical"])
        self.assertEqual(edge["style"]["pattern"], "solid")
      elif edge["type"] == "part_of":
        self.assertTrue(edge["is_hierarchical"])
        self.assertEqual(edge["style"]["pattern"], "dashed")

    # Verify shortest root path from cellular_component (GO:0005575) to nucleus (GO:0005634)
    self.assertTrue(len(payload["root_paths"]) >= 1)
    first_path = payload["root_paths"][0]
    self.assertEqual(first_path[0], "GO:0005575")
    self.assertEqual(first_path[-1], "GO:0005634")

  def test_diabetes_multi_parent_diamond_inheritance(self) -> None:
    term_data = ols_utils.load_example_data("doid_9351_diabetes.json")
    payload = visualize_hierarchy.build_hierarchy_payload(term_data)

    parent_ids = {p["id"] for p in payload["target_term"]["parents"]}
    self.assertIn("DOID:4194", parent_ids)
    self.assertIn("DOID:28", parent_ids)

    xref_dbs = {x["database"] for x in payload["target_term"]["xrefs"]}
    self.assertIn("ICD10CM", xref_dbs)
    self.assertIn("MeSH", xref_dbs)
    self.assertIn("OMIM", xref_dbs)

    # Ensure the collapsible tree starts at the real top term DOID:4 (disease)
    self.assertEqual([t["id"] for t in payload["trees"]], ["DOID:4"])
    self.assertTrue(len(payload["trees"][0]["children"]) >= 1)

  def test_cyclic_graph_safety(self) -> None:
    cyclic_term = {
        "obo_id": "TEST:0001",
        "label": "cyclic focal term",
        "ontology_name": "test",
        "ontology_prefix": "TEST",
        "description": ["Synthetic term with a cycle for defensive testing."],
        "relations": {
            "parents": [{"obo_id": "TEST:0002", "label": "parent term"}],
            "children": [{"obo_id": "TEST:0003", "label": "child term"}],
            "graph": {
                "nodes": [
                    {"obo_id": "TEST:0001", "label": "cyclic focal term"},
                    {"obo_id": "TEST:0002", "label": "parent term"},
                    {"obo_id": "TEST:0003", "label": "child term"},
                ],
                "edges": [
                    # OLS4 `/graph` edges are subject -> object.
                    {"source": "TEST:0001", "target": "TEST:0002", "label": "subClassOf"},
                    {"source": "TEST:0003", "target": "TEST:0001", "label": "part_of"},
                    {"source": "TEST:0002", "target": "TEST:0003", "label": "develops_from"},
                ],
            },
        },
    }
    payload = visualize_hierarchy.build_hierarchy_payload(cyclic_term)
    self.assertEqual(payload["metrics"]["node_count"], 3)
    self.assertIsInstance(payload["trees"], list)
    self.assertGreaterEqual(len(payload["trees"]), 1)

  def test_ontology_and_stats_profiler(self) -> None:
    onto_raw = ols_utils.load_example_data("ontology_go.json")
    stats_raw = json.loads((FIXTURE_DIR / "stats.json").read_text(encoding="utf-8"))
    profile = visualize_ontology.build_ontology_visualization_payload(
        ontology_data=onto_raw,
        stats_data=stats_raw,
    )
    self.assertEqual(profile["ontology_profile"]["ontology_id"], "go")
    self.assertEqual(profile["ontology_profile"]["number_of_terms"], 47852)
    self.assertEqual(profile["ontology_profile"]["root_count"], 3)
    self.assertEqual(profile["repository_stats"]["number_of_ontologies"], 264)
    # Fields absent from the API response are not invented.
    self.assertNotIn("top_ontologies", profile["repository_stats"])
    self.assertNotIn("version", profile["repository_stats"])

  def test_missing_values_are_not_invented(self) -> None:
    profile = visualize_ontology.profile_ontology({"ontologyId": "xyz", "config": {}})
    self.assertEqual(profile["title"], "")
    self.assertEqual(profile["version"], "")
    self.assertEqual(profile["license"]["label"], "")
    self.assertIsNone(profile["number_of_terms"])
    self.assertIsNone(visualize_hierarchy.canonical_node_id({"label": "no id"}))

    term = {
        "obo_id": "TEST:1",
        "label": "t",
        "synonyms": ["plain synonym"],
        "obo_xref": [{"id": "123"}],
        "relations": {
            "ancestors": [{"obo_id": "TEST:9", "label": "far ancestor"}],
            "hierarchicalParents": [{"obo_id": "TEST:2", "label": "hp"}],
            "parents": [{"obo_id": "TEST:3", "label": "p"}],
        },
    }
    payload = visualize_hierarchy.build_hierarchy_payload(term)
    ids = {n["id"] for n in payload["nodes"]}
    # An ancestor with no connecting edge is not wired into an invented lineage.
    self.assertNotIn("TEST:9", ids)
    self.assertEqual(payload["processing_summary"]["unconnected_nodes"], 1)
    self.assertFalse(any("UNKNOWN" in i for i in ids))
    types = {(e["source"], e["type"]) for e in payload["edges"]}
    self.assertIn(("TEST:3", "subClassOf"), types)
    # Untyped hierarchical parent is not guessed to be part_of.
    self.assertIn(("TEST:2", "hierarchical"), types)
    self.assertEqual(payload["target_term"]["synonyms"][0]["scope"], "")
    self.assertEqual(payload["target_term"]["xrefs"][0]["database"], "")
    # No fabricated virtual root: each real top-level term is its own tree.
    self.assertEqual(sorted(t["id"] for t in payload["trees"]), ["TEST:2", "TEST:3"])
    self.assertFalse(payload["nodes"][0]["is_root"])

  def test_lineage_records_connect_ancestors(self) -> None:
    term = {
        "obo_id": "TEST:1",
        "label": "t",
        "relations": {
            "parents": [{"obo_id": "TEST:2", "iri": "http://x/TEST_2", "label": "p"}],
            "ancestors": [
                {"obo_id": "TEST:2", "iri": "http://x/TEST_2", "label": "p"},
                {"obo_id": "TEST:3", "iri": "http://x/TEST_3", "label": "gp", "is_root": True},
            ],
            "lineage": [
                {"iri": "http://x/TEST_2", "obo_id": "TEST:2",
                 "parents": [{"obo_id": "TEST:3", "iri": "http://x/TEST_3"}],
                 "hierarchicalParents": []},
                {"iri": "http://x/TEST_3", "obo_id": "TEST:3",
                 "parents": [], "hierarchicalParents": []},
            ],
        },
    }
    payload = visualize_hierarchy.build_hierarchy_payload(term)
    self.assertEqual(payload["root_paths"], [["TEST:3", "TEST:2", "TEST:1"]])
    depths = {n["id"]: n["depth"] for n in payload["nodes"]}
    self.assertEqual(depths, {"TEST:3": -2, "TEST:2": -1, "TEST:1": 0})

  def test_lineage_registers_unlisted_hierarchical_parents(self) -> None:
    term = {
        "obo_id": "GO:0005634",
        "iri": "http://purl.obolibrary.org/obo/GO_0005634",
        "label": "nucleus",
        "relations": {
            "parents": [
                {"obo_id": "GO:0043231", "iri": "http://purl.obolibrary.org/obo/GO_0043231", "label": "organelle"}
            ],
            "ancestors": [
                {"obo_id": "GO:0043231", "iri": "http://purl.obolibrary.org/obo/GO_0043231", "label": "organelle"}
            ],
            "lineage": [
                {
                    "iri": "http://purl.obolibrary.org/obo/GO_0043231",
                    "obo_id": "GO:0043231",
                    "parents": [],
                    "hierarchicalParents": [
                        {
                            "obo_id": "GO:0005622",
                            "iri": "http://purl.obolibrary.org/obo/GO_0005622",
                            "label": "intracellular anatomical structure",
                            "relation_type": "part_of",
                        }
                    ],
                }
            ],
        },
    }
    payload = visualize_hierarchy.build_hierarchy_payload(term)
    node_ids = {n["id"] for n in payload["nodes"]}
    self.assertIn("GO:0005622", node_ids)
    edge_keys = {(e["source"], e["target"], e["type"]) for e in payload["edges"]}
    self.assertIn(("GO:0005622", "GO:0043231", "part_of"), edge_keys)
    self.assertEqual(payload["root_paths"], [["GO:0005622", "GO:0043231", "GO:0005634"]])

  def test_input_shape_coercion_iri_preservation_topology_and_deep_chain(self) -> None:
    # Real EFO IRI preserved despite later sparse stub; colon ID doesn't crash;
    # None elements do not fabricate "None"; string in_subset does not explode.
    term = {
        "obo_id": "EFO:0000400",
        "iri": "http://www.ebi.ac.uk/efo/EFO_0000400",
        "label": "diabetes",
        "description": [None, "Real description"],
        "synonyms": [None, "dm"],
        "obo_synonym": [{"name": None, "scope": "EXACT"}],
        "annotation": {"comment": [None, "Curated note"], "consider": "EFO:0000401"},
        "in_subset": "efo_slim",
        "relations": {
            "parents": [{"obo_id": "foo-bar:123", "label": "non-obo parent"}],
            "graph": {
                "nodes": [
                    {"obo_id": "EFO:0000400"},
                    {"obo_id": "ISO:1", "label": "island a"},
                    {"obo_id": "ISO:2", "label": "island b"},
                ],
                "edges": [
                    {"source": "ISO:2", "target": "ISO:1", "label": "subClassOf"}
                ],
            },
        },
    }
    payload = visualize_hierarchy.build_hierarchy_payload(term)
    self.assertEqual(payload["target_term"]["iri"], "http://www.ebi.ac.uk/efo/EFO_0000400")
    self.assertEqual(payload["target_term"]["definition"], "Real description")
    self.assertEqual([s["name"] for s in payload["target_term"]["synonyms"]], ["dm"])
    self.assertEqual(payload["target_term"]["comments"], ["Curated note"])
    self.assertEqual(payload["target_term"]["consider"], ["EFO:0000401"])
    self.assertEqual(payload["target_term"]["subsets"], ["efo_slim"])
    node_ids = {n["id"] for n in payload["nodes"]}
    self.assertIn("foo-bar:123", node_ids)
    # Disconnected island is removed and counted as unconnected
    self.assertNotIn("ISO:1", node_ids)
    self.assertNotIn("ISO:2", node_ids)
    self.assertEqual(payload["processing_summary"]["unconnected_nodes"], 2)

    # Side-branch depths and edge-order determinism
    def build_diamond_with_side(reverse_edges: bool) -> dict:
      edges = [
          {"source": "T:1", "target": "T:A", "label": "subClassOf"},
          {"source": "T:1", "target": "T:B", "label": "subClassOf"},
          {"source": "T:A", "target": "T:R", "label": "subClassOf"},
          {"source": "T:B", "target": "T:R", "label": "subClassOf"},
          {"source": "T:U", "target": "T:R", "label": "subClassOf"},
      ]
      if reverse_edges:
        edges = list(reversed(edges))
      return visualize_hierarchy.build_hierarchy_payload({
          "obo_id": "T:1",
          "label": "target",
          "relations": {
              "graph": {
                  "nodes": [
                      {"obo_id": "T:1", "label": "target"},
                      {"obo_id": "T:A", "label": "branch a"},
                      {"obo_id": "T:B", "label": "branch b"},
                      {"obo_id": "T:R", "label": "root"},
                      {"obo_id": "T:U", "label": "uncle"},
                  ],
                  "edges": edges,
              }
          },
      })

    p_fwd = build_diamond_with_side(False)
    p_rev = build_diamond_with_side(True)
    self.assertEqual(p_fwd["root_paths"], p_rev["root_paths"])
    self.assertEqual(p_fwd["root_paths"], [["T:R", "T:A", "T:1"]])
    depths = {n["id"]: n["depth"] for n in p_fwd["nodes"]}
    self.assertEqual(depths["T:U"], -1)

    # Deep 15-hop chain must not truncate target term from trees
    chain_nodes = [{"obo_id": f"GO:{i:07d}", "label": f"node {i}"} for i in range(16)]
    chain_edges = [
        {"source": f"GO:{i:07d}", "target": f"GO:{i - 1:07d}", "label": "subClassOf"}
        for i in range(1, 16)
    ]
    deep_payload = visualize_hierarchy.build_hierarchy_payload({
        "obo_id": "GO:0000015",
        "label": "node 15",
        "relations": {"graph": {"nodes": chain_nodes, "edges": chain_edges}},
    })
    def collect_tree_ids(node: dict) -> set[str]:
      ids = {node["id"]}
      for child in node.get("children", []):
        ids.update(collect_tree_ids(child))
      return ids
    all_tree_ids = set().union(*(collect_tree_ids(t) for t in deep_payload["trees"]))
    self.assertIn("GO:0000015", all_tree_ids)

    # Malformed non-list graph.nodes/edges, whitespace relation_type, and typed edge superseding untyped
    malformed_graph_term = {
        "obo_id": "TEST:10",
        "label": 42,
        "relations": {
            "graph": {"nodes": 123, "edges": "bad"},
            "hierarchicalParents": [{"obo_id": "TEST:11", "label": "p", "relation_type": "   "}],
            "lineage": [
                {
                    "obo_id": "TEST:10",
                    "parents": [{"obo_id": "TEST:11", "label": "p"}],
                    "hierarchicalParents": [],
                }
            ],
        },
    }
    mal_payload = visualize_hierarchy.build_hierarchy_payload(malformed_graph_term)
    self.assertEqual(mal_payload["target_term"]["label"], "42")
    self.assertEqual(
        [(e["source"], e["target"], e["type"]) for e in mal_payload["edges"]],
        [("TEST:11", "TEST:10", "subClassOf")],
    )
    self.assertEqual(visualize_hierarchy.normalize_relation_type("   "), "hierarchical")
    self.assertEqual(visualize_hierarchy.normalize_relation_type(None), "hierarchical")

    with self.assertRaises(ValueError):
      generate_dashboard.assemble_dashboard_data(
          graph_data={"target_term": "bad", "nodes": "bad"}
      )
    # visualize_ontology string slicing, bool/float coercion, BOM, and non-object JSON
    onto_prof = visualize_ontology.profile_ontology({
        "ontologyId": "go",
        "numberOfTerms": 47852.0,
        "numberOfProperties": True,
        "numberOfIndividuals": float("inf"),
        "config": {"annotations": {"license": "http://creativecommons.org/licenses/by/4.0/"}},
        "roots": [{"obo_id": "GO:0005575", "label": "cc", "description": "A root description"}],
    })
    self.assertEqual(onto_prof["number_of_terms"], 47852)
    self.assertIsNone(onto_prof["number_of_properties"])
    self.assertIsNone(onto_prof["number_of_individuals"])
    self.assertEqual(onto_prof["license"]["url"], "http://creativecommons.org/licenses/by/4.0/")
    self.assertEqual(onto_prof["roots"][0]["description"], "A root description")

    stats_prof = visualize_ontology.profile_repository_stats({
        "numberOfOntologies": "264",
        "numberOfClasses": True,
        "numberOfProperties": float("inf"),
        "numberOfIndividuals": 10.0,
    })
    self.assertEqual(stats_prof["number_of_ontologies"], 264)
    self.assertIsNone(stats_prof["number_of_classes"])
    self.assertIsNone(stats_prof["number_of_properties"])
    self.assertEqual(stats_prof["number_of_individuals"], 10)

    with tempfile.TemporaryDirectory() as tmpdir:
      arr_path = Path(tmpdir) / "arr.json"
      arr_path.write_text("[1, 2, 3]", encoding="utf-8")
      self.assertEqual(
          visualize_ontology.main(["--stats_json", str(arr_path), "-o", str(Path(tmpdir) / "out.json")]),
          1,
      )
      bom_path = Path(tmpdir) / "bom.json"
      bom_path.write_text('{"numberOfOntologies": 287}', encoding="utf-8-sig")
      out_path = Path(tmpdir) / "bom_out.json"
      self.assertEqual(
          visualize_ontology.main(["--stats_json", str(bom_path), "-o", str(out_path)]),
          0,
      )
      self.assertEqual(
          json.loads(out_path.read_text(encoding="utf-8"))["repository_stats"]["number_of_ontologies"],
          287,
      )

  def test_dashboard_schema_conformance(self) -> None:
    schema = json.loads(
        (PROJECT_ROOT / "assets" / "dashboard_schema.json").read_text(encoding="utf-8")
    )
    minimal_term = {"obo_id": "TEST:1", "label": "minimal"}
    hier = visualize_hierarchy.build_hierarchy_payload(minimal_term)
    self.assertIsNone(hier["target_term"]["is_defining_ontology"])
    _assert_matches_schema(self, hier, schema)

    full_dash = generate_dashboard.assemble_dashboard_data(
        term_data=ols_utils.load_example_data("go_0005634_nucleus.json")
    )
    _assert_matches_schema(self, full_dash, schema)

    onto_only = generate_dashboard.assemble_dashboard_data(
        ontology_data=ols_utils.load_example_data("ontology_go.json")
    )
    _assert_matches_schema(self, onto_only, schema)

  @unittest.skipUnless(shutil.which("node"), "node is required for JS parity tests")
  def test_js_load_json_parity_with_python_visualizer(self) -> None:
    base_dash = generate_dashboard.assemble_dashboard_data(
        term_data=ols_utils.load_example_data("go_0005634_nucleus.json")
    )
    html_doc = generate_dashboard.render_dashboard_html(base_dash)
    marker = "<!-- Interactive dashboard controller -->\n  <script>\n"
    start = html_doc.index(marker) + len(marker)
    end = html_doc.index("\n  </script>", start)
    js_src = html_doc[start:end]

    harness = (
        """
const noop = () => {};
const fakeEl = () => ({
  style: {}, classList: { toggle: noop, add: noop, remove: noop },
  setAttribute: noop, removeAttribute: noop, getAttribute: () => "",
  addEventListener: noop, appendChild: noop, querySelectorAll: () => [],
  getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 560 }),
  getContext: () => ({
    clearRect: noop, save: noop, restore: noop, beginPath: noop, moveTo: noop,
    lineTo: noop, stroke: noop, arc: noop, fill: noop, setLineDash: noop,
    strokeText: noop, fillText: noop
  }),
  innerHTML: "", textContent: "", value: ""
});
global.window = {
  __OLS_DATA__: """
        + json.dumps(base_dash)
        + """,
  location: { protocol: "file:", href: "file:///dashboard.html", origin: "null", search: "" },
  localStorage: { getItem: () => null, setItem: noop },
  addEventListener: noop
};
global.document = {
  documentElement: { _a: {}, setAttribute(k, v) { this._a[k] = v; }, getAttribute(k) { return this._a[k] || ""; } },
  getElementById: fakeEl, querySelector: fakeEl, querySelectorAll: () => [], createElement: fakeEl
};
global.requestAnimationFrame = noop;
"""
        + js_src
        + """
const raw = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(window.__OLS_PROCESS_UPLOAD__(raw, "upload.json")));
"""
    )

    synthetic_edge_cases = {
        "obo_id": "GO:0005634",
        "iri": "http://purl.obolibrary.org/obo/GO_0005634",
        "label": "nucleus",
        "ontology_name": "go",
        "ontology_prefix": "GO",
        "annotation": {"comment": ["Curation comment"]},
        "obo_xref": [
            ["nested-array-ignored"],
            {"database": "OMIM", "id": "125853", "description": "Diabetes"},
            {"database": "OMIM", "id": "../125853?a=1&b=$&#frag", "description": "Encoded"},
        ],
        "relations": {
            "parents": [{"obo_id": "GO:0043231", "label": "organelle"}],
            "graph": {
                "nodes": [
                    {"obo_id": "GO:0005634", "label": "nucleus"},
                    {"iri": "http://example.org/obo?v=1#GO_0005635", "label": 99},
                    {"obo_id": "GO:0005636", "label": "proto child"},
                ],
                "edges": [
                    {"source": "GO_0005635", "target": "GO_0005634", "label": "part_of"},
                    {"source": "GO_0005636", "target": "GO_0005634", "label": "constructor"},
                    {"source": "GO_0005636", "target": "GO_0005634", "label": "__proto__"},
                ],
            },
            "lineage": [
                {
                    "obo_id": "GO:0043231",
                    "parents": [],
                    "hierarchicalParents": [
                        {"obo_id": "GO:0005622", "label": "intracellular", "relation_type": "part_of"}
                    ],
                }
            ],
        },
    }

    cases = [
        (fname, ols_utils.load_example_data(fname)) for fname in ols_utils.EXAMPLE_TERM_FILES
    ] + [("synthetic_underscore_and_lineage", synthetic_edge_cases)]

    schema = json.loads(
        (PROJECT_ROOT / "assets" / "dashboard_schema.json").read_text(encoding="utf-8")
    )
    with tempfile.TemporaryDirectory() as tmpdir:
      runner = Path(tmpdir) / "parity.js"
      runner.write_text(harness, encoding="utf-8")
      for name, raw in cases:
        py_out = visualize_hierarchy.build_hierarchy_payload(raw)
        proc = subprocess.run(
            ["node", str(runner)],
            input=json.dumps(raw),
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"{name}: {proc.stderr}")
        js_out = json.loads(proc.stdout)
        _assert_matches_schema(self, js_out, schema)
        for field in (
            "target_term",
            "nodes",
            "edges",
            "trees",
            "root_paths",
            "metrics",
            "processing_summary",
            "citations",
            "disclaimer",
        ):
          self.assertEqual(js_out[field], py_out[field], msg=f"{name}: mismatch in {field}")
        self.assertEqual(
            js_out["input_summary"]["double_encoded_iri"],
            py_out["input_summary"]["double_encoded_iri"],
            msg=f"{name}: double_encoded_iri mismatch",
        )
        if name == "synthetic_underscore_and_lineage":
          encoded_xref = next(
              x for x in js_out["target_term"]["xrefs"] if x["description"] == "Encoded"
          )
          self.assertEqual(
              encoded_xref["url"],
              "https://www.omim.org/entry/..%2F125853%3Fa%3D1%26b%3D%24%26%23frag",
          )
          self.assertEqual(js_out["metrics"]["relation_counts"]["constructor"], 1)
          self.assertEqual(js_out["metrics"]["relation_counts"]["__proto__"], 1)

if __name__ == "__main__":
  unittest.main()
