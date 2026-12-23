"""自带题库。题目按种子现场生成，网上搜不到，模型背不了答案；同一个种子生成的题完全一样。

每道题：{id, category, prompt, kind, answer, ...}
kind: number 数值 / choice 选择 / exact 原样 / json 字段 / format 格式要求 / translate 译文（算 BLEU）
"""
import itertools
import json
import random

from .util import ROOT, check, digest, load

ASK = "\n\n可以先思考，最后单独用一行写出结果，格式为“答案：结果”。"
SURNAMES = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦许何吕施张孔曹严华金魏陶姜"
GIVEN = ["一鸣", "雨桐", "子涵", "思远", "佳宁", "浩然", "梓萱", "文博", "晓彤", "俊杰", "欣怡", "志强", "若溪", "天宇", "静怡", "明轩"]
CITIES = ["杭州", "兰州", "长沙", "西安", "昆明", "沈阳", "厦门", "郑州", "合肥", "贵阳"]
DEPTS = ["教务处", "图书馆", "网络中心", "后勤处", "实验中心", "校医院", "财务处", "学生处"]


def person(r, n):
    out = []
    while len(out) < n:
        p = r.choice(SURNAMES) + r.choice(GIVEN)
        if p not in out:
            out.append(p)
    return out


def q_math(r):
    t = r.randrange(12)
    if t == 8:
        a, b, c = r.sample([5, 7, 8, 9, 11, 13], 3)
        n = r.randint(100, 999)
        first = next(x for x in range(100, 5000) if all(x % m == n % m for m in (a, b, c)))
        return ("一个不小于 100 的整数，除以 %d 余 %d，除以 %d 余 %d，除以 %d 余 %d。满足条件的最小整数是多少？"
                % (a, n % a, b, n % b, c, n % c), first)
    if t == 9:
        a, b, hi = r.choice([3, 4, 6]), r.choice([5, 7, 9]), r.randrange(300, 1200, 50)
        return ("从 1 到 %d 的整数中，能被 %d 整除但不能被 %d 整除的有多少个？" % (hi, a, b),
                sum(1 for x in range(1, hi + 1) if x % a == 0 and x % b))
    if t == 10:
        w, h = r.randint(4, 6), r.randint(3, 5)
        x, y = r.randint(1, w - 1), r.randint(1, h - 1)
        ways = [[0] * (h + 1) for _ in range(w + 1)]
        for i in range(w + 1):
            for j in range(h + 1):
                ways[i][j] = 0 if (i, j) == (x, y) else 1 if i + j == 0 else (
                    (ways[i - 1][j] if i else 0) + (ways[i][j - 1] if j else 0))
        return ("方格路网上，从 (0, 0) 走到 (%d, %d)，每步只能向右或向上走一格，并且不能经过路口 (%d, %d)。一共有多少种走法？"
                % (w, h, x, y), ways[w][h])
    if t == 11:
        digits, k = sorted(r.sample(range(1, 10), 5)), r.choice([3, 4])
        even = sum(1 for p in itertools.permutations(digits, k) if p[-1] % 2 == 0)
        return ("用数字 %s 组成没有重复数字的 %s位数，其中偶数有多少个？" % ("、".join(map(str, digits)), "三四"[k - 3]), even)
    if t == 0:
        price, off, n, cut = r.randrange(40, 200, 5), r.choice([6, 7, 8, 9]), r.randint(3, 9), r.randrange(10, 60, 10)
        return ("一件商品原价 %d 元，打 %d 折后再买 %d 件，结账时又减 %d 元。一共付多少元？" % (price, off, n, cut),
                price * off * n / 10 - cut)
    if t == 1:
        v1, v2, h1, h2 = r.randrange(40, 90, 5), r.randrange(50, 120, 10), r.randint(2, 5), r.randint(1, 4)
        return ("一辆车先以每小时 %d 千米行驶 %d 小时，再以每小时 %d 千米行驶 %d 小时，然后原路返回了全程的一半。"
                "此时它离出发点多少千米？" % (v1, h1, v2, h2), (v1 * h1 + v2 * h2) / 2)
    if t == 2:
        a, b, days = r.choice([(6, 12, 4), (10, 15, 6), (12, 24, 8), (20, 30, 12), (9, 18, 6)])
        n = r.randint(2, 6)
        return ("甲单独完成一项工作要 %d 天，乙单独要 %d 天。两人合作完成 %d 项同样的工作，要多少天？" % (a, b, n), days * n)
    if t == 3:
        total, m, x = r.randrange(200, 900, 10), r.randint(3, 7), r.randrange(6, 40, 2)
        left = total - m * x
        return ("仓库有 %d 箱货，运走 %d 车，每车 %d 箱。剩下的平均分给 2 个分店，每个分店先留 3 箱作展品，"
                "两个分店一共还能卖多少箱？" % (total, m, x), left - 6)
    if t == 4:
        n, d, k = r.randint(200, 999), r.randint(7, 19), r.randint(3, 9)
        return ("%d 除以 %d 的余数，再乘以 %d，结果是多少？" % (n, d, k), n % d * k)
    if t == 5:
        a, k = r.randint(8, 30), r.randint(2, 4)
        gap = r.randint(3, 9)
        return ("爸爸今年的年龄是小明的 %d 倍多 %d 岁，小明今年 %d 岁。%d 年后两人年龄之和是多少？"
                % (k, gap, a, gap), a + k * a + gap + 2 * gap)
    if t == 6:
        xs = [r.randint(60, 100) for _ in range(5)]
        y = r.randint(60, 100)
        # 换成能整除的平均数
        xs[-1] -= (sum(xs) + y) % 6
        return ("五次测验的成绩分别是 %s，第六次是 %d 分。六次的平均分是多少？" % ("、".join(map(str, xs)), y), (sum(xs) + y) / 6)
    n, k = r.randint(6, 10), r.randint(2, 3)
    c = 1
    for i in range(k):
        c = c * (n - i) // (i + 1)
    e = r.randint(2, 5)
    return ("从 %d 名同学里选 %d 人参加比赛，不分先后，有多少种选法？再把这个数乘以 %d，结果是多少？" % (n, k, e), c * e)


