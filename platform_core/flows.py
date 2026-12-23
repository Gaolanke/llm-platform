"""各种任务的完整流程。"""
import json
import math
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from . import catalog, evaluate, hardware, questions, report, results, standard
from .engine import DEMO, Engine, StartFailed
from .evaluate import stop
from .guard import Guard, disk_low
from .jobs import SkipModel
from .util import UserError, check, dump, load, model_id, now, slug


class Platform:
    """把配置、模型目录和题库放在一起，网页和任务都从这里取。"""

    def __init__(self, store):
        self.store = store
        self.suites_dir = store.home / "suites"
        self.suites_dir.mkdir(exist_ok=True)
        base = questions.builtin()
        self.default_suite = base["id"]
        if not (self.suites_dir / (base["id"] + ".json")).exists():
            dump(self.suites_dir / (base["id"] + ".json"), base)
        os.environ["PLATFORM_DEMO_SUITES"] = str(self.suites_dir)
        self.source = "模拟" if DEMO else "实测"

    def models(self):
        rows = {m["id"]: m for m in catalog.builtin()}
        rows.update({m["id"]: m for m in self.store.custom_models()})
        return list(rows.values())

    def model(self, name):
        m = next((x for x in self.models() if x["id"] == model_id(name)), None)
        check(m, "模型目录里没有 %s，请先添加" % name)
        return m

    def suite(self, sid=None):
        sid = sid or self.default_suite
        check(isinstance(sid, str) and sid.replace("-", "").isalnum(), "题库编号不对")
        s = load(self.suites_dir / (sid + ".json"))
        check(s, "没有这个题库")
        return s

    def suites(self):
        out = []
        for p in sorted(self.suites_dir.glob("*.json")):
            s = load(p)
            out.append(dict(id=s["id"], name=s["name"], items=len(s["items"]), default=s["id"] == self.default_suite))
        return sorted(out, key=lambda x: not x["default"])

    def add_suite(self, name, text):
        s = questions.custom(name, text)
        dump(self.suites_dir / (s["id"] + ".json"), s)
        return s["id"]

    def hardware(self):
        return hardware.probe(self.store.settings())

    def ready(self, name):
        path = catalog.locate(self.store.settings()["models_root"], name)
        return DEMO or bool(path and catalog.complete(path))

    # ---- 部署状态 ----
    def deployment(self):
        d = self.store.one("select * from deployments where status='running' order by id desc limit 1")
        if not d:
            return None
        e = Engine(d["model"], d["port"], d["pid"], self.store.home / "logs" / ("serve-%s.log" % slug(d["model"])))
        if not e.alive():
            self.store.update("deployments", d["id"], status="failed", stopped=now(), message="服务进程意外退出")
            return None
        d["engine"] = e
        return d


def busy_gpus(p, s, allow=()):
    """选中的显卡上有别人的程序时先停下来问，不替别人关。"""
    chosen = s["gpu_indices"]
    uuids = {g["uuid"] for g in hardware.query_gpus() if not chosen or g["index"] in chosen}
    return [x for x in hardware.gpu_processes() if x["pid"] not in allow and (not x.get("uuid") or x["uuid"] in uuids)]


