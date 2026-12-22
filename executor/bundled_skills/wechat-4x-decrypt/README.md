# 微信 4.x 聊天记录导出 Skill

> **skill 出品 · 周一 · 皮皮未来**

一个面向 AI Agent（WorkBuddy / Claude Code / Codex 等）的跨平台 Skill：在 **Windows 或 macOS 本机**解密 **微信 4.x**（Windows `Weixin.exe` / macOS `WeChat.app`、`xwechat_files`、`db_storage`）的本地数据库，检索会话，并把单个会话导出成 **Markdown / CSV / HTML**，同时完成：

- **语音消息自动转文字**（SILK_V3 与新版 OPUS_RAW_V1 均支持）
- **图片消息解密并内嵌回原消息位置**（`.dat` V2 → PNG/JPG）
- **其他往来文件自动提取与十类智能分类归档整理**（PDF / Word / Excel / PPT / 视频 / 压缩包 / 分享链接 → 按业务语义与文件类型自动归入 `files/<分类目录>/` 并生成 `files/文件分类归档清单.md`）

> ⚠️ 仅支持 **Windows / macOS + 微信 4.x**。微信 3.x 请改用 [pywxdump](https://github.com/xaoyaoo/PyWxDump)。
> ⚠️ 全流程需保持微信运行且已登录——密钥只存在于进程内存，退出即失效。

---

## 合规边界

仅限用户本机、用户自己的账号、且用户明确要求时操作。不读取与任务无关的会话，不将聊天内容传给第三方服务，不在产出里留存无关个人隐私信息。

---

## 安装

**方式一：作为 Skill 使用**——把整个 `wechat-4x-decrypt/` 目录复制到你的 Agent skill 目录（目录名即 skill 名）：

```bash
# WorkBuddy 用户级
<解压目录>/wechat-4x-decrypt -> ~/.workbuddy/skills/wechat-4x-decrypt

# Claude Code / Codex
<解压目录>/wechat-4x-decrypt -> ~/.claude/skills/wechat-4x-decrypt
```

**方式二：作为 WorkBuddy 插件使用**——如拿到的是插件包（含 `.workbuddy-plugin/plugin.json`），将整个插件目录放到 `~/.workbuddy/plugins/marketplaces/workbuddy-plugins-local/` 下即可在「我的插件」中看到。

### 依赖

- **Python 3.10+**（脚本使用了 `X | Y` 类型标注）
- 导出链路需要以下第三方包，用**同一个解释器**安装并验证：

```bash
python -m pip install zstandard pysilk pycryptodome --no-cache-dir
python -c "import zstandard, pysilk; from Crypto.Cipher import AES; print('export deps OK')"
```

| 依赖 | 用途 |
|---|---|
| `zstandard` | 解压消息正文的 zstd 压缩 |
| `pysilk` | 解码老格式 SILK_V3 语音 |
| `pycryptodome` | 图片 `.dat` 的 AES-128-ECB 解密（数据库解密不用它） |
| **ffmpeg**（系统命令） | 新版 OPUS 语音解码、`wxgf`(HEVC) 图片转 PNG；`ffmpeg -version` 可跑即可 |

- **数据库解密**零第三方依赖：Windows 走系统自带 `bcrypt.dll`（CNG），macOS 走系统自带 CommonCrypto（`libSystem`），HMAC/PBKDF2 用标准库。
- **密钥提取工具**不随包分发，运行时按 SKILL.md 第 2.2 节获取：
  `git clone --depth 1 https://github.com/TANGandXUE/wcdb-key-tool.git`（只用到 `wcdb_key_tool_windows.py` / `wcdb_key_tool_macos.py`）。

### macOS 额外前置

```bash
xcode-select --install
sudo codesign --force --deep --sign - /Applications/WeChat.app   # 去 Hardened Runtime，微信更新后可能需重做
# 重启微信；并给终端/WorkBuddy 授予「完全磁盘访问权限」
```

首次提取密钥需在当前终端用 `sudo python3` 运行工具，并在微信里**退出登录再重新登录**一次以触发 passphrase 捕获（之后会缓存，不必重复）。

---

## 快速流程

完整步骤、参数与踩坑细节见 [`SKILL.md`](./SKILL.md)。概览：

```bash
# 1. 探测环境（微信版本 / 进程 / 数据目录 / 活跃账号）
python scripts/find_wechat.py

# 2. 提取密钥 → 解密（在 wcdb-key-tool 目录下）
#    Windows:
python wcdb_key_tool_windows.py extract --db-dir "<db_storage>" --output all_keys.json
python wcdb_key_tool_windows.py decrypt --keys all_keys.json --output decrypted
#    macOS（首次需先完成上面的 codesign + 退出重登）:
sudo python3 wcdb_key_tool_macos.py extract --db-dir "<db_storage>" --output all_keys.json
sudo python3 wcdb_key_tool_macos.py decrypt --keys all_keys.json --output decrypted

# 3. 列出会话，找到要导出的 username（如 wxid_xxx / xxx@chatroom）
python scripts/query_messages.py --decrypted-dir decrypted --list

# 4. 准备语音（按天拼接为长音频 + 待转录清单）
python scripts/prepare_voices.py --decrypted-dir decrypted \
  --session <session> --out-dir out

# 5. 逐天调用 AI 的音频转写能力，把带时间戳文本写入
#    out/voice_days/trans_YYYY-MM-DD.txt（保留 [起,止,speaker] 行首）

# 6. 解密并配对图片
python scripts/prepare_images.py --decrypted-dir decrypted \
  --session <session> --out-dir out --self-wxid <你的 wxid>

# 7. 提取其他往来文件并按业务/类型自动分类归档（export_chat.py 也会默认自动执行）
python scripts/prepare_files.py --decrypted-dir decrypted \
  --session <session> --out-dir out --self-wxid <你的 wxid>

# 8. 导出（MD / CSV / HTML，自动回填语音转写 + 内嵌图片 + 内嵌分类文件链接）
python scripts/export_chat.py --decrypted-dir decrypted \
  --session <session> --out-dir out --name 备注名 \
  --self-wxid <你的 wxid> --trans-dir out/voice_days
```

产出：

```
out/
├── 与<备注名>聊天记录.md / .csv / .html
├── 转写统计.txt
├── voice_wav/        # 逐条解码后的 WAV + index.json
├── voice_days/       # 按天拼接的长音频 + manifest.json + trans_*.txt
├── images/           # 解密后的图片 + manifest.json
└── files/            # 按十类自动归档的往来文件子目录（体检与医疗 / 方案与计划书 / 保单与核保理赔 / …）+ 文件分类归档清单.md + manifest.json
```

`转写统计.txt` 中「转写缺失」应为 0；「已内嵌图片」与 `prepare_images.py` 报告的「已导出」一致；本地未缓存的图片保留 `[图片]` 占位（微信只缓存看过的一部分图，属正常）。

---

## 脚本清单

| 脚本 | 作用 |
|---|---|
| `scripts/find_wechat.py` | 自动探测微信版本、进程、数据目录、活跃账号（纯标准库） |
| `scripts/query_contacts_by_tag.py` | 从 `contact.db` 按微信通讯录标签包含关键字筛出目标个人联系人（支持 `--exact`，纯标准库） |
| `scripts/query_messages.py` | 在解密结果中按关键词/时间窗列出会话与检索导出（纯标准库） |
| `scripts/prepare_voices.py` | 解码语音（SILK_V3 ↔ OPUS_RAW_V1）→ 按天拼接长音频 + 时间戳清单 |
| `scripts/prepare_images.py` | 图片 `.dat` V2 解密 → 转 PNG/JPG → 与消息配对写 manifest |
| `scripts/prepare_files.py` | 其他往来文件/视频/链接提取 → 按十类业务与文件形态归入 `files/<分类>/` 并生成 `文件分类归档清单.md` |
| `scripts/export_chat.py` | 导出单会话完整记录（MD/CSV/HTML），回填语音转写、内嵌图片与分类文件链接 |

---

## 核心参数速查

- **三套 ID 映射不要混**：FTS 的 `session_id/sender_id` 用 `message_fts.db.name2id`；原始 `Msg_*` 表的 `real_sender_id` 用 `message_0.db.Name2Id`；语音 `VoiceInfo.chat_name_id` 用 `media_0.db.Name2Id`。
- **图片 `.dat` V2**：15B 头（`07 08 56 32 08 07` + u32 `aes_size` + u32 `xor_size` + `01`）；密钥 `aes_key = md5(str(code) + self_wxid)[:16]`、`xor_key = code & 0xFF`；数字 code 从 kvcomm 的 `key_<code>_*.statistic` 文件名取（Windows `%APPDATA%\Tencent\xwechat\*\kvcomm`，macOS 沙盒容器 `Data/Documents/app_data/*/kvcomm`），`self_wxid` 是去掉账号目录 `_4位hex` 后缀后的 wxid。
- **图片配对**：主键是消息 XML 的 `length` == 解密后 wxgf 字节数，`md5` 仅作交叉验证。
- **语音格式**：`#!SILK_V3`（pysilk）/ `#!OPUS_RAW_V1`（封 Ogg 交 ffmpeg）。拼接时相邻语音间插 1.6s 静音，转写结果按片段中点回填。

更细的字段、报错排查见 `SKILL.md` 第 5–8 节。

---

## 许可

MIT License，详见 [LICENSE](./LICENSE)。本包仅包含脚本与文档，不含任何密钥、聊天内容或第三方工具源码。
