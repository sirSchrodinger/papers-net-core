#!/usr/bin/env python3
"""papers-net deterministic self-heal (NO LLM, safe maintenance only). Runs on a 30-min
timer on the ev-server. Keeps the swarm unstuck + records telemetry; never edits code,
never touches auth/secrets, never spends beyond what a normal tick would.

Actions (all reversible / bounded):
  1. requeue packets stuck in 'conflict' (attempts<6) -> 'primary_done' so verify-topup retries;
     conflicts with attempts>=6 are left (a human/improve-agent decides) and logged.
  2. requeue recently falsely-'verified' packets (verified but 0 successful verify runs, updated
     in the last 3h) -> 'primary_done' for a real cross-family verify.
  3. drop a stale state/balance_cache.json (>45min) so a top-up shows through.
  4. reset any failed papers-* systemd unit so its timer can fire again.
  5. append a telemetry snapshot to reports/selfheal.log (JSONL).
"""
import os, sqlite3, json, subprocess, time
ROOT = os.path.expanduser("~/papers-net")
DB = os.path.join(ROOT, "state.db")
REP = os.path.join(ROOT, "reports"); os.makedirs(REP, exist_ok=True)
LOG = os.path.join(REP, "selfheal.log")
# time helper: TRT string without Date.now-in-workflow constraints (this is a plain script)
NOW = time.strftime("%Y-%m-%dT%H:%M:%S%z")

def q(c, sql, args=()):
    return list(c.execute(sql, args))

def main():
    ev = {"ts": NOW, "actions": {}}
    c = sqlite3.connect(DB, timeout=15)
    # 1. requeue stuck conflicts (attempts < 6)
    stuck = [r[0] for r in q(c, "SELECT id FROM packets WHERE status='conflict' AND archived_at IS NULL AND COALESCE(attempts,0) < 6")]
    for i in stuck:
        c.execute("UPDATE packets SET status='primary_done', updated_at=datetime('now') WHERE id=?", (i,))
    giveup = [r[0] for r in q(c, "SELECT id FROM packets WHERE status='conflict' AND archived_at IS NULL AND COALESCE(attempts,0) >= 6")]
    ev["actions"]["requeued_conflicts"] = len(stuck)
    ev["actions"]["conflicts_over_attempt_cap"] = len(giveup)
    # 2. requeue recent falsely-verified (verified, no successful verify run, updated last 3h)
    fv = [r[0] for r in q(c, """SELECT p.id FROM packets p WHERE p.status='verified'
          AND p.updated_at > datetime('now','-3 hours')
          AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.packet_id=p.id AND r.role='verify' AND r.status='success')""")]
    for i in fv:
        c.execute("UPDATE packets SET status='primary_done', updated_at=datetime('now') WHERE id=?", (i,))
    ev["actions"]["requeued_false_verified"] = len(fv)
    c.commit()
    # telemetry: status distribution + last-2h run mix
    ev["status"] = dict(q(c, "SELECT status,count(*) FROM packets WHERE archived_at IS NULL GROUP BY status"))
    ev["runs_2h"] = {f"{r[0]}:{r[1]}:{r[2]}": r[3] for r in q(c,
        "SELECT provider,role,status,count(*) FROM runs WHERE started_at > datetime('now','-2 hours') GROUP BY provider,role,status")}
    c.close()
    # 3. stale balance cache
    bc = os.path.join(ROOT, "state", "balance_cache.json")
    try:
        if os.path.exists(bc) and (time.time() - os.path.getmtime(bc)) > 45*60:
            os.remove(bc); ev["actions"]["cleared_balance_cache"] = True
    except OSError:
        pass
    # 4. reset failed papers-* units
    try:
        subprocess.run(["systemctl", "--user", "reset-failed", "papers-*"], timeout=20, capture_output=True)
        ev["actions"]["reset_failed_units"] = True
    except Exception:
        pass
    with open(LOG, "a") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    print(json.dumps(ev, ensure_ascii=False))

if __name__ == "__main__":
    main()
