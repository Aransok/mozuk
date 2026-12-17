# Sourced (hidden) by demo.tape inside the demo container. Synthetic data only.
# Installs mozuk from the read-only source mount, builds the demo dataset,
# runs a first archive and backup so doctor has real state to check, then adds
# today's sessions for the visible `mozuk archive`.

export HOME=/home/demo
export MOZUK_CONFIG=/home/demo/.mozuk/config.toml   # does not exist: built-in defaults
export MOZUK_DATA=/home/demo/mozuk-data
export MOZUK_CLAUDE_HOME=/home/demo/.claude
export MOZUK_PROJECTS=/home/demo/.claude/projects
export MOZUK_BACKUP_REPO=/home/demo/mozuk-backup
export PYTHON_KEYRING_BACKEND=keyrings.alt.file.PlaintextKeyring
export PATH=/opt/venv/bin:$PATH

demo_setup() {
  cp -r /src /tmp/mozuk-src &&
  pip install -q --no-deps --no-build-isolation /tmp/mozuk-src &&
  python /demo/make_dataset.py --home "$HOME" --phase 1 &&
  mozuk archive &&
  mozuk backup &&
  python /demo/make_dataset.py --home "$HOME" --phase 2
}

if demo_setup > /tmp/demo-setup.log 2>&1; then
  cd "$HOME/code/demo-shop"
  PS1='\[\e[38;2;92;196;179m\]\w\[\e[0m\] \[\e[38;2;138;151;159m\]$\[\e[0m\] '
  clear
else
  echo "DEMO SETUP FAILED"; cat /tmp/demo-setup.log
fi
