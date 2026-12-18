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
"""Transforms raw OLS4 term and relation payloads into normalized DAG and Tree structures."""

from __future__ import annotations

import argparse
from collections import Counter, deque
from pathlib import Path
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
  sys.path.insert(0, str(SCRIPT_DIR))

import ols_utils  # pylint: disable=wrong-import-position

EDGE_STYLE_MAP: dict[str, dict[str, Any]] = {
    "subClassOf": {
        "is_hierarchical": False,
        "stroke": "#0D9488",
        "color": "#0D9488",
        "pattern": "solid",
        "dasharray": "none",
        "category": "taxonomic",
        "display_label": "is_a (subClassOf)",
    },
    "part_of": {
        "is_hierarchical": True,
        "stroke": "#D97706",
        "color": "#D97706",
        "pattern": "dashed",
        "dasharray": "6,4",
        "category": "partonomic",
        "display_label": "part_of",
    },
    "develops_from": {
        "is_hierarchical": True,
        "stroke": "#059669",
        "color": "#059669",
        "pattern": "dashed",
        "dasharray": "8,4",
        "category": "developmental",
        "display_label": "develops_from",
    },
    "derives_from": {
        "is_hierarchical": True,
        "stroke": "#059669",
        "color": "#059669",
        "pattern": "dashed",
        "dasharray": "8,4",
        "category": "developmental",
        "display_label": "derives_from",
    },
    "occurs_in": {
        "is_hierarchical": True,
        "stroke": "#4F46E5",
        "color": "#4F46E5",
        "pattern": "dotted",
        "dasharray": "3,3",
        "category": "spatial",
        "display_label": "occurs_in",
    },
    "located_in": {
        "is_hierarchical": True,
        "stroke": "#4F46E5",
        "color": "#4F46E5",
        "pattern": "dotted",
        "dasharray": "3,3",
        "category": "spatial",
        "display_label": "located_in",
    },
    "regulates": {
        "is_hierarchical": True,
        "stroke": "#E11D48",
        "color": "#E11D48",
        "pattern": "dotted",
        "dasharray": "4,3",
        "category": "regulatory",
        "display_label": "regulates",
    },
    # OLS4 `hierarchicalParents`/`hierarchicalChildren` items that do not state
    # which hierarchical property links them (and no `/graph` edge resolves it).
    "hierarchical": {
        "is_hierarchical": True,
        "stroke": "#D97706",
        "color": "#D97706",
        "pattern": "dashed",
        "dasharray": "2,3",
        "category": "hierarchical",
        "display_label": "hierarchical",
    },
}

# OLS4 `/graph` edges are serialized subject -> object (e.g. child subClassOf
# parent). These relations point from the whole/parent to the part/child, so
# they are kept as-is instead of being reversed for top-down display.
INVERSE_GRAPH_RELATIONS: frozenset[str] = frozenset({
    "has_part",
    "bfo_0000051",
})

EXTERNAL_DB_URL_TEMPLATES: dict[str, str] = {
    "MESH": "https://meshb.nlm.nih.gov/record/ui?ui={id}",
    "MSH": "https://meshb.nlm.nih.gov/record/ui?ui={id}",
    "OMIM": "https://www.omim.org/entry/{id}",
    "MIM": "https://www.omim.org/entry/{id}",
    "PMID": "https://pubmed.ncbi.nlm.nih.gov/{id}/",
    "WIKIPEDIA": "https://en.wikipedia.org/wiki/{id}",
    "REACTOME": "https://reactome.org/content/detail/{id}",
    "ICD10CM": "https://icd.who.int/browse10/2019/en#/{id}",
    "ICD10": "https://icd.who.int/browse10/2019/en#/{id}",
    "UMLS": "https://uts.nlm.nih.gov/uts/umls/concept/{id}",
    "UMLS_CUI": "https://uts.nlm.nih.gov/uts/umls/concept/{id}",
    "SNOMEDCT_US": "https://browser.ihtsdotools.org/?perspective=full&conceptId1={id}",
    "MEDDRA": "https://www.meddra.org/",
}

MAX_TREE_DEPTH = 40
MAX_TREE_NODES = 2000

_RELATION_SUBSTRING_MATCHERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("develops_from", ("ro_0002202", "develops_from")),
    ("derives_from", ("ro_0001000", "derives_from")),
    ("occurs_in", ("bfo_0000066", "occurs_in")),
    ("located_in", ("ro_0001025", "located_in")),
    ("regulates", ("ro_0002211", "ro_0002212", "ro_0002213", "regulates")),
)


