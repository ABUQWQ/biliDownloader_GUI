import hashlib
import subprocess
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


def partial_path(target, media_id, stream):
    label, urls, initialization = stream
    resource = next((urlsplit(url).path for url in urls if url), "")
    key = f"{media_id}|{label}|{initialization}|{resource}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:16]
    return target.with_name(f"{target.name}.{digest}.part")


_TERMINATE_GRACE = 3.0


def _stop_process(process):
    try:
        process.terminate()
    except OSError:
        pass
    try:
        process.wait(timeout=_TERMINATE_GRACE)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            pass
        process.wait()


def mux(executable, video, audio, target, duration, stopped, progress, set_process):
    with TemporaryDirectory(dir=target.parent) as directory:
        output = Path(directory) / "merged.mp4"
        command = [
            str(executable), "-nostdin", "-loglevel", "error", "-progress", "pipe:1",
            "-i", str(video), "-i", str(audio), "-strict", "-2", "-brand", "mp42",
            "-c", "copy", str(output),
        ]
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace",
        )
        cancelled = threading.Event()
        shutdown = threading.Event()
        watcher_errors = []

        def watch():
            try:
                while not shutdown.is_set() and process.poll() is None:
                    if stopped():
                        _stop_process(process)
                        cancelled.set()
                        return
                    shutdown.wait(0.1)
            except BaseException as error:
                watcher_errors.append(error)
                try:
                    _stop_process(process)
                finally:
                    cancelled.set()
                    shutdown.set()

        watcher = None
        status = None
        last_error = ""
        try:
            set_process(process)
            if stopped():
                _stop_process(process)
                cancelled.set()
            else:
                watcher = threading.Thread(target=watch, daemon=True)
                watcher.start()
                for line in process.stdout:
                    key, separator, value = line.strip().partition("=")
                    if key == "out_time_us" and value.isdigit() and duration:
                        progress({"Max": duration, "Now": min(duration, int(value) / 1_000_000), "finish": 2})
                    elif not separator and key:
                        last_error = key
                status = process.wait()
        finally:
            shutdown.set()
            if watcher is not None and watcher.is_alive():
                watcher.join()
            if process.poll() is None:
                _stop_process(process)
            stream = getattr(process, "stdout", None)
            close_stream = getattr(stream, "close", None)
            try:
                if close_stream is not None:
                    close_stream()
            finally:
                set_process(None)
        if watcher_errors:
            raise RuntimeError(f"FFmpeg 停止监控失败：{watcher_errors[0]}")
        if stopped() or cancelled.is_set():
            return
        if status or not output.exists() or not output.stat().st_size:
            raise RuntimeError(f"FFmpeg 合成失败（退出码 {status}）：{last_error or '没有有效输出'}")
        if target.exists():
            raise FileExistsError(target)
        output.rename(target)
