import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Site:
    """启动一个演示模式的平台，供测试使用。"""

    def __init__(self, env=None, home=None, op="demo"):
        self.op = op
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(home or self.tmp.name) / "data"
        self.hw = Path(self.tmp.name) / "hw.json"
        self.hw.write_text((ROOT / "data" / "demo_hardware.json").read_text("utf-8"), "utf-8")
        self.env = dict(os.environ, PLATFORM_SPEEDUP="60", PYTHONDONTWRITEBYTECODE="1")
        if op == "demo":
            self.env["PLATFORM_SIM_HARDWARE"] = str(self.hw)
        self.env.update(env or {})
        self.start()
        self.post("/api/settings", port_eval=free_port(), port_serve=free_port(), sample_s=0.2)

    def start(self):
        self.port = free_port()
        self.log = open(Path(self.tmp.name) / "out.log", "ab")
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), self.op, "--port", str(self.port), "--data", str(self.home)],
                                     stdout=self.log, stderr=self.log, env=self.env)
        until = time.time() + 20
        while time.time() < until:
            f = self.home / "admin.key"
            if f.exists() and f.read_text().strip():
                self.key = f.read_text().strip()
                try:
                    self.get("/api/state")
                    return
                except OSError:
                    pass
            if self.proc.poll() is not None:
                break
            time.sleep(0.05)
        raise RuntimeError("平台没有启动：" + (Path(self.tmp.name) / "out.log").read_text())

    def kill(self, hard=False):
        self.proc.kill() if hard else self.proc.terminate()
        self.proc.wait(timeout=70)
        self.log.close()

    def close(self):
        if self.proc.poll() is None:
            try:
                if self.get("/api/state")["deployment"]:
                    self.run("stop")
            except Exception:
                pass
            self.kill()
        self.tmp.cleanup()

    def call(self, method, path, data=None, key=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), method=method,
                                     data=None if data is None else json.dumps(data).encode(),
                                     headers={"X-Access-Key": self.key if key is None else key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return r.status, json.loads(raw) if "json" in r.headers["Content-Type"] else raw
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def get(self, path):
        code, d = self.call("GET", path)
        if code != 200:
            raise AssertionError(d)
        return d

    def post(self, path, **d):
        code, r = self.call("POST", path, d)
        if code != 200:
            raise AssertionError(r)
        return r

    def submit(self, kind, **params):
        return self.post("/api/job", kind=kind, params=params)["id"]

    def wait(self, jid, states=("done", "failed", "cancelled", "interrupted"), seconds=90):
        until = time.time() + seconds
        while time.time() < until:
            j = self.get("/api/job?id=%d" % jid)
            if j["status"] in states:
                return j
            if j["status"] == "waiting":
                raise AssertionError("任务停下来等人决定：%s\n%s" % (j["question"]["text"], j["log"][-800:]))
            time.sleep(0.1)
        raise AssertionError("等太久了：%s\n%s" % (j["message"], j.get("log", "")[-1500:]))

    def run(self, kind, **params):
        return self.wait(self.submit(kind, **params))
