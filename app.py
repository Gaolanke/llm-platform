#!/usr/bin/env python3
"""大模型分析部署平台的入口。

  python3 app.py serve            在本机启动，只有本机能打开
  python3 app.py serve --share    让同一网络里的人也能打开（每个人都要有密钥）
  python3 app.py demo             不需要显卡，用假模型体验全部流程
  python3 app.py check            只检查这台服务器，不启动网页
  python3 app.py pack             打包成可以发给别人的压缩包
"""
import argparse
import os
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))


def main():
    p = argparse.ArgumentParser(prog="app.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("op", choices=["serve", "demo", "check", "pack"], nargs="?", default="serve")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--share", action="store_true", help="允许同一网络里的其他电脑访问")
    p.add_argument("--private", action="store_true", help="打包时带上 local/，只给自己用")
    p.add_argument("--data", type=Path, help="数据目录，默认是 var")
    a = p.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # 放后台运行时，打开地址也能马上写进日志
    if sys.version_info < (3, 9):
        sys.exit("需要 Python 3.9 或更新的版本")
    if a.op == "pack":
        return pack(a.private)
    if a.op == "demo":
        os.environ.update(PLATFORM_DEMO="1", PLATFORM_SIM_HARDWARE=os.environ.get("PLATFORM_SIM_HARDWARE", str(ROOT / "data" / "demo_hardware.json")))
        os.environ.setdefault("PLATFORM_SPEEDUP", "40")
    home = (a.data or ROOT / ("var-demo" if a.op == "demo" else "var")).resolve()

    from platform_core import engine, flows, hardware, jobs, server
    from platform_core.store import Store
    from platform_core.util import UserError
    try:
        hardware.refuse_blocked()
    except UserError as e:
        sys.exit(str(e))
    if a.op == "check":
        from platform_core.store import DEFAULTS
        s = Store(home).settings() if (home / "platform.db").exists() else DEFAULTS
        hw = hardware.probe(s)
        for x in hardware.analyse(hw, s, hardware.gpu_processes()):
            print("[%s] %s  %s %s" % (dict(ok="正常", warn="注意", bad="问题")[x["level"]], x["title"], x["detail"], x["action"]))
        return

    os.umask(0o077)
    store = Store(home)
    lock = single(home)
    if a.op == "demo":
        store.save_settings(dict(sample_s=0.5, port_eval=18011, port_serve=18010))
    platform = flows.Platform(store)
    left = engine.clean_orphan(home)
    if left:
        print("已关闭上次意外退出时留下的测试进程：" + left)
    manager = jobs.Manager(store, {k: (lambda ctx, f=f: f(ctx, platform)) for k, f in flows.FLOWS.items()}, flows.LANES)
    host = "0.0.0.0" if a.share else "127.0.0.1"
    try:
        web = server.make(store, platform, manager, host, a.port)
    except OSError as e:
        sys.exit("端口 %d 用不了（%s）。可以用 --port 换一个" % (a.port, e.strerror))
    manager.start()
    keyfile = home / "admin.key"
    if not store.one("select id from keys where role='admin' and revoked is null"):
        _, key = store.new_key("管理员", "admin")
        keyfile.write_text(key + "\n", "utf-8")
        keyfile.chmod(0o600)
    print("平台已启动%s" % ("（演示模式，数据都是假的）" if a.op == "demo" else ""))
    if keyfile.exists():
        print("管理员从这里打开： http://127.0.0.1:%d/#key=%s" % (a.port, keyfile.read_text("utf-8").strip()))
        print("密钥保存在 %s，不要发给别人。给其他人用，请在“设置”里另建普通密钥。" % keyfile)
    if a.share:
        ips = [x for x in hardware.local_ips() if not x.startswith("127.") and ":" not in x]
        print("其他人打开： " + "  ".join("http://%s:%d" % (x, a.port) for x in ips))
        print("提醒：网页没有加密，只适合校园网、实验室内网，不要直接放到公网。")
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        web.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止……已部署的模型会继续运行")
        manager.closing = True
        for jid in list(manager.cancels):
            manager.cancels[jid].set()
        for t in manager.threads:
            t.join(timeout=60)
    finally:
        web.server_close()
        lock.close()


def single(home):
    """同一个数据目录只允许一个平台在跑。"""
    f = (home / "platform.lock").open("w")
    try:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:
        pass
    except OSError:
        sys.exit("平台已经在运行了，不用重复启动")
    return f


def pack(private):
    """打包成可以发给别人的压缩包。不含测评数据、密钥和本机专用配置。"""
    import zipfile
    from platform_core import __version__
    out = ROOT / "dist" / ("llm-platform-%s%s.zip" % (__version__, "-private" if private else ""))
    out.parent.mkdir(exist_ok=True)
    skip = {"var", "var-demo", "dist", "__pycache__", ".git", ".claude"} | (set() if private else {"local"})
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(ROOT.rglob("*")):
            rel = f.relative_to(ROOT)
            if f.is_file() and not set(rel.parts) & skip and f.suffix != ".pyc" and f.name != ".DS_Store":
                z.write(f, Path("llm-platform") / rel)
    print("已打包：%s" % out)


if __name__ == "__main__":
    main()
