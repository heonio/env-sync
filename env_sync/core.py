from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any

__version__ = "0.1.0"


class EnvSyncError(Exception):
    """Anything the caller can fix: missing files, invalid options, path issues."""


PRESERVED_SECTION_HEADER = "# --- Preserved custom entries (not in .env.example) ---"
APPEND_SECTION_HEADER = "# --- Added from .env.example ---"

ACTIVE_ASSIGN_RE = re.compile(
    r"^([ \t]*)(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)[ \t]*=(.*)$"
)
COMMENTED_ASSIGN_RE = re.compile(
    r"^([ \t]*#[ \t]*)(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)[ \t]*=(.*)$"
)
UPPER_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]+$")
INLINE_COMMENT_RE = re.compile(r"[ \t]+#")


@dataclass
class EnvEntry:
    """Single structural unit inside a `.env` or `.env.example` document."""

    kind: str  # "active" | "commented" | "other"
    lines: list[str]
    key: str | None = None
    value: str = ""
    line_no: int = 1


@dataclass
class SyncResult:
    """Structured result of syncing a `.env.example` template into a `.env` file."""

    ok: bool
    status: str  # "created" | "synced" | "up_to_date" | "dry_run" | "needs_sync"
    mode: str  # "template" | "append"
    example_path: str
    target_path: str
    backup_path: str | None
    target_existed: bool
    changed: bool
    in_sync: bool
    added: list[str] = field(default_factory=list)
    commented_added: list[str] = field(default_factory=list)
    kept_active: list[str] = field(default_factory=list)
    uncommented_kept: list[str] = field(default_factory=list)
    kept_commented: list[str] = field(default_factory=list)
    commented_kept: list[str] = field(default_factory=list)
    preserved_extra: list[str] = field(default_factory=list)
    preserved_extra_commented: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize sync metadata, counts, and key names (never raw values)."""
        return {
            "ok": self.ok,
            "status": self.status,
            "mode": self.mode,
            "example": self.example_path,
            "target": self.target_path,
            "backup": self.backup_path,
            "target_existed": self.target_existed,
            "changed": self.changed,
            "in_sync": self.in_sync,
            "counts": {
                "added": len(self.added),
                "commented_added": len(self.commented_added),
                "kept_active": len(self.kept_active),
                "uncommented_kept": len(self.uncommented_kept),
                "kept_commented": len(self.kept_commented),
                "commented_kept": len(self.commented_kept),
                "preserved_extra": len(self.preserved_extra),
                "preserved_extra_commented": len(self.preserved_extra_commented),
            },
            "keys": {
                "added": list(self.added),
                "commented_added": list(self.commented_added),
                "kept_active": list(self.kept_active),
                "uncommented_kept": list(self.uncommented_kept),
                "kept_commented": list(self.kept_commented),
                "commented_kept": list(self.commented_kept),
                "preserved_extra": list(self.preserved_extra),
                "preserved_extra_commented": list(self.preserved_extra_commented),
            },
            "warnings": list(self.warnings),
        }


def _find_unclosed_quote(val_part: str) -> str | None:
    """Return opening quote char if `val_part` starts an unclosed multiline quote."""
    s = val_part.lstrip(" \t")
    if not s or s[0] not in ('"', "'"):
        return None
    quote = s[0]
    i = 1
    n = len(s)
    while i < n:
        ch = s[i]
        if quote == '"' and ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == quote:
            return None
        i += 1
    return quote


def _closes_quote(line: str, quote: str) -> bool:
    """Return True if `line` contains an unescaped closing `quote`."""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote == '"' and ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == quote:
            return True
        i += 1
    return False


def _extract_normalized_value(val_part: str) -> str:
    """Extract normalized comparison value (without stripping # in URLs/JSON)."""
    s = val_part.lstrip(" \t")
    if not s:
        return ""
    if s[0] in ('"', "'"):
        quote = s[0]
        i = 1
        n = len(s)
        while i < n:
            ch = s[i]
            if quote == '"' and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                return s[1:i]
            i += 1
        return s[1:]
    m = INLINE_COMMENT_RE.search(s)
    if m:
        s = s[: m.start()]
    return s.strip(" \t")


def _collect_active_keys(content: str) -> set[str]:
    """Quickly scan all active assignment variable names (skipping multiline strings)."""
    keys: set[str] = set()
    lines = content.splitlines()
    idx = 0
    total = len(lines)
    while idx < total:
        raw_line = lines[idx]
        idx += 1
        stripped = raw_line.lstrip(" \t")
        if not stripped or stripped.startswith("#"):
            continue
        m = ACTIVE_ASSIGN_RE.match(raw_line)
        if not m:
            continue
        keys.add(m.group(2))
        unclosed = _find_unclosed_quote(m.group(3))
        if unclosed is not None:
            while idx < total:
                cont = lines[idx]
                idx += 1
                if _closes_quote(cont, unclosed):
                    break
    return keys


def parse_env_document(
    content: str, extra_known_keys: set[str] | None = None
) -> list[EnvEntry]:
    """Parse a dotenv file line-by-line preserving layout, comments, and multiline values."""
    entries: list[EnvEntry] = []
    lines = content.splitlines()
    idx = 0
    total = len(lines)

    while idx < total:
        line_no = idx + 1
        raw_line = lines[idx]
        idx += 1
        stripped = raw_line.lstrip(" \t")

        if not stripped:
            entries.append(EnvEntry(kind="other", lines=[raw_line], line_no=line_no))
            continue

        if stripped.startswith("#"):
            cm = COMMENTED_ASSIGN_RE.match(raw_line)
            if cm:
                key = cm.group(2)
                if UPPER_ENV_KEY_RE.match(key) or (
                    extra_known_keys is not None and key in extra_known_keys
                ):
                    val_raw = cm.group(3)
                    norm_val = _extract_normalized_value(val_raw)
                    entries.append(
                        EnvEntry(
                            kind="commented",
                            lines=[raw_line],
                            key=key,
                            value=norm_val,
                            line_no=line_no,
                        )
                    )
                    continue
            entries.append(EnvEntry(kind="other", lines=[raw_line], line_no=line_no))
            continue

        am = ACTIVE_ASSIGN_RE.match(raw_line)
        if am:
            key = am.group(2)
            val_part = am.group(3)
            entry_lines = [raw_line]
            unclosed = _find_unclosed_quote(val_part)
            val_chunks = [val_part]
            if unclosed is not None:
                while idx < total:
                    cont = lines[idx]
                    idx += 1
                    entry_lines.append(cont)
                    val_chunks.append(cont)
                    if _closes_quote(cont, unclosed):
                        break
            norm_val = _extract_normalized_value("\n".join(val_chunks))
            entries.append(
                EnvEntry(
                    kind="active",
                    lines=entry_lines,
                    key=key,
                    value=norm_val,
                    line_no=line_no,
                )
            )
            continue

        entries.append(EnvEntry(kind="other", lines=[raw_line], line_no=line_no))

    return entries


def _dedup_commented_lines(commented_entries: list[EnvEntry]) -> list[str]:
    """Flatten commented entries for one key while preserving order and removing exact duplicates."""
    seen: set[tuple[str, ...]] = set()
    out: list[str] = []
    for entry in commented_entries:
        sig = tuple(entry.lines)
        if sig in seen:
            continue
        seen.add(sig)
        out.extend(entry.lines)
    return out


def render_synced_env(
    example_content: str,
    target_content: str | None,
    mode: str = "template",
    active_only: bool = False,
) -> tuple[str, dict[str, list[str]]]:
    """Merge `example_content` into `target_content` and return `(rendered_text, key_meta)`."""
    if mode not in ("template", "append"):
        raise EnvSyncError(
            f"unsupported sync mode {mode!r} (expected 'template' or 'append')"
        )

    newline = "\r\n" if "\r\n" in example_content else "\n"

    meta: dict[str, list[str]] = {
        "added": [],
        "commented_added": [],
        "kept_active": [],
        "uncommented_kept": [],
        "kept_commented": [],
        "commented_kept": [],
        "preserved_extra": [],
        "preserved_extra_commented": [],
        "warnings": [],
    }

    if target_content is None:
        known_example = _collect_active_keys(example_content)
        tmpl_entries = parse_env_document(example_content, extra_known_keys=known_example)
        active_set: set[str] = set()
        seen_active: set[str] = set()
        seen_commented: set[str] = set()
        for e in tmpl_entries:
            if e.kind == "active" and e.key:
                active_set.add(e.key)
                if e.key not in seen_active:
                    seen_active.add(e.key)
                    meta["added"].append(e.key)
        for e in tmpl_entries:
            if e.kind == "commented" and e.key and e.key not in active_set:
                if e.key not in seen_commented:
                    seen_commented.add(e.key)
                    meta["commented_added"].append(e.key)
        rendered_new = example_content
        if rendered_new and not rendered_new.endswith(("\n", "\r")):
            rendered_new += newline
        return rendered_new, meta

    known_active = _collect_active_keys(example_content) | _collect_active_keys(target_content)
    template_entries = parse_env_document(example_content, extra_known_keys=known_active)
    target_entries = parse_env_document(target_content, extra_known_keys=known_active)

    # Index target entries by key
    existing_active: dict[str, list[EnvEntry]] = {}
    existing_commented: dict[str, list[EnvEntry]] = {}
    existing_key_order: list[str] = []
    seen_existing_keys: set[str] = set()

    for entry in target_entries:
        if not entry.key:
            continue
        if entry.key not in seen_existing_keys:
            seen_existing_keys.add(entry.key)
            existing_key_order.append(entry.key)
        if entry.kind == "active":
            existing_active.setdefault(entry.key, []).append(entry)
        elif entry.kind == "commented":
            existing_commented.setdefault(entry.key, []).append(entry)

    for k, occs in existing_active.items():
        if len(occs) > 1:
            meta["warnings"].append(
                f"duplicate active key '{k}' in target .env; kept last value"
            )

    # Pre-scan template slots & default values
    template_active_slots: dict[str, int] = {}
    template_commented_slots: dict[str, int] = {}
    template_default_values: dict[str, set[str]] = {}

    for idx, entry in enumerate(template_entries):
        if not entry.key:
            continue
        template_default_values.setdefault(entry.key, set()).add(entry.value)
        if entry.kind == "active":
            template_active_slots.setdefault(entry.key, idx)
        elif entry.kind == "commented":
            template_commented_slots.setdefault(entry.key, idx)

    primary_slot: dict[str, int] = {}
    for idx, entry in enumerate(template_entries):
        if not entry.key or entry.key in primary_slot:
            continue
        k = entry.key
        primary_slot[k] = (
            template_active_slots[k]
            if k in template_active_slots
            else template_commented_slots[k]
        )

    def _custom_commented_entries(key: str) -> list[EnvEntry]:
        defaults = template_default_values.get(key, set())
        return [
            ce
            for ce in existing_commented.get(key, [])
            if ce.value != "" and ce.value not in defaults
        ]

    def _custom_commented_lines(key: str) -> list[str]:
        return _dedup_commented_lines(_custom_commented_entries(key))

    # Classify extra keys in target not present in template
    extra_lines: list[str] = []
    for k in existing_key_order:
        if k in primary_slot:
            continue
        if k in existing_active:
            extra_lines.extend(_custom_commented_lines(k))
            extra_lines.extend(existing_active[k][-1].lines)
            meta["preserved_extra"].append(k)
        elif k in existing_commented:
            non_empty = [ce for ce in existing_commented[k] if ce.value != ""]
            if non_empty:
                extra_lines.extend(_dedup_commented_lines(non_empty))
                meta["preserved_extra_commented"].append(k)

    if mode == "append":
        append_lines: list[str] = []
        handled_template_keys: set[str] = set()
        for idx, entry in enumerate(template_entries):
            if not entry.key:
                continue
            k = entry.key
            if idx != primary_slot.get(k) or k in handled_template_keys:
                continue
            handled_template_keys.add(k)
            if entry.kind == "active":
                if k in existing_active:
                    meta["kept_active"].append(k)
                elif k in existing_commented:
                    meta["kept_commented"].append(k)
                else:
                    meta["added"].append(k)
                    append_lines.extend(entry.lines)
            elif entry.kind == "commented":
                if k in existing_active:
                    meta["uncommented_kept"].append(k)
                elif k in existing_commented:
                    if _custom_commented_entries(k):
                        meta["kept_commented"].append(k)
                    else:
                        meta["commented_kept"].append(k)
                else:
                    if not active_only:
                        meta["commented_added"].append(k)
                        append_lines.extend(entry.lines)

        if not append_lines:
            return target_content, meta

        nl = "\r\n" if "\r\n" in target_content else newline
        body = target_content
        if body:
            if not body.endswith(("\n", "\r")):
                body += nl
            if body.strip() and not (body.endswith("\n\n") or body.endswith("\r\n\r\n")):
                body += nl
        appended = APPEND_SECTION_HEADER + nl + nl.join(append_lines) + nl
        return body + appended, meta

    # mode == "template"
    out_lines: list[str] = []
    for idx, entry in enumerate(template_entries):
        if entry.kind == "other" or not entry.key:
            out_lines.extend(entry.lines)
            continue

        k = entry.key
        p_idx = primary_slot.get(k)

        if entry.kind == "active":
            if idx != p_idx:
                continue
            if k in existing_active:
                out_lines.extend(_custom_commented_lines(k))
                out_lines.extend(existing_active[k][-1].lines)
                meta["kept_active"].append(k)
            elif k in existing_commented:
                out_lines.extend(_dedup_commented_lines(existing_commented[k]))
                meta["kept_commented"].append(k)
            else:
                out_lines.extend(entry.lines)
                meta["added"].append(k)
        elif entry.kind == "commented":
            if idx != p_idx:
                out_lines.extend(entry.lines)
                continue
            if k in existing_active:
                out_lines.extend(_custom_commented_lines(k))
                out_lines.extend(existing_active[k][-1].lines)
                meta["uncommented_kept"].append(k)
            elif k in existing_commented:
                custom_lines = _custom_commented_lines(k)
                if custom_lines:
                    out_lines.extend(custom_lines)
                    meta["kept_commented"].append(k)
                else:
                    out_lines.extend(entry.lines)
                    meta["commented_kept"].append(k)
            else:
                out_lines.extend(entry.lines)
                meta["commented_added"].append(k)

    if extra_lines:
        while out_lines and out_lines[-1] == "":
            out_lines.pop()
        if out_lines:
            out_lines.append("")
        out_lines.append(PRESERVED_SECTION_HEADER)
        out_lines.extend(extra_lines)

    if not out_lines:
        return "", meta

    return newline.join(out_lines) + newline, meta


def _is_same_path(p1: str, p2: str) -> bool:
    """Return True if two paths point to the same location (case/link aware)."""
    if os.path.exists(p1) and os.path.exists(p2):
        try:
            return os.path.samefile(p1, p2)
        except OSError:
            pass
    return os.path.normcase(os.path.realpath(p1)) == os.path.normcase(
        os.path.realpath(p2)
    )


def _atomic_write(path: str, content: str, mode: int = 0o600) -> None:
    """Atomically write UTF-8 content to `path` with restricted permissions."""
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".env-sync-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name == "posix":
            os.chmod(tmp_path, mode)
        attempts = 4 if os.name == "nt" else 1
        for attempt in range(attempts):
            try:
                os.replace(tmp_path, abs_path)
                break
            except PermissionError:
                if os.name != "nt" or attempt >= attempts - 1:
                    raise
                time.sleep(0.05)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _read_text_file(path: str, label: str) -> str:
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as fh:
            return fh.read()
    except UnicodeDecodeError as exc:
        raise EnvSyncError(f"{label} file is not valid UTF-8 ({path}): {exc}") from exc
    except OSError as exc:
        raise EnvSyncError(f"cannot read {label} file {path}: {exc}") from exc


def _suggest_example_alternative(missing_example_path: str) -> str | None:
    parent = os.path.dirname(os.path.abspath(missing_example_path))
    for name in (".env.sample", ".env.template", "env.example"):
        cand = os.path.join(parent, name)
        if os.path.isfile(cand):
            return cand
    return None


def sync_env_files(
    example_path: str,
    target_path: str,
    mode: str = "template",
    active_only: bool = False,
    dry_run: bool = False,
    check: bool = False,
    backup: bool = True,
    backup_path_override: str | None = None,
) -> SyncResult:
    """Sync `example_path` into `target_path` while preserving existing `.env` values."""
    ex_exp = os.path.expanduser(example_path)
    tg_exp = os.path.expanduser(target_path)

    if os.path.isdir(ex_exp):
        raise EnvSyncError(f"example path is a directory: {ex_exp}")
    if not os.path.isfile(ex_exp):
        alt = _suggest_example_alternative(ex_exp)
        hint = f" (found {alt}; pass --example {alt})" if alt else ""
        raise EnvSyncError(f"example file not found: {ex_exp}{hint}")

    if os.path.isdir(tg_exp):
        raise EnvSyncError(f"target path is a directory: {tg_exp}")

    if _is_same_path(ex_exp, tg_exp):
        raise EnvSyncError(
            f"example and target resolve to the same file: {os.path.realpath(tg_exp)}"
        )

    example_content = _read_text_file(ex_exp, "example")
    target_existed = os.path.exists(tg_exp)
    write_target = os.path.realpath(tg_exp) if os.path.islink(tg_exp) else tg_exp

    target_content: str | None = None
    existing_mode = 0o600
    warnings: list[str] = []

    if target_existed:
        if os.path.isdir(write_target):
            raise EnvSyncError(f"target path resolves to a directory: {write_target}")
        target_content = _read_text_file(write_target, "target")
        if os.name == "posix":
            try:
                existing_mode = stat.S_IMODE(os.stat(write_target).st_mode)
                if existing_mode & 0o077:
                    warnings.append(
                        f"{tg_exp} has permissions {oct(existing_mode)} (recommended: chmod 600 {tg_exp})"
                    )
            except OSError:
                existing_mode = 0o600

    rendered, meta = render_synced_env(
        example_content=example_content,
        target_content=target_content,
        mode=mode,
        active_only=active_only,
    )
    warnings.extend(meta["warnings"])

    changed = (not target_existed) or (rendered != target_content)

    if check:
        return SyncResult(
            ok=not changed,
            status="up_to_date" if not changed else "needs_sync",
            mode=mode,
            example_path=ex_exp,
            target_path=tg_exp,
            backup_path=None,
            target_existed=target_existed,
            changed=changed,
            in_sync=not changed,
            added=meta["added"],
            commented_added=meta["commented_added"],
            kept_active=meta["kept_active"],
            uncommented_kept=meta["uncommented_kept"],
            kept_commented=meta["kept_commented"],
            commented_kept=meta["commented_kept"],
            preserved_extra=meta["preserved_extra"],
            preserved_extra_commented=meta["preserved_extra_commented"],
            warnings=warnings,
        )

    if dry_run:
        return SyncResult(
            ok=True,
            status="up_to_date" if not changed else "dry_run",
            mode=mode,
            example_path=ex_exp,
            target_path=tg_exp,
            backup_path=None,
            target_existed=target_existed,
            changed=changed,
            in_sync=not changed,
            added=meta["added"],
            commented_added=meta["commented_added"],
            kept_active=meta["kept_active"],
            uncommented_kept=meta["uncommented_kept"],
            kept_commented=meta["kept_commented"],
            commented_kept=meta["commented_kept"],
            preserved_extra=meta["preserved_extra"],
            preserved_extra_commented=meta["preserved_extra_commented"],
            warnings=warnings,
        )

    if not changed:
        return SyncResult(
            ok=True,
            status="up_to_date",
            mode=mode,
            example_path=ex_exp,
            target_path=tg_exp,
            backup_path=None,
            target_existed=target_existed,
            changed=False,
            in_sync=True,
            added=meta["added"],
            commented_added=meta["commented_added"],
            kept_active=meta["kept_active"],
            uncommented_kept=meta["uncommented_kept"],
            kept_commented=meta["kept_commented"],
            commented_kept=meta["commented_kept"],
            preserved_extra=meta["preserved_extra"],
            preserved_extra_commented=meta["preserved_extra_commented"],
            warnings=warnings,
        )

    created_backup: str | None = None
    if target_existed and backup and target_content is not None:
        created_backup = (
            os.path.expanduser(backup_path_override)
            if backup_path_override
            else f"{tg_exp}.bak"
        )
        _atomic_write(created_backup, target_content, mode=0o600)

    _atomic_write(write_target, rendered, mode=existing_mode if target_existed else 0o600)

    return SyncResult(
        ok=True,
        status="synced" if target_existed else "created",
        mode=mode,
        example_path=ex_exp,
        target_path=tg_exp,
        backup_path=created_backup,
        target_existed=target_existed,
        changed=True,
        in_sync=True,
        added=meta["added"],
        commented_added=meta["commented_added"],
        kept_active=meta["kept_active"],
        uncommented_kept=meta["uncommented_kept"],
        kept_commented=meta["kept_commented"],
        commented_kept=meta["commented_kept"],
        preserved_extra=meta["preserved_extra"],
        preserved_extra_commented=meta["preserved_extra_commented"],
        warnings=warnings,
    )


def resolve_sync_paths(
    directory: str | None = None,
    example: str | None = None,
    target: str | None = None,
    default_dir: str | None = None,
    fallback_example: str | None = None,
) -> tuple[str, str]:
    """Resolve `(example_path, target_path)` from CLI options and defaults."""
    base_dir = os.path.abspath(default_dir or os.getcwd())
    if directory is not None:
        dir_exp = os.path.abspath(os.path.expanduser(directory))
        if os.path.isfile(dir_exp):
            raise EnvSyncError(
                "positional path must be a directory (use --example and --target for explicit files)"
            )
        if not os.path.isdir(dir_exp):
            raise EnvSyncError(f"directory not found: {directory}")
        base_dir = dir_exp

    target_path = (
        os.path.expanduser(target)
        if target
        else os.path.join(base_dir, ".env")
    )

    if example:
        example_path = os.path.expanduser(example)
    elif target and directory is None:
        sibling = os.path.join(
            os.path.dirname(os.path.abspath(target_path)), ".env.example"
        )
        if os.path.isfile(sibling):
            example_path = sibling
        elif fallback_example and os.path.isfile(fallback_example):
            example_path = fallback_example
        else:
            example_path = sibling
    else:
        example_path = os.path.join(base_dir, ".env.example")

    return example_path, target_path


def format_sync_report(res: SyncResult, verbose: bool = False) -> str:
    """Format a secret-free human-readable report of the sync operation."""
    lines = [
        f"env-sync [{res.mode}]: {res.status} ({res.example_path} -> {res.target_path})"
    ]
    if res.backup_path:
        lines.append(f"  backup: {res.backup_path}")

    def _add_key_line(label: str, keys: list[str], show_always_keys: bool = True) -> None:
        if not keys and not verbose:
            return
        if not keys:
            lines.append(f"  {label} (0)")
        elif show_always_keys or verbose:
            lines.append(f"  {label} ({len(keys)}): {', '.join(keys)}")
        else:
            lines.append(f"  {label}: {len(keys)} key(s)")

    _add_key_line("added", res.added, show_always_keys=True)
    _add_key_line("commented added", res.commented_added, show_always_keys=True)
    _add_key_line("preserved active", res.kept_active, show_always_keys=False)
    _add_key_line("preserved uncommented", res.uncommented_kept, show_always_keys=True)
    _add_key_line("preserved commented", res.kept_commented, show_always_keys=True)
    _add_key_line("commented template kept", res.commented_kept, show_always_keys=False)
    _add_key_line("preserved custom", res.preserved_extra, show_always_keys=True)
    _add_key_line(
        "preserved custom commented",
        res.preserved_extra_commented,
        show_always_keys=True,
    )
    return "\n".join(lines)


def add_env_sync_arguments(parser: argparse.ArgumentParser) -> None:
    """Attach CLI options for `env-sync`."""
    parser.add_argument(
        "directory",
        nargs="?",
        metavar="DIR",
        help="project directory containing .env.example and .env",
    )
    parser.add_argument(
        "-e",
        "--example",
        metavar="PATH",
        help="path to template file (default: <DIR>/.env.example)",
    )
    parser.add_argument(
        "-t",
        "--target",
        metavar="PATH",
        help="path to target .env file (default: <DIR>/.env)",
    )
    parser.add_argument(
        "--mode",
        choices=("template", "append"),
        default="template",
        help="template preserves .env.example layout/comments; append leaves existing .env untouched and appends missing keys",
    )
    parser.add_argument(
        "--active-only",
        action="store_true",
        help="in append mode, only append missing active keys and skip commented template keys",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="compute merge summary without writing .env or creating a backup",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 0 if .env is up to date, exit 1 if sync is needed (writes nothing)",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="do not create <target>.bak before updating an existing .env",
    )
    parser.add_argument(
        "--backup",
        metavar="PATH",
        help="explicit backup file path (default: <target>.bak)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="show key names for all categories (never prints values)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="env-sync",
        description="Sync .env.example entries into .env while preserving existing values.",
    )
    parser.add_argument(
        "--version", action="version", version=f"env-sync {__version__}"
    )
    parser.add_argument(
        "--json", action="store_true", help="machine-readable JSON output"
    )
    add_env_sync_arguments(parser)
    return parser


build_standalone_parser = build_parser


def _configure_utf8_stdio() -> None:
    """Ensure UTF-8 stdout/stderr on non-UTF-8 Windows consoles."""
    for stream in (sys.stdout, sys.stderr):
        if not hasattr(stream, "reconfigure"):
            continue
        enc = (getattr(stream, "encoding", "") or "").lower().replace("_", "-")
        if enc != "utf-8":
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    """Entrypoint for the standalone `env-sync` CLI."""
    _configure_utf8_stdio()
    args = build_parser().parse_args(argv)
    json_mode = bool(args.json)
    try:
        ex_path, tg_path = resolve_sync_paths(
            directory=args.directory,
            example=args.example,
            target=args.target,
            default_dir=os.getcwd(),
        )
        res = sync_env_files(
            example_path=ex_path,
            target_path=tg_path,
            mode=args.mode,
            active_only=bool(args.active_only),
            dry_run=bool(args.dry_run),
            check=bool(args.check),
            backup=not bool(args.no_backup),
            backup_path_override=args.backup,
        )
        if json_mode:
            print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
        else:
            for w in res.warnings:
                print(f"warning: {w}", file=sys.stderr)
            print(format_sync_report(res, verbose=bool(args.verbose)))
        return 0 if res.ok else 1
    except EnvSyncError as exc:
        msg = str(exc)
        if json_mode:
            print(
                json.dumps({"ok": False, "error": msg}, indent=2, ensure_ascii=False),
                file=sys.stderr,
            )
        else:
            print(f"error: {msg}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


standalone_main = main