def q_logic(r):
    n = r.choice([4, 5, 6])
    names = person(r, n)
    order = names[:]
    r.shuffle(order)
    pairs = list(zip(order, order[1:]))
    r.shuffle(pairs)
    clues = ["%s紧挨在%s前面到" % (a, b) if r.random() < 0.5 else "%s到达后，下一个到的就是%s" % (a, b) for a, b in pairs]
    k = r.randrange(n)
    return ("%s 共 %d 人先后到达会场，没有人同时到。已知：%s。请问第 %d 个到的是谁？"
            % ("、".join(names), n, "；".join(clues), k + 1), order[k])


def q_truth(r):
    """真话假话题。穷举检查，保证只有一个答案。"""
    while True:
        names = person(r, 4)
        thief = r.randrange(4)
        says = []
        for i in range(4):
            j = r.choice([x for x in range(4) if x != i])
            says.append((i, j, r.random() < 0.5))
        truth = lambda t: sum((t == j) == yes for _, j, yes in says)
        want = truth(thief)
        if [t for t in range(4) if truth(t) == want] == [thief] and 0 < want < 4:
            text = "；".join("%s说“%s%s拿的”" % (names[i], "是" if yes else "不是", names[j]) for i, j, yes in says)
            return ("有一把钥匙被四个人中的一个拿走了。%s。四句话里恰好有 %d 句是真的。钥匙是谁拿的？" % (text, want), names[thief])


def q_extract(r):
    a, b, c = person(r, 3)
    city, dept = r.choice(CITIES), r.choice(DEPTS)
    room, amount, day = r.randint(101, 699), r.randrange(1200, 9800, 10), r.randint(1, 28)
    text = ("%s 从%s寄来一份材料，由%s的%s签收，放在 %d 房间。报销单由%s提交，金额 %d 元，要求 3 月 %d 日前办完。"
            "原定金额是 %d 元，后来作废。" % (a, city, dept, b, room, c, amount, day, amount + r.randrange(100, 900, 10)))
    keys = {"签收人": b, "报销金额": amount, "房间号": room, "寄出城市": city, "提交报销的人": c, "截止日": day, "部门": dept}
    pick = r.sample(list(keys), 3)
    return ("阅读材料，只输出一个 JSON 对象，不要其他文字。字段为：%s。其中金额、房间号和截止日填数字。\n\n材料：%s"
            % ("、".join(pick), text), {k: keys[k] for k in pick})


