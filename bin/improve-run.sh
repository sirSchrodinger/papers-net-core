#!/usr/bin/env bash
cd $HOME/papers-net || exit 1
exec $HOME/.local/bin/claude -p "Read ~/papers-net/AUTONOMOUS_IMPROVE.md and execute exactly ONE improvement stage now, following its procedure and its APPLY/PROPOSE split and HARD SAFETY rules exactly. Working directory is ~/papers-net. Be conservative; a healthy swarm + one small tested improvement is a good run." --dangerously-skip-permissions < /dev/null
