---
name: wechat-4x-decrypt
version: 1.2.7
description: 在 Windows 和 macOS 上解密并检索微信 4.x（Weixin.exe / WeChat.app、xwechat_files、db_storage）的本地聊天数据库，用于导出、搜索、总结聊天记录，并把语音消息转成文字、把图片消息解密导出为可看图、把其他往来文件（PDF / Office / 视频 / 压缩包 / 链接等）按业务语义与文件类型自动分类归档整理（支持自动解压聊天 .zip 压缩包并将内含每份文件按真实类别分类存放）。当用户要求"从微信里找/总结/导出聊天记录"、"导出某人的沟通记录"、"语音转文字"、"整理微信往来文件"、"解密微信数据库"、"读取微信本地消息"、"分析某个群最近的讨论"时使用。导出聊天记录默认包含语音转写 + 图片导出 + 其他文件分类归档整理（嵌回消息上下文并生成分类归档清单）。要求微信正在运行且已登录（密钥从进程内存提取）。微信 3.x 不适用，改用 pywxdump。
agent_created: true
---

> **出品**：skill 出品 · 周一 · 皮皮未来（v1.2.7 · 含聊天压缩包自动解压与逐个分类归档 + 历史旧压缩包自动补解压清理 + 增量合并导出不覆盖历史 + 微信标签与备注模糊匹配筛选 + 重名联系人自动区分 + 语音转写 + 图片解密 + 往来文件十类智能归档）

# 微信 4.x 数据库解密与消息检索（Windows / macOS）

流程：`探测环境 → 装依赖 → 提密钥 → 解密 → 检索导出（语音转写 + 图片导出 + 其他文件分类归类整理）`。

> 两个平台共用同一套 `find_wechat.py` / `prepare_*.py` / `export_chat.py`，脚本会按系统自动切换路径与进程识别。
> 只有**提取密钥工具不同**：Windows 用 `wcdb_key_tool_windows.py`，macOS 用 `wcdb_key_tool_macos.py`（见第 2–3 节）。

本目录脚本：
- `scripts/find_wechat.py` — 自动探测版本 / 进程 / 数据目录 / 活跃账号（纯标准库）
- `scripts/query_contacts_by_tag.py` — **按微信通讯录「标签 + 备注」模糊匹配筛出个人联系人**（解析 `contact.db` 的 `contact_label` 表、`contact.extra_buffer` 标签关联与 `contact.remark` 备注，纯标准库；默认只要微信标签名或通讯录备注包含任一关键字即命中，同时自动识别重名联系人并给出 `export_folder_name`；严格不搜聊天正文，不导群聊）
- `scripts/query_messages.py` — 在解密结果中按关键词与时间窗检索并导出（纯标准库）
- `scripts/export_chat.py` — 导出单个会话的完整记录（MD/CSV/HTML），**自动嵌入微信标签、语音回填转写文字、图片内嵌回消息位置、往来文件自动按类别归档并内嵌带分类标签的链接**
- `scripts/prepare_voices.py` — 语音解码（SILK_V3 + 新版 OPUS_RAW_V1）→ 按天拼接长音频 + 时间戳清单（供批量转录）
- `scripts/prepare_images.py` — 图片 .dat(V2) 解密 → 转 PNG/JPG → 与消息配对并写 manifest（供内嵌与 CRM 知识库归档）
- `scripts/msg_shards.py` — 合并会话在全部 `message_N.db` 分片中的消息（v1.2.1 修复：只读首个分片会漏掉近期消息）
- `scripts/prepare_files.py` — **其他往来文件、聊天压缩包解压与视频/分享链接提取 + 十类智能分类归档整理** → 自动安全解压聊天 `.zip` 压缩包（兼容 Windows GBK 中文文件名与一层嵌套压缩包），按「业务语义 + 文件类型」将每份文件归入 `<out>/files/<分类目录>/`、写 `<out>/files/manifest.json` 并生成 `<out>/files/文件分类归档清单.md`（`export_chat.py` 也会默认自动调用）

> **默认规则：只要用户要求导出某个会话的聊天记录，就必须完整走「语音转写 + 图片导出 + 其他文件分类归类整理」三大媒体流程**（第 5 节），
> 不能只留 `[语音]` / `[图片]` / 未归类的 `[文件]` 占位。用户明确说"不要语音/跳过图片/跳过文件"时才可省略。
> 图片或文件在微信本地未下载缓存的条目会保留分类标注（并在 `文件分类归档清单.md` 中列明未缓存状态），这是数据源限制，不是漏做。

---

## 1. 环境探测（先跑这个）

```bash
python scripts/find_wechat.py
```

输出平台信息、进程、数据根目录、各账号 `db_storage` 路径及**最近写入时间**（最新的即当前登录账号），并直接给出可复制的 `--db-dir`。

退出码：`0` 可继续 ／ `2` 只有 3.x（本 skill 不适用）／ `3` 微信未运行或找不到目录。

已适配的平台：

