"""The optional update helper. It runs in its own container (docker-compose.updater.yml), not in the app.

It has access to Docker, so it does one job only: replace the MyFolio container with the newest published
version. The app can ask for that, or for a check, by leaving a small file. It can't choose an image or a version.
"""
import http.client
import json
import os
import re
import socket
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlencode

from . import __version__

SHARED = Path(os.environ.get("UPDATES_DIR", "/updates"))
JOURNAL = Path(os.environ.get("JOURNAL", "/var/lib/myfolio-updater.json"))  # not shared with the app
IMAGE = os.environ.get("MYFOLIO_IMAGE", "ghcr.io/nnvsek/myfolio")
SOURCE = "https://github.com/NNVSEK/MyFolio"
SOCKET = "/var/run/docker.sock"
WAIT = int(os.environ.get("HEALTH_WAIT", "180"))
DAY, HOUR = 86400, 3600


class Failed(Exception):
    """Carries a code that the app turns into a message."""


def log(*words):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *words, flush=True)


def version(text):
    m = re.fullmatch(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})", text or "")
    return tuple(map(int, m.groups())) if m else None


# ---------- Docker ----------

class Connection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET)


def docker(method, path, body=None, ok=(200, 201, 204, 304), timeout=60, **query):
    c = Connection("docker", timeout=timeout)
    try:
        c.request(method, path + ("?" + urlencode(query) if query else ""),
                  json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
    finally:
        c.close()
    if r.status not in ok:
        raise RuntimeError(f"Docker answered {r.status} to {method} {path}: {data[:300].decode(errors='replace')}")
    try:
        return json.loads(data) if data else None
    except ValueError:
        return data.decode(errors="replace")  # a pull answers with one JSON object per line


def inspect(cid):
    return docker("GET", f"/containers/{quote(cid)}/json")


def exists(cid):
    try:
        return inspect(cid)
    except RuntimeError:
        return None


def find_app():
    """The MyFolio container that shares its data folder with this helper."""
    try:
        me = inspect(socket.gethostname())
    except RuntimeError:
        me = {"Id": "", "Mounts": []}
    found = []
    for c in docker("GET", "/containers/json", all="1", filters=json.dumps({"label": [f"org.opencontainers.image.source={SOURCE}"]})):
        d = inspect(c["Id"])
        if d["Id"] != me["Id"] and "app.updater" not in " ".join(d["Config"].get("Cmd") or []) and d["State"]["Running"]:
            found.append(d)
    shared = next((m.get("Source", "").rstrip("/") for m in me["Mounts"] if m["Destination"] == str(SHARED)), "")
    paired = [d for d in found if any(m["Destination"] == "/data" and m.get("Source", "").rstrip("/") + "/updates" == shared for m in d["Mounts"])]
    if len(paired) == 1:
        return paired[0]
    if len(found) == 1 and not paired:
        return found[0]
    raise Failed("many" if found else "missing")


# ---------- the new container ----------

def same_container(old, image_config, image):
    """Settings for a container like the old one. What came from the old image is left to the new image."""
    config, host = dict(old["Config"]), dict(old["HostConfig"])
    config["Env"] = [e for e in config.get("Env") or [] if e not in (image_config.get("Env") or [])]
    config["Labels"] = {k: v for k, v in (config.get("Labels") or {}).items() if (image_config.get("Labels") or {}).get(k) != v}
    config["ExposedPorts"] = {k: v for k, v in (config.get("ExposedPorts") or {}).items() if k not in (image_config.get("ExposedPorts") or {})}
    for key in ("Cmd", "Entrypoint", "WorkingDir", "User", "Healthcheck", "StopSignal", "Shell", "OnBuild"):
        if config.get(key) == image_config.get(key) or not config.get(key):
            config.pop(key, None)
    if old["Id"].startswith(config.get("Hostname") or "-"):
        config.pop("Hostname", None)
    config["Image"] = image
    # Volumes without a name must come along too.
    binds = list(host.get("Binds") or [])
    kept = {b.split(":")[1] for b in binds if ":" in b} | {m["Target"] for m in host.get("Mounts") or []}
    binds += [f"{m['Name']}:{m['Destination']}" for m in old["Mounts"] if m["Type"] == "volume" and m["Destination"] not in kept]
    host["Binds"] = binds
    mode, networks = host.get("NetworkMode") or "default", {}
    if not mode.startswith(("host", "none", "container:")):
        for name, n in (old["NetworkSettings"].get("Networks") or {}).items():
            networks[name] = {} if name == "bridge" else {
                "Aliases": [a for a in n.get("Aliases") or [] if not old["Id"].startswith(a)],
                "IPAMConfig": n.get("IPAMConfig"), "Links": n.get("Links"), "DriverOpts": n.get("DriverOpts")}
    return config | {"HostConfig": host}, networks


def pull(tag):
    try:
        answer = docker("POST", "/images/create", timeout=1800, fromImage=IMAGE, tag=tag)
    except (RuntimeError, OSError) as exc:
        log("download failed:", exc)
        raise Failed("download") from exc
    if '"error"' in (answer if isinstance(answer, str) else json.dumps(answer or {})):
        log("download failed:", str(answer)[-400:])
        raise Failed("download")


def healthy(cid):
    end = time.time() + WAIT
    while time.time() < end:
        found = inspect(cid)
        state = found["State"]
        health = (state.get("Health") or {}).get("Status")
        if health == "healthy":
            return True
        if health == "unhealthy" or state["Status"] in ("exited", "dead") or found.get("RestartCount", 0) > 2:
            return False
        time.sleep(2)
    return False


def put_back(old_id, name, new_id):
    log("putting the old version back")
    if new_id and exists(new_id):
        docker("DELETE", f"/containers/{new_id}", force="1")
    if inspect(old_id)["Name"] != "/" + name:
        docker("POST", f"/containers/{old_id}/rename", name=name)
    docker("POST", f"/containers/{old_id}/start")


def replace(old, target):
    name, old_id = old["Name"].lstrip("/"), old["Id"]
    mounted = {m["Destination"] for m in old["Mounts"]}
    if not {"/data", "/keys"} <= mounted or old["HostConfig"].get("AutoRemove"):
        raise Failed("folders")  # replacing it would delete the data
    pull(target)
    image = f"{IMAGE}:{target}"
    if old["Config"]["Image"] in (IMAGE, f"{IMAGE}:latest"):  # stay on "latest", so Docker Compose agrees
        docker("POST", f"/images/{quote(image, safe='/:')}/tag", repo=IMAGE, tag="latest")
        image = f"{IMAGE}:latest"
    body, networks = same_container(old, docker("GET", f"/images/{old['Image']}/json")["Config"], image)
    first = next(iter(networks), None)
    if first:
        body["NetworkingConfig"] = {"EndpointsConfig": {first: networks[first]}}

    new_id = None
    JOURNAL.write_text(json.dumps({"old": old_id, "name": name, "new": None}))
    try:
        docker("POST", f"/containers/{old_id}/stop", t="30", timeout=90)
        docker("POST", f"/containers/{old_id}/rename", name=f"{name}-before-{target}")
        new_id = docker("POST", "/containers/create", body, name=name)["Id"]
        JOURNAL.write_text(json.dumps({"old": old_id, "name": name, "new": new_id}))
        for other in list(networks)[1:]:
            docker("POST", f"/networks/{quote(other)}/connect", {"Container": new_id, "EndpointConfig": networks[other]})
        docker("POST", f"/containers/{new_id}/start")
        if not healthy(new_id):
            raise RuntimeError("the new version did not become healthy")
    except Exception as exc:
        log("update failed:", exc)
        put_back(old_id, name, new_id)
        JOURNAL.unlink()
        raise Failed("unhealthy") from exc
    finish(old_id, old["Image"])


def finish(old_id, old_image=None):
    docker("DELETE", f"/containers/{old_id}")
    JOURNAL.unlink()
    if old_image:
        try:
            docker("DELETE", f"/images/{old_image}")
        except RuntimeError as exc:
            log("the old image was kept:", exc)


def recover():
    """If this helper was stopped in the middle of an update, finish it or undo it."""
    if not JOURNAL.exists():
        return None
    j = json.loads(JOURNAL.read_text())
    old, new = exists(j["old"]), exists(j["new"] or j["name"])
    if new and new["Id"] == j["old"]:
        new = None  # it was stopped before the new container was made
    if new and (not old or healthy(new["Id"])):
        if old:
            docker("DELETE", f"/containers/{j['old']}")
        JOURNAL.unlink()
        return "done"
    put_back(j["old"], j["name"], new and new["Id"])
    JOURNAL.unlink()
    return "unhealthy"


# ---------- the newest version ----------

def newest():
    """The highest version that has a published image."""
    host, name = IMAGE.split("/", 1)
    base = ("http://" if host.startswith("localhost:") else "https://") + host

    def get(url, headers=None):
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=30) as r:  # nosec B310
            return json.loads(r.read(2_000_000))
    headers = {}
    if host == "ghcr.io":
        headers["Authorization"] = "Bearer " + get(f"{base}/token?scope=repository:{name}:pull")["token"]
    tags = [t for t in get(f"{base}/v2/{name}/tags/list?n=1000", headers)["tags"] if version(t)]
    return max(tags, key=version) if tags else None


