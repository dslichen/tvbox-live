#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TVBox 直播源自动采集 / 校验 / 生成脚本

流程：读取 sources.txt 里的公开源 -> 抓取 -> 解析(m3u / txt) -> 频道名归一化
     -> 去重 -> (可选)连通性校验 -> 按分组输出 TVBox 可用的 txt 与 m3u

只依赖 Python 标准库，GitHub Actions 上无需 pip 安装任何东西。
"""

import os
import re
import sys
import time
import gzip
import json
import socket
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse, unquote
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "output")
SRC_FILE = os.path.join(ROOT, "sources.txt")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# ---------------- 可调参数 ----------------
INCLUDE_IPV6 = os.getenv("INCLUDE_IPV6", "0") == "1"   # 是否保留 IPv6 源
MAX_PER_CHANNEL = int(os.getenv("MAX_PER_CHANNEL", "4"))  # 每个频道最多保留几条线路
CHECK_TIMEOUT = float(os.getenv("CHECK_TIMEOUT", "6"))
CHECK_WORKERS = int(os.getenv("CHECK_WORKERS", "80"))
FETCH_TIMEOUT = float(os.getenv("FETCH_TIMEOUT", "40"))
FALLBACK_MIN = int(os.getenv("FALLBACK_MIN", "60"))    # 校验通过数低于此值时回退
EPG_URL = os.getenv("EPG_URL", "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/epg/epg.xml")  # 节目单，可留空

UNCHECK_SCHEMES = ("rtmp", "rtmps", "rtsp", "p3p", "udp", "rtp", "mms", "mmsh")

# 名称里要清掉的冗余词
NOISE = [
    "超高清", "高清", "超清", "蓝光", "标清", "原画", "4K", "8K", "1080P", "720P",
    "IPV6", "IPv6", "ipv6", "HD", "FHD", "UHD", "SD", "HEVC", "H265",
    "「移动」", "「电信」", "「联通」", "「咪咕」", "移动版", "电信版", "联通版",
    "备用", "备用线路", "线路", "直播", "直播源",
]
NOISE_RE = re.compile("|".join(re.escape(x) for x in sorted(NOISE, key=len, reverse=True)), re.I)
PAREN_RE = re.compile(r"[\(\)\[\]【】（）]")

CCTV_RE = re.compile(r"^(CCTV|央视|CGTN)[\-\s]?(\d{1,2}[+]?|[A-Z]{2,6}|[4８]K)$", re.I)

GROUP_KEYWORDS = [
    ("港澳台", ["凤凰", "翡翠", "明珠", "无线", "澳视", "澳亚", "香港", "台湾", "中天",
                "东森", "民视", "台视", "华视", "中视", "TVB", "ViuTV", "Now", "寰宇",
                "莲花", "八大", "三立", "非凡", "龙华"]),
    ("体育", ["体育", "赛事", "足球", "篮球", "NBA", "CBA", "英超", "西甲", "网球",
              "高尔夫", "球", "SPORT"]),
    ("少儿", ["少儿", "卡通", "动漫", "动画", "儿童", "优漫", "卡酷", "金鹰卡通",
              "哈哈炫动", "嘉佳"]),
    ("影视", ["电影", "影视", "剧场", "影院", "片场", "美剧", "韩剧", "动作", "喜剧",
              "爱情", "都市", "古装", "抗战", "军旅", "家庭", "生活"]),
    ("纪录片", ["纪录", "纪实", "探索", "地理", "人文", "历史"]),
    ("新闻", ["新闻", "资讯", "财经", "经济", "第一财经", "CGTN", "综合"]),
    ("音乐", ["音乐", "MTV", "KTV", "歌曲", "戏曲", "曲艺", "演唱"]),
]

PROVINCES = [
    "北京", "天津", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江", "上海", "江苏",
    "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南", "广东", "广西",
    "海南", "重庆", "四川", "贵州", "云南", "西藏", "陕西", "甘肃", "青海", "宁夏",
    "新疆", "深圳", "青岛", "大连", "苏州", "南京", "杭州", "宁波", "厦门", "济南",
    "潍坊", "烟台", "临沂", "徐州", "无锡", "成都", "武汉", "长沙", "郑州", "西安",
    "合肥", "福州", "昆明", "贵阳", "南宁", "石家庄", "太原", "沈阳", "长春", "哈尔滨",
]


def log(msg):
    print(msg, flush=True)


# ---------------- 抓取 ----------------
def fetch(url, timeout=FETCH_TIMEOUT):
    req = Request(url, headers={
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Encoding": "gzip",
    })
    with urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        for enc in ("utf-8", "gb18030", "utf-16"):
            try:
                return raw.decode(enc)
            except Exception:
                continue
        return raw.decode("utf-8", "ignore")


def read_sources():
    """每行：URL [| trust]   # 后面是注释"""
    items, cur_trust = [], False
    if not os.path.exists(SRC_FILE):
        return items
    for line in open(SRC_FILE, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        url, _, flag = line.partition("|")
        url = url.strip()
        if not url.startswith("http"):
            continue
        items.append((url, "trust" in flag.lower()))
    return items


# ---------------- 解析 ----------------
def split_extinf(line):
    """#EXTINF:...,频道名  ->  (attrs_dict, name)"""
    body = line.split(":", 1)[1] if ":" in line else ""
    attrs = {}
    in_q = False
    last_comma = -1
    i = 0
    while i < len(body):
        c = body[i]
        if c == '"':
            in_q = not in_q
        elif c == "," and not in_q:
            last_comma = i
        i += 1
    if last_comma >= 0:
        head, name = body[:last_comma], body[last_comma + 1:]
    else:
        head, name = body, ""
    for m in re.finditer(r'([\w-]+)="([^"]*)"', head):
        attrs[m.group(1).lower()] = m.group(2)
    return attrs, name.strip()


def parse_m3u(text):
    out, pending = [], None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            pending = split_extinf(line)
        elif line.startswith("#"):
            continue
        else:
            if pending is not None:
                attrs, name = pending
                out.append((name or attrs.get("tvg-name", ""),
                            attrs.get("group-title", ""), line))
                pending = None
            elif line.startswith("http"):
                out.append(("", "", line))
    return out


def parse_txt(text):
    out, group = [], ""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        if "#genre#" in line:
            group = line.split(",", 1)[0].strip()
            continue
        if "," not in line:
            continue
        name, url = line.split(",", 1)
        name, url = name.strip(), url.strip()
        if not url.lower().startswith(("http", "rtmp", "rtsp", "p3p", "udp", "rtp")):
            continue
        out.append((name, group, url))
    return out


def parse_any(text):
    if "#EXTINF" in text or text.lstrip().startswith("#EXTM3U"):
        return parse_m3u(text)
    return parse_txt(text)


# ---------------- 归一化 ----------------
# 英文台名 -> 中文（主要来自 iptv-org 一类的国际列表，合并到同一频道下）
EN2CN = {
    "anhui": "安徽", "beijing": "北京", "chongqing": "重庆", "fujian": "福建",
    "gansu": "甘肃", "guangdong": "广东", "guangxi": "广西", "guizhou": "贵州",
    "hainan": "海南", "hebei": "河北", "heilongjiang": "黑龙江", "henan": "河南",
    "hubei": "湖北", "hunan": "湖南", "jiangsu": "江苏", "jiangxi": "江西",
    "jilin": "吉林", "liaoning": "辽宁", "inner mongolia": "内蒙古",
    "neimenggu": "内蒙古", "ningxia": "宁夏", "qinghai": "青海", "shaanxi": "陕西",
    "shandong": "山东", "shanghai": "上海", "shanxi": "山西", "sichuan": "四川",
    "tianjin": "天津", "tibet": "西藏", "xizang": "西藏", "xinjiang": "新疆",
    "yunnan": "云南", "zhejiang": "浙江", "shenzhen": "深圳", "xiamen": "厦门",
    "nanfang": "南方", "southern": "南方",
}


def norm_name(name):
    if not name:
        return ""
    n = unquote(str(name)).replace("\ufeff", "").replace("\u3000", " ").strip()
    n = PAREN_RE.sub(" ", n)
    n = NOISE_RE.sub(" ", n)
    n = re.sub(r"\s+", " ", n).strip(" -_|·•")
    n = re.sub(r"\s*[-_]\s*$", "", n)
    # CCTV 统一写法
    m = re.match(r"^(?:CCTV|央视|中央电视[台]?)[\-\s]?(\d{1,2}\+?|[48]K|[A-Z]{2,8})$", n, re.I)
    if m:
        tag = m.group(1).upper().replace("８", "8").replace("4K", "4K")
        if tag in ("4K", "8K"):
            return "CCTV-%s" % tag
        return "CCTV-" + tag
    if re.fullmatch(r"CGTN[a-zA-Z\s]*", n, re.I):
        return n.upper().replace(" ", "")
    # CETV / 中国教育台
    m = re.match(r"^CETV[\-\s]?(\d)$", n, re.I)
    if m:
        return "中国教育%s台" % m.group(1)
    # 英文省台 -> XX卫视
    m = re.fullmatch(r"([A-Za-z ]+?)\s*(TV|Television|Satellite TV|TV Channel)", n, re.I)
    if m:
        key = re.sub(r"\s+", " ", m.group(1).strip().lower())
        if key in EN2CN:
            return EN2CN[key] + "卫视"
    return n


def guess_group(name):
    up = name.upper()
    if re.match(r"^CCTV-", name) or up.startswith("CGTN") or "央视" in name:
        return "央视频道"
    if "卫视" in name or "中国教育" in name:
        return "卫视频道"
    # 先判明确的类型关键词（港澳台/体育/少儿/影视/纪录片/音乐），再判地域
    for g, kws in GROUP_KEYWORDS:
        if g in ("新闻",):
            continue
        for kw in kws:
            if kw.upper() in up:
                return g
    if any(p in name for p in PROVINCES) or re.search(r"(台|频道)$", name):
        return "地方频道"
    if re.search(r"(新闻综合|综合|新闻|公共|都市|生活|科教|法制|民生)$", name):
        return "地方频道"
    for kw in ["新闻", "资讯", "财经", "经济", "综合"]:
        if kw.upper() in up:
            return "新闻"
    return "其他频道"


# 常见卫星频道排序（不在此表里的按名称排）
SAT_ORDER = [
    "湖南卫视", "浙江卫视", "江苏卫视", "东方卫视", "北京卫视", "安徽卫视",
    "山东卫视", "广东卫视", "深圳卫视", "天津卫视", "四川卫视", "湖北卫视",
    "河南卫视", "江西卫视", "辽宁卫视", "黑龙江卫视", "重庆卫视", "贵州卫视",
    "云南卫视", "广西卫视", "陕西卫视", "吉林卫视", "河北卫视", "山西卫视",
    "内蒙古卫视", "新疆卫视", "西藏卫视", "青海卫视", "宁夏卫视", "甘肃卫视",
    "海南卫视", "东南卫视", "厦门卫视", "三沙卫视", "海峡卫视", "农林卫视",
    "延边卫视", "康巴卫视", "安多卫视", "兵团卫视", "中国教育1台", "中国教育2台",
    "中国教育3台", "中国教育4台",
]


def cctv_rank(name):
    m = re.match(r"^CCTV-(\d+)", name)
    if m:
        return (0, int(m.group(1)))
    if "4K" in name:
        return (0, 90)
    if "8K" in name:
        return (0, 91)
    return (1, 0)


def channel_rank(name):
    g = guess_group(name)
    if g == "央视频道":
        return (0,) + cctv_rank(name) + (name,)
    if g == "卫视频道":
        if name in SAT_ORDER:
            return (1, 0, SAT_ORDER.index(name), name)
        return (1, 1, 999, name)
    if g == "地方频道":
        return (2, PROVINCES.index(next((p for p in PROVINCES if p in name), "")) if any(p in name for p in PROVINCES) else 99, 0, name)
    return (3, 0, 0, name)


GROUP_ORDER = ["央视频道", "卫视频道", "地方频道", "港澳台", "体育", "少儿",
               "影视", "纪录片", "新闻", "音乐", "其他频道"]


# ---------------- 校验 ----------------
def is_ipv6_url(url):
    host = urlparse(url).hostname or ""
    return ":" in host


def check_url(url):
    """返回 True=可播 / False=不可用"""
    scheme = urlparse(url).scheme.lower()
    if scheme in UNCHECK_SCHEMES:
        return True  # 这类协议无法用 HTTP 探测，默认保留
    if scheme not in ("http", "https"):
        return False
    for _ in range(2):
        try:
            req = Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urlopen(req, timeout=CHECK_TIMEOUT) as r:
                if r.status not in (200, 206, 301, 302, 304):
                    continue
                ctype = (r.headers.get("Content-Type") or "").lower()
                head = r.read(1024)
                if head.lstrip().startswith(b"#EXTM3U"):
                    return True
                if any(k in ctype for k in ("mpegurl", "mp2t", "video", "octet-stream", "mp4")):
                    return True
                if len(head) > 0:
                    return True
                continue
        except HTTPError as e:
            if e.code in (301, 302, 403, 405):
                return e.code in (403, 405) and e.headers.get("Content-Type", "").lower().find("mpegurl") >= 0
            continue
        except (URLError, socket.timeout, TimeoutError, OSError):
            continue
        except Exception:
            continue
    return False


VOLATILE_PARAMS = {"t", "ts", "txsecret", "txtime", "auth", "expire", "wssecret",
                   "wstime", "token", "sign", "time", "_", "timestamp", "key_expire"}


def soft_key(url):
    """同一路信号换 token 后 URL 不同，按 host+path+稳定参数去重"""
    p = urlparse(url)
    stable = []
    for kv in p.query.split("&"):
        if not kv:
            continue
        k = kv.split("=", 1)[0].lower()
        if k in VOLATILE_PARAMS:
            continue
        stable.append(kv)
    return "%s://%s%s?%s" % (p.scheme, p.netloc, p.path, "&".join(sorted(stable)))


# ---------------- 主流程 ----------------
def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    sources = read_sources()
    log("读取到 %d 个来源" % len(sources))

    # name -> {"urls": [...], "trusted": bool, "order": int}
    channels = {}
    stat = []

    for idx, (url, trusted) in enumerate(sources):
        try:
            text = fetch(url)
            items = parse_any(text)
        except Exception as e:
            stat.append((url, "抓取失败", 0, str(e)[:80]))
            log("  [失败] %s -> %s" % (url, e))
            continue
        added = 0
        for raw_name, up_group, link in items:
            link = link.strip()
            if not link or link.startswith("#"):
                continue
            if is_ipv6_url(link) and not INCLUDE_IPV6:
                continue
            # 过滤点播文件与「历年春晚」这类非直播内容
            low = link.lower()
            if low.endswith(".mp4") or ".mp4?" in low or low.endswith(".mkv"):
                continue
            name = norm_name(raw_name) or norm_name(up_group)
            if not name or len(name) > 24:
                continue
            if re.search(r"春晚|^[\d]{4}年|预告|广告|更新时间|测试", name):
                continue
            if re.fullmatch(r"[\d\-\s:]+", name):
                continue
            c = channels.setdefault(name, {"urls": [], "trusted": False, "order": idx})
            if trusted:
                c["trusted"] = True
            c["order"] = min(c["order"], idx)
            if link not in c["urls"]:
                c["urls"].append(link)
                added += 1
        stat.append((url, "成功", added, ""))
        log("  [成功] %s -> +%d" % (url, added))

    total_raw = sum(len(v["urls"]) for v in channels.values())
    log("合并后频道名 %d 个，线路 %d 条" % (len(channels), total_raw))

    # 校验：trust 源免检
    to_check = []
    for name, info in channels.items():
        if info["trusted"]:
            continue
        to_check.extend(info["urls"])
    log("待校验线路 %d 条（trust 源免检）" % len(to_check))

    ok = set()
    if to_check:
        done = 0
        with ThreadPoolExecutor(max_workers=CHECK_WORKERS) as ex:
            futs = {ex.submit(check_url, u): u for u in to_check}
            for f in as_completed(futs):
                done += 1
                if f.result():
                    ok.add(futs[f])
                if done % 200 == 0:
                    log("  校验进度 %d/%d，通过 %d" % (done, len(to_check), len(ok)))
        log("校验通过 %d / %d" % (len(ok), len(to_check)))

    # 组装
    final = {}
    fallback = False
    for name, info in channels.items():
        if info["trusted"]:
            urls = info["urls"]
        else:
            urls = [u for u in info["urls"] if u in ok]
        if urls:
            final[name] = urls

    checked_total = sum(len(v) for v in final.values())
    if checked_total < FALLBACK_MIN:
        fallback = True
        log("!! 校验通过线路过少(%d)，回退为全部保留" % checked_total)
        final = {n: v["urls"] for n, v in channels.items()}

    # 软去重 + 排序 + 每频道限流
    ordered = []生涯
    for name, urls in final.items():
        seen, keep = set(), []
        for u in urls:
            k = soft_key(u)
            if k in seen:
                continue
            seen.add(k)
            keep.append(u)
        if keep:
            ordered.append((name, keep))

    ordered.sort(key=lambda it: channel_rank(it[0]))
    grouped = {}
    for name, urls in ordered:
        g = guess_group(name)
        grouped.setdefault(g, []).append((name, urls[:MAX_PER_CHANNEL]))

    # 输出 txt
    txt_lines = []
    for g in GROUP_ORDER:
        if g not in grouped:
            continue
        txt_lines.append("%s,#genre#" % g)
        for name, urls in grouped[g]:
            for u in urls:
                txt_lines.append("%s,%s" % (name, u))
    live_txt = "\n".join(txt_lines) + "\n"
    open(os.path.join(OUT_DIR, "live.txt"), "w", encoding="utf-8").write(live_txt)

    # 输出央视+卫视精选
    top_lines = []
    for g in ("央视频道", "卫视频道"):
        if g not in grouped:
            continue
        top_lines.append("%s,#genre#" % g)
        for name, urls in grouped[g]:
            for u in urls:
                top_lines.append("%s,%s" % (name, u))
    open(os.path.join(OUT_DIR, "live_top.txt"), "w", encoding="utf-8").write(
        "\n".join(top_lines) + "\n")

    # 输出 m3u
    m3u = ['#EXTM3U x-tvg-url="%s"' % EPG_URL if EPG_URL else "#EXTM3U"]
    for g in GROUP_ORDER:
        for name, urls in grouped.get(g, []):
            for u in urls:
                m3u.append('#EXTINF:-1 tvg-name="%s" group-title="%s",%s' % (name, g, name))
                m3u.append(u)
    open(os.path.join(OUT_DIR, "live.m3u"), "w", encoding="utf-8").write("\n".join(m3u) + "\n")

    # 统计
    n_chan = sum(len(v) for v in grouped.values())
    n_url = sum(len(u) for v in grouped.values() for _, u in v)
    now = time.strftime("%Y-%m-%d %H:%M (UTC)", time.gmtime())
    lines = ["# 直播源生成报告", "", "- 生成时间：%s" % now,
             "- 频道数：%d，可用线路：%d" % (n_chan, n_url),
             "- 校验模式：%s" % ("已回退为全部保留" if fallback else "仅保留校验通过线路"),
             "", "## 分组统计", ""]
    for g in GROUP_ORDER:
        if g in grouped:
            lines.append("- %s：%d 个频道" % (g, len(grouped[g])))
    lines += ["", "## 来源状态", "",
              "| 来源 | 状态 | 新增线路 | 备注 |", "| --- | --- | --- | --- |"]
    for url, st, n, err in stat:
        lines.append("| %s | %s | %d | %s |" % (url, st, n, err))
    open(os.path.join(OUT_DIR, "report.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")

    open(os.path.join(OUT_DIR, "stats.json"), "w", encoding="utf-8").write(json.dumps({
        "generated_at": now, "channels": n_chan, "urls": n_url,
        "fallback": fallback,
        "groups": {g: len(v) for g, v in grouped.items()},
    }, ensure_ascii=False, indent=2))

    log("完成：%d 个频道 / %d 条线路" % (n_chan, n_url))
    log("分组：%s" % {g: len(v) for g, v in grouped.items()})


if __name__ == "__main__":
    main()
