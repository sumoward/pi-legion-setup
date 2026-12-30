"""Launch a fresh Pi Free Mode session with only the selected Legion backend reachable."""
import argparse
from collections import deque
import fcntl
import fnmatch
import http.client
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import shutil
from socketserver import ThreadingUnixStreamServer
import stat
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
PROFILES = {"basalt": (8080, "qwen4"), "ollama": (11434, "qwen3.5:9b")}
PROFILE_UNAVAILABLE = 69
TRANSIENT_TRANSPORT = 75
VERIFY_FAILED = 65
ROLE_STOPPED = 76
BACKEND_OVERLOADED = 77
TURN_BUDGET = 78
ROLE_LIMITS = {"lead": (6, 12, 240), "worker1": (16, 40, 900), "worker2": (8, 20, 480)}
TEST_TIMEOUT = 600
BASALT_WAKE_TIMEOUT_SEC = 60


class RoleBudget:
    def __init__(self, role, directory):
        self.turn_limit, self.tools, self.seconds = ROLE_LIMITS[role]
        self.directory = directory
        self.turns = 0
        self.reason = None
        self.lock = threading.Lock()

    @property
    def exhausted(self):
        return self.reason == "turn ceiling"

    def marked(self, name):
        try:
            return stat.S_ISREG((self.directory / name).lstat().st_mode)
        except FileNotFoundError:
            return False

    def permit_turn(self):
        with self.lock:
            if self.stopped():
                return False
            if not self.marked("ready"):
                self.reason = "role guard did not load"
            elif self.turns >= self.turn_limit:
                self.reason = "turn ceiling"
            else:
                self.turns += 1
                return True
            return False

    def stopped(self):
        return self.reason or ("tool ceiling, repeated failure or no progress" if self.marked("stopped") else None)

    def refund_turn(self):
        with self.lock:
            self.turns -= 1
            if self.reason == "turn ceiling":
                self.reason = None


class LocalRelay(ThreadingUnixStreamServer):
    daemon_threads = True


INSIDE = r"""
set -eu
port=$1
shift
if [ "$port" -ne 0 ]; then
    /usr/bin/socat "TCP4-LISTEN:$port,bind=127.0.0.1,reuseaddr,fork" UNIX-CONNECT:/bridge/backend.sock &
fi
/usr/bin/python3 - "$port" <<'PY'
import errno, socket, sys, time
if {name for _, name in socket.if_nameindex()} != {"lo"}:
    sys.exit("Free Mode refused: found an interface other than isolated loopback")
try:
    with socket.create_connection(("192.0.2.1", 443), timeout=1):
        sys.exit("Free Mode refused: non-loopback connection succeeded")
except OSError as error:
    if error.errno != errno.ENETUNREACH:
        sys.exit("Free Mode refused: could not prove there is no external route")
if port := int(sys.argv[1]):
    for attempt in range(20):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                break
        except OSError:
            time.sleep(0.1)
    else:
        sys.exit("Free Mode refused: the selected loopback bridge did not start")
print("Free Mode: isolated loopback only; external route denied", file=sys.stderr)
PY
exec "$@"
"""


def target(profile):
    if profile == "strata":
        pin = json.loads((ROOT / "config/strata-trial.json").read_text(encoding="utf-8"))
        return 8081, pin["model"]
    return PROFILES[profile]


