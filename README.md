<p align="center">
  <img src="docs/images/twinsync.svg" width="100%" alt="TwinSync · 换台电脑，接着做。">
</p>

<p align="center">
  双向同步<strong>文件、Git 仓库和 Codex 对话</strong>
</p>

<p align="center">
  <a href="https://github.com/thisshy/TwinSync/archive/refs/heads/main.zip"><strong>下载源码</strong></a> · <a href="#快速开始">快速开始</a> · <a href="#切换设备">切换设备</a> · <a href="docs/guide.md">使用指南</a>
</p>

<p align="center">
  <a href="docs/images/overview.gif">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/images/overview-detail.gif">
      <img src="docs/images/overview.gif" width="100%" alt="TwinSync 同步总览。切换深浅主题，点开待传输文件，返回总览后重新扫描两台电脑。">
    </picture>
  </a>
</p>

<p align="center">
  <sub>TwinSync 3.10.0 · 3.7 版界面实录，使用示例数据 · <a href="docs/images/overview.gif">完整动图</a> · <a href="docs/images/overview.png">静态总览</a> · <a href="docs/guide.md#界面与动效">动效设置</a></sub>
</p>

## 切换设备

代码已经推到 GitHub，刚导出的图还留在台式机上，和 Codex 的讨论也只进行到一半。出门前点 **「切换到笔记本」**，就能在一个窗口里核对文件、仓库和对话。笔记本上新改的文件也可以一起传回台式机。

