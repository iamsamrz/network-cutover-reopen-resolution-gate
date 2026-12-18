# Network Cutover Reopen Resolution Gate

[![Tests](https://github.com/iamsamrz/network-cutover-reopen-resolution-gate/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/iamsamrz/network-cutover-reopen-resolution-gate/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/iamsamrz/network-cutover-reopen-resolution-gate)](https://github.com/iamsamrz/network-cutover-reopen-resolution-gate/releases/latest)
[![MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Check whether a follow-up evidence pack clears actions assigned by [Reopen Triage](https://github.com/iamsamrz/network-cutover-reopen-triage). The gate verifies the original packs referenced by those actions and the follow-up pack offline. A resolved result starts a fresh stability review with the [Restore Stability Gate](https://github.com/iamsamrz/network-cutover-restore-stability-gate).

| Two-site case | Decision |
| --- | --- |
| Site A routing returns to established with a fresh observation | **Resolved** |
| Site B optics is still stale | **Keep open**, with the freshness reason |
| Active baseline still differs from the approved restore | **Keep open**, listing changed reports |
| Follow-up evidence belongs to a different restore | **Invalid evidence** |

## Quick start

From this checkout with Python 3.9 or later, fetch the pinned release versions and replay the fictional cases:

```bash
tools=$(mktemp -d)
for project in reopen-triage post-closeout-watch restore-closeout-gate restore-evidence-pack restore-stability-gate restore-follow-up-tracker restore-reconciler restore-impact-analyzer check-evaluator; do
  git clone --depth 1 --branch v1.0.0 "https://github.com/iamsamrz/network-cutover-$project.git" "$tools/$project" || break
done
python3 examples/two_site.py --triage "$tools/reopen-triage/triage.py" \
  --watch "$tools/post-closeout-watch/watch.py" --closeout "$tools/restore-closeout-gate/closeout.py" \
  --verifier "$tools/restore-evidence-pack/evidence_pack.py" --stability "$tools/restore-stability-gate/stability.py" \
  --tracker "$tools/restore-follow-up-tracker/tracker.py" --reconciler "$tools/restore-reconciler/reconciler.py" \
  --analyzer "$tools/restore-impact-analyzer/analyzer.py" --evaluator "$tools/check-evaluator/evaluator.py" \
  --output demo
cat demo/reports/recovered/resolution.md
```

For a single evaluation, see `python3 resolution.py --help`. Supply a trusted triage action list, each unique original `--finding-pack`, a newer `--followup` pack, and a trusted verifier. Pack identity is the approval digest, approved baseline fingerprint, and restore timestamp. A passing site check must have an observation after its triage finding. A baseline action clears when the active fingerprint matches the approved restore. Evidence gaps require manual review.

Valid runs write `resolution.md` and `verdict.json` to a new folder. Exit 0 means resolved. Exit 1 means keep open. Invalid evidence exits 2 with a JSON diagnostic.

Run unit tests with `python3 -m unittest discover -s tests -v`. CI runs Python 3.9 and 3.14, regenerates the two-site replay, and uploads its reports.

CI also enforces 95% combined line and branch coverage for the resolution CLI. To measure it locally with Python 3.14, install `coverage==7.15.4`, run `python -m coverage run --branch --source=resolution -m unittest discover -s tests -v`, then run `python -m coverage report -m --precision=2`.

[Changelog](CHANGELOG.md)
