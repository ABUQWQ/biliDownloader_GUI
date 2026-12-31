import re
from contextlib import closing
from pathlib import Path
from time import monotonic

import requests


class TransferError(Exception):
    pass


def _range(response):
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""), re.I)
    if not match:
        raise TransferError("缺少有效的 Content-Range")
    return tuple(map(int, match.groups()))


def _size(response):
    if response.status_code == 206:
        start, end, total = _range(response)
        if start == end == 0 and total > 0:
            return total
    if response.status_code == 200:
        length = response.headers.get("Content-Length", "")
        if length.isdecimal() and int(length) > 0:
            return int(length)
    raise TransferError("无法确认流大小")


def _receive(response, path, offset, total, chunk_size, stopped, progress):
    if response.status_code == 200:
        offset = 0
    elif response.status_code != 206 or _range(response) != (offset, total - 1, total):
        raise TransferError("服务器返回的分段与请求不一致")
    length = response.headers.get("Content-Length")
    if length is not None and length != str(total - offset):
        raise TransferError("响应长度不匹配")
    if stopped():
        return -1
    progress({"Max": total, "Now": offset, "finish": 0})
    last_update = monotonic()
    with path.open("ab" if offset else "wb") as output:
        pending = b""
        for chunk in response.iter_content(chunk_size=chunk_size):
            if stopped():
                return -1
            if not chunk:
                continue
            if pending or offset + len(chunk) > total:
                raise TransferError("下载数据超过预期长度")
            offset += len(chunk)
            if offset == total:
                pending = chunk
                continue
            output.write(chunk)
            now = monotonic()
            if now - last_update >= 0.1:
                progress({"Max": total, "Now": offset, "finish": 0})
                last_update = now
        if stopped():
            return -1
        if not pending:
            raise TransferError("连接提前结束")
        output.write(pending)
    return 0


def download_stream(urls, output_file, *, headers, proxies, auth, retries, chunk_size,
                    stopped, progress, log):
    path = Path(output_file)
    total = None
    for url in filter(None, urls):
        log("使用线路：" + url.split("?")[0])

        def fetch(byte_range, timeout):
            return closing(requests.get(
                url, headers={**headers, "range": byte_range, "accept-encoding": "identity"},
                stream=True, timeout=(5, timeout), proxies=proxies, auth=auth,
            ))

        probed = False
        for attempt in range(retries + 1):
            if stopped():
                return -1
            try:
                if not probed:
                    with fetch("bytes=0-0", 10) as response:
                        response.raise_for_status()
                        size = _size(response)
                    if total is not None and total != size:
                        log("备用线路文件大小不一致，跳过该线路")
                        break
                    total = size
                    probed = True
                if stopped():
                    return -1
                path.parent.mkdir(parents=True, exist_ok=True)
                offset = path.stat().st_size if path.exists() else 0
                if offset > total:
                    log("已有文件超过预期大小，已保留原文件")
                    return 1
                if offset < total:
                    with fetch(f"bytes={offset}-{total - 1}", 20) as response:
                        response.raise_for_status()
                        if _receive(response, path, offset, total, chunk_size, stopped, progress):
                            return -1
                if path.stat().st_size != total:
                    raise TransferError("写入文件大小不匹配")
                progress({"Max": total, "Now": total, "finish": 1})
                return 0
            except (requests.RequestException, ConnectionError, TimeoutError, TransferError) as error:
                log(f"线路第 {attempt + 1} 次请求失败：{error}")
            except OSError as error:
                log(f"文件读写失败：{error}")
                return 1
    return -1 if stopped() else 1