def _safe_obo_iri(nid: str) -> str:
  """Converts `nid` to a PURL OBO IRI when valid, else returns `nid` unchanged."""
  if ":" in nid:
    try:
      return ols_utils.obo_id_to_iri(nid)
    except ValueError:
      return nid
  return nid


def _clean_scalar_text(val: Any) -> str:
  """Returns stripped string for non-null scalar values, or empty string."""
  if val is None or isinstance(val, (dict, list, bool)):
    return ""
  return str(val).strip()


def canonical_node_id(item: dict[str, Any] | str) -> str | None:
  """Extracts a canonical OBO ID (or IRI) from a term object or string.

  Returns None when the item carries no usable identifier, so callers can skip
  it instead of inventing a placeholder ID.
  """
  if isinstance(item, str):
    return (ols_utils.iri_to_obo_id(item) or item.strip()) or None
  if not isinstance(item, dict):
    return None
  obo_id = item.get("obo_id")
  if obo_id and isinstance(obo_id, str) and obo_id.strip():
    return obo_id.strip()
  short_form = item.get("short_form")
  if short_form and isinstance(short_form, str) and "_" in short_form:
    prefix, local = short_form.split("_", 1)
    if ols_utils._OBO_PREFIX_RE.fullmatch(prefix) and local.strip():  # pylint: disable=protected-access
      return f"{prefix.upper()}:{local.strip()}"
  raw_iri = item.get("iri")
  iri = (
      raw_iri
      if isinstance(raw_iri, str) and raw_iri.strip()
      else item.get("id")
  )
  if iri and isinstance(iri, str) and iri.strip():
    return ols_utils.iri_to_obo_id(iri) or iri.strip()
  return None


def normalize_relation_type(raw_rel: str | None) -> str:
  """Normalizes an OLS4 edge label or property URI to a semantic relation type."""
  if raw_rel is None or isinstance(raw_rel, (dict, list, bool)):
    return "hierarchical"
  cleaned = str(raw_rel).strip()
  if not cleaned:
    return "hierarchical"
  lower = cleaned.lower().replace(" ", "_")
  if lower in ("subclassof", "is_a", "is-a", "rdfs:subclassof") or cleaned.endswith(
      "#subClassOf"
  ):
    return "subClassOf"
  if "bfo_0000050" in lower or lower == "part_of":
    return "part_of"
  for canonical, tokens in _RELATION_SUBSTRING_MATCHERS:
    if any(tok in lower for tok in tokens):
      return canonical
  return cleaned


def classify_edge_style(relation_type: str) -> dict[str, Any]:
  """Returns semantic classification and visual style metadata for a relation."""
  norm = normalize_relation_type(relation_type)
  if norm in EDGE_STYLE_MAP:
    return dict(EDGE_STYLE_MAP[norm])
  return {
      "is_hierarchical": True,
      "stroke": "#78716C",
      "color": "#78716C",
      "pattern": "dotted",
      "dasharray": "4,3",
      "category": "other",
      "display_label": norm,
  }


def _normalize_synonym_scope(raw_scope: Any) -> str:
  """Maps an OLS4 synonym scope string to `EXACT`, `BROAD`, `NARROW`, `RELATED`, or `""`."""
  scope = _clean_scalar_text(raw_scope).upper()
  if not scope:
    return ""
  for canonical in ("EXACT", "BROAD", "NARROW"):
    if canonical in scope:
      return canonical
  return "RELATED"


def _extract_synonym_xrefs(raw_xrefs: Any) -> list[str]:
  """Extracts formatted `DB:ID` or string cross-references from a synonym entry."""
  if not isinstance(raw_xrefs, list):
    return []
  xref_list: list[str] = []
  for xr in raw_xrefs:
    if isinstance(xr, dict):
      db = _clean_scalar_text(xr.get("database"))
      xid = _clean_scalar_text(xr.get("id"))
      combined = f"{db}:{xid}".strip(":")
      if combined:
        xref_list.append(combined)
    elif isinstance(xr, str) and xr.strip():
      xref_list.append(xr.strip())
  return xref_list


