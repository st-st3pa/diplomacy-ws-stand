"""Генератор нагрузки: имитирует участников переговорной комнаты.

Протокол и схема измерения описаны в docs/protocol.md.

Сквозная задержка доставки = время получения - время отправки, оба замера по
монотонным часам хоста (time.perf_counter_ns). Для Linux это CLOCK_MONOTONIC,
общие для всех процессов и контейнеров одного ядра, поэтому синхронизация часов
между машинами не нужна.

Модель нагрузки открытая: отправитель шлёт сообщения строго по расписанию
(k-е сообщение в момент t0 + смещение + k / rate), даже если сервер отстаёт.
Фактическое опоздание отправки относительно расписания (lag) измеряется и
используется для проверки, что генератор не стал узким местом.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import multiprocessing as mp
import random
import resource
import sys
import time
import urllib.request
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

NS = 1_000_000_000


# --------------------------------------------------------------------------- клиенты
class WsClient:
    """Клиент для серверов ws и Go (чистый WebSocket)."""

    def __init__(self, url: str, on_message):
        self.url = url
        self.on_message = on_message
        self.conn = None
        self.task = None

    async def connect(self):
        import websockets
        self.conn = await websockets.connect(
            self.url, compression=None, max_size=4096, ping_interval=None,
            open_timeout=30)
        self.task = asyncio.create_task(self._reader())

    async def _reader(self):
        try:
            async for raw in self.conn:
                self.on_message(time.perf_counter_ns(), raw)
        except Exception:
            pass

    async def send(self, text: str):
        await self.conn.send(text)

    async def close(self):
        await self.conn.close()


class SioClient:
    """Клиент для Socket.IO (только транспорт websocket)."""

    def __init__(self, url: str, on_message):
        self.url = url
        self.on_message = on_message
        self.sio = None

    async def connect(self):
        import socketio
        self.sio = socketio.AsyncClient(reconnection=False)

        @self.sio.on("msg")
        def _handler(payload):
            self.on_message(time.perf_counter_ns(), payload)

        base, _, query = self.url.partition("?")
        await self.sio.connect(base + "?" + query, transports=["websocket"],
                               wait_timeout=30)

    async def send(self, payload):
        await self.sio.emit("msg", payload)

    async def close(self):
        await self.sio.disconnect()


# --------------------------------------------------------------------------- сообщение
def make_message(seq: int, sender: int, t_ns: int, warm: int, size: int) -> str:
    """JSON ровно `size` байт: {"i":seq,"s":sender,"t":t_ns,"w":warm,"p":"xxx"}."""
    head = '{"i":%d,"s":%d,"t":%d,"w":%d,"p":"' % (seq, sender, t_ns, warm)
    pad = max(0, size - len(head) - 2)
    return head + "x" * pad + '"}'


# --------------------------------------------------------------------------- воркер
async def worker_main(cfg: dict, wid: int, barrier) -> dict:
    n, procs = cfg["n"], cfg["processes"]
    echo = cfg["mode"] == "echo"
    rng = random.Random(cfg["seed"])
    # Детерминированный выбор отправителей: одинаков во всех процессах.
    senders = list(range(n)) if echo else sorted(rng.sample(range(n), cfg["senders"]))
    my_ids = [c for c in range(n) if c % procs == wid]

    warm_s, dur_s, drain_s = cfg["warmup_seconds"], cfg["duration_seconds"], cfg["drain_seconds"]
    rate, size = cfg["rate"], cfg["size"]

    lat = []            # задержки доставок окна измерения, нс
    stats = {"recv_warm": 0, "recv_meas": 0, "bad": 0}
    use_sio = cfg["impl"] == "socketio"

    def on_message(t_recv: int, raw):
        try:
            m = raw if isinstance(raw, dict) else json.loads(raw)
            if m["w"]:
                stats["recv_warm"] += 1
                return
            lat.append(t_recv - m["t"])
            stats["recv_meas"] += 1
        except Exception:
            stats["bad"] += 1

    scheme = "ws"
    url = f"{scheme}://{cfg['host']}:{cfg['port']}/?room=bench" + ("&mode=echo" if echo else "")
    Client = SioClient if use_sio else WsClient
    if use_sio:
        url = f"http://{cfg['host']}:{cfg['port']}/?room=bench" + ("&mode=echo" if echo else "")

    clients = {}
    sem = asyncio.Semaphore(25)

    async def _connect(cid):
        async with sem:
            c = Client(url, on_message)
            await c.connect()
            clients[cid] = c

    await asyncio.gather(*[_connect(c) for c in my_ids])
    await asyncio.get_running_loop().run_in_executor(None, barrier.wait)  # все процессы подключены

    t0 = time.perf_counter_ns() + int(0.5 * NS)
    t_meas0 = t0 + int(warm_s * NS)
    t_meas1 = t_meas0 + int(dur_s * NS)
    period = NS / rate
    my_senders = [s for s in senders if s % procs == wid]

    lag_ns = []         # опоздание отправки относительно расписания (окно измерения)
    sent = {"warm": 0, "meas": 0}

    async def sender_task(s: int, j: int):
        # фазы отправителей равномерно размазаны по периоду
        offset = period * j / max(1, len(senders))
        k = 0
        while True:
            target = int(t0 + offset + k * period)
            if target >= t_meas1:
                return
            delay = (target - time.perf_counter_ns()) / NS
            if delay > 0:
                await asyncio.sleep(delay)
            now = time.perf_counter_ns()
            warm = 1 if target < t_meas0 else 0
            payload = make_message(k, s, now, warm, size)
            if use_sio:
                payload = json.loads(payload)
            await clients[s].send(payload)
            if warm:
                sent["warm"] += 1
            else:
                sent["meas"] += 1
                lag_ns.append(now - target)
            k += 1

    cpu = {}

    def rusage():
        r = resource.getrusage(resource.RUSAGE_SELF)
        return r.ru_utime + r.ru_stime, time.perf_counter()

    async def cpu_probe():
        await asyncio.sleep(max(0, (t_meas0 - time.perf_counter_ns()) / NS))
        cpu["a"] = rusage()
        await asyncio.sleep(max(0, (t_meas1 - time.perf_counter_ns()) / NS))
        cpu["b"] = rusage()

    index = {s: i for i, s in enumerate(senders)}
    await asyncio.gather(cpu_probe(), *[sender_task(s, index[s]) for s in my_senders])
    await asyncio.sleep(drain_s)      # дать дойти сообщениям, отправленным в конце окна
    for c in clients.values():
        try:
            await c.close()
        except Exception:
            pass

    (c0, w0), (c1, w1) = cpu["a"], cpu["b"]
    return {
        "lat_ns": np.asarray(lat, dtype=np.int64),
        "lag_ns": np.asarray(lag_ns, dtype=np.int64),
        "sent_meas": sent["meas"], "sent_warm": sent["warm"],
        "recv_meas": stats["recv_meas"], "recv_warm": stats["recv_warm"], "bad": stats["bad"],
        "cpu_frac": (c1 - c0) / (w1 - w0),
    }


_BARRIER = None


def _init(barrier):
    global _BARRIER
    _BARRIER = barrier


def run_worker(cfg: dict, wid: int) -> dict:
    return asyncio.run(worker_main(cfg, wid, _BARRIER))


# --------------------------------------------------------------------------- прогон
def healthz(cfg: dict) -> dict:
    with urllib.request.urlopen(f"http://{cfg['host']}:{cfg['port']}/healthz", timeout=5) as r:
        return json.loads(r.read())


def run(cfg: dict) -> dict:
    procs = cfg["processes"]
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(procs)
    with ProcessPoolExecutor(max_workers=procs, mp_context=ctx,
                             initializer=_init, initargs=(barrier,)) as ex:
        futs = [ex.submit(run_worker, cfg, w) for w in range(procs)]
        res = [f.result() for f in futs]

    lat_ms = np.concatenate([r["lat_ns"] for r in res]).astype(np.float64) / 1e6
    lag_ms = np.concatenate([r["lag_ns"] for r in res]).astype(np.float64) / 1e6
    n, echo = cfg["n"], cfg["mode"] == "echo"
    sent = sum(r["sent_meas"] for r in res)
    recv = sum(r["recv_meas"] for r in res)
    expected = sent * (1 if echo else n - 1)
    pct = lambda a, q: float(np.percentile(a, q)) if len(a) else float("nan")
    summary = {
        "impl": cfg["impl"], "n": n, "mode": cfg["mode"], "senders": cfg["senders"],
        "rate": cfg["rate"], "size": cfg["size"], "processes": procs,
        "warmup_seconds": cfg["warmup_seconds"], "duration_seconds": cfg["duration_seconds"],
        "sent": sent, "received": recv, "expected": expected,
        "delivery_ratio": recv / expected if expected else float("nan"),
        "deliveries_per_s": recv / cfg["duration_seconds"],
        "p50_ms": pct(lat_ms, 50), "p95_ms": pct(lat_ms, 95), "p99_ms": pct(lat_ms, 99),
        "max_ms": float(lat_ms.max()) if len(lat_ms) else float("nan"),
        "mean_ms": float(lat_ms.mean()) if len(lat_ms) else float("nan"),
        "lag_p99_ms": pct(lag_ms, 99),
        "late_share": float((lag_ms > 5.0).mean()) if len(lag_ms) else float("nan"),
        "gen_cpu_frac_max": max(r["cpu_frac"] for r in res),   # доля одного ядра, худший процесс
        "gen_cpu_frac": [r["cpu_frac"] for r in res],
        "bad_messages": sum(r["bad"] for r in res),
    }
    return {"summary": summary, "lat_ms": lat_ms.astype(np.float32)}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--impl", required=True, choices=["ws", "socketio", "go"])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--n", type=int, required=True, help="размер комнаты")
    ap.add_argument("--senders", type=int, default=10, help="K активных отправителей")
    ap.add_argument("--rate", type=float, default=5.0, help="λ, сообщений/с на отправителя")
    ap.add_argument("--size", type=int, default=256, help="размер сообщения, байт")
    ap.add_argument("--warmup-seconds", type=float, default=20)
    ap.add_argument("--duration-seconds", type=float, default=60)
    ap.add_argument("--drain-seconds", type=float, default=2)
    ap.add_argument("--processes", type=int, default=1)
    ap.add_argument("--mode", choices=["broadcast", "echo"], default="broadcast")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", required=True, help="префикс выходных файлов")
    a = ap.parse_args()

    cfg = {k.replace("-", "_"): v for k, v in vars(a).items()}
    out = Path(cfg.pop("out"))
    out.parent.mkdir(parents=True, exist_ok=True)

    health = healthz(cfg)
    result = run(cfg)
    health_after = healthz(cfg)
    result["summary"]["server_health_before"] = health
    result["summary"]["server_health_after"] = health_after
    np.save(f"{out}_latency.npy", result["lat_ms"])
    Path(f"{out}_gen.json").write_text(json.dumps(result["summary"], indent=2, ensure_ascii=False))
    s = result["summary"]
    print(f"{s['impl']} n={s['n']}: p50={s['p50_ms']:.2f} p95={s['p95_ms']:.2f} p99={s['p99_ms']:.2f} мс, "
          f"доставлено {s['delivery_ratio']:.4f}, CPU генератора {s['gen_cpu_frac_max']:.2f}, "
          f"опоздавших отправок {s['late_share']:.4f}")
    if s["delivery_ratio"] < 0.99 or s["bad_messages"]:
        sys.exit("ОШИБКА: потеряны сообщения или есть повреждённые данные")


if __name__ == "__main__":
    main()
