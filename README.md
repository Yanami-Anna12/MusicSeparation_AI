# MusicSeparation_AI

本地音乐源分离工具，支持 NVIDIA CUDA 加速和 CPU 分轨。支持将混音歌曲输出为人声和伴奏，或进一步拆为六条独立音轨。

GitHub 仓库包含源码、文档、模型配置和实验代码。便携运行环境、第三方运行库、模型权重、音频和任务数据单独保存在本地。克隆源码后，请参考 [安装记录](docs/INSTALLATION.md) 和 [便携版说明](docs/PORTABLE.md) 准备依赖、模型及运行组件。

## Windows 便携版

双击项目根目录的 `MusicSplit.exe` 即可打开独立的 Windows 应用窗口。精简版内置 Python、PyTorch CUDA/CPU 运行库、共享 DLL 版 FFmpeg、两个完整模型及 WebView2 桌面界面，无需额外安装 Python 或 Conda。没有可用的 NVIDIA CUDA 时自动使用 CPU。将整个文件夹复制到另一台 Windows 10/11 64 位电脑即可使用，启动时自动重新定位运行环境。详细要求和重新打包方法见 [便携版说明](docs/PORTABLE.md)。

| 模式 | 模型 | 结果 |
| --- | --- | --- |
| 双轨 | BS-RoFormer-ViperX-1297 | `vocals.wav`、`instrumental.wav` |
| 六轨 | Demucs htdemucs_6s | `vocals.wav`、`drums.wav`、`bass.wav`、`guitar.wav`、`piano.wav`、`other.wav` |
| 仅解密 | QM Unlock MusicEx V1 | 原始、经过完整校验的无损 FLAC |

## 环境

开发环境使用独立 Conda 环境 `musicsplit`，Python 3.11、PyTorch 2.5.1+cu121、audio-separator 0.30.2，以及 FFmpeg/FFprobe。已在 NVIDIA RTX 3060 Laptop 6 GiB 上验证推理，也已禁用 CUDA 并通过 CPU 实际推理测试。CPU 通常显著慢于 GPU。

安装与依赖版本见 [安装记录](docs/INSTALLATION.md)、[requirements.txt](requirements.txt) 和 [requirements.lock.txt](requirements.lock.txt)。模型权重已经存放在 `models/` 中。

## 桌面应用界面（推荐）

双击 `MusicSplit.exe`，本地分轨工作台会直接显示在应用窗口内。窗口可以调整大小、最大化，下载音轨时弹出 Windows 保存文件对话框。关闭应用窗口即可退出。需要强制 CPU 模式时，在 PowerShell 中执行：

```powershell
.\MusicSplit.exe --cpu
```

选择或拖入音频、选择双轨或六轨模式，点击「开始分离」。完成后可逐轨试听和下载 WAV，也可以在多轨同步试听区域勾选需要的音轨。首次播放载入所有 WAV，并使用共享的 Web Audio 时钟从相同采样帧启动全部音轨。勾选与取消勾选仅改变音轨增益，不会改变其节拍或播放位置；共享进度条按采样帧定位所有音轨。历史任务及运行日志保存在 `output/web/` 中；界面支持重新打开历史结果。为了避免同时占用计算资源，应用一次只处理一个任务。

### 直接处理 QQ 音乐 MFLAC

1. 保持 Windows 版 QQ 音乐打开并登录，确保账号可以访问该曲。
2. 将 `.mflac` 拖入应用，界面会识别普通 FLAC 和 MusicEx V1 加密文件。
3. 选择「仅解密 FLAC」、双轨或六轨，点击开始。
4. 项目自动获取当前文件的密钥、解密并完整校验 PCM。可以独立试听及下载无损 FLAC；选择分轨时会自动继续执行 CUDA 或 CPU 推理。

解密功能复用 [QM Unlock v2.2.2](https://github.com/mary20050520/qmunlock/tree/v2.2.2) 的 MIT 许可算法核心，无需另外启动 QM Unlock 桌面软件，也无需新增 Python 依赖。登录信息仅在处理用户提交的加密文件时读取，不写入项目配置或任务日志。普通未加密 MFLAC 不需要读取 QQ 音乐登录会话。

暂支持 Windows QQ 音乐 MusicEx V1 的 MFLAC；旧 QMC、其他平台加密格式及其他 MusicEx 版本暂不支持。

命令行也可以单独生成无损 FLAC：

```powershell
$root = (Get-Location).Path
$py = Join-Path $root 'runtime\python.exe'
$env:Path = "$root\runtime;$root\runtime\Library\bin;$root\runtime\Scripts;$root\tools\ffmpeg;$env:Path"
& $py -E -B .\scripts\launch_app.py --prepare-only
& $py -E -B .\scripts\decrypt_mflac.py --input "C:\Music\song.mflac" --output "C:\Music\song.flac"
```

应用的后台服务仅监听本机。普通音频分离和解密后的 PCM 校验在本机完成；MusicEx 自动解密需要联网向 QQ 音乐获取本曲密钥。运行中的任务请等到结束后再关闭应用窗口。

## 双轨分离

将音频放入 `input/`（支持 OGG、WAV、FLAC、MP3、M4A），在项目根目录打开 PowerShell：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_pipeline.ps1 -SkipDownload
```

也可通过 `-InputFile "C:\path\to\song.ogg"` 指定文件，通过 `-StepSeconds 4` 设置窗口步长。默认使用 `input/` 中最新的音频。如果权重文件缺失，移除 `-SkipDownload` 重新运行。

流程会检查环境和模型、解码音频、执行分离并独立验证输出。结果保存到 `output/run_<时间>_<曲名>/`，最近一次成功分离的目录写入 `output/LATEST_RUN.txt`。

## 六轨分离

先按上面的命令行示例配置并初始化便携运行环境，然后运行：

```powershell
& $py -E -B .\scripts\phase02\run_full.py "C:\path\to\song.ogg"
```

结果保存在 `output/phase02_htdemucs_6s/full_run/<时间>_<曲名>/`，也可用 `--output-dir` 指定一个新目录。脚本自动验证模型文件和分轨结果。

若模型缺失，先运行以下下载脚本：

```powershell
& $py -E -B .\scripts\phase02\download_model.py
```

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

