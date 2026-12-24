import base64
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import gzip
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from yunxiao_cli import main
from yunxiao_core import diagnostic_sources as sources
from yunxiao_core.settings import settings


START = "2026-12-22T09:00:00+08:00"
END = "2026-12-22T09:10:00+08:00"
WINDOW = ("--start", START, "--end", END)
TRACE = ("--trace-id", "demo-13")
SECRET = "synthetic-never-output"
SENSITIVE = "fake-private-body"


class TroubleshootTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.config_file = self.tmp / "config.json"
        stack.enter_context(patch.dict(os.environ, {"YUNXIAO_CONFIG_PATH": str(self.config_file)}, clear=True))
        self.profile = {
            "uat": {
                "kubernetes": {"context": "example-uat", "namespace": "uat", "adminUrl": "https://k8s.example.org"},
                "langfuse": {"url": "https://uat.example.org", "environment": "uat", "apiVersion": 1,
                             "publicKey": "pk-example"},
            },
            "production": {
                "kubernetes": {"context": "example-prod", "namespace": "prod"},
                "elasticsearch": {"url": "https://es.example.org:9200", "index": "prod-*",
                                  "fields": {"requestId": "syntra.request_id.keyword", "env": "cluster.keyword"},
                                  "environment": "prod"},
                "langfuse": {"url": "https://lf.example.org", "environment": "prod", "projectId": "proj-demo"}
            },
        }
        self.save_config()
        stack.callback(settings.cache_clear)
        self.vault = {}
        self.credential = stack.enter_context(patch("yunxiao_core.credential_store._access", side_effect=self.store))
        self.opener = stack.enter_context(patch.object(sources, "build_opener"))
        self.http = self.opener.return_value.open
        self.kubectl = stack.enter_context(patch.object(sources.subprocess, "run"))
        stack.enter_context(patch("sys.stdin.isatty", return_value=True))
        stack.enter_context(patch("getpass.getpass", return_value=SECRET))

    def save_config(self):
        self.config_file.write_text(json.dumps({"gitlabHost": "git.example.org", "troubleshooting": self.profile}))
        settings.cache_clear()

    def store(self, action, data, service):
        if action == "write":
            self.vault[service] = data
        if action == "delete":
            self.vault.pop(service, None)
        if action == "read":
            if service not in self.vault:
                raise RuntimeError(SENSITIVE)
            return self.vault[service]

    def cli(self, *args, env="uat", code=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = main(["troubleshoot", "--env", env, *map(str, args)])
        for text in (stdout.getvalue(), stderr.getvalue()):
            self.assertNotIn(SECRET, text)
            self.assertNotIn(SENSITIVE, text)
        self.assertEqual(result, code, (stdout.getvalue(), stderr.getvalue()))
        return json.loads(stdout.getvalue()) if stdout.getvalue() else stderr.getvalue()

    def respond(self, *payloads):
        self.http.side_effect = [io.BytesIO(json.dumps(p).encode()) for p in payloads]

    def setup_api(self, service, env):
        self.respond({"_shards": {"successful": 1}, "hits": {}} if service == "elasticsearch" else
                     {"data": [{"id": "proj-demo"}]})
        self.assertEqual(self.cli("--configure", service, env=env)["status"], "saved")
        self.http.reset_mock()

    def test_downloaded_logs_and_trace_are_scoped_and_sorted_without_network(self):
        self.config_file.unlink()
        archive = self.tmp / "download.zip"
        with ZipFile(archive, "w") as z:
            z.writestr("../no-extract.log", "\n".join([
                "2026-12-22T01:00:04.050240567Z ERROR status=504 trace_id=demo-13 latency_ms=4050 "
                f"env=uat user_id={SENSITIVE} Authorization=Bearer {SECRET}",
                json.dumps({"syntra": {"ts": START, "trace_id": "demo-13", "request_id": "req-1", "env": "uat",
                                       "event": "request.in", "req_body": SENSITIVE, "query": SECRET}}),
                "2026-12-22T01:00:03Z ERROR env=production trace_id=demo-13 status=401",
                "2026-12-22T01:00:00Z ERROR env=uat trace_id=demo-130 status=500",
                f"{END} WARN trace_id=demo-13 env=uat",
            ]))
        trace = self.tmp / "trace.json"
        trace.write_text(json.dumps({"id": "demo-13", "environment": "uat", "observations": [
            {"name": "engine.call", "level": "ERROR", "startTime": "2026-12-22T01:00:01.1Z",
             "endTime": "2026-12-22T01:00:04.1Z", "input": SECRET, "output": SENSITIVE,
             "id": "span-1", "parentObservationId": "parent", "statusMessage": "ReadTimeout: " + SENSITIVE}
        ]}, indent=2))
        out = self.cli("--log", archive, "--log", trace, *WINDOW, *TRACE)
        self.assertEqual(out["matched"], 3)
        self.assertEqual(out["status"], "matched")
        self.assertEqual([e["ref"] for e in out["timeline"]], ["1/L2", "#1", "1/L1"])
        self.assertEqual(out["firstObservedAnomaly"]["errorType"], "ReadTimeout")
        self.assertEqual(out["firstObservedAnomaly"]["durationMs"], 3000)
        self.assertEqual(out["firstObservedAnomaly"]["endTime"], "2026-12-22T01:00:04.100000Z")
        self.assertEqual(out["slowest"]["status"], 504)
        self.assertEqual(out["slowest"]["time"], "2026-12-22T01:00:04.050240Z")
        self.assertEqual(out["timeline"][0]["requestId"], "req-1")
        self.assertEqual(out["sources"][0]["counts"]["otherEnvironment"], 1)
        self.assertFalse((self.tmp.parent / "no-extract.log").exists())
        self.opener.assert_not_called()
        self.credential.assert_not_called()
        self.kubectl.assert_not_called()

    def test_gzip_thread_filter_truncation_and_later_error(self):
        log = self.tmp / "test.log.gz"
        with gzip.open(log, "wt") as stream:
            for i in (4, 3, 2, 1):
                stream.write(json.dumps({"cf": {"deerflow.thread.id": "t1", "deerflow": {"run": {"id": "r1"}},
                                                 "ts": f"2026-12-22 09:00:0{i}", "level": "ERROR" if i == 4 else "INFO",
                                                 "commit": "a" * 40, "msg": SENSITIVE}}) + "\n")
        out = self.cli("--log", log, "--thread-id", "t1", "--log-zone", "+08:00", *WINDOW, "--limit", 1)
        self.assertEqual(out["matched"], 4)
        self.assertEqual(out["timelineOmitted"], 3)
        self.assertEqual(out["firstObservedAnomaly"]["ref"], "L1")
        self.assertEqual(out["timeline"][0]["runId"], "r1")
        self.assertEqual(out["timeline"][0]["ref"], "L4")
        self.assertEqual(out["timeline"][0]["commit"], "a" * 40)
        self.assertEqual(out["sources"][0]["counts"]["noEnvironmentTag"], 4)
        out = self.cli("--log", log, "--run-id", "r1", *WINDOW)
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["matched"], 0)

    def test_unavailable_partial_and_no_hits_are_different(self):
        log = self.tmp / "sample.log"
        log.write_text(f"{START} INFO request_id=other\n")
        self.assertEqual(self.cli("--log", log, "--request-id", "req")["status"], "no_matches")
        self.assertEqual(self.cli("--log", self.tmp / SECRET, code=1)["status"], "unavailable")
        out = self.cli("--log", log, "--log", self.tmp / SECRET)
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["matched"], 1)
        with patch("yunxiao_core.diagnostic_logs.MAX_LINE", 80):
            log.write_text("{" + SENSITIVE + "\n" + "X" * 81 + "\n" + f"{START} INFO request_id=req\n")
            out = self.cli("--log", log)
            self.assertEqual(out["status"], "partial")
            self.assertEqual(out["timeline"][0]["ref"], "L3")

    def test_invalid_or_missing_scope_is_rejected_before_access(self):
        for args in (("--pod", "api"), ("--es", *WINDOW), ("--pod=-n", *WINDOW),
                     ("--es", "--request-id", "*", *WINDOW), ("--langfuse", "--request-id", "req", *WINDOW),
                     ("--pod", "api", "--start", END, "--end", START),
                     ("--pod", "api", "--start", START, "--end", "2026-12-25T00:00:00Z"),
                     ("--es", *TRACE, "--start", "2026-12-22 09:00:00", "--end", END)):
            self.cli(*args, code=1)
        self.cli("--sources", env="staging", code=1)
        out = self.cli("--pod", "api", *WINDOW, env="test", code=1)
        self.assertEqual(out["status"], "unavailable")
        self.credential.assert_not_called()
        self.kubectl.assert_not_called()
        self.opener.assert_not_called()

    def test_kubernetes_only_selected_context_and_container_no_stderr(self):
        self.kubectl.side_effect = [
            subprocess.CompletedProcess([], 0, f"{START} INFO request_id=r\n{END} ERROR request_id=r".encode(), b""),
            subprocess.CompletedProcess([], 1, b"", SECRET.encode()),
        ]
        out = self.cli("--pod", "api-01", "--pod", "api-02", "--container", "app", "--previous", *WINDOW)
        self.assertEqual((out["status"], out["matched"]), ("partial", 1))
        self.assertEqual(out["timeline"][0]["source"], "previous/api-01")
        self.assertEqual(self.kubectl.call_count, 2)
        for call in self.kubectl.call_args_list:
            cmd = call.args[0]
            self.assertEqual(cmd[0:3], ["kubectl", "--context=example-uat", "--namespace=uat"])
            for part in ("logs", "--container=app", "--previous", "--since-time=2026-12-22T01:00:00Z",
                         "--timestamps=true", "--limit-bytes=8388608"):
                self.assertIn(part, cmd)
            self.assertFalse(call.kwargs.get("shell"))
        self.credential.assert_not_called()

    def test_production_defaults_to_es_without_cluster_access(self):
        self.profile["production"]["kubernetes"] = {"adminUrl": "https://dashboard.example.org"}
        self.save_config()
        self.setup_api("elasticsearch", "production")
        self.respond({"hits": {"hits": []}}, {"hits": {"hits": []}})
        for env, option, value in (("prod", "--request-id", "req-13"), ("生产", "--app", "api")):
            out = self.cli(option, value, *WINDOW, env=env)
            self.assertEqual(out["status"], "no_matches")
            self.assertEqual([s["source"] for s in out["sources"]], ["elasticsearch"])
            self.assertEqual(self.http.call_args.args[0].full_url, "https://es.example.org:9200/prod-*/_search")
        self.assertEqual(self.http.call_count, 2)
        self.kubectl.assert_not_called()

    def test_missing_production_es_never_falls_back_to_dashboard_or_other_environment(self):
        self.profile["production"] = {"kubernetes": {"adminUrl": "https://dashboard.example.org"}}
        self.save_config()
        cfg = self.cli("--sources", env="prod")
        self.assertEqual(cfg["defaultSource"], "elasticsearch")
        self.assertNotIn("elasticsearch", cfg)
        self.assertEqual(cfg["kubernetes"], self.profile["production"]["kubernetes"])
        out = self.cli(*TRACE, *WINDOW, env="production", code=1)
        self.assertEqual(out["status"], "unavailable")
        self.assertIn("troubleshooting.production.elasticsearch", out["sources"][0]["error"])
        self.cli(*TRACE, *WINDOW, env="uat", code=1)
        self.cli(*TRACE, env="production", code=1)
        self.cli(*WINDOW, env="production", code=1)
        self.credential.assert_not_called()
        self.opener.assert_not_called()
        self.kubectl.assert_not_called()

    def test_production_explicit_log_stays_offline_and_combined_query_reads_es_first(self):
        log = self.tmp / "download.log"
        log.write_text(f"{START} INFO env=prod request_id=req-13\n")
        args = ("--log", log, "--request-id", "req-13", *WINDOW)
        offline = self.cli(*args, env="prod")
        self.assertEqual(offline["matched"], 1)
        self.credential.assert_not_called()
        self.opener.assert_not_called()
        self.setup_api("elasticsearch", "prod")
        self.http.side_effect = HTTPError("https://es.example.org", 403, SECRET, {}, None)
        combined = self.cli(*args, "--es", env="prod")
        self.assertEqual([s["source"] for s in combined["sources"]], ["elasticsearch", "log1"])
        self.assertEqual(combined["status"], "partial")
        self.assertEqual(combined["matched"], 1)
        self.kubectl.assert_not_called()

    def test_production_es_exact_match_truncation_and_environment_filter(self):
        self.setup_api("elasticsearch", "prod")
        self.respond({"hits": {"total": {"value": 502, "relation": "gte"}, "hits": [
            {"_id": "doc-1", "_source": {"@timestamp": START, "cluster": "prod", "syntra": {
                "request_id": "req-13", "event": "request.out", "status": 503,
                "trace_id": "demo-13", "headers": SENSITIVE, "resp_body": SENSITIVE}}},
            {"_id": "doc-2", "_source": {"@timestamp": START, "cluster": "uat",
                                         "syntra": {"request_id": "req-13"}}},
        ]}})
        out = self.cli("--es", "--request-id", "req-13", *WINDOW, env="production")
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["matched"], 1)
        self.assertEqual(out["timeline"][0]["ref"], "doc-1")
        self.assertEqual(out["timeline"][0]["traceId"], "demo-13")
        self.assertEqual(out["sources"][0]["counts"]["otherEnvironment"], 1)
        req = self.http.call_args.args[0]
        self.assertEqual(req.full_url, "https://es.example.org:9200/prod-*/_search")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Authorization"), "ApiKey " + SECRET)
        self.assertNotIn("Authorization", req.headers)
        body = json.loads(req.data)
        self.assertEqual(body["query"]["bool"]["filter"], [
            {"range": {"@timestamp": {"gte": "2026-12-22T01:00:00Z", "lt": "2026-12-22T01:10:00Z"}}},
            {"term": {"syntra.request_id.keyword": "req-13"}}, {"term": {"cluster.keyword": "prod"}}])
        self.assertEqual(body["size"], 500)

    def test_langfuse_v2_follows_empty_page_without_exposing_io(self):
        self.setup_api("langfuse", "prod")
        row = {"traceId": "demo-13", "startTime": START, "environment": "prod", "id": "obs-01",
               "level": "ERROR", "name": "model.call", "type": "GENERATION", "output": SENSITIVE}
        self.respond({"data": [], "meta": {"cursor": "cursor+1"}},
                     {"data": [row, dict(row, environment="uat")], "meta": {"cursor": None}})
        out = self.cli("--langfuse", *TRACE, *WINDOW, env="production")
        self.assertEqual(out["matched"], 1)
        self.assertEqual(out["timeline"][0]["ref"], "obs-01")
        self.assertEqual(self.http.call_count, 2)
        req = self.http.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.get_header("Langfuse-project-id"), "proj-demo")
        self.assertEqual(req.get_header("Authorization"), "Bearer " + SECRET)
        url = urlsplit(req.full_url)
        self.assertEqual(url.path, "/api/public/v2/observations")
        self.assertEqual(parse_qs(url.query), {
            "traceId": ["demo-13"], "environment": ["prod"], "fields": ["core,basic"], "limit": ["100"],
            "fromStartTime": ["2026-12-22T01:00:00Z"], "toStartTime": ["2026-12-22T01:10:00Z"],
            "cursor": ["cursor+1"]})

    def test_self_hosted_v3_scoped_credentials_and_pagination(self):
        self.setup_api("langfuse", "uat")
        row = {"traceId": "demo-13", "startTime": START, "environment": "uat", "id": "obs-01",
               "level": "ERROR", "type": "SPAN", "input": SENSITIVE, "output": SENSITIVE}
        self.respond({"data": [row], "meta": {"totalPages": 2}}, {"data": [], "meta": {"totalPages": 2}})
        self.assertEqual(self.cli("--langfuse", *TRACE, *WINDOW)["matched"], 1)
        self.assertEqual(self.http.call_count, 2)
        req = self.http.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.get_header("Authorization"),
                         "Basic " + base64.b64encode(("pk-example:" + SECRET).encode()).decode())
        self.assertEqual(urlsplit(req.full_url).path, "/api/public/observations")
        self.assertEqual(parse_qs(urlsplit(req.full_url).query)["page"], ["2"])
        self.http.reset_mock()
        self.cli("--langfuse", *TRACE, *WINDOW, env="production", code=1)
        self.http.assert_not_called()

    def test_no_secrets_in_routes_no_redirect_or_credential_reuse_after_change(self):
        self.profile["uat"]["langfuse"]["secretKey"] = SENSITIVE
        self.save_config()
        out = self.cli("--sources")
        self.assertEqual(out["kubernetes"]["adminUrl"], "https://k8s.example.org")
        self.assertEqual(out["langfuse"], {"url": "https://uat.example.org"})
        self.credential.assert_not_called()
        self.http.assert_not_called()
        self.setup_api("elasticsearch", "production")
        before = dict(self.vault)
        self.http.side_effect = HTTPError("https://untrusted.example.org", 302, SECRET, {}, None)
        self.cli("--configure", "elasticsearch", env="prod", code=1)
        self.assertEqual(before, self.vault)
        self.assertIsNone(self.opener.call_args.args[0].redirect_request(None, None, 302, "", {}, "other"))
        self.http.reset_mock()
        self.profile["production"]["elasticsearch"]["url"] = "https://changed.example.org"
        self.save_config()
        self.cli("--es", *TRACE, *WINDOW, env="prod", code=1)
        self.http.assert_not_called()
        self.cli("--clear", "elasticsearch", env="prod")
        self.assertEqual(self.vault, {})

    def test_unsafe_routes_bad_permissions_and_credential_echo(self):
        cfg = self.profile["production"]["elasticsearch"]
        for root in ("http://es.example.org", f"https://user:{SECRET}@es.example.org",
                     "https://es.example.org/../admin", "https://es.example.org?arg=test"):
            cfg["url"] = root
            self.save_config()
            self.cli("--configure", "elasticsearch", env="prod", code=1)
        cfg["url"] = "https://es.example.org"
        cfg["index"] = "*"
        self.save_config()
        self.cli("--configure", "elasticsearch", env="prod", code=1)
        self.http.assert_not_called()
        self.credential.assert_not_called()
        self.setup_api("langfuse", "uat")
        self.respond({"data": [], "meta": {}, "debug": SECRET})
        self.cli("--langfuse", *TRACE, *WINDOW, code=1)
        self.http.side_effect = HTTPError("https://example.org", 403, SECRET, {}, None)
        out = self.cli("--langfuse", *TRACE, *WINDOW, code=1)
        self.assertIn("403", out["sources"][0]["error"])

    def test_kibana_csv_and_cri_json_payload(self):
        csv_file = self.tmp / "discover.csv"
        csv_file.write_text("\ufeff@timestamp,service.environment,syntra.request_id,syntra.status,"
                            "cf.deerflow.run.id,syntra.msg\n"
                            f'{START},prod,r13,504,run3,"{SENSITIVE}"\n'
                            f'{START},uat,r13,403,run3,"{SENSITIVE}"\n')
        log = self.tmp / "api.log"
        raw = json.dumps({"request_id": "r13", "trace_id": "demo-13", "msg": SENSITIVE})
        log.write_text(f"{START} stderr F {raw}\n" + json.dumps({"@timestamp": START, "message": raw}) + "\n")
        out = self.cli("--request-id", "r13", "--log", csv_file, "--log", log, *WINDOW, env="prod")
        self.assertEqual(out["matched"], 3)
        self.assertEqual(out["timeline"][0]["runId"], "run3")
        self.assertEqual(out["timeline"][0]["status"], 504)
        self.assertEqual(out["timeline"][2]["traceId"], "demo-13")

    def test_text_logger_request_id_and_local_timezone(self):
        log = self.tmp / "syntra.log"
        log.write_text("2026-12-22 09:00:01,125 [INFO] syntra.request [r13]: request.in\n"
                       "2026-12-22 09:00:02,000 [ERROR] syntra.request [r130]: request.out status=500\n")
        out = self.cli("--log", log, "--request-id", "r13", "--log-zone", "+08:00", *WINDOW)
        self.assertEqual(out["matched"], 1)
        self.assertEqual(out["timeline"][0]["event"], "request.in")
        self.assertEqual(out["timeline"][0]["time"], "2026-12-22T01:00:01.125000Z")

    def test_conflicting_environment_tags_are_never_merged(self):
        self.setup_api("elasticsearch", "prod")
        self.respond({"hits": {"hits": [{"_source": {"cluster": "prod", "environment": "uat",
                                                       "@timestamp": START, "trace_id": "demo-13"}}]}})
        trace = self.tmp / "trace.json"
        trace.write_text(json.dumps({"id": "demo-13", "environment": "uat", "observations": [
            {"environment": "prod", "level": "ERROR", "startTime": START, "id": "wrong"}]}))
        out = self.cli("--es", "--log", trace, *WINDOW, *TRACE, env="production")
        self.assertEqual([r["counts"]["otherEnvironment"] for r in out["sources"]], [1, 1])
        self.assertEqual(out["timeline"], [])

    def test_keep_previous_page_after_fetch_error_and_label_partial(self):
        self.setup_api("langfuse", "prod")
        data = {"data": [{"id": "obs-2", "sessionId": "s1", "environment": "prod",
                          "traceId": "demo-13", "startTime": START}], "meta": {"cursor": "next"}}
        self.http.side_effect = [io.BytesIO(json.dumps(data).encode()), OSError(SENSITIVE)]
        out = self.cli("--langfuse", "--session-id", "s1", *WINDOW, env="prod")
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["timeline"][0]["ref"], "obs-2")
        self.assertIn("error", out["sources"][0])


