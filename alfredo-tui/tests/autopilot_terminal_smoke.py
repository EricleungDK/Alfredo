#!/usr/bin/env python3
"""Autopilot PTY journey against a fake Ollama (stdlib only; run after cargo build).

`/go` plans two tasks (task 2 depends on task 1). Task 1's first attempt fails its
check and the automatic repair passes. The dependent worker is held so the user
can pause with F5, quit, restart (restored paused, no replay), then `/resume`
to finish on one local integration branch while the source HEAD stays put.
"""
import http.server
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import termios
import threading
import time
import unittest

from inference_terminal_smoke import Terminal

CHECK_CALC = ['/usr/bin/python3', '-B', '-c', 'from calc import answer; assert answer() == 42']
CHECK_APP = ['/usr/bin/python3', '-B', '-c', "from app import main; assert main() == 'answer=42'"]


class AutopilotServer:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []
        # Issue #743: the planner request's user prompt, in order.
        self.plan_prompts = []
        self.errors = []
        self.release_app = threading.Event()
        self.prose_worker = False
        self.bad_plan = False
        # Issue #650: one task over three 42,000-byte files, which the unattended lint refuses.
        self.big_plan = False
        # Issue #700: a plan of this many independent tasks (0: the usual plan), to fill a mission.
        self.plan_size = 0
        # Closes the socket on every worker request, as a restarting Ollama does.
        self.drop_worker = False
        # Recovery-by-/repair option: every automatic repair writes wrong content until `fixed`.
        self.bad_repairs = False
        self.fixed = False
        # Recovery smoke options: one passing task whose first worker request can be held.
        self.single_task = False
        self.hold_calc = None
        # Issue #504: when set, the planner reply is held until the event is set.
        self.hold_plan = None
        # Issue #350: one task whose check passes on the baseline; every worker answer echoes calc.py unchanged.
        self.echo_worker = False
        # Issue #283: server counts added to every final frame (empty: the server reports none).
        self.usage = {}
        # Issue #741: tool counts of the ordinary chat requests ("hello there").
        self.chat_tools = []
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"models":[{"name":"fixture"}]}')

            def do_POST(self):
                if self.path == '/api/generate':
                    # Startup/model-selection preload: loads the model, generates nothing.
                    self.rfile.read(int(self.headers.get('Content-Length', 0)))
                    body = b'{"done":true,"done_reason":"load"}\n'
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                try:
                    request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    prompt = request['messages'][-1]['content']
                    if request['messages'][0]['content'].startswith('Act as Frontier Architect'):
                        marker = 'PLAN'
                        tasks = [
                            {'title': 'Make answer return 42', 'acceptance': ['answer() returns 42'],
                             'model': request['model'], 'dependencies': [],
                             'policy': {'files': ['calc.py'], 'check': CHECK_CALC}},
                            {'title': 'Add app reporting the answer', 'acceptance': ['main() reports answer=42'],
                             'model': request['model'], 'dependencies': [1],
                             'policy': {'files': ['app.py'], 'check': CHECK_APP}},
                        ]
                        if fixture.echo_worker:
                            tasks = [dict(tasks[0], policy={'files': ['calc.py'], 'check': ['/usr/bin/true']})]
                        if fixture.big_plan:
                            tasks = [{'title': 'Touch files', 'acceptance': ['files touched'],
                                      'model': request['model'], 'dependencies': [],
                                      'policy': {'files': ['a.py', 'b.py', 'c.py'], 'check': ['/usr/bin/true']}}]
                        if fixture.plan_size:
                            tasks = [{'title': 'Filler %d' % number, 'acceptance': ['filled'],
                                      'model': request['model'], 'dependencies': [],
                                      'policy': {'files': ['filler%d.py' % number], 'check': ['/usr/bin/true']}}
                                     for number in range(fixture.plan_size)]
                        content = ('no plan today' if fixture.bad_plan else
                                   json.dumps({'tasks': tasks[:1] if fixture.single_task and not fixture.plan_size else tasks}))
                    elif fixture.drop_worker:
                        with fixture.lock:
                            fixture.requests.append('DROP')
                        self.close_connection = True
                        return
                    elif fixture.echo_worker:
                        marker = 'ECHO'
                        content = json.dumps({'files': [{'path': 'calc.py', 'content': 'def answer():\n    return 0\n'}]})
                    elif fixture.prose_worker:
                        marker = 'PROSE'
                        content = 'I would rather talk about it than write any code.'
                    elif prompt.startswith('Implement this task: Repair #'):
                        wrong = fixture.bad_repairs and not fixture.fixed
                        marker = 'BADREPAIR' if wrong else 'REPAIR'
                        # A wrong repair differs from every earlier attempt (`Repair #N:` returns
                        # 41 - N), so two identical repairs never stop the task early (#797).
                        repaired = int(prompt[len('Implement this task: Repair #'):].split(':', 1)[0])
                        content = json.dumps({'files': [{'path': 'calc.py', 'content': 'def answer():\n    return %d\n' % (41 - repaired if wrong else 42)}]})
                    elif prompt.startswith('Implement this task: Make answer'):
                        marker = 'CALC'
                        content = json.dumps({'files': [{'path': 'calc.py', 'content': 'def answer():\n    return %d\n' % (42 if fixture.single_task else 41)}]})
                    elif prompt.startswith('Implement this task: Add app'):
                        marker = 'APP'
                        content = json.dumps({'files': [{'path': 'app.py', 'content':
                            "from calc import answer\n\n\ndef main():\n    return f'answer={answer()}'\n"}]})
                    elif prompt == 'hello there':
                        marker = 'CHAT'
                        with fixture.lock:
                            fixture.chat_tools.append(len(request.get('tools') or []))
                        content = 'CHAT_REPLY_MARKER'
                    else:
                        raise AssertionError(f'Unexpected request: {prompt[:120]!r}')
                    with fixture.lock:
                        fixture.requests.append(marker)
                        if marker == 'PLAN':
                            fixture.plan_prompts.append(prompt)
                    if marker == 'PLAN' and fixture.hold_plan is not None and not fixture.hold_plan.wait(60):
                        raise AssertionError('Planner reply was never released')
                    if marker == 'CALC' and fixture.hold_calc is not None and not fixture.hold_calc.wait(60):
                        raise AssertionError('Calc worker was never released')
                    if marker == 'APP' and not fixture.release_app.wait(60):
                        raise AssertionError('App worker was never released')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/x-ndjson')
                    self.end_headers()
                    self.wfile.write((json.dumps({'message': {'content': content}, 'done': True, **fixture.usage}) + '\n').encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception as error:  # surfaced by the test loop
                    with fixture.lock:
                        fixture.errors.append(repr(error))

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.endpoint = f'http://127.0.0.1:{self.server.server_port}'

    def markers(self):
        with self.lock:
            return list(self.requests)

    def close(self):
        self.release_app.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


class AutopilotTerminalSmoke(unittest.TestCase):
    def setUp(self):
        fallback = Path(__file__).resolve().parents[1] / 'target/debug/alfredo-tui'
        self.binary = Path(os.environ.get('ALFREDO_TUI_BINARY', str(fallback))).resolve()
        self.assertTrue(self.binary.is_file(), f'Build or set ALFREDO_TUI_BINARY: {self.binary}')
        temporary = tempfile.TemporaryDirectory(prefix='alfredo autopilot journey ')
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
        self.addCleanup(self.fixture.close)
        self.terminals = []
        self.addCleanup(lambda: [terminal.close() for terminal in self.terminals])

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.workspace), *args], env=self.git_env, check=True,
                              timeout=10, capture_output=True, text=True).stdout.strip()

    def terminal(self, resume, env=None, conversation='default', **size):
        terminal = Terminal(self.binary, self.fixture.endpoint, self.workspace, self.state,
                            'autopilot', resume=resume, env=env, conversation=conversation, **size)
        self.terminals.append(terminal)
        self.screen_has(terminal, 'ALFREDO')
        return terminal

    def wait_until(self, label, predicate, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for terminal in self.terminals:
                terminal.pump()
            self.assertFalse(self.fixture.errors, self.fixture.errors)
            if predicate():
                return
            time.sleep(0.02)
        screens = '\n\n'.join(t.screen() for t in self.terminals if not t.closed)
        self.fail(f'Timed out: {label}\nRequests: {self.fixture.markers()}\nTasks: {self.statuses()}\n{screens}')

    def screen_has(self, terminal, text, timeout=30):
        self.wait_until(f'screen contains {text!r}', lambda: text in terminal.screen(), timeout)

    def statuses(self):
        paths = list(self.state.glob('rust-tasks-v1/*/tasks.json'))
        if not paths:
            return []
        return [(task['id'], task['status'], task.get('repair_of')) for task in json.loads(paths[0].read_text())['tasks']]

    def quit(self, terminal):
        terminal.expected_exit = True
        terminal.send(b'\x11')
        self.assertEqual(terminal.process.wait(timeout=10), 0)
        self.assertEqual(termios.tcgetattr(terminal.slave), terminal.original)
        terminal.close()

    def test_go_repairs_pauses_restarts_paused_and_resumes_to_one_integration_branch(self):
        head = self.git('rev-parse', 'HEAD')
        terminal = self.terminal(resume=False)
        terminal.send('/go Make answer return 42 and add app\r')
        self.screen_has(terminal, 'Autopilot')
        self.wait_until('dependent worker requested after repair',
                        lambda: self.fixture.markers().count('APP') == 1, 60)
        self.assertEqual(self.fixture.markers(), ['PLAN', 'CALC', 'REPAIR', 'APP'])
        self.assertEqual(self.statuses(), [(1, 'failed', None), (2, 'running', None), (3, 'accepted', 1)])

        terminal.send(b'\x1b[15~')  # F5 pauses; the running worker still finishes.
        self.screen_has(terminal, 'paused')
        self.fixture.release_app.set()
        self.wait_until('paused worker finished', lambda: (2, 'review-ready', None) in self.statuses())
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            terminal.pump()
            time.sleep(0.05)
        self.assertIn((2, 'review-ready', None), self.statuses(), 'paused autopilot must not review')
        self.quit(terminal)

        terminal = self.terminal(resume=True)
        self.screen_has(terminal, 'Autopilot ‖ paused')
        before = self.fixture.markers()
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            terminal.pump()
            time.sleep(0.05)
        self.assertEqual(self.fixture.markers(), before, 'restart never replays inference')
        self.assertIn((2, 'review-ready', None), self.statuses())

        terminal.send('/resume\r')
        self.screen_has(terminal, 'git switch alfredo/go-', 60)
        self.assertEqual(self.statuses(), [(1, 'failed', None), (2, 'accepted', None), (3, 'accepted', 1)])
        self.assertEqual(self.fixture.markers(), before)
        branches = self.git('for-each-ref', '--format=%(refname:short)', 'refs/heads/alfredo/').split()
        self.assertEqual(len(branches), 1, branches)
        branch = branches[0]
        self.assertTrue(branch.startswith('alfredo/go-'), branch)
        self.assertIn('Autopilot ✓ done   2/2   1 repair', terminal.screen())
        # The footer's stale notice is replaced by the one-line result.
        self.screen_has(terminal, 'Autopilot done   2/2 accepted   1 repair   git switch')
        self.assertNotIn('Autopilot resumed', terminal.screen())
        self.assertEqual(self.git('show', f'{branch}:calc.py'), 'def answer():\n    return 42')
        self.assertIn("answer={answer()}", self.git('show', f'{branch}:app.py'))
        # Issue #708: the summary says what the branch changed, from one git diff at the finish.
        rows = [row.split('\t') for row in self.git('diff', '--numstat', f'main..{branch}').splitlines()]
        added, deleted = sum(int(row[0]) for row in rows), sum(int(row[1]) for row in rows)
        self.assertEqual((len(rows), added, deleted), (2, 6, 1), rows)
        self.screen_has(terminal, f'Changes   {len(rows)} files   +{added} −{deleted}')
        subjects = self.git('log', '--format=%s', f'main..{branch}').splitlines()
        self.assertIn('Make answer return 42', subjects, subjects)
        self.assertEqual(subjects.count('Make answer return 42'), 1, subjects)
        for subject in subjects:
            self.assertNotIn('Repair #', subject)
            self.assertNotIn('stderr:', subject)
            self.assertNotIn('Traceback', subject)
        repair_body = self.git('log', '--format=%b', '--grep=Repair of #1', f'main..{branch}')
        self.assertIn('Repair of #1', repair_body)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('symbolic-ref', 'HEAD'), 'refs/heads/main')
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual((self.workspace / 'calc.py').read_text(), 'def answer():\n    return 0\n')
        # Issue #654: a finished /go (its commands stay Submitted) never blocks /clear.
        terminal.send('/chat\r')
        self.screen_has(terminal, '✓ #2 accepted')
        terminal.send('/clear\r')
        self.screen_has(terminal, 'Conversation cleared')
        self.assertNotIn('✓ #2 accepted', terminal.screen())
        self.assertNotIn('still being recorded', terminal.screen())
        self.quit(terminal)

    def test_an_idle_second_terminal_in_chat_view_shows_the_tasks_another_terminal_wrote(self):
        self.fixture.single_task = True
        first = self.terminal(resume=False)
        second = self.terminal(resume=True, conversation='other')
        self.assertNotIn('#1', second.screen())
        first.send('/go add b\r')
        self.screen_has(first, 'git switch alfredo/go-', 60)
        # No key on the second terminal: its side pane must pick the tasks up by itself.
        self.wait_until('second terminal side pane lists the first terminal tasks',
                        lambda: '#1' in second.screen(), 3)
        self.quit(second)
        self.quit(first)

    def test_go_that_mentions_a_new_app_keeps_the_chat_tools_for_the_next_turn(self):
        # Issue #741: the goal is a fix, not a project start, so no goal-derived scope
        # turns the chat tools off afterwards.
        self.fixture.single_task = True
        terminal = self.terminal(resume=False)
        terminal.send('/go fix the new app crash on startup\r')
        self.screen_has(terminal, 'git switch alfredo/go-', 60)
        terminal.send('hello there\r')
        self.screen_has(terminal, 'CHAT_REPLY_MARKER', 30)
        self.assertEqual(len(self.fixture.chat_tools), 1)
        self.assertGreater(self.fixture.chat_tools[0], 0, 'chat request carries the tools')
        self.assertNotIn('tools off here', terminal.screen())
        self.quit(terminal)

    def test_rejected_commands_explain_themselves_and_never_concatenate_with_the_next_command(self):
        terminal = self.terminal(resume=False)
        terminal.send('/foo\r')
        self.screen_has(terminal, 'Unknown command /foo')
        screen = terminal.screen()
        self.assertIn('F1 lists commands', screen)
        self.assertIn('/go GOAL starts autopilot', screen)
        terminal.send('/model\r')
        self.screen_has(terminal, 'Usage: /model NAME (or /models)')
        terminal.send('/help\r')
        self.screen_has(terminal, 'Esc close')  # the F1 command picker opened
        self.assertNotIn('Unknown command /help', terminal.screen())
        terminal.send(b'\x1b')  # close the picker
        self.wait_until('picker closed', lambda: 'Esc close' not in terminal.screen())
        terminal.send('/go\r')
        self.screen_has(terminal, 'Usage: /go GOAL')
        # The next keystroke replaces the rejected text instead of appending to it.
        terminal.send('/go Make answer return 42 and add app\r')
        self.wait_until('autopilot planned', lambda: 'PLAN' in self.fixture.markers(), 60)
        screen = terminal.screen()
        self.assertNotIn('/go/go', screen)
        self.assertNotIn('Unknown command', screen)
        self.assertNotIn('Usage', screen)
        self.screen_has(terminal, 'Autopilot')
        self.quit(terminal)

    def test_a_pasted_multi_line_go_goal_starts_autopilot_with_the_lines_joined_by_spaces(self):
        terminal = self.terminal(resume=False)
        terminal.send(b'\x1b[200~/go Fix the bug\rin calc.py\x1b[201~\r')
        self.wait_until('autopilot planned', lambda: 'PLAN' in self.fixture.markers(), 60)
        self.assertEqual(len(self.fixture.plan_prompts), 1)
        self.assertIn('Fix the bug in calc.py', self.fixture.plan_prompts[0])
        self.assertNotIn('Fix the bug\rin', self.fixture.plan_prompts[0])
        self.assertNotIn('Fix the bug\nin', self.fixture.plan_prompts[0])
        self.assertNotIn('Usage', terminal.screen())
        self.fixture.release_app.set()
        self.quit(terminal)

    def test_a_pasted_multi_line_plan_request_sends_one_planner_request_with_the_lines_joined(self):
        # Issue #751: /plan goes through Planner::prepare_command, which used to refuse any line break.
        self.fixture.release_app.set()
        terminal = self.terminal(resume=False)
        terminal.send(b'\x1b[200~/plan Fix the bug\rin calc.py\x1b[201~\r')
        self.wait_until('planner asked', lambda: 'PLAN' in self.fixture.markers(), 60)
        self.assertEqual(len(self.fixture.plan_prompts), 1)
        self.assertIn('Fix the bug in calc.py', self.fixture.plan_prompts[0])
        self.assertNotIn('Invalid planner command', terminal.screen())
        self.quit(terminal)

    def test_stop_then_resume_runs_the_cancelled_task_again_without_a_repair(self):
        terminal = self.terminal(resume=False)
        terminal.send('/go Make answer return 42 and add app\r')
        self.wait_until('dependent worker running after the real repair',
                        lambda: self.fixture.markers().count('APP') == 1
                        and (2, 'running', None) in self.statuses(), 60)
        terminal.send('/stop\r')
        self.wait_until('stopped worker cancelled', lambda: (2, 'cancelled', None) in self.statuses())
        self.screen_has(terminal, 'Autopilot ‖ paused')
        screen = terminal.screen()
        # The one failure is the real check failure repaired as #3; the cancel adds none.
        self.assertIn('1 repair', screen)
        self.assertNotIn('2 failed', screen)
        self.fixture.release_app.set()

        terminal.send('/resume\r')
        self.screen_has(terminal, 'git switch alfredo/go-', 60)
        self.assertEqual(self.statuses(), [(1, 'failed', None), (2, 'accepted', None), (3, 'accepted', 1)])
        self.assertEqual(self.fixture.markers(), ['PLAN', 'CALC', 'REPAIR', 'APP', 'APP'])
        screen = terminal.screen()
        self.assertNotIn('Repair #2', screen)
        self.assertNotIn('Repair #4', screen)
        self.assertIn('Autopilot ✓ done   2/2   1 repair', screen)
        self.quit(terminal)

    def test_plan_first_bare_go_runs_the_open_draft_without_a_second_planner_request(self):
        self.fixture.release_app.set()
        terminal = self.terminal(resume=False)
        terminal.send('/plan Make answer return 42 and add app\r')
        self.wait_until('planner asked once', lambda: self.fixture.markers() == ['PLAN'], 60)
        self.screen_has(terminal, 'Not saved or approved', 60)
        # A goal with the draft open is refused and points at bare /go.
        terminal.send('/go Something else\r')
        self.screen_has(terminal, '/go with no goal')
        self.assertEqual(self.statuses(), [])
        terminal.send('/go\r')
        self.screen_has(terminal, 'git switch alfredo/go-', 90)
        self.assertEqual(self.statuses(), [(1, 'failed', None), (2, 'accepted', None), (3, 'accepted', 1)])
        self.assertEqual(self.fixture.markers(), ['PLAN', 'CALC', 'REPAIR', 'APP'])
        branches = self.git('for-each-ref', '--format=%(refname:short)', 'refs/heads/alfredo/').split()
        self.assertEqual(len(branches), 1, branches)
        self.assertEqual(self.git('show', f'{branches[0]}:calc.py'), 'def answer():\n    return 42')
        self.quit(terminal)

    def test_go_while_autopilot_runs_shows_the_whole_refusal_in_chat_rows_at_80_columns(self):
        # Issue #672: the footer cut "Autopilot is active for ..." before its fix.
        goal = 'Make answer return 42 and add app, then keep every other file exactly as it is today'
        terminal = self.terminal(resume=False, height=24, width=80)
        terminal.send(f'/go {goal}\r')
        self.wait_until('dependent worker requested', lambda: self.fixture.markers().count('APP') == 1, 60)
        for command in ('/go another goal', '/go'):
            terminal.send(f'{command}\r')
            # The chat row wraps, so wait on the words, not the screen text.
            self.wait_until('active refusal row', lambda: 'before a new /go' in self.flat(terminal), 30)
            time.sleep(0.5)
            terminal.pump()
            flat = self.flat(terminal)
            self.assertIn('✗ Not started · Autopilot is active for “Make answer return 42 and add app', flat)
            self.assertIn('/pause or /stop and let workers finish before a new /go', flat)
            footer = terminal.screen().rstrip().splitlines()[-1]
            self.assertIn('/go refused: autopilot is active', footer)
            # Replace the footer so the next command's message is its own.
            terminal.send(b'/tasks #1\r')
            self.wait_until('footer replaced', lambda: '/go refused: autopilot is active' not in terminal.screen())
        self.assertEqual(self.fixture.markers().count('PLAN'), 1)
        self.fixture.release_app.set()
        self.quit(terminal)

    def test_esc_cancels_a_manual_plan_request_like_plan_cancel_and_keeps_an_idle_draft(self):
        self.fixture.hold_plan = threading.Event()
        terminal = self.terminal(resume=False)
        terminal.send('/plan add b\r')
        self.wait_until('planner asked', lambda: self.fixture.markers() == ['PLAN'], 60)
        self.screen_has(terminal, 'waiting for model server', 60)
        self.screen_has(terminal, 'Esc cancel plan')
        terminal.send(b'\x1b')
        # Same effect as a typed /plan-cancel: the plan pane closes and the chat records it.
        self.screen_has(terminal, 'No tasks proposed yet', 1)
        self.assertNotIn('Esc cancel plan', terminal.screen())
        terminal.send(b'\x1bOQ')  # F2 chat
        self.screen_has(terminal, '› /plan-cancel', 1)
        self.assertEqual(terminal.screen().count('Draft generation stopped'), 2)
        # The late reply finds no request to publish into.
        self.fixture.hold_plan.set()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            terminal.pump()
            time.sleep(0.05)
        self.assertNotIn('Make answer return 42', terminal.screen())
        # Idle with a draft shown: Esc keeps the draft.
        terminal.send('/plan add b\r')
        self.screen_has(terminal, 'Make answer return 42', 60)
        self.assertNotIn('Esc cancel plan', terminal.screen())
        terminal.send(b'\x1b')
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            terminal.pump()
            time.sleep(0.05)
        screen = terminal.screen()
        self.assertIn('Make answer return 42', screen)
        self.assertIn('Plan draft', screen)
        self.assertNotIn('Esc cancel plan', screen)
        self.quit(terminal)

    def test_run_refusals_reach_the_footer_while_the_task_panel_is_shown(self):
        # Issue #538: the reason used to live only in the chat transcript (F2).
        self.fixture.release_app.set()
        terminal = self.terminal(resume=False)
        terminal.send('/plan add answer function\r')
        self.screen_has(terminal, 'Not saved or approved', 60)
        # The draft header renders before the planner job clears; /plan-save sent in
        # that window is refused by design (#547).
        self.wait_until('draft finished', lambda: 'Esc cancel plan' not in terminal.screen())
        terminal.send('/plan-save\r')
        self.screen_has(terminal, 'Plan saved', 30)
        terminal.send('/run 1\r')
        self.screen_has(terminal, 'Task #1 is proposed; /approve 1 first')
        self.assertNotIn('Task #1 · accepted', terminal.screen())
        terminal.send('/approve 2\r')
        self.screen_has(terminal, 'Task #2 saved · revision 2')
        terminal.send('/run 2\r')
        self.screen_has(terminal, 'Dependency #1 is not accepted')
        self.assertEqual(self.fixture.markers(), ['PLAN'])
        self.assertEqual(self.statuses(), [(1, 'proposed', None), (2, 'approved', None)])
        # A run that starts leaves no refusal behind in the footer.
        terminal.send('/approve 1\r')
        self.wait_until('task 1 approved', lambda: self.statuses()[0][1] == 'approved')
        terminal.send('/run 1\r')
        self.wait_until('worker asked', lambda: 'CALC' in self.fixture.markers(), 60)
        self.assertNotIn('is not accepted', terminal.screen())
        self.assertNotIn('is proposed; /approve', terminal.screen())
        self.quit(terminal)

    def test_interrupted_run_refusals_name_the_status_and_recover_not_internal_rules(self):
        # Issue #559: after a crash the task stays running with no worker in this process.
        self.fixture.single_task = True
        self.fixture.hold_calc = threading.Event()
        self.fixture.release_app.set()
        terminal = self.terminal(resume=False)
        terminal.send('/plan add answer function\r')
        self.screen_has(terminal, 'Not saved or approved', 60)
        self.wait_until('draft finished', lambda: 'Esc cancel plan' not in terminal.screen())
        terminal.send('/plan-save\r')
        self.screen_has(terminal, 'Plan saved', 30)
        terminal.send('/approve 1\r')
        self.wait_until('task 1 approved', lambda: self.statuses() == [(1, 'approved', None)])
        terminal.send('/run 1\r')
        self.wait_until('worker asked', lambda: 'CALC' in self.fixture.markers(), 60)
        self.wait_until('task 1 running', lambda: self.statuses() == [(1, 'running', None)])
        terminal.kill()  # kill -9: no worker survives, the store still says running
        self.fixture.hold_calc.set()
        terminal = self.terminal(resume=True, width=220)
        for command in ('/run 1', '/accept 1', '/cancel-task 1', '/repair 1 try again'):
            terminal.send(command + '\r')
            # One predicate on one screen read: the footer is redrawn in pieces.
            self.wait_until(
                'refusal names the status and recovery',
                lambda: 'Task #1 is running; ' in terminal.screen()
                and '/recover 1 if its worker died' in terminal.screen())
            screen = terminal.screen()
            for internal in ('acquire a new worker owner', 'start paused', 'no evidence receipt',
                             'needs a proposed or approved'):
                self.assertNotIn(internal, screen, command)
            # Replace the footer so the next command's message is its own.
            terminal.send(b'/tasks #1\r')
            # Wait for the replacement itself, not for the old text to vanish (a mid-draw
            # screen lacks it too), so the next command never lands on a pending filter.
            self.screen_has(terminal, 'Task filter applied')
        self.screen_has(terminal, 'Stage')
        self.screen_has(terminal, '/recover 1 records interruption without replay')
        screen = terminal.screen()
        self.assertNotIn('/recover ID', screen)
        self.assertNotIn('start paused', screen)
        self.assertEqual(self.statuses(), [(1, 'running', None)])
        self.assertEqual(self.fixture.markers().count('CALC'), 1)
        self.quit(terminal)

    def test_esc_on_a_generating_plan_revise_says_the_earlier_draft_was_kept(self):
        # Issue #538: Esc left the footer on a stale message and the pane on "No tasks".
        terminal = self.terminal(resume=False)
        terminal.send('/plan add b\r')
        self.screen_has(terminal, 'Make answer return 42', 60)
        self.wait_until('first draft finished', lambda: 'Esc cancel plan' not in terminal.screen())
        self.fixture.hold_plan = threading.Event()
        terminal.send('/plan-revise add boundary coverage\r')
        self.wait_until('revise asked', lambda: self.fixture.markers() == ['PLAN', 'PLAN'], 60)
        self.screen_has(terminal, 'Esc cancel plan')
        terminal.send(b'\x1b')
        self.screen_has(terminal, 'Revision request stopped; the earlier draft was kept', 5)
        screen = terminal.screen()
        self.assertNotIn('No tasks proposed yet', screen)
        self.assertIn('Make answer return 42', screen)
        self.assertNotIn('Esc cancel plan', screen)
        self.fixture.hold_plan.set()
        self.quit(terminal)

    def test_repair_after_a_failed_go_reenters_the_loop_and_builds_the_branch(self):
        self.fixture.bad_repairs = True
        self.fixture.release_app.set()
        head = self.git('rev-parse', 'HEAD')
        terminal = self.terminal(resume=False)
        terminal.send('/go Make answer return 42 and add app\r')
        self.screen_has(terminal, 'Autopilot ✗ failed', 90)
        self.screen_has(terminal, 'repair budget exhausted (3/3)')
        self.screen_has(terminal, '/repair 5 <hint>')
        self.assertEqual(self.fixture.markers(), ['PLAN', 'CALC', 'BADREPAIR', 'BADREPAIR', 'BADREPAIR'])
        self.assertEqual(self.git('for-each-ref', 'refs/heads/alfredo/'), '')
        terminal.send('/resume\r')
        self.screen_has(terminal, '/repair 5 <hint> retries the failed task')

        self.fixture.fixed = True
        terminal.send('/repair 5 return 42 please\r')
        self.screen_has(terminal, 'git switch alfredo/go-', 90)
        self.assertEqual(self.fixture.markers()[5:], ['REPAIR', 'APP'])
        self.assertEqual(self.statuses(), [
            (1, 'failed', None), (2, 'accepted', None), (3, 'failed', 1),
            (4, 'failed', 3), (5, 'failed', 4), (6, 'accepted', 5)])
        self.assertIn('Autopilot ✓ done   2/2', terminal.screen())
        branches = self.git('for-each-ref', '--format=%(refname:short)', 'refs/heads/alfredo/').split()
        self.assertEqual(len(branches), 1, branches)
        self.assertTrue(branches[0].startswith('alfredo/go-'), branches)
        self.assertEqual(self.git('show', f'{branches[0]}:calc.py'), 'def answer():\n    return 42')
        self.assertIn('answer={answer()}', self.git('show', f'{branches[0]}:app.py'))
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.quit(terminal)

    def test_repair_after_an_unreachable_stop_reenters_the_loop_and_builds_the_branch(self):
        self.fixture.drop_worker = True
        self.fixture.release_app.set()
        head = self.git('rev-parse', 'HEAD')
        terminal = self.terminal(resume=False)
        terminal.send('/go Make answer return 42 and add app\r')
        self.screen_has(terminal, 'Autopilot ✗ failed', 90)
        self.screen_has(terminal, 'Start Ollama, then /repair 1 retry')
        markers = self.fixture.markers()
        self.assertEqual(markers[0], 'PLAN')
        self.assertTrue(len(markers) > 1 and set(markers[1:]) == {'DROP'}, markers)
        self.assertEqual(self.git('for-each-ref', 'refs/heads/alfredo/'), '')

        self.fixture.drop_worker = False
        terminal.send('/repair 1 retry\r')
        self.screen_has(terminal, 'git switch alfredo/go-', 90)
        self.assertEqual(self.fixture.markers()[len(markers):], ['REPAIR', 'APP'])
        self.assertEqual(self.statuses(), [(1, 'failed', None), (2, 'accepted', None), (3, 'accepted', 1)])
        self.assertIn('Autopilot ✓ done   2/2', terminal.screen())
        branches = self.git('for-each-ref', '--format=%(refname:short)', 'refs/heads/alfredo/').split()
        self.assertEqual(len(branches), 1, branches)
        self.assertEqual(self.git('show', f'{branches[0]}:calc.py'), 'def answer():\n    return 42')
        self.assertIn('answer={answer()}', self.git('show', f'{branches[0]}:app.py'))
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.quit(terminal)

    def test_repair_after_a_context_too_small_stop_and_a_larger_num_ctx_builds_the_branch(self):
        # Issue #706: the stop is re-entrant like the unreachable one above.
        (self.workspace / 'calc.py').write_text('def answer():\n    return 0\n' + 'x = 1\n' * 6200)
        self.git('add', '.')
        self.git('-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgSign=false', 'commit', '-qm', 'large calc')
        self.fixture.release_app.set()
        head = self.git('rev-parse', 'HEAD')
        terminal = self.terminal(resume=False, env={'ALFREDO_NUM_CTX': '4096'})
        terminal.send('/go make answer return 42\r')
        self.screen_has(terminal, 'Autopilot ✗ failed', 90)
        self.screen_has(terminal, 'Raise --num-ctx, then /repair 1 retry')
        self.assertEqual(self.fixture.markers(), ['PLAN'], 'the worker prompt is never sent')
        self.quit(terminal)

        terminal = self.terminal(resume=True, env={'ALFREDO_NUM_CTX': '65536'})
        terminal.send('/repair 1 retry\r')
        self.screen_has(terminal, 'git switch alfredo/go-', 90)
        self.assertEqual(self.fixture.markers(), ['PLAN', 'REPAIR', 'APP'])
        self.assertEqual(self.statuses(), [(1, 'failed', None), (2, 'accepted', None), (3, 'accepted', 1)])
        self.screen_has(terminal, 'Autopilot ✓ done   2/2')
        branches = self.git('for-each-ref', '--format=%(refname:short)', 'refs/heads/alfredo/').split()
        self.assertEqual(len(branches), 1, branches)
        self.assertEqual(self.git('show', f'{branches[0]}:calc.py'), 'def answer():\n    return 42')
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.quit(terminal)

    def test_failed_summary_shows_the_cause_and_a_next_step_when_the_model_writes_prose(self):
        self.fixture.prose_worker = True
        terminal = self.terminal(resume=False)
        terminal.send('/go Make answer return 42 and add app\r')
        self.screen_has(terminal, 'Autopilot ✗ failed', 90)
        self.screen_has(terminal, 'Model returned no FILE blocks')
        screen = terminal.screen()
        self.assertIn('repair budget exhausted (3/3)', screen)
        self.assertIn('raise --max-repairs', screen)
        self.assertNotIn('Invalid plan JSON', screen)
        self.quit(terminal)

    def footer_text(self, terminal):
        # The notice and the key hints are the last two screen rows.
        return ' '.join(terminal.screen().rstrip().splitlines()[-2:])

    def test_a_failed_task_row_in_the_chat_view_names_the_failed_check_at_80_columns(self):
        # Issue #655: the row said only "failed"; the receipt's own cause now follows it.
        terminal = self.terminal(resume=False, height=30, width=80)
        terminal.send('/go Make answer return 42 and add app\r')
        self.screen_has(terminal, 'failed · Check failed (exit', 90)
        self.assertIn('AssertionError', terminal.screen())
        self.quit(terminal)

    def test_run_of_a_failing_task_shows_the_check_cause_on_its_chat_row_at_80_columns(self):
        # Issue #655: the typed /run acknowledgment row (short_phase) carries the cause too.
        self.fixture.release_app.set()
        terminal = self.terminal(resume=False, height=30, width=80)
        terminal.send('/plan add answer function\r')
        self.screen_has(terminal, 'Not saved or approved', 60)
        self.wait_until('draft finished', lambda: 'Esc cancel plan' not in terminal.screen())
        terminal.send('/plan-save\r')
        self.screen_has(terminal, 'Plan saved', 30)
        terminal.send('/approve 1\r')
        self.wait_until('task 1 approved', lambda: self.statuses()[0][1] == 'approved')
        terminal.send('/run 1\r')
        self.wait_until('task 1 failed', lambda: self.statuses()[0][1] == 'failed', 60)
        # Issue #658: the footer names the check's key line, not the head of its traceback.
        self.wait_until('footer names the key line',
                        lambda: 'Check failed (exit 1): AssertionError' in self.footer_text(terminal), 30)
        self.assertNotIn('Traceback', self.footer_text(terminal))
        cause = '✗ Task #1 failed · Check failed (exit 1): AssertionError'
        # F2 shows the chat view where the /run acknowledgment row sits; a redraw can swallow
        # the key, so press it again until the whole row is there (runbook section 6).
        deadline = time.monotonic() + 60
        while True:
            terminal.send(b'\x1bOQ')
            try:
                self.wait_until('chat row names the cause', lambda: cause in self.flat(terminal), 3)
                break
            except AssertionError:
                if time.monotonic() > deadline:
                    raise
        flat = self.flat(terminal)
        self.assertIn(cause, flat)
        self.assertNotRegex(flat, r'Task #1 failed(?! ·)')
        self.quit(terminal)

    def test_go_in_repository_without_commits_fails_once_with_the_fix(self):
        empty = self.workspace.parent / 'empty'
        empty.mkdir()
        subprocess.run(['git', '-C', str(empty), 'init', '-q', '--initial-branch=main'], env=self.git_env,
                       check=True, timeout=10)
        self.workspace = empty
        terminal = self.terminal(resume=False)
        self.screen_has(terminal, 'no commits yet')
        terminal.send('/go hi\r')
        self.screen_has(terminal, 'Autopilot')
        self.screen_has(terminal, 'git commit --allow-empty')
        self.screen_has(terminal, 'Autopilot ✗ failed')
        time.sleep(0.5)
        terminal.pump()
        screen = terminal.screen()
        self.assertEqual(screen.count('Autopilot ✗ failed'), 1, screen)
        self.assertEqual(screen.count('Planning failed'), 0, screen)
        self.assertNotIn('3 times', screen)
        self.assertNotIn('ambiguous argument', screen)
        self.assertEqual(self.fixture.markers(), [])
        self.quit(terminal)

    def hook(self, body):
        path = self.workspace.parent / 'on-finish.sh'
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)
        return path

    def test_on_finish_hook_runs_once_with_the_run_summary_and_failure_shows_a_notice(self):
        out = self.workspace.parent / 'hook.out'
        hook = self.hook(f'echo "$ALFREDO_STATE|$ALFREDO_ACCEPTED/$ALFREDO_TOTAL|$ALFREDO_GOAL" >> "{out}"')
        self.fixture.prose_worker = True
        terminal = self.terminal(resume=False, env={'ALFREDO_ON_FINISH': str(hook)})
        terminal.send('/go Make answer return 42 and add app\r')
        self.screen_has(terminal, 'Autopilot ✗ failed', 90)
        self.wait_until('hook wrote its file', out.exists)
        time.sleep(0.5)
        self.assertEqual(out.read_text(), 'failed|0/2|Make answer return 42 and add app\n')
        self.quit(terminal)

        broken = self.hook('exit 3')
        self.fixture.prose_worker = True
        terminal = Terminal(self.binary, self.fixture.endpoint, self.workspace, self.state, 'autopilot2',
                            env={'ALFREDO_ON_FINISH': str(broken)})
        self.terminals.append(terminal)
        self.screen_has(terminal, 'ALFREDO')
        terminal.send('/go Make answer return 42 and add app\r')
        self.screen_has(terminal, '--on-finish hook failed', 90)
        self.assertIn('Autopilot ✗ failed', terminal.screen())
        self.quit(terminal)

    def test_on_finish_must_be_an_absolute_executable(self):
        for value in ['relative.sh', str(self.workspace / 'missing')]:
            result = subprocess.run([str(self.binary), '--on-finish', value], capture_output=True,
                                    text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('--on-finish', result.stderr)
            self.assertEqual(result.stdout, '')

    def test_go_without_bubblewrap_is_refused_with_the_fix_and_makes_no_model_calls(self):
        missing = str(self.workspace.parent / 'no-such-bwrap')
        terminal = self.terminal(resume=False, env={'ALFREDO_TEST_BWRAP_PATH': missing})
        terminal.send('/go Make answer return 42\r')
        self.screen_has(terminal, 'sudo apt install bubblewrap')
        time.sleep(0.5)
        terminal.pump()
        screen = terminal.screen()
        self.assertNotIn('Repair', screen)
        self.assertNotIn('repair budget', screen)
        self.assertEqual(self.fixture.markers(), [])
        self.quit(terminal)

    def denied_bwrap(self, stderr='bwrap: No permissions to create new namespace, likely because the kernel does not allow non-privileged user namespaces.'):
        script = self.workspace.parent / 'denied-bwrap'
        script.write_text(f"#!/bin/sh\necho '{stderr}' >&2\nexit 1\n")
        script.chmod(0o755)
        return {'ALFREDO_TEST_BWRAP_PATH': str(script)}

    def flat(self, terminal):
        # Chat rows wrap and sit between pane borders; compare the words only.
        return ' '.join(re.sub('[│┃┌┐└┘─]', ' ', terminal.screen()).split())

    def assert_sandbox_refusal_rows(self, terminal, command, markers):
        self.screen_has(terminal, 'README Troubleshooting')
        time.sleep(0.5)
        terminal.pump()
        flat = self.flat(terminal)
        self.assertIn('Coding workers cannot start a sandbox: bwrap: No permissions to create new namespace', flat)
        self.assertIn('Allow bubblewrap to create user namespaces', flat)
        self.assertIn('README Troubleshooting: Worker fails at sandbox start', flat)
        self.assertNotIn('..', flat)
        self.assertNotIn('likely…', flat)
        footer = terminal.screen().rstrip().splitlines()[-1]
        self.assertIn(f'{command} refused: allow bubblewrap user namespaces', footer)
        self.assertIn('see README Troubleshooting', footer)
        self.assertEqual(self.fixture.markers(), markers)

    def test_go_with_a_denied_sandbox_shows_the_whole_fix_in_chat_rows_at_100_columns(self):
        terminal = self.terminal(resume=False, height=30, width=100, env=self.denied_bwrap())
        terminal.send('/go Make answer return 42\r')
        self.assert_sandbox_refusal_rows(terminal, '/go', [])
        self.quit(terminal)

    def test_run_with_a_denied_sandbox_shows_the_whole_fix_in_chat_rows_at_100_columns(self):
        self.fixture.release_app.set()
        terminal = self.terminal(resume=False, height=30, width=100, env=self.denied_bwrap())
        terminal.send('/plan add answer function\r')
        self.screen_has(terminal, 'Not saved or approved', 60)
        self.wait_until('draft finished', lambda: 'Esc cancel plan' not in terminal.screen())
        terminal.send('/plan-save\r')
        self.screen_has(terminal, 'Plan saved', 30)
        terminal.send('/approve 1\r')
        self.wait_until('task 1 approved', lambda: self.statuses()[0][1] == 'approved')
        terminal.send('/run 1\r')
        self.assert_sandbox_refusal_rows(terminal, '/run', ['PLAN'])
        self.assertEqual(self.statuses()[0][1], 'approved')
        self.quit(terminal)

    def assert_go_refused_config_shows_the_fix(self, width):
        self.git('config', '--local', 'core.excludesFile', '/x')
        terminal = self.terminal(resume=False, height=24, width=width)
        terminal.send('/go add something\r')
        self.screen_has(terminal, 'git config --local --unset core.excludesFile')
        time.sleep(0.5)
        terminal.pump()
        screen = terminal.screen()
        self.assertIn('core.excludesFile', screen)
        self.assertEqual(self.fixture.markers(), [])
        self.quit(terminal)

    def test_go_refused_repo_config_shows_the_fix_command_at_100_columns(self):
        self.assert_go_refused_config_shows_the_fix(100)

    def test_go_refused_repo_config_shows_the_fix_command_at_80_columns(self):
        self.assert_go_refused_config_shows_the_fix(80)

    def test_go_refused_repo_config_from_the_task_view_shows_the_fix_command_at_80_columns(self):
        self.git('config', '--local', 'core.excludesFile', '/x')
        terminal = self.terminal(resume=False, height=24, width=80)
        self.open_task_view(terminal)
        terminal.send('/go add something\r')
        self.screen_has(terminal, 'git config --local --unset core.excludesFile')
        # The footer points at the chat rows, so they must be on screen, not behind the task view.
        self.screen_has(terminal, 'Not started')
        self.assertEqual(self.fixture.markers(), [])
        self.quit(terminal)


    def commit_big_files(self):
        for name in ['a.py', 'b.py', 'c.py']:
            (self.workspace / name).write_text('x = 1\n' * 7000)
        self.git('add', '.')
        self.git('-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgSign=false', 'commit', '-qm', 'big files')

    def open_big_draft(self, terminal):
        self.fixture.big_plan = True
        terminal.send('/plan touch files\r')
        self.screen_has(terminal, 'Not saved or approved', 60)
        self.wait_until('draft finished', lambda: 'Esc cancel plan' not in terminal.screen())

    def open_task_view(self, terminal):
        # A redraw can swallow F2, so press it again until the task view's own footer is on
        # screen (runbook section 6). "Chat 1" absent is not proof: a mid-draw screen lacks it.
        deadline = time.monotonic() + 60
        while True:
            terminal.send(b'\x1bOQ')  # F2: task view
            try:
                self.wait_until('task view open', lambda: 'F2 chat' in terminal.screen(), 3)
                return
            except AssertionError:
                if time.monotonic() > deadline:
                    raise

    def assert_lint_refusal_rows(self, terminal):
        # The chat row wraps, so wait on the words, not the screen text.
        self.wait_until('lint refusal row', lambda: 'run it by hand with /approve' in self.flat(terminal))
        time.sleep(0.5)
        terminal.pump()
        flat = self.flat(terminal)
        self.assertIn('The plan cannot run unattended and nothing changed: Approved files total 124 KiB;', flat)
        self.assertIn('workers can read up to 96 KiB of approved files.', flat)
        self.assertIn('edit them by hand. Fix it with /plan-revise (draft) or run it by hand with /approve', flat)
        self.assertNotIn('..', flat)
        footer = terminal.screen().rstrip().splitlines()[-1]
        self.assertIn('/go refused', footer)
        self.assertIn('see the chat rows above', footer)
        self.assertEqual(self.fixture.markers(), ['PLAN'])
        self.assertEqual(self.statuses(), [])

    def test_go_refused_by_the_plan_lint_shows_the_finding_and_the_fix_in_chat_rows_at_80_columns(self):
        self.commit_big_files()
        terminal = self.terminal(resume=False, height=24, width=80)
        self.open_big_draft(terminal)
        terminal.send('/go\r')
        self.assert_lint_refusal_rows(terminal)
        self.quit(terminal)

    def test_go_refused_by_the_plan_lint_from_the_task_view_shows_the_chat_rows_at_80_columns(self):
        self.commit_big_files()
        terminal = self.terminal(resume=False, height=24, width=80)
        self.open_big_draft(terminal)
        self.open_task_view(terminal)
        terminal.send('/go\r')
        self.assert_lint_refusal_rows(terminal)
        self.quit(terminal)

    def seed_tasks(self, count):
        """Leave the mission with `count` proposed tasks (one made in the terminal, the rest
        cloned with their receipts), then close the terminal."""
        terminal = self.terminal(resume=False, height=24, width=80)
        terminal.send('/task filler\r')
        self.wait_until('one task saved', lambda: len(self.statuses()) == 1, 30)
        self.quit(terminal)
        path = next(self.state.glob('rust-tasks-v1/*/tasks.json'))
        snapshot = json.loads(path.read_text())
        task, receipt = snapshot['tasks'][0], snapshot['receipts'][0]
        for number in range(2, count + 1):
            snapshot['tasks'].append(dict(task, id=number))
            request = dict(receipt['request'], correlation=f'pad-{number}', expected_revision=number - 1)
            snapshot['receipts'].append(dict(receipt, request=request, revision=number, task=number))
        snapshot['revision'] = count
        path.write_text(json.dumps(snapshot, separators=(',', ':')))

    def test_go_at_task_capacity_shows_the_whole_fix_in_chat_rows_at_80_columns(self):
        # Issue #699: the footer cut the refusal before the remedy.
        self.seed_tasks(256)
        terminal = self.terminal(resume=True, height=24, width=80)
        self.screen_has(terminal, 'Conversations restored')
        for command in ('/go make answer return 42 again', '/plan make answer return 42 again'):
            terminal.send(f'{command}\r')
            # The chat row wraps, so wait on the words, not the screen text.
            self.wait_until('capacity refusal row', lambda: 'Start New Mission' in self.flat(terminal), 30)
            time.sleep(0.5)
            terminal.pump()
            flat = self.flat(terminal)
            self.assertIn('✗ Not started · Task capacity reached: this mission has 256 of 256 tasks', flat)
            self.assertIn('--new-mission NAME', flat)
            self.assertIn('Start New Mission in the mission picker) to keep planning', flat)
            footer = terminal.screen().rstrip().splitlines()[-1]
            verb = command.split()[0]
            self.assertIn(f'{verb} refused: task limit reached', footer)
            self.assertIn('see the chat rows above', footer)
            self.assertNotIn('--new-mission', footer)
            # The next key clears the rows; replace the footer so the next message is its own.
            terminal.send(b'/tasks #1\r')
            self.wait_until('footer replaced', lambda: 'task limit reached' not in terminal.screen())
        self.assertEqual(self.fixture.markers(), [])
        self.quit(terminal)

    def test_the_eighty_percent_task_list_notice_reaches_the_chat_rows_at_80_columns(self):
        # Issue #699: the notice went to a footer that the restored-session notice hides.
        self.seed_tasks(203)
        terminal = self.terminal(resume=True, height=24, width=80)
        self.screen_has(terminal, 'Conversations restored')
        terminal.send('/task second\r')
        self.wait_until('204 tasks', lambda: len(self.statuses()) == 204, 30)
        # tasks.json is written before the terminal applies the outcome, so wait for the
        # footer: only then is the 80% check below made against the 204-task state.
        self.screen_has(terminal, 'Task #204 saved')
        terminal.pump()
        self.assertNotIn('80% full', self.flat(terminal))
        terminal.send('/task third\r')
        self.wait_until('205 tasks', lambda: len(self.statuses()) == 205, 30)
        # Issue #732: the file holds 205 tasks before the terminal applies that save, which
        # is what opens the task view and queues the notice. Wait for the save to reach the
        # screen first; the chat view still showing 'Chat 1' before it is not proof the row
        # can be read there.
        self.screen_has(terminal, 'Task #205 saved', 60)
        self.wait_until('task view open', lambda: 'F2 chat' in terminal.screen(), 30)
        # The row is part of the chat transcript, so it waits there when the task view is open.
        # F2 toggles, so press it again only while the task view is still showing after a
        # long wait; a second press sent while the first is in flight would toggle back.
        notice = 'Task list 80% full (205/256); start a new mission before it fills'
        deadline = time.monotonic() + 60
        while True:
            if 'F2 chat' in terminal.screen():
                terminal.send(b'\x1bOQ')  # F2: chat view
            try:
                self.wait_until('80% row', lambda: notice in self.flat(terminal), 10)
                break
            except AssertionError:
                if time.monotonic() > deadline:
                    raise
        self.assertIn(notice, self.flat(terminal))
        self.quit(terminal)


if __name__ == '__main__':
    unittest.main()