| 内容 | 确认前可以看到什么 |
| --- | --- |
| [文件](docs/guide.md#文件范围与冲突) | 每个文件的传输方向和大小。只改了名称或位置的文件，能唯一匹配时无需重传。 |
| [Git](docs/guide.md#git-仓库) | 两端版本、远端 `main` 和待提交的改动。图片和 PDF 可以单独传输，无需加入 Git。 |
| [Codex](docs/guide.md#codex-对话与记忆) | 近 14 天的主对话按项目分组。两端已有的旧对话也能同步名称和项目归属。规则、自定义技能和记忆笔记可单独勾选。 |

![切换到笔记本。先核对文件与 Git，再搜索 WaveLab 项目，逐条勾选要同步的 Codex 对话。](docs/images/handoff.gif)

写入聊天前，TwinSync 可以等你手动退出接收端的 Codex。双向写入时需退出两端。同步后会自动复查，你也可以勾选在目标电脑上重新打开 Codex。

### 只同步一部分

- **文件和仓库**　在主窗口选好目录和模式，扫描差异后点「一键同步」。这里的「全部同步」只包含文件和 Git。
- **单端保留**　在[手动同步](docs/guide.md#手动同步)里指定覆盖方向，或把大视频只留在台式机，避免下次同步时补回笔记本。
- **应用数据**　从顶部单独打开 [Codex](docs/guide.md#codex-对话与记忆)、[晴历](docs/guide.md#晴历手动同步) 或 [知己](docs/guide.md#知己手动同步)。晴历支持两台电脑手动合并，也可以通过 Tailscale 和安卓手机同步。知己每次选择一台作为来源，确认后单向覆盖另一台。切换设备时都会跳过。

## 快速开始

两端都需要 **Windows 10 或 11、Python 3.12+、OpenSSH 客户端和服务端**。同步仓库另需 Git for Windows。

1. **连通两台电脑**　配置双向 SSH 密钥登录，首次连接时核对主机指纹。两端分别运行 `ssh -o BatchMode=yes 对端别名 hostname`，确认能直接看到对方的主机名。
2. **启动程序**　两端分别把[同一份源码](https://github.com/thisshy/TwinSync/archive/refs/heads/main.zip)解压到桌面以外的可写目录。双击 `start.cmd`，首次启动会自动安装依赖。
3. **配对设备**　一端选「台式机」，另一端选「笔记本」，分别填入对方的 SSH 别名。安装路径不同就填写对端包含 `start.cmd` 的目录。仓库列表可留空。
4. **试传文件**　选「仅本地文件」，从「全部目录」选一个测试文件夹。点「扫描差异」，核对方向和大小，再点「一键同步」并确认。

<p align="center">
  <img src="docs/images/status.gif" width="400" alt="顶部状态栏从正在连接变为两台在线，再显示扫描、传输百分比和复查进度。">
  <br>
  <sub>连接时显示 SSH 登录耗时，传输时显示完成百分比。</sub>
</p>

配对后只需在一端打开 TwinSync，另一端保持开机且 SSH 可用。异地连接可选 [UU 或 Tailscale](docs/guide.md#异地连接与聊天续传)。Codex 聊天和 16 MB 及以上的普通文件都支持断点续传，中断后重新扫描并确认同一项即可继续。

**从旧版升级**　退出两端 TwinSync，保留各自的 `config.json` 和 `state/`，再更新到同一版本。[配置示例](config.example.json) · [升级与打包](docs/guide.md#升级与打包)

## 确认前请核对

> [!IMPORTANT]
> **普通文件和 Codex 数据校验后直接覆盖，不生成自动备份。** 同步删除会永久移除文件，不进回收站。「历史」只记录操作和结果，无法撤销覆盖或删除。

- **文件冲突与删除**　两边都改过的普通文件默认跳过，可以选一端或保留两份。一端删除、另一端未改动的已同步文件会预选删除。请在[冲突与删除](docs/guide.md#改名移动和删除)里核对红色清单。
- **Git 提交**　扫描会获取远端状态。确认同步后可能修改 `.gitignore`、提交并推送到远端 `main`。公开仓库的提交会对外可见，请先检查「详细记录」。
- **Codex 对话**　此功能依赖客户端本地数据格式，仍属实验性功能。同一条聊天在两边分别续聊后，以最后更新时间较晚的一版覆盖旧版，即使新版更短。时间相同且历史分叉时跳过。归档、子对话和登录配置不参与同步，完整记忆库默认关闭。

<details>
<summary><strong>版本记录</strong>　3.10.0 及早期更新</summary>

| 版本 | 主要变化 |
| --- | --- |
| 3.10.0 | [核对本次同步](docs/guide.md#核对本次同步)可查看隐藏勾选和最终对话标题，预警旧版本覆盖与永久删除。优化大清单、窄窗和复查重试。 |
| 3.9.1 | [晴历手机同步](docs/guide.md#晴历手动同步)支持预配置的安卓设备。选中电脑后手动同步，关窗即断开。 |
| 3.8.2 | 恢复的文件不再默认删除。Git 检查全文及待推送历史。旧对话支持改名和移动，补强工作目录、轮次和同步结果核对。 |
| 3.8.1 | [Codex 对话改名](docs/guide.md#codex-对话与记忆)独立判断方向。只改名时不重传聊天，命名冲突可手选。 |
| 3.8.0 | [知己单向同步](docs/guide.md#知己手动同步)，按方向预览新增、改写和移除，确认后只更新目标端。 |
| 3.7.0 | [界面与动效](docs/guide.md#界面与动效)，新增动态状态栏、深浅主题切换和减少动效选项。 |
| 3.6.0 | [知己手动同步](docs/guide.md#知己手动同步)，支持预览更新和核对冲突。 |
| 3.5.0 | [添加桌面以外的文件夹](docs/guide.md#添加桌面以外的文件夹)，两台电脑可以使用不同路径。 |
| 3.4.0 | [晴历手动同步](docs/guide.md#晴历手动同步)，支持日程、待办、恋爱纪念日和周期记录。 |
| 3.2.1 | [UU 映射自动开关](docs/guide.md#异地连接与聊天续传)，退出时保留手动开启的映射。 |
| 3.0.0 | Codex 聊天支持断点续传，可查看跳过原因和接收端状态。 |
| 2.9.1 | 修复 Codex 聊天漏选，支持 Agent 创建的独立对话及第 10、11 版历史索引。 |
| 2.9.0 | [手动同步](docs/guide.md#手动同步)支持单端保留、恢复双向同步和两端删除。 |

</details>

---

<p align="center">
  <a href="docs/guide.md">完整使用指南</a> · <a href="docs/guide.md#历史与恢复">历史与恢复</a> · <a href="LICENSE">MIT 许可证</a>
</p>
