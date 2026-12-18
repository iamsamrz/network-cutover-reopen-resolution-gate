"""Rebuild released two-site evidence and replay four resolution outcomes."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

GATE = Path(__file__).resolve().parents[1] / "resolution.py"


def run(script, *args, code=0):
    result = subprocess.run([sys.executable, str(script), *map(str, args)], text=True,
                            capture_output=True, check=False)
    if result.returncode != code:
        raise RuntimeError(f"{script.name}: expected {code}, got {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def replay(args):
    root = args.output
    root.mkdir()
    history = root / "triage"
    run(args.triage.parent / "examples/two_site.py", "--watch", args.watch,
        "--closeout", args.closeout, "--verifier", args.verifier, "--stability", args.stability,
        "--tracker", args.tracker, "--reconciler", args.reconciler, "--analyzer", args.analyzer,
        "--evaluator", args.evaluator, "--output", history)
    watch = history / "watch"
    approved = args.analyzer.parent / "examples/label-only/restore/restored-baseline"
    reports = root / "reports"
    reports.mkdir()
    for case, origin, path, decision, code in (
        ("recovered", "failed", "closeout/failed-pack", "resolved", 0),
        ("stale", "stale", "closeout/stale-pack", "keep_open", 1),
        ("drift", "drift", "drift-pack", "keep_open", 1),
        ("mixed", "failed", "closeout/failed-pack", "invalid_evidence", 2),
    ):
        source = watch / path
        observations = root / f"{case}-observations.json"
        observations.write_text(json.dumps({
            "site_a_bgp": {"value": "established", "observed_at": "2026-12-20T04:13:15Z"},
            "site_b_optics": {"value": "up", "observed_at": "2026-12-20T04:08:00Z" if case == "stale"
                             else "2026-12-20T04:13:30Z"},
        }), encoding="utf-8")
        reconciled = root / f"{case}-reconciled"
        restore_time = "2026-12-20T04:00:01Z" if case == "mixed" else "2026-12-20T04:00:00Z"
        active = watch / "changed-baseline" if case == "drift" else approved
        evidence_code = int(case in {"stale", "drift"})
        run(args.reconciler, "--approval", source / "approval.json", "--expected", approved, "--active", active,
            "--observations", observations, "--rules", args.reconciler.parent / "examples/rules.json",
            "--evaluator", args.evaluator, "--restored-at", restore_time, "--at", "2026-12-20T04:14:00Z",
            "--output", reconciled, code=evidence_code)
        pack = root / f"{case}-pack"
        run(args.verifier, "build", "--approval", source / "approval.json", "--reconciliation", reconciled / "verdict.json",
            "--output", pack, code=evidence_code)
        output = reports / case
        result = json.loads(run(GATE, "--verifier", args.verifier, "--triage", history / "reports" / origin / "actions.json",
                                "--finding-pack", source, "--followup", pack, "--output", output, code=code))
        assert result["status"] == decision, case
        if code == 2:
            assert "mixed restores" in result["error"] and not output.exists()
            (reports / "mixed.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        else:
            assert result == json.loads((output / "verdict.json").read_bytes()), case
            receipt = (output / "resolution.md").read_text(encoding="utf-8")
            item, = result["actions"]
            assert decision.replace("_", " ").upper() in receipt and item["status"] == decision, case
            if case == "recovered":
                assert item["check"] == "Site A routing neighbor" and item["observed"] == "established"
                assert "Start a fresh stability window" in receipt
            elif case == "stale":
                assert item["check"] == "Site B optics" and item["reason"] == "Observation is stale"
            else:
                assert [(row["change"], row["report"]) for row in result["report_changes"]] == [
                    ("modified", "summary.json")]
                assert "Modified: summary.json" in receipt
        print(f"{case}: {decision}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("triage", "watch", "closeout", "verifier", "stability", "tracker", "reconciler", "analyzer", "evaluator", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    replay(parser.parse_args())
