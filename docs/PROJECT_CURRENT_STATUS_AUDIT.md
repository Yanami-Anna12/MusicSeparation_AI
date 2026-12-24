# MusicSeparation_AI 项目现状审计

审计以静态检查和版本查询为主，没有启动模型推理、安装依赖或读取登录会话。当前目录为 `C:\Users\12966\Documents\SPON\音频ai项目\MusicSeparation_AI`，与指定路径一致。`git status --short --branch` 返回非 Git 仓库，当前分支及未提交修改为 UNKNOWN。

## 执行摘要与进度

项目是 Windows 桌面音频分离应用，已有本地文件输入、双轨与六轨离线分离、技术验证、结果保存及采样级同步试听。MFLAC 文件处理已有实现。四轨、WASAPI 捕获、无文件的完整 PCM 推理入口、边播放边分离及增量输出尚未实现。底层依赖存在数组预处理，完整业务链仍以文件和进程为中心。历史文档描述过模型运行，但当前项目内缺乏对应原始性能记录，本轮未重新推理。

## 项目目录

```text
MusicSeparation_AI/
├─ MusicSplit.exe、MusicSplit.exe.config、README.md、requirements*.txt、.gitignore
├─ launcher/ MusicSplit.cs、MusicSplit.ico、MusicSplit.exe.config
├─ web/ index.html、style.css、app.js、server.py
├─ scripts/ common.py、launch_app.py、build_portable.py、check_environment.py
│  ├─ separate_bs_roformer.py、verify_outputs.py、test_decode.py
│  ├─ decrypt_mflac.py、download_model.py、run_step.py、run_pipeline.ps1
│  ├─ phase02/ run_full.py、validate_full.py、download_model.py
│  └─ qmunlock_core/ __init__.py、musicex.py、qmc2.py、README.md、LICENSE
├─ models/ 模型权重、配置与清单
│  └─ phase02_demucs/ 六轨权重与配置
├─ runtime/ 便携 Python 与依赖
├─ tools/ ffmpeg/、webview2/ 运行组件
├─ input/ 输入数据
├─ output/ 任务及输出数据
├─ logs/、log/ 日志目录
└─ docs/ INSTALLATION.md、MODEL.md、PORTABLE.md、PROJECT_ARCHITECTURE.md、PROJECT_CURRENT_STATUS_AUDIT.md
```

大型运行环境、模型权重、缓存和个人任务内容不展开。模型及运行环境的目录仍保留，未对其做任何更改。

## 环境与依赖

实际只读检查得到 Windows 10 专业版 10.0.19045 Build 19045，NVIDIA GeForce RTX 3060 Laptop GPU，显存 6144 MiB，驱动 596.21。项目 `runtime/python.exe` 为 Python 3.11.18 x64。PyTorch 2.5.1+cu121，`torch.version.cuda` 为 12.1，`torch.cuda.is_available()` 为 True。这是设备可用性检查，不是模型推理测试。项目使用便携 runtime；历史 `docs/INSTALLATION.md` 记录开发 Conda 环境 musicsplit，当前 Conda 激活状态 UNKNOWN。

实际包元数据为 audio-separator 0.30.2、torchaudio 2.5.1+cu121、NumPy 1.26.4、SciPy 1.17.1、librosa 0.11.0、SoundFile 0.14.0、onnxruntime 1.32.0。独立 demucs、sounddevice、PyAudioWPatch、pyaudio 包未安装；audio-separator 自带 Demucs 实现。系统 WASAPI 可用设备和设置 UNKNOWN。

随包 FFmpeg 为 n8.1.4-43-gfc652537fd-20261221。`-codecs` 显示 AAC、FLAC、MP3、Opus、Vorbis、PCM s16le、s24le、f32le 编解码能力，应用界面不一定提供对应输出选项。`requirements.lock.txt` 是历史锁定记录。

## 架构和调用关系

