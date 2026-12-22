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
"""Unified end-to-end pipeline orchestrator for the `embl-ebi-ols-visualize` skill."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
  sys.path.insert(0, str(SCRIPT_DIR))

import generate_dashboard  # pylint: disable=wrong-import-position
import get_ontology  # pylint: disable=wrong-import-position
import get_stats  # pylint: disable=wrong-import-position
import get_term  # pylint: disable=wrong-import-position
import ols_utils  # pylint: disable=wrong-import-position
import search_ols  # pylint: disable=wrong-import-position
import visualize_hierarchy  # pylint: disable=wrong-import-position
import visualize_ontology  # pylint: disable=wrong-import-position

DEFAULT_PIPELINE_RELATIONS = (
    "parents,children,ancestors,hierarchicalParents,hierarchicalChildren,"
    "hierarchicalAncestors,graph"
)


def _nonempty_str(val: Any) -> str | None:
  """Returns stripped string if `val` is a non-empty `str`, else `None`."""
  if isinstance(val, str):
    stripped = val.strip()
    if stripped:
      return stripped
  return None


def resolve_query_to_entity(
    query: str,
    ontology: str | None = None,
) -> tuple[str | None, str | None, str | None, dict[str, Any]]:
  """Resolves a search keyword to `(obo_id, iri, ontology_slug, search_payload)`."""
  search_payload: dict[str, Any] = {}
  matched_docs: list[dict[str, Any]] = []
  for exact, defining in ((True, True), (False, False)):
    search_payload = search_ols.search_ols(
        query=query,
        ontology=ontology,
        entity_type="class",
        exact=exact,
        defining=defining,
        rows=10,
    )
    matched_docs, _ = ols_utils.extract_response_docs(search_payload)
    if matched_docs:
      break

  if not matched_docs:
    raise LookupError(
        f"No ontology terms found matching query='{query}'"
        + (f" in ontology='{ontology}'." if ontology else ".")
    )

  top_doc = next(
      (doc for doc in matched_docs if doc.get("is_defining_ontology")),
      matched_docs[0],
  )
  resolved_iri = _nonempty_str(top_doc.get("iri"))
  resolved_obo_id = _nonempty_str(top_doc.get("obo_id"))
  if not resolved_obo_id and resolved_iri:
    resolved_obo_id = ols_utils.iri_to_obo_id(resolved_iri) or None
  if not resolved_obo_id and not resolved_iri:
    raise LookupError(
        f"Matched OLS4 search document for query='{query}' has no usable iri or obo_id."
    )
  onto_str = _nonempty_str(top_doc.get("ontology_name"))
  resolved_ontology = onto_str.lower() if onto_str else ontology
  return resolved_obo_id, resolved_iri, resolved_ontology, search_payload


def _validate_pipeline_inputs(
    obo_id: str | None,
    iri: str | None,
    query: str | None,
    ontology: str | None,
    relations: str,
    include_stats: bool,
) -> str | None:
  """Validates all pipeline inputs fail-closed before touching disk or network."""
  for flag, val in (("--obo_id", obo_id), ("--iri", iri), ("--query", query)):
    if val is not None and _nonempty_str(val) is None:
      raise ValueError(f"{flag} must not be empty or whitespace.")

  if not any([obo_id, iri, query, ontology, include_stats]):
    raise ValueError(
        "Provide at least one of --obo_id, --iri, --query, --ontology, or --stats."
    )

  normalized_ontology = (
      ols_utils.validate_ontology_slug(ontology) if ontology is not None else None
  )

  if obo_id or iri or query:
    get_term.parse_relations_arg(relations)
  if obo_id or iri:
    ols_utils.resolve_entity_target(obo_id, iri, normalized_ontology, "term")
  return normalized_ontology


@dataclass(frozen=True)
class _TermStageResult:
  search_json_path: Path | None = None
  term_json_path: Path | None = None
  hierarchy_json_path: Path | None = None
  hierarchy_payload: dict[str, Any] | None = None
  resolved_ontology: str | None = None


@dataclass(frozen=True)
class _CorpusStageResult:
  ontology_json_path: Path | None = None
  stats_json_path: Path | None = None
  ontology_profile_path: Path | None = None
  onto_data: dict[str, Any] | None = None
  stats_data: dict[str, Any] | None = None
  onto_profile_payload: dict[str, Any] | None = None


def _run_term_stage(
    out_dir: Path,
    obo_id: str | None,
    iri: str | None,
    query: str | None,
    ontology: str | None,
    relations: str,
) -> _TermStageResult:
  """Resolves optional search query, fetches term data, and compiles hierarchy JSON."""
  resolved_obo_id = obo_id
  resolved_iri = iri
  resolved_ontology = ontology
  search_json_path: Path | None = None

  if query and not (resolved_obo_id or resolved_iri):
    (
        resolved_obo_id,
        resolved_iri,
        resolved_ontology,
        search_payload,
    ) = resolve_query_to_entity(query=query, ontology=ontology)
    if resolved_iri:
      # Avoid false-positive OBO/IRI conflict checks when OLS4 returns a non-OBO PURL IRI.
      resolved_obo_id = None
    search_json_path = ols_utils.write_json_output(
        search_payload, out_dir / "search_results.json"
    )

  if not (resolved_obo_id or resolved_iri):
    return _TermStageResult(
        search_json_path=search_json_path,
        resolved_ontology=resolved_ontology,
    )

  term_data = get_term.get_term(
      obo_id=resolved_obo_id,
      iri=resolved_iri,
      ontology=resolved_ontology,
      relations=relations,
      lineage=True,
  )
  term_json_path = ols_utils.write_json_output(term_data, out_dir / "term.json")
  if not resolved_ontology:
    onto_str = _nonempty_str(term_data.get("ontology_name"))
    resolved_ontology = onto_str.lower() if onto_str else None

  hierarchy_payload = visualize_hierarchy.build_hierarchy_payload(term_data)
  hierarchy_json_path = ols_utils.write_json_output(
      hierarchy_payload, out_dir / "hierarchy_graph.json"
  )
  return _TermStageResult(
      search_json_path=search_json_path,
      term_json_path=term_json_path,
      hierarchy_json_path=hierarchy_json_path,
      hierarchy_payload=hierarchy_payload,
      resolved_ontology=resolved_ontology,
  )


def _run_corpus_stage(
    out_dir: Path,
    resolved_ontology: str | None,
    include_stats: bool,
    has_term_target: bool,
) -> _CorpusStageResult:
  """Fetches optional ontology metadata and global stats, then compiles profile JSON."""
  onto_data: dict[str, Any] | None = None
  ontology_json_path: Path | None = None
  if resolved_ontology and (include_stats or not has_term_target):
    onto_data = get_ontology.get_ontology(
        ontology=resolved_ontology, include_roots=True
    )
    ontology_json_path = ols_utils.write_json_output(
        onto_data, out_dir / "ontology.json"
    )

  stats_data: dict[str, Any] | None = None
  stats_json_path: Path | None = None
  if include_stats or not has_term_target:
    stats_data = get_stats.get_stats()
    stats_json_path = ols_utils.write_json_output(
        stats_data, out_dir / "stats.json"
    )

  if not (onto_data or stats_data):
    return _CorpusStageResult(
        ontology_json_path=ontology_json_path,
        stats_json_path=stats_json_path,
        onto_data=onto_data,
        stats_data=stats_data,
    )

  onto_profile_payload = visualize_ontology.build_ontology_visualization_payload(
      ontology_data=onto_data,
      stats_data=stats_data,
  )
  ontology_profile_path = ols_utils.write_json_output(
      onto_profile_payload, out_dir / "ontology_profile.json"
  )
  return _CorpusStageResult(
      ontology_json_path=ontology_json_path,
      stats_json_path=stats_json_path,
      ontology_profile_path=ontology_profile_path,
      onto_data=onto_data,
      stats_data=stats_data,
      onto_profile_payload=onto_profile_payload,
  )


def run_pipeline(
    output_dir: str | Path,
    obo_id: str | None = None,
    iri: str | None = None,
    query: str | None = None,
    ontology: str | None = None,
    relations: str = DEFAULT_PIPELINE_RELATIONS,
    include_stats: bool = False,
) -> dict[str, Any]:
  """Executes the complete OLS4 lookup, hierarchy compilation, and dashboard pipeline.

  Args:
    output_dir: Directory where JSON artifacts and `dashboard.html` will be saved.
    obo_id: Optional OBO-style identifier (`GO:0005634`, `DOID:9351`).
    iri: Optional full canonical IRI.
    query: Optional keyword string for automatic entity resolution.
    ontology: Optional ontology slug (`go`, `doid`, `hp`).
    relations: Comma-separated hierarchical relations to fetch.
    include_stats: If True, fetches ontology metadata and global `/v2/stats`.

  Returns:
    Dictionary summarizing generated paths and metrics.
  """
  normalized_ontology = _validate_pipeline_inputs(
      obo_id, iri, query, ontology, relations, include_stats
  )

  license_guard_path = ols_utils.verify_license_guard()
  out_dir = Path(output_dir)
  out_dir.mkdir(parents=True, exist_ok=True)

  term_stage = _run_term_stage(
      out_dir, obo_id, iri, query, normalized_ontology, relations
  )

  corpus_stage = _run_corpus_stage(
      out_dir,
      term_stage.resolved_ontology,
      include_stats,
      has_term_target=term_stage.hierarchy_payload is not None,
  )

  # Assemble dashboard directly from in-memory payloads to avoid re-reading JSON files.
  dashboard_data = generate_dashboard.assemble_dashboard_data(
      graph_data=term_stage.hierarchy_payload,
      ontology_data=corpus_stage.onto_profile_payload,
  )
  dashboard_path = ols_utils.write_text_atomic(
      generate_dashboard.render_dashboard_html(dashboard_data),
      out_dir / "dashboard.html",
  )

  return {
      "license_guard": str(license_guard_path),
      "output_dir": str(out_dir),
      "search_json": (
          str(term_stage.search_json_path) if term_stage.search_json_path else None
      ),
      "term_json": (
          str(term_stage.term_json_path) if term_stage.term_json_path else None
      ),
      "hierarchy_json": (
          str(term_stage.hierarchy_json_path)
          if term_stage.hierarchy_json_path
          else None
      ),
      "ontology_json": (
          str(corpus_stage.ontology_json_path)
          if corpus_stage.ontology_json_path
          else None
      ),
      "stats_json": (
          str(corpus_stage.stats_json_path) if corpus_stage.stats_json_path else None
      ),
      "ontology_profile_json": (
          str(corpus_stage.ontology_profile_path)
          if corpus_stage.ontology_profile_path
          else None
      ),
      "dashboard_html": str(dashboard_path),
      "hierarchy_payload": term_stage.hierarchy_payload,
      "ontology_data": corpus_stage.onto_data,
      "stats_data": corpus_stage.stats_data,
  }


def format_pipeline_summary(result: dict[str, Any]) -> str:
  """Formats the terminal summary for `run_pipeline.py`."""
  lines = [
      "========================================================================",
      "EMBL-EBI OLS Visualize Skill (embl-ebi-ols-visualize) Pipeline Summary",
      "========================================================================",
  ]
  hierarchy = result.get("hierarchy_payload")
  if isinstance(hierarchy, dict):
    target = hierarchy.get("target_term", {})
    metrics = hierarchy.get("metrics", {})
    lines.extend([
        f"Target Term      : {target.get('label', 'N/A')} ({target.get('id', 'N/A')})",
        f"Defining Ontology: {target.get('ontology_prefix', 'N/A')} ({target.get('ontology', 'N/A')})",
        f"Canonical IRI    : {target.get('iri', 'N/A')}",
        f"Graph Metrics    : {metrics.get('node_count', 0)} nodes, {metrics.get('edge_count', 0)} semantic edges",
        (
            f"Lineage Counts   : {metrics.get('ancestor_count', 0)} ancestors, "
            f"{metrics.get('direct_parent_count', 0)} direct parents, "
            f"{metrics.get('direct_child_count', 0)} direct/partonomic children"
        ),
    ])
  elif result.get("ontology_data"):
    ontology_meta = result["ontology_data"]
    lines.extend([
        f"Ontology Profiled: {ontology_meta.get('ontologyId', 'N/A')}",
        f"Total Terms      : {ontology_meta.get('numberOfTerms', 0)}",
        f"Total Properties : {ontology_meta.get('numberOfProperties', 0)}",
    ])

  if result.get("stats_data"):
    stats = result["stats_data"]
    lines.append(
        f"Repository Stats : {stats.get('numberOfOntologies', 0)} ontologies, "
        f"{stats.get('numberOfClasses', 0)} classes indexed"
    )

  lines.extend([
      f"Dashboard HTML   : {result.get('dashboard_html')}",
      "------------------------------------------------------------------------",
      f"Primary Citation : {ols_utils.PRIMARY_CITATION}",
      f"Foundational Ref : {ols_utils.ORIGINAL_CITATION}",
      f"Disclaimer       : {ols_utils.SCIENTIFIC_DISCLAIMER}",
      "========================================================================",
  ])
  return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
  """Builds the CLI argument parser for `run_pipeline.py`."""
  parser = argparse.ArgumentParser(
      description=(
          "Unified end-to-end pipeline for querying EMBL-EBI OLS4 and "
          "generating interactive standalone HTML5 dashboards."
      )
  )
  parser.add_argument(
      "--obo_id",
      help="OBO-style term identifier (e.g., GO:0005634, DOID:9351).",
  )
  parser.add_argument(
      "--iri",
      help="Full canonical IRI of the ontology term.",
  )
  parser.add_argument(
      "-q",
      "--query",
      help="Search keyword for automatic entity resolution (e.g., apoptosis, diabetes).",
  )
  parser.add_argument(
      "--ontology",
      help="Ontology slug (e.g., go, doid, efo, hp, cl, uberon).",
  )
  parser.add_argument(
      "--relations",
      default=DEFAULT_PIPELINE_RELATIONS,
      help=(
          "Comma-separated relations to fetch "
          f"(default: {DEFAULT_PIPELINE_RELATIONS})."
      ),
  )
  parser.add_argument(
      "--stats",
      action="store_true",
      help="Fetch and visualize ontology metadata and global repository statistics.",
  )
  parser.add_argument(
      "-o",
      "--output_dir",
      "--output",
      dest="output_dir",
      required=True,
      help="Output directory to store generated JSON files and dashboard.html.",
  )
  return parser


def main(argv: list[str] | None = None) -> int:
  """CLI entrypoint for `run_pipeline.py`."""
  parser = build_parser()
  args = parser.parse_args(argv)
  try:
    result = run_pipeline(
        output_dir=args.output_dir,
        obo_id=args.obo_id,
        iri=args.iri,
        query=args.query,
        ontology=args.ontology,
        relations=args.relations,
        include_stats=args.stats,
    )
    print(format_pipeline_summary(result))
    return 0
  except Exception as exc:  # pylint: disable=broad-except
    ols_utils.LOGGER.error("run_pipeline failed: %s", exc)
    return 1


if __name__ == "__main__":
  sys.exit(main())