def select_model(profile):
    port, model = target(profile)
    if profile == "strata":
        models = [{"id": model, "name": "Flash-Next IQ3_XXS (Strata trial)", "input": ["text"],
                   "contextWindow": 131072, "maxTokens": 8192,
                   "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}]
        compat = {"supportsDeveloperRole": False, "supportsReasoningEffort": False}
    else:
        templates = json.loads((ROOT / "config/models.basalt.example.json").read_text(encoding="utf-8"))
        provider = templates["providers"][profile]
        models = [entry for entry in provider["models"] if entry["id"] == model]
        compat = provider["compat"]
        if len(models) != 1:
            raise ValueError("selected model missing from repository config")
    if profile == "ollama":
        models[0].update(contextWindow=32768, maxTokens=8192)
    # The only credential is a local protocol placeholder, never a copied auth entry.
    provider = {"baseUrl": f"http://127.0.0.1:{port}/v1", "api": "openai-completions",
                "apiKey": profile, "compat": compat, "models": models}
    return {"providers": {profile: provider}}


def profile_json(port, path, timeout=3):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"{path} returned HTTP {response.status}")
        payload = json.loads(response.read(2**20))
        if not isinstance(payload, dict):
            raise ValueError(f"{path} must return a JSON object")
        return payload
    finally:
        conn.close()


def wake_basalt(port, model, timeout):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("POST", "/v1/chat/completions", json.dumps({
            "model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1,
        }), {"Content-Type": "application/json"})
        conn.getresponse().close()
    finally:
        conn.close()


def basalt_model_matches(rows, model):
    return isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) and rows[0].get("id") == model


def wait_for_basalt(port, model):
    deadline = time.monotonic() + BASALT_WAKE_TIMEOUT_SEC
    try:
        wake_basalt(port, model, timeout=BASALT_WAKE_TIMEOUT_SEC)
    except (OSError, http.client.HTTPException, ValueError):
        pass
    first_probe = True
    while (remaining := deadline - time.monotonic()) > 0 or first_probe:
        first_probe = False
        timeout = min(3, max(1, remaining)) if remaining > 0 else 3
        try:
            if profile_json(port, "/health", timeout=timeout).get("loaded") is True:
                return basalt_model_matches(profile_json(port, "/v1/models", timeout=timeout).get("data"), model)
        except (OSError, http.client.HTTPException, ValueError):
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.25, remaining))
    return False


def verify_profile(profile):
    port, model = PROFILES[profile]
    if profile == "basalt":
        rows = profile_json(port, "/v1/models").get("data")
        loaded = profile_json(port, "/health").get("loaded")
        ready = basalt_model_matches(rows, model) and (
            loaded is True or (loaded is False and wait_for_basalt(port, model)))
    else:
        rows = profile_json(port, "/api/ps").get("models")
        ready = isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
        if ready:
            vram = rows[0].get("size_vram")
            ready = rows[0].get("name") == model and type(vram) is int and vram > 0
    if not ready:
        raise ValueError(f"expected only resident {profile}/{model}")


def relay(port, model, connection_refused=None, connected=None, *, basalt=False, budget=None, rate_limited=None):
    headers = {"Content-Type": "application/json"}
    if basalt:
        headers.update({"X-Session-Affinity": uuid4().hex, "X-Session-Conversations": "1"})

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *_):
            pass

        def deny(self, budget):
            # Never 429: a client would take that for throttling and retry.
            body = json.dumps({"error": {
                "type": "turn_budget_exhausted" if budget.exhausted else "role_stopped",
                "message": f"Role stopped: {budget.stopped()}. Do not retry.",
            }}).encode()
            try:
                self.send_response(403)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass  # the client has already gone; the stop is recorded

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 32 * 1024**2 or "Transfer-Encoding" in self.headers:
                    raise ValueError
                body = self.rfile.read(length)
                if self.path != "/v1/chat/completions":
                    self.send_error(404)
                    return
                payload = json.loads(body)
                if not isinstance(payload, dict) or payload.get("model") != model:
                    raise ValueError
            except (ValueError, OSError):
                self.send_error(400)
                return
            if budget is not None and not budget.permit_turn():
                self.deny(budget)
                return
            upstream = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
            try:
                try:
                    upstream.connect()
                except ConnectionRefusedError:
                    if connection_refused is not None:
                        connection_refused.set()
                    raise
                if connected is not None:
                    connected.set()
                upstream.request("POST", "/v1/chat/completions", json.dumps(payload), headers)
                response = upstream.getresponse()
            except (OSError, http.client.HTTPException):
                if rate_limited is not None:
                    rate_limited.clear()
                upstream.close()
                self.send_error(502)
                return
            try:
                if rate_limited is not None:
                    if response.status == 429:
                        if budget is not None:
                            budget.refund_turn()
                        rate_limited.set()
                    else:
                        rate_limited.clear()
                if 300 <= response.status < 400:
                    self.send_error(502)
                    return
                self.send_response(response.status)
                self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
                self.end_headers()
                while chunk := response.read1(65536):
                    self.wfile.write(chunk)
            except (OSError, http.client.HTTPException):
                pass
            finally:
                upstream.close()

    return Handler