`MusicSplit.exe` → `launcher/MusicSplit.cs` 的 WinForms/WebView2 → `scripts/launch_app.py:13,45` 初始化运行环境并启动 `web/server.py:444` → `JobStore` 接收和持久化任务 → `process_job` 启动分离子进程 → 验证及文件输出 → `web/app.js:17` 的 `SampleMixer` 共同时钟试听。应用启动时选择本地回环端口，整个处理链运行在本机。

使用流程为双击 EXE、选择或拖入音频、选择模式、开始处理，完成后选择音轨试听并保存。`web/server.py:23,181,399` 定义模式、分支与上传接口。配置分散在 Python 常量、命令行参数、模型 YAML 和依赖默认值，没有统一模型与输入输出插件配置。

## 核心模块及接口

| 文件和行号 | 职责及关键接口 |
| --- | --- |
| `web/server.py:37,68,95,181,311,399` | `JobStore.create(name, mode, size) -> dict`、`detail(job_id) -> dict` 管理任务；`process_job(store, job_id, source: Path) -> None` 调度；HTTP 接收和输出文件。 |
| `scripts/common.py:33,55,63,189,228,269,305` | `select_compute_device() -> str`、`configure_separator_device(separator, device) -> None`、`probe_audio(path) -> dict`、`decode_to_wav(...) -> dict`、`load_wav(path) -> (array, int)`，设备、解码、统计及发布。 |
| `scripts/separate_bs_roformer.py:106,134,175` | `find_stem_outputs(output_files, raw_dir) -> dict`、`waveform_comparison(decoded_path, vocals_path, instrumental_path) -> dict`、`main() -> int`，双轨推理。 |
| `scripts/phase02/run_full.py:423,699,759` | 六轨设备与模型编排；`copy_canonical_stems(mapping, run_dir) -> dict`。 |
| `scripts/phase02/validate_full.py:141,168` | 六轨技术验证；`rms_windows(data, sample_rate) -> list[float]`、`main() -> int`。 |
| `scripts/verify_outputs.py:72,198` | `verify(run_dir) -> tuple[dict, dict]` 和双轨验证命令。 |
| `scripts/check_environment.py:78`、`scripts/test_decode.py:33` | `collect_environment(check_model=True, source=None) -> tuple` 环境检查和文件解码检查。 |
| `scripts/decrypt_mflac.py:51,69,133,202` | 输入识别及 FLAC 校验，`normalize_flac(source, destination, report_path=None) -> dict`。`qmunlock_core/` 为格式处理依赖，本轮未读取账号数据。 |
| `scripts/download_model.py`、`scripts/phase02/download_model.py` | 模型下载与校验，本轮未运行。 |
| `scripts/run_pipeline.ps1`、`scripts/run_step.py:21` | 双轨命令行流水线和子进程输出。 |
| `scripts/build_portable.py:79,99` | 编译与打包，本轮未运行。 |
| `web/app.js:17`、`index.html`、`style.css` | 同步播放器、应用界面和样式。 |

## 输入能力

`web/server.py:23,399` 接受 WAV、OGG、MP3、FLAC、MFLAC、M4A、OPUS、AAC、AIFF/AIF，上传流写入任务目录，限制 2 GiB。双轨 `scripts/separate_bs_roformer.py:242` 调用 `common.py:228` 通过 FFmpeg 转为 44.1 kHz、立体声、`pcm_f32le` 中间 WAV；六轨 `phase02/run_full.py:759` 将路径传给 audio-separator。解码成败依赖实际编码器及文件。

`common.py:275,305` 通过 SoundFile 读取 float32、形状 `[帧,声道]`。依赖 `runtime/Lib/site-packages/audio_separator/separator/common_separator.py:196` 的 `prepare_mix` 可接 ndarray 并转置为 `[声道,采样]`，单声道复制成立体声，路径输入由 librosa 加载及重采样；数组输入没有采样率协商。外层 `separator.py:754` 和 `common_separator.py:234` 仍使用文件名及读取文件时长，因此底层数组辅助不构成完整 PCM、Tensor、BytesIO 或管道任务接口。双轨存在中间音频文件，上传和分轨结果也落盘。

