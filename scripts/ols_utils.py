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
"""Shared utilities, and rate-limited HTTP transport for EMBL-EBI OLS4."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import errno
import http.client
import json
import logging
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

try:
  import polite_http  # type: ignore
  HAS_POLITE_HTTP = True
except ImportError:
  polite_http = None
  HAS_POLITE_HTTP = False

LOGGER = logging.getLogger("embl_ebi_ols_visualize")
if not LOGGER.handlers:
  _handler = logging.StreamHandler(sys.stderr)
  _handler.setFormatter(
      logging.Formatter("[%(levelname)s] %(name)s: %(message)s")
  )
  LOGGER.addHandler(_handler)
  LOGGER.setLevel(logging.INFO)

_DEFAULT_BASE_URL = "https://www.ebi.ac.uk/ols4/api"
MAX_RETRY_AFTER_SECONDS: float = 60.0
_TRANSIENT_HTTP_STATUSES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_RETRIABLE_REQUEST_ERRORS = (
    urllib.error.URLError,
    http.client.HTTPException,
    OSError,
    json.JSONDecodeError,
    UnicodeDecodeError,
)
_ONTOLOGY_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
_OBO_PREFIX_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_OBO_LOCAL_RE = re.compile(r"[A-Za-z0-9._-]+")


def validate_http_url(url: str, label: str = "URL") -> str:
  """Validates that `url` is a syntactically valid http:// or https:// URL."""
  if not isinstance(url, str) or not url.strip():
    raise ValueError(f"Invalid {label}: must be a non-empty http:// or https:// URL.")
  cleaned = url.strip()
  if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
    raise ValueError(
        f"Invalid {label} '{url}': must not contain whitespace or control characters."
    )
  try:
    parsed = urllib.parse.urlsplit(cleaned)
    _ = parsed.port
  except ValueError as exc:
    raise ValueError(
        f"Invalid {label} '{url}': malformed host or port ({exc})."
    ) from exc
  if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
    raise ValueError(
        f"Invalid {label} '{url}': must use http:// or https:// with a valid host."
    )
  return cleaned


def validate_ontology_slug(ontology: str) -> str:
  """Validates and normalizes a single OLS4 ontology slug."""
  if not isinstance(ontology, str) or not ontology.strip():
    raise ValueError("Ontology slug must be a non-empty string.")
  slug = ontology.strip().lower()
  if not _ONTOLOGY_SLUG_RE.fullmatch(slug):
    raise ValueError(
        f"Invalid ontology slug '{ontology}': expected lowercase letters, digits, "
        "hyphens, or underscores."
    )
  return slug


def validate_ontology_filter(ontology: str) -> str:
  """Validates one or more comma-separated OLS4 ontology slugs."""
  if not isinstance(ontology, str):
    raise ValueError("--ontology must be a non-empty string.")
  slugs = [item.strip() for item in ontology.split(",") if item.strip()]
  if not slugs:
    raise ValueError("--ontology must not be empty or whitespace.")
  return ",".join(validate_ontology_slug(s) for s in slugs)


def build_search_params(
    query: str,
    *,
    ontology: str | None = None,
    rows: int = 10,
    start: int = 0,
    query_label: str = "Search query",
) -> dict[str, Any]:
  """Validates common query/pagination/ontology parameters for OLS4 search endpoints."""
  if not isinstance(query, str) or not query.strip():
    raise ValueError(f"{query_label} (--query) must be a non-empty string.")
  if isinstance(rows, bool) or not isinstance(rows, int) or rows < 1:
    raise ValueError("--rows must be >= 1.")
  if isinstance(start, bool) or not isinstance(start, int) or start < 0:
    raise ValueError("--start must be >= 0.")

  params: dict[str, Any] = {
      "q": query.strip(),
      "rows": rows,
      "start": start,
  }
  if ontology is not None:
    params["ontology"] = validate_ontology_filter(ontology)
  return params


def _parse_base_url(raw: Any) -> str:
  if not isinstance(raw, str):
    raise ValueError(f"Invalid OLS4_BASE_URL '{raw}': must be an http:// or https:// URL.")
  return validate_http_url(raw.strip().rstrip("/"), "OLS4_BASE_URL")