# ---------- talking to the app ----------

def tell(status):
    part = SHARED / "status.part"
    part.unlink(missing_ok=True)
    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as f:
        json.dump(status | {"seen": time.time(), "helper": __version__}, f)
    os.replace(part, SHARED / "status.json")


def asked():
    """'update', 'check' or None. Anything else in the file is ignored."""
    path, word = SHARED / "request", ""
    if not path.exists() and not path.is_symlink():
        return None
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            word = f.read(20).strip().decode("ascii", "replace")
    except OSError as exc:  # a link, a folder: not from the app as we know it
        log("ignored a request that is not a plain file:", exc)
    path.rmdir() if path.is_dir() and not path.is_symlink() else path.unlink()
    return word if word in ("update", "check") else None


def work(status, job):
    status["problem"] = ""
    try:
        status["latest"] = newest() or status["latest"]
        status["checked"] = time.time()
    except Exception as exc:
        log("could not look for a new version:", exc)
        status["problem"] = "check"
        return
    if job != "update":
        return
    try:
        app = find_app()
        image = docker("GET", f"/images/{app['Image']}/json")["Config"]
        have = version((image.get("Labels") or {}).get("org.opencontainers.image.version"))
        if not status["latest"] or (have and version(status["latest"]) <= have):
            return
        log("updating", app["Name"], "to", status["latest"])
        tell(status | {"state": "updating"})
        replace(app, status["latest"])
        log("updated to", status["latest"])
        status["updated"] = status["latest"]
    except Failed as exc:
        status["problem"] = str(exc)
        log("not updated:", exc)
    except Exception as exc:
        status["problem"] = "error"
        log("not updated:", exc)


def main():
    SHARED.mkdir(parents=True, exist_ok=True)
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    status = {"state": "idle", "latest": "", "checked": 0, "problem": "", "updated": ""}
    log("MyFolio update helper", __version__, "for", IMAGE)
    try:
        result = recover()
        status["problem"] = result if result == "unhealthy" else ""
    except Exception as exc:
        log("could not recover the last update:", exc)
        status["problem"] = "error"
    try_at = told = 0
    while True:
        job = asked()
        if job or time.time() >= try_at:
            keep = status["problem"] if not job else ""
            work(status, job or "check")
            status["problem"] = status["problem"] or keep
            try_at = time.time() + (HOUR if status["problem"] == "check" else DAY)
            told = 0
        if time.time() - told > 30:
            tell(status)
            told = time.time()
        time.sleep(2)


if __name__ == "__main__":
    main()
