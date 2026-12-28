#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
直播源二次加工：实测每条线路（能否播放 / 分辨率 / 下载速度），
按「国内 IP > 上游已测速 > 实测可用」分梯队排序，
并产出高清版、IPv6 版、以及「IPv6 优先 + IPv4 兜底」混合版。

输入 output/live.txt（由 build.py 生成），输出：
  output/live.txt          重排后的全量源
  output/live_top.txt      央视 + 卫视
  output/live_hd.txt       只保留 1080p 及以上画质的线路
  output/live_v6.txt       IPv6 线路全量（家里有 IPv6 才用）
  output/live_v6_top.txt   IPv6 线路（央视 + 卫视）
  output/live_mix.txt      IPv6 优先 + IPv4 兜底（推荐）
  output/live_mix_top.txt  同上，仅央视 + 卫视
  output/live.m3u          带 tvg-id / tvg-name / EPG，节目单能对上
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
TRUST_URL = os.getenv("TRUST_URL", "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/result.m3u")
EPG_URL = os.getenv("EPG_URL", "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/epg/epg.xml")

UNCHECK_SCHEMES = ("rtmp", "rtmps", "rtsp", "p3p", "udp", "rtp", "mms", "mmsh")
GROUP_ORDER = ["央视频道", "卫视频道", "地方频道", "港澳台", "体育", "少儿",
               "影视", "纪录片", "新闻", "音乐", "其他频道"]


def trusted_urls():
    """上游已测速的源（Guovin），这些线路优先排前面"""
    for u in [TRUST_URL,
              TRUST_URL.replace("raw.githubusercontent.com/Guovin/iptv-api/gd/",
                                "cdn.jsdelivr.net/gh/Guovin/iptv-api@gd/")]:
        try:
            _, _, data = http_get(u, 25)
            txt = data.decode("utf-8", "ignore")
            urls = set()
            for l in txt.splitlines():
                l = l.strip()
                if not l or l.startswith("#") or "://" not in l:
                    continue
                l = l.split(",")[-1].strip()
                urls.add(l)
                urls.add(l.split("?")[0])   # 忽略 token 类参数，兼容去重后的写法
            return urls
        except Exception:
            continue
    return set()


def cn_hosts(urls):
    """标出主机在国内（中国大陆 IP）的线路：这类线路对家里宽带通常最快"""
    hosts = {}
    for u in urls:
        h = urlparse(u).hostname
        if not h or ":" in h:
            continue
        try:
            ip = socket.getaddrinfo(h, None, socket.AF_INET)[0][4][0]
        except Exception:
            continue
        hosts.setdefault(ip, []).append(u)
    ips = sorted(hosts)
    cn = set()
    for i in range(0, len(ips), 100):
        chunk = ips[i:i + 100]
        try:
            req = Request("http://ip-api.com/batch?fields=query,countryCode",
                          data=json.dumps(chunk).encode(),
                          headers={"Content-Type": "application/json", "User-Agent": UA})
            with urlopen(req, timeout=20) as r:
                res = json.loads(r.read().decode())
        except Exception:
            continue
        for it in res:
            if it.get("countryCode") == "CN":
                for u in hosts.get(it.get("query"), []):
                    cn.add(u)
        time.sleep(1.6)
    return cn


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


def playlist_meta(playlist):
    """判断 m3u8 是直播还是“循环播放的点播/广告文件”
    返回 (总时长秒, 分片数, 是否疑似非直播)"""
    total, n = 0.0, 0
    for line in playlist.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF"):
            m = re.search(r"#EXTINF:\s*([\d.]+)", line)
            if m:
                total += float(m.group(1))
        elif line and not line.startswith("#"):
            n += 1
    up = playlist.upper()
    loop = ("#EXT-X-ENDLIST" in playlist) or ("PLAYLIST-TYPE:VOD" in up)
    return total, n, loop


