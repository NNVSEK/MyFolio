"""Real updates with real containers: python tests/update_check.py IMAGE

Makes invented versions from IMAGE, offers them from a small local registry, and lets the helper install them.
Needs Docker. It only touches containers and images with "mfcheck" in their name.
"""
import http.server
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request

BASE, PORT, APP = sys.argv[1], 5055, 18085
NAME = f"localhost:{PORT}/mfcheck/myfolio"
ROOT = tempfile.mkdtemp(prefix="mfcheck-")
BLOBS, TAGS, KINDS = {}, {}, {}


def sh(*a, ok=True):
    r = subprocess.run(a, capture_output=True, text=True)
    if ok and r.returncode:
        sys.exit(f"{' '.join(a)}\n{r.stdout}{r.stderr}")
    return (r.stdout + ("" if ok else r.stderr)).strip()


class Registry(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        kind, body = "application/json", None
        if path == "/v2/":
            body = b"{}"
        elif path.endswith("/tags/list"):
            body = json.dumps({"tags": list(TAGS)}).encode()
        elif "/manifests/" in path or "/blobs/" in path:
            ref = path.rsplit("/", 1)[1]
            digest = TAGS.get(ref, ref)
            body = BLOBS.get(digest)
            if body and "/manifests/" in path:
                kind = KINDS[digest]
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body or b"")))
        if body and "/manifests/" in path:
            self.send_header("Docker-Content-Digest", digest)
        self.end_headers()
        if self.command == "GET" and body:
            self.wfile.write(body)

    do_HEAD = do_GET

    def handle(self):
        # Docker tries HTTPS first. A clear plain HTTP answer makes it go on without.
        if self.connection.recv(1, socket.MSG_PEEK) == b"\x16":
            self.connection.recv(65536)
            self.connection.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        else:
            super().handle()

    def log_message(self, *a):
        pass


def make(version, broken=False):
    folder = tempfile.mkdtemp(dir=ROOT)
    with open(folder + "/Dockerfile", "w") as f:
        f.write(f"FROM {BASE}\nENV MADE_FOR={version}\nRUN [\"python\", \"-c\", \"open('/srv/app/__init__.py', 'w').write('__version__ = \\\"{version}\\\"\\\\n')\"]\n"
                "LABEL org.opencontainers.image.source=https://github.com/NNVSEK/MyFolio org.opencontainers.image.version=" + version + "\n"
                + ('CMD ["python", "-c", "raise SystemExit(1)"]\n' if broken else ""))
    sh("docker", "build", "-q", "--provenance=false", "-t", f"{NAME}:{version}", folder)


