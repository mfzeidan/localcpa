---
name: end-of-session-handoff
description: >-
  End-of-session repository hygiene, verification, documentation sync, and
  structured handoff artifact generator for LocalCPA maintainers. Use at the end
  of any engineering or release session, when wrapping up work, or when asked to
  keep the repo in order and preserve context for future agents.
---

# LocalCPA End-of-Session Hygiene & Handoff

Run this checklist before closing out any substantial engineering or release session so the repository stays spotless and the next agent starts with zero blind spots.

## Step 1: Repository, Worktree & Process Hygiene
Run a quick sweep and fix anything dirty:
```bash
git status -s
git branch -a
git worktree list
lsof -i :8742 2>/dev/null || true
```
Check each item:
- **Working tree clean:** No stray scratch files, lockfiles (`uv.lock`), `.DS_Store`, or half-baked edits left uncommitted on `main`.
- **Stale worktrees/branches:** Remove merged/finished subagent worktrees (`git worktree remove ...` + `git branch -d ...`) so future agents are not confused by obsolete branches.
- **Sync check:** Confirm `git rev-list --left-right --count HEAD...@{u}` is `0 0` (or explicitly note unpushed commits in the handoff).
- **Zero orphan servers:** Ensure no stale local `LocalCPA` process is holding port `8742`; clean up large `/tmp/localcpa-*` download staging folders if no longer needed.
- **Disk space check:** Verify `df -h /System/Volumes/Data` has healthy headroom (delete any leftover multi-GB ISOs/DMGs in `~/Downloads` if confirmed with the user).

## Step 2: Final Verification Proof & Green GitHub Badge Check
Confirm the exact test count, live release status, and **100% green GitHub Actions check status on `origin/main`** (never leave the GitHub repo homepage showing a Red `X` after pushing):
```bash
PYTHONPATH=src python3 -m unittest discover -s tests -q
git log -n 5 --oneline
gh release list --limit 3
gh api repos/mozap01/localcpa/commits/HEAD/check-runs --jq '[.check_runs[] | select(.conclusion != "success" and .conclusion != "skipped") | {name, status, conclusion}]'
```
Never report a handoff as green without running the suite after the last commit and verifying `0` failed/cancelled GitHub check-runs whenever `HEAD` is pushed.

## Step 3: Documentation & Invariant Drift Audit
Ask three quick questions before writing the handoff:
1. Did we hit a subtle platform/packaging/security gotcha (e.g., Windows ACLs, PyInstaller hooks, `pywebview` internals, CSP rules)? If yes, record the invariant in `AGENTS.md` and/or `deployments/README.md` so future agents never rediscover it the hard way.
2. Are end-user CPA skills (`skills/`) strictly separated from repo-maintainer skills (`.agents/skills/`)?
3. If a release shipped, are `README.md`, `deployments/README.md`, and `AGENTS.md` consistent with the current version and tooling?

## Step 4: Write Structured Handoff Artifact
Create `<artifactDir>/handoff_<short_topic>.md` containing:
1. **Snapshot Header:** Conversation link, repo path, `main` commit SHA, working tree status, live GitHub Release / PyPI / MCP tag, and exact `unittest` pass count (`N/N`).
2. **What Shipped / Changed This Session:** Concise bullets with exact file paths, commits, and verification evidence (macOS `.app`, Windows CI, UTM Windows 11 VM).
3. **Reusable Tooling & Skills Added/Updated:** Direct paths to `deployments/`, `.agents/skills/`, and `AGENTS.md` updates.
4. **Guardrails for the Next Agent:** Concrete "do not break" invariants discovered or reinforced this session.
5. **Ordered Next Tracks:** Clear prioritized follow-ups plus a 2-sentence starter prompt the user can paste into a fresh session.
