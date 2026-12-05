"""
Shared read/write access to the alertmanager runtime data, for run.py and web.py.

Backends (main.yml -> default.database.type):
  file     : db/db.<project>.json      alert state (list of entries)
             db/events.<project>.json  alert events (newest last, capped)
             db/meta.<project>.json    loop heartbeat
  mongodb  : database <project>, collections alert_state (_id=state), datasource_health
             (_id=health), alert_events (capped), alert_meta (_id=loop)

run.py keeps its own state read/write (one read + one write per loop); it uses this
module for events and the loop heartbeat. web.py uses it read-only, plus events.
"""
import os
import re
import json
import time

EVENTS_KEEP = 5000


def sanitize_dbname(name):
    return re.sub(r'[\/\\\.\s"\$]', "_", name or "")


class Store:
    def __init__(self, config, project, root):
        db = (config.get("default") or {}).get("database") or {}
        self.type = db.get("type", "file")
        self.project = project
        self.root = root
        self.db_dir = os.path.join(root, "db")
        os.makedirs(self.db_dir, exist_ok=True)
        self.state_path = os.path.join(self.db_dir, f"db.{project}.json")
        self.events_path = os.path.join(self.db_dir, f"events.{project}.jsonl")
        self._legacy_events = os.path.join(self.db_dir, f"events.{project}.json")
        self._appends = 0
        self.meta_path = os.path.join(self.db_dir, f"meta.{project}.json")
        self.client = None
        if self.type == "mongodb":
            from pymongo import MongoClient
            uri = (f"mongodb://{db.get('username')}:{db.get('password')}"
                   f"@{db.get('host')}:{db.get('port')}/?authSource=admin")
            self.client = MongoClient(uri, serverSelectionTimeoutMS=2000)
            self.dbname = sanitize_dbname(project)

    # ------------------------------------------------------------ helpers
    def _read_json(self, path, default):
        try:
            with open(path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def _write_json(self, path, data):
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)

    def ping(self):
        """(ok, detail) for the settings page."""
        if self.type == "mongodb":
            try:
                self.client.admin.command("ping")
                return True, f"mongodb {self.dbname} reachable"
            except Exception as e:
                return False, str(e)
        return True, f"file backend: {self.db_dir}"

    # ------------------------------------------------------------ state (read)
    def read_state(self):
        if self.type == "mongodb":
            doc = self.client[self.dbname]["alert_state"].find_one({"_id": "state"}, {"data": 1})
            return (doc or {}).get("data") or []
        return self._read_json(self.state_path, [])

    def state_updated_at(self):
        if self.type == "mongodb":
            doc = self.client[self.dbname]["alert_state"].find_one({"_id": "state"}, {"updated_at": 1})
            return (doc or {}).get("updated_at")
        try:
            return os.path.getmtime(self.state_path)
        except OSError:
            return None

    def read_health(self):
        if self.type == "mongodb":
            doc = self.client[self.dbname]["datasource_health"].find_one({"_id": "health"}, {"groups": 1})
            return (doc or {}).get("groups") or {}
        return self._read_json(os.path.join(self.db_dir, f"health.{self.project}.json"), {})

    # ------------------------------------------------------------ loop heartbeat
    def write_loop_meta(self, meta):
        meta = dict(meta, ts=time.time())
        if self.type == "mongodb":
            self.client[self.dbname]["alert_meta"].update_one({"_id": "loop"}, {"$set": meta}, upsert=True)
        else:
            self._write_json(self.meta_path, meta)

    def read_loop_meta(self):
        if self.type == "mongodb":
            doc = self.client[self.dbname]["alert_meta"].find_one({"_id": "loop"}) or {}
            doc.pop("_id", None)
            return doc
        return self._read_json(self.meta_path, {})

    # ------------------------------------------------------------ events
    def append_event(self, event):
        event = dict(event, ts=event.get("ts") or time.time())
        if self.type == "mongodb":
            col = self.client[self.dbname]
            if "alert_events" not in col.list_collection_names():
                try:
                    col.create_collection("alert_events", capped=True, size=50 * 1024 * 1024, max=EVENTS_KEEP * 4)
                except Exception:
                    pass
            col["alert_events"].insert_one(event)
            return
        # File backend: one JSON object per line, appended (no full rewrite per event).
        # The file is trimmed back to EVENTS_KEEP lines once it holds twice that many.
        self._migrate_legacy()
        with open(self.events_path, "a") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._appends += 1
        if self._appends % 200 == 0:
            self._trim_events()

    def _migrate_legacy(self):
        """events.<p>.json (old, one big list) -> events.<p>.jsonl, once."""
        if os.path.exists(self._legacy_events) and not os.path.exists(self.events_path):
            old = self._read_json(self._legacy_events, [])
            with open(self.events_path + ".tmp", "w") as f:
                for e in old[-EVENTS_KEEP:]:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
            os.replace(self.events_path + ".tmp", self.events_path)
            try:
                os.remove(self._legacy_events)
            except OSError:
                pass

    def _read_lines(self):
        self._migrate_legacy()
        out = []
        try:
            with open(self.events_path) as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            out.append(json.loads(line))
                        except ValueError:
                            pass
        except OSError:
            pass
        return out

    def _trim_events(self):
        events = self._read_lines()
        if len(events) > EVENTS_KEEP * 2:
            with open(self.events_path + ".tmp", "w") as f:
                for e in events[-EVENTS_KEEP:]:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
            os.replace(self.events_path + ".tmp", self.events_path)

    def read_events(self, limit=500, since=None):
        """Newest first."""
        if self.type == "mongodb":
            q = {"ts": {"$gt": since}} if since else {}
            cur = self.client[self.dbname]["alert_events"].find(q, {"_id": 0}).sort("ts", -1).limit(int(limit))
            return list(cur)
        events = self._read_lines()
        if since:
            events = [e for e in events if e.get("ts", 0) > since]
        return list(reversed(events[-int(limit):]))
