#!/usr/bin/env python3
"""Static SQL migration safety, Postgres lock, RLS, and rollback-file linter.

Stdlib only, no network, no database required. Runs as Stage 1 before Docker
Supabase (`supabase db reset --local`) or Cloudflare D1 (`wrangler d1 --local`).

Usage:
  python3 scripts/sql_migration_lint.py --engine supabase supabase/migrations/*.sql
  python3 scripts/sql_migration_lint.py --engine d1 --require-rollback migrations/0044_foo.sql
"""
import argparse
import json
from pathlib import Path
import re
import sys

DESTRUCTIVE_PATTERNS = [
    ("drop_table_or_schema", re.compile(r"\bDROP\s+(?:TABLE|SCHEMA|DATABASE)\b", re.I),
     "Destructive DROP TABLE/SCHEMA/DATABASE requires Adam approval (archive instead of dropping)."),
    ("drop_column", re.compile(r"\bALTER\s+TABLE\b[^;]*\bDROP\s+COLUMN\b|\bDROP\s+COLUMN\b", re.I),
     "Destructive DROP COLUMN requires Adam approval (use expand-and-contract)."),
    ("truncate", re.compile(r"\bTRUNCATE\b", re.I),
     "Destructive TRUNCATE requires Adam approval."),
    ("delete_from", re.compile(r"\bDELETE\s+FROM\b", re.I),
     "Destructive DELETE FROM requires Adam approval (use soft-delete/archive)."),
]

DYNAMIC_EXECUTE_MSG = "Dynamic SQL EXECUTE cannot be statically verified; rewrite as explicit SQL."
EXECUTE_TOKEN_RX = re.compile(r"\bEXECUTE\b", re.I)
PRIVILEGE_EXECUTE_BEFORE_RX = re.compile(
    r"\b(?:GRANT|REVOKE)(?:\s+GRANT\s+OPTION\s+FOR)?\s+$",
    re.I,
)
PRIVILEGE_EXECUTE_AFTER_RX = re.compile(
    r"^\s+ON\s+(?:ALL\s+(?:FUNCTIONS|PROCEDURES|ROUTINES)\s+IN\s+SCHEMA|FUNCTIONS?|PROCEDURES?|ROUTINES?)\b",
    re.I,
)
TRIGGER_CREATE_RX = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\b",
    re.I,
)
TRIGGER_EXECUTE_AFTER_RX = re.compile(
    r"^\s+(?:FUNCTION|PROCEDURE)\b",
    re.I,
)


def _has_dynamic_execute(stmt):
    """Return True if any EXECUTE token in stmt is outside privilege or trigger syntax."""
    for match in EXECUTE_TOKEN_RX.finditer(stmt):
        before = stmt[:match.start()]
        after = stmt[match.end():]
        if (
            PRIVILEGE_EXECUTE_BEFORE_RX.search(before)
            and PRIVILEGE_EXECUTE_AFTER_RX.search(after)
        ):
            continue
        if (
            TRIGGER_CREATE_RX.search(before)
            and TRIGGER_EXECUTE_AFTER_RX.search(after)
        ):
            continue
        return True
    return False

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


UNTERMINATED_SQL_MSG = "Unterminated SQL comment, string, identifier, or dollar-quoted block; cannot verify safely."
DOLLAR_TAG_RX = re.compile(r"\$(?:[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*)?\$")
BODY_PREFIX_RX = re.compile(
    r"\b(?:DO(?:\s+LANGUAGE\s+(?:[A-Za-z_][A-Za-z0-9_]*|''|\"\"))?|AS)\s*$",
    re.I,
)
MAX_BODY_DEPTH = 16


