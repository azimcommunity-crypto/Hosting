import argparse
import os
import shlex
import signal
import subprocess
import sys

try:
    import resource
except ImportError:
    resource = None


_child_proc: subprocess.Popen | None = None


def _forward_signal(signum, frame):
    if _child_proc is not None and _child_proc.poll() is None:
        try:
            _child_proc.terminate()
        except OSError:
            pass


def _resolve_safe_main_file(workdir: str, main_file: str) -> str:
    base_real = os.path.realpath(workdir)
    cleaned = (main_file or "").replace("\\", "/").lstrip("/")
    target_real = os.path.realpath(os.path.join(base_real, cleaned))
    if target_real != base_real and not target_real.startswith(base_real + os.sep):
        raise PermissionError(f"Main file escapes project directory: {main_file}")
    if not os.path.isfile(target_real):
        raise FileNotFoundError(f"Main file not found: {main_file}")
    return target_real


def _make_preexec(runtime_type: str, max_mem_mb: int, max_cpu_sec: int):
    if resource is None or os.name == "nt":
        return None

    def _apply_limits():
        if max_cpu_sec > 0:
            try:
                resource.setrlimit(resource.RLIMIT_CPU, (max_cpu_sec, max_cpu_sec))
            except (OSError, ValueError):
                pass
        if runtime_type == "python" and max_mem_mb > 0:
            mem_bytes = max_mem_mb * 1024 * 1024
            try:
                resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
            except (OSError, ValueError):
                pass
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))
        except (OSError, ValueError):
            pass

    return _apply_limits


def main() -> int:
    global _child_proc

    parser = argparse.ArgumentParser(description="FIRE AZIM Isolated Runtime Supervisor")
    parser.add_argument("--runtime", choices=["python", "nodejs"], required=True)
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--main-file", required=True)
    parser.add_argument("--command", default="")
    parser.add_argument("--max-mem-mb", type=int, default=512)
    parser.add_argument("--max-cpu-sec", type=int, default=86400)
    args = parser.parse_args()

    workdir = os.path.realpath(args.workdir)
    if not os.path.isdir(workdir):
        print(f"[RUNNER ERROR] Project workspace does not exist: {workdir}", file=sys.stderr, flush=True)
        return 2

    try:
        main_path = _resolve_safe_main_file(workdir, args.main_file)
    except (PermissionError, FileNotFoundError) as exc:
        print(f"[RUNNER ERROR] {exc}", file=sys.stderr, flush=True)
        return 2

    if args.command.strip():
        cmd = shlex.split(args.command.strip())
    elif args.runtime == "nodejs":
        cmd = ["node", main_path]
    else:
        cmd = [sys.executable, "-u", main_path]

    signal.signal(signal.SIGTERM, _forward_signal)
    signal.signal(signal.SIGINT, _forward_signal)

    preexec = _make_preexec(args.runtime, args.max_mem_mb, args.max_cpu_sec)
    try:
        _child_proc = subprocess.Popen(
            cmd,
            cwd=workdir,
            stdout=sys.stdout,
            stderr=sys.stderr,
            stdin=subprocess.DEVNULL,
            preexec_fn=preexec,
            shell=False,
        )
    except FileNotFoundError as exc:
        print(f"[RUNNER ERROR] Runtime executable not found: {exc}", file=sys.stderr, flush=True)
        return 127
    except OSError as exc:
        print(f"[RUNNER ERROR] Failed to launch process: {exc}", file=sys.stderr, flush=True)
        return 1

    return _child_proc.wait()


if __name__ == "__main__":
    sys.exit(main())