def _parse_float_setting(
    val: Any, name: str, *, min_value: float, exclusive_min: bool = False
) -> float:
  if isinstance(val, bool):
    raise ValueError(f"Invalid {name}='{val}': expected a finite number.")
  try:
    num = float(val)
  except (TypeError, ValueError) as exc:
    raise ValueError(f"Invalid {name}='{val}': expected a finite number.") from exc
  if not math.isfinite(num) or (
      num <= min_value if exclusive_min else num < min_value
  ):
    op = ">" if exclusive_min else ">="
    raise ValueError(f"Invalid {name}='{val}': must be finite and {op} {min_value}.")
  return num


def _parse_int_setting(val: Any, name: str, *, min_value: int) -> int:
  if isinstance(val, bool):
    raise ValueError(f"Invalid {name}='{val}': expected an integer >= {min_value}.")
  if isinstance(val, int):
    num = val
  elif isinstance(val, str):
    try:
      num = int(val.strip())
    except ValueError as exc:
      raise ValueError(
          f"Invalid {name}='{val}': expected an integer >= {min_value}."
      ) from exc
  else:
    raise ValueError(f"Invalid {name}='{val}': expected an integer >= {min_value}.")
  if num < min_value:
    raise ValueError(f"Invalid {name}='{val}': must be >= {min_value}.")
  return num


def _init_setting(env_name: str, default: Any, parser: Any) -> Any:
  # Defer invalid-env failures until request time so CLI --help / imports never crash.
  raw = os.environ.get(env_name, default)
  try:
    return parser(raw)
  except ValueError:
    return raw


def _parse_rate_limit_delay(val: Any) -> float:
  return _parse_float_setting(val, "OLS4_RATE_LIMIT_DELAY", min_value=0.0)


def _parse_timeout_seconds(val: Any) -> float:
  return _parse_float_setting(
      val, "OLS4_TIMEOUT_SECONDS", min_value=0.0, exclusive_min=True
  )


def _parse_max_retries(val: Any) -> int:
  return _parse_int_setting(val, "OLS4_MAX_RETRIES", min_value=1)


BASE_URL: Any = _init_setting("OLS4_BASE_URL", _DEFAULT_BASE_URL, _parse_base_url)
RATE_LIMIT_DELAY: Any = _init_setting(
    "OLS4_RATE_LIMIT_DELAY", "0.2", _parse_rate_limit_delay
)
DEFAULT_TIMEOUT_SECONDS: Any = _init_setting(
    "OLS4_TIMEOUT_SECONDS", "30.0", _parse_timeout_seconds
)
MAX_RETRIES: Any = _init_setting("OLS4_MAX_RETRIES", "3", _parse_max_retries)
USER_AGENT = (
    "embl-ebi-ols-visualize/1.0 "
    "(EMBL-EBI-OLS4-Client; +https://www.ebi.ac.uk/ols4/api-docs)"
)

OBO_PREFIX_TO_ONTOLOGY: dict[str, str] = {
    "GO": "go",
    "DOID": "doid",
    "EFO": "efo",
    "HP": "hp",
    "CHEBI": "chebi",
    "MONDO": "mondo",
    "NCIT": "ncit",
    "CL": "cl",
    "UBERON": "uberon",
    "SO": "so",
    "PR": "pr",
    "PATO": "pato",
    "MP": "mp",
    "OBI": "obi",
    "BFO": "bfo",
    "IAO": "iao",
    "ENVO": "envo",
    "PO": "po",
    "CLO": "clo",
    "DUO": "duo",
    "RO": "ro",
}

TERM_LIST_RELATIONS: tuple[str, ...] = (
    "parents",
    "children",
    "ancestors",
    "descendants",
    "hierarchicalParents",
    "hierarchicalChildren",
    "hierarchicalAncestors",
    "hierarchicalDescendants",
)

VALID_TERM_RELATIONS: tuple[str, ...] = TERM_LIST_RELATIONS + ("graph",)

