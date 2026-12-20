#!/usr/bin/env python3
"""Headless `--go GOAL --headless` journeys without a TTY (stdlib only; run after cargo build).

stdin is /dev/null and stdout/stderr are pipes, so nothing here has a terminal. The
fake Ollama of the autopilot journey plans two tasks; task 1 fails its first check
and is repaired. Asserts the one-line JSON result on stdout, stderr progress lines
and the exit codes (0 all accepted, 1 partial/failed/interrupted, 2 setup/usage).
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
import time
import unittest

from autopilot_terminal_smoke import AutopilotServer

GOAL = 'Make answer return 42 and add app'


class HeadlessSmoke(unittest.TestCase):
    def setUp(self):
        fallback = Path(__file__).resolve().parents[1] / 'target/debug/alfredo-tui'
        self.binary = Path(os.environ.get('ALFREDO_TUI_BINARY', str(fallback))).resolve()
        self.assertTrue(self.binary.is_file(), f'Build or set ALFREDO_TUI_BINARY: {self.binary}')
        temporary = tempfile.TemporaryDirectory(prefix='alfredo headless journey ')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.workspace, self.state = root / 'workspace', root / 'state'
        self.workspace.mkdir()
        (self.workspace / '.gitattributes').write_text('* text eol=lf\n')
        (self.workspace / 'calc.py').write_text('def answer():\n    return 0\n')
        self.git_env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null')
        for args in [
            ['init', '-q', '--template=', '--initial-branch=main'],
            ['config', 'user.name', 'Fixture'],
            ['config', 'user.email', 'fixture@example.invalid'],
            ['add', '.'],
            ['-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgSign=false', 'commit', '-qm', 'fixture'],
        ]:
            self.git(*args)
        self.fixture = AutopilotServer()
        self.fixture.release_app.set()
        self.addCleanup(self.fixture.close)

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.workspace), *args], env=self.git_env, check=True,
                              timeout=10, capture_output=True, text=True).stdout.strip()

    def start(self, *extra, goal=GOAL):
        # --resume rejects an explicit --model, so resume runs get the model from the environment.
        model = [] if '--resume' in extra else ['--model', 'fixture']
        args = [str(self.binary), *model, '--endpoint', self.fixture.endpoint,
                '--workspace', str(self.workspace), '--state-dir', str(self.state)]
        if goal is not None:
            args += ['--go', goal]
        return subprocess.Popen([*args, *extra], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, cwd=self.workspace,
                                env=dict(os.environ, ALFREDO_STATE_DIR=str(self.state), ALFREDO_MODEL='fixture'))

    def run_headless(self, *extra, goal=GOAL, timeout=90):
        process = self.start(*extra, goal=goal)
        try:
            out, err = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            out, err = process.communicate()
            self.fail(f'Timed out\nstdout: {out}\nstderr: {err}\nRequests: {self.fixture.markers()}')
        self.assertFalse(self.fixture.errors, self.fixture.errors)
        return process.returncode, out, err

    def result(self, out):
        self.assertEqual(len(out.strip().splitlines()), 1, f'exactly one JSON line expected: {out!r}')
        return json.loads(out)

    def test_goal_completes_with_progress_lines_one_json_object_and_exit_0(self):
        head = self.git('rev-parse', 'HEAD')
        code, out, err = self.run_headless('--headless')
        self.assertEqual(code, 0, err)
        result = self.result(out)
        self.assertEqual(set(result), {'model', 'state', 'goal', 'branch', 'accepted', 'total', 'repairs', 'failed', 'usage', 'changes'})
        self.assertEqual((result['state'], result['goal'], result['accepted'], result['total'],
                          result['repairs'], result['failed']), ('done', GOAL, 2, 2, 1, []))
        self.assertRegex(result['branch'], r'^alfredo/go-')
        # Issue #708: calc.py changes one line and app.py is new (five lines).
        self.assertEqual(result['changes'], {'files': 2, 'added': 6, 'deleted': 1})
        # The fake server reports no counts: every field is null, the object stays.
        self.assertEqual(result['usage'], {'prompt_tokens': None, 'completion_tokens': None, 'model_seconds': None})
        lines = err.splitlines()
        for expected in ['plan drafted', '#1 approved', '#1 check failed → repair #3', '#2 approved',
                         f"done 2/2 {result['branch']}"]:
            self.assertIn(expected, lines, err)
        self.assertEqual(self.fixture.markers(), ['PLAN', 'CALC', 'REPAIR', 'APP'])
        self.assertEqual(self.git('show', f"{result['branch']}:calc.py"), 'def answer():\n    return 42')
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_a_multi_line_goal_runs_as_one_line_and_is_reported_as_one_line(self):
        code, out, err = self.run_headless('--headless', goal='Make answer return 42\r\n\nand add app\n')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.result(out)['goal'], GOAL)
        self.assertEqual(len(self.fixture.plan_prompts), 1)
        self.assertIn(GOAL, self.fixture.plan_prompts[0])
        self.assertNotIn('--go refused', err)

    def test_a_goal_with_tabs_runs_as_one_line(self):
        # Issue #751: a goal from a real file has tab-indented list items; tabs join like line breaks.
        code, out, err = self.run_headless('--headless', goal='Make answer return 42:\n\t- and add app')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.result(out)['goal'], 'Make answer return 42: - and add app')
        self.assertEqual(len(self.fixture.plan_prompts), 1)
        self.assertIn('Make answer return 42: - and add app', self.fixture.plan_prompts[0])
        self.assertNotIn('--go refused', err)

    def test_a_goal_with_an_escape_character_is_still_refused(self):
        code, out, err = self.run_headless('--headless', goal='Make answer\x1breturn 42')
        self.assertEqual(code, 2, err)
        self.assertIn('--go refused: Goal has a control character', err)
        self.assertEqual(self.fixture.plan_prompts, [])

    def test_stream_json_prints_one_event_per_line_ending_with_the_result_object(self):
        code, out, err = self.run_headless('--headless', '--output-format', 'stream-json')
        self.assertEqual(code, 0, err)
        events = [json.loads(line) for line in out.splitlines()]
        self.assertGreater(len(events), 2, out)
        for event in events:
            self.assertEqual(event['v'], 1, event)
            self.assertIsInstance(event['type'], str, event)
        last = events[-1]
        self.assertEqual(last['type'], 'result')
        self.assertEqual([e['type'] for e in events].count('result'), 1)
        content = {k: v for k, v in last.items() if k not in ('v', 'type')}
        self.assertEqual(set(content), {'model', 'state', 'goal', 'branch', 'accepted', 'total', 'repairs', 'failed', 'usage', 'changes'})
        self.assertEqual((content['state'], content['goal'], content['accepted'], content['total'],
                          content['repairs'], content['failed']), ('done', GOAL, 2, 2, 1, []))
        # Issue #762: --go streams no text events.
        self.assertNotIn('text', [e['type'] for e in events])
        started = [e['id'] for e in events if e['type'] == 'task_started']
        self.assertEqual(started, [1, 2], events)
        repairs = [e for e in events if e['type'] == 'repair']
        self.assertEqual([(e['id'], e['cause']) for e in repairs], [(1, 'check failed')], events)
        checks = [(e['id'], e['passed']) for e in events if e['type'] == 'check']
        self.assertEqual(checks, [(1, True), (2, True)], events)
        # Progress text stays on stderr exactly as without the flag.
        self.assertIn('#1 check failed → repair #3', err.splitlines())

    def test_text_output_format_is_the_default_one_json_object(self):
        code, out, err = self.run_headless('--headless', '--output-format', 'text')
        self.assertEqual(code, 0, err)
        self.assertNotIn('type', self.result(out))

    def test_unknown_output_format_is_a_usage_error_with_nothing_on_stdout(self):
        for extra in (['--headless', '--output-format', 'xml'], ['--headless', '--output-format']):
            code, out, err = self.run_headless(*extra)
            self.assertEqual((code, out), (2, ''), err)
            self.assertIn('--output-format needs text or stream-json', err)
        code, out, err = self.run_headless('--output-format', 'stream-json')
        self.assertEqual((code, out), (2, ''), err)
        self.assertIn('--output-format applies only with --headless', err)

    def goal_with_state_spelling(self, state, cwd):
        # A state directory spelled with `.`, `..` or `//` names the same directory as its clean form.
        self.fixture.single_task = True
        args = [str(self.binary), '--model', 'fixture', '--endpoint', self.fixture.endpoint,
                '--workspace', str(self.workspace), '--state-dir', state, '--go', 'Make answer return 42', '--headless']
        process = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90,
                                 cwd=cwd, env=dict(os.environ, ALFREDO_MODEL='fixture'))
        self.assertEqual(process.returncode, 0, process.stderr)
        result = self.result(process.stdout)
        self.assertEqual((result['state'], result['accepted'], result['total'], result['failed']), ('done', 1, 1, []))
        self.assertNotIn('canonical managed run', process.stderr)
        self.assertEqual(self.git('show', f"{result['branch']}:calc.py"), 'def answer():\n    return 42')
        self.assertEqual(result['changes'], {'files': 1, 'added': 1, 'deleted': 1})

    def outside_cwd(self):
        cwd = self.workspace.parent / 'elsewhere'
        cwd.mkdir()
        return cwd

    def test_state_dir_spelled_with_parent_component_from_outside_the_repo_completes(self):
        self.goal_with_state_spelling('../state-parent', self.outside_cwd())

    def test_state_dir_spelled_with_current_dir_component_from_outside_the_repo_completes(self):
        self.goal_with_state_spelling('./state-current', self.outside_cwd())

    def test_state_dir_spelled_absolute_with_parent_component_completes(self):
        (self.workspace.parent / 'x').mkdir()
        self.goal_with_state_spelling(f'{self.workspace.parent}/x/../state-abs-parent', self.outside_cwd())

    def test_state_dir_spelled_absolute_with_current_dir_component_completes(self):
        self.goal_with_state_spelling(f'{self.workspace.parent}/./state-abs-current', self.outside_cwd())

    def test_state_dir_spelled_absolute_with_double_separator_completes(self):
        self.goal_with_state_spelling(f'{self.workspace.parent}//state-abs-double', self.outside_cwd())

    def test_usage_sums_planner_worker_and_repair_counts_from_the_server(self):
        self.fixture.usage = {'prompt_eval_count': 50, 'eval_count': 3, 'total_duration': 2_000_000_000}
        code, out, err = self.run_headless('--headless')
        self.assertEqual(code, 0, err)
        # Four model calls (plan, calc, repair, app) of 50 in / 3 out / 2 s each.
        self.assertEqual(self.result(out)['usage'], {'prompt_tokens': 200, 'completion_tokens': 12, 'model_seconds': 8.0})

    def test_goal_completes_on_a_repository_whose_tree_listing_exceeds_the_git_output_bound(self):
        # 4000 tracked files make `git ls-tree -r -l -z` about 436 KB, past the 256 KiB bound.
        # Before the fix planning hung for the 30 s deadline three times (about 90 s) and failed.
        for index in range(4000):
            path = self.workspace / f'vendor/pkg{index % 200:03}/module_with_a_long_name_{index:05}.txt'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('x\n')
        self.git('add', '.')
        self.git('-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgSign=false', 'commit', '-qm', 'many files')
        started = time.monotonic()
        code, out, err = self.run_headless('--headless', timeout=60)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.result(out)['state'], 'done')
        self.assertLess(time.monotonic() - started, 30)

    def test_failed_tasks_exit_1_and_are_listed(self):
        self.fixture.prose_worker = True
        code, out, err = self.run_headless('--headless', '--max-repairs', '0')
        self.assertEqual(code, 1, err)
        result = self.result(out)
        self.assertEqual((result['state'], result['accepted'], result['total']), ('failed', 0, 2))
        self.assertEqual([item['id'] for item in result['failed']], [1, 2])
        for item in result['failed']:
            self.assertTrue(item['title'] and item['reason'])
        first, blocked = result['failed']
        self.assertEqual(set(first), {'id', 'title', 'reason', 'last_failure', 'check'})
        self.assertEqual(first['last_failure'], 'Model returned no FILE blocks')
        self.assertIn(first['last_failure'], first['reason'])
        self.assertEqual(set(blocked), {'id', 'title', 'reason'})
        self.assertIn('failed 0/2', err)

    def test_unreachable_model_mid_run_is_not_repaired_and_the_reason_is_on_stderr(self):
        self.fixture.drop_worker = True
        code, out, err = self.run_headless('--headless', '--max-repairs', '3')
        self.assertEqual(code, 1, err)
        result = self.result(out)
        self.assertEqual((result['state'], result['repairs']), ('failed', 0))
        reason = result['failed'][0]['reason']
        self.assertIn(f'Cannot reach Ollama at {self.fixture.endpoint}', reason)
        self.assertRegex(err, r'(?m)^failed 0/\d+: Cannot reach Ollama at ')
        self.assertNotIn('larger model', err)
        # Only the provider's own connect retries hit the server; no repair attempt ran.
        self.assertEqual(set(self.fixture.markers()), {'PLAN', 'DROP'})

    def unreachable_stop(self, *extra):
        """A headless run stopped by a model server that dropped the worker (issue #584)."""
        self.fixture.drop_worker = True
        code, out, err = self.run_headless('--headless', *extra)
        self.assertEqual(code, 1, err)
        return self.result(out), err

    def test_unreachable_stop_names_the_stopped_task_and_resume_headless_as_the_next_step(self):
        result, err = self.unreachable_stop('--max-repairs', '3')
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(result['failed'][0]['id'], 1)
        self.assertIn(f'Cannot reach Ollama at {self.fixture.endpoint}', result['failed'][0]['reason'])
        self.assertRegex(err, r'(?m)^next: .*--resume --headless')

    def test_resume_headless_retries_the_unreachable_stop_without_planning_again(self):
        self.unreachable_stop('--max-repairs', '3')
        self.fixture.drop_worker = False
        head = self.git('rev-parse', 'HEAD')
        code, out, err = self.run_headless('--resume', '--headless', goal=None)
        self.assertEqual(code, 0, err)
        result = self.result(out)
        self.assertEqual((result['state'], result['goal'], result['accepted'], result['total'], result['failed']),
                         ('done', GOAL, 2, 2, []))
        self.assertRegex(result['branch'], r'^alfredo/go-')
        self.assertEqual(self.fixture.markers().count('PLAN'), 1, self.fixture.markers())
        self.assertEqual(self.git('show', f"{result['branch']}:calc.py"), 'def answer():\n    return 42')
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(len(self.task_ids()), 3, 'task 1, task 2 and the one owner retry')

    def test_resume_headless_after_an_unreachable_stop_gives_the_family_one_more_than_max_repairs(self):
        self.unreachable_stop('--max-repairs', '1')
        # The server is back but its answers are unusable: the retry and one automatic
        # repair run (--max-repairs 1 + 1), then the family stops for its budget.
        self.fixture.drop_worker = False
        self.fixture.prose_worker = True
        started = time.monotonic()
        code, out, err = self.run_headless('--resume', '--headless', goal=None)
        self.assertLess(time.monotonic() - started, 30, 'a spent retry must not wait out its timeout')
        self.assertNotIn('did not restart', err + out)
        self.assertEqual(code, 1, err)
        result = self.result(out)
        self.assertEqual((result['state'], result['repairs']), ('failed', 2))
        self.assertIn('repair budget exhausted (2/2)', result['failed'][0]['reason'])
        self.assertEqual(len(self.task_ids()), 4, 'tasks 1 and 2, the owner retry and one automatic repair')
        self.assertEqual(self.fixture.markers().count('PLAN'), 1, self.fixture.markers())

    def test_resume_headless_that_meets_the_unreachable_model_again_stops_again_with_the_next_step(self):
        self.unreachable_stop('--max-repairs', '1')
        started = time.monotonic()
        code, out, err = self.run_headless('--resume', '--headless', goal=None)
        self.assertLess(time.monotonic() - started, 30, 'a spent retry must not wait out its timeout')
        self.assertNotIn('did not restart', err + out)
        self.assertEqual(code, 1, err)
        result = self.result(out)
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(result['failed'][0]['id'], 3, 'the retry task is the one that stopped')
        self.assertRegex(err, r'(?m)^next: .*--resume --headless')
        self.assertEqual(len(self.task_ids()), 3, 'no automatic repair after an unreachable stop')
        self.fixture.drop_worker = False
        code, out, err = self.run_headless('--resume', '--headless', goal=None)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.result(out)['state'], 'done')

    def test_worker_that_changes_nothing_is_not_accepted_even_when_the_check_passes_exit_1(self):
        self.fixture.echo_worker = True
        code, out, err = self.run_headless('--headless', '--max-repairs', '1')
        self.assertEqual(code, 1, err)
        result = self.result(out)
        self.assertEqual((result['state'], result['accepted'], result['total']), ('failed', 0, 1))
        self.assertEqual(result['repairs'], 1)
        self.assertEqual([item['id'] for item in result['failed']], [1])
        self.assertIn('repair budget exhausted', result['failed'][0]['reason'])
        self.assertIn('branch', result)
        self.assertIsNone(result['branch'], 'nothing was integrated')
        self.assertEqual(self.fixture.markers(), ['PLAN', 'ECHO', 'ECHO'])
        self.assertIn('failed 0/1', err)
        failure = result['failed'][0]['last_failure']
        self.assertTrue(failure.startswith('No files changed:'), failure)
        self.assertIn(failure, result['failed'][0]['reason'])
        self.assertIn('#1 no files changed \u2192 repair #', err)
        self.assertNotIn('check failed', err)
        self.assertRegex(err, r'(?m)^#1 failed: .*last failure: No files changed:')
        self.assertEqual(self.git('branch', '--list', 'alfredo/*'), '')

    def test_failing_check_repairs_say_check_failed_and_carry_the_check_tail(self):
        self.fixture.bad_repairs = True
        code, out, err = self.run_headless('--headless', '--max-repairs', '1')
        self.assertEqual(code, 1, err)
        first = self.result(out)['failed'][0]
        self.assertEqual(first['id'], 1)
        self.assertIn('Check failed (exit 1)', first['last_failure'])
        self.assertNotIn('No files changed', first['last_failure'])
        self.assertIn(first['last_failure'], first['reason'])
        self.assertIn('#1 check failed \u2192 repair #', err)
        self.assertNotIn('no files changed', err)
        self.assertRegex(err, r'(?m)^#1 failed: .*last failure: .*Check failed')

    def hook(self, body):
        path = self.workspace.parent / 'hook.sh'
        marker = self.workspace.parent / 'marker'
        path.write_text(f'#!/bin/sh\nmarker="{marker}"\n{body}\n')
        path.chmod(0o755)
        return path, marker

    def test_slow_hook_completes_before_exit_and_json_comes_first(self):
        hook, marker = self.hook('sleep 2; touch "$marker"')
        started = time.monotonic()
        code, out, err = self.run_headless('--headless', '--on-finish', str(hook))
        self.assertEqual(code, 0, err)
        self.assertTrue(marker.exists(), 'the hook finished before headless exited')
        self.assertGreaterEqual(time.monotonic() - started, 2)
        self.assertEqual(self.result(out)['state'], 'done')
        self.assertNotIn('--on-finish', err)

    def test_failing_hook_is_reported_and_exit_code_follows_the_run(self):
        hook, _ = self.hook('echo boom >&2; exit 7')
        code, out, err = self.run_headless('--headless', '--on-finish', str(hook))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.result(out)['state'], 'done')
        self.assertIn('--on-finish hook failed (exit status: 7)', err.splitlines())

    def test_hook_past_the_limit_is_killed_and_reported(self):
        hook, marker = self.hook('exec sleep 30')
        started = time.monotonic()
        code, out, err = self.run_headless('--headless', '--on-finish', str(hook))
        elapsed = time.monotonic() - started
        self.assertEqual(code, 0, err)
        self.assertIn('--on-finish hook killed after 10 s', err.splitlines())
        self.assertLess(elapsed, 25)
        self.assertEqual(subprocess.run(['pgrep', '-x', '-f', 'sleep 30'], capture_output=True).returncode, 1,
                         'the hook was reaped')

    def test_unreachable_endpoint_is_a_setup_error_exit_2(self):
        code, out, err = self.run_headless('--headless', '--endpoint', 'http://127.0.0.1:9')
        self.assertEqual((code, out), (2, ''), err)
        self.assertIn('Error: cannot reach Ollama', err)

    def test_missing_model_is_a_setup_error_exit_2(self):
        code, out, err = self.run_headless('--headless', '--model', 'nosuch:1b')
        self.assertEqual((code, out), (2, ''), err)
        self.assertIn('Error: model nosuch:1b is not installed', err)
        self.assertEqual(self.fixture.markers(), [])

    def test_planning_failure_reason_is_on_the_stderr_line(self):
        self.fixture.bad_plan = True
        code, out, err = self.run_headless('--headless')
        self.assertEqual(code, 1, err)
        reason = self.result(out)['failed'][0]['reason']
        self.assertTrue(reason)
        self.assertRegex(err, r'(?m)^failed 0/0: \S.*')
        self.assertIn(reason[:40], err)

    def test_usage_errors_exit_2_with_nothing_on_stdout(self):
        for extra, goal, message in [(['--headless'], None, '--headless needs --go'),
                                     (['--headless', '--select'], GOAL, '--select')]:
            code, out, err = self.run_headless(*extra, goal=goal)
            self.assertEqual((code, out), (2, ''), err)
            self.assertIn(message, err)

    def fill_default_mission(self):
        """Plan 16 x 16 filler tasks; the dropped worker stops each run at once (exit 1)."""
        self.fixture.plan_size, self.fixture.drop_worker = 16, True
        for _ in range(16):
            code, out, err = self.run_headless('--headless', '--max-repairs', '0', '--connect-retries', '0')
            self.assertEqual(code, 1, err)
        self.fixture.plan_size, self.fixture.drop_worker = 0, False
        del self.fixture.requests[:]

    def task_total(self):
        counts = {}
        for path in self.state.glob('rust-tasks-v1/*/tasks.json'):
            counts[path.parent.name] = len(json.loads(path.read_text())['tasks'])
        return counts

    def test_a_full_default_mission_has_a_headless_remedy_in_new_mission_and_mission(self):
        # Issue #700: the refusal names a way out headless accepts, and that way out works.
        self.fill_default_mission()
        before = self.task_total()
        self.assertEqual(list(before.values()), [256])
        code, out, err = self.run_headless('--headless')
        self.assertEqual((code, out), (2, ''), err)
        self.assertIn('Task capacity reached', err)
        self.assertIn('--new-mission NAME', err)
        self.assertNotIn('mission picker', err)
        self.assertEqual(self.fixture.markers(), [])
        code, out, err = self.run_headless('--headless', '--new-mission', 'scripted')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.result(out)['state'], 'done')
        after = self.task_total()
        self.assertEqual(sorted(after.values())[-1], 256, after)
        self.assertEqual(len(after), 2, after)
        scripted = sorted(after.values())[0]
        self.assertGreaterEqual(scripted, 2, after)
        # An existing mission is used as named; a name that does not exist is a usage error.
        self.fixture.single_task = True
        code, out, err = self.run_headless('--headless', '--mission', 'scripted')
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(self.task_total().values()), [scripted + 1, 256])
        code, out, err = self.run_headless('--headless', '--mission', 'nosuch')
        self.assertEqual((code, out), (2, ''), err)
        self.assertIn('--new-mission nosuch', err)
        self.assertNotIn('omit --select', err)
        self.assertEqual(sorted(self.task_total().values()), [scripted + 1, 256])

    def test_fifo_file_keys_in_repository_config_are_refused_before_any_worker_or_repair(self):
        # #509: a FIFO named by core.excludesFile & co. would stall host git to its deadline.
        for key in ('core.excludesFile', 'core.attributesFile', 'mailmap.file', 'diff.orderFile'):
            with self.subTest(key=key):
                fifo = self.workspace / '.git' / 'x.fifo'
                fifo.unlink(missing_ok=True)
                os.mkfifo(fifo)
                self.git('config', key, str(fifo))
                self.addCleanup(subprocess.run, ['git', '-C', str(self.workspace), 'config', '--unset', key])
                process = self.start('--headless')
                try:
                    out, err = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    out, err = process.communicate()
                    self.fail(f'/go did not stop within 5 s\nstderr: {err}')
                self.assertIn(process.returncode, (1, 2), err)
                self.assertIn(f'"{key}"', err)
                self.assertNotIn('worker failed', err)
                self.assertNotIn('repair #', err)
                self.assertFalse({'CALC', 'APP', 'REPAIR'} & set(self.fixture.markers()), self.fixture.markers())
                self.git('config', '--unset', key)
                fifo.unlink()

    def test_go_refuses_lfs_filter_config_at_once_exit_2_with_the_fix_and_no_planner_request(self):
        # #525: the refusal is a precondition error before planning, not a launch failure.
        self.git('config', 'filter.lfs.clean', 'git-lfs clean -- %f')
        code, out, err = self.run_headless('--headless')
        self.assertEqual((code, out), (2, ''), err)
        self.assertIn('Alfredo will not run in this repository', err)
        self.assertIn('"filter.lfs.clean"', err)
        self.assertIn('git config --local --unset filter.lfs.clean', err)
        self.assertNotIn('launch failed', err)
        self.assertEqual(self.fixture.markers(), [])

    def test_interactive_refusal_without_a_terminal_names_headless(self):
        code, out, err = self.run_headless()
        self.assertEqual((code, out), (1, ''))
        self.assertIn('--headless', err)

    def test_sigterm_cancels_workers_and_leaves_the_run_paused_like_stop(self):
        self.fixture.hold_calc = release = threading.Event()
        self.addCleanup(release.set)
        process = self.start('--headless')
        deadline = time.monotonic() + 60
        while 'CALC' not in self.fixture.markers() and time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail(f'Exited early: {process.communicate()}')
            time.sleep(0.05)
        self.assertIn('CALC', self.fixture.markers())
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=30)
        release.set()
        self.assertEqual(process.returncode, 1, err)
        result = self.result(out)
        self.assertEqual((result['state'], result['accepted']), ('paused', 0))
        self.assertIn('interrupted', err)
        tasks = [json.loads(path.read_text()) for path in self.state.glob('rust-tasks-v1/*/tasks.json')]
        statuses = {task['id']: task['status'] for file in tasks for task in file['tasks']}
        self.assertEqual(statuses.get(1), 'cancelled', statuses)
        saved = list(self.state.glob('**/autopilot*'))
        self.assertTrue(saved, 'autopilot state is kept for /resume')


    def pause_run(self):
        """A headless run SIGTERMed while task 1 is held: the run stays paused (issue #280)."""
        self.fixture.hold_calc = release = threading.Event()
        process = self.start('--headless')
        deadline = time.monotonic() + 60
        while 'CALC' not in self.fixture.markers() and time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail(f'Exited early: {process.communicate()}')
            time.sleep(0.05)
        self.assertIn('CALC', self.fixture.markers())
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=30)
        release.set()
        self.assertEqual(self.result(out)['state'], 'paused', err)

    def task_files(self):
        return sorted((path, path.read_text()) for path in self.state.glob('rust-tasks-v1/*/tasks.json'))

    def task_ids(self):
        ids = []
        for _, text in self.task_files():
            tasks = json.loads(text)
            tasks = tasks.get('tasks', tasks) if isinstance(tasks, dict) else tasks
            ids += [task['id'] for task in tasks]
        return ids

    def test_resume_headless_continues_the_paused_run_without_planning_again(self):
        self.pause_run()
        code, out, err = self.run_headless('--resume', '--headless', goal=None)
        self.assertEqual(code, 0, err)
        result = self.result(out)
        self.assertEqual((result['state'], result['goal'], result['accepted'], result['total'], result['failed']),
                         ('done', GOAL, 2, 2, []))
        self.assertEqual(self.fixture.markers().count('PLAN'), 1, self.fixture.markers())
        self.assertIn(f"done 2/2 {result['branch']}", err.splitlines())
        self.assertEqual(self.git('show', f"{result['branch']}:calc.py"), 'def answer():\n    return 42')

    def test_go_over_a_paused_run_is_refused_and_plans_nothing(self):
        self.pause_run()
        before, markers = self.task_files(), self.fixture.markers()
        code, out, err = self.run_headless('--headless')
        self.assertEqual((code, out), (2, ''), err)
        for expected in [GOAL, '0/2', '--resume --headless', '--conversation']:
            self.assertIn(expected, err)
        self.assertEqual((self.task_files(), self.fixture.markers()), (before, markers))

    def test_resume_headless_with_nothing_to_resume_exits_2(self):
        code, out, err = self.run_headless('--resume', '--headless', goal=None)
        self.assertEqual((code, out), (2, ''), err)
        self.assertIn('nothing to resume', err)
        self.assertEqual(self.fixture.markers(), [])
        # A finished run is not resumable either.
        self.assertEqual(self.run_headless('--headless')[0], 0)
        code, out, err = self.run_headless('--resume', '--headless', goal=None)
        self.assertEqual((code, out), (2, ''), err)
        self.assertIn('nothing to resume', err)

    def test_resume_headless_after_any_other_failure_still_exits_2_nothing_to_resume(self):
        # A repair budget stop (and, by the same `fail()` path, a sandbox refusal or a
        # file too large) is no unreachable stop: nothing is queued or planned.
        self.fixture.prose_worker = True
        code, out, err = self.run_headless('--headless', '--max-repairs', '0')
        self.assertEqual(code, 1, err)
        self.assertEqual(self.result(out)['state'], 'failed')
        before, markers = self.task_files(), self.fixture.markers()
        code, out, err = self.run_headless('--resume', '--headless', goal=None)
        self.assertEqual((code, out), (2, ''), err)
        self.assertIn('nothing to resume', err)
        self.assertEqual((self.task_files(), self.fixture.markers()), (before, markers))

    def test_a_fresh_conversation_name_starts_a_new_run_beside_the_paused_one(self):
        self.pause_run()
        code, out, err = self.run_headless('--headless', '--conversation', 'fresh')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.result(out)['state'], 'done')
        # The paused run is untouched and still resumable by its own conversation.
        code, out, err = self.run_headless('--resume', '--headless', goal=None)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.result(out)['goal'], GOAL)

    def test_resume_of_a_paused_wayfinder_goal_is_refused(self):
        self.pause_run()
        saved = next(self.state.glob('**/autopilot-*.json'))
        saved.write_text(saved.read_text().replace(GOAL, 'wayfinder map the repository'))
        before = self.task_files()
        code, out, err = self.run_headless('--resume', '--headless', goal=None)
        self.assertEqual((code, out), (2, ''), err)
        self.assertIn('Wayfinder goals need the interactive terminal', err)
        self.assertEqual(self.task_files(), before)

    def test_resume_usage_errors_exit_2(self):
        for extra, goal, message in [(['--resume'], None, '--resume needs --headless'),
                                     (['--resume', '--headless'], GOAL, '--resume cannot be combined with --go'),
                                     (['--resume', '--headless', '--model', 'other'], None, 'omit --model and --max-repairs'),
                                     (['--resume', '--headless', '--max-repairs', '1'], None, 'omit --model and --max-repairs')]:
            code, out, err = self.run_headless(*extra, goal=goal)
            self.assertEqual((code, out), (2, ''), err)
            self.assertIn(message, err)


if __name__ == '__main__':
    unittest.main()
