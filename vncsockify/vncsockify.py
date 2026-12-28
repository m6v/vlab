#!/usr/bin/env python3
import argparse
import asyncio
from functools import partial
import logging
from pathlib import Path
import re
import signal
import socket
import sys
from typing import Dict, Optional, Tuple
from urllib.parse import parse_qs

try:
    from websockets.asyncio.server import serve as ws_serve
    from websockets.exceptions import ConnectionClosed
    WS_MODE = "modern (websockets >= 13)"
except ModuleNotFoundError:
    from websockets import serve as ws_serve
    from websockets.exceptions import ConnectionClosed
    WS_MODE = "legacy (websockets < 13)"


class CapitalizeFormatter(logging.Formatter):
    def format(self, record):
        original = record.getMessage()
        record.msg = original[:1].upper() + original[1:]
        record.args = ()
        return super().format(record)


handler = logging.StreamHandler()
handler.setFormatter(
    CapitalizeFormatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
)
logging.basicConfig(level=logging.INFO, handlers=[handler])

VncMap = Dict[str, Tuple[str, int]]
VNC_RE = re.compile(r"(?:^|\s)-vnc(?:\s+|=)(\S+)")


# --- Shim-слой совместимости (websockets 11.x / >=13 и Python 3.7+) ---

def extract_request_uri(websocket, path: Optional[str] = None) -> str:
    request = getattr(websocket, "request", None)
    if request is not None:
        return getattr(request, "uri", None) or getattr(request, "path", None) or ""
    return getattr(websocket, "path", None) or path or ""


async def close_writer(writer: asyncio.StreamWriter) -> None:
    """Безопасно закрывает StreamWriter с учётом Python 3.7."""
    writer.close()
    wait_closed = getattr(writer, "wait_closed", None)
    if callable(wait_closed):
        try:
            await wait_closed()
        except Exception:
            pass


async def close_websocket(websocket, code: int = 1000, reason: str = "") -> None:
    """Безопасно закрывает WebSocket, игнорируя уже оборванное соединение."""
    try:
        await websocket.close(code, reason)
    except ConnectionClosed:
        pass
    except Exception:
        pass


# --- Основная логика моста ---

def _split_host_port(spec: str) -> Tuple[str, int]:
    host, sep, port_str = spec.strip().rpartition(":")
    if not sep or not port_str.isdigit():
        raise ValueError(f"invalid address '{spec}' (expected host:port)")
    port = int(port_str)
    if not (1 <= port <= 65535):
        raise ValueError(f"port out of range in '{spec}'")
    return host.strip(), port


def parse_listen_addr(spec: str) -> Tuple[str, int]:
    host, port = _split_host_port(spec)
    return host or "0.0.0.0", port


def parse_endpoint(spec: str, qemu_vnc: bool = False) -> Tuple[str, int]:
    target, _, _ = spec.strip().partition(",")
    host, port = _split_host_port(target)
    if qemu_vnc:
        if not host or host == "0.0.0.0":
            host = "127.0.0.1"
        if port < 5900:
            port += 5900
    if not host:
        raise ValueError(f"missing host in '{spec}'")
    socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    return host, port


def load_qemu_configs(configs_dir: str) -> VncMap:
    """Сканирует *.conf файлы QEMU и извлекает адреса -vnc."""
    base_dir = Path(configs_dir)
    if not base_dir.is_dir():
        logging.critical("Configs directory not found: %s", configs_dir)
        sys.exit(1)

    vms: VncMap = {}
    for conf in sorted(base_dir.glob("*.conf")):
        lines = [
            line.strip().rstrip("\\")
            for line in conf.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        ]
        match = VNC_RE.search(" ".join(lines))
        if match:
            try:
                host, port = parse_endpoint(match.group(1), qemu_vnc=True)
                vms[conf.stem] = (host, port)
                logging.info("Loaded %s VNC endpoint (%s:%s)", conf.stem, host, port)
            except Exception as e:
                logging.error("Failed to parse %s: %s", conf.name, e)
    return vms


async def ws_handler(websocket, path: Optional[str] = None, *, vnc_map: VncMap):
    """Асинхронный воркер WebSocket-соединения."""
    uri = extract_request_uri(websocket, path)
    params = parse_qs(uri.partition("?")[2])
    tokens = params.get("token") or params.get("path")
    token = tokens[0].strip() if tokens else None

    target = vnc_map.get(token) if token else None
    if not target:
        await close_websocket(websocket, 1008, "Unknown or missing token")
        return

    host, port = target
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5.0)
        sock = writer.get_extra_info("socket")
        if sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception as e:
        logging.error("[%s] VNC connection failed (%s:%s): %s", token, host, port, e)
        await close_websocket(websocket, 1011, "VNC backend unavailable")
        return

    logging.info("Connected to %s (%s:%s)", token, host, port)

    async def browser_to_vm():
        try:
            async for msg in websocket:
                if isinstance(msg, bytes) and msg:
                    writer.write(msg)
                    await writer.drain()
        except ConnectionClosed:
            pass

    async def vm_to_browser():
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                await asyncio.wait_for(websocket.send(data), timeout=10.0)
        except ConnectionClosed:
            pass

    tasks = [
        asyncio.create_task(browser_to_vm()),
        asyncio.create_task(vm_to_browser()),
    ]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        for task in done:
            exc = task.exception()
            if exc is not None:
                logging.warning("[%s] Bridge task failed: %s", token, exc)
    finally:
        await close_writer(writer)
        await close_websocket(websocket)
        logging.info("Session with %s closed", token)


async def main(host: str, port: int, vnc_map: VncMap):
    logging.info("Run in %s mode", WS_MODE)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    handler = partial(ws_handler, vnc_map=vnc_map)
    async with ws_serve(
        handler,
        host,
        port,
        subprotocols=["binary"],
        ping_interval=15,
        ping_timeout=10,
        max_size=None,
        reuse_address=True,
    ):
        await stop_event.wait()

    logging.info("Bridge stopped cleanly")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="rfbsockify: Remote Framebuffer (VNC) to WebSocket")
    parser.add_argument("listen", nargs="?", default="0.0.0.0:8080")
    parser.add_argument("--config-dir", default="/srv/qemu/config")
    args = parser.parse_args()

    vnc_map = load_qemu_configs(args.config_dir)
    try:
        host, port = parse_listen_addr(args.listen)
        asyncio.run(main(host, port, vnc_map))
    except KeyboardInterrupt:
        pass
    except Exception as e:
        logging.critical("Failed to start bridge on '%s': %s", args.listen, e)
        sys.exit(1)
