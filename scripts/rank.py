#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
直播源二次加工：实测每条线路（能否播放 / 分辨率 / 下载速度），
按「画质优先、速度次之」排序，并额外产出高清版与带 tvg-id 的 m3u。

输入 output/live.txt（由 build.py 生成），输出：
  output/live.txt       重排后的全量源
  output/live_top.txt   央视 + 卫视（画质/速度最好的线路排在前面）
  output/live_hd.txt    只保留 1080p 及以上画质的线路
  output/live.m3u       带 tvg-id / tvg-name / EPG，节目单能对上
"""

import os
import re
import time
import json
import socket
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse, urljoin
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "output")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

PROBE_TIMEOUT = float(os.getenv("PROBE_TIMEOUT", "6"))
SPEED_TIMEOUT = float(os.getenv("SPEED_TIMEOUT", "8"))
WORKERS = int(os.getenv("PROBE_WORKERS", "60"))
MAX_PER_CHANNEL = int(os.getenv("MAX_PER_CHANNEL", "3"))
SAMPLE_BYTES = int(os.getenv("SAMPLE_BYTES", str(400 * 1024)))
EPG_URL = os.getenv("EPG_URL", "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/epg/epg.xml")

UNCHECK_SCHEMES = ("rtmp", "rtmps", "rtsp", "p3p", "udp", "rtp", "mms", "mmsh")
GROUP_ORDER = ["央视频道", "卫视频道", "地方频道", "港澳台", "体育", "少儿",
               "影视", "纪录片", "新闻", "音乐", "其他频道"]


def log(m):
    print(m, flush=True)


def http_get(url, timeout, limit=None):
    req = Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urlopen(req, timeout=timeout) as r:
        return r.status, (r.headers.get("Content-Type") or ""), r.read(limit) if limit else r.read()


def first_segment(playlist):
    """从 m3u8 里取第一条分片地址"""
    for line in playlist.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        return line
    return ""


def best_variant(playlist):
    """master playlist -> (最高分辨率高度, 对应的变体地址)"""
    height, uri = 0, ""
    lines = [l.strip() for l in playlist.splitlines()]
    for i, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF"):
            continue
        m = re.search(r"RESOLUTION=\d+x(\d+)", line)
        h = int(m.group(1)) if m else 0
        for nxt in lines[i + 1:]:
            if nxt and not nxt.startswith("#"):
                if h > height:
                    height, uri = h, nxt
                break
    return height, uri


def probe(url):
    """返回 (可播, kbps, 高度)"""
    scheme = urlparse(url).scheme.lower()
    if scheme in UNCHECK_SCHEMES:
        return True, 0, 0
    if scheme not in ("http", "https"):
        return False, 0, 0
    try:
        status, ctype, data = http_get(url, PROBE_TIMEOUT, 512 * 1024)
    except (URLError, HTTPError, socket.timeout, TimeoutError, OSError, ValueError):
        return False, 0, 0
    except Exception:
        return False, 0, 0
    if status not in (200, 206) or not data:
        return False, 0, 0

    if data.lstrip().startswith(b"#EXTM3U"):
        playlist = data.decode("utf-8", "ignore")
        height, variant = best_variant(playlist)
        target = playlist
        if variant:
            try:
                st2, _, vd = http_get(urljoin(url, variant), PROBE_TIMEOUT)
                if st2 == 200 and vd:
                    target = vd.decode("utf-8", "ignore")
            except Exception:
                pass
        seg = first_segment(target)
        if not seg:
            return True, 0, height
        seg_url = urljoin(url if not variant else urljoin(url, variant), seg)
        try:
            t0 = time.time()
            st3, _, chunk = http_get(seg_url, SPEED_TIMEOUT, SAMPLE_BYTES)
            dt = max(time.time() - t0, 0.05)
            if st3 not in (200, 206) or not chunk:
                return False, 0, height
            kbps = len(chunk) * 8 / dt / 1000
            if len(chunk) < 4096 and kbps < 50:
                return False, 0, height
            return True, round(kbps, 1), height
        except Exception:
            return False, 0, height

    # 直连 ts / flv 等
    kbps = len(data) * 8 / PROBE_TIMEOUT / 1000
    return True, round(kbps, 1), 0


NAME_QUALITY = [("8K", 4320), ("4K", 2160), ("2160", 2160), ("1080", 1080),
                ("900", 900), ("超清", 1080), ("高清", 1080), ("720", 720), ("标清", 576)]

URL_QUALITY = [(r"4k|2160", 2160), (r"1080|fhd", 1080), (r"hd", 1080),
               (r"900", 900), (r"720", 720), (r"sd", 576)]


def url_height(url):
    """从地址里嗅探画质线索，如 cctv1hd / 1080p / 4k"""
    low = url.lower()
    for pat, h in URL_QUALITY:
        if re.search(pat, low):
            return h
    return 0


def name_height(name):
    for kw, h in NAME_QUALITY:
        if kw in name:
            return h
    return 0


def load(path):
    groups, cur = [], None
    if not os.path.exists(path):
        return groups
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        if "#genre#" in line:
            cur = {"name": line.split(",", 1)[0].strip(), "items": []}
            groups.append(cur)
        elif cur is not None and "," in line:
            n, u = line.split(",", 1)
            cur["items"].append((n.strip(), u.strip(), cur["name"]))
    return groups


def write_txt(path, groups):
    out = []
    for g in groups:
        if not g["items"]:
            continue
        out.append("%s,#genre#" % g["name"])
        for n, urls in g["items"]:
            if isinstance(urls, str):
                urls = [urls]
            for u in urls:
                out.append("%s,%s" % (n, u))
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")


def main():
    src = os.path.join(OUT, "live.txt")
    groups = load(src)
    if not groups:
        log("没有可加工的 live.txt，跳过")
        return

    pairs = [(n, u, g["name"]) for g in groups for (n, u, _) in g["items"]]
    log("待实测线路 %d 条" % len(pairs))

    info = {}   # url -> (ok, kbps, height)
    done = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(probe, u): u for _, u, _ in pairs}
        for f in as_completed(futs):
            done += 1
            try:
                info[futs[f]] = f.result()
            except Exception:
                info[futs[f]] = (False, 0, 0)
            if done % 200 == 0:
                ok = sum(1 for v in info.values() if v[0])
                log("  实测进度 %d/%d，可用 %d" % (done, len(pairs), ok))

    # 组装：可用的排前面，实测失败的只留 1~2 条做兜底，避免整台消失
    per = {}
    ok_total = 0
    for n, u, g in pairs:
        ok, kbps, h = info.get(u, (False, 0, 0))
        hh = max(h, name_height(n), url_height(u))
        d = per.setdefault(n, {"group": g, "ok": [], "bad": []})
        if ok:
            d["ok"].append((u, hh, kbps))
            ok_total += 1
        else:
            d["bad"].append((u, hh, kbps))

    chan = {}
    for n, d in per.items():
        good = sorted(d["ok"], key=lambda x: (-x[1], -x[2]))[:MAX_PER_CHANNEL]
        # 有实测可用的就只用可用的；一个都没测通的，留 2 条原线路兜底
        spare = [] if good else sorted(d["bad"], key=lambda x: -x[1])[:2]
        urls = good + spare
        if urls:
            chan[n] = {"group": d["group"], "urls": urls}

    log("实测可用线路 %d 条，保留兜底线路后共 %d 个频道" % (ok_total, len(chan)))

    order = {}
    for i, g in enumerate(groups):
        order.setdefault(g["name"], i)

    out_groups = {}
    for n, d in chan.items():
        out_groups.setdefault(d["group"], []).append(n)
    seen = {}
    for i, (n, u, g) in enumerate(pairs):
        seen.setdefault(n, i)
    for g in out_groups:
        out_groups[g].sort(key=lambda n: seen.get(n, 9999))
    gnames = [g["name"] for g in groups]
    for g in out_groups:
        if g not in gnames:
            gnames.append(g)

    def ordered_groups():
        seq = []
        for x in GROUP_ORDER + gnames:
            if x in out_groups and x not in seq:
                seq.append(x)
        return seq

    def pack(only=None, min_height=0):
        res = []
        for gname in ordered_groups():
            if only and gname not in only:
                continue
            items = []
            for n in out_groups[gname]:
                urls, seenu = [], set()
                for u, h, _ in chan[n]["urls"]:
                    if h >= min_height and u not in seenu:
                        seenu.add(u)
                        urls.append(u)
                if urls:
                    items.append((n, urls))
            if items:
                res.append({"name": gname, "items": items})
        return res

    full = pack()
    write_txt(os.path.join(OUT, "live.txt"), full)
    write_txt(os.path.join(OUT, "live_top.txt"), pack(only={"央视频道", "卫视频道"}))
    hd = pack(min_height=1080)
    write_txt(os.path.join(OUT, "live_hd.txt"), hd)

    # m3u：tvg-id 用频道名，Guovin 的 EPG id 就是“CCTV-1 / 湖南卫视”这种写法
    m3u = ['#EXTM3U x-tvg-url="%s"' % EPG_URL]
    for g in full:
        for n, urls in g["items"]:
            for i, u in enumerate(urls):
                label = n if i == 0 else "%s·%d" % (n, i + 1)
                m3u.append('#EXTINF:-1 tvg-id="%s" tvg-name="%s" group-title="%s",%s'
                           % (n, n, g["name"], label))
                m3u.append(u)
    open(os.path.join(OUT, "live.m3u"), "w", encoding="utf-8").write("\n".join(m3u) + "\n")

    n_url = sum(len(x[1]) for g in full for x in g["items"])
    hd_chan = sum(len(g["items"]) for g in hd)
    log("完成：%d 个频道 / %d 条线路；高清(1080p+)频道 %d 个" % (len(chan), n_url, hd_chan))

    stats = {
        "channels": len(chan),
        "urls": n_url,
        "hd_channels": hd_chan,
        "groups": {g["name"]: len(g["items"]) for g in full},
        "quality": {
            "4K": sum(1 for d in chan.values() for x in d["urls"] if x[1] >= 2000),
            "1080p": sum(1 for d in chan.values() for x in d["urls"] if 900 <= x[1] < 2000),
            "720p及以下": sum(1 for d in chan.values() for x in d["urls"] if x[1] < 900),
        },
    }
    old = {}
    p = os.path.join(OUT, "stats.json")
    if os.path.exists(p):
        try:
            old = json.load(open(p, encoding="utf-8"))
        except Exception:
            old = {}
    old.update(stats)
    json.dump(old, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()