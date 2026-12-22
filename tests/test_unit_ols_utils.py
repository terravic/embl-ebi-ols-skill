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
"""Unit tests for `scripts/ols_utils.py`."""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import email.message
from email.utils import format_datetime
import errno
import http.client
import io
import logging
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
  sys.path.insert(0, str(SCRIPTS_DIR))

import ols_utils  # pylint: disable=wrong-import-position


class TestOlsUtilsUnit(unittest.TestCase):
  """Tests IRI conversion, double encoding, prefix resolution, license guard, and transport."""

  def setUp(self) -> None:
    self._tmpdir = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmpdir.cleanup)
    self._env_patch = mock.patch.dict(
        os.environ, {"OLS_WORKSPACE_ROOT": self._tmpdir.name}, clear=False
    )
    self._env_patch.start()
    self.addCleanup(self._env_patch.stop)
    self._cfg_patch = mock.patch.multiple(
        ols_utils,
        BASE_URL="https://www.ebi.ac.uk/ols4/api",
        RATE_LIMIT_DELAY=0.2,
        DEFAULT_TIMEOUT_SECONDS=30.0,
        MAX_RETRIES=3,
    )
    self._cfg_patch.start()
    self.addCleanup(self._cfg_patch.stop)

  def test_obo_id_to_iri_and_normalization(self) -> None:
    self.assertEqual(
        ols_utils.obo_id_to_iri("GO:0005634"),
        "http://purl.obolibrary.org/obo/GO_0005634",
    )
    self.assertEqual(
        ols_utils.obo_id_to_iri("doid:9351"),
        "http://purl.obolibrary.org/obo/DOID_9351",
    )
    self.assertEqual(
        ols_utils.obo_id_to_iri("GO_0006915"),
        "http://purl.obolibrary.org/obo/GO_0006915",
    )
    self.assertEqual(
        ols_utils.iri_to_obo_id("http://purl.obolibrary.org/obo/GO_0005634"),
        "GO:0005634",
    )

  def test_invalid_obo_id_raises(self) -> None:
    with self.assertRaises(ValueError):
      ols_utils.obo_id_to_iri("")
    with self.assertRaises(ValueError):
      ols_utils.obo_id_to_iri("GO0005634")
    with self.assertRaises(ValueError):
      ols_utils.obo_id_to_iri("INVALID_WITHOUT_PROPER_OBO_ID")
    with self.assertRaises(ValueError):
      ols_utils.normalize_obo_id("GO:")

  def test_double_encode_iri(self) -> None:
    iri = "http://purl.obolibrary.org/obo/GO_0005634"
    encoded = ols_utils.double_encode_iri(iri)
    self.assertEqual(
        encoded,
        "http%253A%252F%252Fpurl.obolibrary.org%252Fobo%252FGO_0005634",
    )
    with self.assertRaises(ValueError):
      ols_utils.double_encode_iri("   ")

  def test_resolve_ontology_mappings(self) -> None:
    for prefix, expected_slug in ols_utils.OBO_PREFIX_TO_ONTOLOGY.items():
      self.assertEqual(
          ols_utils.resolve_ontology(f"{prefix}:0000001", None),
          expected_slug,
      )
    self.assertEqual(
        ols_utils.resolve_ontology("GO:0005634", "custom_onto"),
        "custom_onto",
    )
    with self.assertRaises(ValueError):
      ols_utils.resolve_ontology(None, None)

  def test_verify_license_guard_creates_timestamped_file(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      guard_path = ols_utils.verify_license_guard(workspace_root=tmpdir)
      self.assertTrue(guard_path.is_file())
      self.assertEqual(guard_path.name, "embl_ebi_ols_visualize_LICENSE.txt")
      content = guard_path.read_text(encoding="utf-8")
      self.assertIn("https://www.ebi.ac.uk/ols4/api-docs", content)
      self.assertIn("https://www.ebi.ac.uk/about/terms-of-use/", content)
      self.assertRegex(
          content, r"Timestamp:\s+\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
      )

  def test_rate_limit_enforcement(self) -> None:
    with mock.patch.object(ols_utils, "RATE_LIMIT_DELAY", 0.05):
      ols_utils._LAST_REQUEST_MONOTONIC = 0.0
      ols_utils._enforce_rate_limit()
      t0 = time.monotonic()
      ols_utils._enforce_rate_limit()
      elapsed = time.monotonic() - t0
      self.assertGreaterEqual(elapsed, 0.05 * 0.85)

  def test_rate_limit_thread_safety(self) -> None:
    timestamps: list[float] = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def worker() -> None:
      barrier.wait()
      ols_utils._enforce_rate_limit()
      with lock:
        timestamps.append(time.monotonic())

    with mock.patch.object(ols_utils, "RATE_LIMIT_DELAY", 0.03):
      ols_utils._LAST_REQUEST_MONOTONIC = 0.0
      threads = [threading.Thread(target=worker) for _ in range(4)]
      for t in threads:
        t.start()
      for t in threads:
        t.join()

    timestamps.sort()
    self.assertEqual(len(timestamps), 4)
    self.assertGreaterEqual(timestamps[-1] - timestamps[0], 0.03 * 2.5)

  def test_base_url_scheme_and_ssrf_validation(self) -> None:
    with mock.patch.object(ols_utils, "BASE_URL", "file:///tmp"):
      with self.assertRaises(ValueError):
        ols_utils.make_request("v2/stats")

    with self.assertRaises(ValueError):
      ols_utils.make_request("file:///etc/passwd")
    with self.assertRaises(ValueError):
      ols_utils._http_get("file:///etc/passwd", {})
    with self.assertRaises(ValueError):
      ols_utils.make_request("//evil.example/api")

    for bad_scheme in ("file:///etc/passwd", "ftp://example.com/a", "data:application/json,{}"):
      with self.assertRaises(urllib.error.URLError):
        ols_utils._HTTP_OPENER.open(bad_scheme)

    for bad_url in (
        "http://:80/api",
        "http://user@/api",
        "http://example.com:99999/api",
        "http://example.com:abc/api",
        "http://example.com/a\x7fb",
    ):
      with self.assertRaises(ValueError, msg=f"Should reject {bad_url!r}"):
        ols_utils.validate_http_url(bad_url)

    with mock.patch.dict(
        os.environ,
        {
            "FILE_PROXY": "http://127.0.0.1:9999",
            "FTP_PROXY": "http://127.0.0.1:9999",
            "ALL_PROXY": "http://127.0.0.1:9999",
            "HTTP_PROXY": "http://127.0.0.1:8888",
        },
        clear=False,
    ):
      opener = ols_utils._build_http_only_opener()
      for bad_scheme in ("file:///etc/passwd", "ftp://example.com/a"):
        with self.assertRaises(urllib.error.URLError):
          opener.open(bad_scheme)

    class _BomResp:
      def __enter__(self) -> "_BomResp":
        return self

      def __exit__(self, *_args: object) -> None:
        return None

      def read(self) -> bytes:
        return "\ufeff{\"ok\": true}".encode("utf-8")

    fake_opener = mock.Mock()
    fake_opener.open.return_value = _BomResp()
    with mock.patch.object(ols_utils, "_build_http_only_opener", return_value=fake_opener), \
         mock.patch.object(ols_utils, "HAS_POLITE_HTTP", False):
      self.assertEqual(
          ols_utils._http_get("https://www.ebi.ac.uk/ols4/api/v2/stats", {}),
          {"ok": True},
      )

    seen_urls: list[str] = []
    with mock.patch.object(ols_utils, "BASE_URL", "HTTPS://www.ebi.ac.uk/ols4/api"), \
         mock.patch.object(ols_utils, "_http_get", side_effect=lambda u, h: (seen_urls.append(u), {"ok": True})[1]), \
         mock.patch.object(ols_utils, "RATE_LIMIT_DELAY", 0.0):
      ols_utils.make_request("v2/stats")
      ols_utils.make_request("HTTPS://www.ebi.ac.uk/ols4/api/v2/stats")
    self.assertEqual(
        seen_urls,
        [
            "HTTPS://www.ebi.ac.uk/ols4/api/v2/stats",
            "HTTPS://www.ebi.ac.uk/ols4/api/v2/stats",
        ],
    )

  def test_invalid_env_settings_fail_closed_without_import_crash(self) -> None:
    for attr, bad_val in (
        ("RATE_LIMIT_DELAY", "nan"),
        ("RATE_LIMIT_DELAY", -1.0),
        ("DEFAULT_TIMEOUT_SECONDS", ""),
        ("DEFAULT_TIMEOUT_SECONDS", 0.0),
        ("DEFAULT_TIMEOUT_SECONDS", "inf"),
        ("MAX_RETRIES", 0),
        ("MAX_RETRIES", "abc"),
        ("BASE_URL", ""),
    ):
      with mock.patch.object(ols_utils, attr, bad_val):
        with self.assertRaises(ValueError, msg=f"Expected ValueError for {attr}={bad_val!r}"):
          ols_utils.make_request("v2/stats")

    hostile_env = dict(os.environ)
    hostile_env.update({
        "OLS4_BASE_URL": "file:///etc/passwd",
        "OLS4_MAX_RETRIES": "abc",
        "OLS4_TIMEOUT_SECONDS": "",
        "OLS4_RATE_LIMIT_DELAY": "nan",
    })
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "run_pipeline.py"), "--help"],
        env=hostile_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    self.assertEqual(proc.returncode, 0, msg=proc.stderr)

  def test_workspace_root_env_validation_and_expanduser(self) -> None:
    for bad in ("", "   "):
      with mock.patch.dict(os.environ, {"OLS_WORKSPACE_ROOT": bad}, clear=False):
        with self.assertRaises(ValueError):
          ols_utils.get_workspace_root()
    with mock.patch.dict(os.environ, {"OLS_WORKSPACE_ROOT": "~/ols_ws_test"}, clear=False):
      resolved = ols_utils.get_workspace_root()
      self.assertEqual(resolved, (Path.home() / "ols_ws_test").resolve())

  def test_obo_iri_ontology_validation_and_traversal_guards(self) -> None:
    self.assertEqual(
        ols_utils.normalize_obo_id("HTTP://purl.obolibrary.org/obo/GO_0005634"),
        "GO:0005634",
    )
    self.assertEqual(
        ols_utils.obo_id_to_iri("HTTP://purl.obolibrary.org/obo/GO_0005634"),
        "HTTP://purl.obolibrary.org/obo/GO_0005634",
    )
    self.assertEqual(
        ols_utils.iri_to_obo_id(ols_utils.obo_id_to_iri("ICD10CM:E11")),
        "ICD10CM:E11",
    )
    for bad_obo in (
        "http://purl.obolibrary.org/obo/_123",
        "http://purl.obolibrary.org/obo/GO_",
        "GO:../etc/passwd",
        "GO:0001\nfoo",
        "javascript:alert(1)",
    ):
      with self.assertRaises(ValueError, msg=f"Should reject {bad_obo!r}"):
        ols_utils.normalize_obo_id(bad_obo)

    for bad_onto in ("../v2/stats", "   ", "", "go/terms", "go?x=1"):
      with self.assertRaises(ValueError, msg=f"Should reject ontology {bad_onto!r}"):
        ols_utils.resolve_ontology("GO:0005634", bad_onto)

    with self.assertRaises(ValueError):
      ols_utils.resolve_entity_target(None, "javascript:alert(1)", "go")
    with self.assertRaises(ValueError):
      ols_utils.resolve_entity_target(
          "GO:0005634", "http://purl.obolibrary.org/obo/DOID_9351", None
      )

  def test_retry_after_rfc7231_unicode_cap_and_close(self) -> None:
    self.assertEqual(ols_utils._parse_retry_after("²", 2.0), 2.0)
    self.assertEqual(
        ols_utils._parse_retry_after("86400", 1.0),
        ols_utils.MAX_RETRY_AFTER_SECONDS,
    )
    future_hdr = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=12), usegmt=True)
    parsed_future = ols_utils._parse_retry_after(future_hdr, 1.0)
    self.assertGreater(parsed_future, 5.0)
    self.assertLessEqual(parsed_future, 15.0)
    past_hdr = format_datetime(datetime.now(timezone.utc) - timedelta(seconds=60), usegmt=True)
    self.assertEqual(ols_utils._parse_retry_after(past_hdr, 1.0), 0.0)

    closed = {"flag": False}

    class TrackedHTTPError(urllib.error.HTTPError):
      def close(self) -> None:
        closed["flag"] = True
        super().close()

    hdrs = email.message.Message()
    hdrs["Retry-After"] = "²"
    err = TrackedHTTPError(
        "https://www.ebi.ac.uk/ols4/api/v2/stats",
        429,
        "Too Many Requests",
        hdrs,
        io.BytesIO(b""),
    )
    calls = {"n": 0}

    def flaky(_url: str, _headers: dict[str, str]) -> dict[str, int]:
      calls["n"] += 1
      if calls["n"] == 1:
        raise err
      return {"numberOfOntologies": 287}

    sleeps: list[float] = []
    with mock.patch.object(ols_utils, "_http_get", side_effect=flaky), \
         mock.patch.object(ols_utils, "RATE_LIMIT_DELAY", 0.0), \
         mock.patch.object(ols_utils.time, "sleep", side_effect=sleeps.append):
      res = ols_utils.make_request("v2/stats")
    self.assertEqual(res["numberOfOntologies"], 287)
    self.assertTrue(closed["flag"])
    self.assertEqual(sleeps, [1.0])

  def test_transient_http_client_and_polite_http_retries(self) -> None:
    for exc_factory in (
        lambda: http.client.RemoteDisconnected("closed"),
        lambda: http.client.IncompleteRead(b"part"),
        lambda: UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"),
    ):
      attempts = {"n": 0}

      def flaky(_url: str, _headers: dict[str, str]) -> dict[str, int]:
        attempts["n"] += 1
        if attempts["n"] == 1:
          raise exc_factory()
        return {"ok": 1}

      with mock.patch.object(ols_utils, "_http_get", side_effect=flaky), \
           mock.patch.object(ols_utils, "RATE_LIMIT_DELAY", 0.0), \
           mock.patch.object(ols_utils.time, "sleep"):
        self.assertEqual(ols_utils.make_request("v2/stats"), {"ok": 1})
      self.assertEqual(attempts["n"], 2)

    class FakePoliteError(Exception):
      pass

    fake_polite = mock.Mock()
    fake_polite.get_json.side_effect = FakePoliteError("boom")
    with mock.patch.object(ols_utils, "HAS_POLITE_HTTP", True), \
         mock.patch.object(ols_utils, "polite_http", fake_polite), \
         mock.patch.object(ols_utils, "RATE_LIMIT_DELAY", 0.0), \
         mock.patch.object(ols_utils, "MAX_RETRIES", 2), \
         mock.patch.object(ols_utils.time, "sleep"):
      with self.assertRaises(RuntimeError):
        ols_utils.make_request("v2/stats")
    self.assertEqual(fake_polite.get_json.call_count, 2)

  def test_verify_license_guard_single_notice_and_fallback(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      stderr_buf = io.StringIO()
      handler = logging.StreamHandler(stderr_buf)
      ols_utils.LOGGER.addHandler(handler)
      try:
        with contextlib.redirect_stderr(stderr_buf):
          ols_utils.verify_license_guard(workspace_root=tmpdir)
      finally:
        ols_utils.LOGGER.removeHandler(handler)
      self.assertEqual(
          stderr_buf.getvalue().count("https://www.ebi.ac.uk/ols4/api-docs"), 1
      )

    with tempfile.TemporaryDirectory() as tmpdir:
      lic_dir = Path(tmpdir) / ".licenses"
      lic_dir.mkdir()
      fallback = lic_dir / "embl_ebi_ols_LICENSE.txt"
      fallback.write_text("accepted\n", encoding="utf-8")
      can_chmod_ro = os.name != "nt" and (not hasattr(os, "geteuid") or os.geteuid() != 0)
      if can_chmod_ro:
        lic_dir.chmod(stat.S_IRUSR | stat.S_IXUSR)
      try:
        guard = ols_utils.verify_license_guard(workspace_root=tmpdir)
        self.assertEqual(guard, fallback)
      finally:
        if can_chmod_ro:
          lic_dir.chmod(stat.S_IRWXU)

    for err in (
        PermissionError("denied"),
        OSError(errno.EROFS, "Read-only file system"),
    ):
      with tempfile.TemporaryDirectory() as tmpdir:
        with mock.patch.object(ols_utils, "write_text_atomic", side_effect=err):
          with self.assertRaises(PermissionError) as ctx:
            ols_utils.verify_license_guard(workspace_root=tmpdir)
          self.assertIn("OLS_WORKSPACE_ROOT", str(ctx.exception))

    if os.name != "nt" and (not hasattr(os, "geteuid") or os.geteuid() != 0):
      with tempfile.TemporaryDirectory() as tmpdir:
        ro = Path(tmpdir) / "ro"
        ro.mkdir()
        ro.chmod(stat.S_IRUSR | stat.S_IXUSR)
        try:
          with self.assertRaises(PermissionError) as ctx:
            ols_utils.verify_license_guard(workspace_root=ro)
          self.assertIn("OLS_WORKSPACE_ROOT", str(ctx.exception))
        finally:
          ro.chmod(stat.S_IRWXU)

  def test_write_json_output_atomic_and_pagination_bool_guards(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      target = Path(tmpdir) / "out.json"
      ols_utils.write_json_output({"status": "original"}, target)
      with self.assertRaises(TypeError):
        ols_utils.write_json_output({"bad": {1, 2}}, target)
      self.assertEqual(target.read_text(encoding="utf-8").strip(), '{\n  "status": "original"\n}')

    with self.assertRaises(ValueError):
      ols_utils.build_search_params("diabetes", rows=True)  # type: ignore[arg-type]
    with self.assertRaises(ValueError):
      ols_utils.build_search_params("diabetes", start=False)  # type: ignore[arg-type]
    with self.assertRaises(ValueError):
      ols_utils.validate_ontology_filter(123)  # type: ignore[arg-type]

  def test_load_example_data(self) -> None:
    nucleus = ols_utils.load_example_data("go_0005634_nucleus.json")
    self.assertEqual(nucleus["obo_id"], "GO:0005634")
    self.assertEqual(nucleus["label"], "nucleus")

    diabetes = ols_utils.load_example_data("doid_9351_diabetes.json")
    self.assertEqual(diabetes["obo_id"], "DOID:9351")

    with self.assertRaises(FileNotFoundError):
      ols_utils.load_example_data("non_existent_file_xyz.json")

  def test_no_offline_mock_engine_in_production_code(self) -> None:
    self.assertFalse(hasattr(ols_utils, "_dispatch_mock_request"))
    self.assertFalse(hasattr(ols_utils, "load_mock_data"))
    self.assertNotIn("mock", ols_utils.make_request.__code__.co_varnames)

  def test_make_request_uses_live_transport(self) -> None:
    calls = []

    def fake_get(url, headers):
      calls.append(url)
      return {"numberOfOntologies": 1}

    with mock.patch.object(ols_utils, "_http_get", side_effect=fake_get), \
         mock.patch.object(ols_utils, "RATE_LIMIT_DELAY", 0.0):
      result = ols_utils.make_request("v2/stats", params={"a": True})
    self.assertEqual(result, {"numberOfOntologies": 1})
    self.assertEqual(calls, [f"{ols_utils.BASE_URL}/v2/stats?a=true"])

  def test_polite_http_non_retriable_http_error_fails_without_retry(self) -> None:
    err = urllib.error.HTTPError(
        "https://www.ebi.ac.uk/ols4/api/v2/stats",
        404,
        "Not Found",
        email.message.Message(),
        io.BytesIO(b""),
    )
    fake_polite = mock.Mock()
    fake_polite.get_json.side_effect = err
    with mock.patch.object(ols_utils, "HAS_POLITE_HTTP", True), \
         mock.patch.object(ols_utils, "polite_http", fake_polite), \
         mock.patch.object(ols_utils, "RATE_LIMIT_DELAY", 0.0), \
         mock.patch.object(ols_utils, "MAX_RETRIES", 3), \
         mock.patch.object(ols_utils.time, "sleep") as sleep_mock:
      with self.assertRaises(RuntimeError) as ctx:
        ols_utils.make_request("v2/stats")
    self.assertIn("HTTP error 404", str(ctx.exception))
    self.assertEqual(fake_polite.get_json.call_count, 1)
    sleep_mock.assert_not_called()

  def test_build_request_url_merges_existing_query_and_preserves_fragment(self) -> None:
    base = "https://www.ebi.ac.uk/ols4/api"
    self.assertEqual(
        ols_utils._build_request_url(
            "search?ontology=go&empty=#results",
            {"q": "nucleus", "exact": True, "local": False, "skip": None},
            base,
        ),
        "https://www.ebi.ac.uk/ols4/api/search?ontology=go&empty=&q=nucleus&exact=true&local=false#results",
    )
    self.assertEqual(
        ols_utils._build_request_url(
            "https://example.org/ols4/api/search?lang=en#top",
            {"rows": 10},
            base,
        ),
        "https://example.org/ols4/api/search?lang=en&rows=10#top",
    )
    self.assertEqual(
        ols_utils._build_request_url(
            "search?ontology=go#frag",
            {"skip": None},
            base,
        ),
        "https://www.ebi.ac.uk/ols4/api/search?ontology=go#frag",
    )

  def test_extract_response_docs_edge_cases(self) -> None:
    docs, total = ols_utils.extract_response_docs({
        "response": {
            "docs": [{"obo_id": "GO:0005634"}, "bad", None, 42, ["nested"]],
            "numFound": 12,
        }
    })
    self.assertEqual(docs, [{"obo_id": "GO:0005634"}])
    self.assertEqual(total, 12)

    for bad_num_found in (True, False, -1, "10", 3.5, None):
      docs, total = ols_utils.extract_response_docs({
          "response": {
              "docs": [{"id": 1}, {"id": 2}, "ignored"],
              "numFound": bad_num_found,
          }
      })
      self.assertEqual(len(docs), 2)
      self.assertEqual(
          total, 2, msg=f"numFound={bad_num_found!r} should fall back to len(docs)"
      )

    self.assertEqual(ols_utils.extract_response_docs({"response": {"docs": "bad", "numFound": 5}}), ([], 5))
    self.assertEqual(ols_utils.extract_response_docs({"response": None}), ([], 0))
    self.assertEqual(ols_utils.extract_response_docs(["not", "a", "dict"]), ([], 0))

  def test_text_and_canonical_node_id_helpers(self) -> None:
    self.assertEqual(ols_utils.clean_scalar_text("  nucleus  "), "nucleus")
    self.assertEqual(ols_utils.clean_scalar_text(42), "42")
    for non_scalar in (None, True, False, {}, [], "   "):
      self.assertEqual(ols_utils.clean_scalar_text(non_scalar), "")

    self.assertEqual(
        ols_utils.clean_text_list([None, True, "  ", {"a": 1}, ["x"], "alpha", 7]),
        ["alpha", "7"],
    )
    self.assertEqual(ols_utils.clean_text_list(" solo "), ["solo"])
    self.assertEqual(ols_utils.clean_text_list(False), [])

    self.assertEqual(
        ols_utils.first_scalar_text([None, False, "   ", {}, "  first  ", "second"]),
        "first",
    )
    self.assertEqual(ols_utils.first_scalar_text([None, True, []]), "")
    self.assertEqual(ols_utils.first_scalar_text(99), "99")

    self.assertEqual(
        ols_utils.canonical_node_id("http://purl.obolibrary.org/obo/GO_0005634"),
        "GO:0005634",
    )
    self.assertIsNone(ols_utils.canonical_node_id("   "))
    self.assertIsNone(ols_utils.canonical_node_id(123))  # type: ignore[arg-type]
    self.assertEqual(
        ols_utils.canonical_node_id({"obo_id": "  GO:0005634  ", "short_form": "X_1"}),
        "GO:0005634",
    )
    self.assertEqual(
        ols_utils.canonical_node_id({"short_form": "doid_9351"}),
        "DOID:9351",
    )
    self.assertEqual(
        ols_utils.canonical_node_id({
            "short_form": "123_invalid",
            "iri": "http://purl.obolibrary.org/obo/GO_0006915",
        }),
        "GO:0006915",
    )
    self.assertEqual(
        ols_utils.canonical_node_id({
            "obo_id": ["not-str"],
            "short_form": "GO_   ",
            "iri": "   ",
            "id": "http://example.org/terms#custom_node",
        }),
        "CUSTOM:node",
    )
    self.assertIsNone(
        ols_utils.canonical_node_id({"obo_id": "", "short_form": "bad", "iri": None})
    )

if __name__ == "__main__":
  unittest.main()
