import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

from yunxiao_cli import main
from yunxiao_core import task_usage as usage


ALPHA = {"id": "alpha", "serialNumber": "DEMO-1", "subject": "核对验收版本", "space": {"id": "app"}}
BETA = {"id": "beta", "serialNumber": "DEMO-2", "subject": "单独部署"}
HERE = Path(__file__).resolve().parents[1]


def record(kind, **payload):
    if kind == "turn_context":
        return {"type": kind, "payload": payload}
    return {"type": "event_msg", "payload": {"type": kind, **payload}}


def start(turn="first", at=100, model="model-a"):
    return [record("task_started", turn_id=turn, started_at=at),
            record("turn_context", turn_id=turn, model=model, cwd="/private/path")]


def tokens(n, last=1):
    def counters(i):
        return {"input_tokens": 80*i, "cached_input_tokens": 30*i, "cache_write_input_tokens": 5*i,
                "output_tokens": 20*i, "reasoning_output_tokens": 8*i, "total_tokens": 100*i}
    return record("token_count", info={"total_token_usage": counters(n), "last_token_usage": counters(last)})


def done(turn="first", ms=2100):
    return record("task_complete", turn_id=turn, duration_ms=ms, last_agent_message="do not keep this")


class UsageTests(unittest.TestCase):
    def setUp(self):
        who = patch("yunxiao_core.connection.current_user", return_value="yx-1")
        self.who = who.start()
        self.addCleanup(who.stop)
        organizations = patch.object(usage, "cli_json", return_value=[
            {"id": "other", "name": "无关团队"}, {"id": "org", "name": "示例研发部"}])
        self.organizations = organizations.start()
        self.addCleanup(organizations.stop)
        url = patch.object(usage.usage_service, "SERVICE_URL", "")
        url.start()
        self.addCleanup(url.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.session = "thread-1"
        env = patch.dict(os.environ, {"CODEX_HOME": tmp.name, "CODEX_THREAD_ID": self.session})
        env.start()
        self.addCleanup(env.stop)
        self.path = self.home / "sessions/2026/01/03/rollout-2026-01-03-thread-1.jsonl"
        self.path.parent.mkdir(parents=True)

    def write(self, *events):
        with self.path.open("a", encoding="utf-8") as f:
            for event in events:
                f.write(json.dumps(event) + "\n")

    def run_cli(self, *args):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main(["task-usage", *args])
        self.assertEqual(result, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_bind_current_turn_without_old_history_or_private_text(self):
        self.write(*start("old", 20), tokens(8, 8), done("old"),
                   *start(), tokens(9), tokens(9), record("token_count", info=None),
                   {"type": "response_item", "payload": {"text": "do not keep this"}})
        self.assertTrue(usage.start(ALPHA, "org", "")["includesCurrentTurn"])
        self.assertEqual(self.run_cli("status")["items"][0]["turnCount"], 0)
        usage.sync_hook(self.session)
        self.write(tokens(11, 2), done())
        for _ in range(2):
            row = self.run_cli("report", "demo-1", "--details")["items"][0]
            self.assertEqual(row["workitem"]["title"], ALPHA["subject"])
            self.assertEqual(row["models"], ["model-a"])
            self.assertEqual(row["durationMs"], 2100)
            self.assertEqual(row["turnCount"], 1)
            self.assertEqual(row["tokens"], {"totalTokens": 300, "inputTokens": 240, "cachedInputTokens": 90,
                                            "cacheWriteInputTokens": 15, "outputTokens": 60, "reasoningOutputTokens": 24})
            self.assertEqual(row["turns"][0]["turnId"], "first")
            self.assertEqual(row["turns"][0]["tokens"], row["tokens"])
        raw = usage._database().read_bytes()
        self.assertNotIn(b"do not keep this", raw)
        self.assertNotIn(b"/private/path", raw)
        self.assertNotIn(b'"old"', raw)
        if os.name != "nt":
            self.assertFalse(usage._database().stat().st_mode & 0o077)

    def test_switch_stop_resume_and_clock_gaps(self):
        self.write(*start())
        usage.start(ALPHA, "org", "")
        self.write(tokens(2, 2), done(), *start("second", 80000, "model-b"), tokens(3))
        usage.sync_hook(self.session)
        usage.start(BETA, "org", "")
        self.write(done("second", 5000), *start("control"), tokens(4))
        self.assertEqual(self.run_cli("stop")["workitem"]["number"], BETA["serialNumber"])
        self.write(done("control"), *start("idle"), tokens(7, 3), done("idle"))
        usage.start(ALPHA, "org", "")
        self.write(*start("third", 91000, "model-c"), tokens(8),
                   record("turn_aborted", turn_id="third", duration_ms=400))
        a, b = self.run_cli("report", "--details")["items"]
        self.assertEqual((a["turnCount"], a["interruptedTurns"], a["durationMs"]), (2, 1, 2500))
        self.assertEqual(a["tokens"]["totalTokens"], 300)
        self.assertEqual(a["models"], ["model-a", "model-c"])
        self.assertEqual((b["durationMs"], b["tokens"]["totalTokens"]), (5000, 100))
        self.assertEqual(self.run_cli("report", "beta")["items"][0]["workitem"]["title"], BETA["subject"])

    def test_threads_merge_by_org_and_id_not_display_number(self):
        for n, org in enumerate(["one", "one", "two"]):
            sid = f"dialog-{n}"
            self.path = self.path.with_name(f"rollout-test-{sid}.jsonl")
            with patch.dict(os.environ, {"CODEX_THREAD_ID": sid}):
                self.write(*start(model="m" + str(n)), tokens(1))
                usage.start(ALPHA, org, "")
                self.write(done())
        a, b = usage.report()["items"]
        self.assertEqual((a["turnCount"],a["models"]), (2, ["m0", "m1"]))
        self.assertEqual(b["turnCount"], 1)
        self.assertEqual(usage.report(scope="org:two")["items"], [b])
        self.assertIsNone(usage.report()["active"])

    def test_status_catches_up_other_chats_on_the_same_item_without_hooks(self):
        self.write(*start(), tokens(1))
        usage.start(ALPHA, "org", "")
        for sid, item in [("other", ALPHA), ("unrelated", BETA)]:
            self.path = self.path.with_name(f"rollout-test-{sid}.jsonl")
            with patch.dict(os.environ, {"CODEX_THREAD_ID": sid}):
                self.write(*start(model="model-b"), tokens(2, 2))
                usage.start(item, "org", "")
                self.write(done())
        self.path.unlink()  # The unrelated session must not affect this task.
        result = self.run_cli("status")
        self.assertEqual(result["unsyncedSessions"], 0)
        row, = result["items"]
        self.assertEqual((row["turnCount"], row["pendingTurns"]), (1, 1))
        self.assertEqual(row["tokens"]["totalTokens"], 200)
        self.assertEqual(row["models"], ["model-b"])

    def test_interrupted_no_usage_and_partial_records_not_zero(self):
        self.write(record("task_started", turn_id="z", started_at=110))
        usage.start(ALPHA, "org", "")
        self.write(record("turn_aborted", turn_id="z", completed_at=116))
        row = usage.report(details=True)["items"][0]
        self.assertEqual(row["durationMs"], 6000)
        self.assertIsNone(row["tokens"]["totalTokens"])
        self.assertEqual(row["missingTokenTurns"], 1)
        self.assertEqual(row["missingModelTurns"], 1)
        self.assertIsNone(row["turns"][0]["tokens"])

    def test_compaction_reset_duplicates_reroute_and_replayed_events(self):
        self.write(*start(), tokens(4,4))
        usage.start(ALPHA, "org", "")
        self.write(record("model_reroute", turn_id="first", to_model="model-b"),
                   tokens(1), tokens(1), done(), done(), *start(), tokens(2), done())
        row = usage.report()["items"][0]
        self.assertEqual(row["turnCount"], 1)
        self.assertEqual(row["tokens"]["totalTokens"], 500)
        self.assertEqual(row["partialTokenTurns"], 1)
        self.assertEqual(row["models"], ["model-a","model-b"])

    def test_line_being_written_and_concurrent_sync(self):
        self.write(*start(), tokens(1))
        usage.start(ALPHA, "org", "")
        with self.path.open("a") as f:
            f.write(json.dumps(done())[:-1])
        self.assertEqual(usage.report()["items"][0]["pendingTurns"], 1)
        with self.path.open("a") as f:
            f.write("}\n")
        with ThreadPoolExecutor(4) as pool:
            totals = list(pool.map(lambda _:usage.report()["items"][0]["tokens"]["totalTokens"], range(8)))
        self.assertEqual(totals, [100]*8)

    def test_archival_missing_and_truncated_rollout(self):
        self.write(*start())
        usage.start(ALPHA, "org", "")
        archived = self.home / "archived_sessions" / self.path.name
        archived.parent.mkdir()
        self.path.rename(archived)
        self.path = archived
        self.write(tokens(1), done())
        self.assertEqual(usage.report()["items"][0]["turnCount"], 1)
        archived.write_text("")
        self.assertEqual(usage.report()["unsyncedSessions"], 1)
        archived.unlink()
        self.assertIn("warning", usage.stop())
        self.assertIsNone(usage.report()["active"])

    def test_unlinked_sessions_no_database_and_no_network_on_report(self):
        with patch("subprocess.run", side_effect=AssertionError("unexpected external command")):
            usage.sync_hook(self.session)
            self.assertEqual(self.run_cli("report")["items"], [])
            self.assertFalse(usage._database().exists())
        with self.assertRaises(ValueError):
            usage.start(ALPHA, "org", "")
        with patch.dict(os.environ, {"CODEX_THREAD_ID":"../bad"}), self.assertRaises(ValueError):
            usage.start(ALPHA, "org", "")

    def test_last_work_turn_recorded_even_if_no_hook_until_later(self):
        self.write(*start(), tokens(1))
        usage.start(ALPHA, "org", "")
        self.assertTrue(self.run_cli("stop", "--after-turn")["stoppingAfterTurn"])
        self.assertTrue(usage.report()["stoppingAfterTurn"])
        self.write(tokens(2), done(), *start("different"), tokens(6, 4), done("different"))
        result = self.run_cli("report")
        self.assertIsNone(result["active"])
        self.assertEqual(result["items"][0]["turnCount"], 1)
        self.assertEqual(result["items"][0]["tokens"]["totalTokens"], 200)

    def test_usage_is_local_and_read_only_even_without_cli_credentials(self):
        self.write(*start())
        usage.start(ALPHA, None, "https://region.example.test")
        self.write(tokens(1), done())
        with patch("subprocess.run", side_effect=AssertionError("unexpected command")):
            row = self.run_cli("report")["items"][0]
        self.assertEqual(row["workitem"]["scope"], "region:region.example.test")
        self.assertEqual(row["tokens"]["totalTokens"], 100)

    def test_incomplete_turn_does_not_include_idle_time(self):
        self.write(*start(), tokens(1))
        usage.start(ALPHA, "org", "")
        self.write(*start("another", 5000), tokens(2), done("another", 70))
        row = usage.report(details=True)["items"][0]
        self.assertEqual(row["durationMs"], 70)
        self.assertEqual(row["missingDurationTurns"], 1)
        self.assertEqual(row["turns"][0]["status"], "incomplete")
        self.assertEqual(row["tokens"]["totalTokens"], 200)

    def test_cli_resolves_yunxiao_only_when_explicitly_starting(self):
        self.write(*start())
        with patch("yunxiao_core.desktop_auth.setting", return_value=""), \
                patch("yunxiao_core.workitem_context.WorkitemGraph.resolve_item", return_value=ALPHA) as resolve:
            result = self.run_cli("start", "DEMO-1", "--organization-id", "org", "--project", "app")
            resolve.assert_called_once_with("DEMO-1", "app")
        self.assertTrue(result["active"])
        self.assertEqual(result["workitem"]["title"], "核对验收版本")
        self.assertEqual(result["workitem"]["yunxiaoUserId"], "yx-1")
        self.assertEqual(result["workitem"]["organizationName"], "示例研发部")
        self.who.assert_called_once_with("org")
        self.assertEqual(self.organizations.call_args.args[0], ["aliyun", "devops", "base-list-organizations"])

    def test_user_snapshot_survives_account_and_title_change_and_offline_reads(self):
        self.write(*start(), tokens(1))
        first = usage.start(dict(ALPHA, assignedTo={"id": "assignee"}), "org", "")["workitem"]
        self.assertRegex(first["deviceId"], "^device-[a-f0-9]{24}$")
        self.write(done(), *start("next", at=200), tokens(3, 2))
        self.who.return_value = "yx-2"
        second = usage.start(dict(ALPHA, subject="核对正式版本", organization={"id": "org", "name": "新名称"}),
                             "org", "")["workitem"]
        self.assertEqual(first["deviceId"], second["deviceId"])
        self.assertEqual(self.organizations.call_count, 1)
        self.write(done("next", 400))
        self.who.side_effect = self.organizations.side_effect = AssertionError("no lookup during replay")
        usage.sync_hook(self.session)
        self.assertEqual(self.run_cli("status")["active"], second)
        self.assertEqual(self.run_cli("stop")["workitem"], second)
        item, = self.run_cli("report", "--details")["items"]
        self.assertEqual([(t["yunxiaoUserId"], t["title"], t["organizationName"]) for t in item["turns"]],
                         [("yx-1", "核对验收版本", "示例研发部"), ("yx-2", "核对正式版本", "新名称")])
        self.assertEqual(item["byUser"], self.run_cli("report", "--by-user")["users"])
        self.assertEqual([(u["yunxiaoUserId"], u["durationMs"], u["totalTokens"]) for u in item["byUser"]],
                         [("yx-1", 2100, 100), ("yx-2", 400, 200)])

    def test_unavailable_identity_does_not_guess_assignee_or_region_organization(self):
        self.who.side_effect = RuntimeError("private error")
        self.write(*start(), tokens(1))
        result = usage.start(dict(ALPHA, assignedTo={"id": "assignee"}), None, "https://region.example.test")
        self.who.assert_called_once_with(None)
        self.organizations.assert_not_called()
        self.assertIn("未关联", result["warning"])
        self.assertIsNone(result["workitem"]["organizationName"])
        self.assertIsNone(result["workitem"]["yunxiaoUserId"])
        self.write(done())
        row, = self.run_cli("report", "--by-user")["users"]
        self.assertIsNone(row["yunxiaoUserId"])
        self.assertEqual(row["totalTokens"], 100)
        self.assertNotIn(b"private error", usage._database().read_bytes())
        self.assertNotIn(b"assignee", usage._database().read_bytes())

    def test_region_uses_embedded_organization_and_legacy_turn_is_not_reassigned(self):
        self.write(*start(), tokens(1))
        item = dict(ALPHA, organization={"id": "org", "name": "独立团队"})
        region = "https://region.example.test"
        usage.start(item, None, region)
        with usage._connect() as db:
            state = json.loads(db.execute("SELECT state FROM sessions").fetchone()[0])
            del state["attribution"]  # A session bound by the previous plugin.
            db.execute("UPDATE sessions SET state=?", (json.dumps(state),))
        self.write(done(), *start("new", at=200), tokens(3, 2))
        usage.start(item, None, region)
        self.write(done("new"))
        self.organizations.assert_not_called()
        users = self.run_cli("report", "--by-user")["users"]
        self.assertEqual([(r["yunxiaoUserId"], r["totalTokens"], r["organizationName"]) for r in users],
                         [("yx-1", 200, "独立团队"), (None, 100, None)])

    def test_account_totals_separate_scopes_and_combine_items(self):
        for n, (org, item) in enumerate([("org", ALPHA), ("org", BETA), ("other", ALPHA)]):
            sid = f"bind-{n}"
            self.path = self.path.with_name(f"rollout-test-{sid}.jsonl")
            with patch.dict(os.environ, CODEX_THREAD_ID=sid):
                self.write(*start(), tokens(1))
                usage.start(item, org, "")
                self.write(done())
        rows = self.run_cli("report", "--by-user")["users"]
        self.assertEqual([(r["scope"], r["totalTokens"], r["durationMs"]) for r in rows],
                         [("org:org", 200, 4200), ("org:other", 100, 2100)])
        self.assertNotEqual(rows[0]["deviceIds"], rows[1]["deviceIds"])
        self.assertEqual(self.run_cli("report", "alpha", "--scope", "org:org", "--by-user")
                         ["users"][0]["totalTokens"], 100)

    def test_org_mismatch_rejected_and_names_sanitized_without_extra_attributes(self):
        self.write(*start(), tokens(1))
        with self.assertRaisesRegex(ValueError, "组织不一致"):
            usage.start(dict(ALPHA, organizationId="different"), "org", "")
        self.who.assert_not_called()
        with patch.dict(os.environ, GITLAB_TOKEN="hidden-value"):
            self.organizations.side_effect = RuntimeError("private")
            info = usage.start(dict(ALPHA, subject="测试\n hidden-value\x00"), "org", "")["workitem"]
        self.assertEqual(info["title"], "测试 [redacted]")
        self.assertIsNone(info["organizationName"])
        self.assertEqual(info["yunxiaoUserId"], "yx-1")
        self.assertNotIn(b"hidden-value", usage._database().read_bytes())

    def test_installed_hook_cannot_follow_arbitrary_transcript_path(self):
        self.write(*start())
        usage.start(ALPHA, "org", "")
        self.write(tokens(2,2), done())
        script = HERE / "hooks" / "usage.py"
        data = {"session_id": self.session, "hook_event_name": "Stop",
                "transcript_path": "/unrelated/session.jsonl", "last_assistant_message": "private text"}
        p = subprocess.run([sys.executable, "-I", "-B", str(script)], input=json.dumps(data),
                           text=True, capture_output=True, cwd=self.home, check=True)
        self.assertEqual((p.stdout.strip(),p.stderr), ("{}", ""))
        self.path.unlink()  # The hook must have saved the finalized row already.
        self.assertEqual(usage.report()["items"][0]["tokens"]["totalTokens"], 200)
        self.assertNotIn(b"private text", usage._database().read_bytes())
