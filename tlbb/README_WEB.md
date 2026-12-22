# 豆子助手桌面预览版

新版支持雪原和苗人洞自动回点。在一个窗口中管理多个角色，每个角色分别设置目标和到点动作。四象、普通按键、峨眉加血、连点和关机功能仍在原来的 PyQt5 版本中。

## 使用

1. 解压完整目录，保留 `DouziAssistant.exe` 旁边的 `_internal` 文件夹。在 Windows 上双击 EXE。电脑需具备 [WebView2 运行时](https://developer.microsoft.com/microsoft-edge/webview2/)。
2. 打开游戏，选择一个窗口。窗口列表包含其他应用，请核对标题、尺寸和窗口编号。先点“识别预览”检查地图、坐标及打开寻路面板时的绿色识别框。预览只读取目标窗口，不点击游戏，不会自动激活窗口，也不会保存画面。
3. 填写角色名，选择地图，输入 0 至 999 的整数坐标。请确认坐标在游戏地图内可达。按需开启死亡后立即起身，检查间隔为 1 至 3600 秒。
4. 核对下马键，它也用于在大理上马。下马、召宠和开战默认关闭，可单独启用。旧版把召宠写死为 F7，按键配置中的召唤珍兽却对应另一项。请以角色的游戏内快捷键为准。
5. 点击“保存配置”或“开始回点”。启动会保存当前角色配置。通过“添加角色”绑定其他窗口。修改某个运行角色的配置前先停止该角色。重新打开助手需要重新绑定游戏窗口。
6. 运行时优先使用后台捕获和窗口消息。必要时会尝试切换前台并使用真实鼠标。可单独停止、全部停止或关闭助手。已发给游戏的指令无法撤回。不要让多个助手实例同时操作一个窗口。

角色档案保存在 `%LOCALAPPDATA%\DouziAssistant\roles.yaml`，与旧版配置分开。开发环境从原有资源路径读取旧版键位作为默认值。发布包不含个人配置，默认使用内置键位。要回到旧版，请先退出新版，再启动旧程序。

## 识别逻辑与限制

- 从地府开始回点。已处于目标地图时只监测，不因角色走动重复触发回点。检查到出窍后，只有启用起身选项才会尝试点击。
- 优先核对右上角的地图名和当前坐标。识别到“自动寻路”或“寻路”后定位孟婆、大理、目标地图和输入框。输入后重新读数，确认实际位置连续两次与目标完全一致才发送到点按键。
- 真实游戏窗口、DPI 组合、遮挡、多角色输入和完整回点尚未实测。纯图标寻路入口、不同皮肤、地图文字遮挡、需要额外选点的地图或只到达邻近坐标时，流程可能停在“需检查”。暂停后不会自动重放动作。检查日志与预览，必要时手动处理当前步骤。重新启动从监测地府开始。
- 最小化、黑屏、失效句柄、重复目标或系统拒绝前台切换时不保证能继续。按键消息发出不代表游戏已接受。首次使用建议在可观察的单窗口中验证。
- 后台捕获采用 Windows Graphics Capture。测试过两个持续绘制的屏幕外分层窗口，未证明所有游戏或最小化窗口都能返回最新画面。

## 开发和验证

从仓库根目录使用 PowerShell，建议 64 位 Python 3.12、Node.js 22.12 或更高、pnpm 11。依赖与旧版隔离。

```powershell
py -3.12 -m venv .venv-web
.\.venv-web\Scripts\python.exe -m pip install -r requirements_web.txt
pnpm --dir tlbb/web install --frozen-lockfile
pnpm --dir tlbb/web run build
.\.venv-web\Scripts\python.exe tlbb/src/start_web.py
```

下面的测试不会向游戏发出输入。截图回放需要完整的客户区图片，移除窗口标题栏和边框。每张图输出地图、角色坐标、检测框和耗时。样本请保存在本地，避免提交包含角色信息的截图。

```powershell
.\.venv-web\Scripts\python.exe -m compileall -q tlbb/src tlbb/tests
.\.venv-web\Scripts\python.exe -m unittest discover -s tlbb/tests -v
.\.venv-web\Scripts\python.exe tlbb/tests/window_probe.py
.\.venv-web\Scripts\python.exe tlbb/tests/replay.py .\pics
```

## 打包和自检

```powershell
Set-Location tlbb
..\.venv-web\Scripts\python.exe -m PyInstaller --clean pkg_web.spec
$p = Start-Process -FilePath .\dist\DouziAssistant\DouziAssistant.exe -ArgumentList '--self-check' -WindowStyle Hidden -Wait -PassThru
$p.ExitCode
```

返回 0 表示模型、模板、WebView2 与角色列表加载通过。若有错误，查看 `%LOCALAPPDATA%\DouziAssistant\self-check-error.log`。首次运行不需要联网下载 OCR 模型。模型由 rapidocr-onnxruntime 包提供，随程序保存在其 models 目录中。

## 当前验证范围

双角色任务使用模拟输入核对，覆盖两条路线、状态复核、停止及失败保护。合成画面测试采用 1024×768、1280×720、1920×1080 三种画布，地图文字缩放 100%、125%、150%。寻路控件额外验证 80% 和 200%。这些比例是截图缩放，不等同于真实 Windows DPI 验收。实机仍需按显示器分辨率、系统缩放、游戏客户区尺寸逐项记录实际结果。