def prepare(ctx, p, need_idle=True):
    """占用显卡之前的检查。返回 (硬件, 设置, 恢复服务的函数)。"""
    hardware.refuse_blocked()
    s, hw = ctx.store.settings(), p.hardware()
    check(hw["chosen"], "没有找到可用的 NVIDIA 显卡")
    restore = lambda: None
    d = p.deployment()
    if d and need_idle:
        check(ctx.params.get("pause_service"), "%s 正在给大家提供服务，测试会让它中断。请勾选“测试期间暂停服务”后再运行" % d["model"])
        ctx.log("暂停正在运行的服务 " + d["model"])
        d["engine"].stop()
        ctx.store.update("deployments", d["id"], status="stopped", stopped=now(), message="为测试暂停")

        def restore():
            ctx.say("恢复原来的服务 " + d["model"])
            try:
                serve(ctx, p, p.model(d["model"]), s, hw, "测试结束后恢复")
            except UserError as e:
                ctx.log("没能恢复服务：%s" % e)
                p_note = "测试已完成，但原来的服务 %s 没有恢复，请到部署页重新启动" % d["model"]
                ctx.m.notify(p_note)
                ctx.log(p_note)
    try:
        for _ in range(15 if d and need_idle else 0):  # 刚停下的服务要过几秒才会放开显卡
            if not busy_gpus(p, s):
                break
            time.sleep(1)
        while need_idle:
            others = busy_gpus(p, s)
            if not others:
                break
            ctx.ask("显卡上还有别的程序：%s。现在测，结果会不准。请先让它们停下来，再点重试。"
                    % "、".join("%s（进程 %d）" % (x["name"], x["pid"]) for x in others[:5]), ("retry", "abort"))
    except BaseException:
        restore()
        raise
    return hw, s, restore


def pick_models(p, names):
    check(isinstance(names, list) and 1 <= len(names) <= 60 and len(set(names)) == len(names), "请选择要测的模型")
    return [p.model(n) for n in names]


def missing(p, models):
    return [m["id"] for m in models if not p.ready(m["id"])]


def flow_evaluate(ctx, p):
    q = ctx.params
    models, suite = pick_models(p, q["models"]), p.suite(q.get("suite"))
    gone = missing(p, models)
    check(not gone, "这些模型还没有下载好：" + "、".join(gone))
    hw, s, restore = prepare(ctx, p)
    done, skipped = [], []
    try:
        for i, m in enumerate(models):
            ctx.say("准备 " + m["id"], i, len(models))
            try:
                evaluate.measure(ctx, m, hw, s, suite, q["questions"], q["levels"], q["rounds"], unattended=q.get("unattended"))
                done.append(m["id"])
            except SkipModel as e:
                skipped.append([m["id"], str(e)])
        ctx.say("整理结果", len(models), len(models))
    finally:
        restore()
    check(done, "没有一个模型测成功：" + "；".join(x[1] for x in skipped))
    return dict(summary="测完 %d 个模型%s" % (len(done), "，跳过 %d 个" % len(skipped) if skipped else ""), done=done, skipped=skipped,
                suite=suite["id"])


