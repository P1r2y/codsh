# CodSh

CodSh 是为 Windows 版 Codex 开发的社区插件。它把每轮回复的 token 用量和缓存命中率放在回复下方，把账户剩余额度放在侧栏。插件运行在独立的客户端副本中，流式回复沿用 Codex 的原生动效。

| 在哪里看 | 可以看到什么 |
| --- | --- |
| 回复下方的操作栏 | 本轮 token 用量、缓存命中率和输出速度。点击用量可按模型查看明细。鼠标移开后，复制、反馈、朗读和更多按钮仍然可见。 |
| Work 模式的输入框下方 | 整段对话的轮数、用量、缓存命中率和上下文占用。生成时还会显示当前速度。Chat 模式只保留回复统计和侧栏额度。 |
| 侧栏账户行（展开）或额度圆环（折叠） | 外圈表示当前额度周期的剩余比例，内圈表示距重置的剩余时间占整个周期的比例。展开侧栏时，双环和百分比共用一个按钮，点击打开 Codex 的用量菜单。缺少原生入口时，点击双环打开插件的额度详情。 |

速度标为「整轮」时，数值按本轮输出 token 数除以整轮耗时计算，工具执行和等待也计入耗时。

## 安装与首次启动

先准备好 Windows 版 Codex、Python 3.11 或更高版本，以及用于克隆仓库的 Git。仓库自带已构建的插件，在 PowerShell 中运行以下命令即可安装。

```powershell
git clone https://github.com/P1r2y/codsh.git
Set-Location .\codsh
python .\install.py
```

安装器优先识别当前用户安装的 Codex 商店包，默认将增强版放在 `%LOCALAPPDATA%\CodexUsageUI`。需要指定其他路径时，可以给 `install.py` 添加参数。

- `--destination "D:\Apps\CodexUsageUI"` 指定增强版的安装位置。请选择与仓库和原客户端分开的目录。
- `--source "D:\Apps\Codex\app"` 指定原客户端。这个目录应包含 `ChatGPT.exe`，手动指定的非商店副本须使用清单中已验证的版本。

首次切换到增强版时，先从系统托盘完全退出正在运行的 Codex，再运行启动脚本。自定义安装请把 `$installation` 改为实际安装目录。

```powershell
$installation = Join-Path $env:LOCALAPPDATA "CodexUsageUI"
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $installation "Start-CodexUsageUI.ps1")
```

如果桌面的「Codex」快捷方式已经由 CodSh 接管，直接双击原图标即可。它会直接打开客户端，再次点击由 Codex 唤起已有窗口。后续升级会更新这个快捷方式的目标，沿用原名称和图标。

## 更新

### 跟随 Codex 商店更新

窗口首次获得焦点 15 秒后，CodSh 会在后台查询本机的商店包。同一次运行中，后续检查由窗口再次获得焦点触发，间隔至少 6 小时。检查结果按商店包和插件版本缓存。

检测到新包时，CodSh 会核对启动入口、原生界面标记和资源完整性。适配成功后，下次从托盘完全退出再打开就会使用新版。如果遇到不兼容的版本，原先可用的客户端仍可启动。

安装目录中的 `installation.json` 记录下次启动的客户端版本，`update-status.json` 记录后台适配结果和失败原因。CodSh 1.3.4 已验证的客户端版本包括 `26.1209.21633`。完整列表见[插件清单](plugin/plugin.json)。

### 升级 CodSh 插件

进入当初克隆的 `codsh` 仓库目录，运行以下命令。示例使用默认安装目录。自定义安装请填已有 `Start-CodexUsageUI.ps1` 所在的目录，以便沿用插件开关和快捷方式。

```powershell
git pull --ff-only
python .\install.py --destination "$env:LOCALAPPDATA\CodexUsageUI"
```

界面代码通常会在约 2 秒内刷新。后台代码和加载入口的改动在下次完整启动时生效。

## 停用、切回原版与卸载

以下脚本都位于安装目录。将启动命令里的 `Start-CodexUsageUI.ps1` 换成对应的脚本名即可运行。

| 操作 | 脚本 | 生效方式 |
| --- | --- | --- |
| 暂停用量统计 | `Disable-UsagePlugin.ps1` | 已打开的界面通常在 2 秒左右隐藏插件。 |
| 恢复用量统计 | `Enable-UsagePlugin.ps1` | 已打开的界面在下一次同步时恢复显示。 |
| 切回原版 Codex | `Start-OriginalCodex.ps1` | 先从系统托盘完全退出增强版，再运行脚本。 |
| 卸载用量插件 | `Uninstall-UsagePlugin.ps1` | 删除插件，保留客户端副本。已有快捷方式备份时会恢复原入口。 |

## 本地数据与长对话

用量取自 `CODEX_HOME` 下的本地会话记录，默认路径是 `%USERPROFILE%\.codex`。账户额度优先采用 Codex 的账户通知，必要时回读本地额度记录。日志缺少某项指标时，界面显示 `—` 或“暂无数据”。

项目目录下的 `.codex/codsh-usage-cache.json` 保存统计结果和日志读取位置，对话正文和系统提示词留在原始记录中。缓存有效时，插件从上次读到的位置继续处理新增日志。缓存失效时会从原日志重建统计。

每个窗口会记住最近 6 个对话里的回复位置。切回长对话时，插件优先显示阅读区域附近的统计。本轮仍在生成或运行工具时，插件会等它结束再定位本轮的统计按钮。

## 开发与测试

开发插件需要 Node.js 和 npm。修改源码后，在仓库根目录重新构建并运行测试。界面测试使用独立的 Electron 配置。

```powershell
npm ci --ignore-scripts
npm run build
npm test
npm run test:installer
npm run test:ui
```

发布时一并提交 `dist/` 中的构建文件。客户端副本、图标、账号配置、日志、截图和安装记录留在本机。

本项目采用 [MIT 许可证](LICENSE)。

主进程下次出现未捕获的 JavaScript 异常时，插件会将最近一次的时间和调用栈写入安装目录的 `last-main-error.json`。
