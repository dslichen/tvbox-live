#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把央视 + 主要卫视的线路统一换成「广电银河 GITV 公网 CDN」的干净直播流。

背景：
  各省级 IPTV 的单播地址（/tsfile/、/SNM/、chinamobile、otttv 这类）
  只对本运营商自己的宽带放真画面，别家宽带（例如联通）打开时服务器
  回的是广告垫片 —— 这就是「点开是广告」的根因。

  本脚本把这些频道的第一条线路固定为 GITV 公网 CDN（带
  #EXT-X-PROGRAM-DATE-TIME、10 秒切片、约 3Mbps 高清、全国可播、无广告），
  并剔除其余 ISP 单播广告线路，只保留少量域名型公网线路做备用。

用法： python scripts/gitv.py 文件1 文件2 ...
"""

import re
import sys

CDN = "http://shangyan-livod-cdn.cmsrict.com/gitv_live/{tag}/{tag}.m3u8"

# 卫视中文名 -> CDN 标签
SAT = {
    "山东卫视": "SHANDONG",
    "湖南卫视": "HUNAN",
    "浙江卫视": "ZHEJIANG",
    "北京卫视": "BEIJING",
    "江苏卫视": "JIANGSU",
    "安徽卫视": "ANHUI",
    "河南卫视": "HENAN",
    "河北卫视": "HEBEI",
    "广东卫视": "GUANGDONG",
    "深圳卫视": "SHENZHEN",
    "天津卫视": "TIANJIN",
    "重庆卫视": "CHONGQING",
    "四川卫视": "SICHUAN",
    "湖北卫视": "HUBEI",
    "江西卫视": "JIANGXI",
    "辽宁卫视": "LIAONING",
    "黑龙江卫视": "HEILONGJIANG",
    "吉林卫视": "JILIN",
    "山西卫视": "SHANXI",
    "甘肃卫视": "GANSU",
    "云南卫视": "YUNNAN",
    "贵州卫视": "GUIZHOU",
    "广西卫视": "GUANGXI",
    "海南卫视": "HAINAN",
}

# GITV CDN 实际有流的央视号（5+、16、4K 当前为空列表，跳过）
CCTV_OK = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 17}

# 移动魔百和授权口（公网只能出广告），所有频道一律剔除
SNM_BAD = re.compile(r"/SNM/|ucdn\.sd\.chinamobile")

# ISP 单播（异网=广告垫片）特征
ISP_BAD = re.compile(
    r"/tsfile/|/SNM/|chinamobile|ucdn\.sd|otttv|rtp/|rtsp://|igmp|/hls/\d+/index\.m3u8|"
    r":9901/|:8009/|:8089/|:6610/|PLTV/",
    re.I,
)


# CCTV 后面只允许出现这些中文后缀，才算「同一个台」
CCTV_SUF = {
    "综合", "财经", "综艺", "中文国际", "体育", "电影", "电视剧", "纪录",
    "科教", "戏曲", "社会与法", "新闻", "少儿", "音乐", "农业农村", "国防军事",
}


def cdn_url(name):
    """按频道名返回 CDN 地址；不在覆盖范围内返回 None"""
    n = name.strip()
    m = re.match(r"^CCTV[-\s]?(\d{1,2})(?![\d+])\s*(\S*)$", n)
    if m:
        num = int(m.group(1))
        suf = m.group(2).strip()
        if num not in CCTV_OK:
            return None
        # CCTV-4 Asia / CCTV-4欧洲 / CCTV-5+ 这类不是本体频道，不能套用
        if suf and suf not in CCTV_SUF:
            return None
        return CDN.format(tag="G_CCTV-%d-HQ" % num)
    if n in SAT:
        return CDN.format(tag="G_%s-HQ" % SAT[n])


def is_domain_host(url):
    host = re.sub(r"^\w+://", "", url).split("/")[0].split("?")[0]
    host = host.rsplit(":", 1)[0].strip("[]")
    return bool(re.search(r"[a-zA-Z]", host)) and not host.startswith("www.")


def process(path):
    with open(path, encoding="utf-8", errors="ignore") as f:
        lines = [l.rstrip("\n") for l in f if l.strip()]

    out = []
    run = []  # 连续同频道的 (name, url)

    def flush():
        if not run:
            return
        name = run[0][0]
        url = cdn_url(name)
        if not url:
            for n, u in run:
                out.append("%s,%s" % (n, u))
            run.clear()
            return
        out.append("%s,%s" % (name, url))
        keep = 0
        for n, u in run:
            if u == url or ISP_BAD.search(u) or not is_domain_host(u):
                continue
            if keep >= 2:
                break
            out.append("%s,%s" % (name, u))
            keep += 1
        run.clear()

    for l in lines:
        if "#genre#" in l or "," not in l:
            flush()
            out.append(l)
            continue
        n, u = l.split(",", 1)
        # 移动魔百和授权口：公网一律广告，任何频道都不要
        if SNM_BAD.search(u):
            continue
        if run and run[0][0].strip() != n.strip():
            flush()
        run.append((n, u))
    flush()

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    print("%-32s -> %d 行" % (path, len(out)))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    for p in sys.argv[1:]:
        try:
            process(p)
        except FileNotFoundError:
            print("跳过（不存在）:", p)
