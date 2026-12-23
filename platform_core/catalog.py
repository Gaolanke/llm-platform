"""模型目录：能不能装下、预计多快。"""
import json
import math
from pathlib import Path

from .util import ROOT, check, load, model_id, number, slug

GIB = 2 ** 30
FLAGS = {"--quantization": 1, "--enforce-eager": 0, "--attention-backend": 1, "--language-model-only": 0,
         "--trust-remote-code": 0, "--dtype": 1, "--max-num-seqs": 1, "--limit-mm-per-prompt": 1}


def validate(m):
    model_id(m.get("id"))
    check(number(m.get("weights_gb")) and 0 < m["weights_gb"] < 5000, "权重大小要填正数，单位 GB")
    check(number(m.get("params_b")) and 0 < m["params_b"] < 10000, "参数量要填正数，单位十亿")
    active = m.get("active_b") or m["params_b"]
    check(number(active) and 0 < active <= m["params_b"], "激活参数量不能超过总参数量")
    args = m.get("extra_args") or []
    check(isinstance(args, list) and all(isinstance(a, str) and len(a) < 200 for a in args), "启动参数格式不对")
    i = 0
    while i < len(args):
        check(args[i] in FLAGS, "不支持的启动参数：%s" % args[i])
        i += 1 + FLAGS[args[i]]
    check(i == len(args), "启动参数缺少取值")
    parser = m.get("reasoning_parser")
    check(parser is None or (isinstance(parser, str) and parser.replace("_", "").isalnum()), "思考解析器名称不对")
    return dict(id=m["id"], family=str(m.get("family") or m["id"].split("/")[0])[:40],
                params_b=m["params_b"], active_b=active, weights_gb=m["weights_gb"],
                quant=str(m.get("quant") or "")[:20], reasoning_parser=parser, extra_args=args,
                license=str(m.get("license") or "未填写")[:40], note=str(m.get("note") or "")[:200])


def builtin():
    return [validate(m) for m in load(ROOT / "data" / "models.json")]


def kind(m):
    base = "moe" if m["active_b"] < m["params_b"] else "dense"
    return base + ("-eager" if "--enforce-eager" in m["extra_args"] else "")


def locate(root, name):
    """兼容几种常见的目录放法。"""
    root = Path(root)
    org, short = model_id(name).split("/")
    for p in (root / slug(name), root / org / short, root / short):
        if (p / "config.json").is_file():
            return p
    return None


def complete(path):
    """分片索引里列出的权重文件都在，才算下载完整。"""
    path = Path(path)
    index = path / "model.safetensors.index.json"
    if index.is_file():
        try:
            names = set(json.loads(index.read_text("utf-8"))["weight_map"].values())
        except (ValueError, KeyError):
            return False
        return bool(names) and all((path / n).is_file() for n in names)
    return any(path.glob("*.safetensors")) or any(path.glob("*.bin"))


def kv_bytes_per_token(m, path=None):
    """每个 token 的上下文缓存。有 config.json 就按结构算，没有就按参数量粗估。"""
    cfg = load(Path(path) / "config.json") if path else None
    if cfg:
        cfg = cfg.get("text_config") or cfg
        layers, heads = cfg.get("num_hidden_layers"), cfg.get("num_attention_heads")
        kv = cfg.get("num_key_value_heads") or heads
        hidden = cfg.get("hidden_size")
        if layers and heads and hidden:
            dim = cfg.get("head_dim") or hidden // heads
            return 2 * layers * kv * dim * 2
    return 262144 * math.sqrt(m["params_b"] / 32)


def fit(m, hw, context=16384, util=0.90, path=None):
    """不看显存读数（vLLM 会预先占满），按权重加上下文缓存来算。"""
    if not hw["chosen"]:
        return dict(state="no", text="没有可用显卡", spare_gib=None, sequences=0)
    n = len(hw["chosen"])
    usable = hw["vram_gib"] * util - 1.5 * n
    spare = usable - m["weights_gb"] * 1e9 / GIB * 1.02
    one = kv_bytes_per_token(m, path) * context / GIB
    seq = int(spare / one) if spare > 0 else 0
    if seq < 1:
        state, text = "no", "装不下"
    elif seq < 4:
        state, text = "tight", "很紧，同时只够 %d 人用满上下文" % seq
    else:
        state, text = "fit", "装得下"
    return dict(state=state, text=text, spare_gib=round(spare, 1), sequences=seq)


def _efficiency(m, tps, bw):
    return tps * m["weights_gb"] * (m["active_b"] / m["params_b"]) / bw


def predict(m, hw, records, models):
    """用已有实测推算单人使用时的生成速度。

    依据：逐字生成时，每个字都要把参与计算的权重从显存读一遍，所以速度约等于
    “带宽 ÷ 权重 × 效率”。效率由同类模型的实测反推，普通结构和 MoE 分开算。
    records: [{model, tps, bandwidth, hw_class}]
    """
    if not hw.get("bandwidth"):
        return None
    index = {x["id"]: x for x in models}
    pool = []
    for r in records:
        ref = index.get(r["model"])
        if ref and r["model"] != m["id"] and r.get("bandwidth") and kind(ref) == kind(m):
            pool.append((r["hw_class"] == hw["class"], _efficiency(ref, r["tps"], r["bandwidth"]),
                         ref["weights_gb"]))
    same = [x for x in pool if x[0]]
    chosen = same or pool
    use = [x[1] for x in chosen]
    if not use:
        return None
    logs = [math.log(e) for e in use]
    eff = math.exp(sum(logs) / len(logs))
    spread = max(abs(math.exp(x - math.log(eff)) - 1) for x in logs) if len(use) > 1 else 0
    margin = max(0.10 if kind(m) == "dense" else 0.30, spread * 1.5)
    if len(use) < 3:
        margin = max(margin, 0.25)
    sizes = [x[2] for x in chosen]
    if sizes and not min(sizes) * 0.8 <= m["weights_gb"] <= max(sizes) * 1.25:
        margin = max(margin, 0.30)  # 比测过的都大或都小，属于往外推，放宽范围
    if not same:
        margin = max(margin, 0.40)
    tps = eff * hw["bandwidth"] / (m["weights_gb"] * m["active_b"] / m["params_b"])
    return dict(tps=round(tps, 1), low=round(tps * (1 - margin), 1), high=round(tps * (1 + margin), 1),
                samples=len(use), same_hardware=bool(same))


def tiers(models):
    """老师说的“最高、最低、中间”三档。按权重大小排，取两头和中间。"""
    s = sorted(models, key=lambda m: (m["weights_gb"], m["id"]))
    if len(s) <= 3:
        return s[::-1]
    mid = (s[0]["weights_gb"] + s[-1]["weights_gb"]) / 2
    middle = min(s[1:-1], key=lambda m: abs(m["weights_gb"] - mid))
    return [s[-1], middle, s[0]]