| 平台 | 进程 | 4.x 数据根目录（含 `xwechat_files` 的目录） |
|---|---|---|
| Windows | `Weixin.exe`（4.x 主进程）／`WeChat.exe`（3.x 不适用）／`WeChatAppEx.exe`（小程序，非目标） | `%APPDATA%\Tencent\xwechat\config\*.ini` 指向的目录，兜底 `~/Documents` |
| macOS | `WeChat`（`/Applications/WeChat.app/Contents/MacOS/WeChat`，4.x 主进程）／`WeChatAppEx` 等辅助进程非目标 | `~/Library/Containers/com.tencent.xinWeChat/Data/Documents`（内含 `xwechat_files/`） |

macOS 首次使用请先给终端/WorkBuddy 授予**完全磁盘访问权限**（系统设置 → 隐私与安全性 → 完全磁盘访问权限），否则读不到沙盒容器目录。
如果 `xwechat_files` 不在默认容器里，可用 `--wechat-root ~/path/to/xwechat_files的上级目录` 显式指定。

**全程保持微信运行且登录**，密钥只存在于进程内存，退出即失效。

---

## 2. 安装依赖

解密环节**不需要任何第三方 Python 包**：Windows 走系统自带 `bcrypt.dll`（CNG），macOS 走系统自带 CommonCrypto（`libSystem`），均经 ctypes 调用；HMAC/PBKDF2 用标准库 `hashlib`。**数据库解密不要用 pycryptodome / cryptography**——用不上。

导出环节（含语音转写 + 图片解密）需要三个包，用同一个解释器装：

```bash
python -m pip install zstandard pysilk pycryptodome --no-cache-dir
python -c "import zstandard, pysilk; from Crypto.Cipher import AES; print('export deps OK')"
```

`zstandard` 解消息正文的 zstd 压缩，`pysilk` 解微信语音的 SILK_V3，`pycryptodome` 做图片 .dat 的
AES-128-ECB 解密（AES 端只要它，别混进数据库解密）。缺任一，对应环节会 `[NG]` 退出。
注意 pip 默认环境可能与实际 `python` 不一致（本机踩过：装进 base 却用 venv 跑），
**统一用同一个绝对路径的解释器装 + 跑**，上述验证命令通过才继续。

图片里的 `wxgf`（HEVC 封装）转 PNG 需要系统有 **ffmpeg**（带 hevc 解码，`ffmpeg -version` 可跑即可）。
没有 ffmpeg 时会自动回退到 `_h.dat`（高清 PNG）/ `_t.dat`（缩略 JPEG），仍能出图，只是分辨率低一些。
`ffmpeg -hide_banner -codecs | grep hevc` 确认有 hevc 解码器。

### 2.1 Python 3.10+

```bash
python -V || py -V
ls ~/.workbuddy/binaries/python/versions/    # 受管解释器，存在则优先用
```

都没有：优先用 `install_binary` 工具装 Python 3.13，否则从 python.org 安装。
后续命令中的 `python` 一律替换为实际解释器**绝对路径**（受管解释器不要用裸 `python`）。

需 3.10+ 的原因：工具用了 `X | Y` 形式的类型标注。

### 2.2 取密钥工具

```bash
git --version || echo "需先装 git"
git clone --depth 1 https://github.com/TANGandXUE/wcdb-key-tool.git
```

无 git 时下载 zip 解压即可，实际只用到单文件：
- Windows：`wcdb_key_tool_windows.py`
- macOS：`wcdb_key_tool_macos.py`

下载地址：`https://github.com/TANGandXUE/wcdb-key-tool/archive/refs/heads/main.zip`

macOS 额外前置（只需一次，微信自动更新后可能要做一次）：

```bash
xcode-select --install          # 提供 lldb
# 给微信 ad-hoc 重签名去掉 Hardened Runtime（否则 lldb 无法 attach）
sudo codesign --force --deep --sign - /Applications/WeChat.app
# 然后重启微信
```

### 2.3 验证

Windows：

```bash
python -c "import ctypes, hashlib, hmac, sqlite3; ctypes.WinDLL('bcrypt'); print('deps OK')"
python -c "import zstandard, pysilk; from Crypto.Cipher import AES; print('export deps OK')"
python wcdb-key-tool/wcdb_key_tool_windows.py --help
```

macOS：

```bash
python3 -c "import ctypes, ctypes.util, hashlib, hmac, sqlite3; ctypes.CDLL(ctypes.util.find_library('System')); print('deps OK')"
python3 -c "import zstandard, pysilk; from Crypto.Cipher import AES; print('export deps OK')"
python3 wcdb-key-tool/wcdb_key_tool_macos.py --help
```

三条都不报错才继续。第三条是导出/语音/图片环节的依赖检查（`prepare_images.py` 需要 pycryptodome）。

---

## 3. 提取密钥

**Windows**：

```bash
cd wcdb-key-tool
python wcdb_key_tool_windows.py extract \
  --db-dir "<步骤1输出的 db_storage 路径>" \
  --output all_keys.json
```

预期：秒级完成，命中数≈数据库总数。少数 `migrate\*.db`（如 `unspportmsg.db`）取不到属正常，不影响聊天记录。

**macOS**：

```bash
cd wcdb-key-tool
sudo python3 wcdb_key_tool_macos.py extract \
  --db-dir "<步骤1输出的 db_storage 路径>" \
  --output all_keys.json
```

