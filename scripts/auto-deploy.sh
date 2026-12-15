#!/usr/bin/env bash
# Continuous deployment, pulled by the server: deploy origin/main when it moves
# and its CI is green, and go back to the previous commit if the deploy fails.
#
#   scripts/auto-deploy.sh      run by the autodeploy@ systemd timer, every 2 min
#
# Pulled rather than pushed because the server has no open port and the
# repository is public: a self-hosted Actions runner would let a pull request
# run code here.
#
# One tick:
#   1. origin/main is the commit last deployed, or it already failed → exit
#   2. its GitHub checks are still running                         → exit, next tick
#   3. a check failed                                              → remember it, exit
#   4. the repository's busy hook says a job is running            → exit, next tick
#      (deferred at most AUTODEPLOY_MAX_DEFER seconds, 6 h by default)
#   5. fast-forward, run scripts/deploy.sh (build, restart, health gate)
#   6. on failure: back to the previous commit, deploy.sh again, exit 1
#
# A commit that failed is not retried; push a fix and the new commit is tried.
# Each attempt is recorded as a GitHub deployment (repository → Deployments).
# This file is the same in every repository that deploys this way.
set -euo pipefail
cd "$(dirname "$0")/.."

BRANCH="${AUTODEPLOY_BRANCH:-main}"
DEPLOY="${AUTODEPLOY_CMD:-scripts/deploy.sh}"
STATE="$(git rev-parse --absolute-git-dir)"
FAILED_FILE="$STATE/autodeploy-failed"
# The commit last deployed, written by deploy.sh (and below) on success. HEAD is
# not enough: a manual `git pull` moves HEAD without deploying, and the timer
# then sees nothing new (data-ingest #53: #42 sat undeployed for ten days).
DEPLOYED_FILE="$STATE/deployed-commit"
# Optional: a command that prints what is running and exits 0 while a restart
# would kill work in progress (data-ingest: a backfill in an Airflow task). The
# deploy then waits for a tick where it exits non-zero, at most MAX_DEFER
# seconds after it was first deferred, then goes ahead anyway.
BUSY="${AUTODEPLOY_BUSY_CMD:-scripts/deploy-busy.sh}"
MAX_DEFER="${AUTODEPLOY_MAX_DEFER:-21600}"
DEFER_FILE="$STATE/autodeploy-deferred"

log() { echo "[autodeploy] $*"; }
short() { git rev-parse --short "$1"; }

exec 9>"$STATE/autodeploy.lock"
flock -n 9 || exit 0

git fetch --quiet origin "$BRANCH" 2>/dev/null || {
  log "git fetch failed (offline?), next tick"
  exit 0
}
head="$(git rev-parse HEAD)"
# No record yet (first tick after this change): assume HEAD is what runs.
current="$(cat "$DEPLOYED_FILE" 2>/dev/null || echo "$head")"
target="$(git rev-parse FETCH_HEAD)"
[[ "$target" == "$current" ]] && exit 0
[[ "$(cat "$FAILED_FILE" 2>/dev/null)" == "$target" ]] && exit 0

# ── Is this checkout in a state to deploy? ───────────────────────────────────
branch="$(git rev-parse --abbrev-ref HEAD)"
if [[ "$branch" != "$BRANCH" ]]; then
  log "on branch '$branch', not '$BRANCH': not deploying $(short "$target")"
  exit 0
fi
if ! git diff --quiet || ! git diff --cached --quiet; then
  log "uncommitted changes to tracked files: not deploying $(short "$target")"
  exit 0
fi
if ! git merge-base --is-ancestor "$head" "$target" ||
  ! git merge-base --is-ancestor "$current" "$target"; then
  log "origin/$BRANCH ($(short "$target")) is not ahead of $(short "$current"): not deploying"
  exit 0
fi
[[ "$head" == "$target" ]] && log "$(short "$target") pulled by hand but never deployed: deploying it"

# ── CI gate ──────────────────────────────────────────────────────────────────
repo="$(git remote get-url origin | sed -E 's#^(git@github\.com:|https://github\.com/)##; s#\.git$##')"
checks="$(gh api "repos/$repo/commits/$target/check-runs?per_page=100" \
  --jq '.check_runs[] | "\(.status) \(.conclusion) \(.name)"' 2>/dev/null)" || {
  log "GitHub unreachable, next tick"
  exit 0
}
if [[ -z "$checks" ]]; then
  log "$(short "$target"): no CI run yet"
  exit 0
fi
if grep -qv '^completed ' <<<"$checks"; then
  log "$(short "$target"): CI still running"
  exit 0
fi
bad="$(grep -Ev '^completed (success|skipped|neutral) ' <<<"$checks" || true)"
if [[ -n "$bad" ]]; then
  echo "$target" >"$FAILED_FILE"
  log "$(short "$target"): CI failed, not deploying:"
  log "$bad"
  exit 0
fi

# ── Busy gate ────────────────────────────────────────────────────────────────
if [[ -x "$BUSY" ]] && busy="$("$BUSY" 2>/dev/null)"; then
  read -r deferred_target deferred_since 2>/dev/null <"$DEFER_FILE" || true
  if [[ "${deferred_target:-}" != "$target" ]]; then
    deferred_since="$(date +%s)"
    echo "$target $deferred_since" >"$DEFER_FILE"
  fi
  waited=$(($(date +%s) - deferred_since))
  if ((waited < MAX_DEFER)); then
    log "$(short "$target"): deferred, running: $busy (waited ${waited}s of ${MAX_DEFER})"
    exit 0
  fi
  log "$(short "$target"): busy for ${waited}s, deploying anyway; interrupted: $busy"
fi
rm -f "$DEFER_FILE"

# ── Deploy, and roll back if it fails ────────────────────────────────────────
# Best effort: a deploy must not depend on GitHub recording it.
deployment="$(gh api -X POST "repos/$repo/deployments" --input - --jq .id 2>/dev/null <<JSON || true
{"ref": "$target", "environment": "production", "auto_merge": false, "required_contexts": []}
JSON
)"
report() {
  [[ -n "$deployment" ]] || return 0
  gh api -X POST "repos/$repo/deployments/$deployment/statuses" \
    -f state="$1" -f description="$2" >/dev/null 2>&1 || true
}

log "deploying $(short "$current") → $(short "$target")"
report in_progress "deploying"
git merge --quiet --ff-only "$target"
if DEPLOY_NO_PULL=1 "$DEPLOY"; then
  echo "$target" >"$DEPLOYED_FILE"
  rm -f "$FAILED_FILE"
  report success "deployed $(short "$target")"
  log "✓ deployed $(short "$target")"
  exit 0
fi

echo "$target" >"$FAILED_FILE"
log "✗ deploy of $(short "$target") failed, rolling back to $(short "$current")"
git reset --quiet --keep "$current"
if DEPLOY_NO_PULL=1 "$DEPLOY"; then
  report failure "deploy failed, rolled back to $(short "$current")"
  log "rolled back to $(short "$current")"
  exit 1
fi
report error "deploy failed, and so did the rollback to $(short "$current")"
log "✗ rollback to $(short "$current") failed too: the stack needs a hand"
exit 2