# Deny-read classifier mirrored from swarm-history/sandbox_policy.py
# (DENY_DIR_NAMES / DENY_BASENAME_GLOBS / _TEMPLATE_SUFFIXES). The installed
# launcher cannot rely on importing that module, so the constants live here
# too; tests/test_pi_local.py checks parity against the policy when present.
# ".config/gcloud" is the one policy entry omitted: this scan matches single names.
_DENY_DIR_NAMES = frozenset({
    ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker",
    "keyrings", ".password-store",
})
_DENY_BASENAME_GLOBS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*",
    "credentials*", "*secret*", "*.netrc", ".netrc", ".npmrc", ".pypirc",
    "auth.json", "cookies.sqlite", "login data", "*.kdbx",
    "*_token", "*_token.*", "token.json", ".git-credentials",
)
_ENV_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")


# Below the top level, broad name patterns would blank ordinary source files
# (secret_scan.py), and dependency trees ship public certificates.
_BROAD_GLOBS = frozenset({"credentials*", "*secret*", "*_token", "*_token.*"})
_SOURCE_SUFFIXES = frozenset({
    ".c", ".cc", ".cpp", ".cs", ".css", ".go", ".h", ".html", ".java", ".js", ".jsx", ".kt", ".lua",
    ".md", ".mjs", ".php", ".ps1", ".py", ".rb", ".rs", ".sh", ".sql", ".svg", ".swift", ".ts", ".tsx",
})
_UNSCANNED_DIRS = frozenset({".git", ".tox", ".venv", "__pycache__", "node_modules", "site-packages", "venv"})


def _is_denied_nested(name):
    if not _is_denied_name(name):
        return False
    lowered = name.lower()
    if Path(lowered).suffix not in _SOURCE_SUFFIXES or lowered in _DENY_DIR_NAMES:
        return True
    return any(fnmatch.fnmatchcase(lowered, glob) for glob in _DENY_BASENAME_GLOBS if glob not in _BROAD_GLOBS)


def _is_denied_name(name):
    """Case-insensitive parity with sandbox_policy.is_denied_read's basename
    and directory-name checks (env templates like .env.dist are allowed)."""
    lowered = name.lower()
    if lowered in _DENY_DIR_NAMES:
        return True
    if lowered.startswith(".env") and lowered.endswith(_ENV_TEMPLATE_SUFFIXES):
        return False
    return any(fnmatch.fnmatchcase(lowered, glob) for glob in _DENY_BASENAME_GLOBS)


# Sandbox mount layout from sandbox(), for resolving denied symlinks the
# way the sandbox itself will: the worktree is bound at /workspace, /tmp
# and /home/pi are fresh, and only the listed roots exist. Children of
# the fresh mounts are enumerated; /usr, /lib and /lib64 are host-backed.
_SANDBOX_ROOTS = frozenset({
    "workspace", "usr", "bin", "lib", "lib64", "etc", "tmp", "home",
    "pi-package", "pi-node", "bridge", "proc", "dev",
})
_SANDBOX_CHILDREN = {
    ("tmp",): frozenset(),
    ("home",): frozenset({"pi"}),
    ("home", "pi"): frozenset({"agent", "role.txt", "role-limits.mjs"}),
    ("home", "pi", "agent"): frozenset({"models.json"}),
    ("etc",): frozenset({"ld.so.cache"}),
    ("pi-node",): frozenset({"node"}),
    ("bridge",): frozenset({"backend.sock"}),
}
_SANDBOX_FILES = frozenset({
    ("etc", "ld.so.cache"), ("pi-node", "node"), ("bridge", "backend.sock"),
    ("home", "pi", "role.txt"), ("home", "pi", "role-limits.mjs"),
    ("home", "pi", "agent", "models.json"),
})


