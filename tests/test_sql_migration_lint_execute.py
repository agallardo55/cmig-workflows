"""Regression tests for dynamic_execute detection in scripts/sql_migration_lint.py."""
from __future__ import annotations

import json
import sys
import unittest

from test_contracts import ROOT, load

sys.path.insert(0, str(ROOT / 'scripts'))
import sql_migration_lint as sml  # noqa: E402


class SqlMigrationLintExecuteTests(unittest.TestCase):
    def _dynamic_errors(self, sql: str, engine: str = 'supabase') -> tuple[dict, list[dict]]:
        res = sml.lint_sql(sql, engine=engine, filename='test.sql')
        dyn = [e for e in res['errors'] if e['code'] == 'dynamic_execute']
        return res, dyn

    def test_allows_privilege_and_trigger_execute_statements(self):
        cases = [
            ('grant execute on function', 'GRANT EXECUTE ON FUNCTION public.save_deal(uuid) TO authenticated;'),
            ('grant execute on all functions in schema', 'grant execute on all functions in schema private to authenticated;'),
            ('grant execute on procedure', 'GRANT EXECUTE ON PROCEDURE public.do_work() TO service_role;'),
            ('grant execute on routine', 'GRANT EXECUTE ON ROUTINE public.fn(int) TO authenticated;'),
            ('revoke execute on function', 'REVOKE EXECUTE ON FUNCTION public.secret_fn() FROM public, anon;'),
            ('revoke grant option for execute on function', 'REVOKE GRANT OPTION FOR EXECUTE ON FUNCTION public.fn() FROM anon;'),
            ('alter default privileges global revoke', 'alter default privileges revoke execute on functions from public;'),
            ('alter default privileges schema revoke', 'alter default privileges in schema public revoke execute on functions from anon;'),
            ('alter default privileges for role grant', 'ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT EXECUTE ON FUNCTIONS TO service_role;'),
            ('privilege split lines mixed case comments', 'GrAnT /* c */ ExEcUtE -- c\n  On /* c */ FuNcTiOn public.f() TO authenticated;'),
            ('trigger execute function', 'CREATE TRIGGER trg BEFORE UPDATE ON public.users FOR EACH ROW EXECUTE FUNCTION private.block_self_email_change();'),
            ('trigger execute procedure', 'CREATE CONSTRAINT TRIGGER trg AFTER INSERT ON public.t FOR EACH ROW EXECUTE PROCEDURE public.fn();'),
            ('trigger split lines mixed case comments', 'Create Or Replace Trigger trg\n  After Update On public.t\n  For Each Row\n  /* c */ Execute /* c */ Function public.fn();'),
        ]
        for label, sql in cases:
            with self.subTest(case=label):
                res, dyn = self._dynamic_errors(sql)
                self.assertEqual(dyn, [], f'unexpected dynamic_execute on allowed case {label!r}: {res}')
                self.assertTrue(res['ok'], f'expected ok=True on {label!r}: {res}')

    def test_catches_every_real_dynamic_execute_form(self):
        cases = [
            ('execute text literal', "EXECUTE 'SELECT 1';"),
            ('execute text no whitespace', "EXECUTE'SELECT 1';"),
            ('execute dollar quoted', 'EXECUTE $$SELECT 1$$;'),
            ('execute format', "EXECUTE format('SELECT * FROM %I', tbl);"),
            ('execute variable', 'EXECUTE v_sql;'),
            ('execute variable using', 'EXECUTE v_stmt USING id_val;'),
            ('execute parenthesized variable', 'EXECUTE(v_sql);'),
            ('execute split over lines', "EXECUTE\n  'SELECT 1';"),
            ('execute mixed case', "ExEcUtE Format('SELECT %s', x);"),
            ('execute block comment between', "EXECUTE /* safe */ 'SELECT 1';"),
            ('execute line comment between', "EXECUTE -- comment\n  v_sql;"),
            ('execute inside DO block', "DO $$ BEGIN EXECUTE 'SELECT 1'; END $$;"),
            ('execute inside function', 'CREATE FUNCTION f() RETURNS void LANGUAGE plpgsql AS $$ BEGIN EXECUTE v_sql; END; $$;'),
            ('real execute same line after grant with semicolon', "GRANT EXECUTE ON FUNCTION public.f() TO authenticated; EXECUTE 'SELECT 1';"),
            ('real execute same line after grant without semicolon', "GRANT EXECUTE ON FUNCTION public.f() TO authenticated EXECUTE 'SELECT 1';"),
            ('execute wrapping grant string', "EXECUTE 'GRANT EXECUTE ON FUNCTION public.f() TO anon';"),
            ('execute variable starting with on_', 'EXECUTE on_sql;'),
            ('execute variable starting with function_', 'EXECUTE function_sql;'),
            ('trigger and real execute on same line', 'CREATE TRIGGER t AFTER INSERT ON x FOR EACH ROW EXECUTE FUNCTION f(); EXECUTE v_sql;'),
            ('execute function outside trigger in DO block', 'DO $$ BEGIN EXECUTE FUNCTION public.f(); END $$;'),
        ]
        for label, sql in cases:
            with self.subTest(case=label):
                res, dyn = self._dynamic_errors(sql)
                self.assertTrue(dyn, f'missed dynamic_execute on {label!r}: {res}')
                self.assertFalse(res['ok'], f'expected ok=False on {label!r}')
                self.assertEqual(res['classification'], 'destructive', f'expected destructive classification on {label!r}')

    def test_db_migration_workflows_pin_shared_policy_commit(self):
        manifest = json.loads((ROOT / 'policy-source.json').read_text(encoding='utf-8'))
        for name in ('db-migrations-supabase', 'db-migrations-d1'):
            with self.subTest(workflow=name):
                data = load(ROOT / f'.github/workflows/{name}.yml')
                policies = [
                    s for j in data['jobs'].values() for s in j.get('steps', [])
                    if s.get('with', {}).get('repository') == 'agallardo55/cmig-workflows'
                ]
                self.assertEqual(len(policies), 1)
                self.assertEqual(policies[0]['with']['ref'], manifest['commit'])


if __name__ == '__main__':
    unittest.main()