- 需要 `sudo`（`task_for_pid` / lldb attach 权限），并已完成 2.2 的 `xcode-select --install` 和 `codesign` 重签名。
- 首次运行工具会提示：**在微信里退出登录（不是退出微信）→ 重新扫码/密码登录**，以触发 passphrase 重新计算；抓到后会缓存在 `~/.wcdb-key-tool/wechat-passphrase.json`（权限 600），之后复用不必重复登录。
- 4.1.10+ 走「LLDB 断点抓 passphrase → PBKDF2(256000 轮) 派生每个库的 enc_key → HMAC 校验」；老版本自动回退内存扫描。
- 耗时约 30–60 秒（PBKDF2 派生）。

**原理**（Windows 命中为 0 / macOS 校验失败时据此排查）：微信 4.1+ 内存中**没有明文密钥**，只有一个 WCDB passphrase 对象。Windows 工具的做法是定位 `com.Tencent.WCDB.Config.Cipher` 字符串对象 → 沿对象链取 blob → XOR 解码（27 字节掩码）→ 得到 `x'<key><salt>'` → HMAC-SHA512 校验；macOS 在 `CCKeyDerivationPBKDF` 上断点抓 passphrase，再按各库 salt 派生并用 HMAC 校验。

因此**任何依赖"内存里搜 `x'...'` 明文"或"取 salt 相邻 32 字节"的老方案（pywxdump / NTLx-wechat-decrypt / ZedeX 脚本）在 4.1+ 上必然 0 命中**，不要在这些路线上排查。

---

## 4. 解密

Windows：

```bash
python wcdb_key_tool_windows.py decrypt \
  --keys all_keys.json \
  --output decrypted
```

macOS：

```bash
sudo python3 wcdb_key_tool_macos.py decrypt \
  --keys all_keys.json \
  --output decrypted
```

产出明文 SQLite 到 `decrypted/`，按 `message/`、`session/`、`contact/` 等子目录组织
（macOS 上若用了 `extract --decrypt`，默认输出目录是当前目录下的 `decrypted/`，也可再用 `decrypt --output` 指定）。

---

## 5. 检索与导出

### 5.0 按「微信通讯录标签包含关键字」筛出个人客户（CRM 按标签导出必用）

当用户要求“只导出微信通讯录标签包含某些关键字（如 `抖音`、`视频号`、`保险顾问`）的客户聊天记录”时，**严禁使用 `query_messages.py --keywords` 搜索聊天正文，也严禁按 `remark LIKE` 模糊匹配备注名或导出群聊**！必须直接调用 `query_contacts_by_tag.py` 解析 `contact.db`（`contact_label` 表 + `contact.extra_buffer` Protobuf Field 30）：

```bash
# 查看当前微信全部通讯录标签及对应人数
python scripts/query_contacts_by_tag.py --decrypted-dir decrypted --list-tags

# 按微信通讯录标签名「包含关键字」筛出目标个人联系人（默认大小写不敏感包含匹配，
# 例如 --tags "抖音,视频号" 自动命中标签为「抖音」「抖音客户」「抖音高意向」「视频号客户」的个人联系人；
# 输出 JSON 含 match_mode、matched_labels、username/wxid、display_name、matched_tags、all_tags）
python scripts/query_contacts_by_tag.py --decrypted-dir decrypted --tags "抖音,保险顾问" --json

# 如确需按标签名完全一致匹配，可附加 --exact
python scripts/query_contacts_by_tag.py --decrypted-dir decrypted --tags "抖音客户" --exact --json
```

拿到命中联系人的 `username`（`wxid_xxx`）后，直接对 JSON 中返回的全部命中个人联系人逐人按 5.1 节导出到各自独立子目录（不要再二次过滤掉包含关键字的子标签；`export_chat.py` 会自动把 `> 微信标签：...` 写入 `.md` 头部）。

### 5.0a 定时任务 / 重复导出必须「增量合并」且「每次重新解密」（v1.2.3）

- **每次执行都要重新「提取密钥 + 解密」生成最新的 `decrypted/` 快照**，不要复用上一次的 `decrypted/` 目录：快照之后收到的新消息（包括当天消息）在旧快照里根本不存在。`export_chat.py` 检测到快照超过 2 小时会打印 `[WARN] 解密快照生成于 …`，看到该提示必须先重新解密再导出。
- `export_chat.py` 与 `prepare_files.py` **默认增量合并**：本次 `--since` 窗口导出的消息会与客户目录里以前导出的记录（`.chat_history.json`，旧版本则读取已有 `.csv`）按「时间 + 发送人 + 内容」去重合并后再写回 `.md/.csv/.html`；`files/` 里时间窗口之外已归档的往来文件也会保留。所以「每天只导最近 1 天」的定时任务会不断累积历史，**不会覆盖掉以前导出的聊天记录**。
- **严禁**删除/清空客户目录、严禁传 `--overwrite`（仅在用户明确要求「只保留本次导出」时使用）。

### 5.0b 按消息正文关键词检索（仅当用户明确要求搜聊天内容时使用）

```bash
# 先看有哪些会话（不导出正文）
python scripts/query_messages.py --decrypted-dir decrypted \
  --keywords "AI,招聘,HR" --since 2026-07-29 --until 2026-08-12 --list

# 导出前 N 个会话的正文
python scripts/query_messages.py --decrypted-dir decrypted \
  --keywords "AI,招聘,HR" --since 2026-07-29 --until 2026-08-12 \
  --top 10 --out-dir out

# 导出单个会话全部消息（不过滤关键词）
python scripts/query_messages.py --decrypted-dir decrypted \
  --session "53618658790@chatroom" --since 2026-07-29 --out-dir out
```

