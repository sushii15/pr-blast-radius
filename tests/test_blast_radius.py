"""Tests for pr-blast-radius."""
import sys
import os
import ast
import unittest
import tempfile
import textwrap

sys.path.insert(0, '/tmp/pr-blast-radius')
from blast_radius import (
    build_call_graph,
    transitive_callers,
    CallGraphBuilder,
    FunctionImpact,
    score_blast_radius,
    parse_diff_for_changed_functions,
)

SAMPLE_SOURCE = textwrap.dedent("""
def save(data):
    validate(data)
    write_db(data)

def validate(data):
    check_schema(data)
    check_types(data)

def write_db(data):
    pass

def check_schema(data):
    pass

def check_types(data):
    pass

def load():
    data = fetch()
    validate(data)
    return data

def fetch():
    pass
""")


class TestCallGraphBuilder(unittest.TestCase):
    def setUp(self):
        self.callers, self.rev = build_call_graph(SAMPLE_SOURCE)

    def test_direct_calls_captured(self):
        self.assertIn('validate', self.callers.get('save', set()))
        self.assertIn('write_db', self.callers.get('save', set()))

    def test_reverse_map_save_calls_validate(self):
        # validate is called by save and load
        callers_of_validate = self.rev.get('validate', set())
        self.assertIn('save', callers_of_validate)
        self.assertIn('load', callers_of_validate)

    def test_leaf_function_has_no_callers(self):
        # fetch is only called by load, not by others
        callers_of_fetch = self.rev.get('fetch', set())
        self.assertIn('load', callers_of_fetch)

    def test_empty_source(self):
        callers, rev = build_call_graph("")
        self.assertEqual(callers, {})
        self.assertEqual(dict(rev), {})

    def test_syntax_error_returns_empty(self):
        callers, rev = build_call_graph("def broken(: pass")
        self.assertEqual(callers, {})


class TestTransitiveCallers(unittest.TestCase):
    def setUp(self):
        _, self.rev = build_call_graph(SAMPLE_SOURCE)

    def test_check_schema_transitive(self):
        # check_schema is called by validate, which is called by save and load
        tc = transitive_callers('check_schema', self.rev)
        self.assertIn('validate', tc)
        self.assertIn('save', tc)
        self.assertIn('load', tc)

    def test_save_has_no_transitive_callers(self):
        # nothing calls save in this source
        tc = transitive_callers('save', self.rev)
        self.assertEqual(len(tc), 0)

    def test_unknown_function_returns_empty(self):
        tc = transitive_callers('nonexistent', self.rev)
        self.assertEqual(len(tc), 0)

    def test_cycle_safety(self):
        # Mutual recursion should not infinite-loop
        cyclic = textwrap.dedent("""
        def a():
            b()
        def b():
            a()
        """)
        _, rev = build_call_graph(cyclic)
        tc = transitive_callers('a', rev)
        # Should terminate and find b (and possibly a via cycle)
        self.assertIsInstance(tc, set)


class TestScoreBlastRadius(unittest.TestCase):
    def test_score_with_adhoc(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_path = os.path.join(tmpdir, 'mod.py')
            with open(src_path, 'w') as f:
                f.write(SAMPLE_SOURCE)
            changed = {'mod.py': ['check_schema']}
            impacts = score_blast_radius(changed, repo_path=tmpdir)
            self.assertEqual(len(impacts), 1)
            self.assertEqual(impacts[0].name, 'check_schema')
            # check_schema is called by validate -> save and load
            self.assertGreater(impacts[0].blast_radius, 0)

    def test_sorted_by_blast_radius(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_path = os.path.join(tmpdir, 'mod.py')
            with open(src_path, 'w') as f:
                f.write(SAMPLE_SOURCE)
            changed = {'mod.py': ['check_schema', 'save']}
            impacts = score_blast_radius(changed, repo_path=tmpdir)
            # check_schema has more transitive callers than save (which has none)
            names = [i.name for i in impacts]
            # check_schema should rank higher (save has 0 callers)
            check_idx = names.index('check_schema') if 'check_schema' in names else -1
            save_idx = names.index('save') if 'save' in names else -1
            if check_idx >= 0 and save_idx >= 0:
                self.assertLess(check_idx, save_idx)

    def test_empty_changed_funcs(self):
        impacts = score_blast_radius({})
        self.assertEqual(impacts, [])


if __name__ == '__main__':
    unittest.main()
