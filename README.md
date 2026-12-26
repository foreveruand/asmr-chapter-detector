<img src="https://socialify.git.ci/auqhjjqdo/LiveRecorder/image?font=Inter&forks=1&issues=1&language=1&name=1&owner=1&pattern=Circuit%20Board&pulls=1&stargazers=1&theme=Auto" alt="LiveRecorder"/>

## 相较原项目改动：
- 增加`blackwords` `whitewords`通过正则过滤直播标题
- 增加`disable_hours` 禁用录播时间段，支持指定时区 `"05:00-21:00/Asia/Shanghai"`
- 增加 HEVC QSV 录播转码队列，录制合并完成后自动硬件转码为 HEVC 编码 MKV
## 简介

一款无人值守直播录制脚本，基于强大的[Streamlink](https://streamlink.github.io)
实现多平台直播源录制，通过挖掘直播平台官方API以轮询方式实现直播开播检测，致力于用最少的代码实现最多的功能

## 已支持平台

- [x] 哔哩哔哩
- [x] 斗鱼
- [x] 虎牙
- [x] 抖音
- [x] YouTube
- [x] Twitch
- [x] NicoNico
- [x] TwitCasting
- [x] Afreeca
- [x] Pandalive
- [x] Bigolive
- [x] Pixiv Sketch
- [x] Chaturbate
- [ ] 更多平台欢迎PR

## 说明

- 不建议同时录制过多直播，可能会出现不可预见的问题
- 部分直播平台（如Pandalive）存在风控，请谨慎使用
- 因个人精力有限，小众直播平台的支持可能存在问题，新增直播平台欢迎PR
- 本脚本仅用于无人值守录制，有关UI界面和录制拆分等通过后期软件可以实现的功能不考虑添加

## 已知bug

- YouTube在录制单个频道多开直播间时会出现频繁中断，暂时无法修复
- 斗鱼直播因使用js引擎可能出现偶发的解析错误，会自动重试录制
- Bigolive存在部分用户录制花屏，原因未知

## 使用

### 安装FFmpeg

[FFmpeg官方下载页面](https://ffmpeg.org/download.html)

根据你的运行平台安装对应版本，并添加环境变量确保全局调用

### 下载

当前支持Windows, Mac和Linux平台（amd64架构），请前往Release下载对应平台的可执行程序

[Release下载页面](https://github.com/auqhjjqdo/LiveRecorder/releases)

下载解压后修改配置，直接运行二进制文件即可

### 源码运行

在不支持的平台运行时可使用源码运行，安装好Python后在命令行输入以下命令即可

```shell
# 下载源码（没有git可以直接从release下载Source code）
git clone https://github.com/auqhjjqdo/LiveRecorder.git
cd LiveRecorder
# 安装依赖
python3 -m pip install .
# 源码运行
python3 live_recorder.py
```

## 配置

配置文件存储于`config.json`，该文件位于可执行程序相同目录

修改示例配置文件`config.sample.json`后务必重命名为`config.json`

文件内容要求严格按照json语法，请前往[在线json格式化网站](https://www.bejson.com/)校验后再修改

### 代理配置

`proxy`的值为代理地址，支持http和socks代理，格式为`protocol://[user:password@]ip:port`

例如`http://127.0.0.1:7890`、`socks5://admin:passwd@127.0.0.1:1080`

建议优先使用http代理，目前socks5代理存在一定兼容性问题

无需代理时去除引号填写`null`或删除该字段即可

### 输出目录配置

`output`字段为录制文件输出后保存的目录路径，非必填字段（请勿填写空字符串），默认输出到运行目录的`output`文件夹

路径分隔符请使用`/`，防止出现转义导致的不兼容问题

支持相对路径和绝对路径，例如`output/video`、`/tmp/output`、`D:/output`

### 临时目录配置

`tempfolder`字段为录制过程中临时文件的保存目录，非必填字段（请勿填写空字符串）

配置后会先录制到该目录，待录制结束且`format`封装完成后，再移动到`output`配置的最终保存目录

未配置时默认直接写入`output`目录，行为与旧版本一致

路径分隔符请使用`/`，防止出现转义导致的不兼容问题

支持相对路径和绝对路径，例如`temp`、`/tmp/live_temp`、`D:/live_temp`

### 全局输出格式配置

`format`字段为录制结束后的封装格式，非必填字段

配置在根级时作为所有录制用户的默认输出格式；单个用户内配置`format`时优先级高于全局配置

例如根级配置`"format": "mp4"`后，未单独配置`format`的斗鱼、抖音等录制也会在完成后封装为`mp4`

### NFO元数据配置

`nfo_mode`字段用于控制是否在视频文件旁生成同名`.nfo`文件，非必填字段

可填`movie`或`tvshow`。`movie`会生成电影模式NFO；`tvshow`会生成剧集模式NFO，单个录制视频会写为一集的`episodedetails`元数据，便于Emby按NFO读取真实直播标题

配置在根级时作为所有录制用户的默认NFO模式；单个用户内配置`nfo_mode`时优先级高于全局配置。删除该字段或填写空值时不生成NFO

### 录播转码队列配置

开启后，录制合并完成的文件不再直接输出到`output`目录，而是进入后台转码队列，使用 Intel QSV 硬件加速将 H.264 编码 MP4 转码为 HEVC 编码 MKV（文件名不变，仅扩展名变为`.mkv`），修复 H.264 直播流时间戳/码流异常在 Emby 等播放器中的播放问题

| 字段                        | 含义             | 默认值                 | 说明                                                                                       |
|---------------------------|----------------|---------------------|------------------------------------------------------------------------------------------|
| transcode_enabled         | 是否开启转码队列    | `false`             | 关闭时保持原有行为，录制文件直接输出 MP4                                                          |
| transcode_delete_source   | 转码成功后删除源文件  | `false`             | 该值在任务入队时读取并快照，之后修改配置仅影响之后新入队的任务；`false`时源 MP4 作为备份移到`output`目录（与`.mkv`同名），稳定后改`true`仅保留转码结果 |
| transcode_qsv_device      | QSV 渲染节点路径    | `/dev/dri/renderD129` | 留空时由 FFmpeg 自动选择                                                                        |

转码使用 FFmpeg 时优先调用`/usr/lib/jellyfin-ffmpeg/ffmpeg`（Jellyfin 自带版本，QSV 兼容性更好），未安装时回退系统`ffmpeg`；`ffprobe`同理
| transcode_bitrate_percent | 目标码率百分比      | `65`                | 目标码率为源视频码率的该百分比，源码率由`ffprobe`读取（缺失时回退容器总码率）                                |

视频解码使用软件解码（QSV 硬解输出的显存帧无法在录制中途分辨率变化时重建滤镜链），编码使用 QSV 硬件加速；音频重编码为`AAC`以重建录制拼接点异常的时间轴，码率探测自源音频流（缺失时回退`320k`）

转码队列固定使用根级`tempfolder`下的`.transcode_queue`目录（忽略单个用户的`tempfolder`覆盖），所有直播间共享同一转码通道串行处理，硬件资源不被并行占用

- NFO 文件在转码成功后生成于最终`.mkv`文件旁，文件名天然匹配
- 录制结束后立即入队返回，不阻塞直播检测；输出目录在转码完成前不会出现中间状态文件
- 转码成功后自动删除该任务的临时目录：`transcode_delete_source` 为`true`时连同源文件一并删除，为`false`时先把源 MP4 移到`output`目录（与`.mkv`同名）保留备份，再删除任务目录
- 程序重启时自动恢复：未完成任务继续处理，中断任务重置后重新转码
- 转码失败的任务保留源文件与该任务的`ffmpeg.log`日志，标记为`failed`后不会自动重试（避免坏源无限消耗硬件），可修复后手动将任务目录`job.json`中的`status`改回`pending`重试
- 全局`tempfolder`所在磁盘需同时容纳源 MP4 与转码中间文件（单个任务约 2 倍源文件大小）；若不保留源文件备份（`transcode_delete_source`为`true`），转码期间仍会占用临时空间但完成后即释放

### 直播流超时配置

`stream_timeout`和`stream_segment_timeout`用于控制Streamlink读取直播流和分片的超时时间，单位为秒，非必填字段，默认均为`60`

配置在根级时作为所有录制用户的默认超时时间；单个用户内配置时优先级高于全局配置

### 直播录制配置

按照示例修改`user`列表，注意逗号、引号和缩进

| 字段       | 含义          | 可填内容                                                                                        | 是否必填 | 备注                             |
|----------|-------------|---------------------------------------------------------------------------------------------|------|--------------------------------|
| platform | 直播平台        | 直播平台的英文名或拼音                                                                                 | 必填   | 必须为首字母大写                       |
| id       | 直播用户id      | 直播平台的房间号或用户名                                                                                | 必填   | 参考config文件示例格式<br/>一般在直播网址即可找到 |
| name     | 自定义主播名      | 任意字符                                                                                        | 非必填  | 用于录制文件区分<br/>未填写时默认使用id        |
| interval | 检测间隔        | 任意整数或小数                                                                                     | 非必填  | 默认检测间隔为10秒                     |
| format   | 输出格式        | 例如`ts`、`flv`、`mp4`、`mkv`等<br/>详见[FFmpeg官方文档](https://ffmpeg.org/ffmpeg-formats.html#Muxers) | 非必填  | 优先级高于根级`format`<br/>未配置时使用根级`format`，均未配置则使用直播流输出格式 |
| nfo_mode | NFO元数据模式   | `movie`、`tvshow`                                                                              | 非必填  | 优先级高于根级`nfo_mode`<br/>未配置时不生成NFO |
| output   | 输出目录        | 与[输出目录配置](#输出目录配置)相同                                                                        | 非必填  | 优先级高于[输出目录配置](#输出目录配置)         |
| tempfolder | 临时目录      | 与[临时目录配置](#临时目录配置)相同                                                                        | 非必填  | 优先级高于[临时目录配置](#临时目录配置)         |
| stream_timeout | 直播流读取超时 | 秒数                                                                                         | 非必填  | 优先级高于根级`stream_timeout`             |
| stream_segment_timeout | 直播流分片超时 | 秒数                                                                                         | 非必填  | 优先级高于根级`stream_segment_timeout`     |
| proxy    | 代理          | 与[代理配置](#代理配置)相同                                                                            | 非必填  | 优先级高于[代理配置](#代理配置)             |
| headers  | HTTP 标头     | 参考[官方文档](https://developer.mozilla.org/zh-CN/docs/Web/HTTP/Headers)                         | 非必填  | 可用于部分需请求头验证的网站                 |
| cookies  | HTTP Cookie | `key=value`<br/>多个cookie使用`;`分隔                                                             | 非必填  | 可用于录制需登录观看的直播                  |

### 注意事项

#### 哔哩哔哩的房间号

部分主播的B站房间号在使用网页打开时地址栏默认显示的是短号，并不是真实的房间号，如需获取真实房间号可以打开

`https://api.live.bilibili.com/xlive/web-room/v2/index/getRoomPlayInfo?room_id=短号`

返回的数据中`room_id`后的数字即真实房间号

#### 哔哩哔哩的清晰度

由于哔哩哔哩的限制，未登录用户无法观看较高画质的直播，因此需要在配置文件中添加`cookies`字段（仅需`SESSDATA`）以获取原画清晰度的直播流

#### 斗鱼的房间号

斗鱼直播同哔哩哔哩在部分直播间的房间号显示的是短号，获取真实房间号可打开F12开发者工具，在控制台输入`room_id`，返回的数字即真实房间号

#### YouTube的频道ID

YouTube的频道ID一般是由`UC`开头的一段字符，由于YouTube可以自定义标识名，打开YouTube频道时网址会优先显示标识名而非频道ID

获取YouTube的频道ID可以使用以下网站：

https://seostudio.tools/zh/youtube-channel-id

https://ytgear.com/youtube-channel-id


#### NicoNico的用户ID和频道ID

NicoNico的直播分为用户直播和频道直播，其ID分别以`co`和`ch`开头再加上一段数字，但NicoNico的直播间一般是以`lv`开头的视频ID，获取用户ID或频道ID可在F12开发者工具的控制台输入`NicoGoogleTagManagerDataLayer[0].content`，在返回的数据中`community_id`或`channel_id`的值即对应的用户ID或频道ID

其中部分频道在使用频道ID时无法获取到最新直播，此问题暂时无解，请使用`lv`视频ID代替

#### TwitCasting的检测间隔

由于直播检测请求使用了HTTP
Keep-Alive长连接防止频繁建立TCP通道导致性能下降，但TwitCasting的服务器要求10秒内无请求则关闭连接，所以配置文件在添加TwitCasting的直播时尽量加入`interval`
字段并将检测间隔设为小于10秒，以免频繁出现请求协议错误

## 输出文件

输出文件会在录制结束后使用ffmpeg封装为配置文件自定义的输出格式，音视频编码为直播平台直播流默认（一般视频编码为`H.264`
，音频编码为`AAC`），录制清晰度为最高画质。直播流读取超时时保留已写入的分段并重新获取直播流。

录制结束后仅尝试合并时间连续且编码、分辨率、帧率及音频参数兼容的分片。合并失败或不满足合并条件的分片会独立输出，文件名按`[标题] - Part 01`格式编号

是否将视频分片转为 HEVC 由`transcode_enabled`决定：开启时转码为 HEVC MKV，关闭时保留源编码并按配置封装。探测或输出校验失败时保留源分片；仅空文件直接删除。分段转码成功且`transcode_delete_source`关闭时，原片备份到临时目录下的`originals/`。

输出文件名命名格式为`[年.月.日 时.分.秒][平台][主播名]直播标题.格式`，日期时区为系统默认时区

配置`nfo_mode`后会在最终输出目录生成与视频同名的`.nfo`文件。`tvshow`模式下，视频会作为某一集写入NFO，标题使用直播标题，节目名使用主播名

## ASMR 自动章节

`-m src.asmr_detector` 通过画面暗角与 OCR 识别 ASMR 起止时间；音频爆音检测已暂停，不再生成爆音预警或恢复章节。默认只读（dry-run），加 `--update-emby` 才写入 Emby 的 `Chapters3` 表并刷新条目。`-m src.asmr_monitor` 定期扫描录播目录，默认匹配所有 `*.mkv`（`--pattern` 可覆盖），不再按主播名过滤；处理状态记录在 `.asmr_processed.json`，状态文件中保存算法版本，版本提升后旧 `success` 记录会自动重新处理。

主播配置中设置 `audio_start_mode` 为 `stereo_balance` 时，使用声道平衡变化寻找起点。该规则仅基于少量录播校准，未命中时不写入章节；无结语时不虚构结语，按文件末尾限定章节范围。

生成 ASMR 画面起点、十分钟内基于持续音量下降的声音起点候选、起点后 5 分钟和 10 分钟的章节及结语章节。声音候选仅供参考，未检测到候选或音频解码失败时不虚构；时间重合则合并，片段不足时不越过结语，未识别结语的分段不虚构结语。写入时移除符合三分钟间隔和编号规则的 Emby 默认章节，并替换能确认由本工具生成的旧章节；其他来源或归属不明的章节仍保留，时间点冲突时跳过新章节。数据库写入在单个事务中完成，失败回滚；已有章节缩略图文件不会被删除或覆盖。

检测算法版本由 `asmr_version.py` 统一定义，供 detector 与 monitor 共用。

声音变化候选可通过 `.venv/bin/python -m src.asmr_detector <录播文件> --mode audio` 只读分析。程序逐秒分析响度、声道及频谱变化，输出 `ASMR_AUDIO_CANDIDATES` JSON。`strength` 表示声音变化强度，并非 ASMR 置信度。候选尚未经过人工标注样本校准，不能直接视为 ASMR 起止时间，也不能与 `--update-emby` 同时使用。默认仍使用原有识别流程。

Emby 尚未入库时，监控每五分钟重新等待，不消耗识别失败次数。章节已写入但 Emby 刷新失败时，监控会单独重试刷新。已经跳过的录播可通过 `.venv/bin/python -m src.asmr_monitor --retry-file <录播文件>` 指定重试，该操作会执行原有识别流程并可能写入 Emby。手工忽略的文件不会被重试。
# ASMR：只读音频报告和主播 OCR 配置

`-m src.asmr_report` 对完整录播单次流式解码，输出声道变化和冲击声候选 JSON；
候选未经校准，既不代表闲聊/掉落的确诊，也不会修改录播或 Emby 章节：

```bash
.venv/bin/python -m src.asmr_report '/path/to/video.mkv' > report.json
.venv/bin/python -m src.asmr_report --build-reference normal.npz '/path/to/edited1.mkv' '/path/to/edited2.mkv'
.venv/bin/python -m src.asmr_report --reference normal.npz '/path/to/video.mkv' > report.json
```

正常特征库每个输入文件均匀抽样最多 1800 秒；输出文件不能已存在。报告中的
`normal_distance` 是基于整秒声学特征的实验性距离，越小表示越相似，尚不能
用于自动过滤、概率判断或保证召回。只用经过人工确认的成片，按主播分别建库。
录制文件结尾不足一秒的音频不纳入此报告。

`asmr_profiles.json` 按录播文件名中的平台和主播名匹配 OCR 规则，默认自动读取；
也可通过 `-m src.asmr_detector --profiles /path/to/profiles.json` 指定配置。每位主播
`ocr.strong_keywords` 任一命中即可，`ocr.weak_keywords` 需要两项命中；
`ocr.dark_screen` 控制黑场是否视为结语。未设置字段继承环境变量默认规则，显式空数组
禁用对应关键词。`asmr_profiles.example.json` 展示格式；先人工确认关键词，避免
把常驻贴片当作结语。配置不匹配时保持默认行为。生产监控使用现有识别方式，
旧版报告及特征库不自动写入 Emby；实验性 Web 写入功能见下文，尚未达到经标注验证的精度指标。

## 本项目配置

本目录仅包含 ASMR 检测工具，上文录播器的安装和运行说明来自上游项目，
不表示此目录包含录播器。复制 `.env.sample` 为 `.env` 并按需填写；脚本不会
自动读取 `.env`，可在受信任的 shell 中执行 `set -a; . ./.env; set +a` 后启动。
请勿提交 `.env`、主播配置、报告或正常声音特征库。部署时可由服务管理器注入环境变量。

Python 实现位于 `src/`，前端文件位于 `web/`；根目录保留原有命令入口。
原来的配置及数据路径不变。直接导入实现时使用 `src` 包，例如
`from src import asmr_detector`。

### 用户级 systemd 服务

安装 `uv` 后，在项目目录运行 `uv sync` 准备依赖。复制 `.env.sample` 为 `.env`，
填写 `ASMR_WEB_PASSWORD`，并将该文件权限设为 0600。然后运行
`uv run --no-sync python install_service.py`。脚本在当前用户的 systemd 目录创建
`asmr-web.service` 并启用，但不会启动或覆盖已有服务文件；服务通过 systemd 的
`EnvironmentFile` 读取项目根目录的 `.env`。安装后可使用
`systemctl --user start asmr-web.service` 启动，使用
`journalctl --user -u asmr-web.service` 查看日志。此服务只运行 Web 复核界面，
不会启动旧版监控器。用户退出登录后是否继续运行取决于 systemd 用户会话和 linger 配置。

独立运行旧版 `-m src.asmr_detector` 或 `-m src.asmr_monitor` 时，仍可使用原有环境变量
配置路径和关键词；Web 服务的设置则在界面管理。两者不会自动同步。

## Web 复核服务

安装项目依赖后，设置至少 16 位 ASCII 字符的 `ASMR_WEB_PASSWORD`（不能含冒号），
再运行 `python -m src.asmr_web --bind 127.0.0.1 --port 8787`。登录用户名为 `admin`，
密码从环境变量读取；不要把密码写在命令行。远程访问应使用可信的加密隧道或配置
HTTPS 反向代理：服务自身使用 HTTP Basic 认证，不提供 TLS。`.env` 不会自动加载。

首次在监测设置中选择本机可读取的录播目录，可选择手动、每分钟扫描或每日定时。
默认仅扫描录播目录，可在监测设置中启用子文件夹扫描（最多 500 个目录和 2000 个文件），跳过最近 120 秒修改过的文件；分析单任务串行。Web 页面可以手动
选择文件、试听候选前后上下文、标注或补漏并指定类型。人工标注保存后，后台在
标注范围内提取最多 60 个两秒窗口的特征；超过两分钟时均匀抽样而非完整扫描。
每个窗口保存其在标注范围内的位置，不保存音频；不足一秒的窗口会补零。旧版单秒
特征仍可参与匹配，如需升级旧标注可重新保存标注。后续同主播检测显示最近样本距离；该距离不是概率。录播器命名格式可自动建立主播条目。OCR 和起点策略可在
页面记录，但当前声学扫描还不使用它们。

候选分别展示最近的正确（含人工补漏）和误报样本距离；距离未经校准，不自动过滤或降低候选优先级，不能因为误报样本而压过正确样本。复核页可将当前录播所有分页的待复核批量标为误报，确认前显示数量；批量标注不提取或参与匹配特征。可在同一浏览器撤销该录播最近一次批量操作，之后单独修改的标注不会被撤销。

标注类型为 `ASMR正式开始` 且复核为正确或人工补漏时，另外提取起点前后各
60 秒的变化特征。对同一主播的其他录播按与已确认样本的距离排列最多五个变化点，
排除本场自身样本以避免自我验证；这些只是未校准的候选，仍需人工确认，且不会
自动写入 Emby。窗口内静音过多或音频不完整时不会建立起点样本。

默认数据位于 `web-data/`，可通过 `ASMR_WEB_DATA` 更改。WebUI 普通设置保存在
`settings.json`，WebDAV 密码与 Emby Token 单独保存在权限为 0600 的 `secrets.json`；
服务账户及主机管理员仍可读取，提交前应审查。WebDAV 和 Emby 地址、FFmpeg、目录
与调度可在 WebUI 设置。
备份包含数据库和普通设置，不含音频及凭据；请视为敏感数据。恢复前保存
`before-restore.db` 和 `before-restore-settings.json`，恢复后切换为手动模式。
WebDAV 只支持 HTTPS PUT，不跟随重定向；已提交的检测任务需完成后才能恢复。

### Emby 章节写入（实验性）

在监测设置配置 Emby 数据库路径；配置 Emby 地址和 Token 后，写入完成还会请求刷新。
复核页面可预览及手动写入；也可显式开启扫描后自动写入，默认关闭。写入会替换该录播
所有已有章节，不创建备份。仅按完全路径匹配唯一 Emby 条目，无合格章节时不写入；
录播变化、尚在写入或时长不可探测时拒绝写入。写入使用事务并回读校验；刷新失败不会
回滚已提交的数据库，请查看页面记录或服务日志。

候选只采用同主播其他录播的已标注正样本，距离不超过设置的上限且不能更接近同标签
误报样本；旧候选需重新扫描才能参与。已确认或人工补漏的有标签标记也可写入；误报和
不确定标记不会写入。冲突时优先人工确认，其次距离更小的候选，最终章节间隔至少
180 秒。距离门槛默认 2，只是未经校准的实验参数，不是准确率或可靠性保证；建议先
人工标注评估并使用预览，确认风险后再开启自动写入。起点变化候选无可比较的普通样本
距离，需人工确认后写入。当前不生成章节缩略图。恢复备份后自动写入关闭。
复核页面按录播分组，候选可按状态筛选并分页；时间使用 `HH:mm:ss`（也可输入 `HHmmss`，支持小数秒）。试听只覆盖候选附近最多 30 秒，跳转和循环受试听范围限制，只有选定区间完整落在试听范围内时才循环。页面记住最近的录播、筛选、页码和片段。空格播放或暂停，左右方向键跳转 5 秒，数字 1、2、3 分别标记正确、误报、不确定（输入框中不启用快捷键）。

节目时间线同时显示候选和已复核标注，重叠区间分行显示；横轴按最后一条标注的结束时间缩放，并非实际录播总时长。超过 5000 条时只展示时间最早的 5000 条。节目类型仍可自定义；ASMR正式开始以既有短区间保存，其开始时间代表特殊时间点。

时间线可导出当前录播的全部标注和候选为 JSON（包含本地录播 ID、标签、备注和复核状态，不含路径或音频），导出文件仍属于敏感数据，请妥善保存。

可对现有主播样本做只读、跨录播的实验评估：`.venv/bin/python -m src.asmr_evaluation web-data/review.db --threshold 2`。路径按实际数据目录调整，阈值仅是实验参数、不是概率或推荐值。评估逐标签比较同一主播其他录播的正反样本，输出样本级精确率、召回率和误报率；缺少跨录播正样本时跳过，不反映未标注片段、节目边界偏差或真实总体效果。输出可能包含自定义节目类型，属于本地敏感数据。`src/asmr_segments.py` 的窗口平滑和区间合并仅供离线实验，未接入默认扫描或 Emby。

声学特征图表在复核页面按需计算候选前后各 60 秒的逐秒特征，不会自动持续占用 CPU；各指标独立缩放，不能跨指标比较数值变化幅度。候选前后音频不足 60 秒时无法计算。

主播特征页可按主播查看已保存样本及特征图表，并逐条删除特征。历史起点样本只保存前后中位数，无法展示逐秒趋势。删除同时移除该片段的普通特征和起点样本，保留录播文件与复核标注；重新复核可再次提取。已生成的候选和相似度提示不会因删除而自动更新。