class PackagedTroubleshootTests(unittest.TestCase):
    def test_workshop_contains_current_readers_and_runs_offline(self):
        from yunxiao_core.integrity import inspect_build
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp, ZipFile(root / "docs/workshop/DevAssist-workshop.zip") as kit:
            kit.extractall(tmp)
            bundle = Path(tmp) / "DevAssist-workshop/plugins/devassist"
            for name in ("yunxiao_core/troubleshoot.py", "yunxiao_core/diagnostic_logs.py",
                         "yunxiao_core/diagnostic_sources.py", "skills/troubleshoot/SKILL.md",
                         "skills/troubleshoot/references/sources.md", "yunxiao_core/credential_store.py"):
                self.assertEqual((bundle / name).read_bytes(), (root / name).read_bytes(), name)
            build = inspect_build(bundle)
            self.assertEqual(build["status"], "valid")
            self.assertTrue({"troubleshoot", "task-usage"}.issubset(build["commands"]))
            self.assertTrue((bundle / "skills/task-usage/SKILL.md").is_file())
            log = Path(tmp) / "admin.log"
            log.write_text(f"{START} ERROR env=uat request_id=r-1 status=504\n")
            result = subprocess.run([sys.executable, "-B", str(bundle / "yunxiao_cli.py"), "troubleshoot",
                                     "--env", "uat", "--request-id", "r-1", "--log", str(log)],
                                    cwd=tmp, text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(result.stdout)["firstObservedAnomaly"]["status"], 504)
