"""演示用的假模型服务。回答由题库答案加随机错误产生，成绩没有任何参考意义。"""
import argparse
import hashlib
import json
import os
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SPEEDUP = float(os.environ.get("PLATFORM_SPEEDUP", "1"))


def profile(model):
    from . import catalog
    m = next((x for x in catalog.builtin() if x["id"] == model), None)
    h = int(hashlib.sha256(model.encode()).hexdigest()[:8], 16) / 2 ** 32
    if not m:
        return dict(tps=40.0, accuracy=0.7, think=False, watts=240.0)
    read = m["weights_gb"] * m["active_b"] / m["params_b"]
    eff = 0.36 if m["active_b"] < m["params_b"] else 0.37 if "--enforce-eager" in m["extra_args"] else 0.75
    size = min(1.0, (m["params_b"] / 72) ** 0.25)
    return dict(tps=1728 * eff / read * (0.95 + 0.1 * h), accuracy=min(0.96, 0.45 + 0.42 * size + 0.1 * h),
                think=bool(m["reasoning_parser"]), watts=200 + 80 * min(1, read / 60))


class State:
    model, conf, answers, seen, active = "", {}, {}, set(), 0
    lock, loading = threading.Lock(), threading.Lock()


def load_answers():
    with State.loading:  # 同时来很多请求时，等题库读完再答
        read_answers()


def read_answers():
    for p in Path(os.environ.get("PLATFORM_DEMO_SUITES", ".")).glob("*.json"):
        if p.name in State.seen:
            continue
        d = json.loads(p.read_text("utf-8"))
        for q in d.get("items", []):
            State.answers[q["prompt"]] = q
        for q in d.get("bleu", []):
            State.answers[q["prompt"]] = dict(kind="translate", answer=q["reference"])
        State.seen.add(p.name)


def reply(prompt):
    if prompt not in State.answers:
        load_answers()
    q = State.answers.get(prompt)
    r = random.Random(State.model + prompt)
    good = r.random() < State.conf["accuracy"]
    if not q:
        return "这是演示用的假模型，回答没有意义。真实部署后，这里会是模型的回答。"
    a, kind = q["answer"], q["kind"]
    if kind == "translate":
        return a if good else a[: max(1, len(a) // 2)]
    if kind == "json":
        return json.dumps(a if good else dict(a, **{next(iter(a)): "不清楚"}), ensure_ascii=False)
    if kind == "format":
        if not good:
            return "好的，下面是内容。"
        if "json_keys" in a:
            return json.dumps({a["json_keys"][0]: "标题", a["list_key"]: ["内容"] * a["list_len"]}, ensure_ascii=False)
        if "lines" in a:
            return "\n".join((a.get("prefix") or "%d. " % (i + 1)) + "内容说明" for i in range(a["lines"]))
        return "介绍内容" * 12 + a["end"]
    return "思考过程略。\n答案：%s" % (a if good else {"number": 0, "choice": "D" if a != "D" else "A"}.get(kind, "不知道"))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send(dict(data=[dict(id=State.model)]) if self.path == "/v1/models" else {}, 200 if self.path == "/v1/models" else 404)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if req.get("model") != State.model:
            return self.send(dict(error="model"), 404)
        if self.path == "/v1/completions":
            text = req["prompt"]
            h = random.Random(State.model + text)
            base = -(2.2 - State.conf["accuracy"])
            toks = list(text)
            return self.send(dict(choices=[dict(text=text, logprobs=dict(
                tokens=toks, text_offset=list(range(len(toks))),
                token_logprobs=[None] + [base * h.uniform(0.5, 1.5) for _ in toks[1:]]))],
                usage=dict(prompt_tokens=len(toks), completion_tokens=1)))
        prompt = req["messages"][-1]["content"]
        text = reply(prompt)
        out = req["max_tokens"] if req.get("ignore_eos") else max(8, len(text))
        think = 200 if State.conf["think"] and not req.get("ignore_eos") else 0
        with State.lock:
            State.active += 1
            slow = 1 + 0.06 * (State.active - 1)
        try:
            first = 0.07 * slow + len(prompt) / 20000
            time.sleep(first / SPEEDUP)
            if not req.get("stream"):
                time.sleep((out + think) / State.conf["tps"] * slow / SPEEDUP)
                return self.send(dict(object="chat.completion", model=State.model, choices=[dict(
                    index=0, message=dict(role="assistant", content=text), finish_reason="stop")],
                    usage=dict(prompt_tokens=len(prompt) // 2, completion_tokens=out + think, total_tokens=len(prompt) // 2 + out + think)))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            usage = dict(prompt_tokens=len(prompt) // 2, completion_tokens=out + think, total_tokens=len(prompt) // 2 + out + think,
                         completion_tokens_details=dict(reasoning_tokens=think))

            def event(d):
                self.wfile.write(b"data: " + json.dumps(d, ensure_ascii=False).encode() + b"\n\n")
                self.wfile.flush()
            if think:
                event(dict(choices=[dict(index=0, delta=dict(reasoning="（演示思考）"), finish_reason=None)]))
            half = len(text) // 2
            event(dict(choices=[dict(index=0, delta=dict(content=text[:half] or " "), finish_reason=None)]))
            time.sleep((out + think - 1) / State.conf["tps"] * slow / SPEEDUP)
            event(dict(choices=[dict(index=0, delta=dict(content=text[half:]), finish_reason=None)]))
            event(dict(choices=[dict(index=0, delta={}, finish_reason="stop")]))
            event(dict(choices=[], usage=usage))
            self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.close_connection = True
            with State.lock:
                State.active -= 1


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--model", required=True)
    p.add_argument("--port", type=int, required=True)
    a = p.parse_args()
    if a.model in os.environ.get("PLATFORM_DEMO_FAIL", "").split(","):
        raise SystemExit("torch.OutOfMemoryError: CUDA out of memory（演示）")
    State.model, State.conf = a.model, profile(a.model)
    load_answers()

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        request_queue_size = 128
    Server(("127.0.0.1", a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
