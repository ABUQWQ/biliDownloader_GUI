import copy
import json
import os
import sys as _sys
import tempfile
from pathlib import Path

from etc import indict


_DEFAULTS = copy.deepcopy(indict)


def _is_bool(value):
    return isinstance(value, bool)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _apply(settings, raw):
    if isinstance(raw.get("cookie"), str):
        settings["cookie"] = raw["cookie"]
    if isinstance(raw.get("output"), str):
        settings["Output"] = raw["output"]
    if _is_bool(raw.get("UseCookie")):
        settings["useCookie"] = raw["UseCookie"]
    if _is_bool(raw.get("synthesis")):
        settings["sym"] = raw["synthesis"]
    if _is_bool(raw.get("useProxy")):
        settings["useProxy"] = raw["useProxy"]
    proxy = raw.get("Proxy")
    if isinstance(proxy, dict):
        if isinstance(proxy.get("http"), str):
            settings["Proxy"]["http"] = proxy["http"]
        if isinstance(proxy.get("https"), str):
            settings["Proxy"]["https"] = proxy["https"]
    auth = raw.get("ProxyAuth")
    if isinstance(auth, dict):
        if _is_bool(auth.get("inuse")):
            settings["ProxyAuth"]["inuse"] = auth["inuse"]
        if isinstance(auth.get("usr"), str):
            settings["ProxyAuth"]["usr"] = auth["usr"]
        if isinstance(auth.get("pwd"), str):
            settings["ProxyAuth"]["pwd"] = auth["pwd"]
    dl_err = raw.get("dl_err")
    if _is_int(dl_err) and 0 <= dl_err <= 99:
        settings["dl_err"] = dl_err
    chunk_size = raw.get("chunk_size")
    if _is_int(chunk_size) and 128 <= chunk_size <= 4096:
        settings["chunk_size"] = chunk_size
    return settings


def load_config(path):
    settings = copy.deepcopy(_DEFAULTS)
    settings["Output"] = str(Path(path).parent)
    settings["sys"] = _sys.platform
    try:
        raw = _read(path)
    except FileNotFoundError:
        return settings
    except ValueError:
        return settings
    if not isinstance(raw, dict):
        return settings
    return _apply(settings, raw)


def save_config(path, settings):
    payload = {
        "cookie": settings["cookie"],
        "output": settings["Output"],
        "UseCookie": settings["useCookie"],
        "synthesis": settings["sym"],
        "useProxy": settings["useProxy"],
        "Proxy": {
            "http": settings["Proxy"]["http"],
            "https": settings["Proxy"]["https"],
        },
        "ProxyAuth": {
            "inuse": settings["ProxyAuth"]["inuse"],
            "usr": settings["ProxyAuth"]["usr"],
            "pwd": settings["ProxyAuth"]["pwd"],
        },
        "dl_err": settings["dl_err"],
        "chunk_size": settings["chunk_size"],
        "sys": _sys.platform,
    }
    path = Path(path)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=str(path.parent),
            prefix=path.name + ".",
            suffix=".tmp",
            encoding="utf-8",
            newline="\n",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, indent=4)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except Exception:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except Exception:
                pass
        raise
