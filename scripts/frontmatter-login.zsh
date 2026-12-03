# frontmatter backstop: zsh login lines (installed into the hooks dir by install-vault-hooks.sh;
# sourced from ~/.zshrc). Written by vault-frontmatter-check; see that script for the state files.
# A missing heartbeat is itself a line: a backstop that never completed a check must not be silent.
#
# The state files hold page paths written by remote clones, so their text is DATA: it is never
# prompt-expanded (print -P would run $(...) under prompt_subst) and control characters are
# replaced before printing. Only the fixed colour codes go through print -P.
() {
  local d=${VAULT_FM_STATE_DIR:-$HOME/bin}
  _fm_say() {  # <colour> <text>: colour by prompt expansion, text printed raw
    print -nP "%F{$1}"
    print -rn -- "frontmatter: ${2//[[:cntrl:]]/?}"
    print -P "%f"
  }
  if [[ -s $d/.frontmatter-malformed ]]; then
    _fm_say red "$(head -1 $d/.frontmatter-malformed) malformed; first: $(sed -n 2p $d/.frontmatter-malformed); all: $d/.frontmatter-malformed"
  fi
  if [[ -s $d/.frontmatter-unchecked ]]; then
    _fm_say yellow "last check could not run ($(<$d/.frontmatter-unchecked))"
  fi
  local hb=""
  [[ -r $d/.frontmatter-last-checked ]] && hb=$(<$d/.frontmatter-last-checked)
  # A heartbeat counts only in the exact shape the backstop writes: "<stamp> <40-hex sha> <N>".
  if [[ ! $hb =~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:+-]+ [0-9a-f]{40} [0-9]+$' ]]; then
    _fm_say yellow "no completed check yet"
  elif [[ -n $(find $d/.frontmatter-last-checked -mmin +2880 2>/dev/null) ]]; then
    _fm_say yellow "no completed check since $(cut -d' ' -f1 $d/.frontmatter-last-checked)"
  fi
  if [[ -s $d/.frontmatter-warning ]]; then
    _fm_say yellow "warning: $(<$d/.frontmatter-warning)"
  fi
  if [[ -s $d/.frontmatter-install-stale ]]; then
    local inst="$(<$d/.frontmatter-install-stale)"
    if [[ $inst == cannot\ verify:* ]]; then
      _fm_say yellow "install check: $inst"
    else
      _fm_say yellow "installed copies differ from the framework ($inst); run scripts/install-vault-hooks.sh"
    fi
  fi
  unfunction _fm_say
}