def probe(url, tmo=None):
    """返回 (可播, kbps, 高度, 是否伪直播/循环点播)"""
    PT = tmo or PROBE_TIMEOUT
    scheme = urlparse(url).scheme.lower()
    if scheme in UNCHECK_SCHEMES:
        return True, 0, 0, False
    if scheme not in ("http", "https"):
        return False, 0, 0, False
    try:
        status, ctype, data = http_get(url, PT, 512 * 1024)
    except (URLError, HTTPError, socket.timeout, TimeoutError, OSError, ValueError):
        return False, 0, 0, False
    except Exception:
        return False, 0, 0, False
    if status not in (200, 206) or not data:
        return False, 0, 0, False

    if data.lstrip().startswith(b"#EXTM3U"):
        playlist = data.decode("utf-8", "ignore")
        height, variant = best_variant(playlist)
        target = playlist
        if not variant:
            _, _, loop = playlist_meta(playlist)
        else:
            loop = False
        if variant:
            try:
                st2, _, vd = http_get(urljoin(url, variant), PT)
                if st2 == 200 and vd:
                    target = vd.decode("utf-8", "ignore")
                    _, _, loop = playlist_meta(target)
            except Exception:
                pass
        seg = first_segment(target)
        if not seg:
            return True, 0, height, loop
        seg_url = urljoin(url if not variant else urljoin(url, variant), seg)
        try:
            t0 = time.time()
            st3, _, chunk = http_get(seg_url, SPEED_TIMEOUT, SAMPLE_BYTES)
            dt = max(time.time() - t0, 0.05)
            if st3 not in (200, 206) or not chunk:
                return False, 0, height, loop
            kbps = len(chunk) * 8 / dt / 1000
            if len(chunk) < 4096 and kbps < 50:
                return False, 0, height, loop
            return True, round(kbps, 1), height, loop
        except Exception:
            return False, 0, height, loop

    # 直连 ts / flv 等
    kbps = len(data) * 8 / PT / 1000
    return True, round(kbps, 1), 0, False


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


