#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自家 IPTV 源（联通/电信机顶盒 + udpxy 转单播）接入：
读 data/local.m3u，产出你自己的专属清单：
  output/live_local.txt          只用自家线路（最稳，无广告无卡顿）
  output/live_localmix_top.txt   央视+卫视：自家线路在前，公共源兜底
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "output")
SRC = os.path.join(ROOT, "data", "local.m3u")

SUF = (r"(综合|财经|综艺|中文国际|体育赛事|体育|电影|电视剧|纪录|科教|戏曲|"
       r"社会与法|新闻|少儿|音乐|奥林匹克|农业农村|高清|超清|4K|HD|超高清)")
PAT = re.compile(r"^(CCTV-\d+\+?|CCTV\d+\+?)" + SUF + r"$")


def norm(name):
    name = re.sub(r"\s*\[[^\]]*\]\s*", "", name).strip()
    m = re.match(r"^(CCTV)[- ]?(\d+\+?)", name)
    if m:
        return "CCTV-%s" % m.group(2)
    m = PAT.match(name)
    if m:
        return m.group(1) if m.group(1).startswith("CCTV-") else m.group(1).replace("CCTV", "CCTV-")
    return name


def group_of(name):
    if name.startswith("CCTV") or "CGTN" in name or "中国教育" in name:
        return "央视频道"
    if name.endswith("卫视"):
        return "卫视频道"
    if any(k in name for k in ("体育", "足球", "篮球", "赛事")):
        return "体育"
    if any(k in name for k in ("少儿", "卡通", "动漫")):
        return "少儿"
    if any(k in name for k in ("影视", "电影", "剧场", "电视剧")):
        return "影视"
    if any(k in name for k in ("新闻", "财经", "纪录", "音乐", "戏曲")):
        return "新闻"
    return "地方频道"


GROUP_ORDER = ["央视频道", "卫视频道", "地方频道", "体育", "少儿", "影视", "新闻"]


def parse_m3u(path):
    items, cur = [], ""
    for line in open(path, encoding="utf-8", errors="ignore"):
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            cur = line.rsplit(",", 1)[-1].strip()
        elif line.startswith("#"):
            continue
        elif "://" in line:
            items.append((norm(cur or "未命名"), line))
            cur = ""
    return items


def write_grouped(path, items):
    groups = {g: [] for g in GROUP_ORDER}
    seen = set()
    for n, u in items:
        if (n, u) in seen:
            continue
        seen.add((n, u))
        groups.setdefault(group_of(n), []).append((n, u))
    out = []
    for g in GROUP_ORDER + sorted(k for k in groups if k not in GROUP_ORDER):
        rows = groups.get(g) or []
        if not rows:
            continue
        out.append("%s,#genre#" % g)
        for n, u in rows:
            out.append("%s,%s" % (n, u))
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
    return out


def main():
    if not os.path.exists(SRC):
        print("没有 data/local.m3u，跳过自家源")
        return
    items = parse_m3u(SRC)
    print("自家源线路 %d 条" % len(items))
    if not items:
        return
    write_grouped(os.path.join(OUT, "live_local.txt"), items)

    local = [x for x in items if group_of(x[0]) in ("央视频道", "卫视频道")]
    pub = []
    p = os.path.join(OUT, "live_top.txt")
    if os.path.exists(p):
        cur = ""
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            if "#genre#" in line:
                cur = line.split(",", 1)[0]
            elif "," in line and cur in ("央视频道", "卫视频道"):
                n, u = line.split(",", 1)
                pub.append((n.strip(), u.strip()))
    have = {n for n, _ in local}
    merged = local + [x for x in pub if x[0] not in have][:200]
    write_grouped(os.path.join(OUT, "live_localmix_top.txt"), merged)
    print("完成：live_local.txt / live_localmix_top.txt")


if __name__ == "__main__":
    main()
