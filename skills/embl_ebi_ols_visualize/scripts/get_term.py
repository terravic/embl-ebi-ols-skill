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
"""CLI and programmatic wrapper for EMBL-EBI OLS4 term and relation lookups."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
  sys.path.insert(0, str(SCRIPT_DIR))

import ols_utils  # pylint: disable=wrong-import-position


def parse_relations_arg(relations: str | list[str] | None) -> list[str]:
  """Parses, validates, and deduplicates a comma-separated string or list of term relations."""
  return ols_utils.parse_relations(
      relations, ols_utils.VALID_TERM_RELATIONS, "relation"
  )


def get_term(
    obo_id: str | None = None,
    iri: str | None = None,
    ontology: str | None = None,
    relations: str | list[str] | None = None,
    roots: bool = False,
    preferred_roots: bool = False,
    lineage: bool = False,
) -> dict[str, Any]:
  """Retrieves term metadata, root terms, and hierarchical relation blocks.

  Args:
    obo_id: OBO identifier (e.g., `GO:0005634`, `DOID:9351`).
    iri: Full resource IRI.
    ontology: Ontology slug (e.g., `go`, `doid`). Resolved from `obo_id` if omitted.
    relations: Optional list or comma-separated string of relation endpoints.
    roots: If True, fetches ontology root terms instead of a single term.
    preferred_roots: If True, fetches ontology preferred root terms.
    lineage: If True, also fetches the parents of every ancestor so the full
      root-to-term lineage is connected by real OLS4 edges.

  Returns:
    Dictionary containing term details and a `relations` block.
  """
  if roots and preferred_roots:
    raise ValueError("Specify either --roots or --preferred_roots, not both.")
  if roots or preferred_roots:
    if ontology is None and not obo_id:
      raise ValueError("--ontology is required when --roots or --preferred_roots is set.")
    onto_slug = ols_utils.resolve_ontology(obo_id, ontology)
    sub_endpoint = "preferredRoots" if preferred_roots else "roots"
    return ols_utils.make_request(f"ontologies/{onto_slug}/terms/{sub_endpoint}")

  term_data, onto_slug, requested_rels = ols_utils.fetch_entity(
      endpoint="terms",
      entity_label="term",
      valid_relations=ols_utils.VALID_TERM_RELATIONS,
      embedded_key="terms",
      raw_relations=("graph",),
      relation_label="relation",
      obo_id=obo_id,
      iri=iri,
      ontology=ontology,
      relations=relations,
  )
  if not requested_rels:
    existing_relations = term_data.get("relations")
    term_data["relations"] = (
        existing_relations if isinstance(existing_relations, dict) else {}
    )

  if lineage:
    term_data["relations"]["lineage"] = fetch_ancestor_lineage(
        term_data["relations"], onto_slug
    )

  return term_data


def fetch_ancestor_lineage(
    relations: dict[str, Any], onto_slug: str
) -> list[dict[str, Any]]:
  """Fetches `/parents` and `/hierarchicalParents` for every ancestor.

  This yields the real edges between ancestors, so the full root-to-term
  lineage can be drawn without inferring any links.

  Args:
    relations: Relation block already fetched for the target term.
    onto_slug: Ontology slug used to address the ancestor terms.

  Returns:
    List of `{iri, obo_id, parents, hierarchicalParents}` records.
  """
  seen: set[str] = set()
  ancestors: list[tuple[str, Any]] = []
  for key in ("ancestors", "hierarchicalAncestors"):
    raw_ancs = relations.get(key)
    if not isinstance(raw_ancs, list):
      continue
    for anc in raw_ancs:
      if not isinstance(anc, dict):
        continue
      anc_iri = str(anc.get("iri") or "").strip()
      if not anc_iri or anc_iri in seen:
        continue
      seen.add(anc_iri)
      ancestors.append((anc_iri, anc.get("obo_id")))

  lineage: list[dict[str, Any]] = []
  for anc_iri, anc_obo_id in ancestors:
    anc_path = (
        f"ontologies/{onto_slug}/terms/"
        f"{ols_utils.double_encode_iri(anc_iri)}"
    )
    record: dict[str, Any] = {"iri": anc_iri, "obo_id": anc_obo_id}
    for rel in ("parents", "hierarchicalParents"):
      rel_response = ols_utils.make_request(f"{anc_path}/{rel}")
      record[rel] = ols_utils.extract_embedded_list(rel_response, "terms")
    lineage.append(record)
  return lineage


def format_term_summary(term_data: dict[str, Any]) -> str:
  """Formats a concise human-readable summary of a term payload."""
  label = term_data.get("label", "Unknown")
  obo_id = term_data.get("obo_id") or ols_utils.iri_to_obo_id(
      str(term_data.get("iri", ""))
  )
  ontology = term_data.get("ontology_name", "unknown")
  raw_desc = term_data.get("description")
  if isinstance(raw_desc, str) and raw_desc.strip():
    definition = raw_desc.strip()
  elif isinstance(raw_desc, list):
    definition = next(
        (str(d).strip() for d in raw_desc if d is not None and not isinstance(d, (dict, list, bool)) and str(d).strip()),
        "No definition available.",
    )
  else:
    definition = "No definition available."
  raw_rels = term_data.get("relations")
  rels = raw_rels if isinstance(raw_rels, dict) else {}

  def _rel_count(*keys: str) -> int:
    for k in keys:
      val = rels.get(k)
      if isinstance(val, list) and val:
        return len(val)
    return 0

  lines = [
      f"Term: {label} ({obo_id})",
      f"Ontology: {ontology} | IRI: {term_data.get('iri', 'N/A')}",
      f"Obsolete: {bool(term_data.get('is_obsolete', False))}",
      f"Definition: {definition}",
      (
          f"Relations: {_rel_count('parents', 'hierarchicalParents')} direct parent(s), "
          f"{_rel_count('children', 'hierarchicalChildren')} direct child(ren), "
          f"{_rel_count('ancestors', 'hierarchicalAncestors')} ancestor(s)"
      ),
      f"Citation: {ols_utils.PRIMARY_CITATION}",
      f"Disclaimer: {ols_utils.SCIENTIFIC_DISCLAIMER}",
  ]
  return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
  """Builds the CLI argument parser for `get_term.py`."""
  parser = argparse.ArgumentParser(
      description="Retrieve ontology term details and hierarchical relations from EMBL-EBI OLS4."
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
      "--ontology",
      help="Ontology slug (e.g., go, doid, hp). Inferred from --obo_id if omitted.",
  )
  parser.add_argument(
      "--relations",
      help=(
          "Comma-separated hierarchical relations to fetch: "
          + ",".join(ols_utils.VALID_TERM_RELATIONS)
      ),
  )
  parser.add_argument(
      "--roots",
      action="store_true",
      help="Fetch root terms for the specified ontology.",
  )
  parser.add_argument(
      "--preferred_roots",
      action="store_true",
      help="Fetch preferred root terms for the specified ontology.",
  )
  parser.add_argument(
      "--lineage",
      action="store_true",
      help="Also fetch each ancestor's parents to connect the full lineage.",
  )
  parser.add_argument(
      "--summary",
      action="store_true",
      help="Print a detailed human-readable summary to stdout.",
  )
  parser.add_argument(
      "-o",
      "--output",
      required=True,
      help="Output JSON file path.",
  )
  return parser


def main(argv: list[str] | None = None) -> int:
  """CLI entrypoint for `get_term.py`."""
  parser = build_parser()
  args = parser.parse_args(argv)
  try:
    term_payload = get_term(
        obo_id=args.obo_id,
        iri=args.iri,
        ontology=args.ontology,
        relations=args.relations,
        roots=args.roots,
        preferred_roots=args.preferred_roots,
        lineage=args.lineage,
    )
    out_path = ols_utils.write_json_output(term_payload, args.output)
    if args.summary and not (args.roots or args.preferred_roots):
      print(format_term_summary(term_payload))
    print(f"Term payload saved to {out_path}.")
    return 0
  except Exception as exc:  # pylint: disable=broad-except
    ols_utils.LOGGER.error("get_term failed: %s", exc)
    return 1


if __name__ == "__main__":
  sys.exit(main())