def flow_select(ctx, p):
    """三档摸底，再逐轮淘汰：题目先少后多，表现差的早点退出，把时间留给分数接近的。"""
    q = ctx.params
    models, suite = pick_models(p, q["models"]), p.suite(q.get("suite"))
    rounds = [min(n, len(suite["items"])) for n in q["plan"]]
    hw, s, restore = prepare(ctx, p)
    s.update({k: q[k] for k in ("min_tps", "max_ttft_ms") if q.get(k)})
    steps, out, load_min = [], [], [1, q["level"]] if q["level"] > 1 else [1]

    def note(model, action, why):
        steps.append(dict(model=model, action=action, why=why))
        ctx.log("%s：%s。%s" % (model, action, why))
    try:
        ok = []
        for m in models:
            f = catalog.fit(m, hw, s["max_model_len"], s["gpu_memory_utilization"], catalog.locate(s["models_root"], m["id"]))
            if f["state"] == "no":
                note(m["id"], "不测", "这台机器装不下")
            elif not p.ready(m["id"]):
                note(m["id"], "不测", "还没有下载好")
            else:
                ok.append(m)
        check(ok, "没有可以测的模型：要么装不下，要么还没下载")
        asked, alive = 0, []
        total = len(ok) + sum(max(2, math.ceil(len(ok) / 2 ** i)) for i in range(1, len(rounds))) + 1
        count = 0

        def test(m, n, levels, times, language):
            nonlocal count
            ctx.say("第 %d 题档：%s" % (n, m["id"]), count, max(total, count + 1))
            count += 1
            try:
                evaluate.measure(ctx, m, hw, s, suite, n, levels, times, "select", q.get("unattended"), language)
                return True
            except SkipModel as e:
                note(m["id"], "跳过", str(e))
                return False

        first = catalog.tiers(ok)
        for m in first:
            note(m["id"], "先测", "作为%s档摸底" % ("高" if m is first[0] else "低" if m is first[-1] else "中") if len(ok) > 1 else "只有一个候选")
            if test(m, rounds[0], load_min, 1, True):
                alive.append(m["id"])
        board = lambda ids: results.board(ctx.store, hw, s, suite["id"], p.models(), p.source, set(ids))
        for r in board([m["id"] for m in ok if m not in first]):
            if "速度不够" in r["problems"] and r["speed_from"] != "本机" + p.source:
                high = r["high"] if r["speed_from"] == "推算" else r["tps"]
                note(r["id"], "不测", "%s最快也只有每秒 %.0f 个 token，达不到 %.0f" % (r["speed_from"], high, s["min_tps"]))
                continue
            if test(p.model(r["id"]), rounds[0], load_min, 1, True):
                alive.append(r["id"])
        check(alive, "没有模型通过第一轮")
        for i, n in enumerate(rounds[1:], 2):
            rows = board(alive)
            good = [r for r in rows if not r["problems"]]
            for r in rows:
                if r["problems"] and good:
                    note(r["id"], "淘汰", "、".join(r["problems"]))
            good = good or rows
            keep = max(2, math.ceil(len(good) / 2)) if len(good) > 1 else 1
            stay = good[:keep]
            for r in good[keep:]:
                gap = stay[keep - 1]["score"] - r["score"]
                if gap < 1.5 and len(stay) < keep + 2:
                    stay.append(r)
                    note(r["id"], "多留一轮", "和晋级线只差 %.1f 分，题还少，先不淘汰" % gap)
                else:
                    note(r["id"], "淘汰", "第 %d 轮综合分 %.1f，低于晋级线" % (i - 1, r["score"]))
            alive = []
            for r in stay:
                if test(p.model(r["id"]), n, [], 0, False):
                    alive.append(r["id"])
            check(alive, "第 %d 轮没有模型测成功" % i)
        rows = board(alive)
        advice = results.recommend(ctx.store, rows, suite["id"], p.source)
        final = [r["id"] for r in rows if not r["problems"]][:2]
        for name in final[:1] + [c["id"] for c in advice["close"] if c["id"] in final[1:]]:
            m = p.model(name)
            ctx.say("最后测速：" + name, count, count + 1)
            try:
                run = evaluate.Run(ctx, m, hw, s, "speed", suite)
                try:
                    evaluate.session(run, lambda e, g: run.load(e, g, q["levels"], q["rounds"], lambda a, b: ctx.say("最后测速：%s %d/%d" % (name, a, b))),
                                     q.get("unattended"))
                except BaseException as e:
                    run.finish("partial", str(e))
                    raise
                run.finish("done")
            except SkipModel as e:
                note(name, "没有完成最后测速", str(e))
        rows = board(alive)
        advice = results.recommend(ctx.store, rows, suite["id"], p.source)
        job_items = ctx.store.one("select count(*) n from items i join runs r on r.id=i.run where r.job=? and i.origin is null and i.category<>'翻译'", ctx.id)
        asked, full = job_items["n"], len(ok) * rounds[-1]
        result = dict(pick=advice["pick"], text=advice["text"], close=advice["close"], steps=steps, asked=asked, full=full,
                      saved=round(100 * (1 - asked / full)) if full and asked < full else 0, suite=suite["id"], finalists=alive,
                      summary=("推荐 %s" % advice["pick"]) if advice["pick"] else "没有合格的模型")
        ctx.say("写报告", count, count)
        result["report"] = report.selection(ctx, p, hw, s, suite, rows, result)
        return result
    finally:
        restore()


