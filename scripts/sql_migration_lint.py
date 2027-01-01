#!/usr/bin/env python3
"""Static SQL migration safety, Postgres lock, RLS, and rollback-file linter.

Stdlib only, no network, no database required. Runs as Stage 1 before Docker
Supabase (`supabase db reset --local`) or Cloudflare D1 (`wrangler d1 --local`).

Usage:
  python3 scripts/sql_migration_lint.py --engine supabase supabase/migrations/*.sql
  python3 scripts/sql_migration_lint.py --engine d1 --require-rollback migrations/0044_foo.sql
  python3 scripts/sql_migration_lint.py --engine supabase --allowlist-base "$BASE_SHA" supabase/migrations/*.sql
"""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import unicodedata
from urllib.parse import urlparse

DESTRUCTIVE_PATTERNS = [
    ("drop_table_or_schema", re.compile(r"\bDROP\s+(?:TABLE|SCHEMA|DATABASE)\b", re.I),
     "Destructive DROP TABLE/SCHEMA/DATABASE requires Adam approval (archive instead of dropping)."),
    ("drop_column", re.compile(r"\bALTER\s+TABLE\b[^;]*\bDROP\s+COLUMN\b|\bDROP\s+COLUMN\b", re.I),
     "Destructive DROP COLUMN requires Adam approval (use expand-and-contract)."),
    ("truncate", re.compile(r"\bTRUNCATE\b", re.I),
     "Destructive TRUNCATE requires Adam approval."),
    ("delete_from", re.compile(r"\bDELETE\s+FROM\b", re.I),
     "Destructive DELETE FROM requires Adam approval (use soft-delete/archive)."),
    ("dynamic_execute", re.compile(r"\bEXECUTE\s+(?!FUNCTION\b|PROCEDURE\b)", re.I),
     "Dynamic SQL EXECUTE cannot be statically verified; rewrite as explicit SQL."),
]

