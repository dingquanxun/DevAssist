"""All fixtures are synthetic. Agent executables are offline stubs in a temporary PATH."""

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests import test_task_usage as base
from tests.test_task_usage import ALPHA, BETA, start, tokens, done, record
from yunxiao_core import task_usage as usage


def command(name, call, *events, args=None, at=100100, end=102000):
    flags = {"pi": "--mode json", "kimi": "--output-format stream-json", "agy": "--output-format json"}
    args = flags[name] if args is None else args
    return record("item_completed", started_at_ms=at, completed_at_ms=end, item={
        "type": "CommandExecution", "id": call, "command": ["/bin/zsh", "-lc", f"{name} {args} -p 'PRIVATE PROMPT'"],
        "aggregated_output": "\n".join(json.dumps(row) for row in events),
        "exit_code": 0, "status": "completed"})


def pi(response="response-1", model="shared", amount=40):
    return {"type": "message_end", "message": {
        "role": "assistant", "model": model, "responseId": response, "content": ["PRIVATE OUTPUT"],
        "usage": {"input": amount-20, "output": 10, "cacheRead": 8, "cacheWrite": 2,
                  "reasoning": 4, "totalTokens": amount}}}


def child_event(sid="child", kind="started"):
    return record("item_completed", item={"type": "SubAgentActivity", "agent_thread_id": sid, "kind": kind})


