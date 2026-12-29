"""Atomic local JSON storage for recorded macros."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from uia_anchor.models import UserMacro


class StoreError(RuntimeError):
    pass


def default_store_path() -> Path:
    env = os.environ.get("UIA_ANCHOR_STORE", "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".uia_anchor" / "macros.json"


class MacroStore:
    """Thread-safe macro repository backed by a single JSON file with atomic writes."""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = Path(path).expanduser() if path else default_store_path()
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

    # ------------------------------------------------------------------ CRUD
    def reload(self) -> None:
        with self._lock:
            self._loaded = False
            self._loaded_mtime_ns = None
            self._macros.clear()
            self._load_unlocked()

    def save(self, macro: UserMacro) -> UserMacro:
        with self._lock:
            self._load_unlocked()
            macro.updated_at = time.time()
            self._macros[macro.macro_id] = macro
            self._save_unlocked()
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
