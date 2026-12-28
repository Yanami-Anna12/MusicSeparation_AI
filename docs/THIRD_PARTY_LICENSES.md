# 第三方依赖与模型授权清单

核查对象为 Windows x64 v0.1.0 候选包。项目原创代码的 MIT 许可仅覆盖 Yanami-Anna12 有权授权的内容。`UNKNOWN` 表示没有取得可核实的授权证据。

## 模型

| 精确文件 / 发布者 | 模型代码 | 权重授权与分发 | SHA-256 |
| --- | --- | --- | --- |
| `model_bs_roformer_ep_317_sdr_12.9755.ckpt`，ViperX 1297 / epoch 317，639331213 字节，由 UVR 模型库提供 | BS-RoFormer 与项目实际调用的 audio-separator 为 MIT。 | 权重许可、署名条件和公开再分发均 UNKNOWN。发行包排除权重；应用内按固定来源下载前须确认有权使用，再分发仍须另行获得授权。 | `5b84f37e8d444c8cb30c79d77f613a41c05868ff9c9ac6c7049c00aefae115aa` |
| `5c90dfd2-34c22ccb.th`，Meta AI Research / Demucs v4 `htdemucs_6s`，54996327 字节 | Demucs 源码 MIT。 | 维护者说明权重仅供科研且不适用源码 MIT。该模型权重的具体许可文本、署名要求及公开再分发授权 UNKNOWN。发行包排除权重；应用内下载前须确认用途符合上游条款。 | `34c22ccb381c6f9fdbf324f04e1e2fe21aaaf293f5ded163a162697ff9a02ddd` |
| `BS-Rofo-SW-Fixed.ckpt` 与 `BS-Rofo-SW-Fixed.yaml`，699412152 / 4852 字节，来自 Blakus 再上传镜像 | BS-RoFormer 架构实现为 MIT。 | 镜像标注 MIT，但原始训练者、授权链和公开再分发权限未确认。发行包排除权重；应用内下载前须确认有权使用，再分发仍须另行获得授权。 | CKPT `24e7d35ee9c64415673d3fd33e06a67cac2c103c5df6267ba1576459c775916e`；YAML `e17a3b4bac1b924bcb521f569dcbf8b0318c23effec026de81eb95351b5fc8af` |