产出 `out/digest.txt`（按会话分组、时间排序、含发言人）与 `out/matches.json`（结构化，供复查）。

做总结时**以 digest.txt 为唯一事实来源**，每个结论都能回溯到发言人与时间戳，不要凭印象补写。

### 5.1 导出单个会话 + 语音转写（默认必做）

用户说"导出某人/某群的沟通记录"时走这条链路，产出 MD/CSV/HTML 三种格式，
**语音消息一律转成文字写进行内**，不允许只留 `[语音]` 占位。

**第 0 步：拿到会话 username**。用户通常给备注名而不是 wxid，先解析：

```bash
# 方式 A：会话排行里找（label 下面一行就是 username）
python scripts/query_messages.py --decrypted-dir decrypted --list

# 方式 B：直接查备注/昵称
python - <<'PY'
import sqlite3
con = sqlite3.connect(r"decrypted/contact/contact.db")
for row in con.execute("SELECT username,remark,nick_name FROM contact "
                       "WHERE remark LIKE '%关键词%' OR nick_name LIKE '%关键词%'"):
    print(row)
PY
```

**第 1 步：定位发言人映射**。原始 Msg 表的 `real_sender_id` 来自 `message_0.db`
的 `Name2Id.rowid`（不是 FTS 的 name2id！）。"我"= 活跃账号 wxid（如 `<self-wxid>`），
从 `find_wechat.py` 输出的数据目录名 `<self-wxid>_xxxx` 取下划线前部分。

**第 2 步：解码 + 拼接语音**（自动找 media 库的 VoiceInfo，无需手填 chat_id）：

```bash
python scripts/prepare_voices.py --decrypted-dir decrypted \
  --session wxid_xxxxxxxxxxxx12 --out-dir out
```

产出 `out/voice_wav/`（逐条 WAV + index.json）、`out/voice_days/`
（按天拼接的长 WAV + manifest.json + 待转录清单.txt）。
实测 373 条语音共 85.8 分钟，解码约数秒。
脚本自动识别两种语音体：老格式 `#!SILK_V3`（pysilk 解码）和新版 `#!OPUS_RAW_V1`
（13B magic + 3B 头 + 循环[2B LE 包长 + opus 包]；脚本封成 Ogg Opus 后交 ffmpeg 解码）。
多个候选 media 库时自动取 `VoiceInfo` 行数最多的那个（避免误选只有 1 条语音的 `biz_media_0.db`）。

**第 3 步：逐天转录**。对 `voice_days/YYYY-MM-DD.wav` 逐个调用 `AudioTranscribe` 工具
（WorkBuddy 内置，脚本无法自行调用，必须由 agent 逐个提交）。把返回的带时间戳文本
原样写入 `voice_days/trans_YYYY-MM-DD.txt`，**保留 `[分:秒,分:秒,speaker]` 行首**：

```
[0:0.220,0:6.470,0]  就是像他丈母娘的这种，他是住院了嘛。
[0:7.360,0:11.510,0] 然后他这半年都没有出来，他的这个场景是不是就是？
```

一天一条语音也要转；语音多的天（如 80 条）转录文本很长，用 Write 工具落盘，
不要在命令行里拼长字符串。网络波动导致超时就重试该文件。

> 拼接原理：每条语音间插 1.6 秒静音，manifest.json 记录每条在长音频中的起止秒数。
> 转录后按"片段中点落入哪条语音区间"回填；短语音有 ±0.5s 容差与重叠兜底。
> 该算法实测 373/373 全部命中，零缺失、无串段。

**第 4 步：图片解密 + 与消息配对**（默认必做，细节见 5.2）：

```bash
python scripts/prepare_images.py --decrypted-dir decrypted \
  --session wxid_xxxxxxxxxxxx12 --out-dir out --self-wxid <self-wxid>
```

产出 `out/images/*.png|jpg` + `out/images/manifest.json`（local_id → 图片文件）。
会打印 `图片消息: 269 | 已导出: 37 (md5 25 / length 12) | 本地无缓存: 232`——
**没缓存的那部分（本地没图片文件）是常态**，微信只缓存看过的一部分图，保留 `[图片]` 占位即可，不是失败。

**第 5 步：其他往来文件提取与分类归类整理**（默认必做，细节见 5.3）：

```bash
python scripts/prepare_files.py --decrypted-dir decrypted \
  --session wxid_xxxxxxxxxxxx12 --out-dir out --self-wxid <self-wxid>
```

自动扫描会话中的文件消息（`base==49, sub==6`）、本地缓存视频消息（`base==43`）与分享链接/小程序/合并转发记录，结合**文件名 + XML 描述 + 前后相邻聊天上下文 + 文件后缀**双层规则自动归入 `<out>/files/<分类目录>/`，并生成 `<out>/files/manifest.json` 与 `<out>/files/文件分类归档清单.md`（若漏跑此步，`export_chat.py` 也会默认自动触发执行）。

**第 6 步：导出并回填语音转写 + 内嵌图片 + 内嵌分类文件链接**：