def q_format(r):
    topic = r.choice(["怎样保护视力", "图书馆的使用规则", "早起的好处", "实验室安全", "如何节约用电", "给新生的建议", "怎样做读书笔记", "防止网络诈骗"])
    n = r.randint(3, 6)
    ban = r.choice(["可以", "我们", "需要", "一定", "首先"])
    t = r.randrange(4)
    if t == 0:
        rule = dict(lines=n, prefix="- ", ban=ban)
        text = "围绕“%s”写 %d 条，每条单独一行，并且都以“- ”开头。全文不能出现“%s”这个词，不要写标题和其他说明。" % (topic, n, ban)
    elif t == 1:
        rule = dict(lines=n, numbered=True, max_chars=20)
        text = "围绕“%s”写 %d 条，每条单独一行，用“1. ”“2. ”这样的编号开头。每行（含编号）不超过 20 个字符，不要写其他内容。" % (topic, n)
    elif t == 2:
        end = r.choice(["以上。", "完毕。", "谢谢大家。"])
        rule = dict(end=end, min_chars=40, max_total=120, ban=ban)
        text = "用一段话介绍“%s”，总长 40 到 120 个字符，不能出现“%s”，最后必须以“%s”结尾。" % (topic, ban, end)
    else:
        keys = r.choice([["title", "points"], ["topic", "tips"], ["name", "items"]])
        rule = dict(json_keys=keys, list_key=keys[1], list_len=n)
        text = ("围绕“%s”输出一个 JSON 对象，只有 %s 和 %s 两个字段。%s 是字符串，%s 是恰好 %d 个字符串组成的数组。不要输出其他文字。"
                % (topic, keys[0], keys[1], keys[0], keys[1], n))
    return text, rule


def q_long(r):
    n = r.randint(45, 70)
    rows, codes = [], {}
    for i in r.sample(range(100, 999), n):
        codes[i] = (r.randint(1000, 9999), r.choice(DEPTS))
        rows.append("%d 号柜归%s使用，钥匙编号 %d，上次检查没有发现异常，下次检查时间另行通知。" % (i, codes[i][1], codes[i][0]))
    k = r.choice(list(codes))
    return ("下面是储物柜登记表。\n\n%s\n\n请问 %d 号柜的钥匙编号是多少？" % ("\n".join(rows), k), codes[k][0])


def q_code(r):
    t = r.randrange(5)
    a, b, n = r.randint(2, 9), r.randint(2, 9), r.randint(4, 8)
    if t == 0:
        xs = [r.randint(1, 30) for _ in range(n)]
        code = "xs = %r\ntotal = 0\nfor i, x in enumerate(xs):\n    if i %% 2 == 0:\n        total += x\n    else:\n        total -= 1\nprint(total)" % xs
        ans = sum(x if i % 2 == 0 else -1 for i, x in enumerate(xs))
    elif t == 1:
        code = "def f(n):\n    return %d if n < 2 else f(n - 1) + f(n - 2)\n\nprint(f(%d))" % (a, n)
        x, y = a, a
        for _ in range(n - 1):
            x, y = y, x + y
        ans = y
    elif t == 2:
        xs = [r.randint(1, 20) for _ in range(n)]
        code = "xs = %r\nys = sorted(set(x %% %d for x in xs))\nprint(len(ys) * ys[-1])" % (xs, a + 3)
        ys = sorted({x % (a + 3) for x in xs})
        ans = len(ys) * ys[-1]
    elif t == 3:
        x = r.randint(100, 900)
        code = "x = %d\ncount = 0\nwhile x > 1:\n    x = x // 2 if x %% 2 == 0 else x - 1\n    count += 1\nprint(count)" % x
        ans = 0
        while x > 1:
            x = x // 2 if x % 2 == 0 else x - 1
            ans += 1
    else:
        code = "a, b = %d, %d\nfor _ in range(%d):\n    a, b = b, a + b\nprint(a * 2 - b)" % (a, b, n)
        x, y = a, b
        for _ in range(n):
            x, y = y, x + y
        ans = x * 2 - y
    return "下面这段 Python 程序会打印什么数？\n\n```python\n%s\n```" % code, ans


