#!/usr/bin/env python3
import argparse
import hashlib
import html
import json
import logging
import mimetypes
from pathlib import Path
import pwd
import re
import socket
import subprocess
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from string import Template
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

VM_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]+(?:@[a-zA-Z0-9_.-]+)?$")
VNC_RE = re.compile(r"(?:^|\s)-vnc(?:\s+|=)(\S+)")

ICONS_DIR = Path("/usr/share/pixmaps")
VMCTL_BIN = "/usr/local/bin/vmctl"

VncMap = Dict[str, Tuple[str, int]]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


def parse_vnc_spec(spec: str) -> Tuple[str, int]:
    """Преобразует аргумент '-vnc host:display[,opts]' конфига ВМ в кортеж (ip, tcp_port)."""
    target, _, _ = spec.strip().partition(",")
    host, sep, disp_str = target.rpartition(":")
    if not sep or not disp_str.isdigit():
        raise ValueError(f"invalid -vnc specification '{spec}'")

    host = host.strip()
    if not host or host == "0.0.0.0":
        host = "127.0.0.1"

    port = int(disp_str)
    if port < 5900:
        port += 5900

    if not (1 <= port <= 65535):
        raise ValueError(f"port out of range in '{spec}'")

    socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    return host, port


def load_qemu_configs(configs_dir: Path) -> VncMap:
    """Сканирует *.conf файлы QEMU и извлекает адреса -vnc."""
    if not configs_dir.is_dir():
        logging.critical("Configs directory not found: %s", configs_dir)
        sys.exit(1)

    vms: VncMap = {}
    for conf in sorted(configs_dir.glob("*.conf")):
        lines = [
            line.strip().rstrip("\\")
            for line in conf.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        ]
        match = VNC_RE.search(" ".join(lines))
        if match:
            try:
                host, port = parse_vnc_spec(match.group(1))
                vms[conf.stem] = (host, port)
                logging.info("Loaded %s VNC socket (%s:%s)", conf.stem, host, port)
            except Exception as e:
                logging.error("Failed to parse %s: %s", conf.name, e)

    return vms


def is_port_open(target: Optional[Tuple[str, int]], timeout: float = 0.2) -> bool:
    if not target:
        return False
    try:
        with socket.create_connection(target, timeout=timeout):
            return True
    except OSError:
        return False


