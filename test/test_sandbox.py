"""No network, no Dokploy. Run: python3 -m unittest discover -s test"""
import contextlib, io, json, os, subprocess, sys, tempfile, time, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(ROOT, "src"))
import sandbox

LOGIN = {"claudeAiOauth": {"accessToken": "ACCESS", "refreshToken": "REFRESH", "refreshTokenExpiresAt": 9, "expiresAt": 1,
                           "scopes": ["user:inference"], "accountUuid": "ACCOUNT"}, "mcpOAuth": {"x": "OTHER"}}
OK = types.SimpleNamespace(returncode=0, stdout="", stderr="")


def alive(pid):
    with contextlib.suppress(OSError), open(f"/proc/{pid}/stat") as f:
        return f.read().split()[2] != "Z"
    return False


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        env = {"PATH": os.environ["PATH"], "HOME": self.tmp, "CLAUDE_CONFIG_DIR": self.tmp}
        for p in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sandbox, "HOME", self.tmp),
                  mock.patch.object(sandbox, "SSH_DIR", f"{self.tmp}/.ssh"),
                  mock.patch.object(sandbox, "CONFIG", f"{self.tmp}/config"),
                  mock.patch.object(sandbox, "STATE", f"{self.tmp}/state"), mock.patch("sys.stderr", io.StringIO())):
            p.start()
            self.addCleanup(p.stop)
        os.makedirs(f"{self.tmp}/config")

    def put(self, name, text, mode=0o600):
        with open(f"{self.tmp}/{name}", "w") as f:
            f.write(text)
        os.chmod(f"{self.tmp}/{name}", mode)

    def box(self, **st):
        b = sandbox.Box("demo")
        os.makedirs(b.dir)
        b.save(sandboxId="s", serverId="v", serverSsh="me@server", container="c", **st)
        return b


class Login(Base):
    def test_only_the_access_token_leaves(self):
        self.put(".credentials.json", json.dumps(LOGIN))
        self.assertEqual(sandbox.claude_token("host"), {"accessToken": "ACCESS", "expiresAt": 1, "scopes": ["user:inference"]})

    def test_half_written_file_sends_nothing(self):
        self.put(".credentials.json", '{"claudeAiOauth": {"acc')
        self.assertIsNone(sandbox.claude_token("host"))

    def test_setup_token_from_file_or_environment(self):
        self.assertIsNone(sandbox.claude_token("token"))
        self.put("config/claude-token", "FILE\n")
        self.assertEqual(sandbox.claude_token("token")["accessToken"], "FILE")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "ENV"}):
            self.assertEqual(sandbox.claude_token("token")["accessToken"], "ENV")

    def test_secret_file_others_can_read_is_refused(self):
        self.put("config/claude-token", "FILE", 0o644)
        with self.assertRaises(SystemExit):
            sandbox.claude_token("token")

    def test_token_is_never_an_argument(self):
        with mock.patch.object(sandbox, "run", return_value=OK) as run:
            self.box().send_login({"accessToken": "ACCESS"})
        self.assertNotIn("ACCESS", " ".join(run.call_args.args[0]))
        self.assertIn("ACCESS", run.call_args.kwargs["input"])

    def test_nothing_is_sent_by_default(self):
        with mock.patch.object(sandbox, "run") as run:
            self.box().claude_login(sandbox.DEFAULTS["claudeLogin"])
        run.assert_not_called()


