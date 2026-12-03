"""Portable settings: export and import everything personal, by stable ids and without absolute paths.

What travels: preferences (whitelist below), favourites, collections and tags (members identified by ``provider:id`` uid, never by
file path or database id), Houdini import presets. What never travels: library / cache / watch folders (they differ per machine),
tokens and client ids, window geometry. Importing never overwrites silently: ``plan_import`` lists what would change and every
difference between this machine and the bundle; ``apply_import`` takes a policy for conflicts.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

SCHEMA = 1
PORTABLE_SETTINGS = ("view_mode", "thumb_size", "nav_collapsed", "max_downloads", "auto_import_after_download", "default_resolution",
                     "import_defaults", "browser", "delete_archives_after_import", "update_channel", "update_check_on_startup",
                     "default_fab_quality", "default_fab_format")


def export_bundle(settings, db, version: str = "") -> dict:
    uid_of = lambda aid: (db.get_asset(aid) or {}).get("uid")
    collections: dict[str, list[str]] = {}
    for name in db.list_collections():
        members = db.search_assets("", None, None, name)
        collections[name] = sorted(filter(None, (a.get("uid") for a in members)))
    tags: dict[str, list[str]] = {}
    for a in db.search_assets("", None, None, None):
        t = db.get_tags(a["id"])
        if t and a.get("uid"):
            tags[a["uid"]] = sorted(t)
    return {"schema": SCHEMA, "exported_at": time.time(), "app_version": version,
            "settings": {k: getattr(settings, k) for k in PORTABLE_SETTINGS if hasattr(settings, k)},
            "favourites": sorted(db.flagged("favourite")), "collections": collections, "tags": tags}


@dataclass
class ImportPlan:
    settings_changes: dict = field(default_factory=dict)         # key -> (local, incoming), only where they differ
    new_favourites: list = field(default_factory=list)
    new_collections: list = field(default_factory=list)
    collection_members: dict = field(default_factory=dict)       # collection -> uids to add (only assets present locally)
    tag_additions: dict = field(default_factory=dict)            # uid -> tags to add
    skipped_unknown_assets: int = 0                              # members/tags whose asset is not in this machine's library

    @property
    def has_conflicts(self) -> bool:
        return bool(self.settings_changes)


def validate(bundle) -> str | None:
    if not isinstance(bundle, dict) or bundle.get("schema") != SCHEMA:
        return "this is not a FabBridge settings file (or it is from an incompatible version)"
    return None


def plan_import(bundle: dict, settings, db) -> ImportPlan:
    err = validate(bundle)
    if err:
        raise ValueError(err)
    plan = ImportPlan()
    for k, v in (bundle.get("settings") or {}).items():
        if k in PORTABLE_SETTINGS and hasattr(settings, k) and getattr(settings, k) != v:
            plan.settings_changes[k] = (getattr(settings, k), v)
    have_fav = db.flagged("favourite")
    plan.new_favourites = sorted(set(bundle.get("favourites") or []) - have_fav)
    local_uids = {a["uid"] for a in db.search_assets("", None, None, None) if a.get("uid")}
    existing = set(db.list_collections())
    for name, members in (bundle.get("collections") or {}).items():
        if name not in existing:
            plan.new_collections.append(name)
        keep = [u for u in members if u in local_uids]
        plan.skipped_unknown_assets += len(members) - len(keep)
        cur = {a["uid"] for a in db.search_assets("", None, None, name)} if name in existing else set()
        add = [u for u in keep if u not in cur]
        if add or name not in existing:
            plan.collection_members[name] = add
    for uid, tg in (bundle.get("tags") or {}).items():
        if uid not in local_uids:
            plan.skipped_unknown_assets += 1
            continue
        a = db.get_asset_by_uid(uid)
        add = sorted(set(tg) - set(db.get_tags(a["id"])))
        if add:
            plan.tag_additions[uid] = add
    return plan


def apply_import(plan: ImportPlan, settings, db, policy: str = "keep_local") -> dict:
    """policy for settings that differ: 'keep_local' (default: nothing is overwritten) or 'take_incoming'.
    Favourites, collections and tags are only ever added, never removed."""
    changed = []
    if policy == "take_incoming":
        for k, (_local, incoming) in plan.settings_changes.items():
            setattr(settings, k, incoming)
            changed.append(k)
    for key in plan.new_favourites:
        db.set_flag(key, "favourite", True)
    for name in plan.new_collections:
        db.create_collection(name)
    for name, uids in plan.collection_members.items():
        for uid in uids:
            a = db.get_asset_by_uid(uid)
            if a:
                db.add_to_collection(name, a["id"])
    for uid, tags in plan.tag_additions.items():
        a = db.get_asset_by_uid(uid)
        if a:
            db.add_tags(a["id"], tags)
    return {"settings_changed": changed, "favourites_added": len(plan.new_favourites),
            "collections_created": len(plan.new_collections), "tags_added": sum(map(len, plan.tag_additions.values()))}


def dumps(bundle: dict) -> str:
    return json.dumps(bundle, indent=2, sort_keys=True)