def extract_synonyms(term_obj: dict[str, Any]) -> list[dict[str, Any]]:
  """Extracts structured synonyms with scope (`EXACT`, `BROAD`, `NARROW`, `RELATED`)."""
  structured: list[dict[str, Any]] = []
  seen: set[tuple[str, str]] = set()
  seen_names: set[str] = set()

  obo_synonyms = term_obj.get("obo_synonym")
  if isinstance(obo_synonyms, list):
    for syn in obo_synonyms:
      if not isinstance(syn, dict):
        continue
      name = _clean_scalar_text(syn.get("name"))
      if not name:
        continue
      scope = _normalize_synonym_scope(syn.get("scope"))
      lower_name = name.lower()
      key = (lower_name, scope)
      if key in seen:
        continue
      seen.add(key)
      seen_names.add(lower_name)
      structured.append({
          "name": name,
          "scope": scope,
          "type": syn.get("type"),
          "xrefs": _extract_synonym_xrefs(syn.get("xrefs")),
      })

  plain_synonyms = term_obj.get("synonyms")
  if isinstance(plain_synonyms, list):
    for syn_str in plain_synonyms:
      name = _clean_scalar_text(syn_str)
      if not name:
        continue
      lower_name = name.lower()
      if lower_name in seen_names:
        continue
      seen_names.add(lower_name)
      # Plain `synonyms` strings carry no scope in the OLS4 response.
      structured.append({
          "name": name,
          "scope": "",
          "type": None,
          "xrefs": [],
      })

  return structured


def extract_xrefs(term_obj: dict[str, Any]) -> list[dict[str, Any]]:
  """Extracts cross-references (`obo_xref`) with resolved external URLs."""
  xrefs: list[dict[str, Any]] = []
  raw_xrefs = term_obj.get("obo_xref")
  if not isinstance(raw_xrefs, list):
    return xrefs

  for item in raw_xrefs:
    if not isinstance(item, dict):
      continue
    database = _clean_scalar_text(item.get("database"))
    xid = _clean_scalar_text(item.get("id"))
    if not database and not xid:
      continue
    url = _clean_scalar_text(item.get("url"))
    if not url and database.upper() in EXTERNAL_DB_URL_TEMPLATES and xid:
      url = EXTERNAL_DB_URL_TEMPLATES[database.upper()].format(id=xid)
    xrefs.append({
        "database": database,
        "id": xid,
        "description": _clean_scalar_text(item.get("description")),
        "url": url,
    })
  return xrefs


def _clean_text_list(val: Any) -> list[str]:
  """Normalizes a scalar or list of scalars into a list of non-empty stripped strings."""
  if isinstance(val, list):
    return [t for item in val if (t := _clean_scalar_text(item))]
  text = _clean_scalar_text(val)
  return [text] if text else []


def _extract_definition(term_obj: dict[str, Any]) -> str:
  """Extracts the primary text definition from an OLS4 term object."""
  desc_texts = _clean_text_list(term_obj.get("description"))
  if desc_texts:
    return desc_texts[0]
  obo_def = term_obj.get("obo_definition_citation")
  if not isinstance(obo_def, list):
    return ""
  for item in obo_def:
    if not isinstance(item, dict):
      continue
    text = _clean_scalar_text(item.get("definition"))
    if text:
      return text
  return ""


def _extract_annotation_list(term_obj: dict[str, Any], field: str) -> list[str]:
  """Extracts a normalized text list from `annotation[field]`."""
  ann = term_obj.get("annotation")
  if not isinstance(ann, dict):
    return []
  return _clean_text_list(ann.get(field))


def _merge_node_record(
    nid: str,
    raw: dict[str, Any],
    existing: dict[str, Any] | None,
    is_target: bool,
) -> dict[str, Any]:
  """Merges raw OLS4 term metadata into an existing normalized node record."""
  prev = existing or {}
  raw_iri = raw.get("iri")
  if isinstance(raw_iri, str) and raw_iri.strip():
    node_iri = raw_iri.strip()
  else:
    node_iri = prev.get("iri") or _safe_obo_iri(nid)

  raw_subset = raw.get("in_subset")
  if isinstance(raw_subset, list):
    subsets = _clean_text_list(raw_subset)
  elif isinstance(raw_subset, str) and raw_subset.strip():
    subsets = [raw_subset.strip()]
  else:
    subsets = list(prev.get("subsets", ()))

  return {
      "id": nid,
      "iri": node_iri,
      "label": _clean_scalar_text(raw.get("label")) or prev.get("label") or nid,
      "ontology": (
          _clean_scalar_text(raw.get("ontology_prefix"))
          or prev.get("ontology")
          or (nid.split(":", 1)[0].upper() if ":" in nid else "")
      ),
      "definition": _extract_definition(raw) or prev.get("definition", ""),
      "is_target": bool(is_target or prev.get("is_target", False)),
      "is_root": bool(raw.get("is_root", False)) or bool(prev.get("is_root", False)),
      "is_obsolete": (
          bool(raw.get("is_obsolete", False)) or bool(prev.get("is_obsolete", False))
      ),
      "term_replaced_by": (
          _clean_scalar_text(raw.get("term_replaced_by"))
          or prev.get("term_replaced_by")
      ),
      "consider": (
          _extract_annotation_list(raw, "consider") or prev.get("consider", [])
      ),
      "depth": 0,
      "on_root_path": False,
      "synonyms": extract_synonyms(raw) or prev.get("synonyms", []),
      "xrefs": extract_xrefs(raw) or prev.get("xrefs", []),
      "comments": (
          _extract_annotation_list(raw, "comment") or prev.get("comments", [])
      ),
      "subsets": subsets,
  }


