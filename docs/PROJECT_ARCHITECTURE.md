# MusicSeparation_AI 代码工作原理

本项目是一个运行在 Windows 本机的音乐分轨应用。网页负责交互，Python HTTP 服务负责任务编排，推理脚本负责分离音轨（优先 CUDA，无兼容显卡时使用 CPU）。对于 QQ 音乐 MusicEx V1 的 MFLAC 文件，项目先解密并校验出无损 FLAC，再按用户选择执行分离。

## 1. 总体架构

```mermaid
flowchart TD
    UI["Windows 应用内嵌界面：上传、选择模式、试听、下载"]
    HTTP["web/server.py：本地 HTTP 接口"]
    STORE["JobStore：任务状态、进度、输出路径"]
    SOURCE["output/web/任务 ID/source"]
    TYPE{"是否为 MFLAC？"}
    IMPORT["decrypt_mflac.py：识别、解密与无损校验"]
    FLAC["已验证的 source.flac"]
    MODE{"选择模式"}
    TWO["BS-RoFormer 双轨推理"]
    SIX["Demucs htdemucs_6s 六轨推理"]
    VERIFY["独立验证 WAV 及运行记录"]
    RESULT["音轨与解密 FLAC"]
    MIX["Web Audio 统一时钟、采样级同步混音"]
    UI --> HTTP --> STORE
    HTTP --> SOURCE --> TYPE
    TYPE -->|普通音频| MODE
    TYPE -->|MFLAC| IMPORT --> FLAC --> MODE
    MODE -->|仅解密| RESULT
    MODE -->|双轨| TWO --> VERIFY
    MODE -->|六轨| SIX --> VERIFY
    VERIFY --> RESULT --> MIX
    RESULT --> UI
```

`MusicSplit.exe` 启动时选择可用的本机回环端口，在 WinForms 窗口内通过 WebView2 加载交互界面，模型也在当前电脑运行。普通音频的分离无需网络。MusicEx 加密文件需要通过 QQ 音乐服务获取当前账号有权访问的该曲资源密钥，音频文件的解密、验证和模型推理仍在本机完成。

## 2. 文件职责

| 文件 | 工作职责 |
| --- | --- |
| `MusicSplit.exe` / `launcher/MusicSplit.cs` | Windows 应用入口、内嵌 WebView2 工作台与原生保存对话框，管理服务及分轨子进程的生命周期。 |
| `scripts/launch_app.py` | 初始化、重新定位便携 Python 环境，启动 HTTP 服务。 |
| `web/index.html` | 上传、模式选择、结果面板、同步混音器和历史任务页面。 |
| `web/style.css` | 页面布局、状态和响应式样式。 |
| `web/app.js` | 上传、状态轮询、播放控制、音量和历史任务交互；包含 `SampleMixer`。 |
| `web/server.py` | 本地 HTTP API、文件接收、任务存储、子进程编排、音频流和文件下载。 |
| `scripts/decrypt_mflac.py` | 识别 MFLAC 内容、流式解密、完整 FLAC 解码校验与必要的无损封装修复。 |
| `scripts/qmunlock_core/musicex.py` | 解析 MusicEx V1 尾部，获取 Windows QQ 音乐当前会话，并请求对应资源密钥。 |
| `scripts/qmunlock_core/qmc2.py` | QM Unlock v2.2.2 的 MIT 许可 Python 解密算法核心。 |
| `scripts/common.py` | 音频探测、解码、校验和共用辅助函数。 |
| `scripts/check_environment.py` | 检查独立 Python 环境、CUDA、FFmpeg、模型和输入。 |
| `scripts/test_decode.py` | 检查常用音频格式能否被正确解码。 |
| `scripts/separate_bs_roformer.py` | 双轨分离、标准化输出及 GPU 运行数据记录。 |
| `scripts/verify_outputs.py` | 独立验证双轨结果。 |
| `scripts/phase02/run_full.py` | Demucs 六轨分离及验证流程。 |
| `scripts/phase02/validate_full.py` | 独立验证六轨结果，记录音质提示。 |
| `scripts/download_model.py`、`scripts/phase02/download_model.py` | 模型下载和文件哈希校验。 |
| `scripts/run_pipeline.ps1`、`scripts/run_step.py` | 双轨命令行完整流程和子进程日志转发。 |

## 3. 前端与 HTTP 服务