LICENSE_NOTICE_TEXT = (
    "Notification: Please check the EMBL-EBI OLS terms of use and licensing at "
    "https://www.ebi.ac.uk/ols4/api-docs and "
    "https://www.ebi.ac.uk/about/terms-of-use/. Data from indexed ontologies "
    "is provided under open-access licenses (e.g., CC BY 4.0, CC0)."
)

PRIMARY_CITATION = (
    "McLaughlin, J., Lagrimas, J., Iqbal, H., Parkinson, H. & Harmse, H. "
    "OLS4: a new Ontology Lookup Service for a growing interdisciplinary "
    "knowledge ecosystem. Bioinformatics 41(5), btaf279 (2025). "
    "doi:10.1093/bioinformatics/btaf279."
)

ORIGINAL_CITATION = (
    "Jupp, S., Burdett, T., Leroy, C. & Parkinson, H. E. "
    "A new Ontology Lookup Service at EMBL-EBI. SWAT4LS, 118-119 (2015)."
)

SCIENTIFIC_DISCLAIMER = (
    "Ontology classifications, hierarchical structures, and cross-references "
    "reflect curated biomedical models and automated inferences from "
    "participating consortiums, and must be independently verified for "
    "clinical diagnostic or medical treatment decisions."
)


def utc_now_iso() -> str:
  """Returns the current UTC timestamp formatted as ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`)."""
  return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def provenance_metadata() -> dict[str, Any]:
  """Returns standard timestamp, citation, and disclaimer fields for skill payloads."""
  return {
      "generated_at": utc_now_iso(),
      "citations": [
          {"id": "ols4_2025", "text": PRIMARY_CITATION},
          {"id": "ols_2015", "text": ORIGINAL_CITATION},
      ],
      "disclaimer": SCIENTIFIC_DISCLAIMER,
  }

_LAST_REQUEST_MONOTONIC: float = 0.0
_RATE_LIMIT_LOCK = threading.Lock()


def _build_http_only_opener() -> urllib.request.OpenerDirector:
  """Builds a urllib opener restricted strictly to HTTP/HTTPS (no File/FTP/Data handlers)."""
  http_proxies = {
      scheme: url
      for scheme, url in urllib.request.getproxies().items()
      if scheme.lower() in ("http", "https")
  }
  opener = urllib.request.OpenerDirector()
  for handler in (
      urllib.request.ProxyHandler(http_proxies),
      urllib.request.UnknownHandler(),
      urllib.request.HTTPHandler(),
      urllib.request.HTTPSHandler(),
      urllib.request.HTTPDefaultErrorHandler(),
      urllib.request.HTTPRedirectHandler(),
      urllib.request.HTTPErrorProcessor(),
  ):
    opener.add_handler(handler)
  return opener


_HTTP_OPENER = _build_http_only_opener()


def get_skill_root() -> Path:
  """Returns the directory containing `scripts/` and `sample_data/`."""
  return Path(__file__).resolve().parent.parent


def get_workspace_root(explicit_root: str | Path | None = None) -> Path:
  """Resolves the top-level repository workspace root directory."""
  if explicit_root is not None:
    if isinstance(explicit_root, str) and not explicit_root.strip():
      raise ValueError("Workspace root path must not be empty or whitespace.")
    return Path(explicit_root).expanduser().resolve()
  if "OLS_WORKSPACE_ROOT" in os.environ:
    env_root = os.environ["OLS_WORKSPACE_ROOT"].strip()
    if not env_root:
      raise ValueError(
          "OLS_WORKSPACE_ROOT is set but empty/whitespace; unset it or provide a valid path."
      )
    return Path(env_root).expanduser().resolve()

  skill_root = get_skill_root()
  # If installed under `<workspace>/skills/embl_ebi_ols_visualize`, step up two levels.
  if (
      skill_root.name == "embl_ebi_ols_visualize"
      and skill_root.parent.name == "skills"
  ):
    return skill_root.parent.parent.resolve()
  return skill_root


def _is_nonempty_file(path: Path) -> bool:
  try:
    st = path.stat()
  except OSError:
    return False
  return stat.S_ISREG(st.st_mode) and st.st_size > 0


