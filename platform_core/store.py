"""所有记录进一个 SQLite 文件。只增不改：测评记录没有删除入口。"""
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
from pathlib import Path

from .util import check, load, now

SCHEMA = """
create table if not exists settings(k text primary key, v text not null);
create table if not exists keys(id integer primary key, name text, role text, hash text unique,
  created text, revoked text, requests integer default 0, tokens integer default 0);
create table if not exists models(id text primary key, body text not null, created text);
create table if not exists hardware(sig text primary key, class text, bandwidth real, body text, seen text);
create table if not exists jobs(id integer primary key, kind text, title text, params text, status text,
  message text, done integer default 0, total integer default 0, question text, result text,
  created text, started text, finished text, who text);
create table if not exists runs(id integer primary key, job integer, model text, kind text, label text,
  hw_class text, hw_sig text, bandwidth real, source text, suite text, config text, status text,
  started text, finished text, note text);
create table if not exists items(run integer, model text, suite text, item text, category text, status text,
  correct integer, prompt_tokens integer, output_tokens integer, thinking_tokens integer,
  ttft_ms real, e2e_s real, answer text, origin integer, primary key(run, item));
create index if not exists items_model on items(suite, model);
create table if not exists perf(run integer, model text, level integer, round integer, requests integer,
  failed integer, tps real, stream_tps real, ttft_p50 real, ttft_p95 real, e2e_p95 real, watts real,
  joule_per_token real, temp_c real);
create table if not exists metrics(run integer, model text, name text, value real, n integer, detail text);
create table if not exists deployments(id integer primary key, model text, status text, port integer, pid integer,
  config text, started text, stopped text, verify text, message text);
create table if not exists audit(ts text, who text, action text, detail text);
"""

DEFAULTS = dict(
    models_root="/data/models", gpu_indices=[], vllm_cmd="", modelscope_cmd="", evalscope_cmd="",
    port_eval=18001, port_serve=18000, max_model_len=16384, gpu_memory_utilization=0.90, startup_s=1200,
    timeout_s=600, max_tokens=1024, max_tokens_thinking=8192, concurrency=8,
    max_temp_c=80, max_fail_rate=0.20, min_free_gb=100, sample_s=1.0,
    weights=dict(quality=60, speed=25, energy=15),
    quality_weights=dict(ppl=20, bleu=20, bench=60),
    min_tps=15, max_ttft_ms=3000, elec_price=0.65, pue=1.35, chat_max_tokens=2048,
    notify_url="",
)


