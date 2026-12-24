# MusicSeparation_AI v0.1.0

Windows x64 桌面分轨工作台，提供双轨人声／伴奏、HTDemucs 六轨、同步试听、WAV 导出以及已授权本地音频兼容处理。发布候选保留 CUDA 与 CPU，并支持单独管理两份模型。

## 安装

1. 校验主 ZIP、CUDA 运行时 ZIP 及各自的 SHA-256。两个 ZIP 均为必需。
2. 将两份 ZIP 解压到同一父目录，合并同名文件夹，然后双击 `MusicSplit.exe`。
3. 打开模型管理，选择模型目录，导入对应的已授权权重。应用校验固定大小及 SHA-256。模型按需导入，单独使用双轨无需导入六轨。

Windows 10/11 x64，建议 16 GB RAM、至少 10 GB 可用磁盘。NVIDIA 加速需要兼容 CUDA 12.1 的驱动；`MusicSplit.exe --cpu` 强制 CPU。WebView2 运行时缺失时会提示使用包内安装器。Windows 11 与全新系统的覆盖以最终验收报告为准。

```powershell
Get-FileHash -Algorithm SHA256 .\MusicSeparation_AI-v0.1.0-win-x64*.zip
```

逐一与同名 `.zip.sha256` 比较。完整规格、已知问题及权重文件见 [便携说明](PORTABLE.md) 和 [授权清单](THIRD_PARTY_LICENSES.md)。权重自动下载目前受授权条件限制，界面提供手动导入。候选包公开上传仍待完成二进制分发审核。

## FFmpeg 按需获取

发行 ZIP 不含 FFmpeg。首次处理音频时先检查用户指定目录、应用本地缓存和系统 PATH。找不到同版本的 FFmpeg/FFprobe 6–8 系列时，可在工作台指定现有 `bin` 目录，或同意从 [固定上游发布页](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-21-12-44) 获取 n8.1.4-43-gfc652537fd。固定 ZIP 按 SHA-256 校验，沿用模型管理的代理，完成后可离线使用。

固定构建为 LGPL 共享版。程序直接从上游获取，保留上游归档的许可证和通知。用户应遵守上游条款；如果另行转发该二进制，仍需自己履行对应源码等分发义务。当前 Windows 二进制发布还要独立核实随包的其他组件。