应用内嵌的 WebView2 界面通过文件选择框或拖放取得一个本地文件。前端限制格式与大小，并在 MFLAC 文件被选中时读取少量头尾字节，识别它是普通 FLAC 内容还是 MusicEx V1。识别过程不会向外部服务发送文件。

普通文件可以选择双轨或六轨。MFLAC 另外可以选择「仅解密 FLAC」。点击开始时，前端通过 XMLHttpRequest 发送文件内容与模式，进度条显示上传进度。服务端限制单文件大小为 2 GB，并在同一时刻只接受一个处理任务，避免模型同时占用 GPU。

每个任务使用随机 ID 建立独立目录。上传文件按二进制流写入，历史任务状态保存在 JSON 文件中。网页每隔约 1.8 秒读取任务状态和最新日志，因此刷新页面之后仍可查看已保存的任务。

主要接口：

| 方法与接口 | 用途 |
| --- | --- |
| `GET /api/info` | 返回显卡及本地模型文件状态。 |
| `GET /api/jobs` | 列出任务记录。 |
| `GET /api/jobs/<id>` | 查询一个任务的进度、输出与运行日志。 |
| `POST /api/jobs?mode=...&name=...` | 接收单个音频文件并创建任务。 |
| `GET /api/jobs/<id>/decrypted` | 试听或下载已通过验证的解密 FLAC。 |
| `GET /api/jobs/<id>/audio/<stem>.wav` | 读取任务的分离音轨，支持 HTTP Range 及下载。 |

下载接口只允许访问指定任务的已验证文件。服务端检查 Host 和上传请求来源，文件路径也限制在该任务目录中。

## 4. MFLAC / MGG 解密和完整性校验

统一入口为 scripts/decrypt_audio.py。它依据 scripts/audio_formats.py 的登记表识别 QQ、网易云和酷狗格式，优先走既有 MusicEx V1 路径，其余由本地 Unlock Music CLI 解析并验证。输出文件后缀根据实际恢复的容器决定，任务记录与下载接口共用这一结果。详细格式和版本限制见 [多平台加密音频兼容](ENCRYPTED_AUDIO.md)。

MGG MusicEx V1 使用相同的资源密钥获取与流式解密路径，验证解密后的 OggS 容器，并通过 FFprobe 校验音频参数及 FFmpeg 严格完整解码。输出保留原 OGG 编码数据，可试听、下载或直接进入分轨。MFLAC 仍沿用 FLAC STREAMINFO 与 PCM MD5 校验流程。

### 4.1 判断文件内容

`.mflac` 后缀不能单独决定实际格式。脚本先检查是否有标准 `fLaC` 头：如果有，直接按普通 FLAC 验证。如果不是普通 FLAC，则读取末尾 MusicEx V1 的结构，检查版本、尾部长度及资源标识。其他加密版本暂不支持。

### 4.2 获取密钥

网页服务在独立 Python 子进程中运行 `decrypt_mflac.py`。只有用户实际提交加密 MusicEx 文件时，子进程才会读取 Windows 上运行中的 QQ 音乐当前登录会话。读取范围限定于 QQ 音乐的登录配置和相关进程；当前文件的资源信息与登录凭据仅用于向 QQ 音乐的 HTTPS 接口请求该曲 EKEY。

