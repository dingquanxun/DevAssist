import copy
import unittest

from yunxiao_core.effort import audit, reconcile


class FakeAPI:
    def __init__(
        self,
        form=None,
        recs=None,
        *,
        mutate_old=False,
        extra_match=False,
        timeout=False,
        drift_on_read=False,
    ):
        self.form = form if form is not None else {
            "id": "T",
            "serialNumber": "T",
            "estimate": "12",
            "actual": "4",
            "rollupEstimate": "12",
            "rollupActual": "4",
        }
        self.recs = recs if recs is not None else [{
            "id": "old",
            "owner": {"id": "other"},
            "actualTime": "4.0",
            "gmtStart": "2026-01-01",
            "gmtEnd": "2026-01-01",
            "description": "x",
        }]
        self.mutate_old = mutate_old
        self.extra_match = extra_match
        self.timeout = timeout
        self.drift_on_read = drift_on_read
        self.reads = 0
        self.calls = []

    def me(self):
        return "me"

    def get(self, key):
        return copy.deepcopy(self.form)

    def records(self, key):
        self.reads += 1
        if self.drift_on_read and self.reads >= 2:
            self.recs[0]["actualTime"] = "5.0"
        return copy.deepcopy(self.recs)

    def add(self, key, hours, date, description):
        self.calls.append((key, str(hours), date, description))
        if self.timeout:
            raise TimeoutError("写入超时")
        new_id = f"new-{len(self.calls)}"
        val = float(hours)
        rec = {
            "id": new_id,
            "owner": {"id": "me"},
            "actualTime": val,
            "gmtStart": f"{date} 09:00:00",
            "gmtEnd": f"{date} 18:00:00",
            "description": description,
        }
        self.recs.append(rec)
        if self.extra_match:
            dup = copy.deepcopy(rec)
            dup["id"] = f"{new_id}-dup"
            self.recs.append(dup)
        if self.mutate_old:
            self.recs[0]["actualTime"] = "4.5"
        total = sum(float(r.get("actualTime") or 0) for r in self.recs)
        self.form["actual"] = str(total)
        self.form["rollupActual"] = str(total)
        return new_id


class EffortSafetyTest(unittest.TestCase):
    def _run(self, api, **kw):
        params = dict(
            personal_target="6",
            task_target="10",
            date="2026-01-02",
            description="y",
            apply=True,
        )
        params.update(kw)
        return reconcile(api, "T", **params)

    def test_write_success_and_idempotent_second_run(self):
        api = FakeAPI()
        res1 = self._run(api)
        self.assertEqual(res1["status"], "written")
        self.assertEqual(float(res1["added"]), 6.0)
        self.assertEqual(res1["recordId"], "new-1")
        res2 = self._run(api)
        self.assertEqual(float(res2.get("added", 0)), 0.0)
        self.assertEqual(len(api.calls), 1)

    def test_block_when_remaining_task_budget_insufficient(self):
        api = FakeAPI()
        res = self._run(api, task_target="9")
        self.assertEqual(res["status"], "failed")
        self.assertEqual(api.calls, [])

    def test_block_on_dirty_inputs_and_prewrite_drift(self):
        cases = [
            FakeAPI(form={"id": "T", "serialNumber": "T", "estimate": "12", "actual": "5", "rollupEstimate": "12", "rollupActual": "5"}),
            FakeAPI(recs=[{"id": "old", "owner": {"id": "other"}, "actualTime": "2.0"}, {"id": "old", "owner": {"id": "other"}, "actualTime": "2.0"}]),
            FakeAPI(recs=[{"id": "old", "owner": {"id": "other"}}]),
            FakeAPI(recs=[{"id": "old", "actualTime": "4.0"}]),
            FakeAPI(drift_on_read=True),
        ]
        for api in cases:
            res = self._run(api)
            self.assertEqual(res["status"], "failed")
            self.assertEqual(api.calls, [])

    def test_pending_recheck_on_postwrite_anomalies(self):
        for flag in ("mutate_old", "extra_match", "timeout"):
            api = FakeAPI(**{flag: True})
            res = self._run(api)
            self.assertEqual(res["status"], "pending_recheck")

    def test_missing_estimate_allowed_and_task_only_blocked(self):
        api_no_est = FakeAPI(form={"id": "T", "serialNumber": "T", "actual": "4", "rollupActual": "4"})
        self.assertEqual(self._run(api_no_est)["status"], "written")
        api_task_only = FakeAPI()
        res = self._run(api_task_only, personal_target=None)
        self.assertEqual(res["status"], "failed")
        self.assertEqual(api_task_only.calls, [])

    def test_audit_deduplicates_identical_records(self):
        api = FakeAPI()
        api.recs.append(copy.deepcopy(api.recs[0]))
        report = audit(api, ["T", "T"])
        self.assertEqual(float(report["items"][0]["detail"]["total"]), 4.0)


if __name__ == "__main__":
    unittest.main()
