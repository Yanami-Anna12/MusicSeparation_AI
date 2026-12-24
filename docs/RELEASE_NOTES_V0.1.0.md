# MusicSeparation_AI v0.1.0

Windows x64 桌面分轨工作台，提供双轨人声／伴奏、HTDemucs 六轨、同步试听、WAV 导出以及已授权本地音频兼容处理。发布候选保留 CUDA 与 CPU，并支持单独管理两份模型。

## 源码发行

此版本提供 GitHub 自动生成的 Source code (zip) 和 Source code (tar.gz)。Windows 便携版暂未提供。双轨和六轨权重以及第三方运行库分别遵循各自的许可。开发者可查阅 [源码安装说明](INSTALLATION.md)、[项目许可证](../LICENSE) 和 [第三方授权清单](THIRD_PARTY_LICENSES.md)。

## FFmpeg 按需获取

源码归档不含 FFmpeg。首次处理音频时先检查用户指定目录、应用本地缓存和系统 PATH。找不到同版本的 FFmpeg/FFprobe 6–8 系列时，可在工作台指定现有 `bin` 目录，或同意从 [固定上游发布页](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-21-12-44) 获取 n8.1.4-43-gfc652537fd。固定 ZIP 按 SHA-256 校验，沿用模型管理的代理，完成后可离线使用。

固定构建为 LGPL 共享版。程序直接从上游获取，保留上游归档的许可证和通知。用户应遵守上游条款；如果另行转发该二进制，仍需自己履行对应源码等分发义务。当前 Windows 二进制发布还要独立核实随包的其他组件。
