#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""收尾处理：
1) 台名归一：CCTV-1综合 / CCTV-5体育 → CCTV-1 / CCTV-5（对上节目单 EPG 的 id）
2) 同名频道合并成一台，IPv6 线在前、IPv4 在后（换线即回退）
3) 央视频道瘦身：国内 IP 线路优先，海外中转线路每台最多留 1 条
"""
import json
import re
import socket
import sys
import time
import urllib.request
from urllib.parse import urlparse

SUF = (r"(综合|财经|综艺|中文国际|体育赛事|体育|电影|电视剧|纪录|科教|戏曲|"
       r"社会与法|新闻|少儿|音乐|奥林匹克|农业农村)")
PAT = re.compile(r"^(CCTV-\d+\+?)" + SUF + r"$")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0 Safari/537.36"


def norm(n):
    m = PAT.match(n)
    return m.group(1) if m else n


def is_cn_hosts(urls):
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
        try:
            req = urllib.request.Request(
                "http://ip-api.com/batch?fields=query,countryCode",
                data=json.dumps(ips[i:i + 100]).encode(),
                headers={"Content-Type": "application/json", "User-Agent": UA})
            res = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
        except Exception:
            continue
        for it in res:
            if it.get("countryCode") == "CN":
                cn.update(hosts.get(it.get("query"), []))
        time.sleep(1.6)
    return cn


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
    cn = is_cn_hosts(cctv_urls) if cctv_urls else set()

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
                v6 = [x for x in us if "[" in x][:1]          # IPv6 全家宽最快，留 1 条打头
                rest = [x for x in us if x not in v6]
                incn = [x for x in rest if x in cn]
                out_cn = [x for x in rest if x not in cn]
                us = v6 + incn[:3] + out_cn[:1]
            for u in us:
                out.append(n + "," + u)
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
    print("fixed %s -> %d 行，央视国内IP %d 条" % (path, len(out), len(cn)))


if __name__ == "__main__":
    for p in sys.argv[1:]:
        fix(p)
