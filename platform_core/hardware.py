"""第一步：看清服务器有什么、有没有问题、该怎么设。"""
import csv
import io
import os
import platform
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from .util import ROOT, UserError, load

# 显存带宽 GB/s（厂商公开规格），用于换显卡时估算速度。
BANDWIDTH = [
    ("H100 PCIe", 2039), ("H100 NVL", 3938), ("H100", 3350), ("H800 PCIe", 2039), ("H800", 3350),
    ("H200", 4800), ("H20", 4000), ("A100-SXM4-80GB", 2039), ("A100 80GB PCIe", 1935),
    ("A100-PCIE-40GB", 1555), ("A100", 1555), ("A800", 1935), ("L40S", 864), ("L40", 864),
    ("L20", 864), ("L4", 300), ("A40", 696), ("A30", 933), ("A10G", 600), ("A10", 600), ("V100", 900),
    ("T4", 320), ("RTX 6000 Ada", 960), ("RTX A6000", 768), ("RTX A5000", 768), ("RTX 5090", 1792),
    ("RTX 5080", 960), ("RTX 4090", 1008), ("RTX 4080", 717), ("RTX 3090", 936), ("RTX 3080", 760),
    ("RTX 3060", 360),
]
FIELDS = ("index,uuid,name,memory.total,memory.used,driver_version,temperature.gpu,power.draw,"
          "power.limit,power.default_limit,utilization.gpu,fan.speed,"
          "ecc.errors.uncorrected.volatile.total,pcie.link.width.current,pcie.link.width.max,"
          "persistence_mode")
KEYS = ["index", "uuid", "name", "total_mib", "used_mib", "driver", "temp_c", "power_w", "power_limit_w",
        "power_default_w", "util_pct", "fan_pct", "ecc", "pcie_width", "pcie_width_max", "persistence"]
TEXT = {"uuid", "name", "driver", "persistence"}


def bandwidth(name):
    for key, value in BANDWIDTH:
        if key.lower() in name.lower():
            return value
    return None


def command(args, timeout=10):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def simulated():
    """演示模式下用一份写好的硬件信息，不读真实机器。"""
    name = os.environ.get("PLATFORM_SIM_HARDWARE")
    return load(name) if name else None


SIM_LOAD = {}  # 演示模式下由模拟引擎填写负载时的功耗、温度和显存


def query_gpus(timeout=8):
    sim = simulated()
    if sim:
        hot = {"temp_c": float(sim["force_temp"])} if sim.get("force_temp") else {}
        return [{**g, **SIM_LOAD, **hot} for g in sim["gpus"]]
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    out = command([exe, "--query-gpu=" + FIELDS, "--format=csv,noheader,nounits"], timeout)
    gpus = []
    for row in csv.reader(io.StringIO(out)):
        row = [x.strip() for x in row]
        if len(row) != len(KEYS):
            continue
        g = {}
        for k, v in zip(KEYS, row):
            if k in TEXT:
                g[k] = v
                continue
            try:
                g[k] = float(v)
            except ValueError:
                g[k] = None  # [N/A]：这张卡不提供这一项
        g["index"] = int(g["index"])
        gpus.append(g)
    return gpus


def gpu_processes():
    """正在用显卡的程序。测速时如果有别的程序在跑，结果会不准。"""
    sim = simulated()
    if sim:
        return sim.get("processes", [])
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    out = command([exe, "--query-compute-apps=pid,process_name,used_memory,gpu_uuid",
                   "--format=csv,noheader,nounits"])
    rows = []
    for row in csv.reader(io.StringIO(out)):
        row = [x.strip() for x in row]
        if len(row) == 4 and row[0].isdigit():
            rows.append(dict(pid=int(row[0]), name=os.path.basename(row[1]),
                             used_mib=float(row[2]) if row[2].replace(".", "").isdigit() else None,
                             uuid=row[3]))
    return rows


def memory_mib():
    if sys.platform.startswith("linux"):
        try:
            info = {}
            for line in Path("/proc/meminfo").read_text("ascii").splitlines():
                k, v = line.split(":", 1)
                info[k] = int(v.split()[0]) // 1024
            return info["MemTotal"], info["MemTotal"] - info["MemAvailable"]
        except (OSError, KeyError, ValueError):
            pass
    return None, None


def cpu_name():
    try:
        for line in Path("/proc/cpuinfo").read_text("utf-8", "replace").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or platform.machine()


