"""真实模式的代码路径：用仿造的 nvidia-smi、vllm、modelscope、evalscope 命令代替真东西。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from helper import ROOT, Site

A, B = "Qwen/Qwen3-32B-FP8", "Shanghai_AI_Laboratory/internlm3-8b-instruct"

SMI = '''
import os, sys
state = os.environ["FAKE_DIR"]
if "--query-compute-apps" in " ".join(sys.argv):
    f = os.path.join(state, "busy")
    print(open(f).read() if os.path.exists(f) else "", end="")
else:
    for i in (0, 1):
        print("%d, GPU-%d, NVIDIA L20, 46068, 5, 550.1, 41, 36.5, 275, 275, 0, [N/A], 0, 16, 16, Enabled" % (i, i))
'''
VLLM = '''
import json, os, sys
a = sys.argv[1:]
with open(os.path.join(os.environ["FAKE_DIR"], "vllm.args"), "a") as f:
    f.write(json.dumps(dict(args=a, gpus=os.environ.get("CUDA_VISIBLE_DEVICES"), offline=os.environ.get("HF_HUB_OFFLINE"))) + "\\n")
assert a[0] == "serve" and os.path.isfile(os.path.join(a[1], "config.json"))
sys.path.insert(0, os.environ["FAKE_ROOT"])
sys.argv = ["x", "--model", a[a.index("--served-model-name") + 1], "--port", a[a.index("--port") + 1]]
from platform_core import mock_server
mock_server.main()
'''
MODELSCOPE = '''
import json, os, sys
a = sys.argv[1:]
assert a[0] == "download"
d = a[a.index("--local_dir") + 1]
flag = os.path.join(os.environ["FAKE_DIR"], "tried")
open(os.path.join(d, "config.json"), "w").write("{}")
open(os.path.join(d, "model.safetensors.index.json"), "w").write(json.dumps(dict(weight_map=dict(a="1.safetensors", b="2.safetensors"))))
open(os.path.join(d, "1.safetensors"), "w").write("x")
if not os.path.exists(flag):   # 第一次断线
    open(flag, "w").close(); sys.exit(1)
open(os.path.join(d, "2.safetensors"), "w").write("x")
'''
EVALSCOPE = '''
import json, os, sys, urllib.request
a = sys.argv[1:]
with open(os.path.join(os.environ["FAKE_DIR"], "evalscope.args"), "a") as f:
    f.write(json.dumps(a) + "\\n")
val = lambda k: a[a.index(k) + 1]
assert val("--model") in urllib.request.urlopen(val("--api-url") + "/models").read().decode()
name = val("--datasets")
if name == "bbh":
    sys.exit("模拟下载题集失败")
d = os.path.join(val("--work-dir"), "reports", val("--model-id"))
os.makedirs(d, exist_ok=True)
ident = dict(name="accuracy", aggregation="mean")
json.dump(dict(schema_version=2, primary_metric_identity=ident, metrics=[
    dict(identity=dict(name="other", aggregation="mean"), score=0.1, num=9), dict(identity=ident, score=0.625, num=312)]),
    open(os.path.join(d, name + ".json"), "w"))
'''


class Real(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = cls.root = Path(cls.tmp.name)
        (root / "bin").mkdir()
        for name, code in (("nvidia-smi", SMI), ("vllm", VLLM), ("modelscope", MODELSCOPE), ("evalscope", EVALSCOPE)):
            f = root / "bin" / name
            f.write_text("#!%s\n%s" % (sys.executable, code), "utf-8")
            f.chmod(0o755)
        for m in (A, B):
            d = root / "models" / m.replace("/", "__")
            d.mkdir(parents=True)
            (d / "config.json").write_text("{}")
            (d / "model.safetensors").write_text("x")
        env = dict(PATH="%s:%s" % (root / "bin", os.environ["PATH"]), FAKE_DIR=str(root), FAKE_ROOT=str(ROOT))
        cls.s = Site(env, op="serve")
        cls.s.post("/api/settings", models_root=str(root / "models"), min_free_gb=1)

    @classmethod
    def tearDownClass(cls):
        cls.s.close()
        cls.tmp.cleanup()

    def read(self, name):
        return [json.loads(x) for x in (self.root / name).read_text().splitlines()]

    def test_1_hardware(self):
        d = self.s.get("/api/hardware?fresh=1")
        self.assertEqual(d["hardware"]["class"], "2× L20")
        self.assertIsNone(d["hardware"]["gpus"][0]["fan_pct"])  # [N/A] 要当成读不到，不能当 0
        self.assertFalse(d["hardware"]["simulated"])
        self.assertFalse(self.s.get("/api/state")["demo"])

    def test_2_deploy_and_args(self):
        s = self.s
        j = s.run("deploy", model=A, questions=7, levels=[1], rounds=1)
        self.assertEqual(j["status"], "done", j["message"] + j["log"])
        got = self.read("vllm.args")[-1]
        text = " ".join(got["args"])
        for part in ("--host 127.0.0.1", "--tensor-parallel-size 2", "--reasoning-parser qwen3", "--max-model-len 16384", "--generation-config vllm"):
            self.assertIn(part, text)
        self.assertEqual((got["gpus"], got["offline"]), ("0,1", "1"))
        self.assertEqual(s.get("/api/runs")["rows"][0]["source"], "实测")
        self.assertNotIn("演示数据", s.get("/api/report?name=" + "%E9%AA%8C%E6%94%B6%E6%8A%A5%E5%91%8A-" + "%d.md" % j["id"])["text"])
        self.assertEqual(s.run("stop")["status"], "done")

    def test_3_other_program_on_gpu(self):
        s = self.s
        (self.root / "busy").write_text("4242, /usr/bin/python3, 30000, GPU-0\n")
        try:
            j = s.run("deploy", model=A)
            self.assertEqual(j["status"], "failed")
            self.assertIn("4242", j["message"])
            jid = s.submit("evaluate", models=[B], questions=5, levels=[1], rounds=1)
            j = s.wait(jid, ("waiting",))
            self.assertIn("4242", j["question"]["text"])
        finally:
            (self.root / "busy").unlink()
        s.post("/api/job/answer", id=jid, choice="retry")
        self.assertEqual(s.wait(jid)["status"], "done")

    def test_4_standard_sets(self):
        s = self.s
        j = s.run("standard", models=[B], sets=["ceval", "bbh", "humaneval", "live_code_bench"])
        self.assertEqual(j["status"], "done", j["message"] + j["log"])
        r = j["result"]
        self.assertEqual([(x["set"], x["score"], x["n"]) for x in r["table"]], [("C-Eval 中文综合", 62.5, 312)])
        self.assertEqual(len(r["skipped"]), 3)  # bbh 失败；两个写代码的没有 Docker
        args = self.read("evalscope.args")[0]
        self.assertEqual(args[args.index("--limit") + 1], "6")  # 312 题 ÷ 52 科
        self.assertTrue(args[args.index("--api-url") + 1].startswith("http://127.0.0.1:"))
        self.assertTrue(self.s.get("/api/board")["standard"])

    def test_5_download_resumes(self):
        s = self.s
        m = "ZhipuAI/GLM-4-32B-0414"
        s.post("/api/model", id="me/tiny-model", weights_gb=0.001, params_b=0.1)
        j = s.run("download", model="me/tiny-model")
        self.assertEqual(j["status"], "done", j["message"] + j["log"])
        self.assertIn("没有下完", j["log"])
        row = next(r for r in s.get("/api/board")["rows"] if r["id"] == "me/tiny-model")
        self.assertTrue(row["downloaded"])
        s.post("/api/settings", min_free_gb=900000)
        j = s.run("download", model=m)
        self.assertIn("磁盘不够", j["message"])
        s.post("/api/settings", min_free_gb=1)

    def test_6_remove_and_restore(self):
        s, path = self.s, self.root / "models" / B.replace("/", "__")
        self.assertEqual(s.call("POST", "/api/weights/remove", dict(id=B, confirm="错的"))[0], 400)
        name = s.post("/api/weights/remove", id=B, confirm=B)["name"]
        self.assertFalse(path.exists())
        self.assertEqual(s.get("/api/trash")["rows"][0]["model"], B)
        self.assertEqual(s.call("POST", "/api/weights/purge", dict(name="../models", confirm=B))[0], 400)
        s.post("/api/weights/restore", name=name)
        self.assertTrue((path / "model.safetensors").exists())
        link = self.root / "models" / A.replace("/", "__")
        real = self.root / "elsewhere"
        link.rename(real)
        link.symlink_to(real)  # 模型目录是链接时不碰
        self.assertEqual(s.call("POST", "/api/weights/remove", dict(id=A, confirm=A))[0], 400)
        self.assertTrue((real / "config.json").exists())
        link.unlink()
        real.rename(link)


if __name__ == "__main__":
    unittest.main()
