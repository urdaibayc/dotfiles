# path to oh-my-zsh
export ZSH="$HOME/.oh-my-zsh"

# theme
ZSH_THEME="robbyrussell"

# Uncomment the following line to use case-sensitive completion.
# CASE_SENSITIVE="true"

# Uncomment the following line to use hyphen-insensitive completion.
# Case-sensitive completion must be off. _ and - will be interchangeable.
# HYPHEN_INSENSITIVE="true"

# Uncomment one of the following lines to change the auto-update behavior
# zstyle ':omz:update' mode disabled  # disable automatic updates
zstyle ':omz:update' mode auto      # update automatically without asking
# zstyle ':omz:update' mode reminder  # just remind me to update when it's time

# Uncomment the following line to change how often to auto-update (in days).
zstyle ':omz:update' frequency 5

# Uncomment the following line if pasting URLs and other text is messed up.
# DISABLE_MAGIC_FUNCTIONS="true"

# Uncomment the following line to disable colors in ls.
# DISABLE_LS_COLORS="true"

# Uncomment the following line to disable auto-setting terminal title.
# DISABLE_AUTO_TITLE="true"

# Uncomment the following line to enable command auto-correction.
# ENABLE_CORRECTION="true"

# Uncomment the following line to display red dots whilst waiting for completion.
# COMPLETION_WAITING_DOTS="true"

# Uncomment the following line if you want to disable marking untracked files
# under VCS as dirty. This makes repository status check for large repositories
# much, much faster.
# DISABLE_UNTRACKED_FILES_DIRTY="true"

# Uncomment the following line if you want to change the command execution time
# stamp shown in the history command output.
# HIST_STAMPS="mm/dd/yyyy"

# Would you like to use another custom folder than $ZSH/custom?
# ZSH_CUSTOM=/path/to/new-custom-folder

# oh-my-zsh plugins (zsh-syntax-highlighting MUST be last)
plugins=(
  git
  last-working-dir
  common-aliases
  ssh-agent
  history-substring-search
  zsh-syntax-highlighting
)

# Disable warning about insecure completion-dependent directories
ZSH_DISABLE_COMPFIX=true

source "$ZSH/oh-my-zsh.sh"

# ==============================================================================
# User Configuration
# ==============================================================================

# Automatically deduplicate PATH entries
typeset -U path PATH

# Core user paths
export PATH="$HOME/.local/bin:$HOME/.opencode/bin:$PATH"

# Encoding stuff for the terminal
export LANG=en_US.UTF-8
export LC_ALL=en_US.UTF-8

# Preferred editor for local and remote sessions
# if [[ -n $SSH_CONNECTION ]]; then
#   export EDITOR='vim'
# else
#   export EDITOR='nvim'
# fi

# Python & pyenv (fast init without per-prompt subshell lag)
export PYTHONBREAKPOINT=ipdb.set_trace
export PYENV_ROOT="$HOME/.pyenv"
[[ -d "$PYENV_ROOT/bin" ]] && export PATH="$PYENV_ROOT/bin:$PATH"

if (( $+commands[pyenv] )); then
  eval "$(pyenv init - zsh)"
fi

# Zero-subshell Python/venv indicator in RPROMPT (reads env vars directly, 0ms cost)
_python_rprompt() {
  if [[ -n "$VIRTUAL_ENV" ]]; then
    echo "[🐍 ${VIRTUAL_ENV:t}]"
  elif [[ -n "$PYENV_VERSION" ]]; then
    echo "[🐍 ${PYENV_VERSION}]"
  fi
}
RPROMPT='$(_python_rprompt)'

# uv / uvx tab completions (guarded)
(( $+commands[uv] ))  && eval "$(uv generate-shell-completion zsh)"
(( $+commands[uvx] )) && eval "$(uvx --generate-shell-completion zsh)"

# direnv hook (guarded)
(( $+commands[direnv] )) && eval "$(direnv hook zsh)"

# NVM: Instant PATH injection + lazy-loaded `nvm` command
export NVM_DIR="$HOME/.nvm"
if [[ -d "$NVM_DIR/versions/node" ]]; then
  _nvm_def=$(<"$NVM_DIR/alias/default" 2>/dev/null)
  _node_bins=( "$NVM_DIR"/versions/node/v${_nvm_def#v}*/bin(N[-1]) )
  [[ -n "$_node_bins" ]] && export PATH="$_node_bins:$PATH"
  unset _nvm_def _node_bins
fi
nvm() {
  unfunction nvm
  [[ -s "$NVM_DIR/nvm.sh" ]] && \. "$NVM_DIR/nvm.sh"
  nvm "$@"
}

# Store your own aliases in the ~/.aliases file and load them here.
[[ -f "$HOME/.aliases" ]] && source "$HOME/.aliases"
