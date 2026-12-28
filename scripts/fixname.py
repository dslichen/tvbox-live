#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 IPv6 源里的台名（CCTV-1综合 / CCTV-5体育 …）统一成 CCTV-1 / CCTV-5，
并把同名频道合并成一台：IPv6 线路排前面、IPv4 线路跟在后面（换线即回退）。"""
import re
import sys

SUF = (r"(综合|财经|综艺|中文国际|体育赛事|体育|电影|电视剧|纪录|科教|戏曲|"
       r"社会与法|新闻|少儿|音乐|奥林匹克|农业农村)")
PAT = re.compile(r"^(CCTV-\d+\+?)" + SUF + r"$")


def norm(n):
    m = PAT.match(n)
    return m.group(1) if m else n


def fix(path):
    groups, cur = [], None
    try:
        f = open(path, encoding="utf-8")
    except OSError:
        return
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
            us.sort(key=lambda x: 0 if "[" in x else 1)   # IPv6 优先
            for u in us:
                out.append(n + "," + u)
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
    print("fixed %s -> %d 行" % (path, len(out)))


if __name__ == "__main__":
    for p in sys.argv[1:]:
        fix(p)
