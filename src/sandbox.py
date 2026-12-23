"""Shared by the recipe and the scripts: one Dokploy sandbox, reached over SSH without an open port.

Every connection is `ssh <server> docker exec -i <container> sshd -i`. Python 3.9+, no dependencies.
"""
import contextlib, fcntl, json, os, pwd, re, shlex, shutil, signal, stat, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request

HOME = os.path.expanduser("~")
SSH_DIR = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".ssh")  # ssh ignores $HOME
CONFIG = os.path.join(HOME, ".config/orca-dokploy-sandbox")
STATE = os.path.join(HOME, ".local/state/orca-dokploy-sandbox")
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15"]
DEFAULTS = {"dokployUrl": "", "serverId": "", "serverSsh": "", "image": "orca-sandbox:latest", "cpu": 1,
            "memoryMb": 2560, "hours": 24, "claudeLogin": "none"}
# The only fields of a Claude login that may leave this computer. The refresh token is not among them:
# two holders of one refresh token get the login revoked everywhere.
TOKEN_FIELDS = ("accessToken", "expiresAt", "scopes", "subscriptionType", "subscriptionTypeSource", "rateLimitTier")


def log(text):
    print(text, file=sys.stderr, flush=True)


def run(cmd, check=True, **kw):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, **kw)
    if check and r.returncode:
        sys.exit(f"{cmd[0]} failed ({r.returncode}): {(r.stderr or r.stdout).strip()[-800:]}")
    return r


def secret(env, filename):
    """A secret from the environment, or from a file in CONFIG that only the user can read."""
    if os.environ.get(env):
        return os.environ[env]
    path = os.path.join(CONFIG, filename)
    try:
        if stat.S_IMODE(os.stat(path).st_mode) & 0o077:
            sys.exit(f"{path} can be read by others. Run: chmod 600 {path}")
        with open(path) as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def config():
    c = dict(DEFAULTS)
    path = os.path.join(CONFIG, "config.json")
    try:
        with open(path) as f:
            given = json.load(f)
    except FileNotFoundError:
        given = {}
    except ValueError as e:
        sys.exit(f"{path} is not valid JSON: {e}")
    unknown = sorted(set(given) - set(DEFAULTS))
    if unknown:
        sys.exit(f"{path}: unknown setting {', '.join(unknown)}")
    c.update(given)
    missing = [k for k in ("dokployUrl", "serverId", "serverSsh") if not c[k]]
    if missing:
        sys.exit(f"set {', '.join(missing)} in {path}")
    if c["claudeLogin"] not in ("none", "host", "token"):
        sys.exit(f"{path}: claudeLogin is none, host or token")
    return c