def is_v6(url):
    """IPv6 线路：运营商直连，速度快，但需要家里有 IPv6"""
    try:
        host = urlparse(url).hostname or ""
    except Exception:
        return False
    return ":" in host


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

    info = {}   # url -> (ok, kbps, height, loop)
    done = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(probe, u): u for _, u, _ in pairs}
        for f in as_completed(futs):
            done += 1
            try:
                info[futs[f]] = f.result()
            except Exception:
                info[futs[f]] = (False, 0, 0, False)
            if done % 200 == 0:
                ok = sum(1 for v in info.values() if v[0])
                log("  实测进度 %d/%d，可用 %d" % (done, len(pairs), ok))

    # 第二轮：第一轮失败的重试一次（超时放宽），减少“误杀”
    retry = [u for _, u, _ in pairs if not info.get(u, (False,))[0]]
    if retry:
        log("第二轮复测 %d 条..." % len(retry))
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            futs = {ex.submit(probe, u, PROBE_TIMEOUT * 1.6): u for u in retry}
            for f in as_completed(futs):
                try:
                    r = f.result()
                except Exception:
                    continue
                if r[0]:
                    info[futs[f]] = r

    trust = trusted_urls()
    log("上游已测速线路 %d 条" % len(trust))
    cn = cn_hosts([u for _, u, _ in pairs if not is_v6(u)])
    log("国内 IP 线路 %d 条（家里直连最快，排最前）" % len(cn))

    # 组装：伪直播/循环广告文件剔除；按 国内 IP > 上游测速 > 实测可用 分梯队
    JUNK_NAME = ("测试", "试看", "广告", "推广", "demo", "test", "促销", "福利")
    per = {}
    ok_total = 0
    loop_total = 0
    for n, u, g in pairs:
        ok, kbps, h = info.get(u, (False, 0, 0))[:3]
        loop = info.get(u, (False, 0, 0, False))[3]
        if loop:
            loop_total += 1
            continue
        if any(k in n.lower() for k in JUNK_NAME):
            continue
        hh = max(h, name_height(n), url_height(u))
        d = per.setdefault(n, {"group": g, "good": [], "bad": [], "v6": []})
        if is_v6(u):
            # IPv6 线路无法在海外探测，单独归档，不影响 IPv4 清单
            d["v6"].append((u, hh, kbps))
            continue
        base = u.split("?")[0]
        if (u in cn) or (base in cn):
            # 国内 IP：家里直连最快，第一梯队（能连通更好）
            d["good"].append((u, hh, kbps, 0 if ok else 2))
            ok_total += 1
        elif (u in trust) or (base in trust):
            d["good"].append((u, hh, kbps, 1))
            ok_total += 1
        elif ok:
            d["good"].append((u, hh, kbps, 2))
            ok_total += 1
        else:
            d["bad"].append((u, hh, kbps))

    chan, chan6 = {}, {}
    for n, d in per.items():
        def score(x):
            return (-x[1], -x[2])

        def gscore(x):
            return (x[3], -x[1], -x[2])

        good = sorted(d["good"], key=gscore)[:MAX_PER_CHANNEL]
        # 一条都没通的，留 2 条原线路兜底（优先国内 IP）
        spare = [] if good else sorted(
            d["bad"], key=lambda x: (0 if x[0].split("?")[0] in cn else 1, -x[1], -x[2]))[:2]
        urls = [(u, h, k) for u, h, k, _ in good] + spare
        if urls:
            chan[n] = {"group": d["group"], "urls": urls}
        v6 = sorted(d["v6"], key=score)[:MAX_PER_CHANNEL]
        if v6:
            chan6[n] = {"group": d["group"], "urls": v6}

    log("可用线路 %d 条，剔除伪直播/循环文件 %d 条，共 %d 个频道"
        % (ok_total, loop_total, len(chan)))

    seen = {}
    for i, (n, u, g) in enumerate(pairs):
        seen.setdefault(n, i)

    def build_groups(table):
        og = {}
        for n, d in table.items():
            og.setdefault(d["group"], []).append(n)
        for g in og:
            og[g].sort(key=lambda n: seen.get(n, 9999))
        names = [g["name"] for g in groups]
        for g in og:
            if g not in names:
                names.append(g)
        return og, names

    def make_pack(table):
        og, names = build_groups(table)

        def ordered_groups():
            seq = []
            for x in GROUP_ORDER + names:
                if x in og and x not in seq:
                    seq.append(x)
            return seq

        def pack(only=None, min_height=0):
            res = []
            for gname in ordered_groups():
                if only and gname not in only:
                    continue
                items = []
                for n in og[gname]:
                    urls, seenu = [], set()
                    for u, h, _ in table[n]["urls"]:
                        if h >= min_height and u not in seenu:
                            seenu.add(u)
                            urls.append(u)
                    if urls:
                        items.append((n, urls))
                if items:
                    res.append({"name": gname, "items": items})
            return res

        return pack

    pack = make_pack(chan)

    full = pack()
    write_txt(os.path.join(OUT, "live.txt"), full)
    write_txt(os.path.join(OUT, "live_top.txt"), pack(only={"央视频道", "卫视频道"}))
    hd = pack(min_height=1080)
    write_txt(os.path.join(OUT, "live_hd.txt"), hd)

    # IPv6 版（运营商直连，家里有 IPv6 才用）
    pack6 = make_pack(chan6)
    write_txt(os.path.join(OUT, "live_v6.txt"), pack6())
    write_txt(os.path.join(OUT, "live_v6_top.txt"), pack6(only={"央视频道", "卫视频道"}))

    # 混合版：每台先放 IPv6，后面接 IPv4 备用；播不动就按菜单键换下一条
    chanmix = {}
    for n in list(chan6.keys()) + [x for x in chan if x not in chan6]:
        grp = (chan6.get(n) or chan.get(n))["group"]
        v6u = list(chan6.get(n, {}).get("urls", []))[:3]
        v4u = list(chan.get(n, {}).get("urls", []))[:3]
        if v6u or v4u:
            chanmix[n] = {"group": grp, "urls": v6u + v4u}
    packm = make_pack(chanmix)
    write_txt(os.path.join(OUT, "live_mix.txt"), packm())
    write_txt(os.path.join(OUT, "live_mix_top.txt"), packm(only={"央视频道", "卫视频道"}))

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
    log("完成：%d 个频道 / %d 条线路；高清 %d 个；IPv6 %d 个；混合 %d 个"
        % (len(chan), n_url, hd_chan, len(chan6), len(chanmix)))

    stats = {
        "channels": len(chan),
        "urls": n_url,
        "hd_channels": hd_chan,
        "loop_dropped": loop_total,
        "v6_channels": len(chan6),
        "cn_lines": len(cn),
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