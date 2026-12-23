"""访问本机模型服务。只连 127.0.0.1，不走代理。"""
import http.client
import json

from .util import clock

LIMIT = 32 * 1024 * 1024


class ServiceError(RuntimeError):
    pass


class Client:
    def __init__(self, port, timeout=600):
        self.port, self.timeout = port, timeout

    def _open(self, path, payload=None, timeout=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout or self.timeout)
        body = json.dumps(payload).encode() if payload is not None else None
        try:
            conn.request("POST" if body else "GET", "/v1/" + path, body=body, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            if resp.status != 200:
                detail = resp.read(2000).decode("utf-8", "replace")
                raise ServiceError("模型服务返回 HTTP %d：%s" % (resp.status, detail[:300]))
            return conn, resp
        except BaseException:
            conn.close()
            raise

    def models(self):
        conn, resp = self._open("models", timeout=5)
        try:
            return {m["id"] for m in json.loads(resp.read(LIMIT))["data"]}
        finally:
            conn.close()

    def ready(self, name):
        try:
            return name in self.models()
        except (OSError, ValueError, KeyError, ServiceError, http.client.HTTPException):
            return False

    def echo(self, model, text):
        """取整段输入的概率，用来算困惑度。"""
        conn, resp = self._open("completions", dict(model=model, prompt=text, max_tokens=1, temperature=0,
                                                    echo=True, logprobs=1))
        try:
            r = json.loads(resp.read(LIMIT))
            return r["choices"][0], r["usage"]
        finally:
            conn.close()

    def chat(self, model, prompt, max_tokens, **extra):
        """流式请求，顺便记下首字时间。"""
        body = dict(model=model, messages=[dict(role="user", content=prompt)], max_tokens=max_tokens,
                    temperature=0, top_p=1, seed=42, stream=True, stream_options=dict(include_usage=True), **extra)
        t0 = clock()
        conn, resp = self._open("chat/completions", body)
        text, think, finish, usage, first = [], [], None, {}, None
        try:
            size = 0
            for line in resp:
                size += len(line)
                if size > LIMIT:
                    raise ServiceError("模型输出过长")
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    break
                d = json.loads(data)
                if d.get("error"):
                    raise ServiceError(str(d["error"])[:300])
                usage = d.get("usage") or usage
                for c in d.get("choices") or []:
                    delta = c.get("delta") or {}
                    # vLLM 新版叫 reasoning，旧版叫 reasoning_content
                    r = delta.get("reasoning") or delta.get("reasoning_content")
                    if first is None and (r or delta.get("content")):
                        first = clock()
                    if r:
                        think.append(r)
                    if delta.get("content"):
                        text.append(delta["content"])
                    finish = c.get("finish_reason") or finish
        finally:
            conn.close()
        end = clock()
        if finish is None:
            raise ServiceError("连接中断，回答没有结束")
        text, think = "".join(text), "".join(think)
        out = usage.get("completion_tokens")
        detail = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        if detail is None and out and think:
            detail = round(out * len(think) / (len(think) + len(text)))
        return dict(text=text, thinking=think, finish=finish, prompt_tokens=usage.get("prompt_tokens"),
                    output_tokens=out, thinking_tokens=detail or 0,
                    ttft_ms=(first - t0) * 1000 if first else None, e2e_s=end - t0,
                    decode_s=(end - first) if first else None)
