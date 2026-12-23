"""把记录汇总成成绩，并按同一套规则打分。分数不随候选名单变化。"""
from . import catalog, evaluate, grade
from .engine import DEMO
from .store import reference
from .util import number

SPEED_ANCHOR = 30.0   # 单人每秒 30 字左右时，速度分为 50
ENERGY_ANCHOR = 2.0   # 每个 token 耗 2 焦时，能耗分为 50
PPL_ANCHOR = 1.0


def which_config(store, suite, model, source, current):
    """优先用当前设置下的成绩；没有的话，用最近一次测试的那套设置。不同设置的成绩不混在一起。"""
    rows = store.rows("select r.config, max(r.id) last from items i join runs r on r.id=i.run where i.suite=? and i.model=? and r.source=? "
                      "and i.category<>'翻译' group by r.config order by last desc", suite, model, source)
    found = [r["config"] for r in rows]
    return current if current in found else found[0] if found else None


def answers(store, suite, model, source, config=None, run=None):
    """每道题取最近一次的结果，返回 {题号: 行}。没答对、出错、截断的都算在总数里。"""
    sql = ("select i.item,i.category,i.status,i.correct,i.thinking_tokens,i.output_tokens,i.run from items i "
           "join runs r on r.id=i.run where i.suite=? and i.model=? and r.source=? and i.category<>'翻译' ")
    if run:
        rows = store.rows(sql + "and r.id=?", suite, model, source, run)
    else:
        rows = store.rows(sql + "and r.config=? order by i.run", suite, model, source, config)
    return {r["item"]: r for r in rows}


def quality(store, suite, model, source, config=None, run=None):
    got = answers(store, suite, model, source, config, run)
    if not got:
        return None
    vals = [r["correct"] or 0 for _, r in sorted(got.items())]
    lo, hi = grade.interval(vals)
    cats, states = {}, {}
    for r in got.values():
        c = cats.setdefault(r["category"], [0, 0])
        c[0] += r["correct"] or 0
        c[1] += 1
        states[r["status"]] = states.get(r["status"], 0) + 1
    out = dict(bench=100 * sum(vals) / len(vals), n=len(vals), low=None if lo is None else 100 * lo,
               high=None if hi is None else 100 * hi, states=states,
               categories={k: dict(score=100 * a / b, n=b) for k, (a, b) in sorted(cats.items())}, ppl=None, bleu=None)
    where, value = ("r.id=?", run) if run else ("r.config=?", config)
    for r in store.rows("select m.name,m.value from metrics m join runs r on r.id=m.run where m.model=? and r.suite=? and r.source=? "
                        "and m.name in ('ppl','bleu') and " + where + " order by m.run", model, suite, source, value):
        out[r["name"]] = r["value"]
    return out


def speed(store, model, hw_class, source, run=None):
    """这种硬件上最近一次压测，各并发取多轮平均。单人速度只认 1 人使用时测的；调优对照改过条件，不算。"""
    r = dict(run=run) if run else store.one(
        "select max(p.run) run from perf p join runs r on r.id=p.run where p.model=? and r.hw_class=? and r.source=? "
        "and p.level=1 and p.stream_tps is not null and r.kind<>'tune' and r.status='done'", model, hw_class, source)
    if not r or r["run"] is None:
        return None
    rows = store.rows("select level, count(*) rounds, avg(tps) tps, avg(stream_tps) stream_tps, avg(ttft_p50) ttft_p50, "
                      "max(ttft_p95) ttft_p95, max(e2e_p95) e2e_p95, avg(watts) watts, avg(joule_per_token) joule, "
                      "max(temp_c) temp, sum(failed) failed, min(tps) tps_min, max(tps) tps_max from perf where run=? group by level order by level", r["run"])
    first, last = rows[0], rows[-1]
    return dict(run=r["run"], levels=rows, tps=first["stream_tps"], ttft_ms=first["ttft_p95"], agg_tps=last["tps"],
                level=last["level"], joules={x["level"]: x["joule"] for x in rows if x["joule"]}, source=source)


def combine(q, tps, joule, s, parts):
    """综合分。parts 说明哪些项所有候选都有，缺一项就全体不计，保证口径一致。"""
    qw = s["quality_weights"]
    pieces = [(q["bench"], qw["bench"])]
    if "ppl" in parts:
        pieces.append((100 * PPL_ANCHOR / (PPL_ANCHOR + q["ppl"] - 1), qw["ppl"]))
    if "bleu" in parts:
        pieces.append((q["bleu"], qw["bleu"]))
    total = sum(w for _, w in pieces)
    ability = sum(v * w for v, w in pieces) / total if total else q["bench"]
    w = s["weights"]
    items = [(ability, w["quality"]), (100 * tps / (tps + SPEED_ANCHOR), w["speed"])]
    if "energy" in parts:
        items.append((100 * ENERGY_ANCHOR / (ENERGY_ANCHOR + joule), w["energy"]))
    total = sum(x for _, x in items)
    return ability, sum(v * x for v, x in items) / total if total else ability


