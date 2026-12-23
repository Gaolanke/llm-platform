"""测试过程中一直盯着显卡：记录功耗和温度，超限就叫停。"""
import csv
import threading
import time

from .hardware import disk, query_gpus
from .util import clock

COLUMNS = ["time", "gpu", "temp_c", "power_w", "used_mib", "util_pct", "fan_pct", "ecc"]


class Guard:
    def __init__(self, settings, indices, path=None):
        self.s, self.indices, self.path = settings, set(indices), path
        self.samples, self.trip, self.hot, self.missing = [], None, 0, 0
        self.halt = threading.Event()
        self.file = None

    def __enter__(self):
        if self.path:
            fresh = not self.path.exists()
            self.file = self.path.open("a", newline="", encoding="utf-8")
            self.writer = csv.writer(self.file)
            if fresh:
                self.writer.writerow(COLUMNS)
        self.sample()
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.halt.set()
        self.thread.join(timeout=15)
        if self.file:
            self.file.close()

    def loop(self):
        while not self.halt.wait(self.s["sample_s"]):
            self.sample()

    def sample(self):
        gpus = [g for g in query_gpus() if g["index"] in self.indices]
        if len(gpus) != len(self.indices):
            self.missing += 1
            if self.missing >= 5:
                self.trip = self.trip or dict(kind="gpu", text="连续 5 次读不到全部显卡的状态，可能有显卡掉线。")
            return
        self.missing = 0
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        if self.file:
            for g in gpus:
                self.writer.writerow([stamp] + [g[k] for k in ("index",) + tuple(COLUMNS[2:])])
            self.file.flush()
        temps = [g["temp_c"] for g in gpus if g["temp_c"] is not None]
        watts = [g["power_w"] for g in gpus]
        self.samples.append((clock(), sum(watts) if all(w is not None for w in watts) else None,
                             max(temps) if temps else None, max(g["used_mib"] or 0 for g in gpus)))
        if len(self.samples) > 200000:
            del self.samples[:100000]
        self.hot = self.hot + 1 if temps and max(temps) > self.s["max_temp_c"] else 0
        if self.hot >= 3:
            self.trip = self.trip or dict(kind="temp", text="显卡温度连续超过 %d°C，现在是 %.0f°C。" % (self.s["max_temp_c"], max(temps)))
        bad = [g for g in gpus if g["ecc"]]
        if bad:
            self.trip = self.trip or dict(kind="ecc", text="%d 号卡出现无法纠正的显存错误。" % bad[0]["index"])

    def window(self, t0, t1):
        rows = [x for x in self.samples if t0 <= x[0] <= t1] or self.samples[-1:]
        watts = [x[1] for x in rows if x[1] is not None]
        temps = [x[2] for x in rows if x[2] is not None]
        return dict(watts=sum(watts) / len(watts) if watts else None, temp=max(temps) if temps else None)

    def reset(self):
        self.trip, self.hot, self.missing = None, 0, 0


def disk_low(path, floor):
    free = disk(path)["free_gb"]
    return "磁盘只剩 %.0f GB，低于保留线 %.0f GB。" % (free, floor) if free < floor else None
