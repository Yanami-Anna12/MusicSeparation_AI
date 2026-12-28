# MusicSeparation_AI

v0.1.3 轻量版支持双轨、快速六轨与 SW 高质量六轨（实验性）。模型中心可一键下载 ViperX 1297、HTDemucs 6s 和 SW 6stem（SW 同时下载 CKPT 与 YAML），下载前会显示来源与授权提示；也可导入本地文件或填写自定义 HTTPS 地址，软件按固定大小和 SHA-256 校验后安装。模型中心支持直接连接、系统代理或用户指定的无凭据 HTTP CONNECT 代理。SW 需要权重和 YAML 两个文件。

**v0.1.3 Windows 轻量启动包**。解压后双击 `MusicSplit.exe`。应用会复用兼容环境，或在确认后联网获取所需运行库。首次启动需要 WebView2，分轨可在模型中心下载或导入有权使用的模型，FFmpeg 按需获取。环境就绪后可以离线处理普通音频。参见 [v0.1.3 发行说明](docs/RELEASE_NOTES_V0.1.2.md)。

## 许可证

Yanami-Anna12 有权授权的项目原创代码采用 [MIT License](LICENSE)。第三方代码及依赖、模型权重和运行库分别遵循各自的许可条款，项目的 MIT 授权不延伸至这些内容。参见 [第三方依赖与模型授权清单](docs/THIRD_PARTY_LICENSES.md)。

本地音乐源分离工具，支持 NVIDIA CUDA 加速和 CPU 分轨。支持将混音歌曲输出为人声和伴奏，或进一步拆为六条独立音轨。

GitHub 仓库包含源码、文档、模型配置和实验代码。便携运行环境、第三方运行库、模型权重、音频和任务数据单独保存在本地。克隆源码后，请参考 [安装记录](docs/INSTALLATION.md) 和 [便携版说明](docs/PORTABLE.md) 准备依赖、模型及运行组件。

## Windows 启动包

