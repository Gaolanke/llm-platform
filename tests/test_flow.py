"""用假模型把整个流程走一遍。"""
import io
import json
import time
import unittest
import zipfile

from helper import Site

SMALL = "Shanghai_AI_Laboratory/internlm3-8b-instruct"
CODER = "Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8"
SLOW = "LLM-Research/gemma-3-27b-it"
QWEN = "Qwen/Qwen3-32B-FP8"


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Site(dict(PLATFORM_DEMO_FAIL="Qwen/Qwen3-32B"))

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def test_1_select_then_deploy(self):
        s = self.s
        names = [r["id"] for r in s.get("/api/board")["rows"]]
        self.assertEqual(len(names), 15)
        names.remove("Qwen/Qwen3-32B")
        j = s.run("select", models=names, plan=[14, 28, 56], levels=[1, 4], rounds=2, level=4)
        self.assertEqual(j["status"], "done", j["message"] + j["log"][-1500:])
        r = j["result"]
        self.assertTrue(r["pick"])
        acts = {(x["model"], x["action"]) for x in r["steps"]}
        self.assertIn((SLOW, "不测"), acts)  # 参考数据只有 12.5，达不到 15
        self.assertLess(r["asked"], r["full"])
        rows = {x["id"]: x for x in s.get("/api/board")["rows"]}
        self.assertEqual(rows[r["pick"]]["quality"]["n"], 56)
        self.assertEqual(rows[r["pick"]]["speed_from"], "本机模拟")
        text = s.get("/api/report?name=%E9%80%89%E5%9E%8B%E6%8A%A5%E5%91%8A-" + "%d.md" % j["id"])["text"]
        self.assertIn("演示数据", text)

        # 晋级的模型只补做新题，旧题沿用
        runs = [x for x in s.get("/api/runs")["rows"] if x["model"] == r["pick"] and x["kind"] == "select"]
        self.assertEqual([x["items"] for x in runs][::-1], [14 + 16, 28 + 16, 56 + 16])

        d = s.run("deploy", model=r["pick"], questions=14, levels=[1, 4], rounds=2)
        self.assertEqual(d["status"], "done", d["message"] + d["log"][-1500:])
        dep = s.get("/api/state")["deployment"]
        self.assertEqual(dep["model"], r["pick"])
        self.assertEqual(len(dep["verify"]["checks"]), 4)
        self.assertEqual(dep["verify"]["quality"]["n"], 14)  # 验收重新做题，不用选型时的旧答案
        raw = (s.home / "runs" / ("%06d" % dep["verify"]["run"]) / "raw.jsonl").read_text("utf-8").splitlines()
        self.assertEqual(len(raw), 14 + 16)

        # 改了会影响成绩的设置：旧成绩还能看，但要注明，不和新成绩混用
        s.post("/api/settings", max_tokens=900)
        row = next(x for x in s.get("/api/board")["rows"] if x["id"] == SMALL)
        self.assertTrue(row["old"])
        s.post("/api/settings", max_tokens=1024)
        self.assertFalse(next(x for x in s.get("/api/board")["rows"] if x["id"] == SMALL)["old"])

        # 普通用户能对话、能看推荐，不能改东西
        user = s.post("/api/keys", name="同学", role="user")
        code, out = s.call("POST", "/v1/chat/completions", dict(messages=[dict(role="user", content="你好")]), user["key"])
        self.assertEqual(code, 200)
        self.assertTrue(out["choices"][0]["message"]["content"])
        self.assertGreater(next(k for k in s.get("/api/keys")["rows"] if k["id"] == user["id"])["tokens"], 0)
        code, out = s.call("POST", "/v1/chat/completions", dict(stream=True, messages=[dict(role="user", content="你好")]), user["key"])
        self.assertTrue(out.strip().endswith(b"[DONE]"))
        self.assertEqual(s.call("GET", "/api/board", key=user["key"])[0], 200)
        self.assertEqual(s.call("POST", "/api/job", dict(kind="stop"), user["key"])[0], 400)
        self.assertEqual(s.call("GET", "/api/keys", key=user["key"])[0], 400)
        self.assertEqual(s.call("GET", "/api/export", key=user["key"])[0], 400)
        self.assertIsNone(s.call("GET", "/api/state", key=user["key"])[1]["settings"])
        s.post("/api/keys/revoke", id=user["id"])
        self.assertEqual(s.call("GET", "/api/state", key=user["key"])[0], 401)

        # 服务正在用时，不勾选就不能打断
        j = s.run("evaluate", models=[SMALL], questions=7, levels=[1], rounds=1)
        self.assertEqual(j["status"], "failed")
        self.assertIn("正在给大家提供服务", j["message"])
        j = s.run("evaluate", models=[SMALL], questions=7, levels=[1], rounds=1, pause_service=True)
        self.assertEqual(j["status"], "done", j["message"])
        self.assertEqual(s.get("/api/state")["deployment"]["model"], r["pick"])  # 测完自动恢复

        # 新模型起不来，自动换回旧的
        j = s.run("deploy", model="Qwen/Qwen3-32B")
        self.assertEqual(j["status"], "failed")
        self.assertIn("已换回", j["message"])
        self.assertIn("显存不够", j["message"])
        self.assertEqual(s.get("/api/state")["deployment"]["model"], r["pick"])

        # 调优对照
        before = next(x for x in s.get("/api/board")["rows"] if x["id"] == r["pick"])
        a = s.run("tune", label="风扇自动", level=4, rounds=4)["result"]["run"]
        b = s.run("tune", label="风扇 30%", level=4, rounds=4)["result"]["run"]
        c = s.get("/api/compare?a=%d&b=%d" % (a, b))["rows"][0]
        self.assertEqual(c["rounds"], [4, 4])
        self.assertTrue(0 < c["p"] <= 1)
        now = next(x for x in s.get("/api/board")["rows"] if x["id"] == r["pick"])
        self.assertAlmostEqual(now["tps"], before["tps"])  # 调优测的是多人速度，不能改掉单人速度和推荐

        # 平台重启后，服务还在
        pid = s.get("/api/deployments")["rows"][0]["id"]
        s.kill()
        s.start()
        self.assertEqual(s.get("/api/state")["deployment"]["id"], pid)
        z = zipfile.ZipFile(io.BytesIO(s.get("/api/export")))
        self.assertIn("items.csv", z.namelist())
        self.assertFalse(any("key" in n for n in z.namelist()))
        self.assertEqual(s.run("stop")["status"], "done")
        self.assertIsNone(s.get("/api/state")["deployment"])