def _sandbox_link_parts(workspace, entry):
    """Resolve a denied top-level symlink against the sandbox mount layout.

    Returns the workspace-relative path parts the link reaches inside the
    sandbox, or None when it does not confidently reach a workspace path.

    Host resolution is the wrong test: an absolute link storing the host
    worktree path (``.docker -> /tmp/my-worktree/build/docker``) resolves
    inside the workspace on the host, but inside the sandbox that path is
    unmounted -- the worktree sits at /workspace and /tmp is fresh -- so
    the link dangles and masking /workspace/build/docker would only hide
    an allowed directory from direct reads. Relative links and links
    written for the sandbox view (``/workspace/...``) do reach their
    target, as do chains through workspace links, so those destinations
    are masked. Anything leaving the modelled mounts is treated as
    dangling: masking on a guess hides allowed files, while an unmasked
    target that is directly readable anyway leaks nothing extra.
    """
    current = []  # resolved sandbox-absolute prefix, as path parts
    pending = deque(["workspace", entry.name])
    follows = 0
    while pending:
        part = pending.popleft()
        if part in ("", "."):
            continue
        if part == "..":
            if current:
                current.pop()
            continue
        parent = tuple(current)
        current.append(part)
        if not parent:
            if part not in _SANDBOX_ROOTS:
                return None
            if part == "bin":  # sandbox() symlinks /bin to usr/bin
                current = ["usr", "bin"]
            continue
        if current[0] == "workspace":
            host = workspace.joinpath(*current[1:])
        elif current[0] in ("usr", "lib", "lib64"):
            host = Path("/", *current)
        else:
            known = _SANDBOX_CHILDREN.get(parent)
            if known is None or part not in known:
                return None  # fresh or unmodelled mount: path dangles
            if pending and tuple(current) in _SANDBOX_FILES:
                return None  # a file cannot be traversed, even via ".."
            continue
        try:
            mode = host.lstat().st_mode
        except OSError:
            return None  # missing component: dangling, ".." cannot revive it
        if stat.S_ISLNK(mode):
            follows += 1
            if follows > 40:  # kernel symlink limit; ELOOP reads nothing
                return None
            try:
                target = os.readlink(host)
            except OSError:
                return None
            current.pop()
            if os.path.isabs(target):
                current = []
            pending.extendleft(reversed(target.split("/")))
        elif pending and not stat.S_ISDIR(mode):
            return None  # a file cannot be traversed, even via ".."
    if len(current) < 2 or current[0] != "workspace":
        return None  # workspace itself or outside it: nothing to mask
    return current[1:]


def _mask_destination(workspace, workspace_resolved, entry):
    """Return (in-sandbox destination, is_dir) to mask for a denied entry,
    or None when no mount is needed or safe.

    Bubblewrap follows destination symlinks while setting up a bind mount,
    so mounting over a symlink either aborts startup (target not mounted in
    the sandbox) or masks whatever unchecked path the link points at. A
    denied symlink is therefore never mounted through: if the link reaches
    a workspace path inside the sandbox (see _sandbox_link_parts), that
    validated destination is masked instead (reading through the link then
    sees the mask); otherwise the link dangles inside the sandbox and
    needs no mask, and its would-be target stays directly readable.
    """
    if not entry.is_symlink():
        return f"/workspace/{entry.name}", entry.is_dir()
    parts = _sandbox_link_parts(workspace, entry)
    if parts is None:
        return None
    resolved = workspace_resolved.joinpath(*parts)
    return "/workspace/" + "/".join(parts), resolved.is_dir()


