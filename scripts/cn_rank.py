#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按线路所在国家/地区重排：把中国大陆（其次港澳台）的线路排到前面。
海外的中转线路延迟高、国内经常打不开，排到最后只当备用。

在 rank.py 之后执行，直接就地改写 output/live.txt / live_top.txt / live_hd.txt。
"""

import os
import re
import json
import socket
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "output")
FILES = ["live.txt", "live_top.txt", "live_hd.txt"]

TIER = {"CN": 0, "HK": 1, "MO": 1, "TW": 1}
WORKERS = 40


def host_of(url):
    try:
        h = urlparse(url).hostname or ""
    except Exception:
        return ""
    return h


def resolve(host):
    """域名 -> IPv4（IPv6 字面量直接跳过）"""
    if not host or ":" in host:
        return None
    if re.match(r"^\d+\.\d+\.\d+\.\d+$", host):
        return host
    try:
        return socket.gethostbyname(host)
    except Exception:
        return None


def geo(ips):
    """ip -> countryCode"""
    import urllib.request as ur
    res = {}
    ips = list({i for i in ips if i})
    for i in range(0, len(ips), 100):
        chunk = ips[i:i + 100]
        try:
            req = ur.Request("http://ip-api.com/batch?fields=query,countryCode",
                             data=json.dumps(chunk).encode(),
                             headers={"Content-Type": "application/json"})
            for item in json.loads(ur.urlopen(req, timeout=25).read().decode()):
                res[item.get("query")] = item.get("countryCode") or ""
        except Exception:
            pass
    return res


def rewrite(path):
    if not os.path.exists(path):
        return 0, 0
    lines = [l.rstrip("\n") for l in open(path, encoding="utf-8") if l.strip()]
    blocks, cur = [], None
    for l in lines:
        if "#genre#" in l:
            blocks.append(("g", l))
            cur = None
            continue
        if "," not in l:
            blocks.append(("raw", l))
            cur = None
            continue
        name, url = l.split(",", 1)
        if cur is None or cur[0] != name:
            cur = (name, [])
            blocks.append(("c", cur))
        cur[1].append(url)

    urls = [u for b in blocks if b[0] == "c" for u in b[1][1]]
    hosts = sorted({host_of(u) for u in urls})
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        ipmap = dict(zip(hosts, ex.map(resolve, hosts)))
    countries = geo([v for v in ipmap.values() if v])

    def tier(u):
        c = countries.get(ipmap.get(host_of(u)) or "", "")
        return TIER.get(c, 2)

    moved = 0
    out = []
    for b in blocks:
        if b[0] != "c":
            out.append(b[1])
            continue
        name, us = b[1]
        s = sorted(us, key=tier)          # 稳定排序：同档内保持原顺序
        if s != us:
            moved += 1
        out.extend("%s,%s" % (name, u) for u in s)
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
    cn = sum(1 for u in urls if tier(u) == 0)
    return moved, cn


def main():
    total_cn = 0
    for f in FILES:
        moved, cn = rewrite(os.path.join(OUT, f))
        total_cn += cn
        print("%s: 调整顺序的频道 %d 个，国内IP线路 %d 条" % (f, moved, cn), flush=True)
    print("国内IP线路合计 %d 条" % total_cn, flush=True)


if __name__ == "__main__":
    main()