def verify_license_guard(workspace_root: str | Path | None = None) -> Path:
  """Verifies or creates `.licenses/embl_ebi_ols_visualize_LICENSE.txt`.

  Args:
    workspace_root: Optional path to the workspace root directory.

  Returns:
    Path to the verified or newly created license guard file.
  """
  root = get_workspace_root(workspace_root)
  license_dir = root / ".licenses"
  primary_guard = license_dir / "embl_ebi_ols_visualize_LICENSE.txt"
  fallback_guard = license_dir / "embl_ebi_ols_LICENSE.txt"

  if _is_nonempty_file(primary_guard):
    return primary_guard
  if _is_nonempty_file(fallback_guard):
    return fallback_guard

  content = f"{LICENSE_NOTICE_TEXT}\nTimestamp: {utc_now_iso()}\n"

  LOGGER.info(LICENSE_NOTICE_TEXT)

  try:
    write_text_atomic(content, primary_guard)
  except OSError as exc:
    if isinstance(exc, PermissionError) or exc.errno in (
        errno.EROFS,
        errno.EACCES,
        errno.EPERM,
    ):
      raise PermissionError(
          f"Cannot write license guard '{primary_guard}': {exc}. "
          "Set OLS_WORKSPACE_ROOT to a writable directory."
      ) from exc
    raise
  return primary_guard


def normalize_obo_id(obo_id: str) -> str:
  """Normalizes an OBO identifier into canonical `PREFIX:LOCAL_ID` format.

  Args:
    obo_id: Raw OBO ID string (e.g., `GO:0005634` or `GO_0005634`).

  Returns:
    Normalized `PREFIX:LOCAL_ID` string.

  Raises:
    ValueError: If the identifier is empty or lacks a valid prefix separator.
  """
  if not obo_id or not obo_id.strip():
    raise ValueError("OBO identifier must be a non-empty string.")
  cleaned = obo_id.strip()
  if cleaned.lower().startswith(("http://", "https://")):
    validate_http_url(cleaned, "OBO IRI")
    parsed = urllib.parse.urlsplit(cleaned)
    tail = parsed.fragment or parsed.path.rstrip("/").rsplit("/", 1)[-1]
    if "_" not in tail:
      raise ValueError(f"Cannot extract OBO identifier from IRI: {obo_id}")
    prefix, local = tail.split("_", 1)
  elif ":" in cleaned:
    prefix, local = cleaned.split(":", 1)
  elif cleaned.count("_") == 1:
    prefix, local = cleaned.split("_", 1)
  else:
    raise ValueError(
        f"Invalid OBO ID '{obo_id}'. Expected format 'PREFIX:ID' (e.g., 'GO:0005634')."
    )

  prefix = prefix.strip().upper()
  local = local.strip()
  if (
      not _OBO_PREFIX_RE.fullmatch(prefix)
      or not _OBO_LOCAL_RE.fullmatch(local)
      or ".." in local
  ):
    raise ValueError(
        f"Invalid OBO ID '{obo_id}'. Both prefix and local ID must be valid and non-empty."
    )
  return f"{prefix}:{local}"


def obo_id_to_iri(obo_id: str) -> str:
  """Converts an OBO ID (`PREFIX:ID`) to `http://purl.obolibrary.org/obo/PREFIX_ID`.

  Args:
    obo_id: Canonical OBO identifier such as `GO:0005634` or `DOID:9351`.

  Returns:
    Canonical OBO Foundry IRI string.
  """
  if obo_id and obo_id.strip().lower().startswith(("http://", "https://")):
    return validate_http_url(obo_id, "IRI")
  normalized = normalize_obo_id(obo_id)
  prefix, local = normalized.split(":", 1)
  return f"http://purl.obolibrary.org/obo/{prefix}_{local}"


def iri_to_obo_id(iri_or_id: str) -> str:
  """Extracts a readable `PREFIX:ID` from an OBO IRI when possible."""
  if not iri_or_id:
    return ""
  text = iri_or_id.strip()
  try:
    return normalize_obo_id(text)
  except ValueError:
    if text.lower().startswith(("http://", "https://")):
      parsed = urllib.parse.urlsplit(text)
      return parsed.fragment or parsed.path.rstrip("/").rsplit("/", 1)[-1]
    return text