def api(c, proc, body=None, query=None):
    key = secret("DOKPLOY_API_KEY", "dokploy-api-key")
    if not key:
        sys.exit(f"put a Dokploy API key in {CONFIG}/dokploy-api-key (chmod 600)")
    url = f"{c['dokployUrl'].rstrip('/')}/api/{proc}" + ("?" + urllib.parse.urlencode(query) if query else "")
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                 headers={"x-api-key": key, "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=300) as f:
            return json.loads(f.read() or b"null")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        sys.exit(f"Dokploy {proc} failed with {e.code}: {e.read().decode(errors='replace')[:300]}")
    except urllib.error.URLError as e:
        sys.exit(f"cannot reach Dokploy at {c['dokployUrl']}: {e.reason}")


class Box:
    """One sandbox and what this computer remembers about it. Holds no secret except its own SSH key."""

    def __init__(self, name):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name):
            sys.exit("name: lowercase letters, digits and dashes only")
        self.name, self.dir, self.host = name, os.path.join(STATE, name), f"orca-sandbox-{name}"
        self.file = os.path.join(self.dir, "state.json")
        self.st = {}

    def load(self):
        try:
            with open(self.file) as f:
                self.st = json.load(f)
        except FileNotFoundError:
            sys.exit(f"no sandbox named {self.name} in {STATE}")
        return self

    def save(self, **more):
        self.st.update(more)
        with open(self.file + ".new", "w") as f:
            json.dump(self.st, f, indent=1)
        os.replace(self.file + ".new", self.file)

    def ssh(self, *options):
        return ["ssh", "-F", os.path.join(self.dir, "ssh_config"), *options, self.host]

    def sh(self, command, **kw):
        return run([*self.ssh(), command], **kw)

    def proxy(self):
        """How SSH reaches the sandbox. -u: the container's own user is root, and work must not run as root."""
        return " ".join([*SSH, self.st["serverSsh"], "docker", "exec", "-i", "-u", "1000:1000", self.st["container"],
                         "/usr/sbin/sshd", "-i", "-f", "/etc/ssh/sshd_config_orca"])

    def create(self, c):
        if os.path.exists(self.dir):
            sys.exit(f"{self.name} already exists")
        server = c["serverSsh"]
        r = run([*SSH, server, f"docker image inspect {shlex.quote(c['image'])}"], check=False)
        if r.returncode:
            sys.exit(f"cannot use the image {c['image']} on {server}: {r.stderr.strip()[-300:]}\n"
                     "If it is missing, build it with scripts/build-image from the plugin's repository.")
        os.makedirs(self.dir, mode=0o700)
        os.chmod(self.dir, 0o700)
        # The idle limit equals the lifetime: Dokploy counts only its own API calls as activity, so a
        # sandbox used over SSH would otherwise be deleted in the middle of the work.
        ms = int(min(float(c["hours"]), 24) * 3600_000)
        self.save(serverId=c["serverId"], serverSsh=server)
        sb = api(c, "sandbox.create", {"name": self.host[:60], "image": c["image"], "serverId": c["serverId"],
                                       "cpu": c["cpu"], "memoryMb": c["memoryMb"], "pidsLimit": 2048, "timeoutMs": ms,
                                       "maxLifetimeMs": ms, "networkMode": "internet", "workdir": "/home/node"})
        if not sb:
            sys.exit("this Dokploy has no sandbox API: update Dokploy")
        self.save(sandboxId=sb["sandboxId"], container=f"dokploy-sandbox-{sb['sandboxId']}",
                  deadline=time.time() + ms / 1000)
        log(f"sandbox created; Dokploy deletes it in {ms / 3600_000:g} hours")

        key = os.path.join(self.dir, "id")
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", self.host, "-f", key])
        os.chmod(key, 0o600)
        with open(key + ".pub") as f:
            public = f.read()
        inside = ("umask 077; mkdir -p ~/.orca-ssh; cat > ~/.orca-ssh/authorized_keys; ssh-keygen -q -t ed25519 "
                  "-N \"\" -f ~/.orca-ssh/host_ed25519; cat ~/.orca-ssh/host_ed25519.pub")
        # The sandbox's host key comes through docker exec, so nothing unverified is ever trusted.
        host = run([*SSH, server, f"docker exec -i -u 1000:1000 {self.st['container']} sh -c {shlex.quote(inside)}"],
                   input=public).stdout.split()
        with open(os.path.join(self.dir, "known_hosts"), "w") as f:
            f.write(f"{self.host} {host[0]} {host[1]}\n")
        with open(os.path.join(self.dir, "ssh_config"), "w") as f:
            f.write(f"Host {self.host}\n  HostName {self.host}\n  User node\n  IdentityFile {key}\n  IdentitiesOnly yes\n"
                    f"  BatchMode yes\n  UserKnownHostsFile {self.dir}/known_hosts\n  StrictHostKeyChecking yes\n"
                    f"  ServerAliveInterval 15\n  ProxyCommand {self.proxy()}\n")
        self.sh("true")
        log("SSH works")

    def known_hosts(self, add):
        """Orca's own SSH reads the user's known_hosts, so the pinned key goes there while the sandbox lives."""
        path = os.path.join(SSH_DIR, "known_hosts")
        os.makedirs(SSH_DIR, mode=0o700, exist_ok=True)
        with open(path, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            lines = [x for x in f.read().splitlines(True) if not x.startswith(self.host + " ")]
            if add:
                if lines and not lines[-1].endswith("\n"):
                    lines[-1] += "\n"
                with open(os.path.join(self.dir, "known_hosts")) as k:
                    lines.append(k.read())
            f.seek(0)
            f.truncate()
            f.write("".join(lines))

    def send_repo(self, repo, commit, branch):
        """Copy one commit with its history to ~/<repo>, checked out as `branch`.

        The copy has no remote: the sandbox holds no Git login, so it could not push, and Orca reports a
        remote it cannot push to as a failure. Finished work is fetched from this computer instead.
        """
        git = ["git", "-C", repo]
        sha = run([*git, "rev-parse", "--verify", f"{commit}^{{commit}}"]).stdout.strip()
        common = run([*git, "rev-parse", "--path-format=absolute", "--git-common-dir"]).stdout.strip()
        folder = os.path.basename(os.path.dirname(common) if common.endswith("/.git") else common)
        folder = re.sub(r"[^A-Za-z0-9._-]", "-", re.sub(r"\.git$", "", folder)).lstrip(".-") or "repo"
        shallow = os.path.join(common, "shallow")
        cuts = open(shallow).read() if os.path.exists(shallow) else ""
        who = [run([*git, "config", k], check=False).stdout.strip() for k in ("user.name", "user.email")]
        q = shlex.quote
        receive = [f"set -e; rm -rf ~/{folder}; git init -q ~/{folder}; cd ~/{folder}",
                   f"printf %s {q(cuts)} > .git/shallow; [ -s .git/shallow ] || rm .git/shallow",
                   "git index-pack --stdin > /dev/null", f"git checkout -q -B {q(branch)} {sha}"]
        receive += [f"git config {k} {q(v)}" for k, v in zip(("user.name", "user.email"), who) if v]
        for attempt in (1, 2, 3):  # a dropped network breaks the stream; starting over is safe
            pack = subprocess.Popen([*git, "pack-objects", "--revs", "--stdout", "-q"], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE)
            pack.stdin.write(sha.encode() + b"\n")
            pack.stdin.close()
            r = self.sh("; ".join(receive), check=False, stdin=pack.stdout)
            pack.stdout.close()
            if pack.wait() == 0 and r.returncode == 0:
                log(f"copied {folder} at {sha[:9]}")
                return f"/home/node/{folder}"
            log(f"copy attempt {attempt} failed: {r.stderr.strip()[-300:]}")
        sys.exit("could not copy the repository")

    def send_login(self, cred):
        """Token on stdin, never in an argument. The rename keeps a reader from seeing half a file."""
        return self.sh("umask 077; mkdir -p ~/.claude && cat > ~/.claude/.credentials.json.new && "
                       "mv ~/.claude/.credentials.json.new ~/.claude/.credentials.json",
                       check=False, input=json.dumps({"claudeAiOauth": cred})).returncode == 0

    def claude_login(self, kind):
        if kind == "none":
            return
        cred = claude_token(kind)
        if not cred:
            sys.exit("no Claude login found on this computer" if kind == "host" else
                     f"put a token from `claude setup-token` in {CONFIG}/claude-token (chmod 600)")
        if not self.send_login(cred):
            sys.exit("could not send the Claude login")
        self.claude_config({"hasCompletedOnboarding": True})
        self.save(claude=kind)
        log("Claude login sent" + (", and a background process sends each newer one" if kind == "host" else ""))

    def claude_config(self, main, settings=None):
        """Merge into Claude Code's own files in the sandbox, so its first-run screens do not stop the work."""
        js = ("const fs=require(\"fs\"),h=require(\"os\").homedir();const put=(f,o)=>{let c={};"
              "try{c=JSON.parse(fs.readFileSync(f,\"utf8\"))}catch{};fs.writeFileSync(f,JSON.stringify({...c,...o},null,2),"
              "{mode:0o600})};fs.mkdirSync(h+\"/.claude\",{recursive:true,mode:0o700});"
              f"put(h+\"/.claude.json\",{json.dumps(main)});put(h+\"/.claude/settings.json\",{json.dumps(settings or {})})")
        self.sh("node -", input=js)

    def keep(self):
        """Background loop: send each new access token, hold the tunnel if there is one. Logs no token."""
        sent = tunnel = None
        with open(os.path.join(self.dir, "keeper.pid"), "w") as f:
            f.write(str(os.getpid()))
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            while os.path.exists(self.file) and time.time() < self.load().st["deadline"]:
                port = self.st.get("port")
                if port and (tunnel is None or tunnel.poll() is not None):
                    tunnel = subprocess.Popen(self.ssh("-N", "-o", "ExitOnForwardFailure=yes",
                                                       "-L", f"127.0.0.1:{port}:127.0.0.1:{port}"))
                cred = claude_token("host") if self.st.get("claude") == "host" else None
                if cred and cred != sent:
                    if self.send_login(cred):
                        sent = cred
                        log(time.strftime("%F %T") + " sent the current Claude access token")
                    else:
                        log(time.strftime("%F %T") + " sandbox not reachable, trying again")
                time.sleep(5)
        finally:
            if tunnel:
                tunnel.terminate()
                tunnel.wait()

    def start_keeper(self, command):
        """`command` runs keep() for this sandbox, in place of the one that runs now."""
        self.stop_keeper()
        with open(os.path.join(self.dir, "keeper.log"), "a") as out:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True, cwd="/")

    def stop_keeper(self):
        with contextlib.suppress(OSError, ValueError):  # not running
            with open(os.path.join(self.dir, "keeper.pid")) as f:
                pid = int(f.read())
            for _ in range(50):  # it closes the tunnel first; the check keeps a reused pid safe
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    if self.name.encode() not in f.read().split(b"\0"):
                        return
                os.kill(pid, signal.SIGTERM)
                time.sleep(0.2)

    def remove(self, c):
        """Delete the sandbox with everything in it. Never signs Claude out: that could revoke this computer's login."""
        self.known_hosts(add=False)
        if self.st.get("sandboxId"):
            api(c, "sandbox.remove", {"sandboxId": self.st["sandboxId"]})
            left = api(c, "sandbox.list", query={"serverId": self.st["serverId"]}) or []
            if any(s["sandboxId"] == self.st["sandboxId"] for s in left):
                sys.exit(f"Dokploy still lists the sandbox; what this computer knows about it stays in {self.dir}")
        self.stop_keeper()
        shutil.rmtree(self.dir, ignore_errors=True)


def claude_token(kind):
    """The login to send, in the shape Claude Code reads, or None. Never holds a refresh token."""
    if kind == "token":
        token = secret("CLAUDE_CODE_OAUTH_TOKEN", "claude-token")
        year = int((time.time() + 365 * 86400) * 1000)
        return {"accessToken": token, "expiresAt": year, "scopes": ["user:inference"]} if token else None
    folder = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
    try:
        with open(os.path.join(folder, ".credentials.json")) as f:
            full = json.load(f).get("claudeAiOauth") or {}
    except (OSError, ValueError):
        return None  # missing, or caught in the middle of a rewrite
    return {k: full[k] for k in TOKEN_FIELDS if k in full} if full.get("accessToken") else None
