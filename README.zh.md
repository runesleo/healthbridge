# HealthBridge

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

[English](README.md) · **中文**

把 Apple Watch 的数据从 iPhone 加密同步到已配对的 Mac 接收端，可按需自动触发，不经过 HealthBridge 自营云中转。

> **让 AI 帮你装：**「按照 https://github.com/runesleo/healthbridge/blob/main/install.md 的官方说明，在这台电脑上安装 HealthBridge。」

> **测试版状态：** 已有面向受邀人员的 TestFlight 版本，但尚未核实公开 App Store 安装渠道或开放的 TestFlight 招募链接。安装前先看[安装方式](install.md)。

## 你能得到什么

- **每天自动导出**：步数、活动消耗、锻炼分钟、心率（平均/最高）、静息心率、HRV、步行心率、睡眠（总时长/深睡/REM）、血氧、呼吸频率、最大摄氧量、血压、体重，以及每一次训练的类型、时长、消耗、心率和距离
- **每日作息**：每天的文件里有入睡和起床时间、夜里醒来、喝水、日照时长和心情（「心理状态」，iOS 18+）；手机上的「今天」页和 **Apple Watch** 口述记录，点一下或说一句就能记喝水、吃饭、心情和打卡
- **完整历史**：点一下就把「健康」里所有历史补传过来，一直回到你有记录的第一天
- **不用管它**：手表同步了新训练，iOS 会在后台叫醒 App 自动发；Mac 按天存成 JSON
- **一份能直接看的档案**：Markdown 文件，按年、按月汇总，外加每次训练的明细，中英文可选
- **给任何 AI 的健康背景**：`context` 输出一页 Markdown（各项基线、近 7 天 vs 基线、异常日、逐年长期趋势、训练量），贴给 ChatGPT、Claude、DeepSeek 或本地模型都行
- **隐私优先**：健康数据先在手机上加密，再发往你配置的接收端（通常是同一 Wi-Fi 下的 Mac），不经 HealthBridge 云中转；TestFlight 的诊断数据另见下文

## 它是怎么工作的

```text
Apple Watch ──同步──▶ iPhone「健康」──▶ HealthBridge App ──AES-256-GCM──▶ 家里 Wi-Fi ──▶ Mac 接收端
                                                                                        ├─ data/2026-10-22.json …
                                                                                        └─ archive.md
```

苹果不允许任何东西通过网络直接读手表数据。唯一的出口是 iPhone 上的「健康」，而且只有装在这台手机上、你授权过的 App 能读。HealthBridge 就是这个小 App，再加上 Mac 上的一个接收端。

**一天的输出**（`data/2026-10-22.json`，数字为示意）：

```json
{
  "date": "2026-10-22",
  "steps": 8000,
  "active_kcal": 600.0,
  "exercise_min": 60,
  "heart_rate_avg": 75,
  "heart_rate_max": 150,
  "resting_hr_avg": 55,
  "workouts": [{ "type": 48, "minutes": 60.0, "active_kcal": 400, "hr_avg": 120, "hr_max": 150, "km": 3.0 }]
}
```

## 需要什么

- 一台有「健康」数据的 iPhone（受邀 TestFlight 版需要 iOS 17.0+）；使用手表功能需兼容的 Apple Watch（源码目标为 watchOS 10.0+）
- 接收端需要一台 iPhone 能连通的 Mac，以及 Python 3.9+、`cryptography`
- **仅自行编译 iPhone App 时需要：** Xcode、`xcodegen`（`brew install xcodegen`），并在 Xcode 登录 Apple ID；免费签名可能每 7 天需要重装
- **健康数据隐私：** 接收端只接受匹配共享密钥的加密数据；密钥存在 `~/.config/healthbridge/config.json`（权限 600），自行编译时还写入不进 git 的 `ios/HealthBridge/Config.swift`。接收地址可修改，因此应保持在可信网络。手表语音在 iPhone 本机转写