def clean_scalar_text(val: Any) -> str:
  """Returns stripped string for non-null scalar values, or empty string."""
  if val is None or isinstance(val, (dict, list, bool)):
    return ""
  return str(val).strip()


def clean_text_list(val: Any) -> list[str]:
  """Normalizes a scalar or list of scalars into a list of non-empty stripped strings."""
  if isinstance(val, list):
    return [text for item in val if (text := clean_scalar_text(item))]
  text = clean_scalar_text(val)
  return [text] if text else []


def first_scalar_text(val: Any) -> str:
  """Returns the first non-empty stripped scalar string from a scalar or list."""
  if isinstance(val, list):
    for item in val:
      text = clean_scalar_text(item)
      if text:
        return text
    return ""
  return clean_scalar_text(val)


def canonical_node_id(item: dict[str, Any] | str) -> str | None:
  """Extracts a canonical OBO ID (or IRI) from a term object or string.

  Returns None when the item carries no usable identifier, so callers can skip
  it instead of inventing a placeholder ID.
  """
  if isinstance(item, str):
    return (iri_to_obo_id(item) or item.strip()) or None
  if not isinstance(item, dict):
    return None
  obo_id = item.get("obo_id")
  if obo_id and isinstance(obo_id, str) and obo_id.strip():
    return obo_id.strip()
  short_form = item.get("short_form")
  if short_form and isinstance(short_form, str) and "_" in short_form:
    prefix, local = short_form.split("_", 1)
    if _OBO_PREFIX_RE.fullmatch(prefix) and local.strip():
      return f"{prefix.upper()}:{local.strip()}"
  raw_iri = item.get("iri")
  iri = (
      raw_iri
      if isinstance(raw_iri, str) and raw_iri.strip()
      else item.get("id")
  )
  if iri and isinstance(iri, str) and iri.strip():
    return iri_to_obo_id(iri) or iri.strip()
  return None


def double_encode_iri(iri: str) -> str:
  """URL-encodes an IRI twice for safe passage through OLS4 Spring Boot routing.

  Args:
    iri: Full resource IRI (e.g., `http://purl.obolibrary.org/obo/GO_0005634`).

  Returns:
    Double-percent-encoded IRI string.
  """
  if not iri or not iri.strip():
    raise ValueError("IRI must be a non-empty string.")
  single_encoded = urllib.parse.quote(iri.strip(), safe="")
  return urllib.parse.quote(single_encoded, safe="")


def resolve_ontology(obo_id: str | None, ontology: str | None = None) -> str:
  """Resolves the lowercase ontology slug from an explicit flag or OBO prefix.

  Args:
    obo_id: Optional OBO identifier (e.g., `GO:0005634`) or OBO IRI.
    ontology: Optional explicit ontology name (e.g., `go`, `doid`).

  Returns:
    Lowercase ontology identifier string.

  Raises:
    ValueError: If ontology cannot be determined from either argument.
  """
  if ontology is not None:
    return validate_ontology_slug(ontology)

  if obo_id and obo_id.strip():
    prefix = normalize_obo_id(obo_id).split(":", 1)[0]
    return validate_ontology_slug(
        OBO_PREFIX_TO_ONTOLOGY.get(prefix, prefix.lower())
    )

  raise ValueError(
      "Unable to resolve ontology: provide either --ontology or a valid --obo_id."
  )


def resolve_entity_target(
    obo_id: str | None,
    iri: str | None,
    ontology: str | None,
    entity_label: str = "term",
) -> tuple[str, str]:
  """Validates and resolves `(target_iri, ontology_slug)` for entity lookups."""
  if obo_id is not None and not obo_id.strip():
    raise ValueError("--obo_id must not be empty or whitespace.")
  if iri is not None and not iri.strip():
    raise ValueError("--iri must not be empty or whitespace.")
  if not obo_id and not iri:
    raise ValueError(
        f"Provide either --obo_id or --iri to fetch a {entity_label}."
    )
  if not iri:
    return obo_id_to_iri(str(obo_id)), resolve_ontology(str(obo_id), ontology)

  target_iri = validate_http_url(str(iri), "IRI")
  if obo_id:
    norm_obo = normalize_obo_id(str(obo_id))
    iri_obo = iri_to_obo_id(target_iri)
    if iri_obo.upper() != norm_obo.upper():
      raise ValueError(
          f"Conflicting --obo_id '{obo_id}' and --iri '{iri}': "
          "specify only one selector or ensure both refer to the same entity."
      )
  return target_iri, resolve_ontology(target_iri, ontology)


