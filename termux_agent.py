#!/usr/bin/env python3
"""
FIRE AZIM Termux Companion Agent
- Pure Python standard library (no native C compilation required on Android Termux)
- Pairs using a one-time pairing token and stores device bearer credentials (0600)
- Automatically reconnects with exponential backoff after mobile network drops
- Runs local Python/Node.js project processes and streams real stdout/stderr logs
"""

import argparse
import json
import os
import platform
import queue
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request


CONFIG_PATH = os.path.expanduser("~/.fire_azim_agent.json")


def _api_request(base_url: str, path: str, payload: dict, device_uid: str = "", agent_token: str = "", timeout: int = 15) -> tuple[int, dict]:
    url = base_url.rstrip("/") + path
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "FIRE-AZIM-Termux-Agent/1.0",
    }
    if agent_token:
        headers["Authorization"] = f"Bearer {agent_token}"
    if device_uid:
        headers["X-Device-UID"] = device_uid

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {"ok": False, "error": raw or f"HTTP {exc.code}"}
        return exc.code, data
    except Exception as exc:
        return 0, {"ok": False, "error": str(exc)}


def _save_config(cfg: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass


def _load_config() -> dict:
    if not os.path.isfile(CONFIG_PATH):
        raise FileNotFoundError(
            f"Agent is not paired yet ({CONFIG_PATH} not found). Run 'pair' command first."
        )
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def cmd_pair(args) -> int:
    workdir = os.path.abspath(os.path.expanduser(args.workdir))
    os.makedirs(workdir, exist_ok=True)
    plat_info = f"{platform.system()} {platform.machine()} / Python {platform.python_version()}"

    status, data = _api_request(
        args.server,
        "/api/termux/pair",
        {
            "pairing_token": args.token.strip(),
            "device_name": args.name.strip(),
            "platform_info": plat_info,
        },
    )
    if status != 200 or not data.get("ok"):
        print(f"[ERROR] Pairing failed: {data.get('error', f'HTTP {status}')}")
        return 1

    cfg = {
        "server_url": args.server.rstrip("/"),
        "device_uid": data["device_uid"],
        "device_name": data["device_name"],
        "agent_token": data["agent_token"],
        "project_uid": data.get("project_uid", ""),
        "main_file": data.get("main_file", "main.py"),
        "runtime_type": data.get("runtime_type", "python"),
        "workdir": workdir,
    }
    _save_config(cfg)
    print(f"[SUCCESS] Paired device '{cfg['device_name']}' (UID: {cfg['device_uid']}).")
    print(f"[INFO] Credentials saved securely to {CONFIG_PATH}")
    print(f"[INFO] Project workdir: {workdir}")
    print("[INFO] Run: python termux_agent.py run")
    return 0


class TermuxRunner:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.proc: subprocess.Popen | None = None
        self.status = "CONNECTED"
        self.stopping = False
        self.shutdown_event = threading.Event()
        self.log_queue: queue.Queue[str] = queue.Queue(maxsize=2000)
        self.lock = threading.Lock()

    def queue_log(self, line: str) -> None:
        clean = (line or "").rstrip("\r\n")
        if not clean:
            return
        print(clean, flush=True)
        try:
            self.log_queue.put_nowait(clean)
        except queue.Full:
            try:
                self.log_queue.get_nowait()
                self.log_queue.put_nowait(clean)
            except queue.Empty:
                pass

    def _read_stream(self, proc: subprocess.Popen) -> None:
        try:
            if proc.stdout:
                for line in iter(proc.stdout.readline, ""):
                    if not line:
                        break
                    self.queue_log(line)
        finally:
            rc = proc.wait()
            with self.lock:
                if self.proc is proc:
                    self.proc = None
                intentional = self.stopping
                self.stopping = False
                if intentional or rc == 0:
                    self.status = "STOPPED"
                    self.queue_log(f"[TERMUX] Process exited (code {rc}).")
                else:
                    self.status = "ERROR"
                    self.queue_log(f"[TERMUX ERROR] Process crashed with exit code {rc}.")

    def start_process(self, main_file: str | None = None, runtime_type: str | None = None) -> None:
        with self.lock:
            if self.proc is not None and self.proc.poll() is None:
                self.queue_log("[TERMUX] Process is already running.")
                return

            workdir = os.path.realpath(self.cfg["workdir"])
            target_file = (main_file or self.cfg.get("main_file") or "main.py").lstrip("/")
            rtype = (runtime_type or self.cfg.get("runtime_type") or "python").lower()
            full_path = os.path.realpath(os.path.join(workdir, target_file))

            if full_path != workdir and not full_path.startswith(workdir + os.sep):
                self.status = "ERROR"
                self.queue_log(f"[TERMUX ERROR] Blocked invalid main file path: {target_file}")
                return
            if not os.path.isfile(full_path):
                self.status = "ERROR"
                self.queue_log(f"[TERMUX ERROR] Main file not found in {workdir}: {target_file}")
                return

            cmd = ["node", full_path] if rtype == "nodejs" else [sys.executable, "-u", full_path]
            self.stopping = False
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=workdir,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
            except OSError as exc:
                self.status = "ERROR"
                self.queue_log(f"[TERMUX ERROR] Failed to start process: {exc}")
                return

            self.proc = proc
            self.status = "RUNNING"
            self.queue_log(f"[TERMUX] Started {rtype} process '{target_file}' (PID {proc.pid}).")
            threading.Thread(target=self._read_stream, args=(proc,), daemon=True).start()

    def stop_process(self) -> None:
        with self.lock:
            proc = self.proc
            if proc is None or proc.poll() is not None:
                self.status = "STOPPED"
                self.queue_log("[TERMUX] Process is already stopped.")
                return
            self.stopping = True
            self.queue_log("[TERMUX] Stopping process...")
            proc.terminate()

        for _ in range(25):
            if proc.poll() is not None:
                return
            time.sleep(0.2)
        try:
            proc.kill()
        except OSError:
            pass

    def handle_command(self, cmd_obj: dict) -> None:
        action = (cmd_obj.get("command") or "").lower()
        if action == "start":
            self.start_process(cmd_obj.get("main_file"), cmd_obj.get("runtime_type"))
        elif action == "stop":
            self.stop_process()
        elif action == "restart":
            self.stop_process()
            time.sleep(0.4)
            self.start_process(cmd_obj.get("main_file"), cmd_obj.get("runtime_type"))
        elif action == "disconnect":
            self.queue_log("[TERMUX] Disconnect command received from FIRE AZIM dashboard.")
            self.stop_process()
            try:
                os.remove(CONFIG_PATH)
            except OSError:
                pass
            self.shutdown_event.set()

    def flush_logs(self) -> None:
        batch = []
        while len(batch) < 50:
            try:
                batch.append(self.log_queue.get_nowait())
            except queue.Empty:
                break
        if not batch:
            return
        status, _ = _api_request(
            self.cfg["server_url"],
            "/api/termux/logs",
            {"lines": batch},
            device_uid=self.cfg["device_uid"],
            agent_token=self.cfg["agent_token"],
        )
        if status == 0:
            for line in batch:
                try:
                    self.log_queue.put_nowait(line)
                except queue.Full:
                    break

    def run_forever(self) -> int:
        backoff = 2
        plat_info = f"{platform.system()} {platform.machine()} / Python {platform.python_version()}"
        print(f"[INFO] FIRE AZIM Termux Agent active for '{self.cfg['device_name']}' -> {self.cfg['server_url']}")

        while not self.shutdown_event.is_set():
            self.flush_logs()
            code, resp = _api_request(
                self.cfg["server_url"],
                "/api/termux/heartbeat",
                {"status": self.status, "platform_info": plat_info},
                device_uid=self.cfg["device_uid"],
                agent_token=self.cfg["agent_token"],
            )
            if code == 200 and resp.get("ok"):
                backoff = 2
                for cmd_obj in resp.get("commands", []):
                    self.handle_command(cmd_obj)
                time.sleep(3)
            elif code == 401:
                print("[ERROR] Agent token revoked or invalid. Re-pair this device in FIRE AZIM Settings.")
                self.stop_process()
                return 1
            else:
                print(f"[WARN] Connection lost ({resp.get('error', f'HTTP {code}')}). Retrying in {backoff}s...")
                time.sleep(backoff)
                backoff = min(backoff * 2, 30)
        return 0


def cmd_run(args) -> int:
    try:
        cfg = _load_config()
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}")
        return 1

    runner = TermuxRunner(cfg)

    def _sig_handler(signum, frame):
        runner.stop_process()
        runner.shutdown_event.set()

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)
    return runner.run_forever()


def main() -> int:
    parser = argparse.ArgumentParser(description="FIRE AZIM Termux Companion Agent")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_pair = sub.add_parser("pair", help="Pair this Termux environment with FIRE AZIM")
    p_pair.add_argument("--server", required=True, help="Base URL of your FIRE AZIM server")
    p_pair.add_argument("--token", required=True, help="One-time pairing token from Settings -> Termux Connection")
    p_pair.add_argument("--workdir", default="~/fire_azim_project", help="Local Termux project folder")
    p_pair.add_argument("--name", default="Android Termux Node", help="Display name for this device")
    p_pair.set_defaults(func=cmd_pair)

    p_run = sub.add_parser("run", help="Start the Termux companion agent daemon")
    p_run.set_defaults(func=cmd_run)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())