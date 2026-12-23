"""网页和接口。所有请求都要带访问密钥。"""
import http.client
import json
import mimetypes
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import __version__, catalog, flows, hardware, report, results, standard
from .engine import DEMO
from .util import ROOT, UserError, check, model_id

TITLES = dict(evaluate="现场测试", select="自动选型", deploy="部署", accept="验收", stop="停止服务", tune="调优对照",
              standard="公开题集", download="下载")
BODY_LIMIT = 24 * 1024 * 1024
PER_KEY = 8  # 每个普通用户最多同时发几个请求，免得一个人占满


def whole(v, lo, hi, what):
    check(type(v) is int and lo <= v <= hi, "%s应是 %d 到 %d 之间的整数" % (what, lo, hi))
    return v


def clean(kind, raw, p):
    """逐项核对任务参数，只留下认识的。"""
    check(isinstance(raw, dict), "参数格式不对")
    out = {}

    def models():
        check(isinstance(raw.get("models"), list) and raw["models"], "请至少选一个模型")
        out["models"] = [m["id"] for m in flows.pick_models(p, raw["models"])]
        out["unattended"], out["pause_service"] = bool(raw.get("unattended")), bool(raw.get("pause_service"))

    def loads(default, rounds):
        levels = raw.get("levels", default)
        check(isinstance(levels, list) and 1 <= len(levels) <= 8, "同时人数最多填 8 档")
        out["levels"] = sorted({whole(x, 1, 256, "同时人数") for x in levels} | {1})  # 单人速度必须测
        out["rounds"] = whole(raw.get("rounds", rounds), 1, 20, "轮数")

    def one():
        out["model"] = p.model(raw.get("model"))["id"]

    if kind == "evaluate":
        models()
        loads([1, 4, 8, 16], 3)
        out["suite"] = p.suite(raw.get("suite"))["id"]
        out["questions"] = whole(raw.get("questions", 140), 5, 20000, "题数")
    elif kind == "select":
        models()
        loads([1, 4, 8, 16], 3)
        out["suite"] = p.suite(raw.get("suite"))["id"]
        plan = raw.get("plan", [35, 105, 280])
        check(isinstance(plan, list) and 1 <= len(plan) <= 6, "题数安排要填 1 到 6 轮")
        out["plan"] = [whole(x, 5, 20000, "题数") for x in plan]
        check(out["plan"] == sorted(set(out["plan"])), "每一轮的题数要比上一轮多")
        out["level"] = whole(raw.get("level", 8), 1, 256, "同时人数")
        for k in ("min_tps", "max_ttft_ms"):
            if raw.get(k) is not None:
                check(type(raw[k]) in (int, float) and 0 < raw[k] < 1e7, "要求的速度和首字时间要填正数")
                out[k] = raw[k]
    elif kind == "deploy":
        one()
        out["accept"] = bool(raw.get("accept", True))
        loads([1, 4, 8, 16], 3)
        out["questions"] = whole(raw.get("questions", 70), 5, 20000, "题数")
    elif kind == "accept":
        loads([1, 4, 8, 16], 3)
        out["questions"] = whole(raw.get("questions", 70), 5, 20000, "题数")
        out["suite"] = p.suite(raw.get("suite"))["id"]
    elif kind == "tune":
        label = str(raw.get("label") or "").strip()[:40]
        check(label, "给这一组起个名字，例如“风扇 30%”")
        out.update(label=label, level=whole(raw.get("level", 8), 1, 256, "同时人数"), rounds=whole(raw.get("rounds", 5), 3, 20, "轮数"))
    elif kind == "standard":
        models()
        sets = raw.get("sets")
        check(isinstance(sets, list) and sets and set(sets) <= set(standard.SETS) and len(set(sets)) == len(sets), "请选择公开题集")
        out["sets"] = sets
        total = raw.get("total", "default")
        out["total"] = total if total in ("default", None) else whole(total, 1, 100000, "题数")
    elif kind == "download":
        one()
    else:
        check(kind == "stop", "没有这种任务")
    return out


