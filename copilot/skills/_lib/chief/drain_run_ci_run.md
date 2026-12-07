Issue: __REF__, a red-CI issue (__KIND__): the pipeline on the project's default branch turned red, and the chief's drain opened this issue for it. There is no plan gate for this run: build straight away.

1. Read the issue for the first failing pipeline, then the repo's own instructions. Read the failed job's log with `glab ci trace` or the pipeline page.
2. Fix the cause in this repo, with a regression test proven to fail on the pre-fix code where the failure is a code bug. If the cause is outside this repo (a shared pipeline file, a runner), change nothing here: note the failing job and why on the issue, then stop.
3. Never re-run a pipeline to make it green. Verify with the repo's own gate (and its e2e routing via /e2e); the next pipeline on the default branch is the proof.
4. Ship through /issue-finish (squash merge on green) with "Part of" in the merge request, not "Closes": close the issue only once the next default-branch pipeline passes. Where the repo declares a safe restart recipe, use it after merge and confirm the new build is live.
5. End with a one-paragraph summary.