POSTGRES_LOCK_PATTERNS = [
    ("non_concurrent_index", re.compile(r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\s+(?!CONCURRENTLY\b)", re.I),
     "Use CREATE INDEX CONCURRENTLY (or create index inside the same migration as a brand-new table) to avoid production write locks."),
    ("add_not_null_without_default",
     re.compile(r"\bALTER\s+TABLE\b[^;]*\bADD\s+(?:COLUMN\s+)?(?!CONSTRAINT\b)[^;]*\bNOT\s+NULL\b(?![^;]*\bDEFAULT\b)", re.I),
     "ADD COLUMN ... NOT NULL without DEFAULT fails on populated tables; add nullable or with a DEFAULT."),
    ("alter_column_type", re.compile(r"\bALTER\s+TABLE\b[^;]*\bALTER\s+COLUMN\b[^;]*\bTYPE\b", re.I),
     "ALTER COLUMN ... TYPE rewrites and locks the table; use expand-and-contract or get Adam approval."),
    ("set_not_null", re.compile(r"\bALTER\s+TABLE\b[^;]*\bALTER\s+COLUMN\b[^;]*\bSET\s+NOT\s+NULL\b", re.I),
     "SET NOT NULL acquires ACCESS EXCLUSIVE lock unless backed by a validated NOT VALID check constraint."),
]

CREATE_TABLE_RX = re.compile(
    r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:(?:\"public\"|public)\.)?\"?([A-Za-z_][A-Za-z0-9_]*)\"?",
    re.I,
)
ENABLE_RLS_RX = re.compile(
    r"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:(?:\"public\"|public)\.)?\"?([A-Za-z_][A-Za-z0-9_]*)\"?\s+ENABLE\s+ROW\s+LEVEL\s+SECURITY\b",
    re.I,
)
CREATE_INDEX_TABLE_RX = re.compile(
    r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?\S+\s+ON\s+(?:(?:\"public\"|public)\.)?\"?([A-Za-z_][A-Za-z0-9_]*)\"?",
    re.I,
)

SQL_ALLOWLIST_PATH = "scripts/sql_allowlist.json"
SQL_ALLOWLIST_VERSION = 1
SQL_ALLOWLIST_MAX_BYTES = 262144
SQL_ALLOWLIST_MAX_ENTRIES = 500
SQL_ALLOWLIST_GITHUB_OWNER = "agallardo55"
_ALLOWLIST_REQUIRED_KEYS = frozenset({
    "path", "sha256", "repo", "release_pr", "author_model", "reviewed_by",
    "review_url", "backup_note", "undo_note",
})
_ALLOWLIST_PATH_RX = re.compile(r"[A-Za-z0-9._/-]+")
_ALLOWLIST_SHA256_RX = re.compile(r"[0-9a-f]{64}")
_ALLOWLIST_REPO_RX = re.compile(
    r"^" + re.escape(SQL_ALLOWLIST_GITHUB_OWNER) + r"/([A-Za-z0-9_.-]+)$"
)
_ALLOWLIST_PLACEHOLDER_RX = re.compile(
    r"^(?:tbd|todo|n/?a|none|pending|unknown|unreviewed|self|me|author|same|-+|\[.*\]|\.+)$", re.I
)
_ALLOWLIST_GITHUB_PR_PATH_RX = re.compile(
    r"^/" + re.escape(SQL_ALLOWLIST_GITHUB_OWNER) + r"/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)$"
)
_ALLOWLIST_GITHUB_FRAGMENT_RX = re.compile(
    r"^(?:(?:pullrequestreview|issuecomment)-[1-9][0-9]*|discussion_r[1-9][0-9]*)$"
)
_MODEL_PROVIDERS = {
    "anthropic": "claude",
    "openai": "openai",
    "google": "gemini",
    "xai": "grok",
}
_CLAUDE_TIERS = frozenset({"opus", "sonnet", "haiku"})
_CLAUDE_EXTRAS = frozenset({"thinking", "fast"})
_GPT_EXTRAS = frozenset({"mini", "nano", "codex", "sol", "pro", "turbo", "max", "instant", "thinking"})
_O_EXTRAS = frozenset({"mini", "pro", "high"})
_GEMINI_EXTRAS = frozenset({"pro", "flash", "lite", "ultra", "neon", "helium", "carbon", "hydrogen", "preview", "exp"})
_GROK_EXTRAS = frozenset({"mini", "fast", "heavy", "code"})
_NON_OVERRIDABLE_ERROR_CODES = frozenset({"missing_rollback_file"})


def strip_sql_comments(sql):
    return re.sub(r"/\*.*?\*/|--[^\n]*", " ", sql, flags=re.S)


def split_statements(clean_sql):
    return [stmt.strip() for stmt in clean_sql.split(";") if stmt.strip()]


def expected_rollback_paths(migration_path):
    p = Path(migration_path)
    stem = p.stem
    parent = p.parent
    return [
        parent.parent / "rollbacks" / f"{stem}.down.sql",
        parent / "rollbacks" / f"{stem}.down.sql",
        parent / f"{stem}.down.sql",
    ]


def lint_sql(sql, engine="supabase", filename="", require_rollback=False, existing_paths=None):
    clean = strip_sql_comments(sql)
    stmts = split_statements(clean)
    errors = []
    warnings = []
    created_tables = {m.group(1).lower() for m in CREATE_TABLE_RX.finditer(clean)}
    rls_tables = {m.group(1).lower() for m in ENABLE_RLS_RX.finditer(clean)}

    for stmt in stmts:
        for code, rx, msg in DESTRUCTIVE_PATTERNS:
            if rx.search(stmt):
                errors.append({"code": code, "file": filename, "message": msg})
        if engine == "supabase":
            for code, rx, msg in POSTGRES_LOCK_PATTERNS:
                if rx.search(stmt):
                    if code == "non_concurrent_index":
                        idx_match = CREATE_INDEX_TABLE_RX.search(stmt)
                        if idx_match and idx_match.group(1).lower() in created_tables:
                            continue
                    warnings.append({"code": code, "file": filename, "message": msg})

    if engine == "supabase":
        for table in sorted(created_tables - rls_tables):
            errors.append({
                "code": "missing_rls",
                "file": filename,
                "message": f"New Supabase table '{table}' is missing ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            })

    if require_rollback and filename:
        candidates = expected_rollback_paths(filename)
        if existing_paths is not None:
            found = any(str(c) in existing_paths for c in candidates)
        else:
            found = any(c.is_file() for c in candidates)
        if not found:
            errors.append({
                "code": "missing_rollback_file",
                "file": filename,
                "message": f"Missing sibling rollback file (expected one of: {', '.join(str(c) for c in candidates)})",
            })

    classification = "destructive" if any(e["code"] in {p[0] for p in DESTRUCTIVE_PATTERNS} for e in errors) else "additive"
    return {
        "file": filename,
        "engine": engine,
        "classification": classification,
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
    }


def _git_bytes(args):
    res = subprocess.run(["git", *args], capture_output=True)
    if res.returncode != 0:
        err = (res.stderr or b"").decode("utf-8", "replace").strip()
        raise ValueError(f"git {' '.join(args)} failed: {err or f'exit {res.returncode}'}")
    return res.stdout


def _strict_json_loads(raw_bytes, label):
    if len(raw_bytes) > SQL_ALLOWLIST_MAX_BYTES:
        raise ValueError(f"{label}: exceeds max size of {SQL_ALLOWLIST_MAX_BYTES} bytes")
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise ValueError(f"{label}: UTF-8 BOM is not allowed")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label}: not valid UTF-8 ({exc})") from None

    def no_dupes(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError(f"{label}: duplicate JSON key {k!r}")
            obj[k] = v
        return obj

    def no_constants(token):
        raise ValueError(f"{label}: non-standard JSON constant {token!r}")

    try:
        return json.loads(text, object_pairs_hook=no_dupes, parse_constant=no_constants)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label}: invalid JSON ({exc.msg} at line {exc.lineno})") from None


def _validate_allowlist_path(path, label):
    if not isinstance(path, str) or not path:
        raise ValueError(f"{label}: path must be a non-empty string")
    if len(path) > 512:
        raise ValueError(f"{label}: path exceeds 512 characters")
    if not path.isascii():
        raise ValueError(f"{label}: path {path!r} must be ASCII only")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in path):
        raise ValueError(f"{label}: path {path!r} contains control characters")
    if "\\" in path:
        raise ValueError(f"{label}: path {path!r} must use forward slashes only")
    if path.startswith("/") or path.endswith("/"):
        raise ValueError(f"{label}: path {path!r} must be a relative file path, not absolute or a folder")
    if any(c in path for c in "*?[]{}~"):
        raise ValueError(f"{label}: path {path!r} must not contain wildcards")
    if not _ALLOWLIST_PATH_RX.fullmatch(path):
        raise ValueError(f"{label}: path {path!r} contains disallowed characters")
    parts = path.split("/")
    if any(p in ("", ".", "..", ".git") for p in parts):
        raise ValueError(f"{label}: path {path!r} contains empty, dot, parent or .git segment")
    if not path.lower().endswith(".sql"):
        raise ValueError(f"{label}: path {path!r} must be a .sql file")
    return path


def _validate_allowlist_text(value, field, label, max_len=500):
    if not isinstance(value, str):
        raise ValueError(f"{label}: {field} must be a string")
    if not value or value != value.strip():
        raise ValueError(f"{label}: {field} must be non-empty without leading or trailing whitespace")
    if len(value) > max_len:
        raise ValueError(f"{label}: {field} exceeds {max_len} characters")
    if any(unicodedata.category(c) in ("Cc", "Cf") for c in value):
        raise ValueError(f"{label}: {field} contains control or invisible format characters")
    if _ALLOWLIST_PLACEHOLDER_RX.match(value):
        raise ValueError(f"{label}: {field} cannot be a placeholder ({value!r})")
    return value


def _normalize_version(parts):
    nums = [str(int(p)) for p in parts]
    while len(nums) > 1 and nums[-1] == "0":
        nums.pop()
    return ".".join(nums)


def _parse_known_model(value, field, label):
    _validate_allowlist_text(value, field, label, max_len=120)
    if not value.isascii():
        raise ValueError(f"{label}: {field} must be ASCII only")
    raw = value.strip()
    expected_family = None
    if "/" in raw:
        provider, rest = raw.split("/", 1)
        expected_family = _MODEL_PROVIDERS.get(provider.lower())
        if expected_family is None or "/" in rest or not rest:
            raise ValueError(f"{label}: {field} ({value!r}) has unknown provider prefix")
        raw = rest
    raw = re.sub(r"(?:\[(?:[0-9]+[kKmM])\]|\((?:low|medium|high|xhigh)\))\s*$", "", raw, flags=re.I).strip()
    if not raw or not re.fullmatch(r"[A-Za-z0-9._\s-]+", raw):
        raise ValueError(f"{label}: {field} ({value!r}) is not a known model identifier")
    tokens = [t for t in re.split(r"[-_.\s]+", raw.lower()) if t]
    non_date = [t for t in tokens if not re.fullmatch(r"20\d{6}", t)]
    words = [t for t in non_date if not t.isdigit()]
    digits = [t for t in non_date if t.isdigit()]

    result = None
    if "claude" in words:
        rest_words = [w for w in words if w != "claude"]
        tiers = [w for w in rest_words if w in _CLAUDE_TIERS]
        unknown = [w for w in rest_words if w not in _CLAUDE_TIERS and w not in _CLAUDE_EXTRAS]
        if len(tiers) != 1 or unknown or not (1 <= len(digits) <= 2):
            raise ValueError(f"{label}: {field} ({value!r}) is not a known Claude model")
        result = ("claude", _normalize_version(digits))
    elif "gpt" in words:
        rest_words = [w for w in words if w != "gpt"]
        unknown = [w for w in rest_words if w not in _GPT_EXTRAS]
        if unknown or not (1 <= len(digits) <= 2):
            raise ValueError(f"{label}: {field} ({value!r}) is not a known GPT model")
        result = ("openai", _normalize_version(digits))
    else:
        o_match = [w for w in words if re.fullmatch(r"o[134]", w)]
        if len(o_match) == 1 and not digits:
            rest_words = [w for w in words if w != o_match[0]]
            if all(w in _O_EXTRAS for w in rest_words):
                result = ("openai", o_match[0])
        elif "gemini" in words:
            rest_words = [w for w in words if w != "gemini"]
            unknown = [w for w in rest_words if w not in _GEMINI_EXTRAS]
            if unknown or not (1 <= len(digits) <= 2):
                raise ValueError(f"{label}: {field} ({value!r}) is not a known Gemini model")
            result = ("gemini", _normalize_version(digits))
        elif "grok" in words:
            rest_words = [w for w in words if w != "grok"]
            unknown = [w for w in rest_words if w not in _GROK_EXTRAS]
            if unknown or not (1 <= len(digits) <= 2):
                raise ValueError(f"{label}: {field} ({value!r}) is not a known Grok model")
            result = ("grok", _normalize_version(digits))

    if result is None:
        raise ValueError(f"{label}: {field} ({value!r}) is not a known model identifier")
    if expected_family is not None and result[0] != expected_family:
        raise ValueError(f"{label}: {field} ({value!r}) provider does not match model family {result[0]!r}")
    return result


def _validate_allowlist_repo(value, label, expected_repo=None):
    _validate_allowlist_text(value, "repo", label, max_len=200)
    if not value.isascii():
        raise ValueError(f"{label}: repo must be ASCII only")
    match = _ALLOWLIST_REPO_RX.fullmatch(value)
    if not match or match.group(1) in (".", ".."):
        raise ValueError(f'{label}: repo must match "{SQL_ALLOWLIST_GITHUB_OWNER}/<repo>"')
    if expected_repo is None:
        expected_repo = os.environ.get("GITHUB_REPOSITORY", "").strip() or None
    if expected_repo and value.lower() != expected_repo.lower():
        raise ValueError(
            f"{label}: repo {value!r} does not match expected repo {expected_repo!r}"
        )
    return value


def _validate_review_url(value, label, entry_repo, entry_pr):
    _validate_allowlist_text(value, "review_url", label, max_len=500)
    if not value.isascii() or any(c.isspace() for c in value):
        raise ValueError(f"{label}: review_url must be an ASCII URL without whitespace")
    parsed = urlparse(value)
    if (parsed.scheme != "https" or parsed.netloc != "github.com"
            or parsed.username or parsed.password or parsed.params or parsed.query):
        raise ValueError(
            f"{label}: review_url must be an https://github.com/{entry_repo}/pull/{entry_pr}#<review-or-comment> link"
        )
    match = _ALLOWLIST_GITHUB_PR_PATH_RX.fullmatch(parsed.path)
    if not match or match.group(1) in (".", ".."):
        raise ValueError(f"{label}: review_url must point to a pull request in {SQL_ALLOWLIST_GITHUB_OWNER}/*")
    link_repo = f"{SQL_ALLOWLIST_GITHUB_OWNER}/{match.group(1)}"
    link_pr = int(match.group(2))
    if link_repo.lower() != entry_repo.lower():
        raise ValueError(
            f"{label}: review_url repo {link_repo!r} does not match entry repo {entry_repo!r}"
        )
    if link_pr != entry_pr:
        raise ValueError(
            f"{label}: review_url PR #{link_pr} does not match entry release_pr #{entry_pr}"
        )
    if not _ALLOWLIST_GITHUB_FRAGMENT_RX.fullmatch(parsed.fragment):
        raise ValueError(
            f"{label}: review_url must link to a pull request review or comment "
            "(#pullrequestreview-<id>, #issuecomment-<id>, or #discussion_r<id>)"
        )
    return value


def parse_sql_allowlist(raw_bytes, source=SQL_ALLOWLIST_PATH, expected_repo=None):
    """Parse and strictly validate a SQL allowlist JSON blob. Returns {exact_path: entry}."""
    label_root = f"Invalid SQL allowlist ({source})"
    doc = _strict_json_loads(raw_bytes, label_root)
    if not isinstance(doc, dict) or set(doc) != {"version", "entries"}:
        raise ValueError(f'{label_root}: top-level object must have exact keys "version" and "entries"')
    if type(doc["version"]) is not int or doc["version"] != SQL_ALLOWLIST_VERSION:
        raise ValueError(f"{label_root}: version must be integer {SQL_ALLOWLIST_VERSION}")
    entries = doc["entries"]
    if not isinstance(entries, list):
        raise ValueError(f"{label_root}: entries must be a list")
    if len(entries) > SQL_ALLOWLIST_MAX_ENTRIES:
        raise ValueError(f"{label_root}: too many entries ({len(entries)} > {SQL_ALLOWLIST_MAX_ENTRIES})")
    parsed = {}
    seen_lower = {}
    for idx, entry in enumerate(entries):
        label = f"Invalid SQL allowlist ({source}, entry #{idx + 1})"
        if not isinstance(entry, dict) or set(entry) != _ALLOWLIST_REQUIRED_KEYS:
            raise ValueError(f"{label}: must have exact keys {sorted(_ALLOWLIST_REQUIRED_KEYS)}")
        path = _validate_allowlist_path(entry["path"], label)
        lower = path.lower()
        if path in parsed:
            raise ValueError(f"{label}: duplicate path {path!r}")
        if lower in seen_lower:
            raise ValueError(f"{label}: case-colliding path {path!r} conflicts with {seen_lower[lower]!r}")
        sha = entry["sha256"]
        if not isinstance(sha, str) or not _ALLOWLIST_SHA256_RX.fullmatch(sha):
            raise ValueError(f"{label}: sha256 must be 64 lowercase hex characters")
        repo = _validate_allowlist_repo(entry["repo"], label, expected_repo=expected_repo)
        release_pr = entry["release_pr"]
        if type(release_pr) is not int or release_pr < 1:
            raise ValueError(f"{label}: release_pr must be a positive integer")
        author_key = _parse_known_model(entry["author_model"], "author_model", label)
        reviewer_key = _parse_known_model(entry["reviewed_by"], "reviewed_by", label)
        if author_key == reviewer_key:
            raise ValueError(
                f"{label}: reviewed_by ({entry['reviewed_by']!r} -> {reviewer_key}) must be a different "
                f"model from author_model ({entry['author_model']!r} -> {author_key})"
            )
        review_url = _validate_review_url(entry["review_url"], label, repo, release_pr)
        backup_note = _validate_allowlist_text(entry["backup_note"], "backup_note", label, max_len=500)
        undo_note = _validate_allowlist_text(entry["undo_note"], "undo_note", label, max_len=500)
        seen_lower[lower] = path
        parsed[path] = {
            "path": path,
            "sha256": sha,
            "repo": repo,
            "release_pr": release_pr,
            "author_model": entry["author_model"],
            "reviewed_by": entry["reviewed_by"],
            "review_url": review_url,
            "backup_note": backup_note,
            "undo_note": undo_note,
        }
    return parsed


def _git_regular_blob_oid(ref, path, label):
    if not isinstance(ref, str) or not ref or ref.startswith("-") or "\0" in ref:
        raise ValueError(f"{label}: invalid git ref {ref!r}")
    raw = _git_bytes(["ls-tree", "-z", ref, "--", path]).decode("utf-8", "strict")
    if not raw:
        return None
    if not raw.endswith("\0"):
        raise ValueError(f"{label}: unexpected git ls-tree output for {path}")
    records = [r for r in raw.split("\0") if r]
    if len(records) != 1:
        raise ValueError(f"{label}: expected one tree entry for {path}, got {len(records)}")
    metadata, sep, recorded_path = records[0].partition("\t")
    if not sep or recorded_path != path:
        raise ValueError(f"{label}: tree entry path {recorded_path!r} does not match {path!r}")
    parts = metadata.split()
    if len(parts) != 3:
        raise ValueError(f"{label}: malformed git tree metadata for {path}")
    mode, kind, oid = parts
    if mode != "100644" or kind != "blob":
        raise ValueError(f"{label}: {path} must be a regular file (100644 blob), got {mode} {kind}")
    if not re.fullmatch(r"[0-9a-f]{40,64}", oid):
        raise ValueError(f"{label}: invalid git object id for {path}")
    return oid


def _read_git_blob(oid, label, max_bytes=None):
    if max_bytes is not None:
        try:
            size = int(_git_bytes(["cat-file", "-s", oid]).decode("ascii").strip())
        except ValueError as exc:
            raise ValueError(f"{label}: could not inspect blob size ({exc})") from None
        if size > max_bytes:
            raise ValueError(f"{label}: exceeds max size of {max_bytes} bytes ({size} bytes)")
    data = _git_bytes(["cat-file", "blob", oid])
    if max_bytes is not None and len(data) > max_bytes:
        raise ValueError(f"{label}: exceeds max size of {max_bytes} bytes ({len(data)} bytes)")
    return data


def load_sql_allowlist(base_ref, expected_repo=None):
    """Load scripts/sql_allowlist.json strictly from base_ref in git. Fails closed on any error."""
    label = f"Unreadable SQL allowlist from base {base_ref}"
    oid = _git_regular_blob_oid(base_ref, SQL_ALLOWLIST_PATH, label)
    if oid is None:
        return {}
    raw = _read_git_blob(oid, label, max_bytes=SQL_ALLOWLIST_MAX_BYTES)
    return parse_sql_allowlist(raw, source=f"{base_ref}:{SQL_ALLOWLIST_PATH}", expected_repo=expected_repo)


def _verify_working_tree_file(path, expected_bytes):
    root = Path.cwd().resolve(strict=True)
    cur = root
    for part in path.split("/"):
        try:
            names = os.listdir(cur)
        except OSError as exc:
            raise ValueError(f"SQL allowlist rejected {path}: cannot inspect directory ({exc.strerror or exc})") from None
        if part not in names:
            raise ValueError(f"SQL allowlist rejected {path}: exact-case file missing in working tree")
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"SQL allowlist rejected {path}: symlink in path")
    try:
        st = cur.lstat()
    except OSError as exc:
        raise ValueError(f"SQL allowlist rejected {path}: cannot stat working-tree file ({exc.strerror or exc})") from None
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"SQL allowlist rejected {path}: not a regular file in working tree")
    if not cur.resolve(strict=True).is_relative_to(root):
        raise ValueError(f"SQL allowlist rejected {path}: resolves outside repository root")
    if cur.read_bytes() != expected_bytes:
        raise ValueError(f"SQL allowlist rejected {path}: working-tree bytes differ from HEAD blob")


def _resolve_pr_number(cli_pr=None):
    if cli_pr is not None:
        if cli_pr < 1:
            raise ValueError(f"Invalid --pr value: {cli_pr!r}")
        return cli_pr
    raw = os.environ.get("PR_NUMBER", "").strip()
    if raw:
        if not raw.isdigit() or int(raw) < 1:
            raise ValueError(f"Invalid PR_NUMBER environment variable: {raw!r}")
        return int(raw)
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if event_path:
        try:
            event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            event = {}
        if isinstance(event, dict):
            pr = event.get("pull_request")
            if isinstance(pr, dict) and type(pr.get("number")) is int and pr["number"] >= 1:
                return pr["number"]
    return None


def _match_sql_allowlist(raw_path, allowlist, current_pr=None):
    """Return (entry, sha256) if raw_path matches an exact entry and HEAD/working-tree bytes."""
    entry = allowlist.get(raw_path)
    if entry is None:
        return None
    if current_pr is None and os.environ.get("GITHUB_ACTIONS") == "true":
        return None
    if current_pr is not None and entry["release_pr"] != current_pr:
        return None
    oid = _git_regular_blob_oid("HEAD", raw_path, f"SQL allowlist check for {raw_path}")
    if oid is None:
        return None
    head_bytes = _read_git_blob(oid, f"SQL allowlist check for {raw_path}")
    _verify_working_tree_file(raw_path, head_bytes)
    actual = hashlib.sha256(head_bytes).hexdigest()
    if not hmac.compare_digest(actual, entry["sha256"]):
        return None
    return entry, actual


def _append_step_summary(markdown_text):
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    with open(summary_path, "a", encoding="utf-8") as handle:
        handle.write(markdown_text.rstrip("\n") + "\n\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Static SQL migration safety, Postgres lock, and RLS linter")
    parser.add_argument("--engine", choices=("supabase", "d1"), required=True)
    parser.add_argument("--require-rollback", action="store_true")
    parser.add_argument("--strict-locks", action="store_true", help="Fail on Postgres lock warnings too")
    parser.add_argument("--allowlist-base", default="",
                        help="Trusted git base ref to read scripts/sql_allowlist.json from (fails closed on error)")
    parser.add_argument("--repo", default="", help="Expected GitHub owner/repo slug for allowlist entries")
    parser.add_argument("--pr", type=int, default=None, help="Current pull request number for allowlist matching")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("files", nargs="*")
    args = parser.parse_args(argv)

    allowlist = {}
    current_pr = None
    if args.allowlist_base:
        try:
            expected_repo = args.repo.strip() or None
            allowlist = load_sql_allowlist(args.allowlist_base, expected_repo=expected_repo)
            current_pr = _resolve_pr_number(args.pr)
        except ValueError as exc:
            if args.as_json:
                print(json.dumps({"ok": False, "error": str(exc), "results": []}, indent=2))
            else:
                print(f"::error::{exc}")
            return 1

    results = []
    failed = False
    allowlisted_passed = []
    for raw in args.files:
        path = Path(raw)
        if path.is_symlink():
            msg = f"Symlink SQL path rejected: {raw}"
            if args.as_json:
                print(json.dumps({"ok": False, "error": msg, "results": results}, indent=2))
            else:
                print(f"::error file={raw}::{msg}")
            return 1
        if not path.is_file():
            continue
        res = lint_sql(path.read_text(encoding="utf-8", errors="replace"),
                       engine=args.engine, filename=raw, require_rollback=args.require_rollback)
        needs_override = (not res["ok"]) or (args.strict_locks and bool(res["warnings"]))
        if needs_override and allowlist:
            try:
                matched = _match_sql_allowlist(raw, allowlist, current_pr=current_pr)
            except ValueError as exc:
                if args.as_json:
                    print(json.dumps({"ok": False, "error": str(exc), "results": results}, indent=2))
                else:
                    print(f"::error file={raw}::{exc}")
                return 1
            if matched is not None:
                entry, digest = matched
                remaining_errors = [e for e in res["errors"] if e["code"] in _NON_OVERRIDABLE_ERROR_CODES]
                overridden_errors = [e for e in res["errors"] if e["code"] not in _NON_OVERRIDABLE_ERROR_CODES]
                overridden_warnings = list(res["warnings"]) if args.strict_locks else []
                res["allowlisted"] = True
                res["allowlist_entry"] = entry
                res["overridden_errors"] = overridden_errors
                if overridden_warnings:
                    res["overridden_warnings"] = overridden_warnings
                res["errors"] = remaining_errors
                res["ok"] = not remaining_errors
                allowlisted_passed.append((raw, digest, entry, overridden_errors, overridden_warnings))
                if remaining_errors:
                    failed = True
            else:
                failed = True
        elif needs_override:
            failed = True
        results.append(res)

    if args.as_json:
        print(json.dumps({"ok": not failed, "results": results}, indent=2))
    else:
        for res in results:
            for e in res["errors"]:
                print(f"::error file={e['file']}::[{e['code']}] {e['message']}")
            for w in res["warnings"]:
                level = "error" if (args.strict_locks and not res.get("allowlisted")) else "warning"
                print(f"::{level} file={w['file']}::[{w['code']}] {w['message']}")
        for raw, digest, entry, overridden_errors, overridden_warnings in allowlisted_passed:
            codes = sorted({e["code"] for e in overridden_errors} | {w["code"] for w in overridden_warnings})
            code_list = ", ".join(codes) or "none"
            print(
                f"::warning title=SQL allowlist override (treated as destructive)::"
                f"{raw} ({entry['repo']}#{entry['release_pr']}) overrode sql_migration_lint ({code_list}). "
                f"Backup: {entry['backup_note']} | Undo: {entry['undo_note']} | Review: {entry['review_url']}"
            )
            summary_md = "\n".join([
                f"## Warning: SQL allowlist override — treated as destructive (`{raw}`)",
                "",
                "**Every allowlisted SQL file is treated as destructive (nothing is inferred from the SQL text).**",
                "",
                f"- Repo / release PR: `{entry['repo']}#{entry['release_pr']}`",
                f"- Exact SHA-256: `{digest}`",
                f"- Overridden `sql_migration_lint` codes: `{code_list}`",
                f"- Backup note: {entry['backup_note']}",
                f"- Undo note: {entry['undo_note']}",
                f"- Review claim (for Adam to check, not proof): `{entry['reviewed_by']}` "
                f"reviewing `{entry['author_model']}` — {entry['review_url']}",
            ])
            _append_step_summary(summary_md)
        if allowlisted_passed:
            print(
                f"SQL allowlist summary: {len(allowlisted_passed)} file(s) passed via "
                f"{args.allowlist_base}:{SQL_ALLOWLIST_PATH} (all treated as destructive): "
                + ", ".join(p for p, _, _, _, _ in allowlisted_passed)
            )
        if not failed:
            print(f"sql_migration_lint ({args.engine}): {len(results)} file(s) passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