class VMConsoleHandler(BaseHTTPRequestHandler):
    """Обработчик HTTP-запросов веб-консоли виртуальной машины."""

    def log_message(self, format: str, *args) -> None:
        logging.debug(format, *args)

    def end_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def send_payload(self, status: HTTPStatus, body: bytes, content_type: str, no_cache: bool = False) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if no_cache:
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_safe_file(self, base_dir: Path, rel_path: str, default_mime: str = "application/octet-stream") -> None:
        try:
            target = (base_dir / rel_path.lstrip("/")).resolve()
            base_resolved = base_dir.resolve()
            if base_resolved != target and base_resolved not in target.parents:
                raise ValueError("Path traversal")
            data = target.read_bytes()
        except Exception:
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return

        mime, _ = mimetypes.guess_type(str(target))
        self.send_payload(HTTPStatus.OK, data, mime or default_mime)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        route = parsed.path
        params = parse_qs(parsed.query)
        vm_list = params.get("vm")
        vm_name = vm_list.pop(0).strip() if vm_list else ""

        if vm_name and not VM_NAME_PATTERN.match(vm_name):
            self.send_error(HTTPStatus.BAD_REQUEST, "Invalid VM name format")
            return

        if route in ("/", "/console", "/console.html"):
            self.handle_console(vm_name)
        elif route == "/status":
            target = self.server.vms.get(vm_name) if vm_name else None
            status = b"RUNNING" if is_port_open(target) else b"STOPPED"
            self.send_payload(HTTPStatus.OK, status, "text/plain; charset=utf-8", no_cache=True)
        elif route == "/control":
            action = params.get("action", [""])[0].strip()
            arg = params.get("arg", params.get("keys", [""]))[0].strip()
            self.handle_control(action, vm_name, arg)
        elif route == "/api/usb":
            self.handle_api_usb(vm_name)
        elif route == "/favicon.ico":
            self.handle_favicon(vm_name)
        elif route.startswith("/novnc/"):
            self.send_safe_file(self.server.novncroot, route[len("/novnc/"):], "text/plain")
        elif route == "/api/vms":
            self.handle_api_vms()
        else:
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

    def handle_console(self, vm_name: str) -> None:
        """Отдает HTML-страницу веб-консоли noVNC, подставляя параметры выбранной ВМ."""
        if not vm_name:
            self.send_error(HTTPStatus.BAD_REQUEST, "Parameter 'vm' is required")
            return
        if vm_name not in self.server.vms:
            self.send_error(HTTPStatus.NOT_FOUND, f"VM '{vm_name}' not found")
            return

        template_file = self.server.webroot.joinpath("console.html")
        try:
            raw_html = template_file.read_text(encoding="utf-8")
        except OSError:
            logging.error("Template not found: %s", template_file)
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "UI Template missing")
            return

        short_name, _, _ = vm_name.partition("@")
        rendered = Template(raw_html).safe_substitute(
            vm_name=html.escape(vm_name),
            display_name=html.escape(short_name),
            proxy_port=self.server.proxy_port,
        )
        self.send_payload(HTTPStatus.OK, rendered.encode("utf-8"), "text/html; charset=utf-8")

    def handle_control(self, action: str, vm_name: str, arg: str = "") -> None:
        """Передает команду управления (run, stop, sendkey, usb-attach и др.) в утилиту vmctl."""
        if not action or not vm_name:
            self.send_error(HTTPStatus.BAD_REQUEST, "Parameters 'action' and 'vm' are required")
            return
        if vm_name not in self.server.vms:
            self.send_error(HTTPStatus.NOT_FOUND, f"VM '{vm_name}' not found")
            return

        cmd = [VMCTL_BIN, action, arg, vm_name] if arg else [VMCTL_BIN, action, vm_name]
        logging.info("API: Executing %s", cmd)
        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            logging.error("API: vmctl timeout (60s): %s", cmd)
            self.send_payload(
                HTTPStatus.GATEWAY_TIMEOUT, b"vmctl timeout (60s)",
                "text/plain; charset=utf-8", no_cache=True
            )
            return
        except OSError as e:
            logging.error("API: failed to run %s: %s", cmd, e)
            self.send_payload(
                HTTPStatus.INTERNAL_SERVER_ERROR, str(e).encode("utf-8"),
                "text/plain; charset=utf-8", no_cache=True
            )
            return

        if result.returncode != 0:
            message = (result.stderr or result.stdout or "").strip()
            if not message:
                message = "vmctl failed with exit code %d" % result.returncode
            logging.warning("API: vmctl failed (rc=%d) %s: %s", result.returncode, cmd, message)
            self.send_payload(
                HTTPStatus.INTERNAL_SERVER_ERROR, message.encode("utf-8"),
                "text/plain; charset=utf-8", no_cache=True
            )
            return

        output = (result.stdout or "OK").encode("utf-8")
        self.send_payload(HTTPStatus.OK, output, "text/plain; charset=utf-8", no_cache=True)

    def handle_api_usb(self) -> None:
        """Возвращает список доступных USB-образов в пуле рабочего места."""
        pool: Path = self.server.usb_pool
        files: List[str] = []
        if pool.is_dir():
            files = sorted(
                p.name for p in pool.iterdir()
                if p.is_file() and p.suffix.lower() in (".img", ".iso", ".qcow2", ".raw")
            )
        payload = json.dumps({"images": files}).encode("utf-8")
        self.send_payload(HTTPStatus.OK, payload, "application/json; charset=utf-8", no_cache=True)

    def handle_favicon(self, vm_name: str) -> None:
        short_name, _, _ = vm_name.partition("@")
        candidate = ICONS_DIR / f"{short_name}.png" if short_name else ICONS_DIR / "default.png"
        if not candidate.is_file():
            candidate = ICONS_DIR / "default.png"
        if not candidate.is_file():
            self.send_payload(HTTPStatus.NO_CONTENT, b"", "image/png")
            return
        self.send_safe_file(ICONS_DIR, candidate.name, "image/png")

    def handle_api_vms(self) -> None:
        """Возвращает список локальных ВМ и их текущие статусы по запросу с панели инструктора."""
        vms_data = [
            {"name": name, "running": is_port_open(target, timeout=0.1)}
            for name, target in self.server.vms.items()
        ]
        payload = json.dumps({
            "proxy_port": self.server.proxy_port,
            "vms": vms_data,
        }).encode("utf-8")
        self.send_payload(HTTPStatus.OK, payload, "application/json; charset=utf-8", no_cache=True)

    def resolve_vm_context(self, vm_name: str) -> Tuple[str, Optional[Path]]:
        """Находит HMP-сокет ВМ в /tmp/qemu/<user>/ и путь к USER_POOL этого пользователя."""
        if not vm_name:
            return "", None

        base_name, sep, user = vm_name.partition("@")
        sock_file: Optional[Path] = None

        if sep and user:
            for candidate in (Path(f"/tmp/qemu/{user}/{vm_name}.sock"), Path(f"/tmp/qemu/{user}/{base_name}.sock")):
                if candidate.exists():
                    sock_file = candidate
                    break
        else:
            matches = list(Path("/tmp/qemu").glob(f"*/{vm_name}.sock"))
            if matches:
                sock_file = matches[0]
                user = sock_file.parent.name

        pool: Optional[Path] = None
        if user:
            try:
                home_dir = pwd.getpwnam(user).pw_dir
                pool = Path(f"{home_dir}/.local/share/qemu/images")
            except KeyError:
                pass

        return (str(sock_file) if sock_file else ""), pool

    def get_attached_ids(self, sock_path: str) -> str:
        """Читает вывод 'info block' напрямую из HMP-сокета ВМ."""
        if not sock_path:
            return ""
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                s.connect(sock_path)
                s.sendall(b"info block\n")
                chunks = []
                while True:
                    try:
                        data = s.recv(4096)
                        if not data:
                            break
                        chunks.append(data)
                        if b"(qemu)" in data and len(chunks) > 1:
                            break
                    except socket.timeout:
                        break
                return b"".join(chunks).decode("utf-8", errors="ignore")
        except Exception as e:
            logging.warning("HMP socket read failed (%s): %s", sock_path, e)
            return ""

    def handle_api_usb(self, vm_name: str = "") -> None:
        """Возвращает список образов из $HOME/.local/share/qemu/images пользователя ВМ."""
        sock_path, user_pool = self.resolve_vm_context(vm_name)
        pool = user_pool or self.server.usb_pool
        block_info = self.get_attached_ids(sock_path)
        items = []

        if pool and pool.is_dir():
            for p in sorted(pool.iterdir()):
                if p.is_file() and p.suffix.lower() in (".img", ".iso"):
                    # Считаем MD5 точно от той же строки пути, что и $DISK_PATH в vmctl
                    disk_path = f"{pool}/{p.name}"
                    disk_id = "id" + hashlib.md5(disk_path.encode("utf-8")).hexdigest()[:8]
                    items.append({
                        "name": p.name,
                        "attached": disk_id in block_info,
                    })

        payload = json.dumps({"images": items}).encode("utf-8")
        self.send_payload(HTTPStatus.OK, payload, "application/json; charset=utf-8", no_cache=True)