class AgentUsageTests(unittest.TestCase):
    setUp = base.UsageTests.setUp
    run_cli = base.UsageTests.run_cli
    write = base.UsageTests.write

    def bind(self):
        self.write(*start(), tokens(1))
        usage.start(ALPHA, "org", "")

    def child(self, sid="child", parent="thread-1", extra=()):
        header = {"type": "session_meta", "payload": {"id": sid,
                  "source": {"subagent": {"thread_spawn": {"parent_thread_id": parent}}}}}
        path = self.path.with_name(f"rollout-new-{sid}.jsonl")
        path.write_text("".join(json.dumps(event)+"\n" for event in (header, *extra)))
        return path

    def test_model_reroute_and_pi_mirrors_are_disjoint(self):
        self.bind()
        sample = pi()
        cmd = command("pi", "call-private", sample, sample, pi("response-2", "model-c", 60),
                      {"type": "turn_end", "message": sample["message"]},
                      {"type": "agent_end", "messages": [sample["message"]]})
        self.write(cmd, cmd, command("pi", "other-call", sample), record("model_reroute",
                   turn_id="first", to_model="shared"), tokens(3, 2), tokens(3, 2), done())
        for _ in range(2):
            result = self.run_cli("report", "--details")
            row, = result["items"]
            self.assertEqual((row["turnCount"], row["agentRecords"], row["durationMs"]), (1, 2, 2100))
            self.assertEqual(row["tokens"]["totalTokens"], 400)
            self.assertEqual({r["agent"]: r["totalTokens"] for r in row["byAgent"]},
                             {"codex": 300, "pi": 100})
            self.assertEqual({r["model"]: r["totalTokens"] for r in row["byModel"]},
                             {"model-a": 100, "shared": 240, "model-c": 60})
            self.assertEqual(row["byAgent"][1]["tokens"]["inputTokens"], 80)
            self.assertEqual(row["byAgent"][1]["tokens"]["cachedInputTokens"], 16)
            self.assertEqual(len(row["byAgentModel"]), 4)
            self.assertEqual(self.run_cli("report", "--summary")["totalTokens"], 400)
            for view in ("byAgent", "byModel", "byAgentModel"):
                self.assertEqual(sum(r["totalTokens"] for r in row[view]), 400)
                self.assertEqual(result["summary"][view], row[view])
            root = next(r for r in row["turns"] if r["agent"] == "codex")
            self.assertTrue(all(r["parentEventId"] == root["eventId"] for r in row["turns"] if r is not root))
        for secret in (b"PRIVATE", b"response-1", b"call-private"):
            self.assertNotIn(secret, usage._database().read_bytes())

    def test_kimi_exact_session_current_window_only_and_agy_one_summary(self):
        self.bind()
        wire = self.home / "sessions/work/ses_demo/agents/main/wire.jsonl"
        wire.parent.mkdir(parents=True)
        raw = {"inputOther": 20, "inputCacheRead": 7, "inputCacheCreation": 3, "output": 10}
        data = {"type": "usage.record", "model": "kimi-code/k3", "usageScope": "turn", "usage": raw}
        wire.write_text("".join(json.dumps(r)+"\n" for r in (
            dict(data, time=1000), dict(data, time=100200), dict(data, time=100200),
            {"type": "context.append_loop_event", "time": 100200, "event": {"type": "step.end", "usage": raw}},
            dict(data, time=100300, model="shared"), dict(data, time=502000))))
        hint = {"type": "session.resume_hint", "session_id": "ses_demo"}
        agy = {"conversation_id": "conv-private", "response": "PRIVATE OUTPUT",
               "usage": {"input_tokens": 30, "cache_read_tokens": 10,
                         "output_tokens": 10, "thinking_tokens": 4, "total_tokens": 50}}
        with patch.dict(os.environ, KIMI_CODE_HOME=str(self.home)):
            self.write(command("kimi", "k1", hint), command("kimi", "k2", hint),
                       command("agy", "a1", agy, agy, args="--output-format json --model shared"), done())
            row, = usage.report()["items"]
        self.assertEqual((row["agentRecords"], row["totalTokens"]), (3, 230))
        self.assertEqual({r["agent"]: r["totalTokens"] for r in row["byAgent"]},
                         {"codex": 100, "kimi": 80, "agy": 50})
        self.assertEqual({r["model"]: r["totalTokens"] for r in row["byModel"]},
                         {"model-a": 100, "kimi-code/k3": 40, "shared": 90})
        self.assertNotIn(b"ses_demo", usage._database().read_bytes())

    def test_child_and_grandchild_replay_without_double_time(self):
        self.bind()
        self.child(extra=(*start("sub", at=101, model="child-model"), tokens(2, 2),
                          child_event("grand"), done("sub", 800)))
        self.child("grand", "child", (*start("sub2", at=102, model="nested"), tokens(1), done("sub2", 50)))
        self.write(child_event(), child_event(kind="completed"), done())
        for _ in range(2):
            usage.sync_hook(self.session)
            usage.sync_hook("child")
            row, = usage.report(details=True)["items"]
            self.assertEqual((row["totalTokens"], row["turnCount"], row["durationMs"]), (400, 1, 2100))
            self.assertEqual(row["byUser"][0]["totalTokens"], 400)
            self.assertEqual([(r["agent"], r["totalTokens"]) for r in row["byAgent"]],
                             [("codex", 100), ("codex-subagent", 300)])
            self.assertEqual({t["yunxiaoUserId"] for t in row["turns"]}, {"yx-1"})

    def test_child_delayed_after_switch_and_wrong_parent_do_not_cross_tasks(self):
        self.bind()
        self.child("unrelated", "other", (*start("bad", at=102), tokens(9, 9), done("bad")))
        self.write(child_event(), child_event("unrelated"), done(), *start("second", at=200))
        self.who.return_value = "yx-2"
        usage.start(BETA, "org", "")
        self.child(extra=(*start("late", at=101), tokens(2, 2), done("late")))
        self.write(tokens(2), done("second"))
        first, second = usage.report()["items"]
        self.assertEqual([first["totalTokens"], second["totalTokens"]], [300, 100])
        self.assertEqual([(r["yunxiaoUserId"], r["totalTokens"]) for r in usage.report(by_user=True)["users"]],
                         [("yx-1", 300), ("yx-2", 100)])

    def test_explicit_child_binding_is_not_imported_twice(self):
        self.bind()
        path = self.child(extra=(*start("sub", at=101), tokens(2, 2)))
        with patch.dict(os.environ, CODEX_THREAD_ID="child"):
            usage.start(ALPHA, "org", "")
        with path.open("a") as stream:
            print(json.dumps(done("sub")), file=stream)
        self.write(child_event(), done())
        row, = usage.report()["items"]
        self.assertEqual(row["totalTokens"], 300)
        self.assertEqual(row["durationMs"], 2100)

    def test_child_hook_before_parent_completion_and_replayed_spawn(self):
        self.bind()
        self.child(extra=(*start("inside", at=101), tokens(1), command("pi", "nested-call", pi()),
                          done("inside", 600)))
        usage.sync_hook("child")
        self.write(child_event(), child_event(kind="completed"), done())
        row, = usage.report()["items"]
        self.assertEqual((row["totalTokens"], row["durationMs"], row["agentRecords"]), (240, 2100, 2))

    def test_legacy_multiple_models_remain_one_unallocated_total(self):
        self.bind()
        self.write(record("model_reroute", turn_id="first", to_model="model-b"), tokens(3, 2), done())
        usage.sync_hook(self.session)
        with usage._connect() as db:
            data = json.loads(db.execute("SELECT data FROM turns").fetchone()[0])
            data.pop("modelUsage")
            data.pop("agent")
            db.execute("UPDATE turns SET data=?", (json.dumps(data),))
        row, = usage.report()["items"]
        split, = row["byModel"]
        self.assertEqual((split["model"], split["totalTokens"], row["totalTokens"]), (None, 300, 300))

    def test_agy_resume_only_counts_new_steps_and_filters_old_aggregate(self):
        self.bind()
        logs = self.home/".gemini/antigravity-cli/brain/conv/.system_generated/logs"
        logs.mkdir(parents=True)
        def step(i, time):
            return {"type": "PLANNER_RESPONSE", "step_index": i, "created_at": time,
                    "model": "gemini-example", "input_tokens": 7, "cache_read_tokens": 28, "output_tokens": 5}
        (logs/"transcript_full.jsonl").write_text("".join(json.dumps(r)+"\n" for r in
            [step(0, 99000), step(1, 101000), step(1, 101000)]))
        self.write(command("agy", "reused", {"conversation_id": "conv", "usage": {"total_tokens": 800}},
                           args="--conversation conv --output-format json"), done())
        with patch.object(Path, "home", return_value=self.home):
            row, = usage.report()["items"]
        self.assertEqual((row["totalTokens"], row["agentRecords"]), (140, 1))
        self.assertEqual(row["byAgent"][0]["tokens"]["inputTokens"], 35)

    def test_no_text_estimates_unknown_and_missing_usage(self):
        self.bind()
        fake = {"type": "response_item", "payload": {"type": "function_call_output",
                                                    "output": json.dumps(pi())}}
        forged = command("pi", "fake", pi())
        forged["payload"]["item"]["command"] = ["sh", "-lc", "echo 'pi --mode json -p hello'"]
        self.write(fake, forged, command("pi", "plain", pi(), args="--no-session"),
                   command("kimi", "bad", {"type": "session.resume_hint", "session_id": "../../private"}),
                   done())
        row, = usage.report()["items"]
        self.assertEqual((row["totalTokens"], row["missingTokenRecords"]), (100, 2))
        self.assertIsNone(next(r for r in row["byAgent"] if r["agent"] == "pi")["totalTokens"])

    @unittest.skipIf(os.name == "nt", "Uses a temporary POSIX executable")
    def test_runner_for_no_session_uses_metadata_and_preserves_exit_status(self):
        self.bind()
        executable = self.home / "pi"
        executable.write_text("#!/bin/sh\n" + "test \"$1 $2\" = '--mode json' || exit 8\n" +
                              "echo '" + json.dumps(pi()) + "'\nexit 3\n")
        executable.chmod(0o700)
        env = dict(os.environ, PATH=str(self.home))
        cmd = [sys.executable, "-B", str(base.HERE / "yunxiao_cli.py"), "task-usage",
               "run", "pi", "--no-session", "-p", "PRIVATE PROMPT"]
        for _ in range(2):
            result = subprocess.run(cmd, env=env, cwd=self.home, capture_output=True, text=True)
            self.assertEqual(result.returncode, 3, result.stderr)
            self.assertEqual(json.loads(result.stdout), pi())
        self.write(done())
        row, = usage.report()["items"]
        self.assertEqual((row["totalTokens"], row["agentRecords"]), (140, 1))
        self.assertNotIn(b"PRIVATE", usage._database().read_bytes())

    def test_resume_without_per_request_counters_and_truncated_output(self):
        self.bind()
        old = {"conversation_id": "fake-old-session", "usage": {"total_tokens": 999}}
        cmd = command("pi", "p1", {"type": "turn_end", "message": pi()["message"]})
        cmd["payload"]["item"]["aggregated_output"] += "\n... 5000 tokens truncated ..."
        self.write(command("agy", "a1", old, args="--continue --output-format json"),
                   command("kimi", "k1", {"type": "usage.record", "usageScope": "session",
                                          "usage": {"total_tokens": 800}}),
                   cmd, cmd, done())
        row, = usage.report()["items"]
        self.assertEqual((row["totalTokens"], row["agentRecords"]), (140, 3))
        self.assertEqual((row["partialTokenRecords"], row["missingTokenRecords"]), (1, 2))
        partial, = [r for r in row["byAgent"] if r["partialTokenRecords"]]
        self.assertEqual(partial["agent"], "pi")

    @unittest.skipIf(os.name == "nt", "Uses temporary POSIX executables")
    def test_runner_kimi_and_agy_mirrors_preserve_attribution(self):
        self.bind()
        kimi = {"type": "usage.record", "model": "shared", "requestId": "k1",
                "usage": {"inputOther": 10, "inputCacheRead": 12, "inputCacheCreation": 8, "output": 10}}
        stream = [kimi, kimi, {"type": "result", "usage": {"total_tokens": 40}}]
        agy = {"conversation_id": "private-agent-session", "model": "shared", "response": "PRIVATE",
               "usage": {"input_tokens": 40, "output_tokens": 20, "total_tokens": 60}}
        for agent, fmt, data in [("kimi", "stream-json", "\n".join(map(json.dumps, stream))),
                                 ("agy", "json", json.dumps(agy, indent=2))]:
            executable = self.home / agent
            executable.write_text('#!/bin/sh\n' + f'test "$1 $2" = "--output-format {fmt}" || exit 9\n' +
                                  "echo '" + data + "'\n")
            executable.chmod(0o700)
            cmd = [sys.executable, "-B", str(base.HERE / "yunxiao_cli.py"),
                   "task-usage", "run", agent, "-p", "PRIVATE PROMPT"]
            env = dict(os.environ, HOME=str(self.home), PATH=str(self.home))
            result = subprocess.run(cmd, env=env, cwd=self.home, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), data)
            # The shell completion for the wrapper itself must never be tallied again.
            event = command(agent, "wrapper-"+agent)
            event["payload"]["item"].update(command=cmd, aggregated_output=data)
            self.write(event)
        self.write(done())
        row, = usage.report(details=True)["items"]
        self.assertEqual((row["totalTokens"], row["durationMs"], row["agentRecords"]), (200, 2100, 2))
        self.assertEqual({r["agent"]: r["totalTokens"] for r in row["byAgent"]},
                         {"codex": 100, "kimi": 40, "agy": 60})
        self.assertEqual({r["model"]: r["totalTokens"] for r in row["byModel"]},
                         {"model-a": 100, "shared": 100})
        self.assertEqual({r["yunxiaoUserId"] for r in row["turns"]}, {"yx-1"})
        self.assertNotIn(b"PRIVATE", usage._database().read_bytes())

    def test_unbound_or_unsupported_invocation_never_runs_a_command(self):
        from yunxiao_core.usage_agents import run
        with patch("subprocess.Popen", side_effect=AssertionError):
            for agent, args in (("kimi", ["-p", "prompt"]), ("agy", []), ("not-an-agent", ["-p", "x"]),
                                ("pi", ["--mode", "text", "-p", "prompt"])):
                with self.assertRaises(ValueError):
                    run(agent, args)
        self.assertFalse(usage._database().exists())

    def test_agy_multi_model_steps_must_reconcile_with_final_total(self):
        self.bind()
        logs = self.home/".gemini/antigravity-cli/brain/conv/.system_generated/logs"
        logs.mkdir(parents=True)
        steps = [{"type": "PLANNER_RESPONSE", "step_index": i, "created_at": 101000+i,
                  "model": model, "input_tokens": 20, "cache_read_tokens": 10, "output_tokens": 5}
                 for i, model in enumerate(("model-a", "model-b"))]
        (logs/"transcript_full.jsonl").write_text("".join(json.dumps(r)+"\n" for r in steps))
        raw = {"conversation_id": "conv", "usage": {"total_tokens": 70}}
        self.write(command("agy", "a1", raw), command("agy", "a1", raw), done())
        with patch.object(Path, "home", return_value=self.home):
            row, = usage.report()["items"]
        self.assertEqual(row["totalTokens"], 170)
        self.assertEqual({r["model"]: r["totalTokens"] for r in row["byModel"]},
                         {"model-a": 135, "model-b": 35})
        self.write(*start("second", at=200), tokens(2),
                   command("agy", "a2", {"conversation_id": "conv", "usage": {"total_tokens": 110}},
                           at=200100, end=202000), done("second"))
        for step in steps:
            step.update(created_at=201000, step_index=step["step_index"]+2)
        (logs/"transcript_full.jsonl").write_text("".join(json.dumps(r)+"\n" for r in steps))
        with patch.object(Path, "home", return_value=self.home):
            row, = usage.report()["items"]
        self.assertEqual(row["totalTokens"], 380)
        self.assertEqual(next(r["totalTokens"] for r in row["byModel"] if r["model"] is None), 110)

    def test_runner_keeps_starting_account_when_parent_switches_during_command(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import MagicMock
        from yunxiao_core.usage_agents import run
        self.bind()

        def finish_parent(*args, **kwargs):
            self.write(done(), *start("second", at=200), tokens(2))
            self.who.return_value = "yx-2"
            usage.start(BETA, "org", "")
            return MagicMock(stdout=[json.dumps(pi()).encode()], returncode=0)

        with patch("subprocess.Popen", side_effect=finish_parent), redirect_stdout(io.StringIO()):
            self.assertEqual(run("pi", ["-p", "PRIVATE"]), 0)
        self.write(done("second"))
        first, second = usage.report(details=True)["items"]
        self.assertEqual((first["totalTokens"], second["totalTokens"]), (140, 100))
        self.assertEqual({t["yunxiaoUserId"] for t in first["turns"]}, {"yx-1"})
        self.assertEqual(second["byUser"][0]["yunxiaoUserId"], "yx-2")
        parent, child = first["turns"]
        self.assertEqual(child["parentEventId"], parent["eventId"])