GENERATORS = [("数学应用", q_math, "number"), ("逻辑推理", None, "exact"), ("信息抽取", q_extract, "json"),
              ("按格式写作", q_format, "format"), ("长文查找", q_long, "number"), ("读懂代码", q_code, "number")]


def generate(seed=42, per_category=60):
    """轮流从各类里取题，所以任意取前 N 道，各类比例都差不多。"""
    streams = {}
    for name, fn, kind in GENERATORS:
        r = random.Random("%s-%s" % (seed, name))
        rows, seen = [], set()
        while len(rows) < per_category:
            f = fn or (q_logic if len(rows) % 2 else q_truth)
            text, ans = f(r)
            if text in seen:
                continue
            seen.add(text)
            if kind == "number":
                check(abs(ans - round(ans, 4)) < 1e-9, "题目答案不是有限小数")
                ans = int(ans) if float(ans).is_integer() else round(ans, 4)
            rows.append(dict(category=name, kind=kind, answer=ans,
                             prompt=text if kind in ("json", "format") else text + ASK))
        streams[name] = rows
    know = [dict(category="常识知识", kind="choice", answer=q["answer"], prompt=q["question"] + "\n" + "\n".join(
        "%s. %s" % x for x in zip("ABCD", q["options"])) + "\n\n可以先思考，最后单独用一行写出选项字母，格式为“答案：字母”。")
            for q in load(ROOT / "data" / "knowledge.json")]
    random.Random("%s-know" % seed).shuffle(know)
    streams["常识知识"] = know
    out = []
    for group in itertools.zip_longest(*streams.values()):
        out += [q for q in group if q]
    for i, q in enumerate(out):
        q["id"] = "q%04d" % (i + 1)
    return out


def builtin(seed=42):
    base = load(ROOT / "data" / "language.json")
    items = generate(seed)
    suite = dict(name="自带题库", seed=seed, items=items, ppl=base["ppl"],
                 bleu=[dict(q, id="t%03d" % (i + 1)) for i, q in enumerate(base["bleu"])])
    suite["id"] = "builtin-%s" % digest(suite)[:10]
    return suite


KINDS = ("number", "choice", "exact", "contains", "json")


def custom(name, text):
    """读入使用者自己的题：JSON 数组，或每行一个 JSON。"""
    name = str(name).strip()[:40]
    check(name, "给题库起个名字")
    check(len(text) <= 20 * 1024 * 1024, "题库文件不能超过 20 MB")
    text = text.lstrip("\ufeff").strip()
    try:
        rows = json.loads(text) if text.startswith("[") else [json.loads(x) for x in text.splitlines() if x.strip()]
    except ValueError as e:
        check(False, "题库不是有效的 JSON：%s" % e)
    check(isinstance(rows, list) and 10 <= len(rows) <= 20000, "题库需要 10 到 20000 道题")
    items = []
    for i, q in enumerate(rows, 1):
        where = "第 %d 题" % i
        check(isinstance(q, dict), where + "格式不对")
        kind, ans = q.get("kind", "exact"), q.get("answer")
        check(isinstance(q.get("prompt"), str) and q["prompt"].strip(), where + "缺少 prompt")
        check(kind in KINDS, where + "的 kind 只能是 " + "、".join(KINDS))
        if kind == "number":
            check(type(ans) in (int, float), where + "的答案要填数字")
        elif kind == "json":
            check(isinstance(ans, dict) and ans, where + "的答案要填 JSON 对象")
        else:
            check(isinstance(ans, str) and ans.strip(), where + "的答案要填文字")
            if kind == "choice":
                check(len(ans) == 1 and ans.upper() in "ABCDEFGH", where + "的答案要填一个字母")
                ans = ans.upper()
        tail = ASK if kind in ("number", "exact", "choice") else ""
        items.append(dict(id="c%05d" % i, category=str(q.get("category") or "自定义")[:20], kind=kind,
                          prompt=q["prompt"] + tail, answer=ans))
    suite = dict(name=name, seed=None, items=items, ppl=[], bleu=[])
    suite["id"] = "custom-%s" % digest(suite)[:10]
    return suite
