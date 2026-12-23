"""生成给人看的报告，以及论文用的原始数据包。"""
import csv
import io
import zipfile

from .util import md, now


def f(x, nd=1, none="—"):
    return none if x is None else "%.*f" % (nd, x)


def table(head, rows):
    return ["| " + " | ".join(head) + " |", "|" + "|".join(["---"] * len(head)) + "|"] + [
        "| " + " | ".join(md(c) for c in r) + " |" for r in rows] + [""]


def demo_note(hw):
    return ["> **这是演示数据，由假模型产生，不能用于选型或论文。**", ""] if hw.get("simulated") else []


def server(hw):
    return "%s，%s，内存 %s GiB，%s，vLLM %s" % (hw["class"], hw["cpu"], f((hw.get("ram_mib") or 0) / 1024, 0), hw["os"], hw["software"].get("vllm") or "未知")


def selection(ctx, p, hw, s, suite, rows, result):
    lines = ["# 选型报告", "", now(), ""] + demo_note(hw)
    lines += ["**%s**" % md("推荐 " + result["pick"] if result["pick"] else "没有合格的模型"), "", md(result["text"]), ""]
    for c in result["close"]:
        lines.append("- %s 只差 %s 分，答题差距可能只是碰巧（p = %s），也可以选它。" % (md(c["id"]), c["gap"], c["p"]))
    lines += ["", "服务器：" + md(server(hw)), "",
              "要求：单人每秒不低于 %g 个 token，首字时间不超过 %g 毫秒。" % (s["min_tps"], s["max_ttft_ms"]), "",
              "## 进入最后一轮的模型", ""]
    lines += table(["模型", "综合分", "答对率", "95% 范围", "题数", "单人速度", "首字毫秒", "焦/token（%s 人同时用）" % (rows[0]["joule_level"] or "—"), "问题"], [
        [r["id"], f(r["score"]), f(r["quality"]["bench"]) + "%" if r["quality"] else "—",
         "%s–%s%%" % (f(r["quality"]["low"]), f(r["quality"]["high"])) if r["quality"] else "—", r["quality"]["n"] if r["quality"] else 0,
         f(r["tps"]), f(r["ttft_ms"], 0), f(r["joule"], 2), "、".join(r["problems"]) or "无"] for r in rows])
    lines += ["## 过程", "", "三档摸底后逐轮淘汰。一共做了 %d 道题，全部测完要 %d 道，少做 %d%%。" % (result["asked"], result["full"], result["saved"]), ""]
    lines += table(["模型", "处理", "原因"], [[x["model"], x["action"], x["why"]] for x in result["steps"]])
    w, q = s["weights"], s["quality_weights"]
    lines += ["## 怎么算的", "",
              "- 综合分：答题 %g、速度 %g、能耗 %g 加权。" % (w["quality"], w["speed"], w["energy"]),
              "- 答题分：题库答对率 %g、BLEU %g、困惑度 %g 加权。某一项只要有模型缺数据，就全体不计。" % (q["bench"], q["bleu"], q["ppl"]),
              "- 出错、截断、格式不对和拒答都留在总数里，按没答对算。",
              "- 题库：%s（%s）。同一题库的成绩才能互相比较。" % (md(suite["name"]), suite["id"]), ""]
    return save(ctx, "选型报告", lines)


def acceptance(ctx, p, m, hw, s, suite, out):
    q = out["quality"]
    lines = ["# 部署验收报告", "", now(), ""] + demo_note(hw)
    lines += ["**%s：%s**" % (md(m["id"]), "验收通过" if out["passed"] else "有没达标的项目"), "", "服务器：" + md(server(hw)), ""]
    lines += table(["项目", "实测", "要求", "结果"], [[c["name"], c["value"], c["need"], "通过" if c["ok"] else "未达标"] for c in out["checks"]])
    lines += ["## 同时使用时的表现", ""]
    lines += table(["同时人数", "总速度 token/秒", "每人速度", "首字（中位）毫秒", "首字（最慢 5%）毫秒", "功耗 W", "焦/token", "最高温度"], [
        [x["level"], f(x["tps"]), f(x["stream_tps"]), f(x["ttft_p50"], 0), f(x["ttft_p95"], 0), f(x["watts"], 0), f(x["joule"], 2), f(x["temp"], 0)]
        for x in out["levels"]])
    top = out["levels"][-1]
    if top["joule"]:
        yuan = top["joule"] * 1e6 / 3.6e6 * s["pue"] * s["elec_price"]
        lines += ["按 %g 元/度、机房系数 %g 估算，满负荷时每百万 token 电费约 %.2f 元。只算显卡用电，没算整机。" % (s["elec_price"], s["pue"], yuan), ""]
    lines += ["## 答题", "", "%s，共 %d 题，答对 %s%%（95%% 范围 %s–%s%%）。" % (md(suite["name"]), q["n"], f(q["bench"]), f(q["low"]), f(q["high"])), ""]
    lines += table(["类别", "答对率", "题数"], [[k, f(v["score"]) + "%", v["n"]] for k, v in q["categories"].items()])
    lines += ["原始记录在 runs/%06d，含每道题的回答、显卡逐秒数据和文件校验值。" % out["run"], ""]
    return save(ctx, "验收报告", lines)


def save(ctx, kind, lines):
    name = "%s-%d.md" % (kind, ctx.id)
    path = ctx.store.home / "reports" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(lines), "utf-8")
    return name


def safe(v):
    """表格软件会把 = + - @ 开头的文字当公式，前面加单引号。"""
    return "'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" else v


def bundle(store):
    """论文数据包：全部表格导成 CSV。不含密钥、任务参数和操作记录。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("runs", "items", "perf", "metrics", "hardware", "deployments"):
            rows = store.rows("select * from %s" % name)
            out = io.StringIO()
            if rows:
                w = csv.writer(out)
                w.writerow(list(rows[0]))
                w.writerows([[safe(v) for v in r.values()] for r in rows])
            z.writestr(name + ".csv", "\ufeff" + out.getvalue())
        z.writestr("说明.txt", "runs：每次测试；items：每道题；perf：每轮压测；metrics：困惑度、BLEU 和公开题集成绩。\n"
                   "source 为“模拟”的是演示数据，写论文时必须去掉。\nitems.origin 不为空，表示沿用了那一次测试的结果。\n"
                   "没答对、出错、截断的题都保留在 items 里，算正确率时要全部计入总数。\n")
    return buf.getvalue()