# ---- 部署 ----
def serve(ctx, p, m, s, hw, message=""):
    """启动常驻服务并做一次简单问答。失败会抛出 UserError，并关掉半启动的进程。"""
    e = Engine.start(m, s["port_serve"], hw, s, ctx.store.home, "serve")
    try:
        took = e.wait(s["startup_s"], ctx.check)
        r = e.client.chat(m["id"], "请只回复两个字：正常", 512 if m["reasoning_parser"] else 32)
        check(r["output_tokens"] or r["text"], "服务启动了，但没有回答")
    except BaseException as ex:
        stop(e)
        if isinstance(ex, (UserError, OSError, RuntimeError)) and not isinstance(ex, UserError):
            raise UserError("启动后试问失败：%s" % str(ex)[:200])
        raise
    cfg = dict(max_model_len=s["max_model_len"], gpu_memory_utilization=s["gpu_memory_utilization"], hw_class=hw["class"], load_s=round(took, 1))
    did = ctx.store.insert("deployments", model=m["id"], status="running", port=e.port, pid=e.pid,
                           config=json.dumps(cfg, ensure_ascii=False), started=now(), message=message)
    return did, e


def flow_deploy(ctx, p):
    q = ctx.params
    m = p.model(q["model"])
    hardware.refuse_blocked()
    check(p.ready(m["id"]), "%s 还没有下载好" % m["id"])
    s, hw = ctx.store.settings(), p.hardware()
    f = catalog.fit(m, hw, s["max_model_len"], s["gpu_memory_utilization"], catalog.locate(s["models_root"], m["id"]))
    check(f["state"] != "no", "%s 在这台机器上装不下" % m["id"])
    old = p.deployment()
    others = busy_gpus(p, s, {old["pid"]} if old else set())
    if old:
        family = [x for x in others if old["pid"] and same_group(x["pid"], old["pid"])]
        others = [x for x in others if x not in family]
    check(not others, "显卡上还有别的程序：%s。请先处理，平台不会替你关" % "、".join("%s（%d）" % (x["name"], x["pid"]) for x in others[:5]))
    ctx.say("部署 " + m["id"], 0, 3)
    if old:
        ctx.log("停止旧服务 " + old["model"])
        old["engine"].stop()
        ctx.store.update("deployments", old["id"], status="stopped", stopped=now(), message="换成 " + m["id"])
    try:
        did, e = serve(ctx, p, m, s, hw)
    except BaseException as ex:
        why = str(ex) or "已取消"
        ctx.log("部署失败：%s" % why)
        if isinstance(ex, StartFailed):
            ctx.log(ex.log)
        ctx.store.insert("deployments", model=m["id"], status="failed", port=s["port_serve"], config="{}", started=now(),
                         stopped=now(), message=why[:300])
        if old:
            ctx.cancel.clear()
            ctx.say("换回原来的 " + old["model"])
            serve(ctx, p, p.model(old["model"]), s, hw, "新模型部署失败，已自动换回")
            raise UserError("%s 部署失败（%s），已换回 %s" % (m["id"], why, old["model"]))
        raise
    ctx.say("已上线，开始验收", 1, 3)
    if q.get("accept", True):
        out = accept(ctx, p, did, e, m, hw, s, q)
        ctx.say("完成", 3, 3)
        return dict(out, summary="%s 已上线，%s" % (m["id"], "验收通过" if out["passed"] else "但验收有没达标的项目"))
    return dict(summary="%s 已上线" % m["id"], deployment=did)


def same_group(pid, leader):
    try:
        return os.getpgid(pid) == os.getpgid(leader)
    except OSError:
        return False


