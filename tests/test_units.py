"""不启动平台就能验证的规则。"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from platform_core import catalog, engine, evaluate, grade, hardware, questions, report, results, standard, store  # noqa: E402
from platform_core.util import UserError, load, model_id  # noqa: E402

S = store.DEFAULTS


class Rules(unittest.TestCase):
    def test_model_id(self):
        for bad in ["", "abc", "../x", "a/../b", "a/b/c", "a/b;rm", "-a/b", "a/b\n", None, 3]:
            with self.assertRaises(UserError, msg=repr(bad)):
                model_id(bad)

    def test_launch_flags_are_whitelisted(self):
        base = dict(id="a/b", weights_gb=1, params_b=1)
        catalog.validate(dict(base, extra_args=["--quantization", "awq"]))
        for bad in (["--host", "0.0.0.0"], ["--api-key", "x"], ["--quantization"], ["serve"]):
            with self.assertRaises(UserError):
                catalog.validate(dict(base, extra_args=bad))

    def test_code_answers_are_right(self):
        """读懂代码类：真的运行题目里的代码，核对标准答案。"""
        import contextlib
        import io
        import re
        n = 0
        for q in questions.builtin()["items"]:
            m = re.search(r"```python\n(.*?)```", q["prompt"], re.S)
            if m:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    exec(compile(m.group(1), "q", "exec"), {})
                self.assertEqual(float(out.getvalue().split()[-1]), q["answer"], q["id"])
                n += 1
        self.assertEqual(n, 60)

    def test_questions_are_stable(self):
        a, b, c = questions.builtin(), questions.builtin(), questions.builtin(7)
        self.assertEqual(a, b)
        self.assertNotEqual(a["id"], c["id"])
        self.assertEqual(len({q["id"] for q in a["items"]}), len(a["items"]))
        self.assertEqual(len({q["prompt"] for q in a["items"]}), len(a["items"]))

    def test_grade(self):
        q = dict(kind="number", answer=12)
        for text, ok in [("算一下\n答案：12", 1), ("答案：13", 0), ("答案: **12**。", 1), ("先写答案：5\n改一下\n答案：12", 1), ("答案：1,2", 1), ("答案：12.5", 0)]:
            self.assertEqual(grade.grade(q, text, "stop")[1], ok, text)
        self.assertEqual(grade.grade(q, "答案：12", "length")[0], "truncated")
        self.assertEqual(grade.grade(q, "十二", "stop")[1], 0)

    def test_mcnemar(self):
        self.assertAlmostEqual(grade.mcnemar({1: 1, 2: 1}, {1: 1, 2: 1}), 1)
        a, b = {i: 1 for i in range(10)}, {i: 0 for i in range(10)}
        self.assertAlmostEqual(grade.mcnemar(a, b), 2 / 1024)

    def test_failure_limit_allows_chance(self):
        self.assertGreater(evaluate.too_many(20, 0.2), 5)
        self.assertLess(evaluate.too_many(20, 0.2), 8)

    def test_missing_part_dropped_for_everyone(self):
        def row(name, ppl, joule):
            return dict(id=name, quality=dict(bench=80, ppl=ppl, bleu=50), tps=30, joules={8: joule}, high=None, ttft_ms=100,
                        speed_from="本机实测", fit=dict(state="fit"))
        rows = [row("a", 2.0, 1.0), row("b", None, 1.0)]
        self.assertEqual(results.score_rows(rows, S), {"bleu", "energy"})
        self.assertAlmostEqual(rows[0]["score"], rows[1]["score"])

    def test_score_does_not_depend_on_list(self):
        def row(name, bench):
            return dict(id=name, quality=dict(bench=bench, ppl=2.0, bleu=50), tps=30, joules={8: 1.0}, high=None, ttft_ms=100, speed_from="本机实测", fit=dict(state="fit"))
        one, two = [row("a", 80)], [row("a", 80), row("b", 20)]
        results.score_rows(one, S)
        results.score_rows(two, S)
        self.assertEqual(one[0]["score"], next(r["score"] for r in two if r["id"] == "a"))

    def test_energy_compared_at_same_load(self):
        def row(name, joules):
            return dict(id=name, quality=dict(bench=80, ppl=2.0, bleu=50), tps=30, joules=joules, high=None, ttft_ms=100, speed_from="本机实测", fit=dict(state="fit"))
        rows = [row("a", {1: 9.0, 8: 2.0, 16: 1.0}), row("b", {1: 9.0, 8: 2.0})]
        self.assertIn("energy", results.score_rows(rows, S))
        self.assertEqual({r["joule_level"] for r in rows}, {8})
        self.assertAlmostEqual(rows[0]["score"], rows[1]["score"])
        self.assertNotIn("energy", results.score_rows([row("a", {4: 1.0}), row("b", {8: 1.0})], S))

    def test_three_cards_use_two(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            sim = load(ROOT / "data" / "demo_hardware.json")
            sim["gpus"].append(dict(sim["gpus"][0], index=2, uuid="GPU-2"))
            f = Path(d) / "hw.json"
            f.write_text(json.dumps(sim), "utf-8")
            os.environ["PLATFORM_SIM_HARDWARE"] = str(f)
            try:
                hw = hardware.probe(S)
            finally:
                del os.environ["PLATFORM_SIM_HARDWARE"]
        self.assertEqual((hw["chosen"], hw["class"], round(hw["vram_gib"])), ([0, 1], "2× L20", 90))
        self.assertTrue(any("用不上" in x["title"] for x in hardware.analyse(hw, S, [])))

    def test_process_identity(self):
        old = engine.command_of
        engine.command_of = lambda pid: "python vllm serve /m --served-model-name a/b --port 18000"
        try:
            self.assertTrue(engine.ours(1, "a/b", 18000))
            self.assertFalse(engine.ours(1, "a/b", 1800))
            self.assertFalse(engine.ours(1, "a/bc", 18000))
        finally:
            engine.command_of = old

    def test_readme_matches_code(self):
        """说明里写的例子、权重、门槛和题数，要和代码一致。"""
        ability, score = results.combine(dict(bench=80, bleu=50, ppl=1.6), 60, 1.0, S, {"ppl", "bleu", "energy"})
        self.assertEqual((round(ability, 1), round(score, 1)), (70.5, 69.0))
        w, q = S["weights"], S["quality_weights"]
        share = [w["quality"] * q[k] / 100 for k in ("bench", "bleu", "ppl")] + [w["speed"], w["energy"]]
        text = (ROOT / "README.md").read_text("utf-8")
        for x in share:
            self.assertIn("**%d%%**" % x, text)
        self.assertEqual((sum(share), S["min_tps"], S["max_ttft_ms"]), (100, 15, 3000))
        items = questions.builtin()["items"]
        for n, each in ((35, 5), (105, 15), (280, 40)):
            count = {}
            for x in items[:n]:
                count[x["category"]] = count.get(x["category"], 0) + 1
            self.assertEqual(set(count.values()), {each})
            self.assertEqual(len(count), 7)
        for name in count:
            total = sum(x["category"] == name for x in items)
            self.assertIn("| %s | %d |" % (name, total), text)

    def test_too_big_model(self):
        hw = dict(chosen=[0], vram_gib=24.0)
        m = catalog.validate(dict(id="a/b", weights_gb=32, params_b=32))
        self.assertEqual(catalog.fit(m, hw)["state"], "no")

    def test_code_sets_run_offline(self):
        for name, spec in standard.SETS.items():
            args = standard.command("evalscope", name, "a/b", 1, "/x", 8, 1024, False)
            self.assertEqual("--sandbox" in args, spec[3], name)
        box = standard.SANDBOX["default_config"]
        self.assertFalse(box["network_enabled"] or box["privileged"])

    def test_csv_formula(self):
        self.assertEqual(report.safe("=1+1"), "'=1+1")
        self.assertEqual(report.safe(-3), -3)

    def test_keys_are_hashed(self):
        with tempfile.TemporaryDirectory() as d:
            s = store.Store(d)
            _, key = s.new_key("a", "user")
            self.assertEqual(s.who(key)["role"], "user")
            s.db.execute("pragma wal_checkpoint(truncate)")
            self.assertNotIn(key.encode(), b"".join(p.read_bytes() for p in Path(d).iterdir() if p.is_file()))

    def test_blocked_host(self):
        old = hardware.blocked
        hardware.blocked = lambda: "x"
        try:
            with self.assertRaises(UserError):
                hardware.refuse_blocked()
        finally:
            hardware.blocked = old

    def test_package_is_clean(self):
        """能发给别人的内容里不能有内网地址、密钥和本机数据。"""
        import re
        for f in ROOT.rglob("*"):
            rel = f.relative_to(ROOT).parts
            if f.is_file() and rel[0] not in ("local", "var", "var-demo", "dist", ".claude") and f.suffix in (".py", ".js", ".md", ".json", ".sh", ".service", ".html"):
                t = f.read_text("utf-8")
                if rel[0] != "tests":
                    self.assertFalse(re.search(r"\b(10|192\.168)(\.\d{1,3}){2,3}\b", t), f)
                self.assertFalse(re.search(r"\b(adm|usr)-[\w-]{20,}", t), f)


if __name__ == "__main__":
    unittest.main()