该过程基于 [QM Unlock v2.2.2](https://github.com/mary20050520/qmunlock/tree/v2.2.2) 的 MIT 许可实现。Windows 读取方式及文件解析经过项目适配，Python QMC2 算法核心保持上游源码。登录令牌、EKEY 和接口响应不会写入任务 JSON、运行日志、网页或磁盘密钥缓存。子进程退出后，不保留登录会话数据。QQ 音乐必须保持登录，并且当前账号能够访问这个资源。

### 4.3 解密与校验

QMC2 核心将 EKEY 推导为文件解密密钥，然后按文件内的加密规则逐块处理音频密文。MusicEx 尾部是文件信息，不属于音频内容，因此不写入输出 FLAC。原始上传文件仍保留在当前任务目录。

解密之后，验证器读取 FLAC 的 STREAMINFO，确定原始采样率、位深、声道、样本数和 PCM MD5：

1. 使用 FFmpeg 完整解码，计算实际 PCM 样本数和 MD5。
2. 如果严格解码没有报错，而且样本数和文件内的校验值相符，则直接保存经过验证的 FLAC。
3. 如果存在帧标记或封装错误，先确认宽松解码得到的全部 PCM 与原始校验值完全一致。
4. 只有原始 PCM 校验一致时，才允许重新进行无损 FLAC 编码来修复封装。
5. 对修复文件再次执行严格解码，重验采样率、位深、声道、样本数和原始 PCM MD5。

因此封装修复不会改变音频的实际样本。如果真实音频数据存在损坏，任务会在调用模型之前停止。验证结果写入 `decryption.json`；网页可以独立下载或试听得到的 FLAC，之后才按选择进入 AI 分离流程。

## 5. 音乐分离与计算设备

### 双轨 BS-RoFormer

`separate_bs_roformer.py` 验证模型权重，把输入解码成模型需要的 44.1 kHz 立体声中间音频，并使用所选 CUDA 或 CPU 执行模型推理。项目配置使用 8 秒窗口和默认 4 秒步长。推理结果被规范命名为 `vocals.wav` 和 `instrumental.wav`。随后独立验证输出文件的格式、持续时间、输入哈希以及 GPU 工作记录等。

### 六轨 Demucs

`phase02/run_full.py` 验证 htdemucs_6s 模型文件，使用已有的推理参数在所选 CUDA 或 CPU 上执行六轨分离，得到 `vocals`、`drums`、`bass`、`guitar`、`piano` 和 `other` 六种 WAV。脚本调用 `validate_full.py` 独立检查六轨文件是否可读、格式是否一致、持续时间是否正确及是否存在异常。

某首歌曲可能没有某种乐器，因此单轨音量很低属于音质提示。真实分离质量还需通过试听判断。两个模型都以原始音频为输入并保留时间轴，网页不会对分轨文件再次执行模型推理。

## 6. 采样级多轨播放器

音乐中的多条音轨必须在相同采样位置播放。前端 `SampleMixer` 使用 Web Audio API 的同一个 `AudioContext`，不再用多个 HTML 音频播放器追赶各自的进度。

第一次播放时，程序逐条解码 WAV 为 AudioBuffer，并检查采样长度一致。每个音轨使用一个 AudioBufferSourceNode 和独立 GainNode，所有源节点按照相同的音频时钟时刻和完全相同的整数采样帧偏移同时启动。

- 勾选音轨时，将该轨的增益从静音提升到设定音量，它已与其他轨在同一时钟下运行。
- 取消勾选时，仅降低这条音轨的增益，不停止或重新定位播放源。
- 暂停或拖动共享进度条时，所有音轨统一从相同采样帧恢复。
- 界面的进度刷新定时器只更新显示，不修正任何音轨的速度或时间。

解密后的原始 FLAC 有独立的试听播放器；分离结果的混音使用上述采样级播放器。首次加载多个完整 WAV 需要一定内存和时间，加载完成后切换音轨无需重新读取或解码。

## 7. 运行产物和故障定位

```text
output/web/<任务 ID>/
├─ source.mflac、source.ogg、source.wav 等  # 上传原始音频
├─ source.flac                             # MFLAC 任务通过验证的无损输出
├─ decryption.json                        # FLAC 格式和 PCM 校验结果
├─ job.json                               # 任务状态、文件信息
├─ console.log                            # 处理日志
├─ verification.log                       # 双轨独立验证日志（对应模式）
└─ result/
   └─ ...                                 # 双轨运行目录或六轨 WAV、元数据和验证记录
```

处理 MusicEx 失败时，优先检查 QQ 音乐是否仍处于登录状态、账号是否能播放该曲以及程序权限级别是否一致。如果 FLAC PCM 校验失败，项目会停止处理，不把部分音频交给模型。模型不存在或 CUDA 不可用时，查看网页日志以及对应运行目录的验证记录。

直接使用命令行时，可先运行 `scripts/decrypt_mflac.py`，指定输入、输出和可选报告路径，生成经过验证的 FLAC，然后用双轨或六轨的原有命令运行分离。网页会自动衔接两个步骤。

## 8. 验证方式

项目采用合成音频检查各格式解码、实际 GPU 推理、输出 WAV、HTTP 文件下载和多轨播放器同步。MusicEx 导入另外以已获得访问权限的真实 MFLAC 验证密钥请求、解密和原始 PCM 校验。测试音频与临时运行结果保存在临时目录，运行结束后清理。

