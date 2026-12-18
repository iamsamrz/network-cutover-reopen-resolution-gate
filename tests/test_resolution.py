import unittest

import resolution

FOUND = "2026-12-20T04:12:00Z"
FOLLOWUP = "2026-12-20T04:14:00Z"
CHECK = "Site A routing neighbor"


def pack(evaluated, check_status, observed, observed_at):
    row = {"check": CHECK, "status": check_status, "reason": "Matches expectation" if check_status == "pass"
           else "Observation is stale", "expected": "established", "observed": observed,
           "observed_at": observed_at, "age_seconds": 60}
    return {
        "approval_verdict_sha256": "a" * 64, "approved_baseline_sha256": "b" * 64,
        "active_baseline_sha256": "b" * 64, "restored_at": "2026-12-20T04:00:00Z",
        "evaluated_at": evaluated, "status": "ready_to_file" if check_status == "pass" else "keep_open",
        "checks": [row], "open_checks": [] if check_status == "pass" else [row], "report_changes": [],
    }


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        self.source = pack(FOUND, "fail", "idle", "2026-12-20T04:11:00Z")
        self.latest = pack(FOLLOWUP, "pass", "established", "2026-12-20T04:13:00Z")
        self.digest = "c" * 64
        self.triage = {"decision": "reopen", "latest_evaluated_at": FOUND,
                       "approval_verdict_sha256": self.source["approval_verdict_sha256"], "actions": [
                           {"at": FOUND, "kind": "failed_check", "check": CHECK, "owner": "Routing team",
                            "expected": "established", "evidence_manifest_sha256": self.digest},
                       ]}

    def assess(self):
        return resolution.assess(self.triage, [(self.digest, self.source)], ("d" * 64, self.latest))

    def test_fresh_site_a_recovery_resolves(self):
        report = self.assess()
        self.assertEqual(report["status"], "resolved")
        self.assertEqual(report["actions"][0]["observed"], "established")
        self.assertIn("Start a fresh stability window", resolution.markdown(report))

    def test_old_passing_observation_cannot_clear_action(self):
        self.latest["checks"][0]["observed_at"] = FOUND
        report = self.assess()
        self.assertEqual(report["status"], "keep_open")
        self.assertIn("newer than the triage finding", report["actions"][0]["reason"])

    def test_failed_or_missing_followup_remains_open(self):
        self.latest = pack(FOLLOWUP, "pending", None, None)
        self.assertEqual(self.assess()["actions"][0]["reason"], "Observation is stale")
        self.latest["checks"].clear()
        self.assertIn("missing the assigned check", self.assess()["actions"][0]["reason"])

    def test_drift_requires_approved_fingerprint(self):
        changes = [{"change": "modified", "report": "summary.json"}]
        self.source["report_changes"] = changes
        self.triage["actions"][0].update(kind="baseline_drift", report_changes=changes)
        self.latest["report_changes"] = changes
        self.latest["active_baseline_sha256"] = "e" * 64
        self.latest["status"] = "keep_open"
        report = self.assess()
        self.assertIn("Modified: summary.json", resolution.markdown(report))
        self.assertEqual(report["status"], "keep_open")
        self.latest.update(report_changes=[], status="ready_to_file",
                           active_baseline_sha256=self.latest["approved_baseline_sha256"])
        self.assertEqual(self.assess()["status"], "resolved")

    def test_rejects_mismatched_evidence_or_chronology(self):
        with self.assertRaisesRegex(ValueError, "exactly the original evidence"):
            resolution.assess(self.triage, [], ("d" * 64, self.latest))
        self.latest["evaluated_at"] = FOUND
        with self.assertRaisesRegex(ValueError, "newer than the triage"):
            self.assess()
        self.latest["restored_at"] = "2026-12-20T04:00:01Z"
        with self.assertRaisesRegex(ValueError, "mixed restores"):
            self.assess()

    def test_healthy_assigned_check_does_not_hide_other_open_checks(self):
        self.latest["status"] = "keep_open"
        self.latest["open_checks"] = [{"check": "Site B optics", "reason": "Observation is stale"}]
        report = self.assess()
        self.assertEqual(report["status"], "keep_open")
        self.assertEqual(report["actions"][0]["status"], "resolved")
        self.assertIn("Site B optics", resolution.markdown(report))
