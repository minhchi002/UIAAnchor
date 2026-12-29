"""Atomic local JSON storage for recorded macros."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from uia_anchor.models import UserMacro, compute_macro_revision
from uia_anchor.verify import redact_accidental_secrets


class StoreError(RuntimeError):
    pass


def default_store_path() -> Path:
    env = os.environ.get("UIA_ANCHOR_STORE", "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".uia_anchor" / "macros.json"


def _sanitize_step_dict_for_version(step: dict[str, Any]) -> dict[str, Any]:
    out = dict(step)
    action = str(out.get("action") or "").strip().casefold()
    if out.get("sensitive"):
        if out.get("text"):
            out["text"] = ""
    elif action == "type_text" and out.get("text"):
        out["text"] = redact_accidental_secrets(str(out["text"]))
    for list_key in ("then_steps", "else_steps", "body_steps"):
        if isinstance(out.get(list_key), list):
            out[list_key] = [
                _sanitize_step_dict_for_version(item) if isinstance(item, dict) else item
                for item in out[list_key]
            ]
    if isinstance(out.get("elif_branches"), list):
        clean_branches = []
        for br in out["elif_branches"]:
            if not isinstance(br, dict):
                continue
            br_copy = dict(br)
            if isinstance(br_copy.get("steps"), list):
                br_copy["steps"] = [
                    _sanitize_step_dict_for_version(item) if isinstance(item, dict) else item
                    for item in br_copy["steps"]
                ]
            clean_branches.append(br_copy)
        out["elif_branches"] = clean_branches
    return out


def _sanitize_macro_dict_for_version(macro_dict: dict[str, Any]) -> dict[str, Any]:
    out = dict(macro_dict)
    if isinstance(out.get("steps"), list):
        out["steps"] = [
            _sanitize_step_dict_for_version(item) if isinstance(item, dict) else item
            for item in out["steps"]
        ]
    return out


def _diff_step_dicts(before: dict[str, Any], after: dict[str, Any]) -> tuple[list[str], list[str]]:
    changed_fields: list[str] = []
    anchor_changed_fields: list[str] = []
    keys = sorted(set(before) | set(after))
    for key in keys:
        if key == "anchor":
            ba = before.get("anchor") if isinstance(before.get("anchor"), dict) else {}
            aa = after.get("anchor") if isinstance(after.get("anchor"), dict) else {}
            if ba != aa:
                changed_fields.append("anchor")
                for akey in sorted(set(ba) | set(aa)):
                    if ba.get(akey) != aa.get(akey):
                        anchor_changed_fields.append(akey)
        elif before.get(key) != after.get(key):
            changed_fields.append(key)
    return changed_fields, anchor_changed_fields


class MacroStore:
    """Thread-safe macro repository backed by a single JSON file with atomic writes."""

    def __init__(self, path: str | os.PathLike[str] | None = None, *, max_versions: int = 20) -> None:
        self.path = Path(path).expanduser() if path else default_store_path()
        self.max_versions = max(1, int(max_versions))
        self._lock = threading.RLock()
        self._loaded = False
        self._loaded_mtime_ns: int | None = None
        self._macros: dict[str, UserMacro] = {}

    # ------------------------------------------------------------------ persistence
    def _file_mtime_ns(self) -> int | None:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return None

    def _load_unlocked(self) -> None:
        current_mtime = self._file_mtime_ns()
        if self._loaded and current_mtime == self._loaded_mtime_ns:
            return
        # Reload when another process/instance modified the store on disk.
        self._loaded = True
        self._loaded_mtime_ns = current_mtime
        self._macros.clear()
        if current_mtime is None:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            backup = self.path.with_suffix(self.path.suffix + ".corrupt")
            try:
                self.path.replace(backup)
            except Exception:
                pass
            raise StoreError(f"Macro store is corrupt and was moved to {backup}: {exc}") from exc
        items = raw.get("macros") if isinstance(raw, dict) else raw
        if isinstance(items, dict):
            iterable = items.values()
        elif isinstance(items, list):
            iterable = items
        else:
            iterable = []
        for item in iterable:
            macro = UserMacro.from_dict(item if isinstance(item, dict) else {})
            self._macros[macro.macro_id] = macro

    def _save_unlocked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "saved_at": time.time(),
            "macros": [macro.to_dict() for macro in self._macros.values()],
        }
        tmp = self.path.with_suffix(self.path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        self._loaded_mtime_ns = self._file_mtime_ns()

    # ------------------------------------------------------------------ version history
    def versions_path(self) -> Path:
        return self.path.with_suffix(self.path.suffix + ".versions.json")

    def _load_versions_unlocked(self) -> dict[str, list[dict[str, Any]]]:
        target = self.versions_path()
        if not target.exists():
            return {}
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("Versions store root must be an object")
            buckets = raw.get("versions") if "versions" in raw else raw
            if not isinstance(buckets, dict):
                raise ValueError("Versions map must be an object")
            out: dict[str, list[dict[str, Any]]] = {}
            for mid, items in buckets.items():
                if isinstance(items, list):
                    out[str(mid)] = [item for item in items if isinstance(item, dict)]
            return out
        except Exception:
            corrupt = target.with_name(f"{target.name}.corrupt")
            try:
                os.replace(target, corrupt)
            except Exception:
                pass
            return {}

    def _save_versions_unlocked(self, versions: dict[str, list[dict[str, Any]]]) -> None:
        target = self.versions_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "saved_at": time.time(),
            "versions": versions,
        }
        tmp = target.with_suffix(target.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    def _append_version_unlocked(
        self,
        versions: dict[str, list[dict[str, Any]]],
        macro: UserMacro,
        *,
        reason: str = "save",
        label: str = "",
        force: bool = False,
    ) -> dict[str, Any] | None:
        rev = compute_macro_revision(macro)
        history = versions.setdefault(macro.macro_id, [])
        if not force and history and str(history[-1].get("revision_hash") or "") == rev:
            return None
        next_id = (int(history[-1].get("version_id") or 0) + 1) if history else 1
        entry = {
            "version_id": next_id,
            "revision_hash": rev,
            "saved_at": time.time(),
            "reason": str(reason or "save")[:64],
            "label": str(label or "")[:120],
            "step_count": len(macro.steps),
            "macro": _sanitize_macro_dict_for_version(macro.to_dict()),
        }
        history.append(entry)
        if len(history) > self.max_versions:
            versions[macro.macro_id] = history[-self.max_versions :]
        return entry

    def save_version(
        self,
        identifier: str | UserMacro,
        *,
        reason: str = "manual",
        label: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            self._load_unlocked()
            macro = identifier if isinstance(identifier, UserMacro) else self.require(identifier)
            versions = self._load_versions_unlocked()
            entry = self._append_version_unlocked(versions, macro, reason=reason, label=label, force=False)
            if entry is not None:
                self._save_versions_unlocked(versions)
                return {k: v for k, v in entry.items() if k != "macro"}
            history = versions.get(macro.macro_id) or []
            if history:
                return {k: v for k, v in history[-1].items() if k != "macro"}
            return {}

    def list_versions(self, identifier: str) -> list[dict[str, Any]]:
        with self._lock:
            self._load_unlocked()
            macro = self.get(identifier)
            macro_id = macro.macro_id if macro is not None else (identifier or "").strip()
            versions = self._load_versions_unlocked()
            history = versions.get(macro_id) or []
            return [
                {
                    "version_id": int(item.get("version_id") or 0),
                    "revision_hash": str(item.get("revision_hash") or ""),
                    "saved_at": float(item.get("saved_at") or 0.0),
                    "reason": str(item.get("reason") or ""),
                    "label": str(item.get("label") or ""),
                    "step_count": int(item.get("step_count") or 0),
                }
                for item in reversed(history)
            ]

    def get_version(self, identifier: str, version_id: int) -> UserMacro:
        with self._lock:
            self._load_unlocked()
            macro = self.get(identifier)
            macro_id = macro.macro_id if macro is not None else (identifier or "").strip()
            versions = self._load_versions_unlocked()
            history = versions.get(macro_id) or []
            for item in history:
                if int(item.get("version_id") or 0) == int(version_id):
                    raw = item.get("macro")
                    if isinstance(raw, dict):
                        return UserMacro.from_dict(raw)
            raise StoreError(f"Version {version_id} not found for macro: {identifier}")

    def diff_versions(
        self,
        identifier: str,
        from_version: int,
        to_version: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._load_unlocked()
            current = self.require(identifier)
            before = self.get_version(current.macro_id, int(from_version))
            if to_version is not None:
                after = self.get_version(current.macro_id, int(to_version))
                to_label: int | str = int(to_version)
            else:
                after = current
                to_label = "current"
            from_rev = compute_macro_revision(before)
            to_rev = compute_macro_revision(after)
            b_steps = [s.to_dict() for s in before.steps]
            a_steps = [s.to_dict() for s in after.steps]
            min_len = min(len(b_steps), len(a_steps))
            added_steps = [idx + 1 for idx in range(min_len, len(a_steps))]
            removed_steps = [idx + 1 for idx in range(min_len, len(b_steps))]
            modified_steps: list[dict[str, Any]] = []
            for idx in range(min_len):
                changed, anchor_changed = _diff_step_dicts(b_steps[idx], a_steps[idx])
                if changed or anchor_changed:
                    modified_steps.append(
                        {
                            "step": idx + 1,
                            "changed_fields": changed,
                            "anchor_changed_fields": anchor_changed,
                        }
                    )
            return {
                "macro_id": current.macro_id,
                "from_version": int(from_version),
                "to_version": to_label,
                "from_revision": from_rev,
                "to_revision": to_rev,
                "identical": from_rev == to_rev,
                "steps_before": len(b_steps),
                "steps_after": len(a_steps),
                "added_steps": added_steps,
                "removed_steps": removed_steps,
                "modified_steps": modified_steps,
            }

    def rollback_version(self, identifier: str, version_id: int) -> UserMacro:
        with self._lock:
            self._load_unlocked()
            current = self.require(identifier)
            target = self.get_version(current.macro_id, int(version_id))
            try:
                versions = self._load_versions_unlocked()
                if self._append_version_unlocked(versions, current, reason="pre_rollback") is not None:
                    self._save_versions_unlocked(versions)
            except Exception:
                pass
            target.macro_id = current.macro_id
            return self.save(
                target,
                reason=f"rollback:v{int(version_id)}",
                label=f"Rollback to v{int(version_id)}",
            )

    # ------------------------------------------------------------------ CRUD
    def reload(self) -> None:
        with self._lock:
            self._loaded = False
            self._loaded_mtime_ns = None
            self._macros.clear()
            self._load_unlocked()

    def save(self, macro: UserMacro, *, reason: str = "save", label: str = "") -> UserMacro:
        with self._lock:
            self._load_unlocked()
            prev = self._macros.get(macro.macro_id)
            prev_rev = compute_macro_revision(prev) if prev is not None else ""
            new_rev = compute_macro_revision(macro)
            macro.updated_at = time.time()
            self._macros[macro.macro_id] = macro
            self._save_unlocked()
            try:
                versions = self._load_versions_unlocked()
                dirty = False
                if prev is not None and prev_rev != new_rev:
                    if self._append_version_unlocked(versions, prev, reason="initial") is not None:
                        dirty = True
                if self._append_version_unlocked(versions, macro, reason=reason, label=label) is not None:
                    dirty = True
                if dirty:
                    self._save_versions_unlocked(versions)
            except Exception:
                pass
            return macro

    def get(self, identifier: str) -> UserMacro | None:
        needle = (identifier or "").strip()
        if not needle:
            return None
        with self._lock:
            self._load_unlocked()
            if needle in self._macros:
                return self._macros[needle]
            folded = needle.casefold()
            for macro in self._macros.values():
                if macro.name.casefold() == folded or macro.macro_id.casefold() == folded:
                    return macro
            return None

    def require(self, identifier: str) -> UserMacro:
        macro = self.get(identifier)
        if macro is None:
            raise StoreError(f"Macro not found: {identifier}")
        return macro

    def list(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            self._load_unlocked()
            macros = sorted(self._macros.values(), key=lambda item: item.updated_at, reverse=True)
            return [macro.summary_dict() for macro in macros[: max(1, int(limit))]]

    def delete(self, identifier: str) -> bool:
        with self._lock:
            self._load_unlocked()
            macro = self.get(identifier)
            if macro is None:
                return False
            self._macros.pop(macro.macro_id, None)
            self._save_unlocked()
            if self.versions_path().exists():
                try:
                    versions = self._load_versions_unlocked()
                    if versions.pop(macro.macro_id, None) is not None:
                        self._save_versions_unlocked(versions)
                except Exception:
                    pass
            return True

    def export_to(self, path: str | os.PathLike[str], identifier: str | None = None) -> Path:
        with self._lock:
            self._load_unlocked()
            target = Path(path).expanduser()
            if identifier:
                macro = self.require(identifier)
                payload: Any = macro.to_dict()
            else:
                payload = {
                    "schema_version": 1,
                    "exported_at": time.time(),
                    "macros": [macro.to_dict() for macro in self._macros.values()],
                }
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return target

    # ------------------------------------------------------------------ paused replay state
    def paused_state_path(self) -> Path:
        return self.path.with_suffix(self.path.suffix + ".paused.json")

    def save_paused_state(self, state: dict[str, Any]) -> Path:
        """Persist an automatic replay pause so a new process can resume it."""
        target = self.paused_state_path()
        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, target)
        return target

    def load_paused_state_checked(self) -> tuple[dict[str, Any] | None, str]:
        """Load paused replay state; quarantine corrupt JSON cleanly to ``.corrupt``."""
        target = self.paused_state_path()
        with self._lock:
            if not target.exists():
                return None, ""
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or not raw.get("macro_id"):
                    raise ValueError("Missing macro_id in paused checkpoint")
                return raw, ""
            except Exception:
                corrupt = target.with_name(f"{target.name}.corrupt")
                try:
                    os.replace(target, corrupt)
                except Exception:
                    pass
                return None, "corrupt_paused_state"

    def load_paused_state(self) -> dict[str, Any] | None:
        state, _err = self.load_paused_state_checked()
        return state

    def clear_paused_state(self) -> None:
        target = self.paused_state_path()
        with self._lock:
            try:
                target.unlink(missing_ok=True)
            except Exception:
                pass

    def import_from(self, path: str | os.PathLike[str], *, overwrite: bool = False) -> list[UserMacro]:
        source = Path(path).expanduser()
        raw = json.loads(source.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "macros" in raw:
            items = raw.get("macros") or []
            iterable = items.values() if isinstance(items, dict) else items
        elif isinstance(raw, dict) and "steps" in raw:
            iterable = [raw]
        elif isinstance(raw, list):
            iterable = raw
        else:
            raise StoreError("Unsupported macro import file format.")
        imported: list[UserMacro] = []
        with self._lock:
            self._load_unlocked()
            for item in iterable:
                macro = UserMacro.from_dict(item if isinstance(item, dict) else {})
                existing = self._macros.get(macro.macro_id)
                if existing is not None and not overwrite:
                    # Give the imported copy a new id instead of silently overwriting a local macro.
                    macro.macro_id = UserMacro.new(macro.name).macro_id
                self._macros[macro.macro_id] = macro
                imported.append(macro)
            self._save_unlocked()
        return imported
