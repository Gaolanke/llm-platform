"""测一个模型：做题、算困惑度和 BLEU、压测。每道题的结果当场落盘，中断后接着做。"""
import http.client
import json
import math
import random
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from . import grade
from .client import ServiceError
from .engine import DEMO, Engine, StartFailed
from .guard import Guard, disk_low
from .jobs import SkipModel
from .util import clock, digest, dump, mean_sd, now, percentile

FAILED = ("runtime_error", "truncated", "format_error")
NETWORK = (OSError, ValueError, KeyError, ServiceError, http.client.HTTPException)


class Tripped(Exception):
    def __init__(self, kind, text):
        super().__init__(text)
        self.kind = kind


def config(m, s, hw):
    """会影响答题成绩的设置。只有完全一样，才沿用做过的题。"""
    return json.dumps(dict(context=s["max_model_len"], max_tokens=s["max_tokens_thinking"] if m["reasoning_parser"] else s["max_tokens"],
                           parser=m["reasoning_parser"], args=m["extra_args"], vllm=hw["software"].get("vllm")),
                      sort_keys=True, ensure_ascii=False)


def too_many(n, rate):
    """题少时偶尔多错几道很正常，超出随机波动才算异常。"""
    return n * rate + 1.64 * math.sqrt(n * rate * (1 - rate))


