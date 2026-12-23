# 豆子助手开发约定

以 [项目指南](../AGENTS.md) 和 [桌面版说明](../tlbb/README_WEB.md) 为准。项目面向 Windows，启动入口为 `tlbb/src/start_web.py`，打包入口为 `tlbb/pkg_web.spec`。

- 保持 Vue 界面、TypeScript 接口定义和 Python DesktopApi 返回值一致。
- 任务由 TaskManager 管理，使用停止事件和状态快照。按键和鼠标必须成对释放。
- 识别及输入使用窗口客户区坐标。校验目标窗口和识别结果，拒绝不确定的操作。
- 测试使用模拟输入和临时角色档案。优先运行 tlbb/tests 中的离线测试和前端构建。不要将个人配置或真实游戏截图加入发布包。
