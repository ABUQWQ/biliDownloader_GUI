import os, sys, re, json
from pathlib import Path
from threading import Event, Lock
from PySide6.QtCore import QThread, Signal

# 共享VIP Cookie预留（不使用请注释）
# import requests
# import req_encrypt as request

# 不使用共享VIP Cookie（不使用请取消注释）
import requests as request
from BiliWorker.media import mux, partial_path
from BiliWorker.transfer import download_stream

from BiliWorker.api_adapter import (
    DownloadError,
    MediaInfo,
    RequestOptions,
    get_media_info,
    get_stream_options,
    legacy_detail,
    parse_source,
)


############################################################################################
# biliDownloader下载主工作线程
class biliWorker(QThread):
    # 信息槽发射
    business_info = Signal(str)
    vq_list = Signal(str)
    aq_list = Signal(str)
    media_list = Signal(list)
    progr_bar = Signal(dict)
    is_finished = Signal(int)
    interact_info = Signal(dict)

    # 初始化
    def __init__(self, args, model=0):
        super(biliWorker, self).__init__()
        self.run_model = model
        self.haveINFO = False
        self._cancelled = Event()
        self._paused = Event()
        self._control_lock = Lock()
        self._merging = False
        self.pauseprocess = False
        self.merge_process = None
        self.killprocess = False
        self.index_url = args["Address"]
        self.d_list = args["DownList"]
        self.VQuality = args["VideoQuality"]
        self.AQuality = args["AudioQuality"]
        self.output = args["Output"]
        self.synthesis = args["sym"]
        self.systemd = args["sys"]
        self.re_playinfo = 'window.__playinfo__=([\s\S]*?)</script>'
        self.re_INITIAL_STATE = 'window.__INITIAL_STATE__=([\s\S]*?);\(function'
        self.vname_expression = '<title(.*?)</title>'
        self.chunk_size = args["chunk_size"]
        self.set_err = args["dl_err"]
        self.index_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/72.0.3626.121 Safari/537.36"
        }
        self.second_headers = {
            "accept": "*/*",
            "Connection": "keep-alive",
            "accept-encoding": "identity",
            "accept-language": "zh-CN,zh;q=0.9",
            "origin": "https://www.bilibili.com",
            "sec-fetch-site": "cross-site",
            "sec-fetch-mode": "cors",
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/72.0.3626.121 Safari/537.36"
        }
        if args["useCookie"]:
            self.index_headers["cookie"] = args["cookie"]
            self.second_headers["cookie"] = args["cookie"]
        else:
            self.index_headers["cookie"] = ""
            self.second_headers["cookie"] = ""
        # 使用代理
        self.Proxy = None
        if args["useProxy"]:
            self.Proxy = args["Proxy"]
        # 代理验证
        self.ProxyAuth = None
        if args["ProxyAuth"]["inuse"]:
            from requests.auth import HTTPProxyAuth
            self.ProxyAuth = HTTPProxyAuth(args['ProxyAuth']['usr'], args['ProxyAuth']['pwd'])
        proxy_auth = None
        if args["ProxyAuth"]["inuse"]:
            proxy_auth = (args['ProxyAuth']['usr'], args['ProxyAuth']['pwd'])
        self.api_options = RequestOptions(
            cookie=args["cookie"] if args["useCookie"] else "",
            proxy=self.Proxy,
            proxy_auth=proxy_auth,
            timeout=10,
        )
        self.current_media = None

    @property
    def pauseprocess(self):
        return self._paused.is_set()

    @pauseprocess.setter
    def pauseprocess(self, value):
        self._paused.set() if value else self._paused.clear()

    @property
    def killprocess(self):
        return self._cancelled.is_set()

    @killprocess.setter
    def killprocess(self, value):
        self._cancelled.set() if value else self._cancelled.clear()


    # 运行模式设置函数
    def model_set(self, innum):
        self.run_model = innum

    # 结束进程函数
    def close_process(self):
        with self._control_lock:
            if self.killprocess:
                return
            self.killprocess = True
            self.pauseprocess = False
        self.business_info.emit("正在结束下载进程......")

    # 暂停下载进程函数
    def pause(self):
        with self._control_lock:
            if self.killprocess:
                return False
            merging = self._merging or self.merge_process is not None
            if not merging:
                self.pauseprocess = True
        if merging:
            self.business_info.emit("视频正在合成，只能终止不能暂停")
            return False
        self.business_info.emit("下载已暂停")

    # 恢复下载进程函数
    def resume(self):
        with self._control_lock:
            if self.killprocess:
                return
            self.pauseprocess = False
        self.business_info.emit("下载已恢复")

    # File name conflict replace
    def name_replace(self, name):
        vn = name.replace(' ', '_').replace('\\', '').replace('/', '')
        vn = vn.replace('*', '').replace(':', '').replace('?', '').replace('<', '')
        vn = vn.replace('>', '').replace('\"', '').replace('|', '').replace('\x08', '')
        return vn

    # Change /SS movie address
    def ssADDRCheck(self, inurl):
        # checking1:番剧首页视频地址检查； checking2:番剧单个视频地址检查
        checking1 = re.findall('/play/ss', inurl.split("?")[0], re.S)
        checking2 = re.findall('/play/ep', inurl.split("?")[0], re.S)
        try:
            if checking1 != []:
                res = request.get(
                    inurl,
                    headers=self.index_headers,
                    stream=False,
                    timeout=10,
                    proxies=self.Proxy,
                    auth=self.ProxyAuth
                )
                dec = res.content.decode('utf-8')
                INITIAL_STATE = re.findall(self.re_INITIAL_STATE, dec, re.S)
                temp = json.loads(INITIAL_STATE[0])
                self.index_url = temp["mediaInfo"]["episodes"][0]["link"]
                return 1, temp["mediaInfo"]["episodes"][0]["link"]
            elif checking2 != []:
                return 1, inurl
            else:
                return 0, inurl
        except Exception as e:
            print("[EXCEPTION]BiliWorker.main.biliWorker.ssADDRCheck:", e)
            return 0, inurl

    # Searching Key Word
    def search_preinfo(self, index_url):
        try:
            if self._stopped():
                return 0, "", "", {}
            source = parse_source(index_url, self.api_options)
            if self._stopped():
                return 0, "", "", {}
            media = get_media_info(source, self.api_options)
            if self._stopped():
                return 0, "", "", {}
            streams = get_stream_options(media, self.api_options)
            self.current_media = media
            title, duration, download_data = legacy_detail(media, streams)
            selected = next((page for page in media.pages if page.cid == media.cid), None)
            if selected and selected.title and selected.title != title:
                title = "{}_[{}]".format(title, selected.title)
            return 1, self.name_replace(title), duration, download_data
        except Exception as e:
            print("[EXCEPTION]BiliWorker.main.biliWorker.search_preinfo:", e)
            self.business_info.emit("获取视频信息失败：{}".format(e))
            return 0, "", "", {}

    def tmp_dffss(self, re_GET):
        temp_v = {}
        for i in range(len(re_GET["data"]["accept_quality"])):
            temp_v[str(re_GET["data"]["accept_quality"][i])] = str(re_GET["data"]["accept_description"][i])
        # List Video Download Quality
        down_dic = {"video": {}, "audio": {}}
        i = 0
        # Get Video identity information and Initial SegmentBase.
        for dic in re_GET["data"]["dash"]["video"]:
            if str(dic["id"]) in temp_v:
                qc = temp_v[str(dic["id"])]
                down_dic["video"][i] = [qc, [dic["baseUrl"]], 'bytes=' + dic["SegmentBase"]["Initialization"]]
                if dic.get('backupUrl') is list:
                    for a in range(len(dic["backupUrl"])):
                        down_dic["video"][i][1].append(dic["backupUrl"][a])
                i += 1
            else:
                continue
        # List Audio Stream
        # 获取杜比音轨
        i = 0
        try:
            for dic in re_GET["data"]["dash"]["dolby"]['audio']:
                au_stream ="杜比音轨 " + dic["codecs"] + "  音频带宽：" + str(dic["bandwidth"])
                t = [au_stream, [dic["base_url"]], 'bytes=' + dic["segment_base"]["initialization"]]
                down_dic["audio"][i] = t
                if dic.get('backupUrl') is list:
                    for a in range(len(dic["backup_url"])):
                        down_dic["audio"][i][1].append(dic["backupUrl"][a])
                i += 1
        except:
            pass
        # Hi-Res音轨
        try:
            # for dicc in re_GET["data"]["dash"]['flac']['audio']:
            dic = re_GET["data"]["dash"]['flac']['audio']
            au_stream ="Hi-Res " + dic["codecs"] + "  音频带宽：" + str(dic["bandwidth"])
            down_dic["audio"][i] = [au_stream, [dic["base_url"]], 'bytes=' + dic["segment_base"]["initialization"]]
            if dic.get('backupUrl') is list:
                for a in range(len(dic["backup_url"])):
                    down_dic["audio"][i][1].append(dic["backupUrl"][a])
            i += 1
        except:
            pass
        # 普通音轨
        if type(re_GET["data"]["dash"]["audio"]) is list:
            for dic in re_GET["data"]["dash"]["audio"]:
                au_stream = "普通音轨 " + dic["codecs"] + "  音频带宽：" + str(dic["bandwidth"])
                down_dic["audio"][i] = [au_stream, [dic["baseUrl"]],
                                        'bytes=' + dic["SegmentBase"]["Initialization"]]
                if dic.get('backupUrl') is list:
                    for a in range(len(dic["backupUrl"])):
                        down_dic["audio"][i][1].append(dic["backupUrl"][a])
                i += 1
        elif i == 0:
            # 若不存在音轨，则虚拟一个空音轨下载地址
            print("[INFO]BiliWorker.main.biliWorker.tmp_dffss: This media disable Sounds Track.")
            au_stream = "无音轨"
            down_dic["audio"][0] = [au_stream, [], '']
        else:
            pass

        # Get Video Length
        length = re_GET["data"]["dash"]["duration"]
        return length, down_dic

    # Search the list of Video download address.
    def search_videoList(self, index_url):
        try:
            if self._stopped():
                return 0, {}
            source = parse_source(index_url, self.api_options)
            if self._stopped():
                return 0, {}
            media = get_media_info(source, self.api_options)
            self.current_media = media
            current_page = next((page.index for page in media.pages if page.cid == media.cid), 1)
            if media.is_bangumi:
                pages = [
                    {
                        "link": page.url,
                        "share_copy": page.title,
                        "cid": page.cid,
                        "ep_id": page.episode_id,
                    }
                    for page in media.pages
                ]
                return 2, {"bvid": source.identifier, "p": current_page, "pages": pages}
            pages = [
                {"page": page.index, "part": page.title, "cid": page.cid}
                for page in media.pages
            ]
            return 1, {"bvid": media.bvid or media.avid, "p": current_page, "pages": pages}
        except Exception as e:
            print("[EXCEPTION]BiliWorker.main.biliWorker.search_videoList:", e)
            return 0, {}

    # Show preDownload Detail
    def show_preDetail(self):
        # flag,video_name,length,down_dic,init_list = self.search_preinfo()
        temp = self.search_preinfo(self.index_url)
        preList = self.search_videoList(self.index_url)
        self.business_info.emit('--------------------我是分割线--------------------')
        try:
            if temp[0] and preList[0] != 0:
                if preList[0] == 1:
                    # Show video pages
                    # self.business_info.emit("We Get!")
                    self.business_info.emit('当前需要下载的BV号为：{}'.format(preList[1]["bvid"]))
                    self.business_info.emit('当前BV包含视频数量为{}个'.format(len(preList[1]["pages"])))
                    for sp in preList[1]["pages"]:
                        form_str = "{}-->{}".format(sp["page"], sp["part"])
                        if sp["page"] == preList[1]["p"]:
                            self.media_list.emit([1, form_str])
                        else:
                            self.media_list.emit([0, form_str])
                elif preList[0] == 2:
                    # Show media pages
                    self.business_info.emit('当前需要下载的媒体号为：{}'.format(preList[1]["bvid"]))
                    self.business_info.emit('当前媒体包含视频数量为{}个'.format(len(preList[1]["pages"])))
                    # self.business_info.emit('-----------具体分P视频名称与下载号-----------')
                    i = 0
                    for sp in preList[1]["pages"]:
                        i += 1
                        form_str = "{}-->{}".format(i, sp["share_copy"])
                        if i == preList[1]["p"]:
                            self.media_list.emit([1, form_str])
                        else:
                            self.media_list.emit([0, form_str])
                self.business_info.emit('--------------------我是分割线--------------------')
                # Show Video Download Detail
                self.business_info.emit('当前下载视频名称：{}'.format(temp[1]))
                self.business_info.emit('当前下载视频长度： {} 秒'.format(temp[2]))
                # print('当前可下载视频流：')
                for i in range(len(temp[3]["video"])):
                    # print("{}-->视频画质：{}".format(i, temp[3]["video"][i][0]))
                    self.vq_list.emit("{}.{}".format(i + 1, temp[3]["video"][i][0]))
                for i in range(len(temp[3]["audio"])):
                    # print("{}-->音频编码：{}".format(i, temp[3]["audio"][i][0]))
                    self.aq_list.emit("{}.{}".format(i + 1, temp[3]["audio"][i][0]))
                return 1
            else:
                return 0
        except Exception as e:
            print("[EXCEPTION]BiliWorker.main.biliWorker.show_preDetail:", e)
            return 0

    def _stopped(self):
        while self.pauseprocess and not self._cancelled.wait(0.1):
            pass
        return self.killprocess

    def d_processor(self, url_list, output_dir, output_file, dest):
        result = download_stream(
            url_list, output_file, headers=self.second_headers, proxies=self.Proxy, auth=self.ProxyAuth,
            retries=self.set_err, chunk_size=self.chunk_size, stopped=self._stopped,
            progress=self.progr_bar.emit, log=self.business_info.emit,
        )
        if result == 0:
            self.business_info.emit(f"{dest}成功！")
        return result

    # # 线程部署 -> List
    # def make_Thread_list(self, url: str, thread_num: int, byte_weight: int, tmp_dir) -> list:
    #     thread_list = []
    #     st_byte = -1
    #     for i in range(thread_num):
    #         # 确定线程下载范围
    #         st_byte += 1
    #         ed_byte = int(byte_weight/thread_num) * (i+1)
    #         if i == (thread_num - 1):
    #             ed_byte = byte_weight
    #         range_tuple = (st_byte, ed_byte)
    #         # 新建线程类
    #         t = DLThread(url, range_tuple, tmp_dir+'/{}.tmp'.format(i), self.second_headers, self.Proxy)
    #         tmp = []
    #         tmp.append(i)
    #         tmp.append(t)
    #         thread_list.append(tmp)
    #         st_byte = ed_byte
    #     return thread_list
    #
    #
    # # Download Stream function (NEW)
    # def d_processor(self, url_list, output_dir, output_file, dest):
    #     for line in url_list:
    #         self.business_info.emit('使用线路：{}'.format(line.split("?")[0]))
    #         try:
    #             # video stream length sniffing
    #             video_bytes = request.get(line, headers=self.second_headers, stream=False, timeout=(5, 10),
    #                                       proxies=self.Proxy)
    #             vc_range = video_bytes.headers['Content-Range'].split('/')[1]
    #             self.business_info.emit("获取{}流范围为：{}".format(dest, vc_range))
    #             self.business_info.emit(
    #                 '{}  文件大小：{} MB'.format(dest, round(float(vc_range) / self.chunk_size / 1024), 4))
    #             # 开始线程分配与文件夹制作
    #             thread_num = 4
    #             tmp_dir = output_dir + '/tmp_{}'.format(int(time.time()*1000))
    #             if not os.path.exists(tmp_dir):
    #                 os.makedirs(tmp_dir)
    #             thread_queue = self.make_Thread_list(line, thread_num, int(vc_range), tmp_dir)
    #             # Get the full video stream
    #             proc = {"Max": int(vc_range), "Now": 0, "finish": 0}
    #             err = 0
    #             self.business_info.emit("下载线程数：{}".format(thread_num))
    #             # 激活线程
    #             for t in thread_queue:
    #                 t[1].start()
    #             # 下载线程遍历监视代码
    #             while(err <= 3):
    #                 # 暂停下载
    #                 if self.pauseprocess:
    #                     for th in thread_queue:
    #                         th[1].pause()
    #                     while self.pauseprocess:
    #                         sleep(1.5)
    #                         if self.killprocess:
    #                             for th in thread_queue:
    #                                 th[1].stop()
    #                             return -1
    #                 # 停止下载
    #                 if self.killprocess:
    #                     for th in thread_queue:
    #                         th[1].stop()
    #                     return -1
    #                 # 获取总状态
    #                 progress = 0
    #                 finished_thread = 0
    #                 for th in thread_queue:
    #                     status = th[1].get_status()
    #                     if status['status'] == 3:
    #                         err += 1
    #                         th[1].start()
    #                     if status['now'] >= status['end']:
    #                         finished_thread += 1
    #                     progress += status['progress']
    #                 proc['Now'] = progress
    #                 self.progr_bar.emit(proc)
    #                 sleep(0.5)
    #                 if finished_thread == thread_num:
    #                     break
    #             if err > 3:
    #                 for th in thread_queue:
    #                     th[1].stop()
    #                 # 删除临时文件与文件夹
    #                 for i in os.listdir(tmp_dir):
    #                     os.remove(tmp_dir + '/{}'.format(i))
    #                 os.remove(tmp_dir)
    #                 raise Exception('线路出错，切换线路。')
    #             # 进行文件拼接
    #             self.business_info.emit("正在进行文件拼接.....")
    #             if os.path.isfile(output_file):
    #                 os.remove(output_file)
    #             with open(output_file, 'ab') as f:
    #                 for p in thread_queue:
    #                     with open(tmp_dir+'/{}.tmp'.format(p[0]), 'rb') as bf:
    #                         f.write(bf.read())
    #             # 删除临时文件与文件夹
    #             for i in os.listdir(tmp_dir):
    #                 os.remove(tmp_dir + '/{}'.format(i))
    #             os.remove(tmp_dir)
    #             # 结束下载进程
    #             proc["finish"] = 1
    #             self.progr_bar.emit(proc)
    #             self.business_info.emit("{}成功！".format(dest))
    #             return 0
    #         except Exception as e:
    #             print(e)
    #             self.business_info.emit("{}出错：{}".format(dest, e))
    #             if os.path.exists(output_file):
    #                 os.remove(output_file)
    #     return 1

    def _set_merge_process(self, process):
        with self._control_lock:
            self.merge_process = process

    def _begin_merge(self):
        while not self._stopped():
            with self._control_lock:
                if self.killprocess:
                    return False
                if not self.pauseprocess:
                    self._merging = True
                    return True
        return False

    def _fetch_track(self, target, media_id, stream, label):
        if not stream or not any(stream[1]):
            raise DownloadError(f"{label}流不可用")
        partial = partial_path(target, media_id, stream)
        result = self.d_processor(stream[1], str(target.parent), str(partial), label)
        if result:
            raise DownloadError(f"{label}失败")
        return partial

    def _download_video(self, directory, name, media_id, streams, duration, interactive=False):
        target = directory / (name + ".mp4")
        if target.exists():
            if not target.is_file() or not target.stat().st_size:
                raise DownloadError(f"输出位置已被占用：{target}")
            return False
        video = streams["video"].get(self.VQuality) or streams["video"].get(0)
        audio = streams["audio"].get(self.AQuality) or streams["audio"].get(0)
        video_target = directory / (name + "_video.m4s")
        audio_target = directory / (name + "_audio.m4s")
        video_part = self._fetch_track(video_target, media_id, video, "下载视频")
        if self._stopped():
            return False
        audio_part = None
        if audio and audio[1]:
            audio_part = self._fetch_track(audio_target, media_id, audio, "下载音频")
        if self._stopped():
            return False
        if self.synthesis and audio_part:
            executable = Path(sys.argv[0]).resolve().with_name("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
            if not self._begin_merge():
                return False
            try:
                self.business_info.emit("正在启动 FFmpeg......")
                mux(executable, video_part, audio_part, target, duration, self._cancelled.is_set,
                    self.progr_bar.emit, self._set_merge_process)
            finally:
                with self._control_lock:
                    self._merging = False
            if self.killprocess:
                return False
            self.business_info.emit("视频合并完成！")
            for part in (video_part, audio_part):
                try:
                    part.unlink()
                except OSError as error:
                    self.business_info.emit(f"合成已完成，临时文件清理失败：{error}")
        else:
            self._save_track(video_part, target if self.synthesis or interactive else video_target)
            if audio_part:
                self._save_track(audio_part, audio_target)
        return True

    def _save_track(self, partial, target):
        if target.exists():
            target = target.with_name(f"{target.stem}_{partial.stem.split('.')[-1]}{target.suffix}")
            if target.exists():
                raise FileExistsError(target)
            self.business_info.emit(f"保留已有文件，另存至 {target}")
        partial.rename(target)

    def _run_batch(self, items, download):
        succeeded = skipped = 0
        failures = []
        try:
            for label, item in items:
                if self._stopped():
                    break
                try:
                    saved = download(item)
                    if self.killprocess:
                        break
                    if saved:
                        succeeded += 1
                    else:
                        skipped += 1
                        self.business_info.emit(f"{label} 已存在，跳过")
                except Exception as error:
                    if self.killprocess:
                        break
                    failures.append(f"{label}：{error}")
                    self.business_info.emit(f"下载失败，{failures[-1]}")
        except Exception as error:
            if not self.killprocess:
                failures.append(f"任务列表：{error}")
        finally:
            status = "下载已终止" if self.killprocess else "下载结束"
            summary = f"{status}，成功 {succeeded}，跳过 {skipped}，失败 {len(failures)}"
            self.business_info.emit("\n".join([summary, *failures]))
        return not self.killprocess and not failures

    def Download_single(self, index):
        found, name, duration, streams = self.search_preinfo(index)
        if not found:
            raise DownloadError("获取视频信息失败")
        self.second_headers["referer"] = index
        return self._download_video(Path(self.output), name, self.current_media.cid, streams, duration)

    def Download_List(self):
        kind, info = self.search_videoList(self.index_url)
        if not kind:
            raise DownloadError("未找到视频列表信息")
        pages = info["pages"]
        selected = range(1, len(pages) + 1) if self.d_list[0] == 0 else self.d_list
        base = self.index_url.split("?")[0]

        def download(index):
            if type(index) is not int or not 1 <= index <= len(pages):
                raise DownloadError(f"无效的分集序号：{index}")
            page = pages[index - 1]
            url = (f"{base}?p={page['page']}" if kind == 1 else
                   page["link"] or f"https://www.bilibili.com/bangumi/play/ep{page['ep_id']}")
            return self.Download_single(url)

        return self._run_batch(((f"第 {index} 项", index) for index in selected), download)

    ###################################################################
    # 交互进程初始数据获取函数
    def interact_preinfo(self):
        self.now_interact = {"cid": "", "bvid": "", "session": "", "graph_version": "", "node_id": "", "vname": ""}
        t1 = self.Get_Init_Info(self.index_url)
        if self._stopped():
            return 1, {}, {}
        self.index_headers['referer'] = self.index_url
        self.second_headers = self.index_headers
        t2 = self.isInteract()
        if t1[0] or t2[0]:
            return 1, {}, {}
        return 0, self.now_interact

    # 设置预下载信息
    def Set_Structure(self, now_interact, iv_structure):
        self.now_interact = now_interact
        self.iv_structure = iv_structure

    # Interactive video initial information
    def Get_Init_Info(self, url):
        try:
            if self._stopped():
                return 1, "节点探查已取消"
            source = parse_source(url, self.api_options)
            if self._stopped():
                return 1, "节点探查已取消"
            media = get_media_info(source, self.api_options)
            if media.is_bangumi or not media.bvid or not media.cid:
                raise DownloadError("交互视频只支持普通 BV 视频")
            self.now_interact["session"] = ""
            self.now_interact["bvid"] = media.bvid
            self.now_interact["cid"] = str(media.cid)
            self.now_interact["vname"] = self.name_replace(media.title)
            return 0, ""
        except Exception as e:
            return 1, str(e)

    # Judge the interactive video.
    def isInteract(self):
        if self._stopped():
            return 1, "节点探查已取消"
        make_API = "https://api.bilibili.com/x/player/v2"
        param = {
            'cid': self.now_interact["cid"],
            'bvid': self.now_interact["bvid"],
        }
        try:
            res = request.get(
                make_API,
                headers=self.index_headers,
                params=param,
                timeout=10,
                proxies=self.Proxy,
                auth=self.ProxyAuth
            )
            des = json.loads(res.content.decode('utf-8'))
            if "interaction" not in des["data"]:
                raise Exception("非交互视频")
            self.now_interact["graph_version"] = str(des["data"]["interaction"]["graph_version"])
            return 0, ""
        except Exception as e:
            return 1, str(e)

    # Get interactive video download URL and Dict
    def down_list_make(self, cid_num):
        try:
            if self._stopped():
                return False, "下载已取消"
            media = MediaInfo(
                source=parse_source(self.index_url, self.api_options),
                title=self.now_interact.get("vname", "交互视频"),
                duration=0,
                bvid=self.now_interact["bvid"],
                cid=int(cid_num),
            )
            streams = get_stream_options(media, self.api_options)
            return True, streams.duration, {"video": streams.video, "audio": streams.audio}
        except Exception as e:
            return False, str(e)

    def _selected_nodes(self, tree):
        stack = [(Path(self.output), name, node) for name, node in reversed(tree.items())]
        while stack and not self.killprocess:
            parent, name, node = stack.pop()
            directory = parent / self.name_replace(name)
            if node.get("isChoose"):
                yield name, (directory, node)
            for child, data in reversed(node.get("choices", {}).items()):
                stack.append((directory, child, data))

    def _download_node(self, item):
        directory, node = item
        result = self.down_list_make(node["cid"])
        if not result[0]:
            raise DownloadError(f"获取节点地址失败：{result[1]}")
        return self._download_video(directory, directory.name, node["cid"], result[2], result[1], interactive=True)

    ###################################################################
    # 音频进程
    def search_AUPreinfo(self, au_url):
        # check1:音乐歌单页面检测；check2:单个音乐页面检测
        check1 = re.findall(r'/audio/am(\d+)', au_url, re.S)
        check2 = re.findall(r'/audio/au(\d+)', au_url, re.S)
        if check1:
            # print(check1[0])
            temps = self.AuList_Maker(check1[0], 2)
            if temps[0]:
                # print(json.dumps(temps[1]))
                return 1, temps[1]
            else:
                return 0, "Audio List Get Error."
        elif check2:
            # print(check2[0])
            temps = self.AuList_Maker(check2[0], 1)
            if temps[0]:
                # print(json.dumps(temps[1]))
                return 2, temps[1]
            else:
                return 0, "Audio Single Get Error."
        else:
            print("[INFO]BiliWorker.main.biliWorker.search_AUPreinfo: Is NOT Music.")
            return 0, {}

    def AuList_Maker(self, sid, modeNUM):
        list_dict = {"audio": [], "total": 0}
        if self._stopped():
            return 0, "下载已取消"
        if modeNUM == 1:
            try:
                makeURL = "https://www.bilibili.com/audio/music-service-c/web/song/info?sid=" + sid
                res = request.get(
                    makeURL,
                    headers=self.index_headers,
                    stream=False,
                    timeout=10,
                    proxies=self.Proxy,
                    auth=self.ProxyAuth
                )
                des = res.content.decode('utf-8')
                auinfo = json.loads(des)["data"]
                temp = {
                    "title": auinfo["title"] + "_" + auinfo["author"],
                    "sid": sid, "cover": auinfo["cover"],
                    "duration": auinfo["duration"],
                    "lyric": auinfo["lyric"]
                }
                list_dict["audio"].append(temp)
                list_dict["total"] = 1
            except Exception as e:
                print("[EXCEPTION]BiliWorker.main.biliWorker.search_AUPreinfo:", e)
                return 0, "AuList_Maker_Single:{}".format(e)
            return 1, list_dict
        elif modeNUM == 2:
            try:
                pn = 1
                while True:
                    if self._stopped():
                        return 0, "下载已取消"
                    makeURL = "https://www.bilibili.com/audio/music-service-c/web/song/of-menu?sid=" + sid + "&pn=" + str(
                        pn) + "&ps=30"
                    res = request.get(
                        makeURL,
                        headers=self.index_headers,
                        stream=False,
                        timeout=10,
                        proxies=self.Proxy,
                        auth=self.ProxyAuth
                    )
                    des = res.content.decode('utf-8')
                    mu_dic = json.loads(des)["data"]
                    for sp in mu_dic["data"]:
                        # print(sp)
                        temp = {
                            "title": sp["title"] + "_" + sp["author"],
                            "sid": str(sp["id"]), "cover": sp["cover"],
                            "duration": sp["duration"], "lyric": sp["lyric"]
                        }
                        list_dict["audio"].append(temp)
                        list_dict["total"] += 1
                    if pn >= mu_dic["pageCount"]:
                        break
                    else:
                        pn += 1
                        continue
            except Exception as e:
                print("[EXCEPTION]BiliWorker.main.biliWorker.AuList_Maker:", e)
                return 0, "AuList_Maker_List:{}".format(e)
            return 1, list_dict
        else:
            return 0, "ModeNum Error."

    # 显示音频信息
    @property
    def Audio_Show(self):
        au_dic = self.search_AUPreinfo(self.index_url)
        if au_dic[0] == 0:
            print("[INFO]BiliWorker.main.biliWorker.Audio_Show:", au_dic[1])
            return 0
        if au_dic[0] == 1:
            self.business_info.emit('当前歌单包含音乐数量为{}个'.format(au_dic[1]["total"]))
        elif au_dic[0] == 2:
            self.business_info.emit('当前下载歌曲名称为：{}'.format(au_dic[1]["audio"][0]["title"]))
            self.business_info.emit('歌曲长度为：{}'.format(au_dic[1]["audio"][0]["duration"]))
        else:
            return 0
        i = 0
        for sp in au_dic[1]["audio"]:
            i += 1
            form_make = "{}-->{}".format(i, sp["title"])
            self.media_list.emit([0, form_make])
        self.vq_list.emit("无")
        self.aq_list.emit("最高音质")
        return 1

    # 获取单个音频下载地址
    def Audio_getDownloadList(self, sid):
        if self._stopped():
            raise DownloadError("下载已取消")
        make_url = "https://www.bilibili.com/audio/music-service-c/web/url?sid=" + sid
        res = request.get(
            make_url,
            headers=self.index_headers,
            stream=False,
            timeout=10,
            proxies=self.Proxy,
            auth=self.ProxyAuth
        )
        des = res.content.decode('utf-8')
        au_list = json.loads(des)["data"]["cdns"]
        return au_list

    # 附带资源下载
    def simple_downloader(self, url, output_dir, output_file):
        try:
            res = request.get(
                url,
                headers=self.index_headers,
                timeout=10,
                proxies=self.Proxy,
                auth=self.ProxyAuth
            )
            file = res.content
            if not os.path.exists(output_dir):
                os.makedirs(output_dir)
            with open(output_file, 'wb') as f:
                f.write(file)
        except Exception as e:
            print("[EXCEPTION]BiliWorker.main.biliWorker.simple_downloader: Simple Download Failed -> ", e)
            self.business_info.emit("附带下载失败：{}".format(url))

    def _download_song(self, song):
        name = self.name_replace(song["title"])
        directory = Path(self.output) / name
        target = directory / (name + ".mp3")
        urls = self.Audio_getDownloadList(song["sid"])
        partial = self._fetch_track(target, song["sid"], ("音乐", urls, ""), "下载音乐")
        if self._stopped():
            return False
        self._save_track(partial, target)
        for key, suffix in (("cover", "_封面.jpg"), ("lyric", "_歌词.lrc")):
            if song.get(key) and not self._stopped():
                self.simple_downloader(song[key], str(directory), str(directory / (name + suffix)))
        return True

    def audio_downloader(self):
        self.second_headers.update({"referer": "https://www.bilibili.com/",
                                    "sec-fetch-dest": "audio", "sec-fetch-mode": "no-cors"})
        found, info = self.search_AUPreinfo(self.index_url)
        if not found:
            raise DownloadError("获取音乐前置信息出错")
        def download(index):
            if type(index) is not int or not 1 <= index <= len(info["audio"]):
                raise DownloadError(f"无效的歌曲序号：{index}")
            return self._download_song(info["audio"][index - 1])

        return self._run_batch(((f"歌曲 {index}", index) for index in self.d_list), download)

    ###################################################################
    # 运行线程
    def run(self):
        result = 0 if self.run_model == 0 else 3 if self.run_model == 3 else 2
        try:
            if self._stopped():
                return
            if self.run_model == 0:
                self.interact_info.emit({"state": 0})
                detail = self.interact_preinfo()
                if self._stopped():
                    return
                found = self.show_preDetail()
                if self._stopped():
                    return
                if found == 1:
                    if detail[0] == 0:
                        self.interact_info.emit({"state": 1, "data": detail[1]})
                    result = 1
                elif self.Audio_Show:
                    result = 4
            elif self.run_model in (1, 3, 4):
                if self.run_model == 3:
                    self.second_headers["referer"] = self.index_url
                    self._run_batch(self._selected_nodes(self.iv_structure), self._download_node)
                elif not self.d_list:
                    self.business_info.emit("请先选择下载项")
                elif self.run_model == 1:
                    self.Download_List()
                else:
                    self.audio_downloader()
        except Exception as error:
            if not self.killprocess:
                message = f"任务失败：{error}"
                if self.run_model in (1, 3, 4):
                    message = f"下载结束，成功 0，跳过 0，失败 1\n{message}"
                self.business_info.emit(message)
        finally:
            self.progr_bar.emit({"finish": 1})
            self.is_finished.emit(result)

#
# # 下载线程类
# class DLThread(QThread):
#     # 初始化
#     def __init__(self, url_str: str, byte_range: tuple, tmp_dir: str, header_dict: dict, proxy_dict: dict):
#         super(DLThread, self).__init__()
#         assert len(byte_range) == 2
#         self.url = url_str
#         self.tmpf_dir = tmp_dir
#         self.st_byte = byte_range[0]
#         self.now_byte = byte_range[0]
#         self.ed_byte = byte_range[1]
#         self.header = header_dict
#         self.Proxy = proxy_dict
#         self.chunk_size = 1024
#         self.err = 0
#         # 线程状态status：0为正常下载，1为暂停下载，2为停止下载，3为下载出错
#         self.status = 0
#
#     # 获取线程状态
#     def get_status(self):
#         feedback = {}
#         feedback['status'] = self.status
#         feedback['start'] = self.st_byte
#         feedback['end'] = self.ed_byte
#         feedback['now'] = self.now_byte
#         feedback['progress'] = self.now_byte - self.st_byte
#         feedback['err'] = self.err
#         return feedback
#
#     def pause(self):
#         if self.status == 0:
#             self.status = 1
#
#     def stop(self):
#         self.status = 2
#
#     def resume(self):
#         if self.status == 1:
#             self.status = 0
#
#     def run(self) -> None:
#         while (self.err <= 3):
#             try:
#                 self.header['range'] = 'bytes=' + str(self.st_byte) + '-' + str(self.ed_byte)
#                 m4sv_bytes = request.get(self.url, headers=self.header, stream=True, timeout=10, proxies=self.Proxy)
#                 # if not os.path.exists(output_dir):
#                 #     os.makedirs(output_dir)
#                 with open(self.tmpf_dir, 'wb') as f:
#                     for chunks in m4sv_bytes.iter_content(chunk_size=self.chunk_size):
#                         # 暂停事件函数
#                         while self.status == 1:
#                             sleep(1)
#                             if (self.status == 2) or (self.status == 3):
#                                 return None
#                             else:
#                                 continue
#                         if chunks:
#                             f.write(chunks)
#                             self.now_byte += self.chunk_size
#                             # self.progr_bar.emit(proc)
#                         if self.status == 2:
#                             m4sv_bytes.close()
#                             return None
#                 if self.now_byte >= self.ed_byte:
#                     m4sv_bytes.close()
#                     break
#                 else:
#                     print("线程范围：{}-{} -> 服务器断开连接，重新连接下载端口....".format(self.st_byte, self.ed_byte))
#             except Exception as e:
#                 if re.findall('10054', str(e), re.S) == []:
#                     self.err += 1
#                 print(e, self.err)
#         if self.err > 3:
#             self.status = 3
#             # raise Exception('线路出错，切换线路。')
#
