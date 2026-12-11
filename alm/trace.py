"""Timeline of one alert episode: the steps between "first bad sample" and "resolved", including the changes that never got
confirmed within `for`. Pure functions: the engine takes a snapshot before the state machine runs and asks what moved.

Display only: nothing here is read back by the engine, so it can never change what is alerted or sent.
A row is (ts, rule_id, grp, skey, episode, kind, value, band, sev, n, need, msg, ended, labels). `episode` is the series' `since`.
Only the `resolved` row carries labels: it is what lists the alert once its state is gone."""
from __future__ import annotations

import json
from typing import List, Optional

# kinds: start, fired, try, try_cancel, level, recovering, recover_cancel, resolved, nodata, back, notice


def snapshot(e) -> Optional[tuple]:
    if e is None:
        return None
    return (e.state, e.band, e.sev, e.cand, e.cand_n, e.rec_n, e.since)


def observe(rule_id: str, grp: str, skey: str, before, entry, events, now: float, need: int) -> List[tuple]:
    """Rows to insert. `entry` is the series after the step (None / state gone = forgotten)."""
    if (not events and before is not None and entry is not None and entry.state == before[0] and entry.band == before[1]
            and entry.cand == before[3] and bool(entry.rec_n) == bool(before[5])):
        return []                                      # the usual loop of a steady series: nothing moved
    rows: List[tuple] = []
    alive = entry is not None and entry.state != "gone"
    # a message actually queued: not muted, has receivers
    sent = [e for e in events if not e.quiet and e.receivers and e.kind not in ("silenced", "nodata_closed")]
    msg = sent[-1].kind if sent else ""

    def row(kind, episode, value, band, sev, n=0, ts=None, message="", ended=0.0, labels=""):
        rows.append((ts or now, rule_id, grp, skey, episode, kind, value, band or "", sev or "", n, need, message, ended, labels))

    b_state = before[0] if before else None
    state = entry.state if alive else None

    if state == "pending":
        if b_state in (None, "closed"):
            entry.extra["v0"] = entry.value            # the first bad value; written to the timeline only if the alert fires
        return rows
    if b_state == "pending" and state in (None, "closed"):
        return rows                                    # a spike shorter than `for`: no alert, no timeline

    if state == "firing" and b_state in (None, "pending", "closed"):
        if b_state in (None, "closed"):
            entry.extra["v0"] = entry.value
        row("start", entry.since, entry.extra.get("v0", entry.value), entry.band, entry.sev, 1, ts=entry.since)
        row("fired", entry.since, entry.value, entry.band, entry.sev, need, message=msg)
        return rows

    if before is None or b_state not in ("firing", "nodata"):
        return rows
    _st, band, sev, cand, cand_n, rec_n, since = before

    if state in (None, "closed"):
        value = next((e.value for e in events if e.kind == "resolved"), entry.value if entry is not None else None)
        labels = entry.labels if entry is not None else next((e.labels for e in events if e.labels), {})
        row("resolved", since, value, "", sev, need, message=msg, ended=now, labels=json.dumps(labels or {}, sort_keys=True))
        return rows
    if state == "nodata":
        if b_state != "nodata":
            row("nodata", since, entry.value, entry.band, entry.sev, need, message=msg)
        return rows
    if state != "firing":
        return rows

    changed = False
    if b_state == "nodata":
        row("back", since, entry.value, entry.band, entry.sev, message=msg)
        changed = True
    if rec_n and not entry.rec_n:
        row("recover_cancel", since, entry.value, entry.band, entry.sev, rec_n)
        changed = True
    elif entry.rec_n and not rec_n:
        row("recovering", since, entry.value, "", entry.sev, 1)
        changed = True
    if entry.band != band:
        row("level", since, entry.value, entry.band, entry.sev, need, message=msg)
        changed = True
    elif cand and entry.cand != cand:
        row("try_cancel", since, entry.value, cand, sev, cand_n)
        changed = True
    if entry.cand and entry.cand != cand and entry.band == band:
        row("try", since, entry.value, entry.cand, entry.sev, 1)
        changed = True
    if msg and not changed:                            # reminder, flapping, or an alert held back by a silence and sent now
        row("notice", since, entry.value, entry.band, entry.sev, message=msg)
    return rows