class Trouble(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Site(dict(PLATFORM_DEMO_FAIL="Qwen/Qwen3-32B"))

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def heat(self, temp):
        d = json.loads(self.s.hw.read_text("utf-8"))
        d["force_temp"] = temp
        self.s.hw.write_text(json.dumps(d), "utf-8")

    def test_start_failure_waits_for_person(self):
        s = self.s
        jid = s.submit("evaluate", models=["Qwen/Qwen3-32B", SMALL], questions=7, levels=[1], rounds=1)
        j = s.wait(jid, ("waiting", "failed", "done"))
        self.assertEqual(j["status"], "waiting")
        self.assertIn("显存不够", j["question"]["text"])
        self.assertEqual(s.call("POST", "/api/job/answer", dict(id=jid, choice="go"))[0], 400)
        s.post("/api/job/answer", id=jid, choice="skip")
        j = s.wait(jid)
        self.assertEqual((j["status"], j["result"]["done"]), ("done", [SMALL]))

    def test_unattended_skips_start_failure(self):
        j = self.s.run("evaluate", models=["Qwen/Qwen3-32B", CODER], questions=7, levels=[1], rounds=1, unattended=True)
        self.assertEqual(j["result"]["done"], [CODER])
        self.assertEqual(j["result"]["skipped"][0][0], "Qwen/Qwen3-32B")

    def test_hot_gpu_stops_and_resumes(self):
        s = self.s
        jid = s.submit("evaluate", models=[QWEN], questions=280, levels=[1], rounds=1)
        until = time.time() + 30
        while time.time() < until and "做题" not in s.get("/api/job?id=%d" % jid)["message"]:
            time.sleep(0.05)
        self.heat(91)
        try:
            j = s.wait(jid, ("waiting", "done", "failed"))
            self.assertEqual(j["status"], "waiting", j["message"])
            self.assertIn("温度", j["question"]["text"])
        finally:
            self.heat(None)
        run = next(r for r in s.get("/api/runs")["rows"] if r["model"] == QWEN)
        self.assertGreater(run["items"], 0)
        s.post("/api/job/answer", id=jid, choice="retry")
        self.assertEqual(s.wait(jid)["status"], "done")
        raw = (s.home / "runs" / ("%06d" % run["id"]) / "raw.jsonl").read_text("utf-8").splitlines()
        self.assertEqual(len(raw), 296)  # 280 道题加 16 句翻译，没有重做

class Recover(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Site()

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def test_crash_and_rerun(self):
        s = self.s
        jid = s.submit("evaluate", models=[CODER], questions=300, levels=[1], rounds=1)
        until = time.time() + 30
        while time.time() < until and "做题" not in s.get("/api/job?id=%d" % jid)["message"]:
            time.sleep(0.05)
        time.sleep(0.3)
        s.kill(hard=True)
        s.start()
        j = s.get("/api/job?id=%d" % jid)
        self.assertEqual(j["status"], "interrupted")
        old = next(r for r in s.get("/api/runs")["rows"] if r["model"] == CODER)
        again = s.post("/api/job/again", id=jid)["id"]
        j = s.wait(again)
        self.assertEqual(j["status"], "done", j["message"] + j["log"][-800:])
        self.assertGreater(old["items"], 0)
        self.assertIn("沿用以前的结果", j["log"])

    def test_bad_input(self):
        s = self.s
        for kind, params in [("evaluate", dict(models=[])), ("evaluate", dict(models=["../../etc"])), ("deploy", dict(model="a/b; rm")),
                             ("select", dict(models=[SMALL], plan=[50, 20])), ("evaluate", dict(models=[SMALL], levels=[0])),
                             ("standard", dict(models=[SMALL], sets=["nope"])), ("format", {}), ("tune", dict(label=""))]:
            self.assertEqual(s.call("POST", "/api/job", dict(kind=kind, params=params))[0], 400, (kind, params))
        for bad in [dict(models_root="/"), dict(models_root="relative"), dict(max_temp_c=120), dict(gpu_memory_utilization=1.5),
                    dict(nope=1), dict(notify_url="http://x"), dict(port_eval=80), dict(weights=dict(quality=0, speed=0, energy=0))]:
            self.assertEqual(s.call("POST", "/api/settings", bad)[0], 400, bad)
        self.assertEqual(s.call("POST", "/api/model", dict(id="me/x", weights_gb=5, params_b=5, extra_args=["--host", "0.0.0.0"]))[0], 400)
        self.assertEqual(s.call("GET", "/api/report?name=../../platform.db")[0], 400)
        self.assertEqual(s.call("GET", "/api/state", key="wrong")[0], 401)


if __name__ == "__main__":
    unittest.main()
