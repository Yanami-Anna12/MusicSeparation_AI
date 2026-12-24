# WASAPI Loopback Phase 1

独立实验。运行命令均从 MusicSeparation_AI 根目录执行。复用便携 Python、NumPy、SciPy 和 SoundFile，PyAudioWPatch 固定版本只安装到实验目录。

```powershell
& runtime/python.exe -I -B -m pip --disable-pip-version-check install --no-deps --no-cache-dir --only-binary=:all: --target experiments/phase03_wasapi_capture/_deps PyAudioWPatch==0.2.12.9
& runtime/python.exe -E -B experiments/phase03_wasapi_capture/device_inspector.py
& runtime/python.exe -E -B experiments/phase03_wasapi_capture/run_capture_test.py --seconds 3 --label silence --play-silence
& runtime/python.exe -E -B experiments/phase03_wasapi_capture/run_capture_test.py --seconds 11 --play-test --label signal10
& runtime/python.exe -E -B experiments/phase03_wasapi_capture/run_capture_test.py --seconds 61 --play-test --label signal60
& runtime/python.exe -E -B experiments/phase03_wasapi_capture/run_capture_test.py --seconds 15 --stop-after 2 --play-silence --label stop
& runtime/python.exe -E -B -m unittest discover -s experiments/phase03_wasapi_capture/tests -v
```

生成信号测试播放 10 或 60 秒的双声道合成音频，捕获预留约 1 秒边界，播放侧额外补入静音以防空闲端点停止送出回调。使用匹配的 WASAPI 播放端点，信号峰值不超过 0.045（约 -27 dBFS），系统音量保持现有设置。外部应用播放的声音也可能被捕获，建议测试时暂停其他声音。

手工捕获可通过 `--device` 选取枚举结果中的 Loopback 索引，使用 `--seconds` 设置目标采样时长，Ctrl+C 停止。默认缓存 300 秒或 256 MiB，先达到的限制生效；参数 `--max-seconds`、`--max-bytes` 可调。静音端点可能不送回调，设有墙钟超时，超时会记录失败。目标帧数之外的边界采样被计数。回调状态中可检测到溢出事件，但 PortAudio 不保证提供每次丢失的帧数。

原始回调 PCM 分块驻留内存，停止后一次合并成 [frames, channels] 数组；若回退整数格式，按满量程转换 Float32，int32 转 Float32 存在精度舍入。WAV 使用 SoundFile FLOAT，回读检查 PCM 一致性，无额外重采样、归一化或有损编码。缓存限制针对原始 PCM，有额外数组合并和验证内存开销。

时间标记与声道验证属于技术可行性检查，不证明全链路音质或零丢帧。各实验结果及原有文件 SHA-256 检查保存在 output。
