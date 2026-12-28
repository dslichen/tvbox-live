#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给央视频道加「中文台名」（CCTV-1 → CCTV-1 综合），并让节目单仍然匹配：
1) txt 清单里的台名改写为「CCTV-1 综合」
2) live.m3u 只改显示名，tvg-id/tvg-name 保持 CCTV-1（播放器靠它找节目单）
3) 在 output/epg.xml 里为「CCTV-1 综合」这类名字补一份同名台与节目，保证节目预告不丢
"""
import re
import sys

RENAME = {
    "CCTV-1": "综合", "CCTV-2": "财经", "CCTV-3": "综艺", "CCTV-4": "中文国际",
    "CCTV-5": "体育", "CCTV-5+": "体育赛事", "CCTV-6": "电影", "CCTV-7": "国防军事",
    "CCTV-8": "电视剧", "CCTV-9": "纪录", "CCTV-10": "科教", "CCTV-11": "戏曲",
    "CCTV-12": "社会与法", "CCTV-13": "新闻", "CCTV-14": "少儿", "CCTV-15": "音乐",
    "CCTV-16": "奥林匹克", "CCTV-17": "农业农村",
}
NICE = {k: "%s %s" % (k, v) for k, v in RENAME.items()}


def fix_txt(path):
    try:
        lines = open(path, encoding="utf-8").read().split("\n")
    except OSError:
        return
    out = []
    for l in lines:
        if l and "#genre#" not in l and "," in l:
            n, u = l.split(",", 1)
            n = NICE.get(n.strip(), n.strip())
            l = n + "," + u
        out.append(l)
    open(path, "w", encoding="utf-8").write("\n".join(out))
    print("台名已加中文：%s" % path)


def fix_m3u(path):
    try:
        lines = open(path, encoding="utf-8").read().split("\n")
    except OSError:
        return
    out = []
    for l in lines:
        if l.startswith("#EXTINF") and "," in l:
            head, disp = l.rsplit(",", 1)
            disp = disp.strip()
            if disp in NICE:
                l = head + "," + NICE[disp]
        out.append(l)
    open(path, "w", encoding="utf-8").write("\n".join(out))
    print("m3u 显示名已加中文：%s" % path)


def fix_epg(path):
    try:
        xml = open(path, encoding="utf-8").read()
    except OSError:
        print("没有 %s，跳过节目单别名" % path)
        return
    alias_ch, alias_pg = [], []
    for bare, nice in NICE.items():
        if 'id="%s"' % nice in xml:
            continue
        m = re.search(r'<channel id="%s">.*?</channel>' % re.escape(bare), xml, re.S)
        if not m:
            continue
        alias_ch.append(m.group(0).replace('id="%s"' % bare, 'id="%s"' % nice, 1)
                        .replace(">%s<" % bare, ">%s<" % nice))
        for pm in re.finditer(r'<programme [^>]*channel="%s"[^>]*>.*?</programme>' % re.escape(bare),
                              xml, re.S):
            alias_pg.append(pm.group(0).replace('channel="%s"' % bare, 'channel="%s"' % nice, 1))
    if not alias_ch:
        print("节目单无需补别名")
        return
    xml = xml.replace("</tv>", "\n".join(alias_ch + alias_pg) + "\n</tv>")
    open(path, "w", encoding="utf-8").write(xml)
    print("节目单已补 %d 个中文台别名 / %d 条节目 -> %s" % (len(alias_ch), len(alias_pg), path))


if __name__ == "__main__":
    for p in sys.argv[1:]:
        fix_txt(p)
    fix_m3u("output/live.m3u")
    fix_epg("output/epg.xml")