def os_name():
    try:
        for line in Path("/etc/os-release").read_text("utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip('"')
    except OSError:
        pass
    return platform.platform()


def tool(name, configured=None):
    """返回 (路径, 版本)。版本从同一环境的包信息里读，不启动程序，所以很快。"""
    path = configured if configured and Path(configured).is_file() else shutil.which(configured or name)
    if not path:
        return None, None
    py = Path(path).resolve().parent / "python3"
    sibling = Path(path).parent / "python3"
    for exe in (sibling, py):
        if exe.is_file():
            v = command([str(exe), "-c", "import importlib.metadata as m;print(m.version(%r))" % name])
            if v:
                return str(path), v.splitlines()[-1]
    return str(path), None


def local_ips():
    out = command(["hostname", "-I"]).split() if sys.platform.startswith("linux") else []
    try:
        out += [x[4][0] for x in socket.getaddrinfo(socket.gethostname(), None)]
    except OSError:
        pass
    return sorted(set(out))


def blocked():
    """local/blocked_hosts.txt 里列出的机器一律不运行。每行一个主机名或地址。"""
    path = ROOT / "local" / "blocked_hosts.txt"
    if not path.is_file():
        return None
    names = {x.split("#")[0].strip().lower() for x in path.read_text("utf-8").splitlines()}
    names.discard("")
    here = {socket.gethostname().lower()} | {x.lower() for x in local_ips()}
    hit = names & here
    return sorted(hit)[0] if hit else None


def refuse_blocked():
    hit = blocked()
    if hit:
        raise UserError("这台机器（%s）在禁止名单里，平台不会在上面运行。名单在 local/blocked_hosts.txt" % hit)


def disk(path):
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    u = shutil.disk_usage(p)
    return dict(path=str(path), total_gb=round(u.total / 1e9, 1), free_gb=round(u.free / 1e9, 1))


def probe(settings):
    sim = simulated()
    gpus = query_gpus()
    chosen = settings.get("gpu_indices") or [g["index"] for g in gpus]
    used = [g for g in gpus if g["index"] in chosen]
    idle = len(used) - tensor_parallel(len(used)) if used else 0  # 比如 3 张卡只能用 2 张
    used = used[:len(used) - idle]
    if sim:
        hw = {k: v for k, v in sim.items() if k != "processes"}
        hw["simulated"] = True
    else:
        total, busy = memory_mib()
        vllm, vv = tool("vllm", settings.get("vllm_cmd"))
        ms, mv = tool("modelscope", settings.get("modelscope_cmd"))
        es, ev = tool("evalscope", settings.get("evalscope_cmd"))
        dk = shutil.which("docker")
        hw = dict(host=socket.gethostname(), os=os_name(), cpu=cpu_name(), threads=os.cpu_count(),
                  ram_mib=total, ram_used_mib=busy,
                  software=dict(vllm=vv or ("已安装" if vllm else None),
                                modelscope=mv or ("已安装" if ms else None),
                                evalscope=ev or ("已安装" if es else None),
                                docker=bool(dk and command([dk, "info", "--format", "{{.ServerVersion}}"])) or None,
                                nvcc=bool(shutil.which("nvcc")) or None),
                  simulated=False)
    hw["gpus"] = gpus
    hw["chosen"], hw["idle"] = [g["index"] for g in used], idle
    hw["disk"] = dict(sim["disk"], path=settings["models_root"]) if sim and sim.get("disk") else disk(settings["models_root"])
    hw["class"] = hw_class(used)
    hw["vram_gib"] = round(sum(g["total_mib"] or 0 for g in used) / 1024, 1)
    bws = [bandwidth(g["name"]) for g in used]
    hw["bandwidth"] = sum(bws) if bws and all(bws) else None
    return hw


def hw_class(gpus):
    """成绩能不能直接沿用，看的是显卡型号和数量。"""
    if not gpus:
        return "无显卡"
    names = sorted({g["name"].replace("NVIDIA ", "") for g in gpus})
    return "%d× %s" % (len(gpus), " + ".join(names))


def tensor_parallel(n):
    """vLLM 要求能整除注意力头数，取不超过 n 的 2 的幂最稳。"""
    p = 1
    while p * 2 <= n:
        p *= 2
    return p


def analyse(hw, settings, processes):
    """把硬件信息翻译成结论。level: ok / warn / bad"""
    out = []

    def add(level, title, detail, action=""):
        out.append(dict(level=level, title=title, detail=detail, action=action))

    gpus = [g for g in hw["gpus"] if g["index"] in hw["chosen"]]
    if not gpus:
        add("bad", "没有找到 NVIDIA 显卡", "读不到 nvidia-smi 的结果。", "确认显卡驱动已安装，再重新检查。")
    else:
        add("ok", "可用显存 %.0f GiB" % hw["vram_gib"],
            "%s，驱动 %s。" % (hw["class"], gpus[0]["driver"]))
        if len({g["name"] for g in gpus}) > 1:
            add("warn", "显卡型号不一致", "多卡一起跑时，速度会被最慢的一张拖住。", "在设置里只选同一型号的卡。")
        if hw["idle"]:
            add("warn", "有 %d 张显卡用不上" % hw["idle"], "一个模型只能用 1、2、4、8 张卡跑，现在用前 %d 张。" % len(gpus), "想换别的卡，可以在设置里选。")
        for g in gpus:
            tag = "%d 号卡" % g["index"]
            if g["ecc"]:
                add("bad", tag + "有显存错误", "无法自动纠正的错误 %d 个。" % g["ecc"], "先停用这张卡，联系机房检修。")
            if g["temp_c"] is not None and g["temp_c"] >= 65 and (g["util_pct"] or 0) < 10:
                add("warn", tag + "空闲时就有 %.0f°C" % g["temp_c"], "负载一上来容易过热降速。", "检查风扇和进出风口。")
            if g["pcie_width"] and g["pcie_width_max"] and g["pcie_width"] < g["pcie_width_max"]:
                add("warn", tag + " PCIe 通道没跑满", "当前 x%d，最高 x%d。" % (g["pcie_width"], g["pcie_width_max"]),
                    "关机后重新插紧显卡或转接线。")
            if g["power_limit_w"] and g["power_default_w"] and g["power_limit_w"] < g["power_default_w"] - 1:
                add("warn", tag + "被限了功耗", "上限 %.0f W，默认 %.0f W，速度会偏低。" % (g["power_limit_w"], g["power_default_w"]),
                    "如果不是有意设置，可以恢复默认。")
        if hw["bandwidth"] is None:
            add("warn", "不认识这款显卡", "没有它的显存带宽数据，速度只能靠现场测。")
    if processes:
        names = "、".join("%s（进程 %d）" % (p["name"], p["pid"]) for p in processes[:4])
        add("warn", "显卡上有别的程序", names + "。同时测速，结果会不准。", "测试前先让它们停下来，平台不会替你关。")
    if hw.get("ram_mib") and hw["ram_mib"] < 32 * 1024:
        add("warn", "内存偏小", "只有 %.0f GiB，加载大模型会慢，也可能失败。" % (hw["ram_mib"] / 1024))
    free = hw["disk"]["free_gb"]
    if free < settings["min_free_gb"]:
        add("bad", "磁盘快满了", "模型目录只剩 %.0f GB，低于保留线 %.0f GB。" % (free, settings["min_free_gb"]), "先清理，再下载模型。")
    else:
        add("ok", "磁盘剩余 %.0f GB" % free, "模型目录：%s" % hw["disk"]["path"])
    sw = hw["software"]
    if sw.get("vllm"):
        add("ok", "vLLM 已就绪", "版本 %s。" % sw["vllm"])
    else:
        add("bad", "没有找到 vLLM", "部署和现场测试都靠它。", "安装 vLLM，或在设置里填写它的完整路径。")
    if not sw.get("modelscope"):
        add("warn", "没有找到 modelscope", "不能自动下载模型，已经下载好的不受影响。", "需要下载时再装：pip install modelscope")
    if not sw.get("evalscope"):
        add("warn", "没有找到 EvalScope", "自带题库可以正常用，C-Eval、GSM8K 等公开题集暂时不能跑。", "需要时再装：pip install evalscope")
    elif not sw.get("docker"):
        add("warn", "没有可用的 Docker", "写代码类的公开题集会自动跳过，因为不能在本机直接运行模型写的程序。")
    if not sw.get("nvcc") and gpus:
        add("warn", "没有 CUDA 编译工具 nvcc", "个别模型（如 Gemma-3）要换一种较慢的方式启动。")
    return out


def advice(hw):
    """给 vLLM 的起步设置。"""
    n = len(hw["chosen"])
    return dict(tensor_parallel=tensor_parallel(n) if n else 1, gpu_memory_utilization=0.90,
                max_model_len=16384, load_levels=[1, 4, 8, 16])