def workspace_mask_args(workspace, mask_file):
    """Scan the workspace for denied entries; return bubblewrap mask args to
    place after the workspace bind. Nested symlinks are left alone: their
    targets are scanned by name wherever they really are.

    Directories are masked with --tmpfs, files with a read-only bind of
    ``mask_file`` -- a zero-length regular file the caller keeps alive for
    the sandbox's lifetime (launch() puts it in its private temp dir).
    /dev/null cannot serve as the source: bubblewrap mounts binds nodev,
    so opening the masked device fails with EACCES instead of reading as
    an empty file. Returns sorted, deterministic args; an absent or empty
    workspace yields [].
    """
    workspace = Path(workspace)
    if not workspace.exists():
        return []
    try:
        entries = sorted(workspace.iterdir(), key=lambda p: p.name)
    except (OSError, PermissionError):
        return []
    workspace_resolved = workspace.resolve()
    mask_args = []
    seen = set()
    for entry in entries:
        if not _is_denied_name(entry.name):
            continue
        destination = _mask_destination(workspace, workspace_resolved, entry)
        if destination is None or destination[0] in seen:
            continue
        seen.add(destination[0])
        if destination[1]:
            mask_args.extend(["--tmpfs", destination[0]])
        else:
            mask_args.extend(["--ro-bind", str(mask_file), destination[0]])

    def unreadable(error):
        raise ValueError(f"cannot scan the workspace for secrets: {error.filename}") from error

    top = {entry.name for entry in entries if entry.is_dir() and not entry.is_symlink()
           and entry.name not in _UNSCANNED_DIRS and not _is_denied_name(entry.name)}
    for name in sorted(top):
        for directory, folders, files in os.walk(workspace / name, onerror=unreadable):
            base = Path(directory)
            kept = []
            for folder in sorted(folders):
                path = base / folder
                if path.is_symlink() or folder in _UNSCANNED_DIRS:
                    continue
                destination = f"/workspace/{path.relative_to(workspace)}"
                if not _is_denied_nested(folder):
                    kept.append(folder)
                elif destination not in seen:
                    seen.add(destination)
                    mask_args.extend(["--tmpfs", destination])
            folders[:] = kept
            for file in sorted(files):
                path = base / file
                destination = f"/workspace/{path.relative_to(workspace)}"
                if _is_denied_nested(file) and not path.is_symlink() and destination not in seen:
                    seen.add(destination)
                    mask_args.extend(["--ro-bind", str(mask_file), destination])
    return mask_args


def linked_git_mount(workspace):
    gitfile = workspace / ".git"
    if not gitfile.is_file():
        return []
    marker, _, target = gitfile.read_text(encoding="utf-8").rstrip("\r\n").partition(": ")
    admin = Path(target)
    if marker != "gitdir" or admin.parent.name != "worktrees":
        return []
    if not admin.is_absolute():
        raise ValueError("linked worktrees must use absolute Git metadata paths")
    common = admin.parent.parent
    declared = (admin / "commondir").read_text(encoding="utf-8").rstrip("\r\n")
    source = common.resolve()
    if (common.name != ".git" or not common.is_relative_to(Path.home()) or
            not source.is_relative_to(Path.home().resolve()) or common.is_relative_to("/home/pi") or
            (admin / declared).resolve() != source):
        raise ValueError("linked worktree metadata must be in a standard .git directory under WSL home")
    return ["--ro-bind", str(source), str(common)]


