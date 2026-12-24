import io
import json
import os
import subprocess
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.client import HTTPConnection
from unittest.mock import patch
from wsgiref.simple_server import make_server, WSGIRequestHandler
import plistlib

import usage_server as server
from hooks import usage as hook
from scripts import configure_token, install
from tests.test_task_usage import ALPHA, start, tokens, done, record
from yunxiao_core import credential_store, task_usage as usage, usage_upload as sync, usage_worker, usage_service, usage_schedule, usage_outbox
from yunxiao_cli import main


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.session = "private-thread"
        self.db_path = self.home / "team.db"
        self.db = sqlite3.connect(server.initialize(self.db_path))
        self.addCleanup(self.db.close)
        with self.db:
            self.key = server.issue(self.db, "org:demo", "alice")
            self.second = server.issue(self.db, "org:demo", "bob")
        self.http = make_server("127.0.0.1", 0, server.create_app(self.db_path), handler_class=Quiet)
        self.endpoint = f"http://127.0.0.1:{self.http.server_port}"
        thread = threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.http.shutdown)
        self.vault = {}
        who = patch("yunxiao_core.connection.cli_json", return_value={
            "id": "yx-1", "name": "private name", "email": "private@example.test"})
        self.who = who.start()
        self.addCleanup(who.stop)
        for p in (patch.dict(os.environ, CODEX_HOME=tmp.name, CODEX_THREAD_ID=self.session),
                  patch.object(usage_service, "SERVICE_URL", ""),
                  patch.object(usage, "cli_json", return_value=[{"id": "demo", "name": "示例团队"}]),
                  patch.object(credential_store, "credential", side_effect=self.credential),
                  patch.object(sync, "_now", return_value=10000)):
            p.start()
            self.addCleanup(p.stop)
        (self.home / "sessions").mkdir()

    def credential(self, action, data=b"", *, service):
        self.assertEqual(service, "usage")
        if action == "write":
            self.vault[service] = data
        elif action == "delete":
            self.vault.pop(service, None)
        else:
            return self.vault[service]

    def enable(self, token=None):
        token = token or self.key
        sync.enable(sync.verify(self.endpoint, token), token)

    def write(self, *records):
        path = usage.home() / "sessions" / f"rollout-test-{usage.current_session()}.jsonl"
        with path.open("a") as f:
            for record in records:
                f.write(json.dumps(record) + "\n")

    def work(self, tid="private-turn", org="demo", at=100):
        self.write(*start(tid, at), tokens(1))
        usage.start(ALPHA, org, "")
        self.write(done(tid))
        usage.sync_hook(usage.current_session())

    def test_default_is_off_and_local_reporting_never_uploads(self):
        with patch.object(sync, "_request", side_effect=AssertionError):
            self.work()
            self.assertFalse(sync.upload()["enabled"])
            self.assertEqual(usage.report()["items"][0]["turnCount"], 1)
            self.assertFalse(self.vault)
        self.enable()
        self.assertEqual(sync.upload()["sent"], 0)

    def shared_service(self, limit=10):
        with self.db:
            server.set_enrollment(self.db, "org:demo", limit)
        url = patch.object(usage_service, "SERVICE_URL", self.endpoint)
        url.start()
        self.addCleanup(url.stop)

    def test_standard_github_install_requires_no_usage_input_or_connection(self):
        for endpoint in ("", self.endpoint):
            output = io.StringIO()
            with patch.object(usage_service, "SERVICE_URL", endpoint), \
                    patch.object(install, "dependencies"), patch.object(install, "configured", return_value=True), \
                    patch.object(install, "install", return_value="0.15.0"), redirect_stdout(output), \
                    patch("builtins.input", side_effect=AssertionError), \
                    patch("getpass.getpass", side_effect=AssertionError), \
                    patch.object(sync, "_request", side_effect=AssertionError):
                self.assertEqual(install.main([]), 0)
                self.assertEqual(install.main(["--check"]), 0)
            notice = output.getvalue()
            for text in ("云效用户 ID", "组织名称", "设备 ID", "编号和标题", "不会自动登记云效工时",
                         "按 Agent 和模型汇总", "Antigravity（agy）", "task-usage run",
                         "$devassist:task-usage", "只查团队上传状态，不补传",
                         "$devassist:troubleshoot", "生产优先查 Elasticsearch", "无需安装 kubectl"):
                self.assertEqual(notice.count(text), 2)
            if endpoint:
                self.assertIn(endpoint, notice)
                self.assertIn("获准且开启上传", notice)
                self.assertNotIn("未配置统一上报地址", notice)
            else:
                self.assertIn("新安装默认只在本机统计", notice)
                self.assertIn("已有手动上传设置保持不变", notice)
            self.assertFalse(usage._database().exists())
            self.assertFalse(self.vault)
        conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=3)
        try:
            conn.request("GET", "/install/org:demo/DevAssist.zip")
            self.assertEqual(conn.getresponse().status, 404)
        finally:
            conn.close()

    def test_first_work_and_hook_register_only_after_scope_matches(self):
        self.shared_service()
        with patch.dict(os.environ, CODEX_THREAD_ID="other"):
            self.work(org="unrelated")
        with patch.object(sync, "_request", wraps=sync._request) as request:
            sync.upload(automatic=True)
            request.assert_called_once_with(self.endpoint)
        self.assertFalse(self.vault)
        self.work()
        self.assertEqual(sync.status()["registration"], "checking")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM members").fetchone()[0], 2)
        with patch("sys.stdin", io.StringIO(json.dumps({"hook_event_name": "Stop", "session_id": self.session}))), \
                patch.object(hook.subprocess, "Popen") as spawn:
            hook.main()
            args = spawn.call_args.args[0]
        with patch.object(sys, "argv", args[-3:]), patch.object(hook.time, "sleep"):
            hook.main()
        self.assertEqual(sync.status()["registration"], "registered")
        self.assertEqual(sync.status()["confirmed"], 1)
        saved_row, = list(server.report(self.db, "org:demo", True))
        self.assertTrue(saved_row["member"].startswith("device-"))
        self.assertEqual(saved_row["tokens"]["totalTokens"], 100)
        saved = self.vault["usage"]
        self.assertNotIn(json.loads(saved)["token"].encode(), self.db_path.read_bytes())
        self.assertNotIn(json.loads(saved)["token"].encode(), usage._database().read_bytes())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["task-usage", "disable-sync"]), 0)
        self.work("next-local")
        with patch.object(sync, "_request", side_effect=AssertionError):
            sync.upload()
        self.assertFalse(self.vault)
        self.assertFalse(sync.status()["enabled"])

    def test_user_preference_and_manual_endpoint_survive_upgrades(self):
        sync.disable()
        self.shared_service()
        self.work()
        self.assertFalse(self.vault)
        self.assertFalse(sync.status()["enabled"])
        self.enable()
        self.work("recent")
        saved = self.vault["usage"]
        with patch.object(usage_service, "SERVICE_URL", "https://elsewhere.example"):
            self.assertEqual(sync.upload()["sent"], 1)
        self.assertEqual(saved, self.vault["usage"])

    def test_discovery_offline_and_invalid_registration_do_not_drop_first_turn(self):
        self.shared_service()
        self.work()
        with patch.object(sync, "_request", side_effect=RuntimeError("offline")), self.assertRaises(RuntimeError):
            sync.upload()
        self.assertEqual(sync.status()["registration"], "checking")
        self.assertFalse(self.vault)
        direct = sync._request
        def wrong(*args, **kwargs):
            return {"scope":"org:other", "member":"wrong"} if kwargs.get("enroll") else direct(*args, **kwargs)
        with patch.object(sync, "_request", side_effect=wrong) as request:
            with self.assertRaisesRegex(RuntimeError, "登记回执"):
                sync.upload()
            self.assertEqual(request.call_count, 2)
            self.assertEqual(request.call_args.args[2], {"scope": "org:demo"})
        self.assertEqual(sync.status()["pending"], 1)
        self.assertEqual(list(server.report(self.db, "org:demo")), [])
        self.assertEqual(sync.upload()["sent"], 1)

    def test_shared_service_distinct_devices_limit_and_revocation(self):
        with self.db:
            server.set_enrollment(self.db, "org:demo", 1)
        scope = {"scope": "org:demo"}
        first, second = server.secrets.token_urlsafe(32), server.secrets.token_urlsafe(32)
        def register(key):
            return sync._request(self.endpoint, key, scope, enroll=True)
        identity = register(first)
        self.assertEqual(register(first), identity)
        with self.assertRaisesRegex(RuntimeError, "409"):
            register(second)
        with self.db:
            self.assertTrue(server.revoke(self.db, "org:demo", identity["member"]))
        with self.assertRaisesRegex(RuntimeError, "403"):
            register(first)
        other = register(second)
        self.assertNotEqual(other, identity)
        with self.db:
            server.set_enrollment(self.db, "org:demo", 0)
        self.assertEqual(sync.verify(self.endpoint, second)["member"], other["member"])
        with self.assertRaisesRegex(RuntimeError, "403"):
            register(server.secrets.token_urlsafe(32))

    def test_offline_discovery_captures_final_event_before_log_disappears(self):
        self.shared_service()
        self.write(*start(), tokens(1))
        usage.start(ALPHA, "demo", "")
        self.write(done())
        with patch.object(sync, "_request", side_effect=RuntimeError("offline")), self.assertRaises(RuntimeError):
            sync.upload(automatic=True, reconcile=True, scheduled=True)
        next((self.home/"sessions").glob("*.jsonl")).unlink()
        with patch.object(sync, "_now", return_value=71000):
            sync.upload(automatic=True, reconcile=True, scheduled=True)
        self.assertEqual(sync.status()["confirmed"], 1)
        self.assertEqual(sync.status()["unsyncedSessions"], 1)
        self.assertEqual(list(server.report(self.db, "org:demo"))[0]["totalTokens"], 100)

    def test_next_workflow_command_reconciles_without_trusted_hooks(self):
        self.shared_service(limit=3)
        self.write(*start("prior"), tokens(1))
        usage.start(ALPHA, "demo", "")
        self.write(done("prior"))
        self.assertEqual(sync.status()["pending"], 0)
        with patch.dict(os.environ, CODEX_THREAD_ID="next-chat"):
            self.write(*start("next"))
            with patch.object(usage_worker.subprocess, "Popen") as spawn, \
                    patch("yunxiao_core.desktop_auth.setting", return_value=""), \
                    patch("yunxiao_core.workitem_context.WorkitemGraph.resolve_item", return_value=ALPHA), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(main(["task-usage", "status"]), 0)
                self.assertEqual(main(["task-usage", "sync-status"]), 0)
                spawn.assert_not_called()
                self.assertEqual(main(["task-usage", "start", "DEMO-1", "--organization-id", "demo"]), 0)
                self.assertEqual(spawn.call_args.args[0][-1], "checkpoint")
            usage_worker.checkpoint(False)
        self.assertEqual(list(server.report(self.db, "org:demo"))[0]["turnCount"], 1)

    def test_team_closeout_handles_a_late_completion_without_another_prompt(self):
        self.shared_service(limit=1)
        self.write(*start(), tokens(1))
        usage.start(ALPHA, "demo", "")
        with patch.object(usage_worker.subprocess, "Popen") as spawn, redirect_stdout(io.StringIO()):
            self.assertEqual(main(["task-usage", "stop", "--after-turn"]), 0)
            self.assertEqual(spawn.call_args.args[0][-1], "finish")

        def delayed_end(delay):
            if delay == 16:
                self.write(done(), *start("private-next"), tokens(5, 4), done("private-next"))

        with patch.object(usage_worker.time, "sleep", side_effect=delayed_end) as pause:
            usage_worker.checkpoint(True)
        self.assertEqual(pause.call_count, 4)
        summary, = list(server.report(self.db, "org:demo"))
        self.assertEqual((summary["turnCount"], summary["totalTokens"]), (1, 100))
        self.assertEqual(sync.status()["pending"], 0)

    def test_real_loopback_only_new_scope_and_allowlisted_measurements(self):
        self.enable()
        self.work("pre-consent", at=1)
        self.work()
        with patch.dict(os.environ, CODEX_THREAD_ID="other"):
            self.work(org="different")
        with patch.object(sync, "_request", side_effect=AssertionError):
            self.assertEqual(sync.status()["pending"], 1)
            self.assertEqual(len(usage.report()["items"]), 2)
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["task-usage", "sync"]), 0)
        self.assertEqual(json.loads(output.getvalue())["sent"], 1)
        self.assertNotIn(self.key, output.getvalue())
        self.assertEqual(sync.status()["pending"], 0)
        saved, = list(server.report(self.db, "org:demo", True))
        self.assertEqual((saved["member"], saved["durationMs"], saved["models"]), ("alice", 2100, ["model-a"]))
        self.assertEqual(saved["number"], ALPHA["serialNumber"])
        self.assertEqual(saved["title"], ALPHA["subject"])
        self.assertEqual((saved["yunxiaoUserId"], saved["organizationName"]), ("yx-1", "示例团队"))
        self.assertRegex(saved["deviceId"], "^device-[0-9a-f]{24}$")
        for private in ("private-thread", "private-turn", "private name", "private@example.test",
                        "do not keep", "/private/path"):
            self.assertNotIn(private, json.dumps(saved, ensure_ascii=False))
        for path in (self.db_path, usage._database()):
            self.assertNotIn(self.key.encode(), path.read_bytes())
        self.assertEqual(list(server.report(self.db, "org:different")), [])

    def test_lost_ack_redelivers_once_and_failure_has_backoff(self):
        self.enable()
        self.work()
        request = sync._request

        def dropped(*args):
            request(*args)
            return {"accepted": []}

        with patch.object(sync, "_request", side_effect=dropped):
            with self.assertRaises(RuntimeError):
                sync.upload()
        self.assertEqual(sync.status()["pending"], 1)
        self.assertTrue(sync.status()["lastError"])
        with patch.object(sync, "_request", side_effect=AssertionError):
            sync.upload(automatic=True)
        self.assertEqual(sync.upload()["sent"], 1)
        self.assertIsNone(sync.status()["lastError"])
        row, = list(server.report(self.db, "org:demo"))
        self.assertEqual((row["turnCount"], row["totalTokens"]), (1, 100))

    def test_agent_upload_after_receipt_loss_balances_every_view(self):
        from tests.test_agent_usage import command, pi
        self.enable()
        self.write(*start(), tokens(1))
        usage.start(ALPHA, "demo", "")
        self.write(command("pi", "private-cli", pi(), pi()),
                   record("model_reroute", turn_id="first", to_model="shared"), tokens(2),
                   command("agy", "private-cli-2", {"conversation_id": "secret-conversation",
                       "usage": {"total_tokens": 60}}, args="--output-format json --model shared"), done())
        with patch.object(usage_outbox, "acknowledge", return_value=0):
            sync.upload()
        self.assertEqual(sync.status()["pending"], 3)
        self.assertEqual(sync.upload()["sent"], 3)
        self.assertEqual(sync.upload()["sent"], 0)
        team, = server.report(self.db, "org:demo")
        overall, = server.report(self.db, "org:demo", overall=True)
        account, = server.report(self.db, "org:demo", by_user=True)
        local = usage.report()
        self.assertEqual((team["turnCount"], team["durationMs"], team["agentRecords"]), (1, 2100, 2))
        self.assertEqual((account["durationMs"], account["totalTokens"]), (2100, 300))
        self.assertEqual(dict(local["summary"], scope="org:demo"), overall)
        for view in ("byAgent", "byModel", "byAgentModel"):
            self.assertEqual(team[view], account[view])
            self.assertEqual(team[view], local["items"][0][view])
            self.assertEqual(sum(r["totalTokens"] for r in team[view]), 300)
        rows = list(server.report(self.db, "org:demo", True))
        for secret in ("secret-conversation", "private-cli", "PRIVATE", "response-1", "private-thread"):
            self.assertNotIn(secret, json.dumps(rows))
        root = next(t for t in rows if t["agent"] == "codex")
        for child in rows:
            if child is not root:
                self.assertEqual(child["parentEventId"], root["eventId"])
        root.pop("member")
        root["modelUsage"][0]["tokens"]["totalTokens"] += 1
        with self.assertRaisesRegex(RuntimeError, "400"):
            sync._request(self.endpoint, self.key, dict(scope="org:demo", member="alice", events=[root]))

    def test_isolated_users_aggregate_and_old_queue_never_crosses_accounts(self):
        self.enable()
        self.work()
        self.assertEqual(sync.upload()["sent"], 1)
        self.work("old-backlog")
        self.assertEqual(sync.status()["pending"], 1)
        self.enable(self.second)
        self.assertEqual(sync.status()["pending"], 0)
        self.who.return_value = {"id": "yx-2"}
        with patch.dict(os.environ, CODEX_THREAD_ID="second-thread"):
            self.work()
        self.assertEqual(sync.upload()["sent"], 1)
        row, = list(server.report(self.db, "org:demo"))
        self.assertEqual((row["turnCount"], row["members"], row["durationMs"], row["totalTokens"]),
                         (2, 2, 4200, 200))
        self.assertEqual(usage.report()["items"][0]["turnCount"], 3)

    def test_one_yunxiao_account_on_two_registered_devices(self):
        self.shared_service()
        devices = set()
        for i in range(2):
            home = self.home / f"machine-{i}"
            (home / "sessions").mkdir(parents=True)
            with patch.dict(os.environ, CODEX_HOME=str(home), CODEX_THREAD_ID=f"thread-{i}"):
                self.work(at=100+i)
                local, = usage.report(by_user=True)["users"]
                devices.update(local["deviceIds"])
                self.assertEqual(sync.upload()["sent"], 1)
                self.assertTrue(sync.status()["sharesAttribution"])
        self.assertEqual(len(devices), 2)
        self.assertEqual(self.who.call_args.args[0],
                         ["aliyun", "devops", "base-get-user-by-token", "--organization-id", "demo"])
        details = list(server.report(self.db, "org:demo", True))
        self.assertEqual(len({r["member"] for r in details}), 2)
        self.assertEqual({r["deviceId"] for r in details}, devices)
        item, = server.report(self.db, "org:demo")
        self.assertEqual((item["members"], item["unattributedTurns"], item["turnCount"]), (1, 0, 2))
        self.assertEqual((item["title"], item["organizationName"]), (ALPHA["subject"], "示例团队"))
        user, = server.report(self.db, "org:demo", by_user=True)
        self.assertEqual(item["byUser"], [user])
        self.assertEqual(user["deviceIds"], sorted(devices))
        self.assertEqual((user["yunxiaoUserId"], user["durationMs"], user["totalTokens"]), ("yx-1", 4200, 200))
        result = subprocess.run([sys.executable, "-B", str(Path(server.__file__)), "--db", str(self.db_path),
                                 "report", "--scope", "org:demo", "--by-user"],
                                capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), user)

    def test_replay_keeps_original_binding_even_after_account_and_title_change(self):
        self.enable()
        self.work()
        with patch.object(usage_outbox, "acknowledge", return_value=0):
            self.assertEqual(sync.upload()["sent"], 0)
        self.who.return_value = {"id": "yx-2"}
        self.write(*start("next", at=201), tokens(2))
        usage.start(dict(ALPHA, subject="新标题", organizationName="新组织名"), "demo", "")
        self.write(done("next"))
        self.who.side_effect = AssertionError("no identity lookups on upload")
        self.assertEqual(sync.upload()["sent"], 2)
        details = list(server.report(self.db, "org:demo", True))
        self.assertEqual([(r["yunxiaoUserId"], r["title"], r["organizationName"]) for r in details],
                         [("yx-1", ALPHA["subject"], "示例团队"), ("yx-2", "新标题", "新组织名")])
        item, = server.report(self.db, "org:demo")
        self.assertEqual((item["turnCount"], item["members"], item["title"]), (2, 2, "新标题"))
        self.assertEqual(len({r["deviceId"] for r in details}), 1)

    def test_existing_registered_device_and_unverified_yunxiao_user(self):
        self.shared_service()
        key = server.secrets.token_urlsafe(32)
        registered = sync._request(self.endpoint, key, {"scope": "org:demo"}, enroll=True)
        self.enable(key)
        self.who.side_effect = RuntimeError("private-account-error")
        self.work()
        self.assertEqual(sync.upload()["sent"], 1)
        detail, = server.report(self.db, "org:demo", details=True)
        self.assertEqual(detail["deviceId"], registered["member"])
        self.assertIsNone(detail["yunxiaoUserId"])
        self.assertNotIn("private-account-error", json.dumps(detail))
        row, = server.report(self.db, "org:demo")
        self.assertEqual((row["unattributedTurns"], row["members"], row["totalTokens"]), (1, 0, 100))

    def test_legacy_destination_and_lost_receipt_keep_old_wire_format_after_reconfirmation(self):
        self.enable()
        with sqlite3.connect(usage._database()) as db:
            db.execute("ALTER TABLE upload_config RENAME TO previous_config")
            db.execute("""CREATE TABLE upload_config AS SELECT singleton,link,endpoint,scope,member,
                        since_ms,retry_ms,last_sync_ms,last_error FROM previous_config""")
            db.execute("DROP TABLE previous_config")
        self.assertFalse(sync.status()["sharesAttribution"])
        self.work()
        with patch.object(usage_outbox, "acknowledge", return_value=0):
            sync.upload()
        with patch.dict(os.environ, CODEX_THREAD_ID="late-import"):
            self.write(*start("late", at=120), tokens(1))
            usage.start(ALPHA, "demo", "")
            with patch.object(sync, "_now", return_value=150000):
                self.enable()
            self.write(done("late"))
        with patch.dict(os.environ, CODEX_THREAD_ID="after-confirmation"):
            self.work("new", at=202)
        self.assertEqual(sync.upload()["sent"], 3)
        old, late, new = server.report(self.db, "org:demo", True)
        for field in ("title", "deviceId", "yunxiaoUserId", "organizationName"):
            self.assertNotIn(field, old)
            self.assertNotIn(field, late)
            self.assertIn(field, new)
        item, = server.report(self.db, "org:demo")
        self.assertEqual((item["members"], item["unattributedTurns"], item["turnCount"]), (1, 2, 3))
        self.assertEqual([(u["yunxiaoUserId"], u["totalTokens"]) for u in item["byUser"]],
                         [("yx-1", 100), (None, 200)])

    def test_revocation_and_scope_mismatch_do_not_remove_queue_or_leak_tokens(self):
        self.enable()
        self.work()
        with self.assertRaisesRegex(RuntimeError, "403"):
            sync._request(self.endpoint, self.key, {"scope": "org:other", "member": "alice", "events": []})
        with self.db:
            self.db.execute("DELETE FROM members WHERE member='alice'")
        with self.assertRaisesRegex(RuntimeError, "401"):
            sync.upload()
        self.assertEqual(sync.status()["pending"], 1)
        self.assertNotIn(self.key, sync.status()["lastError"])
        with self.db:
            new_key = server.issue(self.db, "org:demo", "alice")
        self.enable(new_key)
        self.assertEqual(sync.upload()["sent"], 1)

    def test_offline_recovery_and_manual_catchup_preserve_unknown_metrics(self):
        self.enable()
        self.write(record("task_started", turn_id="unfinished", started_at=300))
        usage.start(ALPHA, "demo", "")
        self.write(record("turn_aborted", turn_id="unfinished", duration_ms=177))
        with patch.object(sync.http.client.HTTPConnection, "request", side_effect=OSError("offline")):
            with self.assertRaises(RuntimeError):
                sync.upload()
        self.assertEqual(sync.status()["pending"], 1)
        self.assertEqual(sync.upload()["sent"], 1)
        summary, = list(server.report(self.db, "org:demo"))
        self.assertIsNone(summary["totalTokens"])
        self.assertEqual((summary["missingTokenTurns"], summary["missingModelTurns"]), (1, 1))
        self.assertEqual((summary["durationMs"], summary["interruptedTurns"]), (177, 1))

    def test_automatic_delivery_is_bounded_and_manual_sync_drains_remaining_batches(self):
        self.enable()
        self.write(*start("t0"), tokens(1))
        usage.start(ALPHA, "demo", "")
        self.write(done("t0"))
        for n in range(1, 103):
            tid = f"t{n}"
            self.write(*start(tid), tokens(n + 1), done(tid))
        usage.sync_hook(self.session)
        sync.upload(automatic=True)
        self.assertEqual(sync.status()["pending"], 53)
        self.assertEqual(sync.upload()["sent"], 53)
        row, = list(server.report(self.db, "org:demo"))
        self.assertEqual((row["turnCount"], row["totalTokens"], row["models"]), (103, 10300, ["model-a"]))

    def test_process_exit_between_server_commit_and_local_checkpoint(self):
        self.enable()
        self.write(*start("t0"), tokens(1))
        usage.start(ALPHA, "demo", "")
        self.write(done("t0"))
        for n in range(1, 103):
            tid = f"t{n}"
            self.write(*start(tid), tokens(n + 1), done(tid))
        # Only the disposable sender exits. The receiver uses its own SQLite connection.
        worker = """
import os, sys
from yunxiao_core import usage_upload as sync, usage_outbox as outbox
mock_vault = sys.stdin.buffer.read()
sync.credential_store.credential = lambda *a, **k: mock_vault
ack = outbox.acknowledge
count = 0
def crash_after_commit(link, rows, now):
    global count
    count += 1
    if count == 2:
        os._exit(42)
    return ack(link, rows, now)
outbox.acknowledge = crash_after_commit
sync.upload()
"""
        child = subprocess.run([sys.executable, "-B", "-c", worker], input=self.vault["usage"],
                               cwd=Path(__file__).resolve().parents[1], timeout=15, capture_output=True)
        self.assertEqual(child.returncode, 42, child.stderr[:300])
        state = sync.status()
        self.assertEqual((state["confirmed"], state["pending"]), (50, 53))
        self.assertEqual(list(server.report(self.db, "org:demo"))[0]["turnCount"], 100)
        with patch.object(sync, "_deliver", wraps=sync._deliver) as delivery:
            self.assertEqual(sync.upload()["sent"], 53)
            self.assertEqual(delivery.call_args_list[0].args[1][0]["turn"], "t50")
        summary, = list(server.report(self.db, "org:demo"))
        self.assertEqual((summary["turnCount"], summary["totalTokens"]), (103, 10300))
        self.assertEqual((sync.status()["pending"], sync.status()["confirmed"]), (0, 103))

    def test_recover_damaged_queue_and_missing_remote_row_by_receipt(self):
        self.enable()
        self.work()
        with usage._connect() as db:
            db.execute("DELETE FROM upload_queue")
        self.assertEqual(sync.upload()["sent"], 1)
        with self.db:
            self.db.execute("DELETE FROM events")
        with patch.object(sync, "_now", return_value=10000 + usage_outbox.DAY_MS):
            sync.upload(automatic=True, reconcile=True, scheduled=True)
            self.assertEqual(sync.status()["lastAuditMs"], 10000 + usage_outbox.DAY_MS)
            self.assertEqual(sync.upload()["sent"], 0)
        self.assertEqual(list(server.report(self.db, "org:demo"))[0]["turnCount"], 1)
        self.assertEqual(sync.status()["confirmed"], 1)

    def test_bad_turn_does_not_block_following_records(self):
        self.enable()
        self.write(*start(), tokens(1))
        usage.start(ALPHA, "demo", "")
        self.write(done(), *start("good"), tokens(2), done("good"))
        usage.sync_hook(self.session)
        with usage._connect() as db:
            data = json.loads(db.execute("SELECT data FROM turns WHERE turn='first'").fetchone()[0])
            data["models"] = ["invalid model with spaces"]
            db.execute("UPDATE turns SET data=? WHERE turn='first'", (json.dumps(data),))
        result = sync.upload()
        self.assertEqual((result["sent"], result["pending"], result["deferred"]), (1, 1, 1))
        self.assertEqual(list(server.report(self.db, "org:demo"))[0]["turnCount"], 1)

    def test_retry_backoff_and_recovery_without_new_codex_input(self):
        self.enable()
        self.work()
        with patch.object(sync, "_request", side_effect=RuntimeError("offline")) as attempts:
            for time_ms, retry_ms in ((10000, 70000), (70000, 190000), (190000, 430000)):
                with patch.object(sync, "_now", return_value=time_ms):
                    with self.assertRaises(RuntimeError):
                        sync.upload(automatic=True, reconcile=True, scheduled=True)
                    self.assertEqual(sync.status()["nextRetryMs"], retry_ms)
                    sync.upload(automatic=True, reconcile=True, scheduled=True)
            self.assertEqual(attempts.call_count, 3)
        with patch.object(sync, "_now", return_value=430000):
            sync.upload(automatic=True, reconcile=True, scheduled=True)
        result = sync.status()
        self.assertEqual((result["pending"], result["confirmed"], result["nextRetryMs"]), (0, 1, 0))

    def test_mac_retry_job_contains_no_secret_and_stops_on_disable(self):
        script = self.home / "plugins/cache/devassist-local/devassist/0.test/yunxiao_core/usage_schedule.py"
        with patch.object(usage_schedule, "__file__", str(script)), patch.object(sys, "platform", "darwin"), \
                patch.object(Path, "home", return_value=self.home), patch.object(os, "getuid", return_value=501, create=True), \
                patch.object(usage_schedule, "_run", return_value=True) as launch:
            with patch.object(usage_service, "SERVICE_URL", ""):
                usage_schedule.ensure()
                launch.assert_not_called()
            self.shared_service()
            usage_schedule.ensure()
            job = plistlib.loads(usage_schedule._path().read_bytes())
            self.assertEqual(job["StartInterval"], 60)
            self.assertEqual(job["ProgramArguments"][-1], "retry")
            self.assertEqual(job["EnvironmentVariables"], {"CODEX_HOME": str(self.home.resolve())})
            self.assertNotIn(self.key, str(job))
            self.assertNotIn(self.endpoint, str(job))
            self.assertEqual(launch.call_args.args[0], "bootstrap")
            sync.disable()
            self.assertEqual(launch.call_args.args[0], "bootout")
            self.assertFalse(usage_schedule.installed())

    def test_unexpected_fields_and_conflicting_replay_roll_back_whole_batch(self):
        self.enable()
        self.work()
        sync.upload()
        event, = list(server.report(self.db, "org:demo", True))
        event.pop("member")
        batch = dict(scope="org:demo", member="alice")
        extra = dict(event, eventId="0"*64)
        for bad, code in [(dict(event, description="secret"), "400"), (dict(event, durationMs=-2), "400"),
                          (dict(event, title=""), "400"), (dict(event, organizationName="x\ny"), "400"),
                          (dict(event, deviceId="alice"), "400"), (dict(event, title="a"*1025), "400"),
                          (dict(event, yunxiaoUserId="name@example.com"), "400"),
                          (dict(event, yunxiaoUserId="other"), "409"), (dict(event, title="changed"), "409"),
                          (dict(event, durationMs=True), "400"), (dict(event, durationMs=10), "409")]:
            with self.assertRaisesRegex(RuntimeError, code):
                sync._request(self.endpoint, self.key, dict(batch, events=[extra, bad]))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)

    def test_wizard_requires_explicit_opt_in_and_disable_preserves_local_counts(self):
        for answer in ("", "上传"):
            out = io.StringIO()
            with patch.object(sys, "argv", ["configure_token.py", "--service", "usage"]), \
                    patch("sys.stdin.isatty", return_value=True), redirect_stdout(out), \
                    patch("builtins.input", side_effect=[self.endpoint, answer]), \
                    patch("getpass.getpass", return_value=self.key):
                configure_token.main()
            self.assertNotIn(self.key, out.getvalue())
            for field in ("云效用户 ID", "组织名称", "设备 ID", "编号和标题"):
                self.assertIn(field, out.getvalue())
            self.assertEqual(sync.status()["enabled"], bool(answer))
        self.work()
        sync.disable()
        self.assertEqual(sync.status(), {"enabled": False, "pending": 0})
        self.assertFalse(self.vault)
        self.assertEqual(usage.report()["items"][0]["turnCount"], 1)

    def test_hook_triggers_only_after_opt_in_and_catches_late_finish(self):
        self.write(*start(), tokens(1))
        usage.start(ALPHA, "demo", "")
        data = json.dumps({"session_id": self.session, "hook_event_name": "Stop"})
        with patch.object(hook.subprocess, "Popen") as spawn, patch.object(sys, "argv", ["usage.py"]):
            with patch.object(sys, "stdin", io.StringIO(data)):
                hook.main()
            spawn.assert_not_called()
            self.enable()
            with patch.object(sys, "stdin", io.StringIO(data)):
                hook.main()
            self.assertEqual(spawn.call_args.args[0][-2:], ["--flush", self.session])
        self.write(done())
        with patch.object(sys, "argv", ["usage.py", "--flush", self.session]), patch.object(hook.time, "sleep"):
            hook.main()
        self.assertEqual(sync.status()["pending"], 0)
        self.assertEqual(list(server.report(self.db, "org:demo"))[0]["turnCount"], 1)

    def test_refuse_plain_http_userinfo_and_credential_destination_change(self):
        for url in ("http://example.test", "https://bad@example.test", "https://a?b", "https://a/../b"):
            with self.assertRaises(RuntimeError):
                sync.verify(url, self.key)
        self.enable()
        self.work()
        with usage._connect() as db:
            db.execute("UPDATE upload_config SET endpoint='https://different.invalid'")
        with patch.object(sync, "_request", side_effect=AssertionError), self.assertRaises(RuntimeError):
            sync.upload()
        self.assertEqual(sync.status()["pending"], 1)