def accept(ctx, p, did, engine, m, hw, s, q):
    """验收：做题加压测，对照要求逐项判断，结果留作以后推荐的参考。"""
    suite = p.suite(q.get("suite"))
    run = evaluate.Run(ctx, m, hw, s, "accept", suite)
    n = min(q.get("questions", 70), len(suite["items"]))
    try:
        with Guard(s, hw["chosen"], run.dir / "gpu.csv") as guard:
            run.questions(engine, guard, n, lambda a, b: ctx.say("验收：做题 %d/%d" % (a, b)))
            run.language(engine, guard)
            run.load(engine, guard, q.get("levels", [1, 4, 8, 16]), q.get("rounds", 3), lambda a, b: ctx.say("验收：测速 %d/%d" % (a, b)))
    except evaluate.Tripped as e:
        run.finish("partial", str(e))
        if e.kind in ("temp", "ecc", "gpu"):
            engine.stop()
            ctx.store.update("deployments", did, status="stopped", stopped=now(), message=str(e))
            raise UserError("为保护显卡，已停止服务：%s" % e)
        raise UserError("验收没有做完：%s 服务仍在运行" % e)
    except BaseException as e:
        run.finish("partial", str(e))
        raise
    run.finish("done")
    sp, ql = results.speed(ctx.store, m["id"], hw["class"], p.source, run.id), results.quality(ctx.store, suite["id"], m["id"], p.source, run=run.id)
    err = ctx.store.one("select sum(status='runtime_error') bad, count(*) n from items where run=?", run.id)
    lost = sum(x["failed"] for x in sp["levels"])
    checks = [
        dict(name="单人速度", value="%.1f token/秒" % sp["tps"], need="不低于 %g" % s["min_tps"], ok=sp["tps"] >= s["min_tps"]),
        dict(name="首字时间（最慢 5%）", value="%.0f 毫秒" % sp["ttft_ms"], need="不超过 %g" % s["max_ttft_ms"], ok=sp["ttft_ms"] <= s["max_ttft_ms"]),
        dict(name="请求全部成功", value="失败 %d 次" % (lost + (err["bad"] or 0)), need="0 次", ok=not lost and not err["bad"]),
        dict(name="显卡温度", value="最高 %.0f°C" % max(x["temp"] for x in sp["levels"]) if sp["levels"][0]["temp"] is not None else "读不到",
             need="不超过 %g°C" % s["max_temp_c"], ok=sp["levels"][0]["temp"] is None or max(x["temp"] for x in sp["levels"]) <= s["max_temp_c"]),
    ]
    out = dict(run=run.id, deployment=did, passed=all(c["ok"] for c in checks), checks=checks, quality=ql, levels=sp["levels"], at=now())
    out["report"] = report.acceptance(ctx, p, m, hw, s, suite, out)
    ctx.store.update("deployments", did, verify=json.dumps(out, ensure_ascii=False))
    return out


def flow_accept(ctx, p):
    d = p.deployment()
    check(d, "现在没有正在运行的服务")
    out = accept(ctx, p, d["id"], d["engine"], p.model(d["model"]), p.hardware(), ctx.store.settings(), ctx.params)
    return dict(out, summary="验收通过" if out["passed"] else "验收有没达标的项目")


def flow_stop(ctx, p):
    d = p.deployment()
    check(d, "现在没有正在运行的服务")
    d["engine"].stop()
    ctx.store.update("deployments", d["id"], status="stopped", stopped=now(), message="手动停止")
    return dict(summary="已停止 " + d["model"])


def flow_tune(ctx, p):
    """调优对照：同一个模型、同样的压力，只改一个条件，前后各测一组。"""
    q, d = ctx.params, p.deployment()
    check(d, "请先部署一个模型，再做调优对照")
    hw, s, m = p.hardware(), ctx.store.settings(), p.model(d["model"])
    run = evaluate.Run(ctx, m, hw, s, "tune", None, q["label"])
    try:
        with Guard(s, hw["chosen"], run.dir / "gpu.csv") as guard:
            run.load(d["engine"], guard, [q["level"]], q["rounds"], lambda a, b: ctx.say("“%s”测速 %d/%d" % (q["label"], a, b), a, b), 512)
    except evaluate.Tripped as e:
        run.finish("partial", str(e))
        if e.kind in ("temp", "ecc", "gpu"):
            d["engine"].stop()
            ctx.store.update("deployments", d["id"], status="stopped", stopped=now(), message=str(e))
        raise UserError("测试已停止：%s" % e)
    except BaseException as e:
        run.finish("partial", str(e))
        raise
    run.finish("done")
    return dict(summary="“%s”这一组已测完" % q["label"], run=run.id)


