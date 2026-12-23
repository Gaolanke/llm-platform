"""任务队列。显卡上的任务一次只跑一个；下载单独排队。"""
import json
import threading
import time
import traceback
import urllib.request

from .util import UserError, check, now


class Cancelled(Exception):
    pass


class SkipModel(Exception):
    """使用者决定跳过这个模型。"""


class Abort(Exception):
    """使用者决定结束整个任务。"""


OPTIONS = dict(retry="重试", go="保留结果，继续", skip="跳过这个模型", abort="结束任务")


class Context:
    def __init__(self, manager, job):
        self.m, self.id, self.kind = manager, job["id"], job["kind"]
        self.store, self.who = manager.store, job["who"]
        self.params = json.loads(job["params"])
        self.cancel = manager.cancels.setdefault(self.id, threading.Event())
        self.path = manager.store.home / "jobs" / ("%d.log" % self.id)
        self.path.parent.mkdir(exist_ok=True)

    def check(self):
        if self.cancel.is_set():
            raise Cancelled()

    def log(self, text):
        with self.path.open("a", encoding="utf-8") as f:
            f.write("%s  %s\n" % (time.strftime("%H:%M:%S"), str(text).replace("\n", "\n          ")))

    def say(self, message, done=None, total=None):
        f = dict(message=message)
        if done is not None:
            f["done"] = done
        if total is not None:
            f["total"] = total
        self.store.update("jobs", self.id, **f)

    def ask(self, text, options=("retry", "skip", "abort"), detail=""):
        """出了问题就停在这里等人决定，不自己跳题、改参数或换模型。"""
        self.check()
        self.log("需要决定：" + text)
        if detail:
            self.log(detail)
        q = dict(text=text, options=[[k, OPTIONS[k]] for k in options], detail=detail[-4000:], at=now())
        ev = threading.Event()
        self.m.waiting[self.id] = [ev, None, set(options)]
        self.store.update("jobs", self.id, status="waiting", question=json.dumps(q, ensure_ascii=False))
        self.m.notify("需要你决定：%s" % text)
        try:
            while not ev.wait(0.3):
                self.check()
            choice = self.m.waiting[self.id][1]
        finally:
            self.m.waiting.pop(self.id, None)
            self.store.update("jobs", self.id, status="running", question=None)
        self.log("选择了：" + OPTIONS[choice])
        if choice == "skip":
            raise SkipModel(text)
        if choice == "abort":
            raise Abort(text)
        return choice


class Manager:
    def __init__(self, store, handlers, lanes):
        self.store, self.handlers, self.lanes = store, handlers, lanes
        self.cancels, self.waiting = {}, {}
        self.wake = threading.Condition()
        self.closing = False
        store.run("update jobs set status='interrupted', question=null, finished=?, message='平台重启，任务中断。可以重新运行，做过的题不会重做' "
                  "where status in ('running','waiting')", now())
        store.run("update runs set status='partial', finished=? where status='running'", now())
        self.threads = [threading.Thread(target=self.loop, args=(lane,), daemon=True) for lane in sorted(set(lanes.values()))]

    def start(self):
        for t in self.threads:
            t.start()

    def submit(self, kind, title, params, who):
        check(kind in self.handlers, "没有这种任务")
        n = self.store.one("select count(*) n from jobs where status in ('queued','running','waiting')")["n"]
        check(n < 50, "排队的任务太多了，先等一等")
        jid = self.store.insert("jobs", kind=kind, title=title, params=json.dumps(params, ensure_ascii=False),
                                status="queued", message="排队中", created=now(), who=who)
        with self.wake:
            self.wake.notify_all()
        return jid

    def stop_job(self, jid):
        job = self.store.one("select * from jobs where id=?", jid)
        check(job, "没有这个任务")
        if job["status"] == "queued":
            self.store.run("update jobs set status='cancelled', message='已取消', finished=? where id=? and status='queued'", now(), jid)
        self.cancels.setdefault(jid, threading.Event()).set()

    def answer(self, jid, choice):
        w = self.waiting.get(jid)
        check(w, "这个任务现在不需要决定")
        check(choice in w[2], "没有这个选项")
        w[1] = choice
        w[0].set()

    def loop(self, lane):
        kinds = [k for k, v in self.lanes.items() if v == lane]
        sql = "select * from jobs where status='queued' and kind in (%s) order by id limit 1" % ",".join("?" * len(kinds))
        while not self.closing:
            job = self.store.one(sql, *kinds)
            if not job:
                with self.wake:
                    self.wake.wait(0.5)
                continue
            self.execute(job)

    def execute(self, job):
        ctx = Context(self, job)
        changed = self.store.run("update jobs set status='running', started=?, message='开始' where id=? and status='queued'",
                                 now(), job["id"])
        if not changed.rowcount:
            return
        status, message, result = "done", "完成", None
        try:
            ctx.check()
            result = self.handlers[job["kind"]](ctx)
            message = (result or {}).get("summary", "完成")
        except Cancelled:
            status, message = "cancelled", "已停止，做过的题都保留着"
        except (Abort, SkipModel) as e:
            status, message = "cancelled", "按你的决定结束：%s" % e
        except UserError as e:
            status, message = "failed", str(e)
            if getattr(e, "log", ""):
                ctx.log(e.log)
        except Exception as e:
            status, message = "failed", "程序出错：%s: %s" % (type(e).__name__, str(e)[:300])
            ctx.log(traceback.format_exc())
        ctx.log(message)
        self.store.update("jobs", job["id"], status=status, message=message, finished=now(),
                          result=json.dumps(result, ensure_ascii=False) if result else None)
        self.cancels.pop(job["id"], None)
        self.notify("%s：%s" % (job["title"], message))

    def notify(self, text):
        """可选：把进展发到飞书、钉钉或企业微信群机器人。没有填地址就不发。"""
        url = self.store.settings().get("notify_url")
        if not url:
            return
        body = "[模型平台] " + text[:400]
        data = dict(msg_type="text", content=dict(text=body)) if ("feishu" in url or "larksuite" in url) else dict(
            msgtype="text", text=dict(content=body))

        def send():
            try:
                req = urllib.request.Request(url, json.dumps(data).encode(), {"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=8).close()
            except (OSError, ValueError):
                pass
        threading.Thread(target=send, daemon=True).start()