def _scan_sql(sql):
    """Scan SQL respecting nested block comments, line comments, strings, identifiers and dollar quotes.

    Returns (ddl_text, code_text, embedded_bodies, error_reason):
      - ddl_text: comments stripped, strings/dollar-quotes masked to '', quoted identifiers kept.
      - code_text: comments stripped, strings/dollar-quotes masked to '', quoted identifiers masked to "".
      - embedded_bodies: code strings extracted from DO / AS bodies for recursive scanning.
      - error_reason: non-None if any comment/string/identifier/dollar-quote is unterminated or unverified.
    """
    n = len(sql)
    i = 0
    ddl_out = []
    code_out = []
    bodies = []

    while i < n:
        ch = sql[i]

        # Nested block comment: /* ... /* ... */ ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if sql[i] == "/" and i + 1 < n and sql[i + 1] == "*":
                    depth += 1
                    i += 2
                elif sql[i] == "*" and i + 1 < n and sql[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            if depth != 0:
                return "", "", [], "unterminated block comment"
            ddl_out.append(" ")
            code_out.append(" ")
            continue

        # Line comment: -- ... \n
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            ddl_out.append(" ")
            code_out.append(" ")
            continue

        # Escape string: E'...' / e'...' (standalone E/e prefix)
        if ch in ("e", "E") and i + 1 < n and sql[i + 1] == "'" and (
            i == 0 or not (sql[i - 1].isalnum() or sql[i - 1] in ("_", "$"))
        ):
            is_body = bool(BODY_PREFIX_RX.search("".join(code_out)))
            j = i + 2
            chars = []
            closed = False
            while j < n:
                c = sql[j]
                if c == "\\":
                    if j + 1 >= n:
                        return "", "", [], "unterminated escape string"
                    nxt = sql[j + 1]
                    if is_body and nxt in "xXuU01234567":
                        return "", "", [], "encoded escape sequence in SQL body"
                    esc_map = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}
                    chars.append(esc_map.get(nxt, nxt))
                    j += 2
                elif c == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        chars.append("'")
                        j += 2
                    else:
                        j += 1
                        closed = True
                        break
                else:
                    chars.append(c)
                    j += 1
            if not closed:
                return "", "", [], "unterminated escape string"
            ddl_out.append("''")
            code_out.append("''")
            if is_body:
                bodies.append("".join(chars))
            i = j
            continue

        # Standard single-quoted string: '...' ('' escapes quote)
        if ch == "'":
            is_body = bool(BODY_PREFIX_RX.search("".join(code_out)))
            j = i + 1
            chars = []
            closed = False
            while j < n:
                c = sql[j]
                if c == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        chars.append("'")
                        j += 2
                    else:
                        j += 1
                        closed = True
                        break
                else:
                    chars.append(c)
                    j += 1
            if not closed:
                return "", "", [], "unterminated string literal"
            ddl_out.append("''")
            code_out.append("''")
            if is_body:
                bodies.append("".join(chars))
            i = j
            continue

        # Quoted identifier: "..." ("" escapes double-quote)
        if ch == '"':
            start = i
            j = i + 1
            closed = False
            while j < n:
                if sql[j] == '"':
                    if j + 1 < n and sql[j + 1] == '"':
                        j += 2
                    else:
                        j += 1
                        closed = True
                        break
                else:
                    j += 1
            if not closed:
                return "", "", [], "unterminated quoted identifier"
            ddl_out.append(sql[start:j])
            code_out.append('""')
            i = j
            continue

        # Dollar-quoted block: $$...$$ or $tag$...$tag$
        if ch == "$":
            m = DOLLAR_TAG_RX.match(sql, i)
            if m:
                tag = m.group(0)
                is_body = bool(BODY_PREFIX_RX.search("".join(code_out)))
                end = sql.find(tag, m.end())
                if end == -1:
                    return "", "", [], f"unterminated dollar-quoted block ({tag})"
                body = sql[m.end():end]
                ddl_out.append("''")
                code_out.append("''")
                if is_body:
                    bodies.append(body)
                i = end + len(tag)
                continue

        ddl_out.append(ch)
        code_out.append(ch)
        i += 1

    return "".join(ddl_out), "".join(code_out), bodies, None