- BS-RoFormer 证据：[UVR 发布资产](https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/model_bs_roformer_ep_317_sdr_12.9755.ckpt)、[架构实现及 LICENSE](https://github.com/lucidrains/BS-RoFormer)、[推理包装器](https://github.com/nomadkaraoke/python-audio-separator)、`models/model_manifest.json`。
- HTDemucs 证据：[Meta 原始权重资产](https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/5c90dfd2-34c22ccb.th)、[MIT 代码许可证](https://github.com/facebookresearch/demucs/blob/main/LICENSE)、[维护者的权重说明](https://github.com/facebookresearch/demucs/issues/327)、`models/phase02_demucs/download_manifest.json`。
- SW 6stem 证据：[Blakus 再上传镜像](https://huggingface.co/Blakus/bs_roformer_sw_6stem)、[另一镜像的许可标注](https://huggingface.co/enerjazzer/BS-ROFO-SW-Fixed)、[维护者关于来源的讨论](https://github.com/openmirlab/bs-roformer-infer/issues/3)。镜像的 MIT 标注不能证明原始权利人的授权。
- 包内配置和模型目录索引用于识别固定模型。配置来源分别为 [audio-separator model-configs](https://github.com/nomadkaraoke/python-audio-separator/releases/tag/model-configs) 和 [UVR model_repo](https://github.com/TRvlvr/model_repo/releases/tag/all_public_uvr_models)。模型权重的再分发权限不能从这些配置或源码的许可推断。

## 运行时

| 组件 | 实际版本、证据与分发要求 |
| --- | --- |
| FFmpeg / FFprobe | `n8.1.4-43-gfc652537fd-20261221` LGPL 共享构建，保留 `tools/ffmpeg/LICENSE.txt`、`SOURCE.txt`。公开分发前还需落实与二进制及构建选项一致的对应源码、构建脚本和通知交付。当前完整交付方案 UNKNOWN。[构建来源](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-21-12-44) · [FFmpeg 合规说明](https://ffmpeg.org/legal.html) |
| PyTorch / torchvision / torchaudio | `2.5.1+cu121` / `0.20.1+cu121` / `2.5.1+cu121`，BSD 系列。保留实际 wheel 的 LICENSE、NOTICE 和第三方版权项。[PyTorch 2.5.1 LICENSE](https://github.com/pytorch/pytorch/blob/v2.5.1/LICENSE) |
| NVIDIA 原生 DLL | CUDA 12.1 系列（cuBLAS、cuFFT、cuSPARSE、NVRTC 等），另含 cuDNN 9。CUDA 条款第 1.1.2、2.2 节与 Attachment A 对可分发文件和应用侧条件作了规定，cuDNN 有自己的运行库授权。实际 DLL 与适用版本的核对、版权通知及应用分发条款的完整覆盖仍为 UNKNOWN。[CUDA 12.1 EULA](https://docs.nvidia.com/cuda/archive/12.1.0/eula/index.html) · [cuDNN 许可](https://docs.nvidia.com/cudnn/latest/reference/eula/) |
| audio-separator / NumPy / SciPy / librosa / SoundFile / ONNX Runtime | `0.30.2` MIT、`1.26.4` BSD、`1.17.1` BSD、`0.11.0` ISC、`0.14.0` BSD、`1.32.0` MIT；来源为实际 wheel METADATA 与随包许可。原生 libsndfile 在 BSD Python 包之外另有 LGPL 义务。[libsndfile COPYING](https://github.com/libsndfile/libsndfile/blob/master/COPYING) |
| diffq-fixed | `0.2.4`，实际 wheel 的 METADATA 与 LICENSE 标注 CC BY-NC 4.0。商业使用/分发需要另行获得授权或替换该依赖。[许可全文](https://creativecommons.org/licenses/by-nc/4.0/legalcode) · [PyPI 项目](https://pypi.org/project/diffq-fixed/0.2.4/) |
| Python / Conda 组件 | Python `3.11.18` PSF-2.0；保留 `conda-meta` 中记录的原生库版本及许可，OpenSSL、xz、VC/UCRT 等组件有各自的条件。完整元数据来自 `runtime/conda-meta` 和 `runtime/Lib/site-packages`；分发义务的全面确认 UNKNOWN。[Python 许可证](https://docs.python.org/3.11/license.html) |
| WebView2 | SDK `1.0.3537.50` 与 Evergreen x64 离线安装器分别适用 SDK 和 Microsoft 运行时条款。保留本地 `LICENSE.txt`、`NOTICE.txt`、`SOURCE.txt`。[微软部署文档](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution) |
| 加密音频兼容 | Unlock Music CLI `0.2.20`、QMPC MMKV CLI `1.0.6`、本地 qmunlock 核心随附 MIT 许可。随包保留 `tools/unlock_music/` 下的 LICENSE、credits 和 SOURCE，以及 `scripts/qmunlock_core/LICENSE`。仅供有权访问的本地音频。[CLI 来源](https://git.um-react.app/um/cli/releases/tag/v0.2.20) · [QMPC 来源](https://git.um-react.app/um/qmpc-mmkv/releases/tag/v1.0.6) |

FFmpeg 该构建的 GitHub Releases 资产列表仅有二进制变体和校验清单，未列可直接对应的源码归档。已定位 [FFmpeg 基础提交](https://github.com/FFmpeg/FFmpeg/commit/fc652537fd46691a7f29c9dcd2de4aaca45cec6f) 及[发行构建脚本](https://github.com/FFmpeg-Builds/FFmpeg-Builds/blob/autobuild-2026-12-21-12-44/build.sh)。实际 `ffmpeg -buildconf` 含 `--enable-libmp3lame`、`--enable-libopus` 与 `--enable-libvorbis` 等选项，还需确认与发行二进制及链接外部组件对应的源码集合。

原生文件属性显示 `cudnn64_9.dll` 文件版本为 `9.1.0.70`。FFmpeg 对应源码交付及未确认的运行时分发条件尚待关闭。两份本地候选 ZIP 均未上传。

## FFmpeg 按需获取

发行 ZIP 不含 FFmpeg。首次处理音频时先检查用户指定目录、应用本地缓存和系统 PATH。找不到同版本的 FFmpeg/FFprobe 6–8 系列时，可在工作台指定现有 `bin` 目录，或同意从 [固定上游发布页](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-21-12-44) 获取 n8.1.4-43-gfc652537fd。固定 ZIP 按 SHA-256 校验，沿用模型管理的代理，完成后可离线使用。

固定构建为 LGPL 共享版。程序直接从上游获取，保留上游归档的许可证和通知。用户应遵守上游条款；如果另行转发该二进制，仍需自己履行对应源码等分发义务。当前 Windows 二进制发布还要独立核实随包的其他组件。