WASAPI PCM 可以借鉴现有采样率、声道、设备选择及验证规则，但需新增捕获和格式协商，改造文件路径、缓冲、模型与输出接口，并明确交错格式、时钟及重采样。

## 模型与推理

| 模型 | 权重与现有配置 |
| --- | --- |
| BS-RoFormer-ViperX-1297 | `models/model_bs_roformer_ep_317_sdr_12.9755.ckpt`，639331213 bytes；同名 YAML 配置 44.1 kHz、双声道、352800 采样、1 个训练目标。项目输出 vocals、instrumental。`scripts/separate_bs_roformer.py:260-331` 构造 `Separator`、加载模型、调用 `separate(path)`，默认 FP32、batch 1、步长 4 秒、阈值 0.9、pitch 0，可选 autocast。 |
| Demucs htdemucs_6s | `models/phase02_demucs/5c90dfd2-34c22ccb.th`，54996327 bytes；`htdemucs_6s.yaml` 绑定 5c90dfd2。输出 vocals、drums、bass、guitar、piano、other，44.1 kHz，segment 6 秒、shifts 1、overlap 0.25、分段启用、无 autocast，见 `scripts/phase02/validate_full.py:47-54`、`run_full.py:550-584`。 |

历史 `docs/PROJECT_ARCHITECTURE.md` 声称进行过实际模型测试，但本轮未找到可复核的原始记录，因此历史成功测试的详细条件及数据 UNKNOWN。`docs/MODEL.md` 的“没有调用 Demucs”与现有六轨实现冲突。当前权重及项目模式中未发现四轨 htdemucs；四轨未完成。`common.py:33` 自动选 CUDA 或 CPU，允许环境变量强制。当前 `process_job` 每次启动子进程并创建 separator，没有跨任务预加载接口；`demucs_separator.py:111` 在 separate 内构建模型。当前代码通过 audio-separator 调用，底层模型直接调用需要改造和验证，并非断言模型只能依赖此封装。

## 分块、拼接及完整上下文

BS 实际走 `runtime/Lib/site-packages/audio_separator/separator/architectures/mdxc_separator.py:210-267` 的 RoFormer 分支。YAML `inference.dim_t=801`、hop_length 441，窗口 352800 采样即 8 秒，步长 176400 采样即 4 秒，50% 重叠。使用 SciPy Hamming 窗加权累加，再除以权重；尾部不足窗口时回取尾部窗口。短于一个窗口时的切片和权重兼容性 UNKNOWN，需专项验证。非 RoFormer 分支的补零规则不可直接套用。

Demucs 配置 6 秒窗口、0.25 重叠，名义步长 4.5 秒；`runtime/Lib/site-packages/audio_separator/separator/uvr_lib_v5/demucs/apply.py:112,200-250` 有边界零填充、三角权重 overlap-add 和归一化。STFT/ISTFT 所在具体模型文件及全部边界参数 UNKNOWN，需要进一步阅读实际调用模型源码。`mdxc_separator.py:136,149` 对完整混音与输出归一化。当前处理、保存和验证依赖完整输入，不能直接用于流式；缺少未来上下文、边界处理和跨窗增益可能产生接缝、泵音或串音。

## 多轨与输出

两轨、六轨由固定模式和不同脚本实现，`web/server.py:23` 硬编码音轨，四轨和动态音轨数未实现。`web/app.js:17-150` 将完整音轨载入 AudioBuffer、检查长度，以同一 AudioContext 和采样偏移启动，勾选通过增益控制；这属于播放同步。

