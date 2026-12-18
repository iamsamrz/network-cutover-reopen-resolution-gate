"""Verify follow-up evidence for actions assigned by Network Cutover Reopen Triage."""

import argparse
from datetime import datetime, timezone
import hashlib
from html import escape
import json
from pathlib import Path
import shutil
import subprocess
import sys

CHECK_STATUSES = {"failed_check": "fail", "pending_check": "pending", "reused_observation": "pass"}


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamps require a UTC offset")
    result = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if result.utcoffset() is None:
        raise ValueError("timestamps require a UTC offset")
    return result.astimezone(timezone.utc)


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def read_pack(verifier, folder):
    digest = hashlib.sha256((folder / "SHA256SUMS").read_bytes()).hexdigest()
    result = subprocess.run([sys.executable, "-I", str(verifier.resolve()), "verify", "--pack", str(folder),
                             "--manifest-sha256", digest],
                            capture_output=True, text=True, timeout=90, check=False)
    if result.returncode not in (0, 1):
        raise ValueError(f"{folder}: evidence verification failed: {(result.stdout or result.stderr).strip()}")
    report = json.loads(result.stdout, object_pairs_hook=unique_fields)
    if report["status"] != ("ready_to_file" if result.returncode == 0 else "keep_open"):
        raise ValueError(f"{folder}: inconsistent verifier verdict")
    return digest, report


def identity(pack):
    return (pack["approval_verdict_sha256"], pack["approved_baseline_sha256"], timestamp(pack["restored_at"]))


def same_value(left, right):
    return type(left) is type(right) and left == right


def check_resolution(action, original, latest, evaluated):
    name = action["check"]
    prior = next((row for row in original["checks"] if row["check"] == name), None)
    if (prior is None or prior["status"] != CHECK_STATUSES[action["kind"]]
            or not same_value(prior["expected"], action["expected"])):
        raise ValueError(f"{name}: action disagrees with the original check evidence")
    current = next((row for row in latest["checks"] if row["check"] == name), None)
    if current is None:
        return False, "Follow-up pack is missing the assigned check.", {}
    details = {key: current[key] for key in ("expected", "observed", "observed_at", "age_seconds")}
    if not same_value(current["expected"], prior["expected"]):
        raise ValueError(f"{name}: expected value changed between evidence packs")
    if current["status"] != "pass":
        return False, current["reason"], details
    observed_at = timestamp(current["observed_at"])
    if observed_at > evaluated or not same_value(current["expected"], current["observed"]):
        raise ValueError(f"{name}: passing status disagrees with its verified observation")
    if observed_at <= timestamp(action["at"]):
        return False, "The passing observation must be newer than the triage finding.", details
    return True, "A fresh passing observation resolves the assigned check.", details