def board(store, hw, s, suite, models, source, only=None):
    """推荐页的主表：装不装得下、预计多快、答题多好、综合分。"""
    ref = reference()
    records = [r for r in store.speed_records(ref) if r["source"] in (source, "参考")]
    refs = {r["model"]: r for r in ref["records"]}
    rows = []
    for m in models:
        if only is not None and m["id"] not in only:
            continue
        path = catalog.locate(s["models_root"], m["id"])
        f = catalog.fit(m, hw, s["max_model_len"], s["gpu_memory_utilization"], path)
        sp = speed(store, m["id"], hw["class"], source)
        now_config = evaluate.config(m, s, hw)
        conf = which_config(store, suite, m["id"], source, now_config)
        q = quality(store, suite, m["id"], source, conf) if conf else None
        row = dict(id=m["id"], model=m, fit=f, config=conf, old=bool(q and conf != now_config), downloaded=DEMO or bool(path and catalog.complete(path)), quality=q,
                   tps=None, low=None, high=None, ttft_ms=None, agg_tps=None, level=None, joules={}, speed_from=None)
        if sp and number(sp["tps"]):
            row.update(tps=sp["tps"], ttft_ms=sp["ttft_ms"], agg_tps=sp["agg_tps"], level=sp["level"], joules=sp["joules"],
                       speed_from="本机" + source, levels=sp["levels"])
        elif m["id"] in refs and hw["class"] == ref["hw_class"]:
            r = refs[m["id"]]
            row.update(tps=r["tps"], ttft_ms=r["ttft_ms"], agg_tps=r["agg_tps_4"], level=4, joules={4: r["watts"] / r["agg_tps_4"]},
                       speed_from="同款机器参考")
        elif f["state"] != "no":
            p = catalog.predict(m, hw, records, models)
            if p:
                row.update(tps=p["tps"], low=p["low"], high=p["high"], speed_from="推算")
        rows.append(row)
    score_rows(rows, s)
    return rows


def score_rows(rows, s):
    ready = [r for r in rows if r["quality"] and number(r["tps"]) and r["fit"]["state"] != "no"]
    parts = {k for k in ("ppl", "bleu") if ready and all(r["quality"][k] is not None for r in ready)}
    # 人越多越省电，所以只在大家都测过的同一个人数下比能耗
    same = set.intersection(*(set(r["joules"]) for r in ready)) if ready else set()
    level = max(same) if same else None
    if level:
        parts.add("energy")
    for r in rows:
        r["joule"], r["joule_level"] = r["joules"].get(level), level
        r["ability"] = r["score"] = None
        r["problems"] = []
        if r["fit"]["state"] == "no":
            r["problems"].append("装不下")
        # 推算值只有在最乐观的情况下也不够快，才判为不达标
        best = r["high"] if r["speed_from"] == "推算" else r["tps"]
        if number(best) and best < s["min_tps"]:
            r["problems"].append("速度不够")
        if number(r["ttft_ms"]) and r["ttft_ms"] > s["max_ttft_ms"]:
            r["problems"].append("首字太慢")
    for r in ready:
        r["ability"], r["score"] = combine(r["quality"], r["tps"], r["joule"], s, parts)
    rows.sort(key=lambda r: (bool(r["problems"]), r["score"] is None, -(r["score"] or 0), -(r["tps"] or 0)))
    return parts


def recommend(store, rows, suite, source):
    """给出推荐和理由。成绩差距可能只是碰巧时，要说出来。"""
    good = [r for r in rows if r["score"] is not None and not r["problems"]]
    if not good:
        untested = [r for r in rows if not r["problems"]]
        return dict(pick=None, text="还没有同时具备答题成绩和速度数据的模型，需要先现场测一轮。" if untested
                    else "没有模型能同时满足显存、速度和首字时间的要求。可以放宽要求，或添加更小的模型。",
                    close=[], candidates=[r["id"] for r in untested])
    best = good[0]
    mine = {k: v["correct"] for k, v in answers(store, suite, best["id"], source, best["config"]).items()}
    close = []
    for r in good[1:]:
        theirs = {k: v["correct"] for k, v in answers(store, suite, r["id"], source, r["config"]).items()}
        p = grade.mcnemar(mine, theirs)
        if p >= 0.05 and best["score"] - r["score"] < 3:
            close.append(dict(id=r["id"], p=round(p, 3), gap=round(best["score"] - r["score"], 2)))
    q = best["quality"]
    text = "综合分最高，%.1f 分。做了 %d 道题，答对 %.1f%%；单人使用每秒约 %.0f 个 token。" % (
        best["score"], q["n"], q["bench"], best["tps"])
    if best["speed_from"] == "推算":
        text += "速度是推算的，部署后会自动实测。"
    if best["old"]:
        text += "这是改设置之前测的，最好重新测一次。"
    if q["n"] < 100:
        text += "题数还少，结论只能先参考。"
    return dict(pick=best["id"], text=text, close=close, candidates=[])


def compare(store, a, b):
    """两组压测对比（调优前后）。逐轮数据做置换检验，看差异是不是碰巧。"""
    import itertools
    import random
    from .util import mean_sd
    out = []
    for level in sorted({r["level"] for r in store.rows("select distinct level from perf where run in (?,?)", a, b)}):
        xs, ys = ([r["tps"] for r in store.rows("select tps from perf where run=? and level=? and tps is not null order by round", i, level)] for i in (a, b))
        if not xs or not ys:
            continue
        (mx, sx), (my, sy) = mean_sd(xs), mean_sd(ys)
        pool, k, gap = xs + ys, len(xs), abs(mx - my)
        combos = list(itertools.combinations(range(len(pool)), k)) if len(pool) <= 14 else None
        if combos is None:
            r = random.Random(42)
            combos = [r.sample(range(len(pool)), k) for _ in range(5000)]
        total = sum(pool)
        hit = 0
        for c in combos:
            left = sum(pool[i] for i in c)
            hit += abs(left / k - (total - left) / (len(pool) - k)) >= gap - 1e-9
        t = [store.one("select max(temp_c) t, avg(watts) w from perf where run=? and level=?", i, level) for i in (a, b)]
        out.append(dict(level=level, a=mx, a_sd=sx, b=my, b_sd=sy, change=100 * (my - mx) / mx, p=hit / len(combos),
                        rounds=[len(xs), len(ys)], temp=[t[0]["t"], t[1]["t"]], watts=[t[0]["w"], t[1]["w"]]))
    return out