```bash
python scripts/export_chat.py --decrypted-dir decrypted \
  --session wxid_xxxxxxxxxxxx12 --out-dir out \
  --name 张三 --self-wxid <self-wxid> --trans-dir out/voice_days
```

`--trans-dir` 一给，语音行变为 `[语音 8″] 转写：…`。
图片 manifest 缺省自动读 `<out-dir>/images/manifest.json`（也可 `--images-dir` 显式指），
往来文件 manifest 缺省自动读/刷新 `<out-dir>/files/manifest.json`：
- 图片消息（MD）：`![图片](images/xxx.png)`
- 往来文件（MD）：`[文件·方案与计划书: 一家三口方案.xlsx](files/方案与计划书/20261220_163500_我_一家三口方案.xlsx)`（未下载原件则标注 `[文件·体检与医疗] 体检报告.pdf`）
- 分享链接（MD）：`[链接: 文章或条款标题](https://...)`
- HTML：气泡内直接显示图片或带分类角标的可点击文件链接

产出 `out/与<name>聊天记录.md / .csv / .html` + `out/files/文件分类归档清单.md` + `out/转写统计.txt`。
核对 `转写统计.txt` 里"转写缺失"必须为 0、图片与往来文件分类统计能与 `prepare_images.py` / `prepare_files.py` 输出对齐。

> **speaker 编号不可信**：`AudioTranscribe` 的 `[0]`/`[1]` 是它自己分的声轨，
> 与真实说话人不一定一致。发言人一律以消息表的 `real_sender_id` 为准，
> 转录只取文字内容。`export_chat.py` 已按此实现。

**加速经验**：优先按天拼接批量转录，不要逐条语音上传——373 条逐条上传要几百次调用，
按 14 天拼接只需 14 次，且时间戳能精确还原到每条。

### 5.2 图片导出细节（全是踩过的坑）

**文件在哪**

- attach：`<微信数据根>/xwechat_files/<账号>/msg/attach/<md5(session)>/<YYYY-MM>/Img/`
  - Windows 根：`%APPDATA%\Tencent\xwechat\config\*.ini` 指向的目录 / `D:\WeChat\信息存储` / `~/Documents`
  - macOS 根：`~/Library/Containers/com.tencent.xinWeChat/Data/Documents`（即其下 `xwechat_files/`）
  - （`md5(session)` 与消息表 `Msg_<md5>` 同源；9 月的图可能在 `Rec/<hash>/Img/0`、`0_t` 这种命名里，不在本脚本范围）
- 账号目录名形如 `<wxid>_<4位hex>`（Windows 如 `abcd1234_8ea7`，macOS 如 `wxid_xxxx_a91a`）。
  **解密/配图用的 `--self-wxid` 与消息表 username 都是去掉 `_4位hex` 后缀后的 wxid**；脚本会自动剥离，
  但 `prepare_images.py` 的账号目录查找不受后缀影响。
- 每个图 3 个文件：`<base>.dat`（原图）、`<base>_h.dat`（高清）、`<base>_t.dat`（缩略）——`<base>` 是 32 位 hex，
  **不是**消息 XML 里的 `md5`
- 图片消息：`(local_type & 0xFFFFFFFF) == 3`，内容解压后是
  `<img aeskey="…" md5="…" length="…" cdnthumbwidth="…">` 的 XML

**V2 .dat 解密**

- 头 15 字节：`07 08 56 32 08 07` ＋ u32 `aes_size` ＋ u32 `xor_size` ＋ `01`
- 正文：`[AES-128-ECB 密文, aes_size 向上取整到 16B]` ＋ `[明文中间段]` ＋ `[XOR 尾段]`
- KEY：`aes_key = md5(str(数字code) + self_wxid)[:16]` 的 ASCII 字节；`xor_key = code & 0xFF`
- 数字 code 来源（`key_<数字>_*.statistic` 文件名里的数字段）：
  - Windows：`%APPDATA%\Tencent\xwechat\*\kvcomm\key_<code>_*.statistic`
  - macOS：`~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/{net,ilink,net_1}/kvcomm/key_<code>_*.statistic`
    （部分安装还有 `Data/Library/Caches/com.tencent.xinWeChat/.../kvcomm` 镜像）
  - 可显式传 `--uin <code>` 跳过自动探测
- 解出来：原图通常是 `wxgf`（微信自研，内含 HEVC Annex-B）；`_h` 常直接是 PNG；`_t` 直接是 JPEG

**wxgf 的坑（重点）**

- `wxgf` 头 40 字节后，从首个 `00 00 00 01` 起是 HEVC 流
- **不少 wxgf 有 2 帧**：第 1 帧空白占位，第 2 帧才是真图。只解第 1 帧得全白图（实测 26 张里 10 张是 2 帧）
- 处理：ffmpeg 解**全部帧**，取文件最大的一帧（脚本 `_ffmpeg_hevc_to_png` 已实现）

**怎么和消息配对**

- **主键：消息 XML 的 `length` == 解密后 wxgf 字节数**（实测 10 月 36/36、11 月 1/1，零错配）
- 次键：`md5` == md5(解出的 wxgf)（部分命中，可交叉验证；只靠 md5 会漏一半）
- 别按“数量对得上”硬配同名同秒，会错位