def assess(triage, findings, followup):
    actions = triage["actions"]
    if triage["decision"] not in {"reopen", "follow_up"} or not actions:
        raise ValueError("expected a triage verdict with assigned actions")
    by_digest = dict(findings)
    if len(by_digest) != len(findings) or set(by_digest) != {item["evidence_manifest_sha256"] for item in actions}:
        raise ValueError("supply exactly the original evidence packs referenced by the triage actions")
    followup_digest, latest = followup
    latest_identity = identity(latest)
    evaluated = timestamp(latest["evaluated_at"])
    if (triage["approval_verdict_sha256"] != latest_identity[0]
            or any(identity(pack) != latest_identity for pack in by_digest.values())):
        raise ValueError("mixed restores: follow-up and triage evidence describe different restores")
    if evaluated <= timestamp(triage["latest_evaluated_at"]):
        raise ValueError("follow-up evaluation must be newer than the triage verdict")

    resolutions = []
    for action in actions:
        original = by_digest[action["evidence_manifest_sha256"]]
        found_at = timestamp(action["at"])
        if found_at != timestamp(original["evaluated_at"]) or evaluated <= found_at:
            raise ValueError("action timestamp disagrees with the original evidence")
        kind = action["kind"]
        if kind in CHECK_STATUSES:
            resolved, reason, detail = check_resolution(action, original, latest, evaluated)
        elif kind == "baseline_drift":
            if not original["report_changes"] or original["report_changes"] != action["report_changes"]:
                raise ValueError("baseline action disagrees with original report changes")
            changes = latest["report_changes"]
            resolved = latest["active_baseline_sha256"] == latest_identity[1] and not changes
            reason = ("The active baseline now matches the approved restore." if resolved
                      else "Active baseline still differs from the approved restore.")
            detail = {"report_changes": changes}
        elif kind == "gap":
            resolved, reason, detail = False, "Review the original evidence gap before clearing this action.", {}
        else:
            raise ValueError(f"unsupported triage action: {kind}")
        resolutions.append({
            "kind": kind, "owner": action["owner"], "check": action.get("check"),
            "finding_at": found_at.isoformat(), "status": "resolved" if resolved else "keep_open",
            "reason": reason, **detail,
        })
    open_checks = latest["open_checks"]
    report_changes = latest["report_changes"]
    ready = all(row["status"] == "resolved" for row in resolutions) and latest["status"] == "ready_to_file"
    return {
        "status": "resolved" if ready else "keep_open",
        "approval_verdict_sha256": latest_identity[0],
        "approved_baseline_sha256": latest_identity[1],
        "restored_at": latest_identity[2].isoformat(),
        "followup_evaluated_at": evaluated.isoformat(),
        "followup_manifest_sha256": followup_digest,
        "actions": resolutions,
        "open_checks": open_checks,
        "report_changes": report_changes,
    }


def markdown(report):
    def safe(value):
        return "".join("\\" + char if char in "\\`*_{}[]|~" else char
                       for char in escape(" ".join(str(value).split()), quote=False))

    lines = ["# Cutover reopen resolution receipt", "", f"**{report['status'].replace('_', ' ').upper()}**",
             "", f"- Follow-up evaluation: {report['followup_evaluated_at']}",
             f"- Follow-up manifest SHA-256: `{report['followup_manifest_sha256']}`"]
    if report["status"] == "resolved":
        lines.extend(["", "Start a fresh stability window before closeout review."])
    for row in report["actions"]:
        subject = row["check"] or row["kind"].replace("_", " ").capitalize()
        lines.extend(["", f"## {safe(subject)}", "", f"- Owner: {safe(row['owner'])}",
                      f"- {row['status'].replace('_', ' ').capitalize()}. {safe(row['reason'])}"])
        if "observed" in row:
            lines.append(f"- Observed: {safe(row['observed'])} at {safe(row['observed_at'] or 'unavailable')}")
    if report["open_checks"]:
        lines.extend(["", "## Open site checks", ""])
        lines.extend(f"- {safe(row['check'])}. {safe(row['reason'])}" for row in report["open_checks"])
    if report["report_changes"]:
        lines.extend(["", "## Remaining baseline drift", ""])
        lines.extend(f"- {safe(row['change'].title())}: {safe(row['report'])}" for row in report["report_changes"])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("verifier", "triage", "followup", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--finding-pack", required=True, action="append", type=Path)
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        if output.exists() or any(output.is_relative_to(path.resolve()) for path in [*args.finding_pack, args.followup]):
            raise ValueError("output must be new and outside the evidence packs")
        triage = json.loads(args.triage.read_bytes(), object_pairs_hook=unique_fields)
        report = assess(triage, [read_pack(args.verifier, path) for path in args.finding_pack],
                        read_pack(args.verifier, args.followup))
        output.mkdir()
        try:
            (output / "resolution.md").write_text(markdown(report), encoding="utf-8")
            (output / "verdict.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        except (OSError, ValueError):
            shutil.rmtree(output)
            raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError,
            subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status": "invalid_evidence", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return int(report["status"] != "resolved")


if __name__ == "__main__":
    raise SystemExit(main())
