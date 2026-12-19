"""Release Kit: immutable ZIP installs with a recoverable activation journal."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import distribution
from distribution import version, digest as file_digest
import subprocess
import tempfile
import time
import zipfile


@contextlib.contextmanager
def exclusive(path):
    with path.open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another deployment holds the lock") from exc
        yield


class Updater:
    def __init__(self, config):
        config = Path(config).resolve()
        self.base = config.parent
        self.cfg = json.loads(config.read_text(encoding="utf-8-sig"))
        self.root = (self.base / self.cfg["root"]).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.state = self.root / "state.json"
        self.installer = None
        if self.cfg.get('installer'):
            self.installer = distribution.custom(self.base, self.cfg['installer'], 'Installer')
            return
        for key in ("activate", "health", "validate"):
            args = self.cfg.get(key, []) if key == "validate" else self.cfg[key]
            if not isinstance(args, list) or (key != "validate" and not args):
                raise ValueError(f"Invalid command: {key}")

    def status(self):
        if self.state.exists():
            return json.loads(self.state.read_text(encoding="utf-8"))
        return {"current": None, "previous": None, "pending": None}

    def releases(self):
        state = self.status()
        items = []
        if self.root.is_dir():
            for entry in self.root.iterdir():
                if not entry.is_dir() or entry.name.startswith("."):
                    continue
                digest_file = entry / ".release-digest"
                if not digest_file.is_file():
                    continue
                try:
                    ver_key = version(entry.name)
                except ValueError:
                    continue
                try:
                    mtime = digest_file.stat().st_mtime
                except OSError:
                    mtime = 0.0
                items.append((ver_key, mtime, entry.name))
        items.sort(key=lambda x: (x[2] == state.get("current"),
                                  x[2] == state.get("previous"),
                                  x[0], x[1]), reverse=True)
        return [
            {
                "version": name,
                "installed_at": mtime,
                "current": name == state.get("current"),
                "previous": name == state.get("previous"),
            }
            for _, mtime, name in items
        ]

    def save(self, state):
        temp = self.root / "state.tmp"
        temp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        temp.replace(self.state)

    def github(self, *args):
        return subprocess.check_output(
            ["gh", "release", *args, "--repo", self.cfg["repository"]],
            encoding="utf-8", timeout=300, stdin=subprocess.DEVNULL)

    def check(self):
        if 'sources' in self.cfg:
            return distribution.check(self.cfg, self.base, self.status()['current'])
        release = json.loads(self.github("view", "--json", "tagName,body,assets"))
        tag = release["tagName"]
        current = self.status()["current"]
        newer = version(tag) > (version(current) if current else ())
        asset = next((a for a in release["assets"] if a["name"] == self.cfg["asset"]), None)
        if not asset:
            raise ValueError(f"Missing release asset: {self.cfg['asset']}")
        digest = asset.get("digest") or ""
        return {"latest": tag, "notes": release["body"], "available": newer,
                "sha256": digest[7:] if digest.startswith("sha256:") else digest}

    def hook(self, name, tag, timeout=60):
        directory = self.root / tag
        if self.installer:
            return getattr(self.installer, name)(directory, tag, timeout)
        args = [s.replace("{dir}", str(directory)).replace("{version}", tag)
                for s in self.cfg[name]]
        env = os.environ.copy()
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "RELEASE_KIT_TOKEN"):
            env.pop(key, None)
        subprocess.run(args, cwd=str(self.base), check=True, timeout=timeout,
                       env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

    def activate(self, tag):
        self.hook("activate", tag)
        deadline = time.monotonic() + self.cfg.get("timeout", 30)
        while True:
            try:
                self.hook("health", tag, max(.1, deadline - time.monotonic()))
                return
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError):
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"Health check failed for {tag}")
                time.sleep(.3)

    def recover(self, state):
        if state["pending"]:
            if state["current"]:
                self.activate(state["current"])
            else:
                self.hook("stop", state["pending"])
            self.save(dict(state, pending=None))

    def switch(self, state, tag):
        if self.installer or self.cfg.get("validate"):
            self.hook("validate", tag)
        journal = dict(state, pending=tag)
        self.save(journal)
        try:
            self.activate(tag)
            self.save({"current": tag, "previous": state["current"], "pending": None})
        except Exception as failure:
            try:
                self.recover(journal)
            except Exception as recovery:
                raise RuntimeError(f"{failure}. Recovery failed: {recovery}") from recovery
            raise RuntimeError(f"{failure}. Restored prior state") from failure

    def run(self, action, archive=None, tag=None, sha256=None):
        with exclusive(self.root / "deploy.lock"):
            state = self.status()
            self.recover(state)
            state = self.status()
            if action == "recover":
                return state
            if action == "rollback":
                target = tag or state["previous"]
                if not target:
                    raise ValueError("No previous version")
                if "/" in target or "\\" in target or ".." in target:
                    raise ValueError("Invalid rollback version")
                version(target)
                if target == state["current"]:
                    return state
                if not (self.root / target / ".release-digest").is_file():
                    raise ValueError("Release is not installed: {}".format(target))
                self.switch(state, target)
                return self.status()
            if action not in ("install", "update"):
                raise ValueError("Unknown action")
            if action == "update":
                info = self.check()
                if not info["available"]:
                    return state
                tag, sha256 = info["latest"], info["sha256"]
            version(tag)
            if not state["current"] and not self.installer and not self.cfg.get("stop"):
                raise ValueError("First install requires a stop command")
            if tag == state["current"]:
                return state
            if not sha256 or not re.fullmatch("[0-9a-fA-F]{64}", sha256):
                raise ValueError("Missing SHA-256 digest. Use a recent gh or install locally.")
            destination = self.root / tag
            with tempfile.TemporaryDirectory(dir=self.root) as temp:
                if action == "update":
                    archive = Path(temp) / "package.zip"
                    if 'sources' in self.cfg:
                        distribution.download(self.cfg, self.base, info, archive)
                    else:
                        self.github('download', tag, '--pattern', self.cfg['asset'],
                                    '--output', str(archive))
                digest = file_digest(Path(archive))
                if digest != sha256.lower():
                    raise ValueError("SHA-256 mismatch")
                if destination.exists():
                    if (destination / ".release-digest").read_text() != digest:
                        raise ValueError("Version already exists with different contents")
                else:
                    stage = Path(temp) / "app"
                    with zipfile.ZipFile(archive) as package:
                        for item in package.infolist():
                            parts = item.filename.split("/")
                            if (".." in parts or item.filename.startswith("/") or
                                    "\\" in item.filename or ":" in item.filename):
                                raise ValueError("Unsafe archive path")
                            path = Path(package.extract(item, stage))
                            if item.external_attr >> 16 & 0o111 and path.is_file():
                                path.chmod(0o755)
                    (stage / ".release-digest").write_text(digest)
                    stage.rename(destination)
            self.switch(state, tag)
            return self.status()


def main():
    parser = argparse.ArgumentParser()
    import sys
    if sys.argv[1:2] == ['init']:
        from bootstrap import initialize
        initialize(sys.argv[2:])
        return
    parser.add_argument("config")
    parser.add_argument("action", choices=["status", "check", "releases", "update", "rollback",
                                           "install", "recover", "serve", "publish", "sync"])
    parser.add_argument("--zip")
    parser.add_argument("--version")
    parser.add_argument("--sha256")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument('--target', '--to', action='append')
    parser.add_argument('--from', dest='origin')
    parser.add_argument('--retry-failed', action='store_true')
    args = parser.parse_args()
    if args.action == "install" and not (args.zip and args.version and args.sha256):
        parser.error("install requires --zip, --version and --sha256")
    try:
        if args.action in ('publish', 'sync'):
            from publisher import publish
            with exclusive(Path(args.config).resolve().parent / '.release-publish.lock'):
                print(json.dumps(publish(args.config, args), indent=2))
            return
        updater = Updater(args.config)
        if args.action == "serve":
            from console import serve
            updater.run("recover")
            serve(updater, args.port)
            return
        if args.action in ("status", "check", "releases"):
            result = getattr(updater, args.action)()
        else:
            result = updater.run(args.action, args.zip, args.version, args.sha256)
        print(json.dumps(result, indent=2))
    except Exception as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
