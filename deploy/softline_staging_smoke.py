"""Exercise the contest profile on generated synthetic data and loopback."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter, sleep
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener

import uvicorn

from backend.softline.index import build_index


REVISION = "synthetic-deployment-r42"
OFFERS = [
    {
        "offer_id": "mail-std", "name": "MailCore Standard",
        "url": "https://catalog.example.test/mail-std",
        "price": "1300", "currency": "RUB", "group_id": "mail",
        "version": "Standard", "attrs": {"Тип лицензии": "Полная версия"},
    },
    {
        "offer_id": "shield-suite", "name": "Shield Suite",
        "url": "https://catalog.example.test/shield-suite",
        "description": "Защита почты и файлов.", "category": "Защита данных",
        "group_id": "shield", "attrs": {"Платформа": "Windows", "К-во пользователей до": "25"},
    },
]


def peak_working_set_bytes():
    if sys.platform != "win32":
        import resource
        size = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return size if sys.platform == "darwin" else size * 1024

    import ctypes as c
    from ctypes.wintypes import DWORD, HANDLE

    class Memory(c.Structure):
        _fields_ = [("cb", DWORD), ("faults", DWORD)] + [
            (key, c.c_size_t) for key in (
                "peak", "working", "peak_paged", "paged", "peak_nonpaged",
                "nonpaged", "pagefile", "peak_pagefile",
            )
        ]

    counters = Memory(cb=c.sizeof(Memory))
    current_process = c.windll.kernel32.GetCurrentProcess
    current_process.restype = HANDLE
    get_memory = c.windll.psapi.GetProcessMemoryInfo
    get_memory.argtypes = (HANDLE, c.POINTER(Memory), DWORD)
    if not get_memory(current_process(), c.byref(counters), counters.cb):
        raise c.WinError()
    return counters.peak


def wait_for_health(opener, origin, worker, started):
    while perf_counter() - started < 15 and worker.is_alive():
        try:
            with opener.open(origin + "/api/health", timeout=1) as response:
                return json.load(response)
        except (URLError, TimeoutError):
            sleep(.05)
    raise RuntimeError("Loopback staging did not reach readiness")


def main():
    with TemporaryDirectory(prefix="ik5-softline-staging-") as directory:
        index = Path(directory) / "synthetic.sqlite3"
        build_index(index, OFFERS, revision=REVISION)
        for key in tuple(os.environ):
            if key.startswith("IK5_") and key != "IK5_SMOKE_CHANNEL":
                del os.environ[key]
        os.environ.update(
            IK5_APP_PROFILE="softline", IK5_ENABLE_LLM="0", IK5_ACCESS_MODE="local",
            IK5_SOFTLINE_INDEX=str(index),
        )
        if not Path("frontend/dist/index.html").is_file():
            raise RuntimeError("Run npm run build from frontend first")
        config = uvicorn.Config(
            "backend.unified:create_unified_app", factory=True,
            access_log=False, proxy_headers=False, log_level="warning",
        )
        server = uvicorn.Server(config)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
            worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            started = perf_counter()
            worker.start()
            try:
                opener = build_opener(ProxyHandler({}))
                health = wait_for_health(opener, origin, worker, started)
                ready_ms = round((perf_counter() - started) * 1000)
                assert health["profile"] == "softline"
                assert health["catalog"]["count"] == len(OFFERS)
                assert health["catalog"]["revision"] == REVISION
                try:
                    opener.open(origin + "/api/manager/ops/queue", timeout=2).close()
                except HTTPError as error:
                    assert error.code == 404
                else:
                    raise AssertionError("The platform manager API is exposed")
                browser_env = {
                    **os.environ,
                    "IK5_SMOKE_URL": origin,
                    "IK5_SOFTLINE_ROUTE": "/softline",
                    "IK5_SOFTLINE_KNOWN_QUERY": "MailCore Standard",
                    "IK5_SOFTLINE_KNOWN_ID": "mail-std",
                    "IK5_SOFTLINE_DISCOVERY_QUERY": "Подберите защиту почты и файлов",
                    "IK5_SOFTLINE_REQUIREMENTS": "Windows, 15 сотрудников",
                    "IK5_SOFTLINE_FOLLOWUP": "Сколько стоит?",
                }
                subprocess.run(["node", "frontend/softline-smoke.mjs"], env=browser_env, check=True, timeout=90)
                print(json.dumps({
                    "health": health, "ready_ms_from_server_start": ready_ms,
                    "synthetic_index_bytes": index.stat().st_size,
                    "python_peak_working_set_bytes": peak_working_set_bytes(),
                }, ensure_ascii=False))
            finally:
                server.should_exit = True
                worker.join(timeout=10)


if __name__ == "__main__":
    main()
