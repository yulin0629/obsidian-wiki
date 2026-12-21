"""Regression tests use a local fake CLI; no model calls are made."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.run_eval import run_eval, run_single_query
from scripts.trial_plan import register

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
paths = list(pathlib.Path('.claude/skills').glob('*/SKILL.md')) or list(pathlib.Path('.claude/commands').glob('*.md'))
path, = paths
name = path.parent.name if path.name == 'SKILL.md' else path.stem
if mode != 'no_init':
    print(json.dumps(dict(type='system',subtype='init',skills=[] if mode=='missing' else [name])))
if mode.startswith('trigger'):
    if mode == 'trigger_isolated':
        assert name == 'example' and path.name == 'SKILL.md'
        assert sys.argv[sys.argv.index('--setting-sources')+1] == 'project'
        assert '--strict-mcp-config' in sys.argv and '--no-session-persistence' in sys.argv
        assert not pathlib.Path('sentinel').exists()
    wrong = mode == 'trigger_other'
    read = mode in ('trigger_read','trigger_other','trigger_read_denied','trigger_empty','trigger_no_file')
    target = pathlib.Path('/elsewhere') / path.name if wrong else path.absolute()
    denied = mode in ('trigger_denied','trigger_read_denied','trigger_retry','trigger_no_file','trigger_broken')
    tool = 'Read' if read else 'Skill'
    args = {'file_path':str(target)} if read else {'skill':name}
    print(json.dumps({'type':'assistant','message':{'content':[
        {'type':'tool_use','id':'id1','name':tool,'input':args}
    ]}}))
    if mode != 'trigger_unresolved':
        text = 'denied' if denied else 'Launching skill: '+name
        if mode == 'trigger_no_file': text = 'File does not exist'
        if mode == 'trigger_broken': text = 'Unknown skill: example'
        if read and not denied: text = '' if mode=='trigger_empty' else path.read_text()
        print(json.dumps({'type':'user','message':{'content':[
            {'type':'tool_result','tool_use_id':'bad' if mode=='trigger_mismatch' else 'id1',
             'content':text,'is_error':denied}]}}))
    if mode == 'trigger_retry':
        print(json.dumps({'type':'assistant','message':{'content':[
            {'type':'tool_use','id':'id2','name':'Skill','input':args}]}}))
        print(json.dumps({'type':'user','message':{'content':[
            {'type':'tool_result','tool_use_id':'id2','content':'Launching skill: '+name}]}}))
    if mode in ('trigger','trigger_isolated','trigger_retry','trigger_mismatch','trigger_wrong_denial'):
        print(json.dumps({'type':'user','message':{'content':[{'type':'text','text':path.read_text()}]}}))
    if mode == 'trigger_truncated':
        sys.exit(0)
    if mode == 'trigger_error':
        mode = 'error_result'
else:
    print(json.dumps({'type':'stream_event','event':{'type':'message_stop'}}))
if mode != 'empty_success':
    print(json.dumps({'type':'assistant','message':{'content':[{'type':'text','text':'done'}]}}))
denials = []
if mode in ('trigger_denied','trigger_read_denied','trigger_retry','trigger_wrong_denial'):
    denials.append({'tool_name':tool,'tool_use_id':'id1','tool_input':args})
print(json.dumps({'type':'result','permission_denials':denials,'subtype': 'error_during_execution' if mode == 'error_result' else 'success',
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
        env = patch.dict(os.environ, {'PATH': str(bindir) + os.pathsep + os.environ['PATH'],
                                      'XDG_STATE_HOME': str(self.root / 'state')})
        env.start()
        self.addCleanup(env.stop)

    def query(self, mode):
        with patch.dict(os.environ, {'EVAL_TEST_MODE': mode}):
            timeout = .2 if mode == "timeout" else 4
            return run_single_query('test query', 'example', 'description', timeout, str(self.root))

    def test_python_entry_points_record_actual_queries(self):
        with patch.dict(os.environ, {'EVAL_TEST_MODE': 'success'}):
            run_eval([{'query':'batch example','should_trigger':False}], 'example', 'desc', 1, 4, self.root)
            self.query('success')
            for query in ('test query', 'batch example'):
                with self.subTest(query=query), self.assertRaisesRegex(ValueError, 'reused'):
                    register([{'prompt':query}], 'holdout', 'example')
            with self.assertRaises(ValueError):
                run_eval([{'query':'real question','prompt':'different','should_trigger':True}],
                         'example', 'desc', 1, 4, self.root)

    def test_successful_negative_without_final_newline(self):
        self.assertFalse(self.query('success'))

    def test_successful_trigger(self):
        self.assertTrue(self.query('trigger'))

    def test_success_needs_matching_result_and_actual_body(self):
        (self.root / 'sentinel').touch()
        for mode in ['trigger_isolated', 'trigger_read', 'trigger_retry']:
            with self.subTest(mode=mode):
                self.assertTrue(self.query(mode))
        for mode in ['trigger_other', 'trigger_denied', 'trigger_read_denied']:
            with self.subTest(mode=mode):
                self.assertFalse(self.query(mode))
        for mode in ['empty_success', 'missing', 'no_init', 'trigger_mismatch', 'trigger_unresolved', 'trigger_empty', 'trigger_shadow']:
            with self.subTest(mode=mode), self.assertRaises(RuntimeError):
                self.query(mode)
        self.assertFalse((self.root / '.claude').exists())

    def test_tool_failures_are_not_permission_decisions(self):
        for mode in ('trigger_broken', 'trigger_no_file', 'trigger_wrong_denial'):
            with self.subTest(mode=mode), self.assertRaisesRegex(RuntimeError, 'permission'):
                self.query(mode)

    def test_denied_is_reported_separately(self):
        with patch.dict(os.environ, {'EVAL_TEST_MODE': 'trigger_denied'}):
            result = run_eval([{'query':'positive','should_trigger':True}], 'example', 'desc', 1, 2, self.root)
        row, = result['results']
        self.assertFalse(row['pass'])
        self.assertEqual((row['attempts'], row['denied'], row['triggers']), (1, 1, 0))

    def test_failures_are_not_negative_results_and_clean_up(self):
        for mode in ['error_result', 'exit_error', 'empty', 'malformed', 'timeout',
                     'error_after_assistant', 'error_after_read', 'error_after_other_tool',
                     'trigger_error', 'trigger_truncated', 'trigger_exit_error']:
            with self.subTest(mode=mode):
                with self.assertRaises((RuntimeError, TimeoutError)):
                    self.query(mode)
                self.assertEqual(list((self.root / '.claude/commands').glob('*.md')), [])

    def test_rejected_negative_is_an_attempt_not_a_successful_load(self):
        with patch.dict(os.environ, {'EVAL_TEST_MODE': 'trigger_read_denied'}):
            result = run_eval([{'query':'negative','should_trigger':False}], 'example', 'desc', 1, 3, self.root)
        row, = result['results']
        self.assertFalse(row['pass'])
        self.assertEqual((row['attempts'], row['denied'], row['triggers']), (1, 1, 0))

    def test_failed_backend_cannot_pass_negative_case(self):
        with patch.dict(os.environ, {'EVAL_TEST_MODE': 'exit_error'}), self.assertRaisesRegex(RuntimeError, 'no scores'):
            run_eval([{'query':'negative','should_trigger':False}], 'example', 'desc',
                     1, 2, self.root, runs_per_query=1)

    def test_successful_negative_still_passes(self):
        with patch.dict(os.environ, {'EVAL_TEST_MODE': 'success'}):
            result = run_eval([{'query':'negative','should_trigger':False}], 'example', 'desc',
                              1, 4, self.root, runs_per_query=1)
        self.assertEqual(result['summary'], {'total':1, 'passed':1, 'failed':0})

if __name__ == '__main__':
    unittest.main()