def _add_parent_edges(
    child_id: str | None,
    isa_items: list[dict[str, Any]],
    hier_items: list[dict[str, Any]],
    add_edge: Any,
) -> None:
  """Wires `parents` (`subClassOf`) and `hierarchicalParents` edges into `child_id`."""
  direct_parent_ids: set[str] = set()
  for item in isa_items:
    pid = canonical_node_id(item)
    if pid:
      direct_parent_ids.add(pid)
      add_edge(pid, child_id, item.get("relation_type") or "subClassOf")

  # OLS4 `/hierarchicalParents` mixes is-a and other hierarchical properties
  # without naming which one; type from item, else is-a list, else "hierarchical".
  for item in hier_items:
    hpid = canonical_node_id(item)
    rel_type = item.get("relation_type") or (
        "subClassOf" if hpid in direct_parent_ids else None
    )
    add_edge(hpid, child_id, rel_type)


def _prune_to_connected_component(
    nodes_by_id: dict[str, dict[str, Any]],
    edges_by_key: dict[tuple[str, str, str], dict[str, Any]],
    target_id: str,
) -> tuple[dict[tuple[str, str, str], dict[str, Any]], list[str]]:
  """Keeps only the undirected connected component of `target_id`."""
  undirected_adj: dict[str, set[str]] = {nid: set() for nid in nodes_by_id}
  for src, tgt, _ in edges_by_key:
    undirected_adj[src].add(tgt)
    undirected_adj[tgt].add(src)

  connected_ids: set[str] = {target_id}
  queue: deque[str] = deque([target_id])
  while queue:
    curr = queue.popleft()
    for nxt in undirected_adj[curr]:
      if nxt not in connected_ids:
        connected_ids.add(nxt)
        queue.append(nxt)

  unconnected_ids = sorted(nid for nid in nodes_by_id if nid not in connected_ids)
  for nid in unconnected_ids:
    del nodes_by_id[nid]
  pruned_edges = {
      k: v for k, v in edges_by_key.items()
      if k[0] in connected_ids and k[1] in connected_ids
  }
  return pruned_edges, unconnected_ids


def _compute_relative_depths(
    nodes_by_id: dict[str, dict[str, Any]],
    incoming_map: dict[str, list[str]],
    outgoing_map: dict[str, list[str]],
    target_id: str,
) -> set[str]:
  """Computes relative depths from `target_id` and returns nodes reaching `target_id`."""
  nodes_by_id[target_id]["depth"] = 0
  visited_up: set[str] = {target_id}
  queue_up: deque[tuple[str, int]] = deque([(target_id, 0)])
  while queue_up:
    curr, depth = queue_up.popleft()
    for parent_id in incoming_map[curr]:
      if parent_id not in visited_up:
        visited_up.add(parent_id)
        nodes_by_id[parent_id]["depth"] = depth - 1
        queue_up.append((parent_id, depth - 1))

  visited_down: set[str] = {target_id}
  queue_down: deque[tuple[str, int]] = deque([(target_id, 0)])
  while queue_down:
    curr, depth = queue_down.popleft()
    for child_id in outgoing_map[curr]:
      if child_id not in visited_down and child_id not in visited_up:
        visited_down.add(child_id)
        nodes_by_id[child_id]["depth"] = depth + 1
        queue_down.append((child_id, depth + 1))

  assigned_depths: set[str] = visited_up | visited_down
  side_q: deque[str] = deque(
      sorted(assigned_depths, key=lambda x: (abs(nodes_by_id[x]["depth"]), x))
  )
  while side_q:
    curr = side_q.popleft()
    curr_depth = nodes_by_id[curr]["depth"]
    for child_id in outgoing_map[curr]:
      if child_id not in assigned_depths:
        assigned_depths.add(child_id)
        nodes_by_id[child_id]["depth"] = curr_depth + 1
        side_q.append(child_id)
    for parent_id in incoming_map[curr]:
      if parent_id not in assigned_depths:
        assigned_depths.add(parent_id)
        nodes_by_id[parent_id]["depth"] = curr_depth - 1
        side_q.append(parent_id)

  return visited_up


