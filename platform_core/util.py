"""公用小工具。"""
import hashlib
import json
import math
import os
import re
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class UserError(ValueError):
    """可以直接给使用者看的错误。"""


def check(ok, message):
    if not ok:
        raise UserError(message)


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def model_id(name):
    check(isinstance(name, str) and MODEL_ID.fullmatch(name) and ".." not in name,
          "模型名应为“组织/模型”的形式，例如 Qwen/Qwen3-32B-FP8")
    return name


def slug(name):
    return model_id(name).replace("/", "__")


def load(path, default=None):
    path = Path(path)
    if not path.is_file():
        return default
    return json.loads(path.read_text("utf-8"))


def dump(path, data, mode=0o600):
    """先写临时文件再替换，断电不会留下半个文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def percentile(values, p):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] if lo == hi else s[lo] * (hi - k) + s[hi] * (k - lo)


def mean_sd(values):
    if not values:
        return None, None
    m = sum(values) / len(values)
    if len(values) < 2:
        return m, 0.0
    return m, math.sqrt(sum((x - m) ** 2 for x in values) / (len(values) - 1))


def md(text):
    """放进 Markdown 表格前转义。"""
    s = " ".join(str(text).split())
    return re.sub(r"([\\|`*\[\]<>])", r"\\\1", s)


# 演示模式把时钟调快，模拟服务按同样倍数变快，这样几分钟就能走完整个流程。
SPEEDUP = float(os.environ.get("PLATFORM_SPEEDUP", "1"))


def clock():
    return time.perf_counter() * SPEEDUP


def nap(seconds):
    time.sleep(seconds / SPEEDUP)