def parse_relations(
    relations: str | list[str] | None,
    valid_relations: tuple[str, ...],
    label: str = "relation",
) -> list[str]:
  """Parses, validates, and deduplicates (preserving order) a relations argument."""
  if not relations:
    return []
  if isinstance(relations, str):
    items = [item.strip() for item in relations.split(",") if item.strip()]
  else:
    items = [str(item).strip() for item in relations if str(item).strip()]

  invalid = [r for r in items if r not in valid_relations]
  if invalid:
    raise ValueError(
        f"Unsupported {label}(s): {', '.join(invalid)}. "
        f"Supported values: {', '.join(valid_relations)}"
    )
  return list(dict.fromkeys(items))


def _enforce_rate_limit() -> None:
  """Enforces a minimum delay of `RATE_LIMIT_DELAY` seconds between requests."""
  global _LAST_REQUEST_MONOTONIC
  delay = _parse_rate_limit_delay(RATE_LIMIT_DELAY)
  with _RATE_LIMIT_LOCK:
    now = time.monotonic()
    elapsed = now - _LAST_REQUEST_MONOTONIC
    if _LAST_REQUEST_MONOTONIC > 0.0 and elapsed < delay:
      time.sleep(delay - elapsed)
    _LAST_REQUEST_MONOTONIC = time.monotonic()


def _parse_retry_after(header_value: str | None, fallback: float) -> float:
  """Parses an RFC 7231 Retry-After header (delay-seconds or HTTP-date), clamped safely."""
  if not header_value:
    return fallback
  raw = header_value.strip()
  if not raw:
    return fallback
  if raw.isascii() and raw.isdigit():
    delay = float(int(raw))
    return max(0.0, min(delay, MAX_RETRY_AFTER_SECONDS))
  try:
    dt = parsedate_to_datetime(raw)
  except (TypeError, ValueError, OverflowError):
    return fallback
  if dt is None:
    return fallback
  if dt.tzinfo is None:
    dt = dt.replace(tzinfo=timezone.utc)
  delay = (dt - datetime.now(timezone.utc)).total_seconds()
  return max(0.0, min(delay, MAX_RETRY_AFTER_SECONDS))


EXAMPLE_TERM_FILES: tuple[str, ...] = (
    "go_0005634_nucleus.json",
    "doid_9351_diabetes.json",
    "go_0006915_apoptosis.json",
)

EXAMPLE_ONTOLOGY_FILES: dict[str, str] = {
    "go": "ontology_go.json",
}


def load_json_object(path: str | Path, label: str = "JSON") -> dict[str, Any]:
  """Loads a UTF-8 (with optional BOM) JSON file and verifies top-level object type."""
  target = Path(path)
  try:
    with target.open("r", encoding="utf-8-sig") as handle:
      data = json.load(handle)
  except (FileNotFoundError, IsADirectoryError) as exc:
    raise FileNotFoundError(f"{label} file not found: {target}") from exc
  if not isinstance(data, dict):
    raise ValueError(
        f"{label} file '{target}' must contain a JSON object, got {type(data).__name__}."
    )
  return data


def load_example_data(filename: str) -> dict[str, Any]:
  """Loads a bundled example JSON file from `sample_data/`.

  These files are only used to populate the dashboard's "Examples" group.
  They are never substituted for live OLS4 API responses or uploaded data.

  Args:
    filename: File basename inside `sample_data/` (e.g. `go_0005634_nucleus.json`).

  Returns:
    Parsed JSON dictionary.

  Raises:
    FileNotFoundError: If the example file does not exist.
  """
  candidate = get_skill_root() / "sample_data" / filename
  return load_json_object(candidate, "Example data")