**产出约定**

- 文件名 `<YYYYMMDD_HHMMSS>_<我|对方>.<png|jpg>`（同秒同人自动 `_2`）
- `manifest.json`：`{"images": {"<local_id>": {"file","src","match","w","h","md5"}}, "stats": {...}}`
- 重复跑幂等：按旧 manifest 清掉旧图再生成
- 只导本地有缓存的图；`no_local_cache` 的保留 `[图片]` 占位

### 5.3 其他往来文件提取、压缩包自动解压与分类归档整理细节（`prepare_files.py` · v1.2.7）

除了语音转文字与图片解密，微信会话中双方互发的 PDF、Word、Excel、PPT、**`.zip` 客户资料压缩包**、视频及分享链接都必须自动提取并按类别归档整理：

**本地原件位置（明文未加密）**
- 往来文件：`<微信数据根>/xwechat_files/<账号>/msg/file/<YYYY-MM>/`（兼容 `FileStorage/File/` 与 `msg/attach/<md5>/<YYYY-MM>/File/`）
- 往来视频：`<微信数据根>/xwechat_files/<账号>/msg/video/<YYYY-MM>/*.mp4`（默认提取 `<= 50MB` 的本地已缓存视频，可通过 `--max-video-mb` 调整）
- 配对策略：优先 `totallen`（字节大小）+ `md5` 精确校验，兼顾微信重名文件自动加 `(1)` 后缀场景，零误配。

**聊天 `.zip` 压缩包强制自动解压与逐个分类存放规则（严禁传 `--no-unzip`）**
- 当聊天中出现客户发送的 `.zip` 压缩包（例如 `本人保单.zip`、`本人体检报告.zip`、`全家资料.zip`）时，`prepare_files.py` **默认自动安全解压**（兼容 Windows GBK/GB18030 中文文件名与一层嵌套 `.zip`，自动跳过 `__MACOSX` / `._*` / `0` 字节空文件）；
- 压缩包内**每一份文件**会按「内层文件名业务语义 → 内层子目录业务语义 → 父压缩包业务类别 → 文件扩展名」独立识别并分别存放到对应分类子目录：
  - 保单 PDF / 保险明细表格 → `files/保单与核保理赔/`
  - 体检报告 / 病历 / 影像截图 → `files/体检与医疗/`
  - 保障方案 / 计划书 / 测算表 → `files/方案与计划书/`
  - 身份证 / 在职证明 / 流水等 → `files/身份与资质证件/`
- 仅软件代码包（含大量 `.py`/`.js`/`SKILL.md`）或加密/损坏压缩包会保留原 `.zip` 在 `files/压缩包与附件/`，普通客户资料 `.zip` 解压完成后**不保留未解压的原 `.zip` 冗余文件**；
- **历史旧 `.zip` 自动补解压**：若客户目录 `<out>/files/` 下存在此前旧版本（如 v1.2.4）遗留的未解压客户 `.zip`，无论是再次运行 `prepare_files.py` 还是独立执行 `python3 scripts/prepare_files.py --unpack-existing-only --out-dir "<客户目录>"`，都会自动完成补解压、按类分配、清理只读原 `.zip` 并刷新 `manifest.json` 与 `文件分类归档清单.md`。

**十类双层自动归档体系（优先按文件名/描述/前后聊天上下文的业务语义归类，兜底按文件形态归类）**

| 分类目录名 | 分类 Key | 归入规则（示例） |
|---|---|---|
| `体检与医疗` | `medical` | 体检报告、门诊/住院/出院病历、超声/CT/核磁/病理/血常规/甲功/结节复查单（含压缩包内解压出的体检图片/PDF） |
| `保单与核保理赔` | `policy` | 电子保单、保险合同、批单、家庭保险明细、产品条款、健康告知、核保结论、理赔回执（含压缩包内解压出的保单文件） |
| `方案与计划书` | `proposal` | 家庭保障配置方案、计划书、建议书、保费测算表、产品对比表、预算规划等 |
| `身份与资质证件` | `identity_cert` | 身份证、户口本、出生证明、在职/收入证明、银行流水、营业执照、执业证书等 |
| `合同与财务票据` | `contract_finance` | 合作协议、合同、电子发票、收据、报价单、账单、付款回单、完税证明等 |
| `表格与数据` | `spreadsheet` | 未命中特定业务语义的 `.xlsx / .xls / .csv / .tsv / .numbers` 表格数据 |
| `演示与讲义` | `presentation` | `.pptx / .ppt / .key` 课件与演示文稿 |
| `文档与资料` | `document` | 通用 `.pdf / .docx / .doc / .txt / .md / .rtf / .ofd` 文档资料 |
| `音视频与媒体` | `media_av` | 会话本地缓存视频消息及 `.mp4 / .mov / .mp3 / .m4a / .wav` 音视频文件 |
| `压缩包与附件` | `archive_other` | 无法自动解压的加密压缩包、软件代码包或 `.rar / .7z / .tar / .gz` 等其他附件 |

