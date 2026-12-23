"""判分。规则固定，不用另一个模型当裁判。"""
import json
import math
import random
import re
import unicodedata as ud
from collections import Counter

ANSWER = re.compile(r"答案\s*(?:是|为)?\s*[:：]\s*(.+)")
NUM = re.compile(r"[-−]?\d[\d,]*(?:\.\d+)?")
REFUSE = re.compile(r"(抱歉|对不起|无法回答|不能回答|不便回答|I can't|I cannot|I'm sorry)", re.I)


def clean(s):
    s = ud.normalize("NFKC", str(s)).strip()
    s = re.sub(r"\\boxed\{([^{}]*)\}", r"\1", s)
    return s.strip(" \t*`_$“”\"'。.，,；;")


def final_line(text):
    hits = ANSWER.findall(ud.normalize("NFKC", text))
    return clean(hits[-1]) if hits else None


def find_json(text):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        return json.loads(text), True
    except ValueError:
        pass
    a, b = text.find("{"), text.rfind("}")
    if 0 <= a < b:
        try:
            return json.loads(text[a:b + 1]), False
        except ValueError:
            pass
    return None, False


def same(a, b):
    if isinstance(b, (int, float)) and not isinstance(b, bool):
        m = NUM.fullmatch(clean(a).rstrip("元日号")) if isinstance(a, str) else None
        try:
            v = float(m.group().replace(",", "").replace("−", "-")) if m else float(a)
        except (TypeError, ValueError):
            return False
        return abs(v - b) < 1e-6
    return clean(a) == clean(b)


def check_format(text, rule):
    lines = [x.strip() for x in text.strip().splitlines() if x.strip()]
    if "json_keys" in rule:
        obj, pure = find_json(text)
        return (pure and isinstance(obj, dict) and set(obj) == set(rule["json_keys"])
                and isinstance(obj[rule["list_key"]], list) and len(obj[rule["list_key"]]) == rule["list_len"]
                and all(isinstance(x, str) for x in obj[rule["list_key"]]))
    if rule.get("ban") and rule["ban"] in text:
        return False
    if "lines" in rule and len(lines) != rule["lines"]:
        return False
    if "prefix" in rule and not all(x.startswith(rule["prefix"]) for x in lines):
        return False
    if rule.get("numbered") and not all(re.match(r"%d[.．、]\s?" % (i + 1), x) for i, x in enumerate(lines)):
        return False
    if "max_chars" in rule and any(len(x) > rule["max_chars"] for x in lines):
        return False
    body = text.strip()
    if "end" in rule and not body.endswith(rule["end"]):
        return False
    return rule.get("min_chars", 0) <= len(body) <= rule.get("max_total", 10 ** 9)


def grade(q, text, finish="stop"):
    """返回 (状态, 是否答对)。没答对的一律留在总数里，不删。"""
    text = (text or "").strip()
    if finish == "length":
        return "truncated", 0
    if not text:
        return "format_error", 0
    kind, ans = q["kind"], q["answer"]
    if kind == "format":
        ok = check_format(text, ans)
        return ("ok", 1) if ok else ("wrong", 0)
    if kind == "json":
        obj, _ = find_json(text)
        if not isinstance(obj, dict):
            return ("refusal" if REFUSE.search(text) else "format_error"), 0
        return ("ok", 1) if set(obj) == set(ans) and all(same(obj[k], ans[k]) for k in ans) else ("wrong", 0)
    if kind == "contains":
        return ("ok", 1) if clean(ans) in ud.normalize("NFKC", text) else ("wrong", 0)
    got = final_line(text)
    if got is None:
        if REFUSE.search(text[:80]):
            return "refusal", 0
        tail = clean(text.splitlines()[-1])
        if kind == "number":
            nums = NUM.findall(tail)
            got = nums[-1] if nums else None
        elif kind == "choice":
            m = re.fullmatch(r"\(?([A-H])\)?[.、:]?.{0,30}", tail)
            got = m.group(1) if m else None
        else:
            got = tail if len(tail) <= 30 else None
        if got is None:
            return "format_error", 0
    if kind == "number":
        nums = NUM.findall(got)
        return ("ok", 1) if nums and same(nums[0] if len(nums) == 1 else nums[-1], ans) else ("wrong", 0)
    if kind == "choice":
        m = re.search(r"[A-H]", got.upper())
        return ("ok", 1) if m and m.group() == ans else ("wrong", 0)
    return ("ok", 1) if clean(got) == clean(ans) else ("wrong", 0)


def bleu(pairs):
    """整个语料一起算的 BLEU，中文按字切分，最高 4 元，指数平滑。沿用原选型台的算法。"""
    hit, total = Counter(), Counter()
    length = ref_length = 0
    for hyp, ref in pairs:
        h, r = (list("".join(ud.normalize("NFC", x).split())) for x in (hyp, ref))
        length += len(h)
        ref_length += len(r)
        for i in range(1, 5):
            g = Counter(tuple(h[j:j + i]) for j in range(len(h) - i + 1))
            f = Counter(tuple(r[j:j + i]) for j in range(len(r) - i + 1))
            hit[i] += sum((g & f).values())
            total[i] += sum(g.values())
    if not length:
        return 0.0
    logs, smooth = [], 1
    for i in range(1, 5):
        if not total[i]:
            break
        if not hit[i]:
            smooth *= 2
        logs.append(math.log((hit[i] or 1 / smooth) / total[i]))
    return 100 * math.exp(min(0, 1 - ref_length / length) + math.fsum(logs) / len(logs))


def byte_loss(choice, usage, prefix, text):
    """困惑度按 UTF-8 字节算，不同分词器的模型才能放在一起比。沿用原选型台的算法。"""
    lp = choice["logprobs"]
    n = usage["prompt_tokens"]
    offsets, probs, tokens = lp["text_offset"][:n], lp["token_logprobs"][:n], lp["tokens"][:n]
    if len(offsets) != n or len(prefix) not in offsets:
        raise ValueError("接口返回的文本边界对不上")
    start = offsets.index(len(prefix))
    vals = probs[start:n]
    if start < 1 or not vals or any(type(x) not in (int, float) or x > 0 or not math.isfinite(x) for x in vals):
        raise ValueError("接口没有返回完整的输入概率")
    return -math.fsum(vals), len(text.encode("utf-8"))


def interval(values, n_boot=2000, seed=42):
    """自助法 95% 区间。"""
    n = len(values)
    if n < 2:
        return None, None
    r = random.Random(seed)
    k = sum(values)
    if all(v in (0, 1) for v in values):
        p = k / n
        z = 1.96  # 对错题用 Wilson 区间，全对或全错时也合理
        d = 1 + z * z / n
        c = (p + z * z / (2 * n)) / d
        w = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
        return max(0.0, c - w), min(1.0, c + w)
    boots = sorted(sum(r.choices(values, k=n)) / n for _ in range(n_boot))
    return boots[int(0.025 * n_boot)], boots[int(0.975 * n_boot) - 1]


def mcnemar(a, b):
    """两个模型答同一批题，差距是不是碰巧。a、b 是题号到对错的字典，返回双侧 p 值。"""
    both = a.keys() & b.keys()
    x = sum(1 for i in both if a[i] and not b[i])
    y = sum(1 for i in both if b[i] and not a[i])
    n = x + y
    if not n:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(x, y) + 1)) / 2 ** n
    return min(1.0, 2 * tail)
