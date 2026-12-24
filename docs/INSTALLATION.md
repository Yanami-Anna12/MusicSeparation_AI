# 安装与环境记录

- 日期：2026-12-14（Asia/Shanghai）
- 项目实际路径：`C:\Users\12966\Documents\SPON\音频ai项目\MusicSeparation_AI`
- 需求中写的 `D:\MusicSeparation_AI` 不存在；执行机只有 `C:` 盘，未创建/修改盘符。

## 1. 安装前基线

| 检查项 | 结果 |
|---|---|
| Windows | Windows 10 专业版 10.0.19045，x64 |
| Conda | 4.12.0，base `C:\Users\12966\miniconda3` |
| 全局 Python | 3.7.13（`C:\Users\12966\miniconda3\python.exe`），pip 24.0 |
| GPU | NVIDIA GeForce RTX 3060 Laptop GPU，6144 MiB，compute capability 8.6 |
| NVIDIA 驱动 | 596.21；`nvidia-smi` 报告 CUDA Version 13.2 |
| ffmpeg | 已有 `2025-12-18-git-78c75d546a-full_build` |
| 输入 | 1 个 OGG，10,781,367 bytes |

没有安装/升级 NVIDIA 驱动、系统 CUDA Toolkit，也没有改动 base 环境。

## 2. 创建独立 Conda 环境

目标环境名：`musicsplit`。

首次尝试正常的在线创建时，旧版 Conda 报：

```text
ProxyError: Conda cannot proceed due to an error in your proxy configuration.
```

同时机器上的 pip、PyPI 和 GitHub 网络是正常的，且 Conda 包缓存已有 Python 3.11 包。
为了不在未说明的情况下改代理/网络配置，改用缓存离线创建：

```powershell
conda create -n musicsplit python=3.11 --offline -y
```

结果：

```text
Python 3.11.18
pip 26.2.2
环境: C:\Users\12966\miniconda3\envs\musicsplit
```

没有执行 `conda init`，没有把环境写入用户/系统的 `PATH`。后续全部通过解释器绝对路径运行。

## 3. 安装 CUDA 版 PyTorch

RTX 3060 是 Ampere（sm_86），使用官方 CUDA 12.1 Windows wheel：

```powershell
$py = "C:\Users\12966\miniconda3\envs\musicsplit\python.exe"

& $py -m pip install --no-cache-dir `
  torch==2.5.1+cu121 torchaudio==2.5.1+cu121 `
  --index-url https://download.pytorch.org/whl/cu121
```

安装结果：

- `torch 2.5.1+cu121`
- `torchaudio 2.5.1+cu121`
- `torch.version.cuda == 12.1`
- cuDNN 90100
- `torch.cuda.is_available() == True`
- 2048×2048 CUDA matmul 通过

日志：[logs/01_pytorch_install.log](../logs/01_pytorch_install.log)、
[logs/02_torch_cuda_check.log](../logs/02_torch_cuda_check.log)

## 4. 依赖冲突的处理记录

`audio-separator` 通过 `onnx2torch` 间接要求 `torchvision`。第一次预演安装时，pip 计划安装最新的
`torchvision 0.29.2`，这会把已经装好的 `torch 2.5.1+cu121` 替换成 CPU 版 `torch 2.15.0`。
这会让 GPU 推理失效，因此没有直接执行该计划。

处理方式：先从 PyTorch CUDA 12.1 索引安装与 torch 2.5.1 严格配套的：

```powershell
& $py -m pip install --no-cache-dir torchvision==0.20.1+cu121 `
  --index-url https://download.pytorch.org/whl/cu121
