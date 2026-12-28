# 模型来源与配置

## 模型标识

| 项目 | 值 |
|---|---|
| 友好名称 | BS-RoFormer-ViperX-1297 |
| 架构 | BS-RoFormer（Band-Split RoFormer） |
| checkpoint | `model_bs_roformer_ep_317_sdr_12.9755.ckpt` |
| 配置 | `model_bs_roformer_ep_317_sdr_12.9755.yaml` |
| 参数量 | 159,758,092 |
| 采样率 | 44,100 Hz |
| 输入 | 2 声道，8 秒窗口（3,528,000 samples） |
| 训练目标 | `Vocals` |
| 本阶段输出 | Vocals / Instrumental |
| 参考 SDR（audio-separator 模型列表，不是本项目实测） | vocals 11.7742 / instrumental 16.4511 |

## 文件与校验值

| 文件 | 大小 | SHA-256 |
|---|---:|---|
| `model_bs_roformer_ep_317_sdr_12.9755.ckpt` | 639,331,213 bytes | `5b84f37e8d444c8cb30c79d77f613a41c05868ff9c9ac6c7049c00aefae115aa` |
| `model_bs_roformer_ep_317_sdr_12.9755.yaml` | 2,273 bytes | `2bfdd16c656bd9519aba757cc4f8834b7ede675eb1e00ec4772d74ae1c41af7f` |

机器可读记录：[models/model_manifest.json](../models/model_manifest.json)。

## 下载来源

checkpoint（公开 UVR model repo）：

```text
https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/model_bs_roformer_ep_317_sdr_12.9755.ckpt
```

推理配置（audio-separator 的模型配置发布页）：

```text
https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/model_bs_roformer_ep_317_sdr_12.9755.yaml
```

下载由 [scripts/download_model.py](../scripts/download_model.py) 完成，支持 Range 断点续传，
先写 `.part`，大小和 SHA-256 都通过后才原子替换为正式文件。不会覆盖 input 中的音频。
应用内模型中心也登记了上述 checkpoint 地址，点击「下载安装」即可直接获取，无需手工填写地址；
下载前会确认权重授权提示。YAML 配置随应用提供并单独校验。

## 归属与许可

- 模型由 ViperX 训练，通过 UVR 公共模型仓库分发。
- 推理配置由 python-audio-separator 项目分发。
- checkpoint 内没有附带明确的许可证文件。使用模型、歌曲和输出音频前，请自行确认原发布者条款与版权授权；
  本项目只用于个人/研究性质的技术验证。
- 本项目不包含或重新分发原始歌曲。

## 两轨是如何得到的

该 checkpoint 的训练目标是人声，YAML 中 `num_stems: 1`。audio-separator 0.30.2 的 MDXC 路径
先预测 Vocals，再用归一化后的输入混音减去 Vocals 得到 Instrumental。这是两轨 BS-RoFormer 推理的标准做法。
因此：

- 两条 WAV 分别做了峰值归一化（本项目 `normalization_threshold=0.9`）；
- `vocals.wav + instrumental.wav` 不保证在电平上等于原始混音；
- 本项目的 `metadata.json` 记录了这种关系及相关系数，但没有把它伪装成 SDR。

## 本项目实际使用的推理参数

```json
{
  "model_file_dir": "models/",
  "output_format": "WAV",
  "normalization_threshold": 0.9,
  "amplification_threshold": 0.0,
  "use_soundfile": false,
  "use_autocast": false,
  "mdxc_params": {
    "segment_size": 256,
    "override_model_segment_size": false,
    "batch_size": 1,
    "overlap": 4.0,
    "pitch_shift": 0
  }
}
```

说明：audio-separator 0.30.2 的 MDXC 参数名 `overlap` 实际表示窗口步长（秒）。
模型窗口是 8 秒，所以 `overlap: 4.0` 等价于 4 秒步长、50% 重叠。FP32 推理峰值约 1.61 GiB。

只加载了这一个 BS-RoFormer 模型。没有调用 Demucs、AudioSep 或其他分离模型；包内存在的其他架构代码
只是 audio-separator 的依赖内容，未被使用。