class Store:
    def __init__(self, home):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.home.chmod(0o700)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.home / "platform.db"), check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        with self.lock, self.db:
            self.db.execute("pragma journal_mode=wal")
            self.db.executescript(SCHEMA)
        (self.home / "platform.db").chmod(0o600)

    def run(self, sql, *args):
        with self.lock, self.db:
            return self.db.execute(sql, args)

    def many(self, sql, rows):
        with self.lock, self.db:
            self.db.executemany(sql, rows)

    def rows(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, *args):
        with self.lock:
            r = self.db.execute(sql, args).fetchone()
        return dict(r) if r else None

    def insert(self, table, **f):
        cols = ",".join(f)
        cur = self.run("insert into %s(%s) values(%s)" % (table, cols, ",".join("?" * len(f))), *f.values())
        return cur.lastrowid

    def update(self, table, key, **f):
        self.run("update %s set %s where id=?" % (table, ",".join(k + "=?" for k in f)), *f.values(), key)

    # 设置
    def settings(self):
        out = json.loads(json.dumps(DEFAULTS))
        for r in self.rows("select k,v from settings"):
            if r["k"] in out:
                out[r["k"]] = json.loads(r["v"])
        return out

    def save_settings(self, changes):
        cur = self.settings()
        check(isinstance(changes, dict) and changes and set(changes) <= set(DEFAULTS), "有不认识的设置项")
        for k, v in changes.items():
            base = DEFAULTS[k]
            if isinstance(base, dict):
                check(isinstance(v, dict) and set(v) == set(base) and
                      all(type(x) in (int, float) and 0 <= x <= 1000 for x in v.values()) and sum(v.values()) > 0,
                      "权重要填不小于 0 的数，且不能全是 0")
            elif isinstance(base, list):
                check(isinstance(v, list) and all(type(x) is int and 0 <= x < 64 for x in v), "显卡编号格式不对")
            elif isinstance(base, str):
                check(isinstance(v, str) and len(v) < 500 and "\0" not in v and "\n" not in v, "%s 格式不对" % k)
                if k == "notify_url":
                    check(not v or v.startswith("https://"), "通知地址要以 https:// 开头")
                else:
                    check(not v or v.startswith("/"), "路径要填完整路径，以 / 开头")
            else:
                check(type(v) in (int, float) and v == v and 0 < v < 1e7, "%s 要填正数" % k)
                if type(base) is int and k not in ("max_temp_c",):
                    check(float(v).is_integer(), "%s 要填整数" % k)
                    v = int(v)
            cur[k] = v
        check(cur["models_root"] not in ("", "/"), "模型目录不能是空或根目录")
        check(0.1 <= cur["gpu_memory_utilization"] <= 0.98, "显存占用比例应在 0.1 到 0.98 之间")
        check(cur["max_temp_c"] <= 90, "温度上限不能高于 90°C")
        check(0 < cur["max_fail_rate"] <= 1, "失败率上限应在 0 到 1 之间")
        for k in ("port_eval", "port_serve"):
            check(1024 <= cur[k] <= 65535, "端口应在 1024 到 65535 之间")
        check(cur["port_eval"] != cur["port_serve"], "测试端口和服务端口不能相同")
        check(cur["max_tokens"] < cur["max_model_len"] and cur["max_tokens_thinking"] < cur["max_model_len"],
              "单次输出上限必须小于上下文长度")
        for k in changes:
            self.run("insert or replace into settings values(?,?)", k, json.dumps(cur[k]))
        return cur

    # 访问密钥：只存摘要，明文只在创建时出现一次
    @staticmethod
    def _hash(key):
        return hashlib.sha256(key.encode()).hexdigest()

    def new_key(self, name, role):
        check(role in ("admin", "user"), "角色不对")
        name = str(name).strip()[:40]
        check(name, "给密钥起个名字，方便以后停用")
        key = ("adm-" if role == "admin" else "usr-") + secrets.token_urlsafe(24)
        kid = self.insert("keys", name=name, role=role, hash=self._hash(key), created=now())
        return kid, key

    def who(self, key):
        if not key or len(key) > 200:
            return None
        h = self._hash(key)
        r = self.one("select id,name,role,hash from keys where hash=? and revoked is null", h)
        return r if r and hmac.compare_digest(r["hash"], h) else None

    def log(self, who, action, detail=""):
        self.run("insert into audit values(?,?,?,?)", now(), who, action, str(detail)[:500])

    # 模型与硬件
    def custom_models(self):
        return [json.loads(r["body"]) for r in self.rows("select body from models order by created")]

    def remember_hardware(self, hw):
        from .util import digest
        body = dict(gpus=[{k: g[k] for k in ("name", "total_mib", "driver", "power_limit_w")} for g in hw["gpus"]
                          if g["index"] in hw["chosen"]], cpu=hw["cpu"], ram_mib=hw["ram_mib"], os=hw["os"],
                    vllm=hw["software"].get("vllm"))
        sig = digest(body)[:16]
        self.run("insert or replace into hardware values(?,?,?,?,?)", sig, hw["class"], hw["bandwidth"],
                 json.dumps(body, ensure_ascii=False), now())
        return sig

    def speed_records(self, reference):
        """每个模型在每种硬件上取最近一次实测；没有实测时用随平台附带的参考数据。"""
        out, seen = [], set()
        for r in self.rows(
                "select p.model, avg(p.stream_tps) tps, r.hw_class, r.bandwidth, r.source, r.id run from perf p "
                "join runs r on r.id=p.run where p.level=1 and p.stream_tps is not null and r.kind<>'tune' and r.status='done' "
                "group by p.run, p.model order by p.run desc"):
            key = (r["model"], r["hw_class"])
            if key not in seen:
                seen.add(key)
                out.append(r)
        for r in reference["records"]:
            if (r["model"], reference["hw_class"]) not in seen:
                out.append(dict(model=r["model"], tps=r["tps"], hw_class=reference["hw_class"],
                                bandwidth=reference["bandwidth"], source="参考", run=None))
        return out


def reference():
    from .util import ROOT
    return load(ROOT / "data" / "reference_speed.json")
