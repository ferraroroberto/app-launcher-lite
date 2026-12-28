"""Package sync: move every repo that pins a versioned fleet package to a new version.

Modelled on Sync all and Publish all: one run at a time, one repo at a time, with a
result per repo (merged, open, failed, skipped, unknown or current) and a reason. Each
repo's own gate decides and every pass whose release has a changelog entry merges, majors included; a session mid-turn skips its repo and nothing
restarts unasked.
Reference: docs/jobs/package-sync.md.
"""