class Life(Base):
    def test_remove_never_signs_out_and_leaves_nothing(self):
        b = self.box(claude="host")
        with mock.patch.object(sandbox, "run", return_value=OK) as run, mock.patch.object(sandbox, "api", return_value=[]):
            b.remove({})
        self.assertNotIn("logout", str(run.call_args_list))
        self.assertFalse(os.path.exists(b.dir))

    def test_remove_keeps_notes_while_dokploy_lists_the_sandbox(self):
        b = self.box()
        with mock.patch.object(sandbox, "api", return_value=[{"sandboxId": "s"}]), self.assertRaises(SystemExit):
            b.remove({})
        self.assertTrue(os.path.exists(b.file))

    def test_a_new_keeper_replaces_the_old_one_and_remove_stops_it(self):
        b = self.box(deadline=9e12)
        code = f"import sys; sys.path.insert(0, {ROOT + '/src'!r}); import sandbox; sandbox.STATE = {self.tmp + '/state'!r}; sandbox.Box('demo').keep()"
        def start():
            b.start_keeper([sys.executable, "-c", code, "demo"])
            for _ in range(100):
                time.sleep(0.1)
                with contextlib.suppress(OSError, ValueError), open(f"{b.dir}/keeper.pid") as f:
                    pid = int(f.read())
                    if pid not in seen:
                        seen.append(pid)
                        return
        seen = []
        start(), start()
        self.assertEqual([alive(p) for p in seen], [False, True])
        with mock.patch.object(sandbox, "api", return_value=[]):
            b.remove({})
        self.assertEqual([alive(p) for p in seen], [False, False])

    def test_known_hosts_changes_only_its_own_line(self):
        os.makedirs(f"{self.tmp}/.ssh")
        self.put(".ssh/known_hosts", "other ssh-ed25519 AAA")
        b = self.box()
        with open(f"{b.dir}/known_hosts", "w") as f:
            f.write(f"{b.host} ssh-ed25519 BBB\n")
        b.known_hosts(add=True)
        b.known_hosts(add=True)
        self.assertEqual(open(f"{self.tmp}/.ssh/known_hosts").read(), f"other ssh-ed25519 AAA\n{b.host} ssh-ed25519 BBB\n")
        b.known_hosts(add=False)
        self.assertEqual(open(f"{self.tmp}/.ssh/known_hosts").read(), "other ssh-ed25519 AAA\n")

    def test_repo_copy(self):
        """Runs the real git commands, with a local shell in place of the sandbox."""
        def git(*a, cwd):
            return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
        src, there = f"{self.tmp}/My Repo", f"{self.tmp}/there"
        os.makedirs(src), os.makedirs(there)
        git("init", "-q", "-b", "main", cwd=src)
        git("config", "user.name", "A B", cwd=src), git("config", "user.email", "a@b.c", cwd=src)
        for n in "12":
            self.put("My Repo/f", n)
            git("add", ".", cwd=src), git("commit", "-qm", n, cwd=src)
        shallow = f"{self.tmp}/shallow"
        git("clone", "-q", "--depth", "1", f"file://{src}", shallow, cwd=self.tmp)
        b = self.box()
        b.sh = lambda command, **kw: sandbox.run(["sh", "-c", command], env={**os.environ, "HOME": there},
                                                 **{k: v for k, v in kw.items()})
        for repo, folder, commits in ((src, "My-Repo", "2"), (shallow, "shallow", "1")):
            sha = git("rev-parse", "HEAD", cwd=repo)
            self.assertEqual(b.send_repo(repo, sha, "feature/x"), f"/home/node/{folder}")
            got = f"{there}/{folder}"
            self.assertEqual(git("rev-parse", "HEAD", cwd=got), sha)
            self.assertEqual(git("branch", "--show-current", cwd=got), "feature/x")
            self.assertEqual(git("status", "--porcelain", cwd=got), "")
            self.assertEqual(git("rev-list", "--count", "HEAD", cwd=got), commits)
            self.assertEqual(git("remote", cwd=got), "")


class Files(unittest.TestCase):
    def test_recipe_is_up_to_date(self):
        subprocess.run([sys.executable, f"{ROOT}/scripts/build-recipe", "--check"], check=True)

    def test_recipe_command_runs_under_sh(self):
        """The packed command survives shell quoting and fails with a readable message without settings."""
        with open(f"{ROOT}/recipes/dokploy-sandbox.json") as f:
            command = json.load(f)["create"]
        r = subprocess.run(["sh", "-c", command], capture_output=True, text=True, env={
            "PATH": os.environ["PATH"], "HOME": tempfile.mkdtemp(), "ORCA_RECIPE_RESULT_SCHEMA_VERSION": "2"})
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("set dokployUrl, serverId, serverSsh in", r.stderr)


if __name__ == "__main__":
    unittest.main()