def _find_shortest_path(
    start_id: str,
    target_id: str,
    outgoing_map: dict[str, list[str]],
    reachable_to_target: set[str],
) -> list[str] | None:
  """Returns the lexicographically first shortest path from `start_id` to `target_id`."""
  if start_id == target_id:
    return [target_id]
  if start_id not in reachable_to_target:
    return None
  queue: deque[str] = deque([start_id])
  prev: dict[str, str | None] = {start_id: None}
  while queue:
    curr = queue.popleft()
    for nxt in outgoing_map[curr]:
      if nxt not in reachable_to_target or nxt in prev:
        continue
      prev[nxt] = curr
      if nxt == target_id:
        path: list[str] = []
        node: str | None = target_id
        while node is not None:
          path.append(node)
          node = prev[node]
        path.reverse()
        return path
      queue.append(nxt)
  return None


def _build_hierarchy_forest(
    top_ids: list[str],
    nodes_by_id: dict[str, dict[str, Any]],
    outgoing_map: dict[str, list[str]],
    edge_type_lookup: dict[tuple[str, str], str],
) -> list[dict[str, Any]]:
  """Builds the collapsible D3 tree forest respecting depth and node-budget caps."""
  sorted_children = {
      nid: sorted(cids, key=lambda x: (nodes_by_id[x]["label"].lower(), x))
      for nid, cids in outgoing_map.items()
  }
  tree_node_count = 0
  hard_node_cap = MAX_TREE_NODES * 2
  path_visited: set[str] = set()

  def build_tree_node(
      nid: str, rel_to_parent: str, current_depth: int
  ) -> dict[str, Any]:
    nonlocal tree_node_count
    tree_node_count += 1
    meta = nodes_by_id[nid]
    children_nodes: list[dict[str, Any]] = []
    if current_depth < MAX_TREE_DEPTH and tree_node_count < hard_node_cap:
      for cid in sorted_children[nid]:
        if tree_node_count >= hard_node_cap:
          break
        if cid in path_visited:
          continue
        if tree_node_count >= MAX_TREE_NODES and not nodes_by_id[cid]["on_root_path"]:
          continue
        path_visited.add(cid)
        children_nodes.append(
            build_tree_node(cid, edge_type_lookup[(nid, cid)], current_depth + 1)
        )
        path_visited.remove(cid)
    return {
        "id": nid,
        "name": f"{meta['label']} ({nid})",
        "label": meta["label"],
        "ontology": meta["ontology"],
        "definition": meta["definition"],
        "relation_to_parent": rel_to_parent,
        "is_target": meta["is_target"],
        "is_root": meta["is_root"],
        "is_obsolete": meta["is_obsolete"],
        "on_root_path": meta["on_root_path"],
        "depth": meta["depth"],
        "children": children_nodes,
    }

  sorted_tops = sorted(
      top_ids, key=lambda x: (nodes_by_id[x]["label"].lower(), x)
  )
  trees: list[dict[str, Any]] = []
  for rid in sorted_tops:
    path_visited.add(rid)
    trees.append(build_tree_node(rid, "root", 0))
    path_visited.remove(rid)
  return trees