def sandbox(bwrap, package, node, workspace, bridge, config, profile, smoke, git_mount=(),
            *, system_prompt=None, lead_strict=False, prompt=None, verify=None, budget=None,
            socat=None, mask_args=()):
    port, model = target(profile)
    pi = ["/pi-node/node", "/pi-package/dist/cli.js", "--no-extensions", "--no-skills",
          "--no-prompt-templates", "--no-themes", "--no-session", "--provider", profile,
          "--model", model, "--models", f"{profile}/{model}"]
    if smoke:
        pi += ["--mode", "json", "Use the bash tool to run printf 'PI_LOCAL_TOOL_OK\\n' and report its result."]
    if system_prompt is not None:
        pi += ["--append-system-prompt", "/home/pi/role.txt"]
    if lead_strict:
        pi += ["--tools", "read,bash,grep,find,ls"]
    if prompt is not None:
        pi += ["--mode", "json", "--print", f"Task instructions:\n{prompt}"]
    if budget:
        pi += ["--extension", "/home/pi/role-limits.mjs"]
    if verify:
        pi = ["/usr/bin/bash", "-c", "if \"$@\"; then exit 0; else exit 65; fi", "verify", *verify]
        port = 0
    return [
        bwrap, "--unshare-all", "--unshare-user", "--disable-userns", "--cap-drop", "ALL", "--new-session",
        "--die-with-parent", "--clearenv", "--proc", "/proc", "--dev", "/dev",
        "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
        *(["--overlay-src", "/usr/bin", "--tmp-overlay", "/usr/bin",
           "--ro-bind", str(socat), "/usr/bin/socat"]
          if socat and str(socat) != "/usr/bin/socat" else []),
        "--ro-bind-try", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64", "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
        "--tmpfs", "/tmp", "--dir", "/home/pi", "--dir", "/home/pi/agent",
        "--ro-bind", str(config), "/home/pi/agent/models.json",
        *(["--ro-bind", str(system_prompt), "/home/pi/role.txt"] if system_prompt else []),
        "--ro-bind", str(package), "/pi-package", "--ro-bind", str(node), "/pi-node/node",
        "--ro-bind", str(bridge), "/bridge",
        *(["--ro-bind", str(Path(__file__).with_name("pi_role_limits.mjs")), "/home/pi/role-limits.mjs",
           "--bind", str(budget.directory), "/limits", "--setenv", "PI_MAX_ROLE_TOOLS", str(budget.tools)]
          if budget else []),
        *git_mount,
        "--ro-bind" if lead_strict else "--bind", str(workspace), "/workspace",
        # Host git later trusts this entry, so a job must not be able to replace it.
        *(["--ro-bind", str(Path(workspace) / ".git"), "/workspace/.git"]
          if not lead_strict and os.path.lexists(Path(workspace) / ".git") else []),
        *mask_args,
        "--chdir", "/workspace",
        "--setenv", "HOME", "/home/pi", "--setenv", "PI_CODING_AGENT_DIR", "/home/pi/agent",
        "--setenv", "PATH", "/pi-node:/usr/bin", "--setenv", "TERM", os.environ.get("TERM", "xterm"),
        "--setenv", "LANG", "C.UTF-8", "--setenv", "PI_OFFLINE", "1",
        "--", "/usr/bin/bash", "-c", INSIDE, "pi-local", str(port), *pi,
    ]


def local_dependencies():
    bwrap = shutil.which("bwrap", path="/usr/bin")
    socat = shutil.which("socat", path="/usr/bin")
    if not socat:
        user_socat = Path.home() / "bin/socat"
        if user_socat.is_file() and os.access(user_socat, os.X_OK):
            socat = str(user_socat)
    node = shutil.which("node")
    package = Path.home() / ".npm-global/lib/node_modules/@earendil-works/pi-coding-agent"
    if not all((bwrap, socat, node)) or not (package / "dist/cli.js").is_file():
        raise ValueError("install WSL bwrap, socat, Node and Pi under ~/.npm-global first")
    return bwrap, Path(node).resolve(), package.resolve(), Path(socat).resolve()