def publish(version, broken=False):
    make(version, broken)
    data = subprocess.run(["docker", "save", f"{NAME}:{version}"], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        for m in t.getmembers():
            if m.isfile() and m.name.startswith("blobs/sha256/"):
                BLOBS["sha256:" + m.name.rsplit("/", 1)[1]] = t.extractfile(m).read()
        top = json.load(t.extractfile("index.json"))["manifests"][0]
    KINDS[top["digest"]] = top["mediaType"]
    TAGS[version] = top["digest"]
    sh("docker", "rmi", f"{NAME}:{version}")  # so the helper really has to download it


def inspect(name):
    return json.loads(sh("docker", "inspect", name))[0]


def page(path="/health"):
    try:
        return urllib.request.urlopen(f"http://127.0.0.1:{APP}{path}", timeout=3).read().decode()
    except OSError:
        return ""


def wait(what, test, seconds=150):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if test():
                return print("ok  ", what, flush=True)
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(1)
    stop(what)


def stop(what):
    said = sh("docker", "logs", "mfcheck-helper", ok=False)
    print(said)
    if os.environ.get("GITHUB_ACTIONS"):  # shown on the run's page
        print("::error::" + what + ": " + said[-900:].replace("%", "%25").replace("\n", "%0A"))
    sys.exit("FAILED: " + what)


def check(what, good):
    print("ok  " if good else "FAIL", what, flush=True)
    if not good:
        stop(what)


def status():
    return json.loads(sh("docker", "exec", "mfcheck-app", "cat", "/data/updates/status.json", ok=False))  # not JSON while it restarts


def ask(word):
    sh("docker", "exec", "mfcheck-app", "python", "-c", f"open('/data/updates/request', 'w').write('{word}')")


def clean():
    names = sh("docker", "ps", "-aq", "--filter", "name=mfcheck").split()
    if names:
        sh("docker", "rm", "-f", *names)
    sh("docker", "network", "rm", "mfcheck-net", ok=False)


def main():
    clean()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Registry)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    make("90.0.0")
    sh("docker", "tag", f"{NAME}:90.0.0", f"{NAME}:latest")
    sh("docker", "network", "create", "mfcheck-net")
    sh("docker", "run", "-d", "--name", "mfcheck-app", "--restart", "unless-stopped", "-p", f"{APP}:8080", "-e", "TZ=Europe/London",
       "--network", "mfcheck-net", "--network-alias", "folio", "--cap-drop", "ALL", "--cap-add", "DAC_OVERRIDE", "--memory", "600m",
       "-v", f"{ROOT}/data:/data", "-v", f"{ROOT}/keys:/keys", f"{NAME}:latest")
    # A second MyFolio on the same computer, which must be left alone.
    sh("docker", "run", "-d", "--name", "mfcheck-other", "-v", f"{ROOT}/data2:/data", "-v", f"{ROOT}/keys2:/keys", f"{NAME}:latest")
    wait("version 90.0.0 is running", lambda: page() == "ok")
    helper = ["docker", "run", "-d", "--name", "mfcheck-helper", "--network", "host", "--no-healthcheck", "--cap-drop", "ALL", "--cap-add", "DAC_OVERRIDE",
              "--security-opt", "no-new-privileges:true", "-e", f"MYFOLIO_IMAGE={NAME}", "-e", "HEALTH_WAIT=90", "-v", "/var/run/docker.sock:/var/run/docker.sock"]
    # Host networking gives a container the computer's name; the helper needs its own to look itself up.
    helper += ["-v", f"{ROOT}/data/updates:/updates", "--hostname", "mfcheck-helper"]
    sh(*helper, f"{NAME}:latest", "python", "-m", "app.updater")
    before, other = inspect("mfcheck-app"), inspect("mfcheck-other")["Id"]

    publish("90.0.1")
    ask("check")
    wait("the helper finds 90.0.1", lambda: status()["latest"] == "90.0.1")
    ask("rm -rf /")
    time.sleep(5)
    check("nothing happens without a real request", inspect("mfcheck-app")["Id"] == before["Id"])

    ask("update")
    wait("90.0.1 is installed", lambda: status()["updated"] == "90.0.1" and page() == "ok")
    after = inspect("mfcheck-app")
    sh("docker", "tag", after["Image"], f"{NAME}:first")
    check("it is a new container from the new image", after["Id"] != before["Id"] and "MADE_FOR=90.0.1" in after["Config"]["Env"])
    check("only one value of each setting", sum(e.startswith("MADE_FOR=") for e in after["Config"]["Env"]) == 1)
    check("your settings are kept", "TZ=Europe/London" in after["Config"]["Env"])
    for key in ("Binds", "PortBindings", "RestartPolicy", "CapDrop", "CapAdd", "Memory", "NetworkMode"):
        check(f"{key} is kept", before["HostConfig"][key] == after["HostConfig"][key])
    check("the network name is kept", "folio" in after["NetworkSettings"]["Networks"]["mfcheck-net"]["Aliases"])
    check("it still follows latest", after["Config"]["Image"] == f"{NAME}:latest")
    check("the same database is used", sh("docker", "exec", "mfcheck-app", "sh", "-c", "ls /data/myfolio.enc.db /keys/database.key").count("/") == 4)
    check("the old container is gone", "before" not in sh("docker", "ps", "-a", "--format", "{{.Names}}"))
    check("the other MyFolio was left alone", inspect("mfcheck-other")["Id"] == other)
    ask("update")
    time.sleep(6)
    check("the same version is not installed twice", inspect("mfcheck-app")["Id"] == after["Id"])

    publish("90.0.2", broken=True)
    ask("update")
    wait("a broken version is noticed", lambda: status()["problem"] == "unhealthy", 200)
    back = inspect("mfcheck-app")
    check("the old version is back", back["Id"] == after["Id"] and back["State"]["Running"])
    wait("and it works", lambda: page() == "ok")

    del TAGS["90.0.2"]
    publish("90.0.3")
    ask("update")
    wait("the old version is stopped", lambda: "before-90.0.3" in sh("docker", "ps", "-a", "--format", "{{.Names}}"))
    sh("docker", "kill", "mfcheck-helper")
    sh("docker", "start", "mfcheck-helper")
    wait("an interrupted update is finished or undone", lambda: page() == "ok" and "before-" not in sh("docker", "ps", "-a", "--format", "{{.Names}}"))

    sh("docker", "rm", "-f", "mfcheck-app")
    sh("docker", "run", "-d", "--name", "mfcheck-app", "-p", f"{APP}:8080", "-v", f"{ROOT}/data3:/data", f"{NAME}:first")
    sh("docker", "rm", "-f", "mfcheck-other", "mfcheck-helper")
    helper[helper.index(f"{ROOT}/data/updates:/updates")] = f"{ROOT}/data3/updates:/updates"
    sh(*helper, f"{NAME}:first", "python", "-m", "app.updater")
    wait("a container without a real keys folder", lambda: page() == "ok" and status()["latest"] == "90.0.3")
    lonely = inspect("mfcheck-app")["Id"]
    ask("update")
    wait("is never replaced, which would delete the key", lambda: status()["problem"] == "folders" and inspect("mfcheck-app")["Id"] == lonely)
    print("ALL PASSED")


try:
    main()
finally:
    clean()
    images = sh("docker", "images", "-q", NAME).split()
    if images:
        sh("docker", "rmi", "-f", *set(images), ok=False)
    shutil.rmtree(ROOT, ignore_errors=True)