def main() -> None:
    default_webroot = Path(__file__).resolve().parent

    parser = argparse.ArgumentParser(description="webview-server: VM Console Server")
    parser.add_argument("listen", nargs="?", default="0.0.0.0:8081")
    parser.add_argument("--proxy-port", type=int, default=8080)
    parser.add_argument("--config-dir", default="/srv/qemu/config")
    parser.add_argument("--webroot", default=str(default_webroot))
    parser.add_argument("--novncroot", default="/usr/share/novnc")
    parser.add_argument("--usb-pool", default="/srv/qemu/images")
    args = parser.parse_args()

    vms = load_qemu_configs(Path(args.config_dir))

    try:
        host, port_str = args.listen.rpartition(":")[::2]
        addr = (host or "0.0.0.0", int(port_str))
        server = ThreadingHTTPServer(addr, VMConsoleHandler)
        server.daemon_threads = True
    except Exception as e:
        logging.critical("Failed to start server on '%s': %s", args.listen, e)
        sys.exit(1)

    server.vms = vms
    server.proxy_port = args.proxy_port
    server.webroot = Path(args.webroot).resolve()
    server.novncroot = Path(args.novncroot).resolve()
    server.usb_pool = Path(args.usb_pool).resolve()

    logging.info("Student Console Server started on http://%s:%s", addr[0], addr[1])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logging.info("Shutting down server...")
        server.server_close()


if __name__ == "__main__":
    main()