class App:
    def __init__(self, store, platform, manager):
        self.store, self.p, self.m = store, platform, manager
        self.gate, self.using, self.using_lock = threading.BoundedSemaphore(64), {}, threading.Lock()
        self.hw_lock, self.hw, self.hw_at = threading.Lock(), None, 0

    def hardware(self, fresh=False):
        with self.hw_lock:
            if fresh or not self.hw or time.monotonic() - self.hw_at > 20:
                self.hw, self.hw_at = self.p.hardware(), time.monotonic()
            return self.hw

    # ---- 查询 ----
    def get(self, path, q, who):
        admin = who["role"] == "admin"
        arg = lambda k: (q.get(k) or [None])[0]
        num = lambda k: int(arg(k)) if (arg(k) or "").isdigit() else check(False, "编号不对")
        if path == "/api/state":
            jobs = [self.job_view(j) for j in self.store.rows("select * from jobs where status in ('queued','running','waiting') order by id")]
            d = self.p.deployment()
            s = self.store.settings()
            return dict(version=__version__, role=who["role"], name=who["name"], demo=DEMO, jobs=jobs, blocked=hardware.blocked(),
                        deployment=self.deployment_view(d) if d else None, suites=self.p.suites(), settings=s if admin else None,
                        sets=[dict(id=k, name=v[0], code=v[3], total=v[2]) for k, v in standard.SETS.items()])
        if path == "/api/hardware":
            hw = self.hardware(arg("fresh") == "1")
            s = self.store.settings()
            return dict(hardware=hw, findings=hardware.analyse(hw, s, hardware.gpu_processes()), advice=hardware.advice(hw))
        if path == "/api/live":
            return dict(gpus=[{k: g[k] for k in ("index", "name", "temp_c", "power_w", "used_mib", "total_mib", "util_pct")} for g in hardware.query_gpus()])
        if path == "/api/board":
            suite = self.p.suite(arg("suite"))
            s = self.store.settings()
            rows = results.board(self.store, self.hardware(), s, suite["id"], self.p.models(), self.p.source)
            rec = results.recommend(self.store, rows, suite["id"], self.p.source)
            custom = {m["id"] for m in self.store.custom_models()}
            for r in rows:
                r["custom"] = r["id"] in custom
            names = {x["model"]["id"] for x in rows}
            known = [r for r in rows if r["fit"]["state"] != "no"]
            return dict(rows=rows, recommend=rec, tiers=[m["id"] for m in catalog.tiers([r["model"] for r in known])] if known else [],
                        need=dict(min_tps=s["min_tps"], max_ttft_ms=s["max_ttft_ms"], weights=s["weights"]), suite=suite["id"], total=len(names),
                        standard=self.store.rows("select m.model,m.name,m.value,m.n,m.detail,r.finished from metrics m join runs r on r.id=m.run "
                                                 "where r.kind='standard' and r.source=? order by m.run", self.p.source))
        if path == "/api/jobs":
            return dict(jobs=[self.job_view(j) for j in self.store.rows("select * from jobs order by id desc limit 100")])
        if path == "/api/job":
            j = self.store.one("select * from jobs where id=?", num("id"))
            check(j, "没有这个任务")
            v = self.job_view(j, True)
            if admin:
                f = self.store.home / "jobs" / ("%d.log" % j["id"])
                v["log"] = f.read_text("utf-8", "replace")[-20000:] if f.exists() else ""
                v["params"] = json.loads(j["params"])
            return v
        if path == "/api/deployments":
            return dict(rows=[self.deployment_view(d) for d in self.store.rows("select * from deployments order by id desc limit 50")])
        if path == "/api/runs":
            return dict(rows=self.store.rows("select r.id,r.model,r.kind,r.label,r.hw_class,r.source,r.suite,r.status,r.started,r.finished,r.note,"
                                             "(select count(*) from items i where i.run=r.id) items,(select avg(stream_tps) from perf p where p.run=r.id and p.level=1) tps "
                                             "from runs r order by r.id desc limit 300"))
        if path == "/api/run":
            rid = num("id")
            r = self.store.one("select * from runs where id=?", rid)
            check(r, "没有这次测试")
            return dict(run=r, perf=self.store.rows("select * from perf where run=? order by level,round", rid),
                        metrics=self.store.rows("select name,value,n,detail from metrics where run=?", rid),
                        items=self.store.rows("select item,category,status,correct,output_tokens,thinking_tokens,round(e2e_s,2) e2e_s,substr(answer,1,400) answer,origin "
                                              "from items where run=? order by correct,item limit 500", rid) if admin else [])
        if path == "/api/compare":
            a, b = num("a"), num("b")
            info = [self.store.one("select * from runs where id=? and status='done'", x) for x in (a, b)]
            check(all(info) and a != b, "请选两组已经测完的数据")
            check(info[0]["model"] == info[1]["model"] and info[0]["hw_class"] == info[1]["hw_class"] and info[0]["source"] == info[1]["source"],
                  "两组必须是同一台机器上的同一个模型")
            return dict(a=info[0], b=info[1], rows=results.compare(self.store, a, b))
        if path == "/api/report":
            name = arg("name") or ""
            check(re.fullmatch(r"(选型报告|验收报告)-\d+\.md", name), "没有这份报告")
            f = self.store.home / "reports" / name
            check(f.is_file(), "没有这份报告")
            return dict(name=name, text=f.read_text("utf-8"))
        if path == "/api/reports":
            root = self.store.home / "reports"
            return dict(rows=[dict(name=f.name, at=time.strftime("%Y-%m-%d %H:%M", time.localtime(f.stat().st_mtime)))
                              for f in sorted(root.glob("*.md"), key=lambda x: -x.stat().st_mtime)] if root.is_dir() else [])
        check(admin, "需要管理员密钥")
        if path == "/api/keys":
            return dict(rows=self.store.rows("select id,name,role,created,revoked,requests,tokens from keys order by id"))
        if path == "/api/trash":
            return dict(rows=flows.trash(self.p))
        if path == "/api/audit":
            return dict(rows=self.store.rows("select * from audit order by rowid desc limit 200"))
        return None

    # ---- 修改（管理员） ----
    def post(self, path, d, who):
        check(who["role"] == "admin", "需要管理员密钥")
        done = {}
        if path == "/api/job":
            kind = d.get("kind")
            check(kind in flows.FLOWS, "没有这种任务")
            hardware.refuse_blocked()
            params = clean(kind, d.get("params") or {}, self.p)
            names = params.get("models") or [params.get("model") or params.get("label") or ""]
            title = TITLES[kind] + ("：" + names[0].split("/")[-1] if names[0] else "") + (" 等 %d 个" % len(names) if len(names) > 1 else "")
            done = dict(id=self.m.submit(kind, title, params, who["name"]))
        elif path == "/api/job/again":
            j = self.store.one("select * from jobs where id=?", d.get("id"))
            check(j and j["status"] in ("interrupted", "cancelled", "failed"), "这个任务不需要重新运行")
            done = dict(id=self.m.submit(j["kind"], j["title"], json.loads(j["params"]), who["name"]))
        elif path == "/api/job/stop":
            self.m.stop_job(d.get("id"))
        elif path == "/api/job/answer":
            self.m.answer(d.get("id"), d.get("choice"))
        elif path == "/api/settings":
            self.store.save_settings(d)
            self.hw = None
        elif path == "/api/model":
            m = catalog.validate(d)
            check(m["id"] not in {x["id"] for x in catalog.builtin()}, "自带目录里已经有这个模型")
            self.store.run("insert or replace into models values(?,?,datetime('now','localtime'))", m["id"], json.dumps(m, ensure_ascii=False))
        elif path == "/api/model/forget":
            self.store.run("delete from models where id=?", model_id(d.get("id")))
        elif path == "/api/suite":
            check(isinstance(d.get("text"), str), "请选择题库文件")
            done = dict(id=self.p.add_suite(d.get("name"), d["text"]))
        elif path == "/api/keys":
            kid, key = self.store.new_key(d.get("name", ""), d.get("role", "user"))
            done = dict(id=kid, key=key)
        elif path == "/api/keys/revoke":
            row = self.store.one("select * from keys where id=? and revoked is null", d.get("id"))
            check(row, "没有这个密钥")
            left = self.store.one("select count(*) n from keys where role='admin' and revoked is null and id<>?", row["id"])["n"]
            check(row["role"] != "admin" or left, "这是最后一个管理员密钥，不能停用")
            self.store.run("update keys set revoked=datetime('now','localtime') where id=?", row["id"])
        elif path == "/api/weights/remove":
            done = dict(name=flows.remove_weights(self.p, model_id(d.get("id")), d.get("confirm")))
        elif path == "/api/weights/restore":
            flows.restore_weights(self.p, str(d.get("name")))
        elif path == "/api/weights/purge":
            flows.purge_weights(self.p, str(d.get("name")), d.get("confirm"))
        else:
            return None
        detail = {k: v for k, v in d.items() if k != "text"}
        self.store.log(who["name"], path, json.dumps(detail, ensure_ascii=False))
        return dict(ok=True, **done)

    def job_view(self, j, full=False):
        v = {k: j[k] for k in ("id", "kind", "title", "status", "message", "done", "total", "created", "started", "finished", "who")}
        v["question"] = json.loads(j["question"]) if j["question"] else None
        res = json.loads(j["result"]) if j["result"] else None
        v["result"] = res if full or not res else {k: res[k] for k in ("report", "pick", "passed") if k in res}
        return v

    def deployment_view(self, d):
        v = {k: d[k] for k in ("id", "model", "status", "port", "started", "stopped", "message")}
        v["config"], v["verify"] = json.loads(d["config"] or "{}"), json.loads(d["verify"]) if d["verify"] else None
        return v


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ModelPlatform"
    sys_version = ""
    timeout = 120
    app = None

    def log_message(self, *a):
        pass

    def reply(self, code, body, kind="application/json; charset=utf-8", extra=()):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer"),
                     ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")) + tuple(extra):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def who(self):
        key = self.headers.get("X-Access-Key") or ""
        auth = self.headers.get("Authorization") or ""
        if auth.startswith("Bearer "):
            key = auth[7:].strip()
        w = self.app.store.who(key)
        if not w:
            time.sleep(0.4)
        return w

    def handle_api(self, fn):
        try:
            return fn()
        except UserError as e:
            self.reply(400, dict(error=str(e)))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as e:
            self.reply(500, dict(error="平台内部出错：%s" % type(e).__name__))
            import traceback
            traceback.print_exc()

    def do_GET(self):
        self.handle_api(self._get)

    def _get(self):
        u = urlsplit(self.path)
        if not u.path.startswith(("/api/", "/v1/")):
            name = "index.html" if u.path == "/" else u.path[1:]
            f = ROOT / "web" / name
            if name not in ("index.html", "app.js", "style.css") or not f.is_file():
                return self.reply(404, b"not found", "text/plain")
            return self.reply(200, f.read_bytes(), (mimetypes.guess_type(name)[0] or "text/plain") + "; charset=utf-8")
        w = self.who()
        if not w:
            return self.reply(401, dict(error="访问密钥不对，或已被停用"))
        if u.path == "/v1/models":
            d = self.app.p.deployment()
            return self.reply(200, dict(object="list", data=[dict(id=d["model"], object="model")] if d else []))
        if u.path == "/api/export":
            check(w["role"] == "admin", "需要管理员密钥")
            return self.reply(200, report.bundle(self.app.store), "application/zip",
                              [("Content-Disposition", "attachment; filename=platform-data.zip")])
        out = self.app.get(u.path, parse_qs(u.query), w)
        self.reply(200, out) if out is not None else self.reply(404, dict(error="没有这个接口"))

    def do_POST(self):
        self.handle_api(self._post)

    def _post(self):
        size = self.headers.get("Content-Length") or ""
        if not size.isdigit() or int(size) > BODY_LIMIT:
            self.close_connection = True
            return self.reply(413, dict(error="内容太大或格式不对"))
        body = self.rfile.read(int(size))
        w = self.who()
        if not w:
            return self.reply(401, dict(error="访问密钥不对，或已被停用"))
        try:
            d = json.loads(body or b"{}")
        except ValueError:
            d = None
        check(isinstance(d, dict), "请求不是有效的 JSON")
        path = urlsplit(self.path).path
        if path == "/v1/chat/completions":
            return self.chat(d, w)
        out = self.app.post(path, d, w)
        self.reply(200, out) if out is not None else self.reply(404, dict(error="没有这个接口"))

    # ---- 给大家用的对话接口，兼容 OpenAI 格式 ----
    def chat(self, d, w):
        app = self.app
        dep = app.p.deployment()
        if not dep:
            return self.reply(503, dict(error="现在没有正在运行的模型"))
        msgs = d.get("messages")
        check(isinstance(msgs, list) and 1 <= len(msgs) <= 200 and all(
            isinstance(m, dict) and m.get("role") in ("system", "user", "assistant") and isinstance(m.get("content"), str) for m in msgs),
              "messages 格式不对，目前只支持文字")
        check(sum(len(m["content"]) for m in msgs) <= 400000, "内容太长")
        s = app.store.settings()
        cap = s["max_tokens_thinking"] if app.p.model(dep["model"])["reasoning_parser"] else s["chat_max_tokens"]
        want = d.get("max_tokens") or d.get("max_completion_tokens") or cap
        check(type(want) is int and want > 0, "max_tokens 要填正整数")
        send = {k: d[k] for k in ("temperature", "top_p", "stop", "seed", "presence_penalty", "frequency_penalty", "response_format") if k in d}
        stream = bool(d.get("stream"))
        send.update(model=dep["model"], messages=[dict(role=m["role"], content=m["content"]) for m in msgs], max_tokens=min(want, cap), stream=stream)
        if stream:
            send["stream_options"] = dict(include_usage=True)
        with app.using_lock:
            if w["role"] != "admin" and app.using.get(w["id"], 0) >= PER_KEY:
                return self.reply(429, dict(error="你同时发的请求太多了，每人最多 %d 个" % PER_KEY))
            if not app.gate.acquire(blocking=False):
                return self.reply(429, dict(error="现在使用的人太多，请稍后再试"))
            app.using[w["id"]] = app.using.get(w["id"], 0) + 1
        tokens, started, conn = 0, False, http.client.HTTPConnection("127.0.0.1", dep["port"], timeout=s["timeout_s"])
        try:
            conn.request("POST", "/v1/chat/completions", json.dumps(send).encode(), {"Content-Type": "application/json"})
            r = conn.getresponse()
            if not stream or r.status != 200:
                data = r.read(BODY_LIMIT)
                try:
                    tokens = (json.loads(data).get("usage") or {}).get("total_tokens") or 0
                except (ValueError, AttributeError):
                    pass
                return self.reply(r.status, data)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = started = True
            for line in r:
                self.wfile.write(line)
                if line == b"\n":
                    self.wfile.flush()
                if b'"usage"' in line:
                    try:
                        tokens = (json.loads(line[5:]).get("usage") or {}).get("total_tokens") or tokens
                    except ValueError:
                        pass
        except (OSError, http.client.HTTPException) as e:
            if started or isinstance(e, (BrokenPipeError, ConnectionResetError)):
                self.close_connection = True
            else:
                self.reply(502, dict(error="模型服务没有响应"))
        finally:
            conn.close()
            app.gate.release()
            with app.using_lock:
                app.using[w["id"]] -= 1
            app.store.run("update keys set requests=requests+1, tokens=tokens+? where id=?", tokens, w["id"])


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


def make(store, platform, manager, host, port):
    handler = type("BoundHandler", (Handler,), dict(app=App(store, platform, manager)))
    return Server((host, port), handler)