class Run:
    def __init__(self, ctx, m, hw, s, kind, suite=None, label=""):
        self.ctx, self.m, self.hw, self.s, self.suite = ctx, m, hw, s, suite
        self.store, self.kind = ctx.store, kind
        self.source = "模拟" if hw.get("simulated") or DEMO else "实测"
        self.config = config(m, s, hw)
        self.id = self.store.insert(
            "runs", job=ctx.id, model=m["id"], kind=kind, label=label, hw_class=hw["class"],
            hw_sig=self.store.remember_hardware(hw), bandwidth=hw["bandwidth"], source=self.source,
            suite=suite["id"] if suite else None, config=self.config, status="running", started=now())
        self.dir = self.store.home / "runs" / ("%06d" % self.id)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.accept_failures = False

    def finish(self, status, note=""):
        self.store.update("runs", self.id, status=status, finished=now(), note=note[:500])
        files = {p.name: digest_file(p) for p in sorted(self.dir.iterdir()) if p.name != "sha256.json"}
        dump(self.dir / "sha256.json", files)

    # ---- 做题 ----
    def reuse(self, ids):
        rows = self.store.rows(
            "select i.* from items i join runs r on r.id=i.run where i.model=? and i.suite=? and r.source=? and r.config=? "
            "and i.status<>'runtime_error' and i.run<>? order by i.run", self.m["id"], self.suite["id"], self.source,
            self.config, self.id)
        found = {r["item"]: r for r in rows if r["item"] in ids}
        have = {r["item"] for r in self.store.rows("select item from items where run=?", self.id)}
        new = [r for k, r in found.items() if k not in have]
        for r in new:
            r["origin"] = r["origin"] or r["run"]
            r["run"] = self.id
        if new:
            cols = list(new[0])
            self.store.many("insert or ignore into items(%s) values(%s)" % (",".join(cols), ",".join("?" * len(cols))),
                            [tuple(r[c] for c in cols) for r in new])

    def one(self, client, q):
        rec = dict(run=self.id, model=self.m["id"], suite=self.suite["id"], item=q["id"], category=q["category"],
                   status="runtime_error", correct=0, prompt_tokens=None, output_tokens=None, thinking_tokens=None,
                   ttft_ms=None, e2e_s=None, answer=None)
        raw = dict(item=q["id"], at=now())
        try:
            limit = json.loads(self.config)["max_tokens"]
            r = client.chat(self.m["id"], q["prompt"], limit)
            if q["kind"] == "translate":
                state = "truncated" if r["finish"] == "length" else "ok" if r["text"].strip() else "format_error"
                correct = None
            else:
                state, correct = grade.grade(q, r["text"], r["finish"])
            rec.update(status=state, correct=correct, answer=r["text"][:4000],
                       **{k: r[k] for k in ("prompt_tokens", "output_tokens", "thinking_tokens", "ttft_ms", "e2e_s")})
            raw.update(r, status=state, correct=correct)
        except NETWORK as e:
            raw["error"] = rec["answer"] = "%s: %s" % (type(e).__name__, str(e)[:300])
            raw["status"] = "runtime_error"
        with self.lock:
            with (self.dir / "raw.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(raw, ensure_ascii=False) + "\n")
            cols = list(rec)
            self.store.run("insert or replace into items(%s) values(%s)" % (",".join(cols), ",".join("?" * len(cols))),
                           *[rec[c] for c in cols])
        return rec["status"]

    def questions(self, engine, guard, n, progress):
        items = self.suite["items"][:n] + [dict(q, category="翻译", kind="translate", answer=q["reference"]) for q in self.suite["bleu"]]
        if self.kind != "accept":  # 验收要考的是刚上线的服务，不能用旧答案
            self.reuse({q["id"] for q in items})
        have = {r["item"]: r["status"] for r in self.store.rows("select item,status from items where run=?", self.id)}
        todo = [q for q in items if have.get(q["id"], "runtime_error") == "runtime_error"]
        if len(todo) < len(items):
            self.ctx.log("%s：%d 道题沿用以前的结果，还要做 %d 道" % (self.m["id"], len(items) - len(todo), len(todo)))
        done = len(items) - len(todo)
        progress(done, len(items))
        fresh = failed = 0
        pool = ThreadPoolExecutor(self.s["concurrency"])
        try:
            queue, active = list(reversed(todo)), set()
            while queue or active:
                self.guarded(guard, engine)
                while queue and len(active) < self.s["concurrency"]:
                    active.add(pool.submit(self.one, engine.client, queue.pop()))
                finished, active = wait(active, timeout=0.5, return_when=FIRST_COMPLETED)
                for f in finished:
                    done, fresh = done + 1, fresh + 1
                    failed += f.result() in FAILED
                if finished:
                    progress(done, len(items))
                if fresh >= 20 and failed > too_many(fresh, self.s["max_fail_rate"]) and not self.accept_failures:
                    raise Tripped("fail", "%s 已做 %d 题，其中 %d 题截断、出错或格式不对，明显高于上限 %.0f%%。可能是参数配错了。"
                                  % (self.m["id"], fresh, failed, self.s["max_fail_rate"] * 100))
        finally:
            for f in active:
                f.cancel()
            pool.shutdown(wait=True)

    def guarded(self, guard, engine):
        self.ctx.check()
        if guard.trip:
            raise Tripped(guard.trip["kind"], guard.trip["text"])
        if not engine.alive():
            raise Tripped("engine", "%s 的服务中途退出了。" % self.m["id"])

    # ---- 困惑度和 BLEU ----
    def language(self, engine, guard):
        self.store.run("delete from metrics where run=? and name in ('ppl','bleu')", self.id)
        if self.suite["ppl"]:
            loss = size = 0
            try:
                for text in self.suite["ppl"]:
                    self.guarded(guard, engine)
                    prefix = "\n"
                    c, usage = engine.client.echo(self.m["id"], prefix + text)
                    a, b = grade.byte_loss(c, usage, prefix, text)
                    loss, size = loss + a, size + b
                self.metric("ppl", math.exp(loss / size), len(self.suite["ppl"]), "按 UTF-8 字节计算")
            except NETWORK as e:
                self.ctx.log("%s 没有算出困惑度：%s" % (self.m["id"], str(e)[:200]))
        if self.suite["bleu"]:
            ref = {q["id"]: q["reference"] for q in self.suite["bleu"]}
            rows = self.store.rows("select item,answer,status from items where run=? and category='翻译'", self.id)
            pairs = [(r["answer"] if r["status"] == "ok" else "", ref[r["item"]]) for r in rows]
            if len(pairs) == len(ref):
                self.metric("bleu", grade.bleu(pairs), len(pairs), "按字切分，最高 4 元")

    def metric(self, name, value, n, detail=""):
        self.store.insert("metrics", run=self.id, model=self.m["id"], name=name, value=value, n=n, detail=detail)

    # ---- 压测 ----
    def load(self, engine, guard, levels, rounds, progress=lambda a, b: None, out_tokens=256):
        """固定输入和输出长度，每次请求开头都不同，避免命中缓存后首字时间虚低。"""
        done = {(r["level"], r["round"]) for r in self.store.rows("select level,round from perf where run=?", self.id)}
        total, k = len(levels) * rounds, 0
        for level in levels:
            if all((level, i) in done for i in range(1, rounds + 1)):
                k += rounds
                continue
            self.burst(engine, level, max(level, 2), out_tokens)  # 预热，不计入成绩
            for i in range(1, rounds + 1):
                self.guarded(guard, engine)
                if (level, i) not in done:
                    t0 = clock()
                    rows = self.burst(engine, level, max(level * 2, 4), out_tokens)
                    t1 = clock()
                    env = guard.window(t0, t1)
                    good = [r for r in rows if r]
                    tokens = sum(r["output_tokens"] or 0 for r in good)
                    speeds = [(r["output_tokens"] - 1) / r["decode_s"] for r in good if r["decode_s"] and (r["output_tokens"] or 0) > 1]
                    tps = tokens / (t1 - t0) if tokens else None
                    ttft = [r["ttft_ms"] for r in good if r["ttft_ms"] is not None]
                    self.store.insert(
                        "perf", run=self.id, model=self.m["id"], level=level, round=i, requests=len(rows),
                        failed=len(rows) - len(good), tps=tps, stream_tps=mean_sd(speeds)[0],
                        ttft_p50=percentile(ttft, 50), ttft_p95=percentile(ttft, 95),
                        e2e_p95=percentile([r["e2e_s"] for r in good], 95), watts=env["watts"],
                        joule_per_token=env["watts"] / tps if env["watts"] and tps else None, temp_c=env["temp"])
                    if not good:
                        raise Tripped("fail", "%s 在 %d 人同时使用时全部请求失败。" % (self.m["id"], level))
                k += 1
                progress(k, total)

    def burst(self, engine, level, count, out_tokens):
        def one(i):
            r = random.Random(time.time_ns() + i)
            words = "".join(r.choice("学校教室图书窗外阳光树木天空海洋城市道路桥梁河流山川春夏秋冬早晚工作研究数据") for _ in range(480))
            try:
                return engine.client.chat(self.m["id"], "编号 %d。请围绕这些字写一篇长文：%s" % (r.randrange(10 ** 9), words),
                                          out_tokens, ignore_eos=True)
            except NETWORK as e:
                self.ctx.log("压测请求失败：%s" % str(e)[:200])
                return None
        with ThreadPoolExecutor(level) as pool:
            return list(pool.map(one, range(count)))


def digest_file(path):
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def session(run, body, unattended=False):
    """启动模型，执行 body(engine, guard)，结束后一定关掉。出问题时先关模型再等人决定。"""
    ctx, m, s = run.ctx, run.m, run.s
    while True:
        engine = None
        try:
            low = disk_low(ctx.store.home, 2)
            if low:
                raise Tripped("disk", low)
            ctx.say("启动 " + m["id"])
            with Guard(s, run.hw["chosen"], run.dir / "gpu.csv") as guard:
                engine = Engine.start(m, s["port_eval"], run.hw, s, ctx.store.home, "eval")
                took = engine.wait(s["startup_s"], ctx.check)
                ctx.log("%s 启动用时 %.0f 秒" % (m["id"], took))
                run.store.run("delete from metrics where run=? and name='load_s'", run.id)
                run.metric("load_s", took, 1)
                return body(engine, guard)
        except StartFailed as e:
            stop(engine)
            engine = None
            if unattended:
                ctx.log(e.log)
                raise SkipModel("%s：%s" % (m["id"], e))
            ctx.ask("%s 启动失败：%s。" % (m["id"], e), detail=e.log)
        except Tripped as e:
            stop(engine)
            engine = None
            if unattended and e.kind in ("fail", "engine"):
                raise SkipModel(str(e))
            options = ("retry", "go", "skip", "abort") if e.kind == "fail" else ("retry", "skip", "abort")
            if ctx.ask(str(e), options) == "go":
                run.accept_failures = True
            elif e.kind == "fail":
                run.store.run("update items set status='runtime_error' where run=? and origin is null and status in "
                              "('truncated','format_error')", run.id)
        finally:
            stop(engine)


def stop(engine):
    if engine:
        engine.stop()


def measure(ctx, m, hw, s, suite, n, levels, rounds, kind="eval", unattended=False, language=True):
    """测一个模型，返回 run 编号。"""
    run = Run(ctx, m, hw, s, kind, suite)

    def body(engine, guard):
        run.questions(engine, guard, n, lambda a, b: ctx.say("%s 做题 %d/%d" % (m["id"], a, b)))
        if language:
            run.language(engine, guard)
        if levels:
            run.load(engine, guard, levels, rounds, lambda a, b: ctx.say("%s 测速 %d/%d" % (m["id"], a, b)))
    try:
        session(run, body, unattended)
    except BaseException as e:
        run.finish("partial", str(e) or type(e).__name__)
        raise
    run.finish("done")
    return run.id
