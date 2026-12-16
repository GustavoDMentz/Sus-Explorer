#!/usr/bin/env bash
# Repository controls that only an administrator of the GitHub repository can set.
#   scripts/github_protection.sh            shows the exact API calls (nothing changes)
#   scripts/github_protection.sh --verify   reads the current state; exit 1 if anything is missing
#   scripts/github_protection.sh --apply    applies them (requires admin on the repository)
# Public repositories get all of these on the free plan. On a private repository,
# secret scanning and push protection need GitHub Advanced Security, and branch
# protection needs a paid plan.
set -euo pipefail
repo="${GITHUB_REPOSITORY:-GustavoDMentz/Sus-Explorer}"
branch="${PROTECTED_BRANCH:-master}"
mode="${1:-}"
checks='["Testes e integração PostgreSQL 17","Segurança de dependências e código","Contêineres, isolamento e backup"]'

protection=$(cat <<JSON
{"required_status_checks": {"strict": true, "contexts": $checks},
 "enforce_admins": true,
 "required_pull_request_reviews": {"required_approving_review_count": 1, "dismiss_stale_reviews": true},
 "required_conversation_resolution": true,
 "restrictions": null, "allow_force_pushes": false, "allow_deletions": false}
JSON
)
analysis='{"security_and_analysis": {"secret_scanning": {"status": "enabled"}, "secret_scanning_push_protection": {"status": "enabled"}}}'

if [ "$mode" = "--verify" ]; then
  missing=0
  state=$(gh api "repos/$repo" --jq '.security_and_analysis | [.secret_scanning.status, .secret_scanning_push_protection.status, .dependabot_security_updates.status] | @tsv')
  read -r scanning push updates <<<"$state"
  [ "$scanning" = enabled ] || { echo "secret scanning: $scanning"; missing=1; }
  [ "$push" = enabled ] || { echo "push protection: $push"; missing=1; }
  [ "$updates" = enabled ] || { echo "Dependabot security updates: $updates"; missing=1; }
  gh api "repos/$repo/vulnerability-alerts" >/dev/null 2>&1 || { echo "alertas do Dependabot: desativados"; missing=1; }
  if ! rules=$(gh api "repos/$repo/branches/$branch/protection" 2>/dev/null); then
    echo "proteção de $branch: ausente"; missing=1
  else
    [ "$(jq -r '.required_pull_request_reviews.required_approving_review_count // 0' <<<"$rules")" -ge 1 ] || { echo "revisão obrigatória: ausente"; missing=1; }
    [ "$(jq -r '.enforce_admins.enabled' <<<"$rules")" = true ] || { echo "regras não valem para administradores"; missing=1; }
    for check in "Testes e integração PostgreSQL 17" "Segurança de dependências e código" "Contêineres, isolamento e backup"; do
      jq -e --arg c "$check" '.required_status_checks.contexts | index($c)' <<<"$rules" >/dev/null || { echo "check obrigatório ausente: $check"; missing=1; }
    done
  fi
  [ $missing = 0 ] && echo "governança OK"
  exit $missing
fi

run() {
  if [ "$mode" = "--apply" ]; then "$@"; else printf 'gh'; printf ' %q' "${@:2}"; echo; fi
}
run gh api -X PATCH "repos/$repo" --input <(echo "$analysis")
run gh api -X PUT "repos/$repo/vulnerability-alerts"
run gh api -X PUT "repos/$repo/automated-security-fixes"
run gh api -X PUT "repos/$repo/branches/$branch/protection" --input <(echo "$protection")
[ "$mode" = "--apply" ] || { echo; echo "Corpo da proteção de $branch:"; echo "$protection"; echo "Nada foi alterado. Use --apply como administrador."; }