def _http_get(request_url: str, headers: dict[str, str]) -> Any:
  """Performs a single HTTP GET against the live API and parses JSON."""
  safe_url = validate_http_url(request_url, "request URL")
  timeout = _parse_timeout_seconds(DEFAULT_TIMEOUT_SECONDS)
  if HAS_POLITE_HTTP and hasattr(polite_http, "get_json"):
    try:
      return polite_http.get_json(  # type: ignore[no-any-return]
          safe_url, headers=headers, timeout=timeout
      )
    except (urllib.error.HTTPError, *_RETRIABLE_REQUEST_ERRORS):
      raise
    except Exception as exc:  # pylint: disable=broad-except
      raise urllib.error.URLError(f"polite_http request failed: {exc}") from exc
  req = urllib.request.Request(safe_url, headers=headers, method="GET")
  opener = _build_http_only_opener()
  with opener.open(req, timeout=timeout) as resp:
    raw_bytes = resp.read()
    return json.loads(raw_bytes.decode("utf-8-sig"))


def _build_request_url(
    url: str, params: dict[str, Any] | None, base_url: str
) -> str:
  raw_url = url.strip() if isinstance(url, str) else ""
  if not raw_url:
    raise ValueError("Request URL must be a non-empty string.")
  parsed_url = urllib.parse.urlsplit(raw_url)
  if parsed_url.scheme or parsed_url.netloc:
    full_url = validate_http_url(raw_url, "request URL")
  else:
    full_url = validate_http_url(f"{base_url}/{raw_url.lstrip('/')}", "request URL")

  if not params:
    return full_url

  clean_params = {
      k: ("true" if v else "false") if isinstance(v, bool) else str(v)
      for k, v in params.items()
      if v is not None
  }
  if not clean_params:
    return full_url
  parts = urllib.parse.urlsplit(full_url)
  merged_query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
  merged_query.extend(clean_params.items())
  query_string = urllib.parse.urlencode(merged_query)
  return urllib.parse.urlunsplit(
      (parts.scheme, parts.netloc, parts.path, query_string, parts.fragment)
  )


def make_request(
    url: str,
    params: dict[str, Any] | None = None,
) -> Any:
  """Executes a rate-limited, retried HTTP GET request against the OLS4 API.

  Args:
    url: Full URL or relative path under `BASE_URL`.
    params: Optional query string parameters.

  Returns:
    Parsed JSON response object (dict or list).

  Raises:
    ValueError: If URL or environment configuration is invalid.
    RuntimeError: If the HTTP request fails after retries.
  """
  base_url = _parse_base_url(BASE_URL)
  max_retries = _parse_max_retries(MAX_RETRIES)
  _parse_timeout_seconds(DEFAULT_TIMEOUT_SECONDS)
  _parse_rate_limit_delay(RATE_LIMIT_DELAY)

  request_url = _build_request_url(url, params, base_url)
  verify_license_guard()

  headers = {
      "Accept": "application/json",
      "User-Agent": USER_AGENT,
  }

  for attempt in range(1, max_retries + 1):
    _enforce_rate_limit()
    try:
      return _http_get(request_url, headers)
    except urllib.error.HTTPError as exc:
      status = exc.code
      reason = exc.reason
      retry_after = exc.headers.get("Retry-After") if exc.headers else None
      exc.close()
      if status in _TRANSIENT_HTTP_STATUSES and attempt < max_retries:
        delay = _parse_retry_after(retry_after, float(2 ** (attempt - 1)))
        LOGGER.warning(
            "Transient HTTP %d from %s (attempt %d/%d). Retrying in %.1fs.",
            status,
            request_url,
            attempt,
            max_retries,
            delay,
        )
        time.sleep(delay)
        continue
      raise RuntimeError(
          f"OLS4 API HTTP error {status} for URL '{request_url}': {reason}"
      ) from exc
    except _RETRIABLE_REQUEST_ERRORS as exc:
      if attempt < max_retries:
        delay = float(2 ** (attempt - 1))
        LOGGER.warning(
            "Request error for %s (attempt %d/%d): %s. Retrying in %.1fs.",
            request_url,
            attempt,
            max_retries,
            exc,
            delay,
        )
        time.sleep(delay)
        continue
      raise RuntimeError(
          f"Failed to query OLS4 API at '{request_url}' after {max_retries} attempts: {exc}. "
          "Check network access to the EMBL-EBI OLS4 API."
      ) from exc