**TestFlight 隐私另算：** Apple 会收集测试期间的崩溃诊断、使用统计、测试者资料（包括邮箱）及主动提交的反馈；这些信息可能与测试者身份关联并提供给开发者。**授权健康数据前先核对预设接收地址**，它未必是你自己的 Mac。反馈和截图不要包含敏感健康数值。详见 [Apple 的 TestFlight 隐私说明](https://testflight.apple.com/)。

## 安装方式

| 用户 | iPhone / Apple Watch 安装 | Mac 接收端 |
|------|--------------------------|------------|
| 受邀 TestFlight 测试者 | 在 iOS 17.0+ 的 iPhone 上打开邀请，进入 TestFlight 接受并安装；如提供兼容手表版，可在 TestFlight 的 App Details 安装 | 必须已经与该测试包**使用同一密钥**；仅安装测试版不能给一台新 Mac 自动配对 |
| 自行编译者 | 按下方 Xcode 步骤签名安装 | `init` 会生成匹配的 Mac / iPhone 配置，是当前可自助完成全链路同步的方式 |
| 没有邀请的普通访客 | 当前没有已证实开放的预编译安装渠道，可从源码自行编译 | 不会自动安装 |

目前 App 虽可修改接收地址，但加密密钥是在构建时写入的。换一台 Mac 运行 `init` 会生成新密钥，**不能让已安装的 TestFlight 包自动配对**。完整步骤与首次同步验收见 [install.md](install.md)。

## 快速开始（自行用 Xcode 编译）

```bash
git clone https://github.com/runesleo/healthbridge.git
cd healthbridge
python3 -m pip install --user cryptography
python3 mac/healthbridge.py init                     # 生成密钥、配置和 iOS 的 Config.swift；可选 --team TeamID
cd ios && xcodegen generate && open HealthBridge.xcodeproj && cd ..
```

另开一个终端，在仓库根目录运行 `python3 mac/healthbridge.py serve` 并保持运行（开机自启模板见 `docs/healthbridge.receiver.plist`）。在 Xcode 里选你的 iPhone，点运行。手机上：如有提示，去「设置 → 通用 → VPN 与设备管理」信任开发者；打开 HealthBridge → **授权健康数据** → **立即同步**（允许本地网络）。先确认 Mac 已收到数据，再点一次 **补传全部历史**。

随时自检：

```bash
python3 mac/healthbridge.py doctor          # 或加 --json
```

`doctor` 还会检查 Xcode、`xcodegen` 和本地 `Config.swift`，所以它的整体 `READY` 不能当成「仅安装 TestFlight 的 Mac 接收端」验收。首次成功需同时看到手机确认发送，以及 Mac 上新写入的日期 JSON，详见 [install.md](install.md)。

## 定时同步

新训练后 iOS 会叫醒 App，但时间由系统定，而且那一刻 Mac 得连得上。想要固定时间同步，用「快捷指令」：**自动化 → 新建 → 特定时间**（比如 08:00 和 22:30）和/或 **无线局域网 → 家里的网络**，操作选 **HealthBridge → Sync health data**，设为「立即运行」。每次都会把上次成功之后的每一天重发一遍，漏一次会自动补上。手机锁屏时读不到健康数据，这种情况会跳过，解锁后再同步。

## 让 AI 帮你看健康数据

```bash
python3 mac/healthbridge.py context | pbcopy   # 然后粘贴到任意 AI 对话
python3 mac/healthbridge.py context --days 180 --out ~/health-context.md
```

手表不知道的信息——年龄、病史、用药、最近的化验结果、你想改善什么——写进 `~/.config/healthbridge/profile.md`（或在配置里设 `profile_path`），会放在最前面。这个命令不往任何地方发数据，给哪个 AI 看由你决定。

## 接上你自己的分析

在 `~/.config/healthbridge/config.json` 里加 `"post_sync_cmd": ["python3", "~/my_health_rules.py"]`，接收端每次成功更新档案后就会跑它（超时 5 分钟），比如提醒静息心率异常升高，或把数据写进你自己的笔记。改完配置要重启 `serve`；配置文件如果别的用户也能读写，接收端会拒绝启动。

睡眠按前一晚 18:00 到当天 12:00 统计，白天午睡不算在内。

## 安全设计

- 数据用 AES-256-GCM 加密，钥匙是一个 256 位随机密钥的 SHA-256，密钥本身从不在网上传
- 解不开的、或 10 分钟前封装的数据包，一律 401 拒收
- 重放的旧包覆盖不了新数据：每一天只保留 `sent_at` 最新的那份
- 空的一天不会覆盖已有记录；手机读不全的日子（锁屏、健康查询出错）不会发出去。所以在健康 App 里删掉某天仅有的数据后，Mac 上那天会保留旧的
- 吃饭、打卡、随手记只存在记下它的那个 App 里（手机上留 90 天）。重装、换手机或补传历史时，往日的同步里少了哪条，Mac 上就保留原来那条；当天的条目以手机为准，左滑撤销照样会同步到 Mac
- Mac 收到后回一个用同一把钥匙封装的 `sent_at` 确认，手机解得开才算发送成功；同一地址上别的服务回 200 也不会让它跳过这些天
- 写入前先校验所有日期（`YYYY-MM-DD`），单次请求上限 4 MB，卡住不发数据的连接 15 秒断开；数据文件权限为 600
- 手机只在完全连不上 `.local` 名字时才改用 Mac 的局域网 IP，收到任何 HTTP 回应后都不会改发别处
- 向配置的接收地址发送 HTTP（通常在局域网内）；保密和防篡改靠加密封装。Mac 接收端默认监听所有网络接口，不要把端口暴露到公网

## 已验证

| 场景 | 环境 | 结果 |
|------|------|------|
| 每日同步 + 完整补传 | iPhone 15 Pro Max（iOS 26）、MacBook（macOS 26.5）、Xcode 26.5、个人团队（免费 Apple ID） | 一次补传收到约 10 年历史，档案生成成功 |
| 接收端拒收篡改 | 本机测试 | 正确 200 · 明文 401 · 钥匙错 401 · 过期 401 · 日期非法 400 |
| 重装或补传不丢随手记 | 本机测试：`python3 mac/test_receiver.py` | 往日少传的吃饭/打卡/随手记保留 · 当天撤销照样同步到 Mac · 并发同步保留最新一份 |

## 已知限制（v0.1）

- TestFlight 需要邀请，而且当前无法让任意新 Mac 与已分发的测试包自助配对；仓库尚未提供经核实的公开 App Store 安装版
- 自行编译时，免费 Apple ID 签名约 7 天过期
- 同步需要手机能连接 Mac 接收端，通常是同一 Wi-Fi；离线漏掉的日子会在下次成功同步时补上，最多往回补 60 天（更早的缺口用「补传全部历史」）
- 后台什么时候跑由 iOS 决定（最多每小时一次）；打开 App 一定会同步
- 手机开着 VPN / 代理 App 的话，要让局域网流量走直连
- 训练类型按苹果的 `HKWorkoutActivityType` 编号对照；不认识的显示为 `#编号`

## Roadmap · 路线图

先连续七个自然日区分空批、中断和成功，再将同日备注与趋势对齐。长期档案应可导出，用户决定哪些记录进入档案。

由用户决定哪些数据进入自己的档案，在 Mac 上看懂一段时间里的变化，能把某天的记录与自己的随手记对照。

### 当前里程碑

- [ ] 核对原设备重新连接后的自动接收，按接收日去重，分别记录连续七个完整自然日的成功、空包和中断。
- [ ] 用合成记录核对当日图表标记、可选原文、导出开关与日期范围。实际设备只用本人愿意提供的样本。

验收使用同一版本的实测结果。已有候选时先核对原件，确认未覆盖的缺口后再开新工作。

### 下一阶段

对照已有候选验证首次安装、配对、断线恢复，核对导出和图表是否对应同一批记录。

### 暂缓

优先处理已有用户的使用阻塞，再决定是否扩展记录类型。

### 既有记录与备选方向

下列未排期的设想需要新的使用证据。

- [x] 睡眠、HRV、最大摄氧量、血氧、血压（v0.2）
- 可选 HTTPS（自签证书 + 固定指纹）
- 档案里加 CSV 导出和简单图表

## 关于作者

*Leo（[@runes_leo](https://x.com/runes_leo)）— AI × Crypto 独立构建者。在 [Polymarket](https://polymarket.com/?via=runes-leo&r=runesleo&utm_source=github&utm_content=healthbridge) 做量化，用 Claude Code 和 Codex 搭数据与内容管线。*

*[leolabs.me](https://leolabs.me) — 写作 · 社群 · 开源工具 · 独立项目*

*[X 订阅](https://x.com/runes_leo/creator-subscriptions/subscribe) — 付费内容周刊*

*Learn in public, Build in public.*

## 许可证

MIT，见 [LICENSE](LICENSE)。