默认分轨 WAV、44.1 kHz、立体声。双轨中间 WAV 是 float32，但依赖的默认 pydub 写出路径在 `common_separator.py:253-304` 将数组转换为 int16，所以分轨默认路径是 16-bit PCM。分轨的 Float32、24-bit WAV、FLAC 没有项目输出选项；FFmpeg 支持这些格式，MFLAC 独立 FLAC 输出也存在，不代表分轨 FLAC 已实现。六轨具体最终编码应按实际输出复核。

输出峰值归一化阈值 0.9；`verify_outputs.py:72` 与 `phase02/validate_full.py:328-428` 检查可读性、finite、削波、时长及轨长，低电平会告警。`common_separator.py:262` 的近静音输出可能跳过写文件，存在安静音轨缺失风险。尚无增量文件写入和直接内存返回接口。输出目录及规范命名见 `web/server.py:181-235`、`phase02/run_full.py:699`。

## 性能与音质

本轮未做推理或性能测试。`docs/MODEL.md` 声称历史 BS FP32 GPU 峰值约 1.61 GiB，原始数据未在当前项目找到，测试条件及复现性 UNKNOWN。模型加载耗时、GPU 推理耗时、总耗时、RTF、GPU 利用率、CPU/内存占用和单窗口耗时均 UNKNOWN。脚本有记录实时因子的代码（`separate_bs_roformer.py:491-494`），不能当作本轮数据。

`verify_outputs.py:167` 和 `phase02/validate_full.py:556` 说明缺少参考真值，不能据此计算 SDR。标准参考音轨、SI-SDR 实现和主观听感测试 UNKNOWN；技术验证不等于分离质量评估。

## 系统音频捕获扩展可行性

方案 A 完整 PCM 缓存可以复用模型权重、设备选择、验证及写出思路。需新增 WASAPI 捕获、设备和格式协商、捕获状态与内存缓存，改造文件接口和分离输出。44.1 kHz 双声道 float32 约 0.34 MiB/s、约 1.18 GiB/小时，实际还需模型、各音轨和多份数组内存。系统回环可能混入通知和其他程序，需隔离播放设备、音频路由或支持的进程级捕获；现有代码不能保证隔离。

方案 B 环形缓冲和滑动窗口还需常驻模型、时间戳、背压、上下文补偿、加权拼接、增量编码与状态管理。BS 8 秒和 Demucs 6 秒窗口、重叠及未来上下文影响延迟。必须实测窗口耗时、RTF、尾延迟、显存及缓冲积压，平均快于实时也不保证持续稳定。采集丢帧、漂移及不一致的分窗归一化会影响音质和同步。

两轨和六轨已有模型基础，但均需大幅改造接口；四轨需另选、验证模型权重和授权，实际效果 UNKNOWN。暂停、停止、切歌、捕获中断需要状态机、缓冲边界、尾窗 flush 和时间戳策略；当前 JobStore 没有实现这些能力。

## 问题、未知项和审计限制

- 项目文档的 Demucs 状态已过时。模型加载、输入文件及音轨写出耦合；长文件有内存与磁盘风险。
- 系统设备配置、WASAPI 格式、干净机器部署、其他 GPU、实时吞吐和音质均 UNKNOWN。
- WebView2 安装与首次运行环境迁移本轮未执行。
- 未读取项目外个人文件、会话或令牌，也没有启动长时间测试。

## 实际执行与文件变更

执行 `Get-Location`、`git status --short --branch`、`Get-ChildItem`、`rg --files` 和 `rg -n`；通过 `Get-CimInstance Win32_OperatingSystem`、`nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader` 查询系统；以 `runtime/python.exe -E -B -c` 查询 Python 包元数据及 CUDA 可用性；使用 `tools/ffmpeg/ffmpeg.exe -version` 和 `-codecs` 查询版本与编解码器。未安装、下载、运行模型、修改系统或 Git。

仅新增本审计报告，未修改业务代码、配置、测试、权重或环境，未移动或删除已有文件。现有项目具备文件驱动离线两轨和六轨基础；系统采集及准实时处理需要输入、常驻推理、拼接、输出与生命周期的进一步解耦和实测。