def fetch_entity(
    *,
    endpoint: str,
    entity_label: str,
    valid_relations: tuple[str, ...],
    embedded_key: str,
    raw_relations: tuple[str, ...] = (),
    relation_label: str = "relation",
    obo_id: str | None = None,
    iri: str | None = None,
    ontology: str | None = None,
    relations: str | list[str] | None = None,
) -> tuple[dict[str, Any], str, list[str]]:
  """Fetches an OLS4 entity (term/property/individual) and optional relation blocks.

  Validates all inputs fail-closed before issuing any HTTP request.

  Returns:
    Tuple `(entity_data, ontology_slug, requested_relations)`.
  """
  requested_rels = parse_relations(relations, valid_relations, relation_label)
  target_iri, onto_slug = resolve_entity_target(
      obo_id, iri, ontology, entity_label
  )
  encoded_iri = double_encode_iri(target_iri)
  rel_path = f"ontologies/{onto_slug}/{endpoint}/{encoded_iri}"

  entity_data = make_request(rel_path)
  if not isinstance(entity_data, dict):
    raise RuntimeError(
        f"Unexpected non-object JSON response for {entity_label} '{rel_path}': "
        f"got {type(entity_data).__name__}."
    )
  if requested_rels:
    fetched_relations: dict[str, Any] = {}
    for rel in requested_rels:
      rel_resp = make_request(f"{rel_path}/{rel}")
      fetched_relations[rel] = (
          rel_resp
          if rel in raw_relations
          else extract_embedded_list(rel_resp, embedded_key)
      )
    entity_data["relations"] = fetched_relations

  return entity_data, onto_slug, requested_rels



def extract_embedded_list(payload: dict[str, Any], key: str) -> list[dict[str, Any]]:
  """Extracts `_embedded[key]` list from an OLS4 HAL JSON response."""
  if not isinstance(payload, dict):
    return []
  embedded = payload.get("_embedded")
  if isinstance(embedded, dict) and isinstance(embedded.get(key), list):
    return list(embedded[key])
  if isinstance(payload.get(key), list):
    return list(payload[key])
  return []


def extract_response_docs(payload: Any) -> tuple[list[dict[str, Any]], int]:
  """Extracts dict-only `response.docs` and validated `numFound` from OLS4 Solr payloads."""
  resp_obj = payload.get("response") if isinstance(payload, dict) else None
  if not isinstance(resp_obj, dict):
    return [], 0
  raw_docs = resp_obj.get("docs")
  docs = (
      [doc for doc in raw_docs if isinstance(doc, dict)]
      if isinstance(raw_docs, list)
      else []
  )
  raw_num_found = resp_obj.get("numFound")
  if (
      isinstance(raw_num_found, int)
      and not isinstance(raw_num_found, bool)
      and raw_num_found >= 0
  ):
    num_found = raw_num_found
  else:
    num_found = len(docs)
  return docs, num_found


def write_text_atomic(text: str, output_path: str | Path) -> Path:
  """Atomically writes UTF-8 text to `output_path` via a sibling temp file."""
  target = Path(output_path)
  target.parent.mkdir(parents=True, exist_ok=True)
  fd, tmp_name = tempfile.mkstemp(
      dir=str(target.parent),
      prefix=f".{target.name}.",
      suffix=".tmp",
  )
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
      handle.write(text)
    os.replace(tmp_name, target)
  except BaseException:
    try:
      os.unlink(tmp_name)
    except OSError:
      pass
    raise
  return target


def write_json_output(data: Any, output_path: str | Path) -> Path:
  """Writes data as formatted UTF-8 JSON to `output_path` atomically."""
  serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
  return write_text_atomic(serialized, output_path)