```

再次执行 `pip install --dry-run "audio-separator[cpu]==0.30.2"`，确认不会再替换 torch。
这不是用 `--no-deps` 绕过依赖，而是把间接依赖固定到同一套 CUDA 版本。

### 为什么使用 audio-separator 0.30.2

- 0.30.2 是依赖仍可从稳定 PyPI 解析的版本；更新的版本引入 `onnx-weekly` 预发布轮子和
  `onnx2torch-py313`，不适合作为本项目需要可复现安装的基线。
- BS-RoFormer 的 PyTorch checkpoint 不需要 ONNX Runtime 的 GPU provider；CPU 版 ONNX Runtime
  只是包导入所需，实际推理完全由 PyTorch CUDA 完成。
- `pip check` 结果：`No broken requirements found.`

安装音频依赖：

```powershell
& $py -m pip install "audio-separator[cpu]==0.30.2"
```

关键版本：

| 包 | 版本 |
|---|---|
| audio-separator | 0.30.2 |
| numpy | 1.26.4 |
| scipy | 1.17.1 |
| librosa | 0.11.0 |
| soundfile | 0.14.0 |
| torch / torchaudio | 2.5.1+cu121 |
| torchvision | 0.20.1+cu121 |
| onnxruntime | 1.32.0 (CPU, 非 BS-RoFormer 推理路径) |

完整版本见 [requirements.lock.txt](../requirements.lock.txt) 和
[logs/03_environment_freeze.log](../logs/03_environment_freeze.log)。

## 5. ffmpeg

没有安装新的 ffmpeg，也没有改 `PATH`。使用的是机器上已有的：

```text
C:\Program Files\ffmpeg-2025-12-18-git-78c75d546a-full_build\bin\ffmpeg.exe
C:\Program Files\ffmpeg-2025-12-18-git-78c75d546a-full_build\bin\ffprobe.exe
ffmpeg version 2025-12-18-git-78c75d546a-full_build-www.gyan.dev
```

用途：OGG → float32 WAV 解码、最终 WAV 校验。

## 6. BS-RoFormer 模型

下载命令：

```powershell
$py -E .\scripts\download_model.py
```

下载器支持 HTTP Range 断点续传；第一次下载在约 235 MiB 处发生 `IncompleteRead`，
脚本保留 `.part` 文件并继续，最后完整校验：

| 文件 | 大小 | SHA-256 |
|---|---:|---|
| `model_bs_roformer_ep_317_sdr_12.9755.ckpt` | 639,331,213 | `5b84f37e8d444c8cb30c79d77f613a41c05868ff9c9ac6c7049c00aefae115aa` |
| `model_bs_roformer_ep_317_sdr_12.9755.yaml` | 2,273 | `2bfdd16c656bd9519aba757cc4f8834b7ede675eb1e00ec4772d74ae1c41af7f` |

来源与归属见 [MODEL.md](MODEL.md)。

## 7. 环境隔离与系统变量

检查时发现机器预先存在：

```text
PYTHONPATH=C:\Users\12966\AppData\Roaming\Python\Python38\site-packages
CUDA_VISIBLE_DEVICES=0
```

两者均未修改。为了避免 Python 3.8 的旧用户目录污染 3.11 的 Conda 环境，
所有官方运行入口都使用 `python -E`（忽略 `PYTHON*` 环境变量，不写入它们）。
在当前隔离启动下，关键模块来源全部是：

```text
C:\Users\12966\miniconda3\envs\musicsplit\Lib\site-packages\...
```

检查日志：[logs/17_isolated_env_check.log](../logs/17_isolated_env_check.log)、
[logs/16_isolation_check_after.log](../logs/16_isolation_check_after.log)。

base 环境复核：

```text
Python 3.7.13
pip 24.0
```

## 8. 安装期间出现过的问题

1. **Conda 在线创建失败**：见第 2 节，用缓存离线创建，未改代理。
2. **torchvision 会拉低 PyTorch**：见第 4 节，先固定匹配的 CUDA torchvision。
3. **模型下载中断**：见第 6 节，下载器支持断点续传，最终哈希通过。
4. **Windows PowerShell 5.1 把 stderr 当终止错误**：首次整曲运行时，tqdm/第三方日志写入 stderr，
   在 `$ErrorActionPreference='Stop'` 下被错误地当成失败，Python 进程被提前终止。
   已修正包装器，并增加 `run_step.py` 在管道层合并 stdout/stderr，保留真实退出码。
   这次失败没有被计为成功；最终验收使用修正后的完整重跑结果。

相关日志：[logs/15_incident_powershell_abort_separation.log](../logs/15_incident_powershell_abort_separation.log)、
[logs/pipeline_20261214_161325.log](../logs/pipeline_20261214_161325.log)。

## 9. 复现命令

```powershell
conda create -n musicsplit python=3.11 -y
$py = "$env:USERPROFILE\miniconda3\envs\musicsplit\python.exe"
& $py -m pip install -r .\requirements.txt
& $py -E .\scripts\check_environment.py
& $py -E .\scripts\download_model.py
```

推荐直接使用完整入口：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_pipeline.ps1
```