从 [GitHub Releases](https://github.com/Yanami-Anna12/MusicSeparation_AI/releases) 下载 `MusicSeparation_AI-v0.1.3-win-x64-launcher.zip` 和对应 `.sha256`。用 `Get-FileHash -Algorithm SHA256` 核对 ZIP，解压到可写目录后双击 `MusicSplit.exe`。首次安装可选择 CPU 或 NVIDIA CUDA。旧的双 ZIP 打包说明仅适用于本地开发构建。使用细节见 [v0.1.3 发行说明](docs/RELEASE_NOTES_V0.1.2.md)。

| 模式 | 模型 | 结果 |
| --- | --- | --- |
| 双轨 | BS-RoFormer-ViperX-1297 | `vocals.wav`、`instrumental.wav` |
| 六轨 | Demucs htdemucs_6s | `vocals.wav`、`drums.wav`、`bass.wav`、`guitar.wav`、`piano.wav`、`other.wav` |
| 六轨（实验性） | BS-RoFormer SW | `vocals.wav`、`drums.wav`、`bass.wav`、`guitar.wav`、`piano.wav`、`other.wav` |
| 仅解密 | QM Unlock MusicEx V1 / Unlock Music CLI | 原始编码音频，经完整解码校验 |

## 环境

开发环境使用独立 Conda 环境 `musicsplit`，Python 3.11、PyTorch 2.5.1+cu121、audio-separator 0.30.2，以及 FFmpeg/FFprobe。已在 NVIDIA RTX 3060 Laptop 6 GiB 上验证推理，也已禁用 CUDA 并通过 CPU 实际推理测试。CPU 通常显著慢于 GPU。

安装与依赖版本见 [安装记录](docs/INSTALLATION.md)、[requirements.txt](requirements.txt) 和 [requirements.lock.txt](requirements.lock.txt)。模型与第三方组件的授权状态见 [授权清单](docs/THIRD_PARTY_LICENSES.md)。

## 桌面应用界面（推荐）

![MusicSplit v0.1.0 实际运行截图](docs/workspace-v0.1.0.png)

双击 `MusicSplit.exe`，本地分轨工作台会直接显示在应用窗口内。窗口可以调整大小、最大化，下载音轨时弹出 Windows 保存文件对话框。关闭应用窗口即可退出。需要强制 CPU 模式时，在 PowerShell 中执行：

```powershell
.\MusicSplit.exe --cpu
```

选择或拖入音频、选择双轨或六轨模式，点击「开始分离」。完成后可逐轨试听和下载 WAV，也可以在多轨同步试听区域勾选需要的音轨。首次播放载入所有 WAV，并使用共享的 Web Audio 时钟从相同采样帧启动全部音轨。勾选与取消勾选仅改变音轨增益，不会改变其节拍或播放位置；共享进度条按采样帧定位所有音轨。历史任务及运行日志保存在 `output/web/` 中；界面支持重新打开历史结果。为了避免同时占用计算资源，应用一次只处理一个任务。

### 首次使用与常见问题

- **提示模型未安装**：打开模型管理，点击对应模型的「下载安装」即可按固定来源下载；下载前会提示权重来源和授权确认。双轨使用 `model_bs_roformer_ep_317_sdr_12.9755.ckpt`，六轨使用 `5c90dfd2-34c22ccb.th`，SW 实验性六轨会同时下载 CKPT 与 YAML。也可导入本地文件，或在高级设置中填写有权使用的 HTTPS 地址，按固定文件大小及 SHA-256 校验。模型目录可改到另一块磁盘。
- **启动提示便携包不完整**：将主 ZIP 和运行库 ZIP 解压到同一位置，确保两个 ZIP 合并为一个应用文件夹。
- **CUDA 显存不足**：关闭应用，使用 `MusicSplit.exe --cpu` 重新打开后重试。
- **普通音频格式**：WAV、OGG、MP3、FLAC、M4A、Opus、AAC、AIFF；受具体编码及文件完整性影响。
- **完全静音或无人声**：双轨允许有效的静音轨道，完全静音输入不会产生新的音源。分离效果会随素材变化。

### 直接处理 QQ、网易云和酷狗音乐文件

1. 将本地加密音频拖入应用。QQ MusicEx V1 需要 Windows 版 QQ 音乐保持登录并能够访问对应歌曲。
2. 应用支持 QQ MFLAC、MGG、QMC 系列，网易云 NCM，酷狗 KGM、KGMA、VPR、KGG 等格式的兼容解析。具体版本和密钥要求见[格式兼容说明](docs/ENCRYPTED_AUDIO.md)。
3. 选择「仅解密原始音频」、双轨或六轨，点击开始。
4. 项目验证解密结果并输出原始编码音频。FLAC 校验原始 PCM，其他容器使用完整解码检查；选择分轨时自动继续执行 CUDA 或 CPU 推理。

解密功能复用 [QM Unlock v2.2.2](https://github.com/mary20050520/qmunlock/tree/v2.2.2) 的 MIT 许可算法核心，无需另外启动 QM Unlock 桌面软件，也无需新增 Python 依赖。登录信息仅在处理用户提交的加密文件时读取，不写入项目配置或任务日志。普通未加密 MFLAC 不需要读取 QQ 音乐登录会话。

兼容解析器使用 Unlock Music CLI v0.2.20，保留已通过真实文件测试的 QQ MusicEx V1 路径。缺少实际样本或本地密钥的变体仍需单独验证。

命令行也可以单独生成无损 FLAC：

```powershell
$root = (Get-Location).Path
$py = Join-Path $root 'runtime\python.exe'
$env:Path = "$root\runtime;$root\runtime\Library\bin;$root\runtime\Scripts;$root\tools\ffmpeg;$env:Path"
& $py -E -B .\scripts\launch_app.py --prepare-only
& $py -E -B .\scripts\decrypt_mflac.py --input "C:\Music\song.mflac" --output "C:\Music\song.flac"
& $py -E -B .\scripts\decrypt_mflac.py --input "C:\Music\song.mgg" --output "C:\Music\song.ogg"
& $py -E -B .\scripts\decrypt_audio.py --input "C:\Music\song.ncm" --output-dir "C:\Music\Restored"
```

应用的后台服务仅监听本机。普通音频分离和解密后的 PCM 校验在本机完成；MusicEx 自动解密需要联网向 QQ 音乐获取本曲密钥。运行中的任务请等到结束后再关闭应用窗口。

## 双轨分离

将音频放入 `input/`（支持 OGG、WAV、FLAC、MP3、M4A），在项目根目录打开 PowerShell：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_pipeline.ps1 -SkipDownload
```

此流程用于源码开发环境。也可通过 `-InputFile "C:\path\to\song.ogg"` 指定文件，通过 `-StepSeconds 4` 设置窗口步长。默认使用 `input/` 中最新的音频。权重缺失时，请先使用模型管理导入有权使用的模型。

流程会检查环境和模型、解码音频、执行分离并独立验证输出。结果保存到 `output/run_<时间>_<曲名>/`，最近一次成功分离的目录写入 `output/LATEST_RUN.txt`。

## 六轨分离

先按上面的命令行示例配置并初始化便携运行环境，然后运行：

```powershell
& $py -E -B .\scripts\phase02\run_full.py "C:\path\to\song.ogg"
```

结果保存在 `output/phase02_htdemucs_6s/full_run/<时间>_<曲名>/`，也可用 `--output-dir` 指定一个新目录。脚本自动验证模型文件和分轨结果。

若模型缺失，请先在应用中导入。自定义模型路径可通过 `--model-dir` 指定。

## 目录结构

```text
MusicSeparation_AI/
├─ MusicSplit.exe       # Windows 应用入口
├─ MusicSplit.exe.config # WebView2 组件加载配置
├─ launcher/            # C# 启动程序源码
├─ runtime/             # 精简的离线 Python、PyTorch 和 CUDA/CPU 运行环境
├─ tools/ffmpeg/        # FFmpeg 与 FFprobe 共用运行库
├─ tools/webview2/       # 嵌入式桌面界面组件和离线运行时安装包
├─ input/                # 放置待处理音频
├─ output/               # 分轨结果、运行元数据及验证记录
├─ logs/                 # 双轨流程运行日志
├─ models/               # 模型权重、配置及校验信息
│  └─ phase02_demucs/    # Demucs 六轨模型
├─ scripts/              # 双轨分离、环境检查及验证脚本
│  ├─ decrypt_mflac.py  # MFLAC 解密、完整验证及无损封装修复
│  ├─ qmunlock_core/    # 解密算法、格式解析及 Windows QQ 登录适配
│  └─ phase02/          # 六轨分离、下载及验证脚本
├─ web/                  # 应用内嵌界面及本地 HTTP 服务
├─ docs/                 # 安装、便携版、代码原理及模型说明
├─ requirements.txt
└─ requirements.lock.txt
```

网页任务输入、解密结果、分离文件和日志都保存在各自任务目录 `output/web/<任务 ID>/`。命令行流程使用 `input/`、`output/` 和 `logs/`。启动故障记录位于 `logs/launcher.log`。

详细代码结构、任务调用流程、解密校验与多轨同步机制见 [项目代码工作原理](docs/PROJECT_ARCHITECTURE.md)。

## 历史验证与限制

- [模型来源及限制](docs/MODEL.md) 记录权重来源和校验值。
- MusicEx V1 已通过真实 MFLAC 的自动解密、原始 PCM 一致性校验和六轨 GPU 分离联调；仅解密模式也可独立生成和下载 FLAC。
- 双轨输出分别执行峰值归一化，因此直接相加不保证恢复原混音的电平。分离质量仍需试听，不存在官方分轨真值时无法计算真实 SDR。
- 项目支持桌面应用和命令行两种操作方式。


## FFmpeg 按需获取

发行 ZIP 不含 FFmpeg。首次处理音频时先检查用户指定目录、应用本地缓存和系统 PATH。找不到同版本的 FFmpeg/FFprobe 6–8 系列时，可在工作台指定现有 `bin` 目录，或同意从 [固定上游发布页](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-21-12-44) 获取 n8.1.4-43-gfc652537fd。固定 ZIP 按 SHA-256 校验，沿用模型管理的代理，完成后可离线使用。

固定构建为 LGPL 共享版。程序直接从上游获取，保留上游归档的许可证和通知。用户应遵守上游条款；如果另行转发该二进制，仍需自己履行对应源码等分发义务。当前 Windows 二进制发布还要独立核实随包的其他组件。