**产出结构（幂等更新，自动拆解压缩包并归入对应分类子目录）**
- `<out>/files/<分类目录>/<YYYYMMDD_HHMMSS>_<我|对方>_<原文件名>`（解压自 `.zip` 的文件命名为 `<YYYYMMDD_HHMMSS>_<我|对方>_<压缩包名>__<子路径文件名>`）
- `<out>/files/文件分类归档清单.md`（按十类分组汇总发送时间、发送方向、原件相对链接、解压来源标注、文件大小、未缓存标记及聊天上下文，末尾附分享链接与合并转发清单）
- `<out>/files/manifest.json`（供 `export_chat.py` 内嵌分类链接及 CRM 知识库 `客户档案` 自动按类归档）

---

## 6. 数据库结构参考（自行写查询时用）

解密后为 WCDB 风格，表名与 ID 均做过哈希/映射：

| 需要什么 | 位置 |
|---|---|
| **消息正文** | `message_fts.db` 的 `message_fts_v4_*` 表，`acontent` 列已是解码后文本 |
| 会话 / 发言人 ID 还原 | `message_fts.db` 的 `name2id` 表，**rowid** ↔ username |
| 群名 / 好友名 | `contact.db` 的 `contact` 表，优先 `remark` 再 `nick_name` |
| 会话列表与末条预览 | `session.db` 的 `SessionTable`（`summary` = 末条预览） |
| 原始消息表 | `message_*.db` 的 `Msg_<md5(username)>`，正文是 protobuf blob |
| **原始表发言人 ID** | **`message_*.db` 的 `Name2Id.rowid` ↔ `user_name`**（`real_sender_id` 用它） |
| **语音归属 / 数据** | **`media_*.db` 的 `Name2Id.rowid` ↔ `user_name`；`VoiceInfo.chat_name_id` 关联它，原始 SILK 在 `voice_data`** |
| **图片消息 / 配对** | `message_*.db` 的 Msg 表，`(local_type & 0xFFFFFFFF)==3`；解压后 XML 的 `md5`（图 md5）、`length`（=解密后 wxgf 字节长，配对主键） |
| **图片文件 / 解密** | `xwechat_files/<账号>/msg/attach/<md5(session)>/<YYYY-MM>/Img/*.dat`（V2 容器）；数字 code 在 kvcomm 的 `key_<code>_*.statistic` 文件名（Windows 在 `%APPDATA%\Tencent\xwechat\*`，macOS 在沙盒容器 `Data/Documents/app_data/*/kvcomm`） |

三套 ID 不要混：FTS 的 `session_id/sender_id` 用 `message_fts.db.name2id`；
原始 `Msg_*` 表的 `real_sender_id` 用 `message_0.db.Name2Id`；
语音 `VoiceInfo.chat_name_id` 用 `media_0.db.Name2Id`。三张表 rowid 互不相同，
实测同一 wxid 在三边分别是 105 / 46 / 23。

三个已踩过的坑，写查询时务必注意：

1. **正文表是分片的**：`message_fts_v4_0` ~ `_3` 四张，实测共 24 万行而第一张仅 3.8 万行。只读第一张会漏掉 ~84% 消息，表现为"某个明明很活跃的群一条都搜不到"。必须全部遍历合并，并跳过 FTS5 影子表（`_data` / `_idx` / `_docsize` / `_config` / `_content`）。
2. **ID 映射只认 `message_fts.db` 的 `name2id`**：不要用 `message_resource.db` 的 `ChatName2Id` / `SenderName2Id`，那两张表只覆盖部分会话，高位 ID 会解析成 `?sid1234`。
3. **群名不要取 `SessionTable.summary`**：那是最后一条消息预览，拿来当群名会得到一堆聊天内容片段。
4. `create_time` 为 Unix 秒。
5. **同一会话的消息分散在多个 `message_N.db` 分片里**（实测某联系人 3 月的消息在 `message_13.db`、12 月的消息在 `message_14.db`）。只读第一个命中的分片会导致近期消息「无消息」。v1.2.1 起所有导出脚本统一通过 `scripts/msg_shards.py` 合并全部分片；各分片 `local_id` 会重复，manifest 键统一为 `<分片文件名>:<local_id>`，发言人用**同一分片**的 `Name2Id` 解析。

---

