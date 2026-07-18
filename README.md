# 微信自动登录

适用于 Windows 10/11 的微信自动登录辅助工具。程序检测微信是否运行，必要时启动微信，并通过 Windows UI Automation 识别和点击明确的“进入微信/登录”按钮。

## 下载可执行文件

打开仓库右侧的 **Releases**，下载最新的 `WeChatAutoLogin-Windows-x64.zip`。解压后保持以下两个文件位于同一目录：

```text
WeChatAutoLogin.exe
config.json
```

双击 `WeChatAutoLogin.exe` 即可运行。首次使用如果没有自动找到微信，请在 `config.json` 的 `wechat_path` 中填写 `Weixin.exe` 或 `WeChat.exe` 的完整路径。

## 安全与稳定原则

- 优先使用 Win32 和 UI Automation。
- 只点击文字明确匹配的登录按钮，不使用固定屏幕坐标盲点。
- 检测到微信已在后台运行时不重复启动。
- 低频轮询，避免持续占用 CPU。
- 配置新增字段保持向下兼容。
- 运行日志保存在程序同目录的 `WeChatAutoLogin.log`。

## 本地构建

安装 64 位 Python 3.11 或 3.12，然后双击 `build.bat`。构建结果位于 `dist` 目录。

也可以运行：

```powershell
python -m pip install -r requirements.txt
python -m PyInstaller --noconfirm --clean --onefile --windowed --name WeChatAutoLogin --collect-all pywinauto --hidden-import win32timezone wechat_auto_login.py
```

## 自动构建与发布

- 推送到 `main`：GitHub Actions 自动检查并构建，成品可在该次工作流的 Artifacts 中下载。
- 推送 `v` 开头的标签（例如 `v1.0.0`）：自动创建 GitHub Release，并上传可直接下载的 ZIP。

发布新版本示例：

```bash
git tag v1.0.0
git push origin v1.0.0
```

## 配置说明

| 配置项 | 作用 | 默认值 |
|---|---|---:|
| `wechat_path` | 微信程序完整路径；留空时自动查找 | 空 |
| `wechat_path_candidates` | 微信候选安装路径 | 见配置文件 |
| `startup_timeout_seconds` | 等待微信窗口的最长时间 | `60` |
| `poll_interval_seconds` | 检测间隔 | `0.5` |
| `window_settle_seconds` | 窗口出现后等待控件加载的时间 | `3.0` |
| `click_enter_when_found` | 是否点击识别到的登录按钮 | `true` |
| `overlay.enabled` | 是否显示悬浮状态提示 | `true` |

## 排错

- 查看同目录的 `WeChatAutoLogin.log`。
- 在命令行运行 `WeChatAutoLogin.exe --test-overlay`，可测试悬浮提示窗。
- 如果杀毒软件误报，可从 GitHub Actions 源码构建记录核对发布来源；本项目不联网、不收集数据。
