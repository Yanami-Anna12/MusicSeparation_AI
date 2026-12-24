# MusicSplit Windows 便携版

## 快速启动

1. 将完整应用文件夹复制或解压到本地可写目录，建议使用较短路径，例如 `C:\Apps\MusicSplit`。
2. 双击根目录 `MusicSplit.exe`。首次启动初始化随包运行环境，随后在独立 Windows 应用窗口中显示工作台。
3. 选择音频与双轨、六轨或 MFLAC 仅解密模式，开始处理。

关闭应用窗口即可停止服务及其分轨子进程。运行任务时请等到完成再关闭。复制到新路径后，启动程序会重新定位 Python 环境。

## 系统要求

- Windows 10 或 Windows 11，x86-64（64 位 Intel/AMD CPU）。不适用于 32 位 Windows、ARM 原生 Windows、macOS 和 Linux。
- 建议至少 8 GB 内存，16 GB 或以上更适合完整歌曲，预留至少 10 GB 可用磁盘空间（另需音频输出空间）。
- 兼容 PyTorch 2.5.1 CUDA 12.1 的 NVIDIA GPU 和驱动可加速分轨。没有兼容 GPU 时自动使用 CPU，速度可能较慢。显存不足导致 CUDA OOM 时可用 CPU 启动方式重试。
- 无需安装 Python、Conda、CUDA Toolkit、FFmpeg 或额外模型文件。桌面窗口使用系统 WebView2 运行时；如果电脑缺少该组件，应用会询问是否使用内置的离线安装程序完成安装。
- 普通音频可离线处理。MusicEx V1 MFLAC 需要在 Windows 上登录 QQ 音乐，且账号可以访问对应歌曲；程序仅处理实际提交的文件。

若需要强制 CPU 运行，先关闭 MusicSplit，然后在 PowerShell 中执行 `.\MusicSplit.exe --cpu`。

## 数据和同步

所有任务保存在自身目录的 `output/web/` 中，可试听和下载模型分离产生的 WAV 或已验证的 FLAC。分离音轨使用同一 Web Audio 时钟，采样级同步播放。

整个包包含程序、已验证的 Python 环境、FFmpeg/FFprobe 和两个模型权重。没有打包个人音乐、历史任务或登录凭据。

## 精简和重新打包

精简版保留 CUDA/CPU 推理运行库和原始模型权重。Python 环境不包含仅用于编译、调试和测试的静态库、头文件、符号文件、测试目录及字节码缓存。librosa 等依赖在运行时读取的类型存根予以保留。FFmpeg 与 FFprobe 使用同一套共享 DLL，以减少发布文件的重复数据。

启动程序使用 Windows 自带的 .NET Framework 编译器和 `tools/webview2/` 中的 WebView2 SDK 构建。SDK 文件与 Microsoft 签名的离线安装包来源见 `tools/webview2/SOURCE.txt`。仅重新编译启动程序时运行 `python scripts/build_portable.py --launcher-only`。

重新生成便携 ZIP 时，开发环境需安装 `conda-pack==0.8.1`，从项目根目录运行：

```powershell
python scripts/build_portable.py --environment "$env:USERPROFILE\miniconda3\envs\musicsplit"
```

打包脚本默认生成包含 `MusicSplit.exe` 的 `dist/MusicSplit-win64-slim.zip` 和 SHA-256 校验文件，并下载和校验固定版本的 [FFmpeg LGPL shared 发行版](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-21-12-44)。已有对应的 FFmpeg ZIP 时可传入 `--ffmpeg-archive <ZIP路径>`。使用 `--output <新目录>` 可以重新打包而不覆盖已有发布包，使用 `--profile full` 可以保留完整 Conda 环境。

## 进一步说明

详见 `docs/PROJECT_ARCHITECTURE.md`。解密核心的许可位于 `scripts/qmunlock_core/LICENSE`，FFmpeg 的许可证与发行说明位于 `tools/ffmpeg/`。模型来源及使用限制见 `docs/MODEL.md`；对外分发应确认所含第三方组件和模型的授权。