## 7. 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 找不到 `Weixin.exe`（Win） / `WeChat` 进程（mac） | 微信未运行 / 版本是 3.x | 启动并登录微信；3.x 改用 pywxdump |
| macOS 找不到数据目录 | 终端无「完全磁盘访问权限」/ 数据被移走 | 系统设置 → 隐私与安全性 → 完全磁盘访问权限 给终端/WorkBuddy；或 `--wechat-root` 显式指定含 `xwechat_files` 的目录 |
| macOS 提取密钥 attach 被拒 / `task_for_pid` 失败 | 微信带 Hardened Runtime / SIP 限制 | `sudo codesign --force --deep --sign - /Applications/WeChat.app` 后重启微信；`xcode-select --install` 确保有 lldb；不要用裸 python，用 `sudo python3` |
| macOS 提取密钥卡在等待登录 | 首次需触发 passphrase 重新计算 | 按工具提示在微信里「退出登录」（不是退出微信）再重新登录；抓到后会缓存到 `~/.wcdb-key-tool/wechat-passphrase.json` |
| macOS 升级微信后再次提取失败 | 自动更新恢复了 Hardened Runtime | 重新执行一次 `sudo codesign --force --deep --sign - /Applications/WeChat.app` 并重启微信 |
| extract 命中 0（Win） | 微信版本高于工具适配，WCDB 对象偏移变了 | 看工具打印的 needle→node→candidate 计数，判断链条断在哪一步；needle 为 0 说明特征串没找到，需按新版本调偏移 |
| extract 命中但 decrypt 报 HMAC 失败 | 密钥与该库不匹配 / 库正被写入 | 重跑 extract；必要时复制 db 到别处再解 |
| 找不到 `*fts*.db` | 解密未成功或输出目录给错 | 检查 `decrypted/` 是否真有文件 |
| 活跃群搜不到消息 | 只扫了第一张 FTS 分片 | 见第 6 节坑 1 |
| 会话名显示为 `?sid1234` | ID 映射表用错 | 见第 6 节坑 2 |
| 群名是一段聊天内容 | 误用 `summary` 当名字 | 见第 6 节坑 3 |
| `ImportError: No module named Crypto` | 图片解密缺 pycryptodome（数据库解密不用它） | `python -m pip install pycryptodome --no-cache-dir`（`prepare_images.py` 需要） |
| 图片只有 `[图片]` 占位 | 没跑 `prepare_images.py` / manifest 不在 `<out>/images/` / 本地没缓存 | 按 5.2 跑 `prepare_images.py`；对照 `图片消息 / 已导出 / 本地无缓存` 三数；无缓存部分只能留占位 |
| `prepare_images` 说图片密钥验证失败 | `--self-wxid` 带了 `_4位hex` 后缀 / code 不对 / kvcomm 为空 | 用干净的 wxid（如 `wxid_xxx`，不要 `wxid_xxx_a91a`）；`--uin <数字code>` 显式指定；Windows 看 `%APPDATA%\Tencent\xwechat\*\kvcomm`，macOS 看容器 `Data/Documents/app_data/*/kvcomm` 下是否有 `key_*.statistic` |
| 图片解出来全白 | wxgf 有 2 帧，只取了第 1 帧 | 取全部帧、取最大帧（脚本已实现） |
| 图片漏配 / 错位 | 只按 md5 匹配 | 主键用 `length == len(wxgf)`，md5 只作交叉验证 |
| `WinDLL('bcrypt')` 失败（仅 Win） | 非 Windows 或系统组件缺失 | macOS 不需要它（用 CommonCrypto）；Windows 检查系统完整性 |
| macOS 报 `No module named pysilk` / `Crypto` | pip 装到了系统 python 而非当前解释器 | 用同一个 `python3 -m pip install zstandard pysilk pycryptodome --no-cache-dir` 并验证 |
| macOS 上图片/语音读取报 Permission denied | TCC 沙盒权限 | 给终端/WorkBuddy「完全磁盘访问权限」后重试 |
| `TypeError: unsupported operand ... |` | Python < 3.10 | 换 3.10+ 解释器 |
| bash 里 `powershell -Command` 被拦 | 沙箱策略 | 改用专用 PowerShell 工具调用 |
| 若 pip 装包抛 `OSError` | 沙箱清缓存 | 加 `--no-cache-dir` |
| `import zstandard` / `import pysilk` 失败 | 装到了另一个 Python 环境 | 用同一个绝对路径解释器 `-m pip install` 并验证 |
| 语音导出只有 `[语音]` 占位 | 没跑 `prepare_voices.py` / 没转录 / 没传 `--trans-dir` | 按 5.1 节走完整链路，核对 `转写统计.txt` 缺失为 0 |
| `prepare_voices` 报找不到会话 | 传了备注名而非 username；或误选了 `biz_media_0.db` | `--session` 用 wxid/完整 `@chatroom`；脚本已改为取 `VoiceInfo` 最多的库，旧版需手动指定 |
| 语音解码全失败 | 微信版本变化 / 语音体无 `#!SILK_V3` 头 | 打印 `voice_data[:40]` 确认 MAGIC 位置；若为 `#!OPUS_RAW_V1` 需 ffmpeg（新版脚本已支持） |
| OPUS 语音解码失败 | 系统无 ffmpeg | 安装带 opus 解码器的 ffmpeg（`ffmpeg -codecs | grep opus`） |
| 转写串段 / 缺失 | `trans_*.txt` 缺行首时间戳，或天数文件没写全 | 保留 `[起,止,speaker]` 行首；确认每天都落盘 |

---

## 8. 加密参数（需自行实现解密时）

SQLCipher 4 变体，AES-256-CBC + HMAC-SHA512：

- `page_size = 4096`，`reserve = 80`（IV 16 + HMAC 64）
- `salt` = 每个 db 文件 page1 的前 16 字节
- 逐页解密 IV = `page[4016:4032]`，即 `PAGE_SZ - RESERVE : PAGE_SZ - RESERVE + 16`
- MAC key 派生：`PBKDF2-HMAC-SHA512(enc_key, salt XOR 0x3a, iter=2, dklen=32)`
- 校验密钥是否正确：**只信 HMAC 校验**，不要用"解出的头是不是 `SQLite format 3\0`"当唯一判据

---

## 9. 合规边界

仅限用户本机、用户自己的账号、且用户明确要求时操作。不读取与任务无关的会话，不将聊天内容传给第三方服务，不在产出里留存无关个人隐私信息。
