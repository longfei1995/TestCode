# 豆子助手项目指南

## 入口与运行环境

豆子助手是面向《天龙八部》的 Windows 桌面工具。界面采用 Vue 3、TypeScript 和 pywebview，依赖 WebView2。查看 [使用及开发说明](tlbb/README_WEB.md) 了解启动、打包和验证步骤。文件树与历史文档不一致时，以现有入口和实际调用关系为准。

- `tlbb/src/start_web.py` 启动桌面程序，`desktop_api.py` 暴露本地接口。
- `tlbb/web/src/App.vue` 管理界面，`api.ts` 描述接口数据。修改接口时同步检查两端。
- `task_manager.py` 管理角色任务、输入互斥、停止事件、日志和失败画面。
- `auto_key.py` 解析并循环发送后台按键，`mouse_clicker.py` 管理全局热键和连点，`keyboard_simulator.py` 负责配对按下与释放。
- `window_capture.py` 负责窗口枚举、身份校验、客户区几何和采集。 `game_io.py` 负责回点输入、窗口变化检查和可取消等待。
- `return_vision.py` 使用 RapidOCR 和 OpenCV 定位，`vision_preview.py` 生成标注图，`return_task.py` 执行回点流程。
- `game_param.py` 管理资源与用户目录，`role_config.py` 校验并保存角色档案。发布资源由 `tlbb/pkg_web.spec` 收集。

## 修改原则

- 先读现有实现，再局部修改。优先复用现有模块，避免无关重构、重命名和新框架。类使用 PascalCase，方法与变量使用 camelCase，常量使用 kCamelCase。
- 代码、注释和日志使用 UTF-8，沿用中文提示。终端乱码时先检查显示编码，避免批量转换源码。
- 新任务的业务逻辑放在独立模块，由 TaskManager 启动后台线程。通过 report、progress 和状态快照传递日志与进度，界面轮询更新。工作线程不直接操作界面。
- 使用 threading.Event 和可取消等待停止任务，避免强杀线程。在 finally 中释放按键、鼠标、锁和采集资源。保持同角色、同窗口的任务互斥，以及全局连点与回点互斥。
- 坐标以目标窗口客户区为基准。发送输入前检查窗口身份、位置、缩放和画面时效。前台点击还要确认窗口归属。目标不唯一或证据不足时停止操作并说明原因。
- 使用 getBasePath、getWebIndex、getWebConfigDir 获取路径。不要硬编码开发机路径。新增发布资源时检查打包配置，用户可见的行为变化同步更新使用说明及版本记录。

## 配置与验证

- 用户配置位于 `%LOCALAPPDATA%\DouziAssistant`。测试使用临时目录和模拟输入，不覆盖个人配置，不把角色信息或截图打入发布包。
- 从仓库根目录使用 Python 3.12 虚拟环境。安装依赖用 `python -m pip install -r requirements.txt` 和 `pnpm --dir tlbb/web install --frozen-lockfile`。先构建前端，再运行 `python tlbb/src/start_web.py`。
- 优先运行 `python -m compileall -q tlbb/src tlbb/tests`、`python -m unittest discover -s tlbb/tests` 和 `pnpm --dir tlbb/web run build`。图片回放用 `python tlbb/tests/replay.py <完整客户区截图>`。打包时在 tlbb 目录运行 `python -m PyInstaller --clean pkg_web.spec`。
- 真实键鼠、切换前台或长时间桌面自动化会干扰用户。未经明确授权不执行此类实机验证，也不触发关机或取消关机。交付时分清模拟测试、截图回放、桌面自检和真实游戏验证的范围。
