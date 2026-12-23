"""公开题集：交给 EvalScope 跑，平台负责启动模型、控制题数、收集成绩。"""
import json
import math
import os
import signal
import subprocess
import time

from . import hardware
from .util import check, load, slug

# 名称 -> (显示名, 子科目数, 默认总题数, 要运行模型写的代码, 重复次数)
# EvalScope 的 --limit 是“每个子科目”的上限，所以要用总题数除以科目数。
SETS = {
    "ceval": ("C-Eval 中文综合", 52, 312, False, 1), "cmmlu": ("CMMLU 中文综合", 67, 335, False, 1),
    "mmlu_pro": ("MMLU-Pro 高难知识", 14, 308, False, 1), "bbh": ("BBH 综合推理", 27, 270, False, 1),
    "gsm8k": ("GSM8K 小学数学", 1, 300, False, 1), "math_500": ("MATH-500 竞赛数学", 5, None, False, 1),
    "aime25": ("AIME 2025", 1, None, False, 1), "gpqa_diamond": ("GPQA 专家科学", 1, None, False, 1),
    "ifeval": ("IFEval 按指令写作", 1, None, False, 1), "halueval": ("HaluEval 幻觉", 3, 510, False, 1),
    "truthful_qa": ("TruthfulQA 真实性", 1, None, False, 1), "humaneval": ("HumanEval 写代码", 1, None, True, 1),
    "mbpp": ("MBPP 写代码", 1, 257, True, 1), "live_code_bench": ("LiveCodeBench 写代码", 1, 200, True, 1),
}
# 模型写的程序只在断网、无特权的容器里运行。EvalScope 的容器默认能联网，这里必须关掉。
SANDBOX = dict(enabled=True, engine="docker",
               default_config=dict(network_enabled=False, privileged=False, memory_limit="2g", cpu_limit=1.0))


def command(exe, name, model, port, out, batch, max_tokens, resume, total="default"):
    label, subsets, default, code, repeats = SETS[name]
    total = default if total == "default" else total
    args = [exe, "eval", "--model", model, "--model-id", slug(model), "--api-url", "http://127.0.0.1:%d/v1" % port,
            "--api-key", "EMPTY", "--eval-type", "openai_api", "--datasets", name,
            "--generation-config", json.dumps(dict(temperature=0, max_tokens=max_tokens, stream=True)),
            "--eval-batch-size", str(batch), "--work-dir", str(out), "--no-timestamp", "--seed", "42"]
    if total:
        args += ["--limit", str(math.ceil(total / subsets))]
    if code:
        args += ["--sandbox", json.dumps(SANDBOX)]
    if name == "live_code_bench":
        args += ["--dataset-args", json.dumps({name: dict(subset_list=["release_latest"])})]
    if resume:
        args += ["--use-cache", str(out)]
    return args


def parse(report):
    """取主指标，统一成百分制。"""
    metrics = report.get("metrics") or []
    check(metrics, "报告里没有成绩")
    main = report.get("primary_metric_identity")
    m = next((x for x in metrics if main and x.get("identity") == main), metrics[0])
    score, num = m.get("score"), m.get("num")
    if num is None:
        num = sum(c.get("num") or 0 for c in m.get("categories") or [])
    check(type(score) in (int, float), "报告里的分数无效")
    ident = m.get("identity")
    label = m.get("legacy_name") or m.get("name") or (ident.get("name") if isinstance(ident, dict) else ident) or "score"
    return dict(score=score * 100 if 0 <= score <= 1 else score, n=num, metric=str(label)[:60])


def run_set(ctx, engine, guard_check, name, model, s, home, max_tokens, total="default"):
    exe, _ = hardware.tool("evalscope", s.get("evalscope_cmd"))
    check(exe, "没有找到 EvalScope")
    out = home / "evalscope" / slug(model) / name
    resume = (out / "predictions").is_dir()
    out.mkdir(parents=True, exist_ok=True)
    args = command(exe, name, model, engine.port, out, s["concurrency"], max_tokens, resume, total)
    ctx.log(" ".join(args))
    with (out / "platform.log").open("ab") as log:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=str(out), start_new_session=True,
                                env=dict(os.environ, no_proxy="127.0.0.1", NO_PROXY="127.0.0.1"))
        try:
            while proc.poll() is None:
                guard_check()
                time.sleep(0.5)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=10)
    found = sorted((out / "reports").rglob("%s.json" % name))
    if proc.returncode or not found:
        return dict(error="没有得到成绩，日志在 %s" % (out / "platform.log"))
    return parse(load(found[-1]))
