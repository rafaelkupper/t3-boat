#!/usr/bin/env bash
set -euo pipefail
umask 077
export PATH="$HOME/.local/bin:$PATH"
export T3CODE_HOME="$HOME/.boat-t3/server" T3CODE_PORT_DISCOVERY=0
export T3CODE_TELEMETRY_ENABLED=false T3CODE_OTEL_SDK_DISABLED=true
work="$HOME/t3-workspace"
data="$HOME/.boat-t3"
action=$1
shift

if [[ "$action" == prepare ]]; then
  mkdir -m 700 "$data" "$work"
  mkdir -p "$T3CODE_HOME/userdata"
  cat >"$T3CODE_HOME/userdata/settings.json" <<'JSON'
{"providerInstances":{"codex":{"driver":"codex","enabled":true},"claudeAgent":{"driver":"claudeAgent","enabled":true}}}
JSON
fi

case "$action" in
  prepare)
    digest=${3:-}
    if [[ -n "$digest" ]]; then
      bundle="$HOME/.boat-agents.tar.gz"
      [[ "$digest" =~ ^[a-f0-9]{64}$ && -f "$bundle" && ! -L "$bundle" ]] || exit 27
      [[ "$(sha256sum <"$bundle")" == "$digest  -" ]] || exit 27
      agents="$data/agents"
      mkdir -m 700 "$agents"
      tar -xzf "$bundle" -C "$agents"
      rm "$bundle"
      link_agent() {
        local source=$1 dest=$2 parent
        parent=$(dirname "$dest")
        [[ ! -L "$parent" && ! -L "$(dirname "$parent")" && ! -e "$dest" && ! -L "$dest" ]] || exit 26
        mkdir -p "$parent"
        ln -s "$source" "$dest"
      }
      if [[ -f "$agents/AGENTS.md" ]]; then
        link_agent "$agents/AGENTS.md" "$HOME/.codex/AGENTS.md"
      fi
      if [[ -f "$agents/CLAUDE.md" ]]; then
        link_agent "$agents/CLAUDE.md" "$HOME/.claude/CLAUDE.md"
      fi
      for skill in "$agents"/skills/*/; do
        [[ -d "$skill" ]] || continue
        [[ -f "$skill/SKILL.md" ]] || exit 27
        name=$(basename "$skill")
        link_agent "$skill" "$HOME/.agents/skills/$name"
        link_agent "$skill" "$HOME/.claude/skills/$name"
      done
    fi
    if ! command -v t3 >/dev/null; then
      curl --proto '=https' --proto-redir '=https' -fsSL https://t3.codes/install.sh -o "$data/install.sh"
      # Shared Boat egress can exhaust GitHub's anonymous release lookup quota.
      # Keep the official installer's download and checksum verification.
      if ! T3CODE_CHANNEL=nightly sh "$data/install.sh" >"$data/install.log" 2>&1; then
        grep -Eq '^GET https://api\.github\.com/repos/pingdotgg/t3code/releases[^ ]* returned HTTP (403|429)$' "$data/install.log" || exit 25
        tags=$(curl --proto '=https' --proto-redir '=https' -fsSL https://registry.npmjs.org/-/package/t3/dist-tags)
        nightly=$(sed -nE 's/.*"nightly":[[:space:]]*"([0-9]+\.[0-9]+\.[0-9]+-nightly\.[0-9]+\.[0-9]+)".*/\1/p' <<<"$tags")
        [[ -n "$nightly" && "$nightly" != *$'\n'* ]] || exit 25
        T3CODE_CHANNEL=nightly T3CODE_VERSION="$nightly" sh "$data/install.sh" >>"$data/install.log" 2>&1
      fi
    fi
    t3 serve --help >/dev/null
    cd "$work"
    if [[ "$1" != empty ]]; then
      tar -xf "$HOME/.boat-source.tar"
      rm "$HOME/.boat-source.tar"
    fi
    git init -q -b main
    git config user.email agent@example.invalid
    git config user.name "Boat T3"
    git add -f -A
    tree=$(git write-tree)
    if [[ "$1" != empty && "$tree" != "$1" ]]; then exit 23; fi
    git commit --allow-empty -qm 'Initial workspace'
    t3 environment name "$2" >/dev/null
    t3 project add . --title "$2" >/dev/null
    printf '%s\n' "$tree"
    t3 --version
    exit ;;
  serve)
    cd "$work"
    exec t3 serve --host 127.0.0.1 --port "${1:-3773}" . >"$data/server.log" 2>&1 ;;
esac

cd "$work"
case "$action" in
  project)
    for _ in {1..60}; do
      if t3 thread list --project . --json 2>/dev/null; then
        exit
      fi
      sleep 1
    done
    exit 24 ;;
  pair-full)
    t3 auth pairing create --ttl 2m --scope orchestration:read --scope orchestration:operate --scope settings:write --scope source-control:write --json ;;
  pair)
    t3 auth pairing create --ttl 2m --scope orchestration:read --scope orchestration:operate --json ;;
  panel-session)
    t3 auth session issue --ttl "${1}s" --scope orchestration:read --scope orchestration:operate --json ;;
  panel-revoke)
    t3 auth session revoke "$1" ;;
  list)
    t3 thread list --project . --json ;;
  export)
    t3 thread show "$1" --messages 1000 --json >"$data/thread.json"
    t3 thread configure "$1" --json >"$data/model.json"
    export GIT_INDEX_FILE="$data/index"
    cp .git/index "$GIT_INDEX_FILE"
    git add -A
    git diff --no-ext-diff --no-textconv --cached --binary --full-index "$2" -- >"$data/changes.patch"
    cd "$data"
    sha256sum thread.json model.json changes.patch ;;
  *) exit 64 ;;
esac