def launch(profile, smoke, *, system_prompt=None, lead_strict=False, prompt=None, verify=None,
           role="worker1", test_only=None):
    port, model = target(profile)
    bwrap, node, package, socat = local_dependencies()
    workspace = Path.cwd()
    resolved = [workspace, node, package]
    if any(p == Path("/mnt") or p.is_relative_to("/mnt") for p in resolved):
        raise ValueError("use native WSL paths for the workspace, Node and Pi")
    if workspace in {Path("/"), Path.home(), Path("/home"), Path("/run"), Path("/tmp")}:
        raise ValueError("run from a dedicated WSL worktree")
    git_mount = linked_git_mount(workspace)
    with tempfile.TemporaryDirectory(prefix="pi-local-", dir="/tmp") as private:
        root = Path(private)
        bridge = root / "bridge"
        bridge.mkdir(mode=0o700)
        sock = bridge / "backend.sock"
        mask_file = root / "empty-mask"
        mask_file.write_bytes(b"")
        masks = workspace_mask_args(workspace, mask_file)
        config = root / "models.json"
        config.write_text(json.dumps({} if test_only else select_model(profile)), encoding="utf-8")
        if test_only:
            argv = sandbox(bwrap, resolved[2], resolved[1], workspace, bridge, config, profile,
                           False, git_mount, verify=test_only, mask_args=masks)
            try:
                return subprocess.run(argv, timeout=TEST_TIMEOUT).returncode
            except subprocess.TimeoutExpired:
                print("Role stopped: test time ceiling", file=sys.stderr)
                return ROLE_STOPPED
        budget = None
        if prompt is not None:
            limits = root / "limits"
            limits.mkdir()
            budget = RoleBudget(role, limits)
        prompt_path = None
        if system_prompt is not None:
            prompt_path = root / "role.txt"
            prompt_path.write_text(system_prompt, encoding="utf-8")
        refused, connected = threading.Event(), threading.Event()
        rate_limited = threading.Event() if profile == "basalt" and budget is not None else None
        with LocalRelay(str(sock), relay(port, model, refused, connected, basalt=profile == "basalt",
                                         budget=budget, rate_limited=rate_limited)) as server:
            sock.chmod(0o600)
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            argv = sandbox(bwrap, resolved[2], resolved[1], workspace, bridge, config, profile,
                           smoke, git_mount, system_prompt=prompt_path, lead_strict=lead_strict,
                           prompt=prompt, budget=budget, socat=socat, mask_args=masks)
            try:
                if prompt is not None:
                    exit_code = run_headless(argv, budget, rate_limited)
                    if exit_code in {ROLE_STOPPED, TURN_BUDGET}:
                        return exit_code
                    if exit_code and refused.is_set() and not connected.is_set():
                        return TRANSIENT_TRANSPORT
                    if not exit_code and verify:
                        verify_argv = sandbox(bwrap, resolved[2], resolved[1], workspace, bridge, config,
                                              profile, False, git_mount, verify=verify, socat=socat,
                                              mask_args=masks)
                        try:
                            verified = subprocess.run(verify_argv, timeout=TEST_TIMEOUT).returncode
                        except subprocess.TimeoutExpired:
                            print("Role stopped: verification time ceiling", file=sys.stderr)
                            return ROLE_STOPPED
                        if verified:
                            return VERIFY_FAILED if verified == VERIFY_FAILED else 1
                    return exit_code
                if not smoke:
                    return subprocess.run(argv).returncode
                result = subprocess.run(argv, stdout=subprocess.PIPE, text=True, timeout=180)
                print(result.stdout, end="")
                if result.returncode:
                    return result.returncode
                for line in result.stdout.splitlines():
                    event = json.loads(line)
                    if (event.get("type") == "tool_execution_end" and event.get("toolName") == "bash"
                            and event.get("isError") is False and any(
                                item.get("text", "").strip() == "PI_LOCAL_TOOL_OK"
                                for item in event["result"]["content"])):
                        return 0
                raise ValueError("selected model did not complete the Pi bash tool smoke")
            finally:
                server.shutdown()
                worker.join()


