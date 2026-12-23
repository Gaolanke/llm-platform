"""启动和停止 vLLM。只会停止由本平台启动的进程。"""
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import catalog, hardware
from .client import Client
from .util import ROOT, SPEEDUP, UserError, check, dump, load, slug

DEMO = os.environ.get("PLATFORM_DEMO") == "1"


def launch_args(m, path, port, hw, s):
    n = hardware.tensor_parallel(len(hw["chosen"]))
    if DEMO:
        return [sys.executable, "-m", "platform_core.mock_server", "--model", m["id"], "--port", str(port)]
    exe, _ = hardware.tool("vllm", s.get("vllm_cmd"))
    check(exe, "没有找到 vLLM。请先安装，或在设置里填写它的完整路径")
    args = [exe, "serve", str(path), "--served-model-name", m["id"], "--host", "127.0.0.1", "--port", str(port),
            "--max-model-len", str(s["max_model_len"]), "--tensor-parallel-size", str(n),
            "--gpu-memory-utilization", str(s["gpu_memory_utilization"]), "--generation-config", "vllm"]
    if m["reasoning_parser"]:
        args += ["--reasoning-parser", m["reasoning_parser"]]
    return args + list(m["extra_args"])


def port_free(port):
    with socket.socket() as k:
        k.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            k.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def command_of(pid):
    try:
        return Path("/proc/%d/cmdline" % pid).read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return hardware.command(["ps", "-p", str(pid), "-o", "command="])


def ours(pid, model, port):
    """核对进程号没有被别的程序占用，再决定能不能停。"""
    words = command_of(pid).split()
    return model in words and any(a == "--port" and b == str(port) for a, b in zip(words, words[1:]))


class Engine:
    """一个正在运行的模型服务。"""

    children = {}

    def __init__(self, model, port, pid, log):
        self.model, self.port, self.pid, self.log = model, port, pid, Path(log)
        self.client = Client(port)

    @classmethod
    def start(cls, m, port, hw, s, home, purpose):
        path = catalog.locate(s["models_root"], m["id"])
        check(DEMO or (path and catalog.complete(path)), "%s 还没有下载完整" % m["id"])
        check(port_free(port), "端口 %d 已被占用，请在设置里换一个" % port)
        args = launch_args(m, path, port, hw, s)
        log = Path(home) / "logs" / ("%s-%s.log" % (purpose, slug(m["id"])))
        log.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", VLLM_NO_USAGE_STATS="1")
        env.pop("PLATFORM_KEY", None)
        if hw["chosen"]:
            env["CUDA_VISIBLE_DEVICES"] = ",".join(str(i) for i in hw["chosen"])
            env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
        with log.open("ab") as f:
            f.write(("\n===== %s %s\n" % (time.strftime("%F %T"), " ".join(args))).encode())
            f.flush()
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=f, stderr=f, env=env,
                                    cwd=str(ROOT) if DEMO else str(home), start_new_session=True)
        cls.children[proc.pid] = proc
        e = cls(m["id"], port, proc.pid, log)
        dump(Path(home) / ("engine-%s.json" % purpose), dict(model=m["id"], port=port, pid=proc.pid, log=str(log)))
        if DEMO:
            hardware.SIM_LOAD.update(demo_load(m))
        return e

    def alive(self):
        proc = self.children.get(self.pid)
        if proc:
            return proc.poll() is None
        return ours(self.pid, self.model, self.port)

    def tail(self, n=15):
        try:
            with self.log.open("rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 16000))
                lines = f.read().decode("utf-8", "replace").splitlines()
            return "\n".join(x[:300] for x in lines[-n:])
        except OSError:
            return ""

    def wait(self, seconds, tick=lambda: None):
        t0 = time.monotonic()
        while True:
            tick()
            if not self.alive():
                raise StartFailed(explain(self.tail(80)), self.tail())
            if self.client.ready(self.model):
                return time.monotonic() - t0
            if time.monotonic() - t0 > seconds:
                raise StartFailed("等了 %d 秒还没有启动好" % seconds, self.tail())
            time.sleep(0.1 if SPEEDUP > 1 else 1)

    def stop(self):
        proc = self.children.pop(self.pid, None)
        try:
            if proc is None and not ours(self.pid, self.model, self.port):
                return
            if proc is not None and proc.poll() is not None:
                return
            os.killpg(self.pid, signal.SIGTERM)
            until = time.monotonic() + 40
            while time.monotonic() < until:
                gone = proc.poll() is not None if proc else not ours(self.pid, self.model, self.port)
                if gone:
                    return self.sweep()
                time.sleep(0.1)
            os.killpg(self.pid, signal.SIGKILL)
            if proc:
                proc.wait(timeout=15)
        except ProcessLookupError:
            pass
        finally:
            if DEMO:
                hardware.SIM_LOAD.clear()

    def sweep(self):
        """主进程退出后，等每张卡上的子进程也退出，显存才算真正放开。"""
        for i in range(150):
            try:
                os.killpg(self.pid, signal.SIGKILL if i == 100 else 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.1)


class StartFailed(UserError):
    def __init__(self, text, log=""):
        super().__init__(text)
        self.log = log


def explain(log):
    low = log.lower()
    for keys, text in [
        (("out of memory", "no available memory for the cache blocks", "larger than the maximum number of tokens that can be stored"),
         "显存不够。可以换小一点的模型，或在设置里调低上下文长度"),
        (("address already in use",), "端口被占用"),
        (("trust_remote_code",), "这个模型需要允许运行它自带的代码，请核对来源后在模型参数里开启"),
        (("nvcc",), "缺少 CUDA 编译工具 nvcc，这个模型要加兼容参数才能启动"),
        (("unrecognized arguments", "invalid choice"), "当前版本的 vLLM 不认识某个启动参数"),
        (("is not supported", "not supported for now"), "当前版本的 vLLM 不支持这个模型"),
    ]:
        if any(k in low for k in keys):
            return text
    return "模型启动失败，原因见日志"


def clean_orphan(home, purpose="eval"):
    """平台上次意外退出时，测试用的模型服务可能还占着显卡。核对身份后关掉。"""
    info = load(Path(home) / ("engine-%s.json" % purpose))
    if info and ours(info["pid"], info["model"], info["port"]):
        Engine(info["model"], info["port"], info["pid"], info["log"]).stop()
        return info["model"]
    return None


def demo_load(m):
    from .mock_server import profile
    p = profile(m["id"])
    return dict(power_w=p["watts"] / 2, temp_c=55 + p["watts"] / 20, used_mib=39000.0, util_pct=97.0)
