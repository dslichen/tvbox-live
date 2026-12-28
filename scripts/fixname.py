#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""收尾处理：
1) 台名归一：CCTV-1综合 / CCTV-7国防军事 / CCTV-5体育 → CCTV-1 / CCTV-7 / CCTV-5（对上节目单 EPG 的 id）
2) 同名频道合并成一台，去掉 576i/1080p 之类的重复小号与 rtsp 线路
3) 央视/卫视频道：电信/联通线路打头，移动公网口（常播广告）排后，海外留 1 条兜底
"""
import json
import re
import socket
import sys
import time
import urllib.request
from urllib.parse import urlparse

SUF = (r"(综合|财经|综艺|中文国际|体育赛事|体育|电影|电视剧|纪录|科教|戏曲|"
       r"社会与法|新闻|少儿|音乐|奥林匹克|农业农村|国防军事)")
PAT = re.compile(r"^(CCTV-\d+\+?)\s*" + SUF + r"$")
JUNK = re.compile(r"(\d{3,4}[ip]$)|(\d{3,4}[ip]\s)")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0 Safari/537.36"


def norm(n):
    m = PAT.match(n)
    return m.group(1) if m else n


def probe_hosts(urls):
    """返回 (国内IP集合, 移动线路集合)：移动公网单播只会播广告，故排到后面"""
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
    cn, mob = set(), set()
    for i in range(0, len(ips), 100):
        try:
            req = urllib.request.Request(
                "http://ip-api.com/batch?fields=query,countryCode,isp,org",
                data=json.dumps(ips[i:i + 100]).encode(),
                headers={"Content-Type": "application/json", "User-Agent": UA})
            res = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
        except Exception:
            continue
        for it in res:
            q = it.get("query")
            if it.get("countryCode") == "CN":
                cn.update(hosts.get(q, []))
            txt = (it.get("isp") or "") + " " + (it.get("org") or "")
            if "Mobile" in txt or "移动" in txt:
                mob.update(hosts.get(q, []))
        time.sleep(1.6)
    return cn, mob


def parse(path):
    groups, cur = [], None
    try:
        f = open(path, encoding="utf-8")
    except OSError:
        return groups
    for line in f:
        line = line.strip()
        if not line:
            continue
        if "#genre#" in line:
            cur = {"name": line.split(",", 1)[0], "items": []}
            groups.append(cur)
        elif cur is not None and "," in line:
            n, u = line.split(",", 1)
            cur["items"].append((norm(n.strip()), u.strip()))
    f.close()
    return groups


def fix(path):
    groups = parse(path)
    if not groups:
        return
    cctv_urls = [u for g in groups if g["name"] in ("央视频道", "卫视频道") for _, u in g["items"]]
    cn, mob = probe_hosts(cctv_urls) if cctv_urls else (set(), set())

    out, seen = [], set()
    for g in groups:
        order, mp = [], {}
        for n, u in g["items"]:
            if (g["name"], n, u) in seen:
                continue
            seen.add((g["name"], n, u))
            if n not in mp:
                mp[n] = []
                order.append(n)
            mp[n].append(u)
        if not order:
            continue
        out.append(g["name"] + ",#genre#")
        for n in order:
            us = mp[n]
            us.sort(key=lambda x: 0 if "[" in x else 1)      # IPv6 优先
            if g["name"] in ("央视频道", "卫视频道"):
                clean = [x for x in us if "/SNM/" not in x and "ucdn.sd.chinamobile.com" not in x
                         and not x.lower().startswith(("rtsp://", "rtmp://", "rtp://"))]
                if clean:
                    us = clean
                if JUNK.search(n):
                    continue
                v6 = [x for x in us if "[" in x][:1]           # IPv6 留 1 条
                rest = [x for x in us if x not in v6]
                fixed = [x for x in rest if x in cn and x not in mob]   # 电信 / 联通 / 广电
                mv = [x for x in rest if x in mob]                      # 移动公网口：常播广告，排后
                out_cn = [x for x in rest if x not in cn]
                us = fixed[:3] + v6 + mv[:1] + out_cn[:1]
                if not us:
                    us = rest[:2]
            for u in us:
                out.append(n + "," + u)
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
    print("fixed %s -> %d 行，央视国内IP %d 条" % (path, len(out), len(cn)))


if __name__ == "__main__":
    for p in sys.argv[1:]:
        fix(p)