def run_headless(argv, budget, rate_limited=None):
    last_stop = None
    with subprocess.Popen(argv, stdout=subprocess.PIPE, text=True) as child:
        expired = threading.Event()

        def stop():
            expired.set()
            child.kill()

        watchdog = threading.Timer(budget.seconds, stop)
        watchdog.start()
        try:
            for line in child.stdout:
                print(line, end="", flush=True)
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("type") == "message_end":
                    message = event.get("message", {})
                    if isinstance(message, dict) and message.get("role") == "assistant":
                        last_stop = message.get("stopReason")
            rc = child.wait()
        finally:
            watchdog.cancel()
        reason = "time ceiling" if expired.is_set() else budget.stopped()
        if reason:
            print(f"Role stopped: {reason}", file=sys.stderr)
            return TURN_BUDGET if reason == "turn ceiling" else ROLE_STOPPED
        if rc == 0 and last_stop == "stop" and budget.turns:
            return 0
        if rate_limited is not None and rate_limited.is_set():
            print("Backend overloaded: upstream HTTP 429", file=sys.stderr)
            return BACKEND_OVERLOADED
        return 1


def launch_strata(role, smoke):
    port, model = target("strata")
    with (Path.home() / ".pi-legion-strata-pane.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("one Strata trial pane is already open") from exc
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/v1/models")
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("Strata trial endpoint is not ready")
            payload = json.loads(response.read(2**20))
            rows = payload.get("data") if isinstance(payload, dict) else None
            if not (isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
                    and rows[0].get("id") == model):
                raise ValueError("Strata trial endpoint must expose only the pinned model")
        except http.client.HTTPException as exc:
            raise ValueError("Strata trial endpoint is not ready") from exc
        finally:
            conn.close()
        print(f"Strata trial: single {role} pane", file=sys.stderr)
        return launch("strata", smoke)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", nargs="?", choices=("basalt", "ollama", "strata"), default="basalt")
    parser.add_argument("--smoke", action="store_true", help="run a noninteractive Pi tool-call check")
    parser.add_argument("--strata-trial-role", choices=("lead", "reviewer"))
    parser.add_argument("--check", action="store_true", help="check the requested resident profile without launching")
    parser.add_argument("--headless", action="store_true", help="read a noninteractive prompt from stdin")
    parser.add_argument("--system-prompt-file", type=Path)
    parser.add_argument("--lead-strict", action="store_true")
    parser.add_argument("--verify-argv", type=json.loads)
    parser.add_argument("--test-only", type=json.loads)
    parser.add_argument("--role-limit", choices=ROLE_LIMITS)
    args = parser.parse_args()
    if args.profile == "strata" and not args.strata_trial_role:
        parser.error("experimental Strata is disabled (Prompt 10); no launch performed")
    if args.profile != "strata" and args.strata_trial_role:
        parser.error("--strata-trial-role requires the explicit strata profile")
    if (args.profile == "strata" and (args.check or args.headless or args.system_prompt_file or args.lead_strict)
            or args.headless and args.smoke
            or (args.verify_argv is not None or args.role_limit) and not args.headless
            or args.test_only is not None and (args.headless or args.check or args.smoke or args.profile == "strata")):
        parser.error("incompatible local runner options")
    for command in (args.verify_argv, args.test_only):
        if command is not None and (not isinstance(command, list) or not command
                or not all(isinstance(arg, str) and arg for arg in command)):
            parser.error("test or verification argv must be a nonempty JSON string array")
    try:
        if args.strata_trial_role:
            return launch_strata(args.strata_trial_role, args.smoke)
        try:
            local_dependencies()
            if args.test_only is None:
                verify_profile(args.profile)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            print(f"Held: local profile {args.profile} unavailable ({str(exc) or type(exc).__name__})",
                  file=sys.stderr)
            return PROFILE_UNAVAILABLE
        if args.check:
            return 0
        role = args.system_prompt_file.read_text(encoding="utf-8") if args.system_prompt_file else None
        return launch(args.profile, args.smoke, system_prompt=role, lead_strict=args.lead_strict,
                      prompt=sys.stdin.read() if args.headless else None, verify=args.verify_argv,
                      role=args.role_limit or "worker1", test_only=args.test_only)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Free Mode refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
