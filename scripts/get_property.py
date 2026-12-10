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
"""CLI and programmatic wrapper for EMBL-EBI OLS4 property endpoints."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
  sys.path.insert(0, str(SCRIPT_DIR))

import ols_utils  # pylint: disable=wrong-import-position

VALID_PROPERTY_RELATIONS = ("parents", "children", "ancestors", "descendants")


def get_property(
    obo_id: str | None = None,
    iri: str | None = None,
    ontology: str | None = None,
    relations: str | list[str] | None = None,
) -> dict[str, Any]:
  """Fetches ontology object/annotation property details and hierarchies.

  Args:
    obo_id: Property OBO identifier (e.g., `BFO:0000050`).
    iri: Full property IRI.
    ontology: Ontology slug (e.g., `ro`, `go`).
    relations: Optional comma-separated property relations (`parents`, `children`, `ancestors`, `descendants`).

  Returns:
    Property metadata dictionary with optional `relations` block.
  """
  rel_list = ols_utils.parse_relations(
      relations, VALID_PROPERTY_RELATIONS, "property relation"
  )
  target_iri, onto_slug = ols_utils.resolve_entity_target(
      obo_id, iri, ontology, "property"
  )
  encoded_iri = ols_utils.double_encode_iri(target_iri)
  base_url = f"{ols_utils.BASE_URL}/ontologies/{onto_slug}/properties/{encoded_iri}"

  prop_data = ols_utils.make_request(base_url)

  if rel_list:
    rel_block: dict[str, Any] = {}
    for rel in rel_list:
      rel_resp = ols_utils.make_request(f"{base_url}/{rel}")
      rel_block[rel] = ols_utils.extract_embedded_list(rel_resp, "properties")
    prop_data["relations"] = rel_block

  return prop_data


def build_parser() -> argparse.ArgumentParser:
  """Builds the CLI argument parser for `get_property.py`."""
  parser = argparse.ArgumentParser(
      description="Retrieve ontology property metadata and hierarchies from EMBL-EBI OLS4."
  )
  parser.add_argument(
      "--obo_id",
      help="OBO identifier for the property (e.g., BFO:0000050).",
  )
  parser.add_argument(
      "--iri",
      help="Full canonical IRI of the property.",
  )
  parser.add_argument(
      "--ontology",
      help="Ontology slug (e.g., ro, go, bfo).",
  )
  parser.add_argument(
      "--relations",
      help="Comma-separated property relations: parents,children,ancestors,descendants.",
  )
  parser.add_argument(
      "-o",
      "--output",
      required=True,
      help="Output JSON file path.",
  )
  return parser


def main(argv: list[str] | None = None) -> int:
  """CLI entrypoint for `get_property.py`."""
  parser = build_parser()
  args = parser.parse_args(argv)
  try:
    result = get_property(
        obo_id=args.obo_id,
        iri=args.iri,
        ontology=args.ontology,
        relations=args.relations,
    )
    out_path = ols_utils.write_json_output(result, args.output)
    print(f"Property payload saved to {out_path}.")
    return 0
  except Exception as exc:  # pylint: disable=broad-except
    ols_utils.LOGGER.error("get_property failed: %s", exc)
    return 1


if __name__ == "__main__":
  sys.exit(main())
