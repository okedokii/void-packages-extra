"""Stage 4 compatibility probe: no real packages, credentials or releases."""
import functools
import http.server
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading


def run(*args, cwd=None, ok=True):
    print("+", *args, flush=True)
    result = subprocess.run(
        args, cwd=cwd, input="y\n", text=True, timeout=120,
        env={**os.environ, "XBPS_ARCH": "x86_64"},
    )
    if (result.returncode == 0) != ok:
        raise RuntimeError(f"Unexpected exit {result.returncode}: {args}")


def package(repo, payload, name, version, arch, dependency=None):
    data = payload / "usr/share/void-extra-publication-fixture"
    data.mkdir(parents=True, exist_ok=True)
    (data / name).write_text(version + "\n")
    args = [
        "xbps-create", "-A", arch, "-n", f"{name}-{version}_1",
        "-s", "Temporary publication fixture", "-m", "Fixture",
    ]
    if dependency:
        args += ["-D", dependency]
    run(*args, str(payload), cwd=repo)
    shutil.rmtree(payload)


def index(repo, key):
    packages = sorted(map(str, repo.glob("*.xbps")))
    run("xbps-rindex", "-a", *packages)
    run("xbps-rindex", "--sign", "--signedby", "Temporary fixture",
        "--privkey", str(key), str(repo))
    unsigned = [p for p in packages if not Path(p + ".sig2").exists()]
    if unsigned:
        run("xbps-rindex", "--sign-pkg", "--privkey", str(key), *unsigned)
    assert sorted(p.name for p in repo.glob("*-repodata")) == [
        "x86_64-repodata"
    ]
    assert all(Path(p + ".sig2").is_file() for p in packages)


class Redirect(http.server.SimpleHTTPRequestHandler):
    current = "first"

    def redirect(self):
        prefix = "/releases/latest/download/"
        if not self.path.startswith(prefix):
            return False
        asset = self.path[len(prefix):]
        if "/" in asset or not asset:
            self.send_error(404)
            return True
        self.send_response(302)
        self.send_header("Location", f"/{self.current}/{asset}")
        self.end_headers()
        return True

    def do_GET(self):
        if not self.redirect():
            super().do_GET()

    def do_HEAD(self):
        if not self.redirect():
            super().do_HEAD()


def client(root, repo, *args, ok=True):
    root.mkdir(exist_ok=True)
    run("xbps-install", "-y", "-i", "-r", str(root), "-R", repo,
        *args, ok=ok)


def installed(root, name, version):
    path = root / "usr/share/void-extra-publication-fixture" / name
    assert path.read_text() == version + "\n"


def main(work):
    served = work / "served"
    served.mkdir()
    first, second = served / "first", served / "second"
    first.mkdir()
    second.mkdir()
    key = work / "fixture.pem"
    run("openssl", "genrsa", "-out", str(key), "2048")
    main_name = "void-extra-fixture"
    data_name = "void-extra-fixture-data"
    package(first, work / "payload", data_name, "1.0", "noarch")
    package(first, work / "payload", main_name, "1.0", "x86_64",
            data_name + ">=1.0")
    index(first, key)
    # Copy prior packages and signatures into the next snapshot, not its index.
    for asset in first.iterdir():
        if asset.name.endswith((".xbps", ".sig2")):
            shutil.copyfile(asset, second / asset.name)
    package(second, work / "payload", main_name, "2.0", "x86_64",
            data_name + ">=1.0")
    index(second, key)

    handler = functools.partial(Redirect, directory=str(served))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        repo = f"http://127.0.0.1:{server.server_port}/releases/latest/download"
        try:
            root, stale = work / "client", work / "stale"
            client(root, repo, "-S", main_name)
            installed(root, main_name, "1.0")
            installed(root, data_name, "1.0")
            client(stale, repo, "-S")
            # Switch only once all second-snapshot files exist.
            Redirect.current = "second"
            client(stale, repo, main_name)
            installed(stale, main_name, "1.0")
            client(root, repo, "-Su")
            installed(root, main_name, "2.0")
            installed(root, data_name, "1.0")

            # A corrupted signature must not allow a fresh installation.
            sig = second / f"{main_name}-2.0_1.x86_64.xbps.sig2"
            sig.write_bytes(b"invalid signature")
            bad = work / "bad"
            client(bad, repo, "-S", main_name, ok=False)
            assert not (bad / "usr/share/void-extra-publication-fixture" /
                        main_name).exists()

            # An intact earlier snapshot remains independently usable.
            Redirect.current = "first"
            rollback = work / "rollback"
            client(rollback, repo, "-S", main_name)
            installed(rollback, main_name, "1.0")
        finally:
            server.shutdown()
            thread.join()

    # Real GitHub HTTPS latest/download redirect, read-only index sync.
    # Trust is confined to this disposable root; no external package is run.
    external = work / "external"
    url = "https://github.com/grvn/void-packages/releases/latest/download"
    client(external, url, "-S")
    indexes = list((external / "var/db/xbps").rglob("x86_64-repodata"))
    assert any(p.is_file() and p.stat().st_size for p in indexes)
    print("Signed x86_64 snapshot compatibility probe: PASS", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="publish-fixture-") as directory:
        main(Path(directory))