def flow_standard(ctx, p):
    q = ctx.params
    models, sets = pick_models(p, q["models"]), q["sets"]
    gone = missing(p, models)
    check(not gone, "这些模型还没有下载好：" + "、".join(gone))
    s0 = ctx.store.settings()
    check(hardware.tool("evalscope", s0.get("evalscope_cmd"))[0], "没有找到 EvalScope。先安装它，或在设置里填写完整路径")
    hw, s, restore = prepare(ctx, p)
    skipped, table = [], []
    docker = hw["software"].get("docker")
    run_sets = []
    for name in sets:
        if standard.SETS[name][3] and not docker:
            skipped.append([standard.SETS[name][0], "没有可用的 Docker，不能安全运行模型写的程序"])
        else:
            run_sets.append(name)
    try:
        check(run_sets, "选的题集都要用 Docker 隔离运行，但现在没有可用的 Docker")
        for i, m in enumerate(models):
            run = evaluate.Run(ctx, m, hw, s, "standard")

            def body(engine, guard):
                have = {r["name"] for r in ctx.store.rows("select name from metrics where run=?", run.id)}
                for j, name in enumerate(run_sets):
                    if name in have:
                        continue
                    label = standard.SETS[name][0]
                    ctx.say("%s：%s" % (m["id"], label), i * len(run_sets) + j, len(models) * len(run_sets))
                    r = standard.run_set(ctx, engine, lambda: run.guarded(guard, engine), name, m["id"], s, ctx.store.home,
                                         json.loads(run.config)["max_tokens"], q.get("total", "default"))
                    if r.get("error"):
                        skipped.append(["%s / %s" % (m["id"], label), r["error"]])
                        ctx.log(r["error"])
                    else:
                        run.metric(name, r["score"], r["n"], r["metric"])
                        table.append(dict(model=m["id"], set=label, **r))
            try:
                evaluate.session(run, body, q.get("unattended"))
                run.finish("done")
            except SkipModel as e:
                run.finish("partial", str(e))
                skipped.append([m["id"], str(e)])
            except BaseException as e:
                run.finish("partial", str(e))
                raise
    finally:
        restore()
    check(table, "没有得到成绩：" + "；".join("%s：%s" % tuple(x) for x in skipped)[:600])
    return dict(summary="得到 %d 项成绩%s" % (len(table), "，%d 项没有完成" % len(skipped) if skipped else ""), table=table, skipped=skipped)