def build_hierarchy_payload(
    term_data: dict[str, Any],
    title: str | None = None,
) -> dict[str, Any]:
  """Transforms a raw term and relation dictionary into normalized DAG & Tree JSON.

  Args:
    term_data: Term payload produced by `get_term.py` (or raw graph JSON).
    title: Optional custom dashboard title.

  Returns:
    Normalized hierarchy payload matching `references/dashboard_schema.md`.
  """
  if not isinstance(term_data, dict):
    raise ValueError("term_data must be a JSON object dictionary.")

  target_id = canonical_node_id(term_data)
  if not target_id:
    raise ValueError(
        "Term payload has no identifier (obo_id, short_form, or iri)."
    )
  target_label = _clean_scalar_text(term_data.get("label")) or target_id
  target_iri = str(term_data.get("iri") or _safe_obo_iri(target_id))
  ontology_slug = str(
      term_data.get("ontology_name")
      or (target_id.split(":", 1)[0].lower() if ":" in target_id else "")
  )
  ontology_prefix = str(
      term_data.get("ontology_prefix")
      or (target_id.split(":", 1)[0].upper() if ":" in target_id else ontology_slug.upper())
  )

  nodes_by_id: dict[str, dict[str, Any]] = {}
  iri_to_id: dict[str, str] = {}

  def register_node(raw: dict[str, Any], is_target: bool = False) -> str | None:
    nid = canonical_node_id(raw)
    if not nid:
      return None
    record = _merge_node_record(nid, raw, nodes_by_id.get(nid), is_target)
    iri_to_id[record["iri"]] = nid
    iri_to_id[nid] = nid
    nodes_by_id[nid] = record
    return nid

  register_node(term_data, is_target=True)

  relations = term_data.get("relations")
  if not isinstance(relations, dict):
    relations = {}

  def rel_list(key: str) -> list[dict[str, Any]]:
    items = relations.get(key) or term_data.get(key) or []
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []

  for rel_key in ols_utils.TERM_LIST_RELATIONS:
    for item in rel_list(rel_key):
      register_node(item)

  graph_block = relations.get("graph") or term_data.get("graph")
  if isinstance(graph_block, dict):
    raw_graph_nodes = graph_block.get("nodes")
    if isinstance(raw_graph_nodes, list):
      for gnode in raw_graph_nodes:
        if isinstance(gnode, dict):
          register_node(gnode)

  raw_lineage = relations.get("lineage")
  lineage_records = (
      [rec for rec in raw_lineage if isinstance(rec, dict)]
      if isinstance(raw_lineage, list)
      else []
  )
  for rec in lineage_records:
    register_node(rec)
    for key in ("parents", "hierarchicalParents"):
      items = rec.get(key)
      if not isinstance(items, list):
        continue
      for item in items:
        if isinstance(item, dict):
          register_node(item)

  edges_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
  edge_pairs: set[tuple[str, str]] = set()

  def resolve_id(raw: str) -> str | None:
    if not raw:
      return None
    return iri_to_id.get(raw) or canonical_node_id(raw)

  def add_edge(src_id: str | None, tgt_id: str | None, raw_type: str | None) -> None:
    if not src_id or not tgt_id or src_id == tgt_id:
      return
    if src_id not in nodes_by_id or tgt_id not in nodes_by_id:
      return
    rel_type = normalize_relation_type(raw_type)
    # An untyped hierarchical link adds nothing if a typed edge already exists;
    # conversely, drop an earlier untyped placeholder once a typed edge arrives.
    if rel_type == "hierarchical" and (src_id, tgt_id) in edge_pairs:
      return
    if rel_type != "hierarchical":
      edges_by_key.pop((src_id, tgt_id, "hierarchical"), None)
    style_meta = classify_edge_style(rel_type)
    key = (src_id, tgt_id, rel_type)
    if key not in edges_by_key:
      edge_pairs.add((src_id, tgt_id))
      edges_by_key[key] = {
          "id": f"{src_id}->{tgt_id}:{rel_type}",
          "source": src_id,
          "target": tgt_id,
          "type": rel_type,
          "label": style_meta["display_label"],
          "is_hierarchical": style_meta["is_hierarchical"],
          "on_root_path": False,
          "style": {
              "stroke": style_meta["stroke"],
              "color": style_meta["color"],
              "pattern": style_meta["pattern"],
              "dasharray": style_meta["dasharray"],
              "category": style_meta["category"],
          },
      }

  # 1. `/graph` edges. OLS4 serializes them subject -> object (child -> parent
  # for subClassOf / part_of). Reverse them for top-down display, except for
  # relations that already point whole -> part (e.g. has_part).
  if isinstance(graph_block, dict):
    raw_graph_edges = graph_block.get("edges")
    if isinstance(raw_graph_edges, list):
      for gedge in raw_graph_edges:
        if not isinstance(gedge, dict):
          continue
        raw_label = gedge.get("label") or gedge.get("uri")
        if not raw_label:
          continue
        sid = resolve_id(str(gedge.get("source") or ""))
        tid = resolve_id(str(gedge.get("target") or ""))
        label_key = str(raw_label).strip().lower().replace(" ", "_")
        uri_key = str(gedge.get("uri") or "").rsplit("/", 1)[-1].lower()
        if label_key in INVERSE_GRAPH_RELATIONS or uri_key in INVERSE_GRAPH_RELATIONS:
          add_edge(sid, tid, str(raw_label))
        else:
          add_edge(tid, sid, str(raw_label))

  # 2. `/parents`, `/children`, `/hierarchicalParents`, `/hierarchicalChildren`.
  _add_parent_edges(
      target_id, rel_list("parents"), rel_list("hierarchicalParents"), add_edge
  )

  direct_child_ids: set[str] = set()
  for c_item in rel_list("children"):
    cid = canonical_node_id(c_item)
    if cid:
      direct_child_ids.add(cid)
      add_edge(target_id, cid, c_item.get("relation_type") or "subClassOf")

  for hc_item in rel_list("hierarchicalChildren"):
    hcid = canonical_node_id(hc_item)
    rel_t = hc_item.get("relation_type") or (
        "subClassOf" if hcid in direct_child_ids else None
    )
    add_edge(target_id, hcid, rel_t)

  # 3. Lineage records (`get_term.py --lineage`): each ancestor's own parents.
  for rec in lineage_records:
    child_id = resolve_id(str(rec.get("iri") or "")) or canonical_node_id(rec)
    rec_parents = rec.get("parents")
    rec_hparents = rec.get("hierarchicalParents")
    _add_parent_edges(
        child_id,
        [p for p in rec_parents if isinstance(p, dict)] if isinstance(rec_parents, list) else [],
        [hp for hp in rec_hparents if isinstance(hp, dict)] if isinstance(rec_hparents, list) else [],
        add_edge,
    )

  # Keep only the undirected connected component of `target_id`. Terms or
  # islands unreachable from `target_id` are dropped and reported as unconnected.
  edges_by_key, unconnected_ids = _prune_to_connected_component(
      nodes_by_id, edges_by_key, target_id
  )

  incoming_map: dict[str, list[str]] = {nid: [] for nid in nodes_by_id}
  outgoing_map: dict[str, list[str]] = {nid: [] for nid in nodes_by_id}
  for src, tgt, _ in edges_by_key:
    outgoing_map[src].append(tgt)
    incoming_map[tgt].append(src)
  for nid in nodes_by_id:
    outgoing_map[nid] = sorted(set(outgoing_map[nid]))
    incoming_map[nid] = sorted(set(incoming_map[nid]))

  visited_up = _compute_relative_depths(
      nodes_by_id, incoming_map, outgoing_map, target_id
  )

  # Top-level nodes of this subgraph: no incoming edge. The `is_root` flag is
  # left exactly as reported by OLS4 (ontology roots only).
  top_ids = sorted(nid for nid in nodes_by_id if not incoming_map[nid])
  if not top_ids:
    # Fully cyclic subgraph: start traversal from the target term.
    top_ids = [target_id]

  root_paths: list[list[str]] = []
  root_path_nodes: set[str] = {target_id}
  root_path_pairs: set[tuple[str, str]] = set()
  for rid in top_ids:
    found_path = _find_shortest_path(rid, target_id, outgoing_map, visited_up)
    if not found_path:
      continue
    root_paths.append(found_path)
    root_path_nodes.update(found_path)
    for idx in range(len(found_path) - 1):
      root_path_pairs.add((found_path[idx], found_path[idx + 1]))

  for nid in root_path_nodes:
    nodes_by_id[nid]["on_root_path"] = True

  for edge in edges_by_key.values():
    if (edge["source"], edge["target"]) in root_path_pairs:
      edge["on_root_path"] = True

  edge_type_lookup: dict[tuple[str, str], str] = {}
  for src, tgt, rtype in edges_by_key:
    if (src, tgt) not in edge_type_lookup or rtype == "subClassOf":
      edge_type_lookup[(src, tgt)] = rtype

  trees = _build_hierarchy_forest(
      top_ids, nodes_by_id, outgoing_map, edge_type_lookup
  )

  for nid, meta in nodes_by_id.items():
    meta["parents"] = [
        {
            "id": pid,
            "label": nodes_by_id[pid]["label"],
            "relation": edge_type_lookup[(pid, nid)],
        }
        for pid in incoming_map[nid]
    ]
    meta["children"] = [
        {
            "id": cid,
            "label": nodes_by_id[cid]["label"],
            "relation": edge_type_lookup[(nid, cid)],
        }
        for cid in outgoing_map[nid]
    ]

  target_node = nodes_by_id[target_id]
  relation_counts = dict(Counter(edge["type"] for edge in edges_by_key.values()))

  nodes_list = sorted(
      nodes_by_id.values(), key=lambda x: (x["depth"], x["label"].lower(), x["id"])
  )
  edges_list = sorted(
      edges_by_key.values(), key=lambda e: (e["source"], e["target"], e["type"])
  )

  ancestor_count = sum(1 for n in nodes_list if n["depth"] < 0)
  descendant_count = sum(1 for n in nodes_list if n["depth"] > 0)

  dashboard_title = (
      title
      or f"EMBL-EBI OLS Hierarchy Explorer: {target_label} ({target_id})"
  )

  raw_relation_counts: dict[str, int] = {}
  for rel_k in ols_utils.TERM_LIST_RELATIONS:
    rel_arr = relations.get(rel_k) or term_data.get(rel_k)
    if isinstance(rel_arr, list):
      raw_relation_counts[rel_k] = len(rel_arr)
  if isinstance(graph_block, dict):
    g_nodes = graph_block.get("nodes")
    g_edges = graph_block.get("edges")
    raw_relation_counts["graph_nodes"] = len(g_nodes) if isinstance(g_nodes, list) else 0
    raw_relation_counts["graph_edges"] = len(g_edges) if isinstance(g_edges, list) else 0

  depths = [n["depth"] for n in nodes_list]
  try:
    double_encoded = ols_utils.double_encode_iri(target_iri)
  except ValueError:
    double_encoded = ""

  raw_syns = term_data.get("synonyms")
  raw_obo_syns = term_data.get("obo_synonym")
  raw_xrefs = term_data.get("obo_xref")
  raw_defining = term_data.get("is_defining_ontology")
  is_defining = raw_defining if isinstance(raw_defining, bool) else None
  provenance = ols_utils.provenance_metadata()

  base_api_url = str(ols_utils.BASE_URL).strip().rstrip("/")

  return {
      "title": dashboard_title,
      "source": "live",
      "generated_at": provenance["generated_at"],
      "input_summary": {
          "obo_id": target_id,
          "iri": target_iri,
          "double_encoded_iri": double_encoded,
          "ontology": ontology_slug,
          "ontology_prefix": ontology_prefix,
          "api_endpoint": f"{base_api_url}/ontologies/{ontology_slug}/terms/{double_encoded}",
          "raw_synonym_count": (
              (len(raw_syns) if isinstance(raw_syns, list) else 0)
              + (len(raw_obo_syns) if isinstance(raw_obo_syns, list) else 0)
          ),
          "raw_xref_count": len(raw_xrefs) if isinstance(raw_xrefs, list) else 0,
          "raw_relation_counts": raw_relation_counts,
      },
      "processing_summary": {
          "normalized_nodes": len(nodes_list),
          "deduplicated_edges": len(edges_list),
          "min_depth": min(depths),
          "max_depth": max(depths),
          "depth_span": (max(depths) - min(depths)) + 1,
          "shortest_root_paths": len(root_paths),
          "unconnected_nodes": len(unconnected_ids),
          "scoped_synonyms": len(target_node["synonyms"]),
          "resolved_xrefs": len(target_node["xrefs"]),
          "relation_breakdown": relation_counts,
      },
      "target_term": {
          "id": target_id,
          "iri": target_iri,
          "short_form": term_data.get("short_form") or target_id.replace(":", "_"),
          "label": target_label,
          "ontology": ontology_slug,
          "ontology_prefix": ontology_prefix,
          "definition": target_node["definition"],
          "comments": target_node["comments"],
          "is_obsolete": target_node["is_obsolete"],
          "term_replaced_by": target_node["term_replaced_by"],
          "consider": target_node["consider"],
          "is_defining_ontology": is_defining,
          "is_root": target_node["is_root"],
          "subsets": target_node["subsets"],
          "synonyms": target_node["synonyms"],
          "xrefs": target_node["xrefs"],
          "parents": target_node["parents"],
          "children": target_node["children"],
      },
      "nodes": nodes_list,
      "edges": edges_list,
      "trees": trees,
      "root_paths": root_paths,
      "metrics": {
          "node_count": len(nodes_list),
          "edge_count": len(edges_list),
          "ancestor_count": ancestor_count,
          "descendant_count": descendant_count,
          "direct_parent_count": len(target_node["parents"]),
          "direct_child_count": len(target_node["children"]),
          "relation_counts": relation_counts,
      },
      "citations": provenance["citations"],
      "disclaimer": provenance["disclaimer"],
  }


