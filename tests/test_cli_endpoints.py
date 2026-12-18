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
"""CLI smoke and endpoint wrapper tests for all modular scripts in `scripts/`."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
  sys.path.insert(0, str(SCRIPTS_DIR))

import generate_dashboard  # pylint: disable=wrong-import-position
import get_individual  # pylint: disable=wrong-import-position
import get_ontology  # pylint: disable=wrong-import-position
import get_property  # pylint: disable=wrong-import-position
import get_stats  # pylint: disable=wrong-import-position
import get_term  # pylint: disable=wrong-import-position
import ols_utils  # pylint: disable=wrong-import-position
import search_ols  # pylint: disable=wrong-import-position
import suggest_ols  # pylint: disable=wrong-import-position
import visualize_hierarchy  # pylint: disable=wrong-import-position
import visualize_ontology  # pylint: disable=wrong-import-position

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_ols_api import patch_ols_api  # pylint: disable=wrong-import-position,import-error


class TestCliEndpoints(unittest.TestCase):
  """Tests all modular CLI scripts against recorded OLS4 API responses."""

  def setUp(self) -> None:
    self.patcher, self.api = patch_ols_api()
    self.patcher.start()
    self.addCleanup(self.patcher.stop)

  def test_search_and_suggest_cli(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      search_out = Path(tmpdir) / "search.json"
      rc = search_ols.main(
          ["--query", "diabetes", "--rows", "5", "--output", str(search_out)]
      )
      self.assertEqual(rc, 0)
      data = json.loads(search_out.read_text(encoding="utf-8"))
      docs = data["response"]["docs"]
      self.assertGreaterEqual(len(docs), 1)
      self.assertEqual(docs[0]["obo_id"], "DOID:9351")

      suggest_out = Path(tmpdir) / "suggest.json"
      rc_sug = suggest_ols.main(
          ["--query", "diabet", "--rows", "5", "--output", str(suggest_out)]
      )
      self.assertEqual(rc_sug, 0)
      sug_data = json.loads(suggest_out.read_text(encoding="utf-8"))
      self.assertGreaterEqual(len(sug_data["response"]["docs"]), 1)

  def test_get_term_property_individual_ontology_stats_cli(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      tmp = Path(tmpdir)

      # 1. get_term.py
      term_out = tmp / "term.json"
      rc = get_term.main(
          [
              "--obo_id",
              "GO:0005634",
              "--relations",
              "parents,children,ancestors,hierarchicalParents,hierarchicalChildren,graph",
              "--summary",
              "--output",
              str(term_out),
          ]
      )
      self.assertEqual(rc, 0)
      term_json = json.loads(term_out.read_text(encoding="utf-8"))
      self.assertEqual(term_json["obo_id"], "GO:0005634")
      self.assertIn("relations", term_json)
      self.assertIn("parents", term_json["relations"])

      # 2. get_property.py
      prop_out = tmp / "property.json"
      rc = get_property.main(
          [
              "--obo_id",
              "BFO:0000050",
              "--ontology",
              "ro",
              "--relations",
              "parents,children",
              "--output",
              str(prop_out),
          ]
      )
      self.assertEqual(rc, 0)
      prop_json = json.loads(prop_out.read_text(encoding="utf-8"))
      self.assertEqual(prop_json["label"], "part of")

      # 3. get_individual.py
      ind_out = tmp / "individual.json"
      rc = get_individual.main(
          [
              "--obo_id",
              "ENVO:01001571",
              "--ontology",
              "envo",
              "--relations",
              "types",
              "--output",
              str(ind_out),
          ]
      )
      self.assertEqual(rc, 0)
      ind_json = json.loads(ind_out.read_text(encoding="utf-8"))
      self.assertEqual(ind_json["obo_id"], "ENVO:01001571")
      self.assertEqual(ind_json["label"], "Australasia Ecoregion")

      # 4. get_ontology.py
      onto_out = tmp / "ontology.json"
      rc = get_ontology.main(
          ["--ontology", "go", "--output", str(onto_out)]
      )
      self.assertEqual(rc, 0)
      onto_json = json.loads(onto_out.read_text(encoding="utf-8"))
      self.assertEqual(onto_json["ontologyId"], "go")

      # 5. get_stats.py
      stats_out = tmp / "stats.json"
      rc = get_stats.main(["--output", str(stats_out)])
      self.assertEqual(rc, 0)
      stats_json = json.loads(stats_out.read_text(encoding="utf-8"))
      self.assertEqual(stats_json["numberOfOntologies"], 264)

      # 6. visualize_hierarchy.py
      graph_out = tmp / "graph.json"
      rc = visualize_hierarchy.main(
          ["--term_json", str(term_out), "--output", str(graph_out)]
      )
      self.assertEqual(rc, 0)

      # 7. visualize_ontology.py
      onto_prof_out = tmp / "onto_profile.json"
      rc = visualize_ontology.main(
          [
              "--ontology_json",
              str(onto_out),
              "--stats_json",
              str(stats_out),
              "--output",
              str(onto_prof_out),
          ]
      )
      self.assertEqual(rc, 0)

      # 8. generate_dashboard.py
      dash_out = tmp / "dashboard.html"
      rc = generate_dashboard.main(
          [
              "--term_json",
              str(term_out),
              "--graph_json",
              str(graph_out),
              "--ontology_json",
              str(onto_out),
              "--stats_json",
              str(stats_out),
              "--output",
              str(dash_out),
          ]
      )
      self.assertEqual(rc, 0)
      self.assertTrue(dash_out.is_file())
      html_text = dash_out.read_text(encoding="utf-8")
      self.assertIn("d3.min.js", html_text)
      self.assertIn("window.__OLS_DATA__", html_text)

  def test_mock_flag_is_rejected(self) -> None:
    cases = [
        (search_ols, ["--query", "diabetes", "--mock", "--output", "x.json"]),
        (suggest_ols, ["--query", "diab", "--mock", "--output", "x.json"]),
        (get_term, ["--obo_id", "GO:0005634", "--mock", "--output", "x.json"]),
        (get_property, ["--obo_id", "BFO:0000050", "--mock", "--output", "x.json"]),
        (get_individual, ["--obo_id", "ENVO:01001571", "--mock", "--output", "x.json"]),
        (get_ontology, ["--ontology", "go", "--mock", "--output", "x.json"]),
        (get_stats, ["--mock", "--output", "x.json"]),
    ]
    for module, argv in cases:
      stderr = io.StringIO()
      with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
        module.build_parser().parse_args(argv)
      self.assertIn("unrecognized arguments: --mock", stderr.getvalue())

  def test_get_individual_jstree_preserves_list_payload(self) -> None:
    res = get_individual.get_individual(
        obo_id="ENVO:01001571", ontology="envo", relations="jstree"
    )
    self.assertIn("relations", res)
    jstree = res["relations"]["jstree"]
    self.assertIsInstance(jstree, list)
    self.assertEqual(len(jstree), 1)
    self.assertEqual(jstree[0]["id"], "n1")

  def test_cli_validation_traversal_iri_conflict_and_relations(self) -> None:
    # Path traversal in --ontology must fail before any HTTP request
    with self.assertRaises(ValueError):
      get_ontology.get_ontology(ontology="../v2/stats")
    with self.assertRaises(ValueError):
      get_ontology.get_ontology(ontology="   ")
    with self.assertRaises(ValueError):
      get_term.get_term(obo_id="GO:0005634", ontology="../v2/stats")
    with self.assertRaises(ValueError):
      get_property.get_property(obo_id="BFO:0000050", ontology="../v2/stats")
    with self.assertRaises(ValueError):
      get_individual.get_individual(obo_id="ENVO:01001571", ontology="../v2/stats")
    with self.assertRaises(ValueError):
      search_ols.search_ols(query="diabetes", ontology="../v2/stats")
    with self.assertRaises(ValueError):
      suggest_ols.suggest_ols(query="diab", ontology="../v2/stats")

    # Non-HTTP --iri, conflicting --obo_id + --iri, and invalid --relations
    # must fail BEFORE issuing the primary HTTP request.
    with self.assertRaises(ValueError):
      get_term.get_term(iri="javascript:alert(1)", ontology="go")
    with self.assertRaises(ValueError):
      get_term.get_term(
          obo_id="GO:0005634", iri="http://purl.obolibrary.org/obo/DOID_9351"
      )
    with self.assertRaises(ValueError):
      get_term.get_term(obo_id="GO:0005634", relations="INVALID_REL")
    with self.assertRaises(ValueError):
      get_property.get_property(obo_id="BFO:0000050", ontology="ro", relations="bad")
    with self.assertRaises(ValueError):
      get_individual.get_individual(
          obo_id="ENVO:01001571", ontology="envo", relations="bad"
      )

    # get_ontology pagination and conflicting --list + --ontology
    with self.assertRaises(ValueError):
      get_ontology.get_ontology(list_all=True, page=-1)
    with self.assertRaises(ValueError):
      get_ontology.get_ontology(list_all=True, size=0)
    with self.assertRaises(ValueError):
      get_ontology.get_ontology(ontology="go", list_all=True)

    # Empty comma-only parent filter and invalid programmatic entity_type fail closed
    with self.assertRaises(ValueError):
      search_ols.search_ols(query="diabetes", children_of=", ,")
    with self.assertRaises(ValueError):
      search_ols.search_ols(query="diabetes", entity_type="bogus")
    with self.assertRaises(ValueError):
      search_ols.search_ols(query="diabetes", entity_type="   ")
    with self.assertRaises(ValueError):
      get_term.get_term(ontology="go", roots=True, preferred_roots=True)
    with self.assertRaises(ValueError):
      get_ontology.get_ontology(list_all=True, page=True)  # type: ignore[arg-type]

    self.assertEqual(self.api.requested_urls, [])

    # Trailing slash on BASE_URL never produces double slashes in request URLs
    with mock.patch.object(ols_utils, "BASE_URL", "https://www.ebi.ac.uk/ols4/api/"):
      get_stats.get_stats()
    self.assertEqual(
        self.api.requested_urls[-1], "https://www.ebi.ac.uk/ols4/api/v2/stats"
    )

    # Duplicate relations are deduplicated so only 1 relation request is made
    get_term.get_term(obo_id="GO:0005634", relations="parents,parents,parents")
    parent_calls = [u for u in self.api.requested_urls if u.endswith("/parents")]
    self.assertEqual(len(parent_calls), 1)

  def test_non_object_and_null_nested_api_responses_handled_safely(self) -> None:
    with mock.patch.object(ols_utils, "_http_get", return_value=["not", "an", "object"]):
      with self.assertRaises(RuntimeError):
        get_term.get_term(obo_id="GO:0005634")
      with self.assertRaises(RuntimeError):
        get_ontology.get_ontology(ontology="go")
      with self.assertRaises(RuntimeError):
        get_stats.get_stats()

    with tempfile.TemporaryDirectory() as tmpdir:
      with mock.patch.object(ols_utils, "_http_get", return_value={"response": None}):
        self.assertEqual(
            search_ols.main(["--query", "diabetes", "-o", str(Path(tmpdir) / "s.json")]),
            0,
        )
        self.assertEqual(
            suggest_ols.main(["--query", "diab", "-o", str(Path(tmpdir) / "g.json")]),
            0,
        )

    summary = get_term.format_term_summary({
        "obo_id": "GO:0005634",
        "label": "nucleus",
        "description": "A membrane-bounded organelle.",
        "relations": "not-a-dict",
    })
    self.assertIn("Definition: A membrane-bounded organelle.", summary)
    self.assertEqual(get_term.fetch_ancestor_lineage({"ancestors": "bad"}, "go"), [])

  def test_unknown_term_fails_instead_of_substituting(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      rc = get_term.main(
          ["--obo_id", "GO:9999999", "--output", str(Path(tmpdir) / "t.json")]
      )
      self.assertEqual(rc, 1)
      self.assertFalse((Path(tmpdir) / "t.json").exists())


if __name__ == "__main__":
  unittest.main()
