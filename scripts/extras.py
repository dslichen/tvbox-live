#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运营商单播源（省级 IPTV）补充：
1) 抓取 imDazui 里的「山东联通/山东电信/山东移动/国内电视台」m3u，只留 http(s) 的 m3u8/ts 线路
2) 台名归一（CCTV1→CCTV-1），只取央视 + 卫视
3) 单独产出 output/live_isp.txt，并把线路插到 live_top.txt / live_mix_top.txt 对应频道的最前面
   移动魔百和 /SNM/ 这类需要授权的新路在公网只会播广告，一律丢弃
"""
import re
import sys
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0 Safari/537.36"
BASE = ("https://raw.githubusercontent.com/imDazui/Tvlist-awesome-m3u-m3u8/master/m3u/")
FILES = ["山东联通.m3u", "山东电信2025.m3u", "山东移动.m3u", "国内电视台202509.m3u"]

CCTV = re.compile(r"^CCTV-?\s?(\d{1,2})(\+)?$", re.I)


def norm(n):
    n = n.strip()
    n = re.sub(r"[\s\u3000]+", "", n)
    m = CCTV.match(n.replace("（", "(").replace("）", ")"))
    if m:
        return "CCTV-%d%s" % (int(m.group(1)), "+" if m.group(2) else "")
    return None  # 外地/外语台等，不要


def fetch(u):
    req = urllib.request.Request(u, headers={"User-Agent": UA})
    return urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")


def parse_m3u(text):
    """返回 [(台名, url)]，只收 http(s)"""
    out, name = [], None
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            name = line.split(",", 1)[-1].strip() if "," in line else ""
        elif line.startswith("#"):
            continue
        elif line.startswith("http") or line.startswith("rtmp"):
            if name and line.startswith("http"):
                # 移动魔百和的 /SNM/ 线路在公网访问只会播广告垫片，直接不要
                if "/SNM/" in line or "ucdn.sd.chinamobile.com" in line:
                    name = None
                    continue
                out.append((name, line))
            name = None
    return out


def collect():
    cctv, weishi, seen = {}, {}, set()
    for f in FILES:
        u = BASE + urllib.parse.quote(f)
        try:
            text = fetch(u)
        except Exception as e:
            print("跳过 %s：%s" % (f, e))
            continue
        got = 0
        for raw, url in parse_m3u(text):
            n = norm(raw)
            if not n:
                plain = re.sub(r"[\s\u3000]+", "", raw)
                if plain.endswith("卫视") and len(plain) <= 8:
                    n = plain
                else:
                    continue
            key = (n, url)
            if key in seen:
                continue
            seen.add(key)
            tgt = cctv if n.startswith("CCTV") else weishi
            lst = tgt.setdefault(n, [])
            if len(lst) < 4:
                lst.append(url)
                got += 1
        print("%s -> %d 条" % (f, got))
    return cctv, weishi


def write_isp(cctv, weishi, path):
    out = ["央视频道,#genre#"]
    for n in sorted(cctv, key=lambda s: (int(re.findall(r"\d+", s)[0]), len(s))):
        out += ["%s,%s" % (n, u) for u in cctv[n]]
    out.append("卫视频道,#genre#")
    for n in sorted(weishi):
        out += ["%s,%s" % (n, u) for u in weishi[n]]
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
    print("%s: 央视 %d 台 / 卫视 %d 台" % (path, len(cctv), len(weishi)))


def merge(path, cctv, weishi):
    """把运营商线路插到对应频道最前面；没有的台追加进组"""
    try:
        lines = [l.strip() for l in open(path, encoding="utf-8") if l.strip()]
    except OSError:
        return
    groups, cur = [], None
    for l in lines:
        if "#genre#" in l:
            cur = {"name": l.split(",")[0], "order": [], "mp": {}}
            groups.append(cur)
        elif cur is not None and "," in l:
            n, u = l.split(",", 1)
            if n not in cur["mp"]:
                cur["mp"][n] = []
                cur["order"].append(n)
            cur["mp"][n].append(u)
    cfg = {"央视频道": cctv, "卫视频道": weishi}
    for g in groups:
        add = cfg.get(g["name"])
        if not add:
            continue
        for n, urls in add.items():
            if n in g["mp"]:
                old = [x for x in g["mp"][n] if x not in urls]
                g["mp"][n] = urls + old
            else:
                g["mp"][n] = list(urls)
                g["order"].append(n)
    out = []
    for g in groups:
        out.append(g["name"] + ",#genre#")
        for n in g["order"]:
            for u in g["mp"][n]:
                out.append("%s,%s" % (n, u))
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
    print("合并运营商线路 -> %s (%d 行)" % (path, len(out)))


if __name__ == "__main__":
    cctv, weishi = collect()
    if not cctv:
        print("运营商源抓取失败，跳过")
        sys.exit(0)
    write_isp(cctv, weishi, "output/live_isp.txt")
    for p in sys.argv[1:]:
        merge(p, cctv, weishi)
