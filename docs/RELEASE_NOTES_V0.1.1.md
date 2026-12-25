# MusicSeparation_AI v0.1.1 Windows 轻量启动包

## 使用方式

解压到可写文件夹，双击 `MusicSplit.exe`。若系统尚无 Microsoft WebView2 Evergreen Runtime，按启动提示打开微软下载页，安装后重启。已有兼容 Python 3.11 x64 与依赖的应用可复用 `runtime/`，或者使用此前由启动器创建的 `runtime-managed/`。CPU 强制启动可使用 `MusicSplit.exe --cpu`。

首次运行缺少环境时会显示安装位置、两种模式的估算下载量和预留磁盘需求。用户同意后，按选择直接从 Astral、PyTorch 和 PyPI 获取固定运行环境及依赖，失败时可以重试。FFmpeg 首次使用时按界面提示从固定上游获取或指定本地位置。然后在模型管理中手动导入有权使用的双轨或六轨权重。环境完整后，普通音频分轨无需联网。

ZIP 中包含 EXE、WebView2 SDK 及其许可通知、应用代码和模型配置。Python、PyTorch/CUDA 运行库、FFmpeg、平台解密外部可执行文件和模型权重按各自条款单独取得。部分加密格式的外部工具在轻量包内不可用。

## 新功能及已知问题

- 可选多轨混合导出 WAV；静音和近静音轨默认不加入试听或导出，可手动勾回。
- 历史偶发 `0xC0000409` 的 Windows 故障模块为 `nvcuda64.dll`，底层根因未确认。相同输入、模型和 CUDA 环境重跑 70 个窗口均完成。已增强诊断；遇到同类错误可尝试 CPU 模式。
- 在 Windows 10 上分别从轻量包初始化独立 CPU 和 CUDA 运行环境。已实测 FFmpeg 获取与模型导入、CPU 和 RTX 3060 Laptop 短音频双轨分离，以及关闭后重启复用环境。未在全新 Windows 系统上实测。
- FFmpeg 首次获取后校验来源归档，使用缓存标记启用解压目录。安装失败时可以重试，并复用已取得的文件。
