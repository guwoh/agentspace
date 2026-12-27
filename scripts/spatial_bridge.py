"""Stdlib-only loopback bridge between AgentSpace Desktop and Spatial AgentSpace."""
import http.cookiejar
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 47831
DEFAULT_TAILSCALE_HTTPS_PORT = 8443
MIN_NODE_VERSION = (22, 5)
ADAPTERS = ("agy", "agy-work", "shell", "gemini", "claude", "codex", "mock")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class SpatialBridgeError(RuntimeError):
    """Raised when Spatial AgentSpace engine operations or API requests fail."""


def _config_path():
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return base / "agentspace" / "spatial.json"


def load_spatial_config(config_file=None):
    path = Path(config_file) if config_file else _config_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_spatial_config(spatial_dir=None, port=None, allowed_origins=None, config_file=None):
    path = Path(config_file) if config_file else _config_path()
    data = load_spatial_config(path)
    if spatial_dir is not None:
        data["spatial_dir"] = str(spatial_dir)
    if port is not None:
        data["port"] = int(port)
    if allowed_origins is not None:
        data["allowed_origins"] = [str(o).strip() for o in allowed_origins if str(o).strip()]
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".spatial-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
    return path


def is_spatial_dir(candidate):
    if not candidate:
        return False
    try:
        root = Path(candidate).expanduser().resolve()
    except OSError:
        return False
    if not root.is_dir():
        return False
    return (
        (root / "apps" / "engine" / "dist" / "main.js").is_file()
        or (root / "scripts" / "launch" / "start-demo.mjs").is_file()
    )


