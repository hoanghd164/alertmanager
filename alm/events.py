"""Event: what the state machine decided; consumed by the notifier and stored in the events table."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# kinds: alert band_up band_down improving nodata resolved reminder flapping flap_muted silenced nodata_closed
SEND_KINDS = ("alert", "band_up", "band_down", "improving", "nodata", "resolved", "reminder", "flapping", "flap_muted")


@dataclass
class Event:
    kind: str
    rule_id: str
    grp: str
    skey: str
    severity: str = ""            # info|warning|error|critical ('' for resolved/nodata when unknown)
    value: Optional[float] = None
    band: str = ""                # threshold or state value as string
    labels: Dict[str, str] = field(default_factory=dict)
    vars: Dict[str, Any] = field(default_factory=dict)   # state name, unit, flaps, duration_s, since, old_band, absent(bool), last_value ...
    receivers: List[str] = field(default_factory=list)   # receiver names resolved by the engine (route)
    quiet: bool = False           # recorded only, never sent
    ts: float = 0.0

    def to_row(self):
        import json
        return (self.ts, self.kind, self.rule_id, self.grp, self.skey, self.severity, self.vars.get("title", ""),
                self.vars.get("message", ""), json.dumps(self.labels, sort_keys=True), self.value, json.dumps(self.receivers))
