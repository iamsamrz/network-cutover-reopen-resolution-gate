import contextlib
import hashlib
import io
import json
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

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

    def test_cli_verifies_exact_packs_and_exports_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            paths = [root / name for name in ("original", "followup")]
            digests = []
            for path in paths:
                path.mkdir()
                raw = path.name.encode()
                (path / "SHA256SUMS").write_bytes(raw)
                digests.append(hashlib.sha256(raw).hexdigest())
            self.triage["actions"][0]["evidence_manifest_sha256"] = digests[0]
            actions = root / "actions.json"
            actions.write_text(json.dumps(self.triage))
            output = root / "result"
            args = ["--verifier", str(root / "verifier.py"), "--triage", str(actions),
                    "--finding-pack", str(paths[0]), "--followup", str(paths[1]), "--output", str(output)]
            responses = [CompletedProcess([], code, json.dumps(report), "")
                         for code, report in ((1, self.source), (0, self.latest))]
            with patch.object(resolution.subprocess, "run", side_effect=responses) as verifier:
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(resolution.main(args), 0, stdout.getvalue())
            self.assertEqual(json.loads(stdout.getvalue()), json.loads((output / "verdict.json").read_bytes()))
            self.assertIn("RESOLVED", (output / "resolution.md").read_text())
            self.assertEqual(verifier.call_count, 2)
            for call, path, digest in zip(verifier.call_args_list, paths, digests):
                self.assertEqual(call.args[0][-4:], ["--pack", str(path), "--manifest-sha256", digest])
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(resolution.main(args), 2)
            self.assertIn("output must be new", json.loads(stdout.getvalue())["error"])

    def test_rejects_failed_or_inconsistent_verifier(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "SHA256SUMS").write_bytes(b"fixture")
            for status, payload, message in (
                (2, '{"error":"checksum mismatch"}', "evidence verification failed"),
                (0, '{"status":"keep_open"}', "inconsistent verifier verdict"),
            ):
                with self.subTest(status=status), patch.object(
                    resolution.subprocess, "run", return_value=CompletedProcess([], status, payload, "")
                ), self.assertRaisesRegex(ValueError, message):
                    resolution.read_pack(root / "verify.py", root)

    def test_rejects_bad_approval_context_or_evidence_details(self):
        self.triage["decision"] = "no_action_needed"
        with self.assertRaisesRegex(ValueError, "with assigned actions"):
            self.assess()
        self.triage["decision"] = "reopen"
        self.triage["actions"][0]["at"] = "2026-12-20T04:11:00Z"
        with self.assertRaisesRegex(ValueError, "action timestamp disagrees"):
            self.assess()
        self.triage["actions"][0]["at"] = FOUND
        self.source["checks"][0]["status"] = "pass"
        with self.assertRaisesRegex(ValueError, "action disagrees with the original"):
            self.assess()
        self.source["checks"][0]["status"] = "fail"
        self.latest["checks"][0]["expected"] = "idle"
        with self.assertRaisesRegex(ValueError, "expected value changed"):
            self.assess()
        self.latest["checks"][0]["expected"] = "established"
        self.latest["checks"][0]["observed"] = "idle"
        with self.assertRaisesRegex(ValueError, "passing status disagrees"):
            self.assess()

    def test_gap_stays_open_and_unsupported_actions_are_rejected(self):
        action = self.triage["actions"][0]
        action["kind"] = "gap"
        self.assertIn("Review the original evidence gap", self.assess()["actions"][0]["reason"])
        action["kind"] = "unknown"
        with self.assertRaisesRegex(ValueError, "unsupported triage action"):
            self.assess()
        action.update(kind="baseline_drift", report_changes=[])
        with self.assertRaisesRegex(ValueError, "baseline action disagrees"):
            self.assess()

    def test_rejects_ambiguous_timestamps_and_duplicate_fields(self):
        for value in (None, "2026-12-20T04:12:00"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "UTC offset"):
                resolution.timestamp(value)
        with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            json.loads('{"status":"resolved","status":"keep_open"}', object_pairs_hook=resolution.unique_fields)

    def test_export_error_removes_partial_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            triage = root / "triage.json"
            triage.write_text(json.dumps(self.triage))
            output = root / "result"
            args = ["--verifier", "verify.py", "--triage", str(triage), "--finding-pack", "original",
                    "--followup", "followup", "--output", str(output)]
            write_text = Path.write_text

            def fail_json(path, data, **kwargs):
                if path.name == "verdict.json":
                    raise OSError("simulated write failure")
                return write_text(path, data, **kwargs)

            with patch.object(resolution, "read_pack", side_effect=[(self.digest, self.source), ("d" * 64, self.latest)]):
                with patch.object(Path, "write_text", fail_json), contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(resolution.main(args), 2)
            self.assertIn("simulated write failure", json.loads(stdout.getvalue())["error"])
            self.assertFalse(output.exists())