def discover_spatial_dir(explicit=None, config_file=None):
    """Discover a local Spatial AgentSpace directory without hardcoded user paths."""
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    env_dir = os.environ.get("SPATIAL_AGENTSPACE_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    cfg = load_spatial_config(config_file)
    if isinstance(cfg.get("spatial_dir"), str) and cfg["spatial_dir"].strip():
        candidates.append(Path(cfg["spatial_dir"]))
    home = Path.home()
    candidates.extend([
        home / "Documents" / "tools" / "spatial-agentspace",
        home / "tools" / "spatial-agentspace",
        home / "spatial-agentspace",
    ])
    here = Path(__file__).resolve()
    for parent_idx in (2, 3):
        if len(here.parents) > parent_idx:
            base = here.parents[parent_idx]
            candidates.append(base / "spatial-agentspace")
            candidates.append(base / "tools" / "spatial-agentspace")
    for candidate in candidates:
        if is_spatial_dir(candidate):
            return candidate.expanduser().resolve()
    return None


def _validate_host(host):
    value = str(host or DEFAULT_HOST).strip()
    if value not in LOOPBACK_HOSTS:
        raise SpatialBridgeError(f"Only loopback hosts are allowed, got: {value!r}")
    return value


def _validate_port(port, allow_zero=False):
    try:
        num = int(port)
    except (TypeError, ValueError) as exc:
        raise SpatialBridgeError(f"Invalid port: {port!r}") from exc
    low = 0 if allow_zero else 1
    if num < low or num > 65535:
        raise SpatialBridgeError(f"Port must be between {low} and 65535, got {num}")
    return num


def _parse_semver(text):
    match = re.search(r"v?(\d+)\.(\d+)(?:\.(\d+))?", str(text or ""))
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def _node_version(node_bin):
    try:
        proc = subprocess.run(
            [str(node_bin), "-v"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return _parse_semver(proc.stdout.strip() or proc.stderr.strip())


def _iter_node_candidates():
    """Yield candidate Node.js binaries, checking env, PATH, and common version managers."""
    exe = "node.exe" if sys.platform == "win32" else "node"
    env_bin = os.environ.get("SPATIAL_NODE_BIN", "").strip()
    if env_bin:
        yield Path(env_bin).expanduser()

    which_node = shutil.which("node")
    if which_node:
        yield Path(which_node)

    home = Path.home()
    versioned_globs = [
        home / ".nvm" / "versions" / "node",
        home / ".fnm" / "node-versions",
        home / ".volta" / "tools" / "image" / "node",
        home / ".asdf" / "installs" / "nodejs",
        home / ".local" / "share" / "mise" / "installs" / "node",
    ]
    found_versioned = []
    for base in versioned_globs:
        if not base.is_dir():
            continue
        try:
            entries = list(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            ver = _parse_semver(entry.name) or (0, 0, 0)
            for rel in (
                Path("bin") / exe,
                Path("installation") / "bin" / exe,
                Path(exe),
            ):
                cand = entry / rel
                if cand.is_file():
                    found_versioned.append((ver, cand))
                    break
    found_versioned.sort(key=lambda item: item[0], reverse=True)
    for _, cand in found_versioned:
        yield cand

    for extra in (
        home / ".volta" / "bin" / exe,
        Path("/usr/local/bin") / exe,
        Path("/opt/homebrew/bin") / exe,
    ):
        if extra.is_file():
            yield extra


def find_compatible_node(min_version=MIN_NODE_VERSION):
    """Find a Node.js executable meeting min_version (required for node:sqlite).

    Desktop launchers (.desktop files) often inherit a minimal PATH without nvm/fnm/volta,
    causing shutil.which('node') to pick an older system Node (e.g. v18).
    """
    seen = set()
    incompatible = []
    for candidate in _iter_node_candidates():
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen or not candidate.is_file():
            continue
        seen.add(resolved)
        # Execute un-resolved candidate path so multicall shims (e.g. Volta) preserve argv[0]='node'
        ver = _node_version(candidate)
        if ver is None:
            continue
        if ver[: len(min_version)] >= tuple(min_version):
            return str(candidate)
        incompatible.append((ver, str(candidate)))

    if incompatible:
        ver, path = incompatible[0]
        ver_str = ".".join(str(x) for x in ver)
        req_str = ".".join(str(x) for x in min_version)
        raise SpatialBridgeError(
            f"Spatial Engine requires Node.js >= {req_str} (for node:sqlite), "
            f"but only found Node v{ver_str} at {path}. "
            "Install Node 22.5+ (e.g. via nvm) or set SPATIAL_NODE_BIN."
        )
    raise SpatialBridgeError("Node.js ('node') was not found in PATH or common version managers.")


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _tailscale_dns_name(ts_bin):
    try:
        proc = subprocess.run(
            [ts_bin, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0 or not proc.stdout.strip():
        return ""
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return ""
    dns = str((data.get("Self") or {}).get("DNSName") or "").strip().rstrip(".")
    return dns


def tailscale_serve_status(https_port=DEFAULT_TAILSCALE_HTTPS_PORT, target_port=DEFAULT_PORT):
    """Inspect whether Tailscale HTTPS Serve is currently proxying Spatial Engine."""
    port_num = _validate_port(https_port)
    ts_bin = shutil.which("tailscale")
    if not ts_bin:
        return {
            "available": False,
            "active": False,
            "https_port": port_num,
            "url": "",
            "error": "Tailscale CLI not found in PATH.",
        }

    dns = _tailscale_dns_name(ts_bin)
    url = f"https://{dns}:{port_num}/" if dns else ""

    try:
        proc = subprocess.run(
            [ts_bin, "serve", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "available": True,
            "active": False,
            "https_port": port_num,
            "url": url,
            "error": str(exc),
        }

    active = False
    error = None
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
        error = detail or f"tailscale serve status exited with code {proc.returncode}"
    elif proc.stdout.strip():
        try:
            data = json.loads(proc.stdout)
            web = data.get("Web") or {}
            suffix = f":{port_num}"
            for host_key, cfg in web.items():
                if not str(host_key).endswith(suffix):
                    continue
                handlers = (cfg or {}).get("Handlers") or {}
                root_proxy = str((handlers.get("/") or {}).get("Proxy") or "").strip()
                if not root_proxy:
                    continue
                parsed_proxy = urllib.parse.urlsplit(root_proxy)
                proxy_host = (parsed_proxy.hostname or "").lower()
                try:
                    proxy_port = parsed_proxy.port
                except ValueError:
                    proxy_port = None
                if proxy_host in ("127.0.0.1", "localhost", "::1") and proxy_port == int(target_port):
                    active = True
                    if not url:
                        url = f"https://{host_key}/"
                    break
        except ValueError:
            pass

    return {
        "available": True,
        "active": active,
        "https_port": port_num,
        "url": url,
        "error": error,
    }


def set_tailscale_serve(
    enable,
    https_port=DEFAULT_TAILSCALE_HTTPS_PORT,
    target_port=DEFAULT_PORT,
    config_file=None,
):
    """Enable or disable tailnet-only Tailscale HTTPS Serve for Spatial Engine.

    Tries running `tailscale serve` directly first (passwordless if `--operator=$USER`
    was configured), falling back to `pkexec` on Linux when elevation is required.
    """
    port_num = _validate_port(https_port)
    target_num = _validate_port(target_port)
    ts_bin = shutil.which("tailscale")
    if not ts_bin:
        raise SpatialBridgeError("Tailscale CLI ('tailscale') was not found in PATH.")

    if enable:
        args = [ts_bin, "serve", "--bg", f"--https={port_num}", f"http://127.0.0.1:{target_num}"]
    else:
        args = [ts_bin, "serve", f"--https={port_num}", "off"]

    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=15.0, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SpatialBridgeError(f"Failed to run tailscale serve: {exc}") from exc

    combined = (proc.stderr or "") + "\n" + (proc.stdout or "")
    lower_out = combined.lower()
    needs_elevation = proc.returncode != 0 and any(
        kw in lower_out
        for kw in ("access denied", "permission", "not permitted", "must be run as root", "operator")
    )
    if needs_elevation:
        pkexec = shutil.which("pkexec")
        if pkexec:
            try:
                proc = subprocess.run(
                    [pkexec, *args],
                    capture_output=True,
                    text=True,
                    timeout=45.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise SpatialBridgeError(f"Failed to run elevated tailscale serve: {exc}") from exc
            combined = (proc.stderr or "") + "\n" + (proc.stdout or "")

    if proc.returncode != 0:
        detail = combined.strip() or f"exit code {proc.returncode}"
        raise SpatialBridgeError(f"Tailscale serve failed: {detail}")

    status = tailscale_serve_status(https_port=port_num, target_port=target_num)
    if enable and not status.get("active"):
        detail = combined.strip() or status.get("error") or "Serve did not report active status."
        raise SpatialBridgeError(f"Tailscale serve did not activate: {detail}")
    origin_added = False
    if enable and status.get("url"):
        origin = status["url"].rstrip("/")
        cfg = load_spatial_config(config_file)
        origins = list(cfg.get("allowed_origins") or [])
        if origin not in origins:
            origins.append(origin)
            save_spatial_config(allowed_origins=origins, config_file=config_file)
            origin_added = True
    status["origin_added"] = origin_added
    return status


class SpatialBridge:
    """Loopback client and process lifecycle manager for Spatial AgentSpace."""

    def __init__(
        self,
        spatial_dir=None,
        port=DEFAULT_PORT,
        host=DEFAULT_HOST,
        runtime_dir=None,
        agentspace_root=None,
        config_file=None,
    ):
        self.host = _validate_host(host)
        self.port = _validate_port(port, allow_zero=True)
        self.config_file = config_file
        resolved = discover_spatial_dir(spatial_dir, config_file=config_file)
        self.spatial_dir = resolved
        self.runtime_dir = Path(runtime_dir).expanduser().resolve() if runtime_dir else None
        self.agentspace_root = (
            Path(agentspace_root).expanduser().resolve() if agentspace_root else None
        )
        self._process = None
        self._log_handle = None
        self._owned = False
        self._token = None
        self._engine_instance_id = None

    def set_spatial_dir(self, path, persist=False):
        if not is_spatial_dir(path):
            raise SpatialBridgeError(
                "Selected folder does not look like a built Spatial AgentSpace installation."
            )
        self.spatial_dir = Path(path).expanduser().resolve()
        if persist:
            save_spatial_config(spatial_dir=str(self.spatial_dir), config_file=self.config_file)
        return self.spatial_dir

    def set_agentspace_root(self, path):
        self.agentspace_root = Path(path).expanduser().resolve() if path else None

    def effective_runtime_dir(self):
        if self.runtime_dir is not None:
            return self.runtime_dir
        if self.spatial_dir is not None:
            return self.spatial_dir / "runtime"
        return None

    def _pid_file(self):
        rt = self.effective_runtime_dir()
        return (rt / "server.pid.json") if rt is not None else None

    def _read_pid_record(self):
        pid_file = self._pid_file()
        if pid_file is None or not pid_file.is_file():
            return None
        try:
            data = json.loads(pid_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def dashboard_url(self):
        port = self.port if self.port > 0 else DEFAULT_PORT
        host_fmt = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host_fmt}:{port}/"

    def base_url(self):
        port = self.port if self.port > 0 else DEFAULT_PORT
        host_fmt = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host_fmt}:{port}"

    def _close_log_handle(self):
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except OSError:
                pass
            self._log_handle = None

    def health(self, timeout=1.5):
        if self.port <= 0:
            return None
        req = urllib.request.Request(
            f"{self.base_url()}/api/health",
            method="GET",
            headers={"Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("ok") is True:
                    return data
        except (urllib.error.URLError, OSError, ValueError, socket.timeout):
            return None
        return None

    def status(self):
        info = self.health()
        pid_record = self._read_pid_record()
        pid = None
        if self._process is not None and self._process.poll() is None:
            pid = self._process.pid
        elif (
            pid_record
            and pid_record.get("port") in (None, self.port)
            and _pid_alive(pid_record.get("pid"))
        ):
            pid = pid_record.get("pid")
        return {
            "running": info is not None,
            "url": self.dashboard_url(),
            "host": self.host,
            "port": self.port,
            "pid": pid,
            "owned": bool(self._owned and self._process is not None and self._process.poll() is None),
            "spatial_dir": str(self.spatial_dir) if self.spatial_dir else "",
            "health": info,
        }

    def _bootstrap_auth(self, timeout=3.0):
        """Obtain a loopback session token via GET / cookie + GET /api/auth/bootstrap."""
        if self.port <= 0:
            raise SpatialBridgeError("Spatial engine is not running.")
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        origin = self.base_url()
        try:
            req_index = urllib.request.Request(
                f"{origin}/",
                method="GET",
                headers={"Accept": "text/html,*/*"},
            )
            with opener.open(req_index, timeout=timeout) as resp:
                resp.read(1024)
            req_boot = urllib.request.Request(
                f"{origin}/api/auth/bootstrap",
                method="GET",
                headers={
                    "Accept": "application/json",
                    "Origin": origin,
                    "Sec-Fetch-Site": "same-origin",
                },
            )
            with opener.open(req_boot, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = self._extract_http_error(exc)
            raise SpatialBridgeError(f"Auth bootstrap failed ({exc.code}): {detail}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise SpatialBridgeError(f"Auth bootstrap failed: {exc}") from exc
        if not isinstance(data, dict) or not data.get("ok") or not data.get("token"):
            raise SpatialBridgeError("Auth bootstrap returned no session token.")
        self._token = str(data["token"])
        self._engine_instance_id = data.get("engineInstanceId")
        return self._token

    @staticmethod
    def _extract_http_error(exc):
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed.get("message"):
                return str(parsed["message"])
            return raw.strip() or str(exc)
        except Exception:
            return str(exc)

    def _request(self, method, path, body=None, timeout=6.0, retry_auth=True):
        if self.port <= 0:
            raise SpatialBridgeError("Spatial engine is not running.")
        if not self._token:
            self._bootstrap_auth(timeout=min(timeout, 4.0))
        origin = self.base_url()
        url = f"{origin}{path}"
        payload = None
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "Origin": origin,
        }
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=payload, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                data = json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and retry_auth:
                self._token = None
                self._bootstrap_auth(timeout=min(timeout, 4.0))
                return self._request(method, path, body=body, timeout=timeout, retry_auth=False)
            detail = self._extract_http_error(exc)
            raise SpatialBridgeError(f"{method} {path} failed ({exc.code}): {detail}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise SpatialBridgeError(f"{method} {path} failed: {exc}") from exc
        if isinstance(data, dict) and data.get("ok") is False:
            raise SpatialBridgeError(str(data.get("message") or f"{method} {path} failed"))
        return data

    def start_engine(self, port=None, demo=False, timeout=15.0, agentspace_root=None):
        """Start the local loopback Spatial Engine and wait until healthy."""
        if port is not None:
            self.port = _validate_port(port, allow_zero=True)
        if agentspace_root is not None:
            self.set_agentspace_root(agentspace_root)
        if self.port > 0 and self.health(timeout=1.0) is not None:
            self._bootstrap_auth()
            return self.status()

        if self.spatial_dir is None or not is_spatial_dir(self.spatial_dir):
            raise SpatialBridgeError(
                "Spatial AgentSpace directory not found. Select the spatial-agentspace folder first."
            )
        node = find_compatible_node()

        launcher = self.spatial_dir / "scripts" / "launch" / "start-demo.mjs"
        engine_entry = self.spatial_dir / "apps" / "engine" / "dist" / "main.js"
        if not engine_entry.is_file():
            raise SpatialBridgeError(
                "Spatial Engine build missing (apps/engine/dist/main.js). Run 'npm run build' in spatial-agentspace."
            )

        rt = self.effective_runtime_dir()
        rt.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        node_dir = str(Path(node).parent)
        local_bin = str(Path.home() / ".local" / "bin")
        path_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
        for extra_dir in (local_bin, node_dir):
            if extra_dir not in path_parts:
                path_parts.insert(0, extra_dir)
        env["PATH"] = os.pathsep.join(path_parts)
        env["SAS_HOST"] = self.host
        env["SAS_PORT"] = str(self.port)
        env["SAS_RUNTIME_DIR"] = str(rt)
        cfg = load_spatial_config(self.config_file)
        cfg_origins = cfg.get("allowed_origins")
        if isinstance(cfg_origins, list):
            clean_origins = [str(o).strip() for o in cfg_origins if str(o).strip()]
            if clean_origins and not env.get("SAS_ALLOWED_ORIGINS"):
                env["SAS_ALLOWED_ORIGINS"] = ",".join(clean_origins)
        if self.agentspace_root is not None:
            env["AGENTSPACE_ROOT"] = str(self.agentspace_root)

        if launcher.is_file():
            cmd = [
                node,
                str(launcher),
                "--host",
                self.host,
                "--port",
                str(self.port),
                "--runtime-dir",
                str(rt),
            ]
            if not demo:
                cmd.append("--no-demo")
        else:
            cmd = [node, str(engine_entry)]
            if demo:
                cmd.append("--demo")

        self._close_log_handle()
        log_path = rt / "desktop-engine.log"
        self._log_handle = log_path.open("wb")
        try:
            self._process = subprocess.Popen(
                cmd,
                cwd=str(self.spatial_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=self._log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            self._close_log_handle()
            raise SpatialBridgeError(f"Failed to launch Spatial Engine: {exc}") from exc

        self._owned = True
        self._token = None
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                code = self._process.returncode
                self._process = None
                self._owned = False
                self._close_log_handle()
                excerpt = ""
                try:
                    excerpt = log_path.read_text(encoding="utf-8", errors="replace").strip()[-400:]
                except OSError:
                    pass
                raise SpatialBridgeError(
                    f"Spatial Engine exited early (code {code})."
                    + (f"\n{excerpt}" if excerpt else "")
                )
            if self.port == 0:
                rec = self._read_pid_record()
                if rec and rec.get("pid") == self._process.pid and isinstance(rec.get("port"), int):
                    if rec["port"] > 0:
                        self.port = rec["port"]
            if self.port > 0 and self.health(timeout=0.8) is not None:
                self._bootstrap_auth()
                return self.status()
            time.sleep(0.15)

        self.stop_engine()
        raise SpatialBridgeError("Timed out waiting for Spatial Engine /api/health.")

    def stop_engine(self, timeout=8.0):
        """Stop the local Spatial Engine cleanly with zero orphan PIDs."""
        self._token = None
        self._engine_instance_id = None
        try:
            node = find_compatible_node()
        except SpatialBridgeError:
            node = shutil.which("node")
        stop_script = (
            (self.spatial_dir / "scripts" / "stop" / "stop.mjs")
            if self.spatial_dir is not None
            else None
        )
        rt = self.effective_runtime_dir()
        pid_file = self._pid_file()

        if node and stop_script and stop_script.is_file() and rt and pid_file and pid_file.is_file():
            try:
                subprocess.run(
                    [node, str(stop_script), "--runtime-dir", str(rt)],
                    cwd=str(self.spatial_dir),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass

        proc = self._process
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=min(4.0, timeout))
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    except OSError:
                        pass
                except OSError:
                    pass
            else:
                try:
                    proc.wait(timeout=0.5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            self._process = None
        self._owned = False
        self._close_log_handle()
        return self.health(timeout=0.6) is None

    def list_rooms(self):
        data = self._request("GET", "/api/rooms")
        rooms = data.get("rooms", [])
        return rooms if isinstance(rooms, list) else []

    def get_room(self, room_id):
        encoded = urllib.parse.quote(str(room_id), safe="")
        data = self._request("GET", f"/api/rooms/{encoded}")
        return data.get("room")

    def create_room(self, name, adapter, cwd, task=None, auto_start=True, room_id=None, args=None):
        if adapter not in ADAPTERS:
            raise SpatialBridgeError(f"Unsupported adapter: {adapter!r}")
        if not str(name).strip():
            raise SpatialBridgeError("Room name is required.")
        if not str(cwd).strip():
            raise SpatialBridgeError("Workspace directory (cwd) is required.")
        payload = {
            "name": str(name).strip(),
            "adapter": adapter,
            "cwd": str(Path(cwd).expanduser().resolve()),
            "autoStart": bool(auto_start),
        }
        if task is not None and str(task).strip():
            payload["task"] = str(task).strip()
        if room_id:
            payload["roomId"] = str(room_id).strip()
        if args is not None:
            payload["args"] = list(args)
        data = self._request("POST", "/api/rooms", body=payload, timeout=10.0)
        return data.get("room")

    def start_room(self, room_id, profile_id=None, expected_version=None):
        room = self.get_room(room_id)
        if not room:
            raise SpatialBridgeError(f"Unknown room: {room_id}")
        pid = profile_id or room.get("defaultProfileId") or f"dyn-{room_id}"
        version = room["version"] if expected_version is None else int(expected_version)
        encoded = urllib.parse.quote(str(room_id), safe="")
        data = self._request(
            "POST",
            f"/api/rooms/{encoded}/start",
            body={"profileId": pid, "expectedVersion": version},
            timeout=10.0,
        )
        return data.get("room")

    def stop_room(self, room_id, run_id=None, expected_version=None):
        room = self.get_room(room_id)
        if not room:
            raise SpatialBridgeError(f"Unknown room: {room_id}")
        rid = run_id or room.get("runId")
        if not rid:
            raise SpatialBridgeError(f"Room '{room_id}' is not running.")
        version = room["version"] if expected_version is None else int(expected_version)
        encoded = urllib.parse.quote(str(room_id), safe="")
        data = self._request(
            "POST",
            f"/api/rooms/{encoded}/stop",
            body={"runId": rid, "expectedVersion": version},
            timeout=10.0,
        )
        return data.get("room")

    def restart_room(self, room_id, profile_id=None, expected_version=None):
        room = self.get_room(room_id)
        if not room:
            raise SpatialBridgeError(f"Unknown room: {room_id}")
        version = room["version"] if expected_version is None else int(expected_version)
        payload = {"expectedVersion": version}
        pid = profile_id or room.get("defaultProfileId")
        if pid:
            payload["profileId"] = pid
        encoded = urllib.parse.quote(str(room_id), safe="")
        data = self._request(
            "POST",
            f"/api/rooms/{encoded}/restart",
            body=payload,
            timeout=10.0,
        )
        return data.get("room")

    def delete_room(self, room_id):
        encoded = urllib.parse.quote(str(room_id), safe="")
        return self._request("DELETE", f"/api/rooms/{encoded}", timeout=10.0)

    def send_input(self, room_id, data, run_id=None):
        rid = run_id
        if not rid:
            room = self.get_room(room_id)
            if not room or not room.get("runId"):
                raise SpatialBridgeError(f"Room '{room_id}' has no active run.")
            rid = room["runId"]
        encoded = urllib.parse.quote(str(room_id), safe="")
        return self._request(
            "POST",
            f"/api/rooms/{encoded}/input",
            body={"runId": rid, "data": str(data)},
            timeout=6.0,
        )

    def respond_prompt(self, room_id, prompt_id, response, run_id=None, expected_version=None):
        room = self.get_room(room_id)
        if not room:
            raise SpatialBridgeError(f"Unknown room: {room_id}")
        rid = run_id or room.get("runId")
        if not rid:
            raise SpatialBridgeError(f"Room '{room_id}' has no active run.")
        version = room["version"] if expected_version is None else int(expected_version)
        encoded = urllib.parse.quote(str(room_id), safe="")
        return self._request(
            "POST",
            f"/api/rooms/{encoded}/prompt/respond",
            body={
                "runId": rid,
                "promptId": str(prompt_id),
                "option": str(response),
                "expectedVersion": version,
            },
            timeout=6.0,
        )
