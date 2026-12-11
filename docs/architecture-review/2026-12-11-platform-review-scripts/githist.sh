#!/bin/bash
# Git-history measurements. Usage: githist.sh <repo>   (read-only: log/rev-list/show/patch-id only)
# No names or emails are printed: authorship is reported as counts and shares.
cd "$1" || exit 1
B=main
echo "== head"; git rev-parse $B; git log -1 --format=%cI $B
echo "== commits total / merges / first / last"
git rev-list --count $B; git rev-list --count --merges $B; git log --reverse --format=%cI $B | head -1; git log -1 --format=%cI $B
echo "== distinct author identities (by email) and share of top identities"
git log --format=%ae $B | sort | uniq -c | sort -rn | awk '{n++; t+=$1; c[n]=$1} END{printf "identities=%d total=%d", n, t; for(i=1;i<=n&&i<=5;i++) printf " share%d=%.1f%%", i, 100*c[i]/t; print ""}'
echo "== commits per month"
git log --format=%cd --date=format:%Y-%m $B | sort | uniq -c | tr '\n' ' '; echo
echo "== AI co-author trailer (Co-Authored-By naming claude/copilot/cursor/codex/gpt/gemini/aider/devin/opencode/anthropic/openai)"
AI='co-authored-by:.*(claude|copilot|cursor|codex|gpt|gemini|aider|devin|opencode|anthropic|openai|kilo|qoder|crush)'
TOT=$(git rev-list --count $B)
AIC=$(git log --format='%H%x00%B%x01' $B | tr '\n' ' ' | tr '\001' '\n' | grep -ciE "$AI")
echo "ai_trailer_commits=$AIC of $TOT"
echo "second way (git log --grep):"; git log -i -E --grep="$AI" --format=%H $B | wc -l
echo "any co-authored-by at all:"; git log -i --grep='co-authored-by:' --format=%H $B | wc -l
echo "== first commit that adds a CI workflow"
CI=$(git log --diff-filter=A --format=%H --reverse $B -- .github/workflows | head -1); git log -1 --format='%h %cI' $CI
PRE=$(git rev-list --count $CI^ 2>/dev/null); echo "commits_before_ci=$PRE commits_from_ci=$((TOT-PRE))"
echo "ai trailer before CI:"; git log -i -E --grep="$AI" --format=%H $CI^ | wc -l
echo "ai trailer from CI on:"; git log -i -E --grep="$AI" --format=%H $CI^..$B | wc -l
echo "== first commit date, commits, author identities per top-level dir at HEAD"
for d in $(git ls-tree -d --name-only $B); do
  printf "%-16s first=%s commits=%s identities=%s\n" "$d" "$(git log --reverse --format=%cs $B -- "$d" | head -1)" "$(git rev-list --count $B -- "$d")" "$(git log --format=%ae $B -- "$d" | sort -u | wc -l | tr -d ' ')"
done
echo "== top-level dirs ever present in history but absent at HEAD (retired), with last-seen date"
git log --name-only --format= $B | awk -F/ 'NF>1{print $1}' | sort -u > /tmp/claude/_ever 2>/dev/null || git log --name-only --format= $B | awk -F/ 'NF>1{print $1}' | sort -u > "$TMPDIR/_ever"
EV="/tmp/claude/_ever"; [ -f "$EV" ] || EV="$TMPDIR/_ever"
for d in $(comm -23 "$EV" <(git ls-tree -d --name-only $B | sort)); do
  printf "%-28s first=%s last=%s\n" "$d" "$(git log --reverse --format=%cs $B -- "$d" | head -1)" "$(git log -1 --format=%cs $B -- "$d")"
done
echo "== release branch vs remote"
git rev-list --left-right --count origin/main...$B
git log -1 --format='origin/main tip date %cI' origin/main
echo "== drift of every other branch vs main (behind main / ahead of main), tip date"
for b in $(git for-each-ref --format='%(refname:short)' refs/heads refs/remotes | grep -vE '^(main|origin/HEAD|origin/main)$'); do
  printf "%-48s %s  tip=%s\n" "$b" "$(git rev-list --left-right --count $B...$b | tr '\t' '/')" "$(git log -1 --format=%cs $b)"
done
echo "== last 100 commits on main: merges, and hand-ported (patch-id equal to a commit on another branch that is not an ancestor of main)"
git rev-list -100 $B > "$TMPDIR/_last100"
echo "merges_in_last_100=$(git rev-list -100 --merges $B | wc -l | tr -d ' ')"
git rev-list -100 --no-merges $B | while read c; do git show $c | git patch-id --stable; done | sort > "$TMPDIR/_pid_main"
git rev-list --no-merges --all --not $B | while read c; do git show $c | git patch-id --stable; done | sort > "$TMPDIR/_pid_other"
echo "non_merge_in_last_100=$(wc -l < "$TMPDIR/_pid_main" | tr -d ' ') other_branch_commits_not_on_main=$(wc -l < "$TMPDIR/_pid_other" | tr -d ' ')"
echo "hand_ported_in_last_100=$(join <(cut -d' ' -f1 "$TMPDIR/_pid_main" | sort -u) <(cut -d' ' -f1 "$TMPDIR/_pid_other" | sort -u) | wc -l | tr -d ' ')"
echo "second way (git cherry, whole of main, '-' = patch already on main under another hash):"
for b in $(git for-each-ref --format='%(refname:short)' refs/heads refs/remotes | grep -vE '^(main|origin/HEAD|origin/main)$'); do
  n=$(git cherry $B $b | grep -c '^-'); [ "$n" != "0" ] && echo "$b equivalent_on_main=$n"
done
echo "hand-ported across ALL of main (patch-id):"
git rev-list --no-merges $B | while read c; do git show $c | git patch-id --stable; done | cut -d' ' -f1 | sort -u > "$TMPDIR/_pid_mainall"
join "$TMPDIR/_pid_mainall" <(cut -d' ' -f1 "$TMPDIR/_pid_other" | sort -u) | wc -l
echo "== commit subject prefixes on main (conventional type)"
git log --format=%s $B | sed -E 's/^([a-zA-Z]+)[(:!].*/\1/; t; s/.*/other/' | sort | uniq -c | sort -rn | head -12 | tr '\n' ' '; echo
echo "== tags"; git tag | wc -l
