"""Exercise pushes against temporary local Git repositories, without GitHub."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'push-private-github.sh'


class GitHubPushTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.environment = dict(os.environ, GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.invalid',
                                GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.invalid',
                                GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        self.remote = self.root / 'remote.git'
        self.checkout = self.root / 'checkout'
        self.run_git('init', '--bare', '--initial-branch=main', str(self.remote))
        self.run_git('init', '--initial-branch=main', str(self.checkout))
        self.run_git('-C', str(self.checkout), 'remote', 'add', 'origin', 'https://github.com/example/project.git')
        fake = self.root / 'bin'
        fake.mkdir()
        gh = fake / 'gh'
        gh.write_text('#!/bin/sh\ncase "$*" in\n  "api user --jq .login") echo example;;\n  "api repos/example/project --jq .private") echo true;;\n  *) exit 1;;\nesac\n')
        gh.chmod(0o755)
        self.environment.update(PATH=str(fake) + os.pathsep + os.environ['PATH'],
            GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0=f'url.{self.remote}.insteadOf',
            GIT_CONFIG_VALUE_0='https://github.com/example/project.git', GIT_TERMINAL_PROMPT='0')

    def tearDown(self):
        self.tmp.cleanup()

    def run_git(self, *args, check=True):
        return subprocess.run(['git', *args], env=self.environment, text=True,
                              capture_output=True, check=check)

    def commit(self, checkout, filename, content):
        (checkout / filename).write_text(content)
        self.run_git('-C', str(checkout), 'add', '--all')
        self.run_git('-C', str(checkout), 'commit', '-m', 'Test change')
        return self.run_git('-C', str(checkout), 'rev-parse', 'HEAD').stdout.strip()

    def push(self):
        return subprocess.run(['bash', str(SCRIPT), 'example/project', str(self.checkout)],
                              env=self.environment, text=True, capture_output=True)

    def remote_head(self):
        return self.run_git('--git-dir', str(self.remote), 'rev-parse', 'main').stdout.strip()

    def test_empty_remote_accepts_first_push(self):
        expected = self.commit(self.checkout, 'app.txt', 'initial')
        result = self.push()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.remote_head(), expected)

    def test_diverged_remote_is_merged_without_losing_either_change(self):
        self.commit(self.checkout, 'app.txt', 'initial')
        self.assertEqual(self.push().returncode, 0)
        other = self.root / 'other'
        self.run_git('clone', str(self.remote), str(other))
        remote_commit = self.commit(other, 'remote.txt', 'remote contribution')
        self.run_git('-C', str(other), 'push', 'origin', 'main')
        local_commit = self.commit(self.checkout, 'local.txt', 'local feature')
        result = self.push()
        self.assertEqual(result.returncode, 0, result.stderr)
        for commit in (remote_commit, local_commit):
            self.run_git('--git-dir', str(self.remote), 'merge-base', '--is-ancestor', commit, 'main')

    def test_independent_identical_snapshots_merge(self):
        self.commit(self.checkout, 'app.txt', 'same source')
        other = self.root / 'other'
        self.run_git('init', '--initial-branch=main', str(other))
        # A second file ensures the independent initial commit has a different ID.
        self.commit(other, 'remote.txt', 'remote contribution')
        remote_commit = self.commit(other, 'app.txt', 'same source')
        self.run_git('-C', str(other), 'push', str(self.remote), 'main')
        result = self.push()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.run_git('--git-dir', str(self.remote), 'merge-base', '--is-ancestor', remote_commit, 'main')

    def test_conflict_stops_push_and_keeps_both_versions_for_review(self):
        self.commit(self.checkout, 'app.txt', 'local source')
        other = self.root / 'other'
        self.run_git('init', '--initial-branch=main', str(other))
        remote_commit = self.commit(other, 'app.txt', 'remote source')
        self.run_git('-C', str(other), 'push', str(self.remote), 'main')
        result = self.push()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.remote_head(), remote_commit)
        self.assertIn('nothing was pushed', result.stderr)
        self.assertIn('<<<<<<<', (self.checkout / 'app.txt').read_text())
        self.assertTrue((self.checkout / '.git' / 'MERGE_HEAD').exists())


if __name__ == '__main__':
    unittest.main()
