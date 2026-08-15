#!/bin/bash
# papers-net — claude_sub quota rollback
# Run after Anthropic weekly quota refreshes (typically Saturday 00:00 UTC).
#
# What this does:
#   1. Promotes 2 critics back onto claude_sub:fresh_opus as "weekly senior
#      referees" — pe-critic-method, a-critic-method (high-stakes).
#   2. Loosens director SYSTEM "≤2/day claude_sub" budget → "≤5/day".
#   3. Leaves cadence unchanged (12h master + 45/90 director/critic).
#
# Run:
#   ~/papers-net/bin/rollback-claude-sub-quota.sh
#
# Reverse it (if you decide to keep claude_sub off):
#   See ~/papers-net/bin/rotate-claude-sub-off.sh — TODO if needed.

set -euo pipefail

ROOT="$HOME/papers-net"
PY="$ROOT/.venv/bin/python"

echo "=== papers-net claude_sub rollback ==="
echo "Date: $(date -u +'%Y-%m-%d %H:%M UTC')"
echo

# Sanity: papers-loop should be stopped before re-balancing brains
if systemctl --user is-active papers-loop.service >/dev/null 2>&1; then
    echo "WARNING: papers-loop is active. Stopping briefly to mutate brain table."
    systemctl --user stop papers-loop.service
    RESTART=1
else
    RESTART=0
fi

echo "[1/3] promoting 2 critics back to claude_sub:fresh_opus (weekly referees)..."
$PY <<'PY'
from lib import db
PROMOTE = ['pe-critic-method', 'a-critic-method']
with db.conn() as c:
    n = 0
    for cp in PROMOTE:
        cur = c.execute(
            "UPDATE directors SET model='claude_sub:fresh_opus', updated_at=? "
            "WHERE paper=? AND role='critic' AND status='active'",
            (db.now(), cp))
        n += cur.rowcount
    c.commit()
    print(f"  promoted: {n} critics")
    print("  current claude_sub on active brains:")
    for r in c.execute("SELECT paper, model FROM directors WHERE status='active' AND model LIKE 'claude_sub%'"):
        print(f"    {r['paper']}")
PY

echo
echo "[2/3] loosening director SYSTEM '≤2/day' → '≤5/day' claude_sub budget..."
sed -i "s|≤2/day budget|≤5/day budget|g" "$ROOT/lib/director.py"
sed -i "s|claude_sub weekly quota is tight (75% used through Saturday); budget = 1-2 verify_by claude_sub calls per day|claude_sub weekly quota refreshed; budget = up to 5 verify_by claude_sub calls per day|g" "$ROOT/lib/director.py"
echo "  director.py SYSTEM updated"

echo
echo "[3/3] verifying brain layout..."
$PY <<'PY'
from lib import db
with db.conn() as c:
    print("  master:", c.execute("SELECT model FROM master_state").fetchone()['model'])
    print("  brain distribution:")
    for r in c.execute("SELECT model, COUNT(*) AS n FROM directors WHERE status='active' GROUP BY model ORDER BY n DESC"):
        print(f"    {r['model']:32} n={r['n']}")
PY

if [ "$RESTART" = "1" ]; then
    echo
    echo "Restarting papers-loop.service..."
    systemctl --user start papers-loop.service
    sleep 2
    systemctl --user is-active papers-loop.service && echo "  ✓ papers-loop active"
fi

echo
echo "=== rollback complete ==="
echo "Test claude_sub usage with one tick before going live with full cadence:"
echo "  ~/papers-net/.venv/bin/python -c 'from lib import strategist; strategist.run(print)'"