def build_parser() -> argparse.ArgumentParser:
  """Builds the CLI argument parser for `visualize_hierarchy.py`."""
  parser = argparse.ArgumentParser(
      description="Transform OLS4 term and relation JSON into normalized DAG and Tree structures."
  )
  parser.add_argument(
      "-i",
      "--input",
      "--term_json",
      dest="input_path",
      required=True,
      help="Path to input term JSON file generated by get_term.py.",
  )
  parser.add_argument(
      "--title",
      help="Optional custom title for the hierarchy payload.",
  )
  parser.add_argument(
      "-o",
      "--output",
      required=True,
      help="Output JSON file path for the normalized hierarchy graph.",
  )
  return parser


def main(argv: list[str] | None = None) -> int:
  """CLI entrypoint for `visualize_hierarchy.py`."""
  parser = build_parser()
  args = parser.parse_args(argv)
  try:
    raw_term = ols_utils.load_json_object(args.input_path, "Input term JSON")

    payload = build_hierarchy_payload(raw_term, title=args.title)
    out_path = ols_utils.write_json_output(payload, args.output)
    metrics = payload["metrics"]
    print(
        f"Hierarchy graph compiled for {payload['target_term']['label']} "
        f"({payload['target_term']['id']}): {metrics['node_count']} nodes, "
        f"{metrics['edge_count']} edges. Saved to {out_path}."
    )
    return 0
  except Exception as exc:  # pylint: disable=broad-except
    ols_utils.LOGGER.error("visualize_hierarchy failed: %s", exc)
    return 1


if __name__ == "__main__":
  sys.exit(main())
