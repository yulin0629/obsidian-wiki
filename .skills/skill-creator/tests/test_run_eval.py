"""Regression tests use a local fake CLI; no model calls are made."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.run_eval import run_eval, run_single_query

FAKE = """#!/usr/bin/env python3
import json, os, pathlib, sys, time
mode = os.environ['EVAL_TEST_MODE']
if mode == 'timeout':
    time.sleep(10)
if mode == 'exit_error':
    sys.exit(7)
if mode == 'empty':
    sys.exit(0)
if mode == 'malformed':
    print('not a result')
    sys.exit(0)
if mode.startswith('error_after_'):
    if mode == 'error_after_assistant':
        print(json.dumps({'type':'assistant','message':{'content':[
            {'type':'tool_use','name':'Bash','input':{'command':'true'}}]}}))
    else:
        name = 'Read' if mode == 'error_after_read' else 'Bash'
        print(json.dumps({'type':'stream_event','event':{'type':'content_block_start',
            'content_block':{'type':'tool_use','name':name}}}))
        print(json.dumps({'type':'stream_event','event':{'type':'content_block_stop'}}))
    mode = 'error_result'
if mode.startswith('trigger'):
    name = next(pathlib.Path('.claude/commands').glob('*.md')).stem
    print(json.dumps({'type':'assistant','message':{'content':[
        {'type':'tool_use','name':'Skill','input':{'skill':name}}
    ]}}))
    if mode == 'trigger_truncated':
        sys.exit(0)
    if mode == 'trigger_error':
        mode = 'error_result'
else:
    print(json.dumps({'type':'stream_event','event':{'type':'message_stop'}}))
print(json.dumps({'type':'result','subtype': 'error_during_execution' if mode == 'error_result' else 'success',
    'is_error': mode == 'error_result'}), end='')
if mode == 'trigger_exit_error':
    sys.exit(7)
"""

class TriggerEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        bindir = self.root / 'bin'
        bindir.mkdir()
        cli = bindir / 'claude'
        cli.write_text(FAKE)
        cli.chmod(0o755)
        env = patch.dict(os.environ, {'PATH': str(bindir) + os.pathsep + os.environ['PATH']})
        env.start()
        self.addCleanup(env.stop)

    def query(self, mode):
        with patch.dict(os.environ, {'EVAL_TEST_MODE': mode}):
            return run_single_query('test query', 'example', 'description', 0.2, str(self.root))

    def test_successful_negative_without_final_newline(self):
        self.assertFalse(self.query('success'))

    def test_successful_trigger(self):
        self.assertTrue(self.query('trigger'))

    def test_failures_are_not_negative_results_and_clean_up(self):
        for mode in ['error_result', 'exit_error', 'empty', 'malformed', 'timeout',
                     'error_after_assistant', 'error_after_read', 'error_after_other_tool',
                     'trigger_error', 'trigger_truncated', 'trigger_exit_error']:
            with self.subTest(mode=mode):
                with self.assertRaises((RuntimeError, TimeoutError)):
                    self.query(mode)
                self.assertEqual(list((self.root / '.claude/commands').glob('*.md')), [])

    def test_failed_backend_cannot_pass_negative_case(self):
        with patch.dict(os.environ, {'EVAL_TEST_MODE': 'exit_error'}):
            with self.assertRaisesRegex(RuntimeError, 'no scores'):
                run_eval([{'query':'negative','should_trigger':False}], 'example', 'desc',
                         1, 1, self.root, runs_per_query=1)

    def test_successful_negative_still_passes(self):
        with patch.dict(os.environ, {'EVAL_TEST_MODE': 'success'}):
            result = run_eval([{'query':'negative','should_trigger':False}], 'example', 'desc',
                              1, 1, self.root, runs_per_query=1)
        self.assertEqual(result['summary'], {'total':1, 'passed':1, 'failed':0})

if __name__ == '__main__':
    unittest.main()