# ---- 下载和清理 ----
def flow_download(ctx, p):
    hardware.refuse_blocked()
    m = p.model(ctx.params["model"])
    s = ctx.store.settings()
    if DEMO:
        return dict(summary="演示模式不会真的下载")
    here = catalog.locate(s["models_root"], m["id"])
    if here and catalog.complete(here):
        return dict(summary="已经下载过了：%s" % here)
    exe, _ = hardware.tool("modelscope", s.get("modelscope_cmd"))
    check(exe, "没有找到 modelscope。请先安装，或在设置里填写完整路径")
    dest = here or Path(s["models_root"]) / slug(m["id"])
    size = lambda: sum(f.stat().st_size for f in dest.rglob("*") if f.is_file()) / 1e9 if dest.exists() else 0
    need, free = max(0, m["weights_gb"] - size()) * 1.05 + s["min_free_gb"], hardware.disk(s["models_root"])["free_gb"]
    check(free >= need, "磁盘不够：剩 %.0f GB，下载它并保留余量需要 %.0f GB" % (free, need))
    dest.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, 4):
        log = ctx.store.home / "jobs" / ("%d-download.log" % ctx.id)
        with log.open("ab") as f:
            proc = subprocess.Popen([exe, "download", "--model", m["id"], "--local_dir", str(dest)], stdin=subprocess.DEVNULL,
                                    stdout=f, stderr=f, start_new_session=True)
            try:
                while proc.poll() is None:
                    ctx.check()
                    got = size()
                    ctx.say("已下载 %.1f / %.1f GB" % (got, m["weights_gb"]), int(got * 10), int(m["weights_gb"] * 10))
                    low = disk_low(s["models_root"], s["min_free_gb"] / 2)
                    check(not low, low or "")
                    time.sleep(2)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=20)
        if proc.returncode == 0 and catalog.complete(dest):
            return dict(summary="下载完成，共 %.1f GB" % size(), path=str(dest))
        ctx.log("第 %d 次没有下完，稍后接着下" % attempt)
        for _ in range(10 * attempt):
            ctx.check()
            time.sleep(1)
    raise UserError("试了 3 次都没有下完，已下载的部分还在，重新运行会接着下")


def trash_dir(s):
    return Path(s["models_root"]) / ".platform-trash"


def remove_weights(p, name, confirm):
    """只移动到回收目录，不直接删除，也不碰测评记录。"""
    check(not DEMO, "演示模式没有真实的模型文件")
    s = p.store.settings()
    check(confirm == name, "请完整输入模型名来确认")
    p.model(name)
    d = p.deployment()
    check(not d or d["model"] != name, "这个模型正在提供服务，不能移走")
    active = p.store.rows("select params from jobs where status in ('queued','running','waiting')")
    check(not any(name in json.dumps(json.loads(j["params"]), ensure_ascii=False) for j in active), "有任务正在用这个模型")
    path = catalog.locate(s["models_root"], name)
    check(path, "本机没有这个模型")
    root = Path(s["models_root"]).resolve()
    check(not path.is_symlink() and root in path.resolve().parents, "它是一个链接，或不在模型目录里，平台不处理")
    dest = trash_dir(s) / ("%s-%s" % (time.strftime("%Y%m%d%H%M%S"), slug(name)))
    dest.parent.mkdir(exist_ok=True)
    os.rename(path, dest)
    dump(dest / ".platform-origin.json", dict(model=name, origin=str(path)))
    return dest.name


def trash(p):
    root = trash_dir(p.store.settings())
    out = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        info = load(d / ".platform-origin.json")
        if info:
            out.append(dict(name=d.name, model=info["model"], gb=round(sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) / 1e9, 1)))
    return out


def trash_item(p, name):
    check(any(x["name"] == name for x in trash(p)), "回收目录里没有它")
    return trash_dir(p.store.settings()) / name


def restore_weights(p, name):
    d = trash_item(p, name)
    origin = Path(load(d / ".platform-origin.json")["origin"])
    root = Path(p.store.settings()["models_root"]).resolve()
    check(root in origin.resolve().parents and not origin.exists(), "原来的位置已经有文件，或不在当前模型目录里")
    origin.parent.mkdir(parents=True, exist_ok=True)
    os.rename(d, origin)
    (origin / ".platform-origin.json").unlink()


def purge_weights(p, name, confirm):
    d = trash_item(p, name)
    check(confirm == load(d / ".platform-origin.json")["model"], "请完整输入模型名来确认")
    shutil.rmtree(d)


FLOWS = dict(evaluate=flow_evaluate, select=flow_select, deploy=flow_deploy, accept=flow_accept, stop=flow_stop, tune=flow_tune,
             standard=flow_standard, download=flow_download)
LANES = {k: "net" if k == "download" else "gpu" for k in FLOWS}
