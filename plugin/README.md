# Mozuk plugin

The Claude Code hooks for Mozuk: the archive and the handoff at session start, and the live
history index after each turn (in the background, Claude never waits on it).

Install the `mozuk` command first (the hooks call it), then the plugin:

    uv tool install git+https://github.com/Aransok/mozuk
    claude plugin marketplace add Aransok/mozuk
    claude plugin install mozuk@mozuk

`mozuk doctor` reports if the hooks cannot find the `mozuk` command.
Uninstall: `claude plugin uninstall mozuk`. Full steps: the main README, section Quickstart.
