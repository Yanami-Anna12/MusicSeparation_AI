# MusicSplit Windows 便携版

## 快速启动

1. 将主 ZIP 和 `-runtime-cuda.zip` 解压到同一个可写父目录，合并同名的应用文件夹；两个压缩包均为必需。
2. 双击根目录 `MusicSplit.exe`。首次启动初始化随包运行环境，随后在独立 Windows 应用窗口中显示工作台。
3. 在模型管理中导入所选模式对应的权重，再选择音频。仅解密模式无需分轨模型。

关闭应用窗口即可停止服务及其分轨子进程。运行任务时请等到完成再关闭。复制到新路径后，启动程序会重新定位 Python 环境。

## 系统要求

- Windows 10 或 Windows 11，x86-64（64 位 Intel/AMD CPU）。不适用于 32 位 Windows、ARM 原生 Windows、macOS 和 Linux。
- 建议至少 8 GB 内存，16 GB 或以上更适合完整歌曲，预留至少 10 GB 可用磁盘空间（另需音频输出空间）。
- 兼容 PyTorch 2.5.1 CUDA 12.1 的 NVIDIA GPU 和驱动可加速分轨。没有兼容 GPU 时自动使用 CPU，速度可能较慢。显存不足导致 CUDA OOM 时可用 CPU 启动方式重试。
- 软件包含 Python 和 CUDA 运行库。分轨模型按需导入。桌面窗口使用系统 WebView2 运行时；如果电脑缺少该组件，应用会询问是否使用内置的离线安装程序完成安装。
- 普通音频可离线处理。MusicEx V1 MFLAC 需要在 Windows 上登录 QQ 音乐，且账号可以访问对应歌曲；程序仅处理实际提交的文件。
- 多平台加密音频兼容组件位于 tools/unlock_music，支持范围及密钥要求见 [多平台加密音频兼容](ENCRYPTED_AUDIO.md)。

若需要强制 CPU 运行，先关闭 MusicSplit，然后在 PowerShell 中执行 `.\MusicSplit.exe --cpu`。

## 数据和同步

所有任务保存在自身目录的 `output/web/` 中，可试听和下载模型分离产生的 WAV 或已验证的 FLAC。分离音轨使用同一 Web Audio 时钟，采样级同步播放。

发行候选包含程序和 Python 环境。权重、个人音乐、历史任务和登录凭据不随包分发。

## 模型管理

双轨导入 `model_bs_roformer_ep_317_sdr_12.9755.ckpt`，六轨导入 `5c90dfd2-34c22ccb.th`。使用你有权使用的本地文件，程序校验字节数和 SHA-256 后安装。可以直接使用默认 `models`，也可在模型管理中设置其他缓存目录。切换目录后会检查现有权重；六轨文件放在其 `phase02_demucs` 子目录。两个模式相互独立。

当前两种权重均仅手动导入，原因及上游出处见 [第三方授权清单](THIRD_PARTY_LICENSES.md)。授权后可启用固定来源下载，模型管理包含取消、重试、续传和 HTTP(S) 代理配置。离线时可直接导入已获授权的文件。

## 精简和重新打包

精简版保留 CUDA/CPU 推理运行库。Python 环境过滤编译、调试与测试文件。librosa 等运行时需要的类型存根予以保留。FFmpeg 与 FFprobe 使用同一套共享 DLL。

启动程序使用 Windows 自带的 .NET Framework 编译器和 `tools/webview2/` 中的 WebView2 SDK 构建。SDK 文件与 Microsoft 签名的离线安装包来源见 `tools/webview2/SOURCE.txt`。仅重新编译启动程序时运行 `python scripts/build_portable.py --launcher-only`。

重新生成便携 ZIP 时，开发环境需安装 `conda-pack==0.8.1`，从项目根目录运行：

```powershell
python scripts/build_portable.py --environment "$env:USERPROFILE\miniconda3\envs\musicsplit"
```

打包脚本默认生成包含 `MusicSplit.exe` 的 `dist/MusicSplit-win64-slim.zip` 和 SHA-256 校验文件，并下载和校验固定版本的 [FFmpeg LGPL shared 发行版](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-21-12-44)。已有对应的 FFmpeg ZIP 时可传入 `--ffmpeg-archive <ZIP路径>`。使用 `--output <新目录>` 可以重新打包而不覆盖已有发布包，使用 `--profile full` 可以保留完整 Conda 环境。

发行候选使用 `--release-split --release-name MusicSeparation_AI-v0.1.0-win-x64`，主 ZIP 和运行时 ZIP 均须严格小于 2 GiB。现有完整本地候选保留时，给 `--output` 传入新的目录。已有经过验证的 FFmpeg 共享文件目录时可以指定 `--ffmpeg tools/ffmpeg`。完整本地开发构建仍采用原有打包模式，参见 [本地包说明](RELEASE_V0.1.0_NOTICE.md)。

## 进一步说明

详见 `docs/PROJECT_ARCHITECTURE.md`。解密核心的许可位于 `scripts/qmunlock_core/LICENSE`，FFmpeg 的许可证与发行说明位于 `tools/ffmpeg/`。模型来源及使用限制见 `docs/MODEL.md`；对外分发应确认所含第三方组件和模型的授权。

## FFmpeg 按需获取

发行 ZIP 不含 FFmpeg。首次处理音频时先检查用户指定目录、应用本地缓存和系统 PATH。找不到同版本的 FFmpeg/FFprobe 6–8 系列时，可在工作台指定现有 `bin` 目录，或同意从 [固定上游发布页](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-21-12-44) 获取 n8.1.4-43-gfc652537fd。固定 ZIP 按 SHA-256 校验，沿用模型管理的代理，完成后可离线使用。

固定构建为 LGPL 共享版。程序直接从上游获取，保留上游归档的许可证和通知。用户应遵守上游条款；如果另行转发该二进制，仍需自己履行对应源码等分发义务。当前 Windows 二进制发布还要独立核实随包的其他组件。
