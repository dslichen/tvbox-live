# TVBox 自建直播源（自动采集 + 自动更新）

一个只依赖 GitHub Actions 的自建直播源项目：每 3 小时自动抓取公开源 → 合并去重 → 探测线路是否可用 → 输出 TVBox 能直接订阅的直播源文件。全程不需要服务器、不需要装软件、不需要写代码。

## 一、订阅地址（直接填进 TVBox）

| 用途 | 地址 |
| --- | --- |
| 央视 + 卫视精选（推荐先用这个） | `https://raw.githubusercontent.com/dslichen/tvbox-live/main/output/live_top.txt` |
| 全部频道（含地方台、影视、体育等） | `https://raw.githubusercontent.com/dslichen/tvbox-live/main/output/live.txt` |
| m3u 格式（部分播放器 / 电视直播 App 用） | `https://raw.githubusercontent.com/dslichen/tvbox-live/main/output/live.m3u` |

> 国内访问 `raw.githubusercontent.com` 有时会失败，可换成 CDN 镜像（把 `raw.githubusercontent.com` 换成 `cdn.jsdelivr.net/gh`，路径里的 `main/` 保留）：
> `https://cdn.jsdelivr.net/gh/dslichen/tvbox-live@main/output/live.txt`
>
> 另外 `output/report.md` 是每次生成后的统计报告（哪些源成功、通过多少条线路）。

## 二、TVBox 里怎么用

**方式一：直播源地址（最简单）**
TVBox → 设置 → 直播 → 「直播源地址 / 自定义直播源」→ 粘贴上表地址 → 保存 → 回首页点「直播」→ 会提示拉取频道列表。

**方式二：写进接口配置（想让直播跟着接口走时用）**
在你的接口 JSON 里加一段 `lives`：

```json
"lives": [
  { "name": "自建直播源", "url": "https://raw.githubusercontent.com/dslichen/tvbox-live/main/output/live.txt", "timeout": 8000 }
]
```

**EPG 节目单（可选）**
直播设置里的 EPG 地址填：
`https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/epg/epg.xml`

## 三、它会自动做什么

1. `.github/workflows/update.yml` 每 3 小时（UTC）触发一次，也可在 Actions 页手动 `Run workflow` 立即更新。
2. `scripts/build.py` 读取 `sources.txt` 里的公开源，抓取后统一解析 m3u / txt 两种格式。
3. 频道名归一化（`CCTV1`、`cctv-1综合`、`CCTV-1` 合并为 `CCTV-1`；`Anhui TV` 合并为 `安徽卫视`），同一路信号换 token 的重复线路自动去重。
4. 非 `trust` 源逐条探测，只有真正能出流的线路才保留；`trust` 源（上游已在国内测速）免检，避免被 GitHub 海外机器误杀。
5. 按 央视频道 / 卫视频道 / 地方频道 / 港澳台 / 体育 / 少儿 / 影视 / 纪录片 / 新闻 / 音乐 分组输出，结果提交回 `output/`，订阅地址内容自动变新。
6. 保护机制：如果某次探测通过数量异常少（默认少于 60 条），自动回退为「全部保留」，不会把源跑空。

## 四、想改的话（都在网页上点就行）

| 想做的事 | 改哪里 |
| --- | --- |
| 增减采集源 | 编辑 `sources.txt`：一行一个 URL；末尾加 `\| trust` 表示免探测 |
| 开启 IPv6 源 | `.github/workflows/update.yml` 里 `INCLUDE_IPV6: "1"`（家里宽带有 IPv6 才建议开） |
| 每频道保留线路数 | 同上，`MAX_PER_CHANNEL`（默认 4，调小可让频道列表更干净） |
| 换更新频率 | 同上，改 `cron: '0 */3 * * *'`，如 `0 */6 * * *` 表示 6 小时一次 |
| 立即更新一次 | Actions → 自动更新直播源 → Run workflow |

## 五、常见问题

- **改了源多久生效？** 定时任务下次运行后生效（最长 3 小时）；想立刻生效就手动 Run workflow。CDN 镜像有缓存，通常延迟几十分钟到几小时。
- **某些台突然没了？** 上游公开源本身在变化，属正常现象；下一次自动更新可能又回来。想更稳可以在 `sources.txt` 多加几行源。
- **有台能拉到但播不出？** 公开源质量参差，TVBox 已支持同一频道多条线路切换；也可以在 TVBox 里对该频道「换线路」。
- **为什么 GitHub Actions 探测通过率不高？** Actions 机器在海外，部分国内 CDN 对海外 IP 限流；所以上游已自测的源走 `trust` 免检，最终在国内播放通常比探测结果好。

## 六、说明

本项目只聚合公开网络上可自由获取的直播地址，用于个人学习与自用；不包含任何需要付费账号才能观看的源。如某个源涉及版权问题，请从 `sources.txt` 中删除对应行。