def strip_sql_comments(sql):
    """Strip SQL line and nested block comments while preserving strings and identifiers."""
    n = len(sql)
    i = 0
    out = []
    while i < n:
        ch = sql[i]
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if sql[i] == "/" and i + 1 < n and sql[i + 1] == "*":
                    depth += 1
                    i += 2
                elif sql[i] == "*" and i + 1 < n and sql[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            if depth != 0:
                raise ValueError("unterminated block comment")
            out.append(" ")
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
            continue
        if ch in ("e", "E") and i + 1 < n and sql[i + 1] == "'" and (
            i == 0 or not (sql[i - 1].isalnum() or sql[i - 1] in ("_", "$"))
        ):
            start = i
            j = i + 2
            closed = False
            while j < n:
                if sql[j] == "\\":
                    if j + 1 >= n:
                        raise ValueError("unterminated escape string")
                    j += 2
                elif sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                    else:
                        j += 1
                        closed = True
                        break
                else:
                    j += 1
            if not closed:
                raise ValueError("unterminated escape string")
            out.append(sql[start:j])
            i = j
            continue
        if ch == "'":
            start = i
            j = i + 1
            closed = False
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                    else:
                        j += 1
                        closed = True
                        break
                else:
                    j += 1
            if not closed:
                raise ValueError("unterminated string literal")
            out.append(sql[start:j])
            i = j
            continue
        if ch == '"':
            start = i
            j = i + 1
            closed = False
            while j < n:
                if sql[j] == '"':
                    if j + 1 < n and sql[j + 1] == '"':
                        j += 2
                    else:
                        j += 1
                        closed = True
                        break
                else:
                    j += 1
            if not closed:
                raise ValueError("unterminated quoted identifier")
            out.append(sql[start:j])
            i = j
            continue
        if ch == "$":
            m = DOLLAR_TAG_RX.match(sql, i)
            if m:
                tag = m.group(0)
                end = sql.find(tag, m.end())
                if end == -1:
                    raise ValueError(f"unterminated dollar-quoted block ({tag})")
                out.append(sql[i:end + len(tag)])
                i = end + len(tag)
                continue
        out.append(ch)
        i += 1
    return "".join(out)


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


def _collect_scanned_units(sql, depth=0):
    """Return list of (ddl_text, code_text) for top-level SQL and all nested DO/AS bodies."""
    if depth > MAX_BODY_DEPTH:
        return [], "excessive nested SQL body depth"
    ddl_text, code_text, bodies, err = _scan_sql(sql)
    if err is not None:
        return [], err
    units = [(ddl_text, code_text)]
    for body in bodies:
        sub_units, sub_err = _collect_scanned_units(body, depth + 1)
        if sub_err is not None:
            return [], sub_err
        units.extend(sub_units)
    return units, None


def lint_sql(sql, engine="supabase", filename="", require_rollback=False, existing_paths=None):
    units, scan_err = _collect_scanned_units(sql)
    errors = []
    warnings = []
    if scan_err is not None:
        errors.append({
            "code": "unterminated_sql_token",
            "file": filename,
            "message": f"{UNTERMINATED_SQL_MSG} ({scan_err})",
        })
        return {
            "file": filename,
            "engine": engine,
            "classification": "destructive",
            "ok": False,
            "errors": errors,
            "warnings": warnings,
        }

    created_tables = set()
    rls_tables = set()
    for ddl_text, _ in units:
        created_tables.update(m.group(1).lower() for m in CREATE_TABLE_RX.finditer(ddl_text))
        rls_tables.update(m.group(1).lower() for m in ENABLE_RLS_RX.finditer(ddl_text))

    for ddl_text, code_text in units:
        for stmt in split_statements(code_text):
            for code, rx, msg in DESTRUCTIVE_PATTERNS:
                if rx.search(stmt):
                    errors.append({"code": code, "file": filename, "message": msg})
            if _has_dynamic_execute(stmt):
                errors.append({"code": "dynamic_execute", "file": filename, "message": DYNAMIC_EXECUTE_MSG})
        if engine == "supabase":
            for stmt in split_statements(ddl_text):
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

    destructive_codes = {p[0] for p in DESTRUCTIVE_PATTERNS} | {"dynamic_execute", "unterminated_sql_token"}
    classification = "destructive" if any(e["code"] in destructive_codes for e in errors) else "additive"
    return {
        "file": filename,
        "engine": engine,
        "classification": classification,
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Static SQL migration safety, Postgres lock, and RLS linter")
    parser.add_argument("--engine", choices=("supabase", "d1"), required=True)
    parser.add_argument("--require-rollback", action="store_true")
    parser.add_argument("--strict-locks", action="store_true", help="Fail on Postgres lock warnings too")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("files", nargs="*")
    args = parser.parse_args(argv)

    results = []
    failed = False
    for raw in args.files:
        path = Path(raw)
        if not path.is_file():
            continue
        res = lint_sql(path.read_text(encoding="utf-8", errors="replace"),
                       engine=args.engine, filename=str(path), require_rollback=args.require_rollback)
        if not res["ok"] or (args.strict_locks and res["warnings"]):
            failed = True
        results.append(res)

    if args.as_json:
        print(json.dumps({"ok": not failed, "results": results}, indent=2))
    else:
        for res in results:
            for e in res["errors"]:
                print(f"::error file={e['file']}::[{e['code']}] {e['message']}")
            for w in res["warnings"]:
                level = "error" if args.strict_locks else "warning"
                print(f"::{level} file={w['file']}::[{w['code']}] {w['message']}")
        if not failed:
            print(f"sql_migration_lint ({args.engine}): {len(results)} file(s) passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
