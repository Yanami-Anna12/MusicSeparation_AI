# Phase 1 WASAPI 系统音频捕获可行性验证

项目 MusicSeparation_AI，路径 C:\Users\12966\Documents\SPON\音频ai项目\MusicSeparation_AI。实验位于 experiments/phase03_wasapi_capture。测试状态统一使用 PASS、FAIL、BLOCKED、NOT_TESTED。

## 1 执行摘要

**阶段验收 PASS（默认播放端点、活跃播放条件）。** 已在当前 Windows 10 电脑验证真实 WASAPI Loopback，默认设备为 C-Media(R) Audio 扬声器，原始回调采集格式为 Float32 PCM，48 kHz、双声道。完成数字静音、10 秒和 60 秒确定性信号、停止、受控中断、缓存限额及同进程重复启动。10 秒与 60 秒信号对应完整捕获 11 秒及 61 秒（含边界）。WAV FLOAT 文件回读与内存中 Float32 PCM 一致。

静音端点在没有活跃渲染流时可能不提供回调，需要区分真正捕获的静音与无 PCM 到达。原始失败记录全部保留。系统捕获可混入其他程序的音频，本轮用户暂停其他播放后完成受控验证。没有运行 AI 推理。原有 12,620 个文件完整性通过。

## 2 实际环境、兼容性与依赖隔离

| 项目 | 实际结果 |
| --- | --- |
| 操作系统 | Windows 10 专业版 Build 19045 |
| 解释器 | 项目 runtime/python.exe，CPython 3.11.18 x64 |
| NumPy / SoundFile | 1.26.4 / 0.14.0，原环境复用 |
| SciPy | 原有 1.17.1，实际用于信号生成和相关分析 |
| 新依赖 | PyAudioWPatch 0.2.12.9 |
| wheel | pyaudiowpatch-0.2.12.9-cp311-cp311-win_amd64.whl，约 99 kB |
| 安装路径 | experiments/phase03_wasapi_capture/_deps，仅安装此 wheel，--no-deps |
| GPU / 推理 | 历史审计 RTX 3060 Laptop 6 GB、PyTorch 2.5.1+cu121；本阶段未运行推理 |

依赖评估 PASS。PyPI 提供匹配 CPython 3.11 和 Windows x64 的 wheel，项目支持 WASAPI Loopback；当前系统实测 Float32 格式探测、打开、回调及 NumPy 数组转换 PASS。Windows 10 Build 19045 的兼容性依据本机实测，不外推到其他电脑。参考 [PyAudioWPatch PyPI](https://pypi.org/project/PyAudioWPatch/0.2.12.9/) 和 [项目源码与接口](https://github.com/s0d3s/PyAudioWPatch)。安装前已告知用户版本、路径及影响范围。原解释器直接查询 find_spec("pyaudiowpatch") 返回 None，实验使用局部 sys.path 加载依赖。

## 3 模块与新增文件

| 文件 | 职责 |
| --- | --- |
| README.md、requirements.txt | 操作命令、依赖约束及限制 |
| device_inspector.py | 枚举 Host API、设备、WASAPI 及 Loopback，探测默认采样率及最大声道数下的采集和播放格式 |
| audio_capture.py | 独立 AudioCapture，选择和打开端点、回调收集 PCM、停止条件、超时及资源清理 |
| capture_buffer.py | 有界原始 PCM 字节分块缓存，帧数、内存字节和数组接口 |
| capture_validation.py | 确定性双声道合成信号、WAV 回读、统计、声道判别及时间标记检测 |
| run_capture_test.py | 实验运行器、正常系统播放、独立运行目录及诊断文件 |
| tests/test_capture.py | 7 项单元测试 |
| check_integrity.py | 比对实验前后原有关键文件及整个 runtime、tools 文件树 |
| _deps/ | 独立安装的 PyAudioWPatch |
| output/ | devices.json、各次运行目录、ffprobe_results.json、unit_tests.log、integrity_before.json、integrity_after.json、integrity_comparison.json、本报告 |

捕获回调只接收原始 PCM、记录状态和缓存，文件写入与质量验证均在采集停止后执行。NumPy 数组形状为 [frames, channels]，原始数据为交错声道 PCM，停止后拼合一次。Float32 捕获未执行主动音量变换、EQ、降噪、压缩、归一化、重采样。默认储存上限为 300 秒及 256 MiB 原始 PCM，取先达到的限制。整数回退按有符号 PCM 满量程除法转换 Float32，int32 可能发生浮点舍入；回退模式的真实设备捕获 NOT_TESTED，整数转换单元测试 PASS。

## 4 实际设备枚举

Host API 三个，MME、Windows DirectSound、Windows WASAPI。总计 37 个 PortAudio 设备，其中 WASAPI 15 个，Loopback 6 个。完整逐设备索引、原始 Host API、最大输入/输出声道、默认采样率以及 float32/int32/int16 格式探测结果见 [devices.json](devices.json)。格式测试针对每个设备的默认采样率、最大声道数，不代表已穷举所有组合。

默认 WASAPI 播放设备匹配结果 PASS，动态查询得到输出索引 24，扬声器 (C-Media(R) Audio)，2 声道、48000 Hz；对应 Loopback 索引 33，2 输入声道、48000 Hz。三个探测采集格式均支持。索引为本次枚举快照，运行时不硬编码。

| Loopback 索引 | 设备 | 最大输入声道 | 默认 Hz | Float32 / Int32 / Int16 |
| --- | --- | ---: | ---: | --- |
| 31 | OPPO Enco X3 Hands-Free AG Audio | 1 | 16000 | PASS / PASS / PASS |
| 32 | FxSound Speakers (FxSound Audio Enhancer) | 2 | 44100 | PASS / PASS / PASS |
| 33 | C-Media(R) Audio 扬声器（默认） | 2 | 48000 | PASS / PASS / PASS |
| 34 | AI Noise-cancelling Output (ASUS Utility) | 2 | 48000 | PASS / PASS / PASS |
| 35 | OPPO Enco X3 Stereo | 2 | 44100 | PASS / PASS / PASS |
| 36 | H259P (NVIDIA High Definition Audio) | 2 | 48000 | PASS / PASS / PASS |

配对由 PyAudioWPatch 的默认 Loopback 查询完成；测试播放从 WASAPI 输出列表查找与目标 Loopback 对应的唯一 render endpoint。默认设备和音量没有被修改。

## 5 A–J 测试结果

| 项目 | 状态 | 实际证据 |
| --- | --- | --- |
| A 依赖检查 | PASS | 独立安装匹配 wheel，导入并成功运行 |
| B 设备枚举 | PASS | devices.json，37 个设备 |
| C 默认 Loopback | PASS | render 24 → Loopback 33 |
| D 短时静音 | PASS | active_silence，主动播放数字零 PCM，144000 帧、3 秒、峰值 0、RMS 0、静音比例 100% |
| E 10 秒确定信号 | PASS | signal10_final，528000 帧、11 秒，10 个时间标记全部定位、无声道交换 |
| F 60 秒连续信号 | PASS | signal60_final，2928000 帧、61 秒，60 个时间标记全部定位、无声道交换 |
| G 主动停止 / 中断 / 错误 | PASS | stop、interrupt、invalid_device、cache_limit；受控 KeyboardInterrupt 验证清理，非法索引被拒绝且 manager 释放，缓存限制安全终止 |
| H 连续启动停止 | PASS | 同一个 Python 进程创建三个 Capture 实例，repeat_1 至 repeat_3 均成功 |
| I 输出规格 | PASS | 13 个实际 WAV 均经 FFprobe 确认为 pcm_f32le、32 bit，且逐次用 SoundFile 回读验证 |
| J 单元测试 | PASS | 7/7，unit_tests.log；最终在 I 之后重跑 |

## 6 实测 PCM 与稳定性

每次成功默认捕获的实际格式为 48000 Hz、2 channels、float32，未发生格式回退。测试源每秒含左右声道不同频率（440、880 Hz）、不同 chirp 时间标记、静音区间、交替振幅的正弦波，峰值不超过 0.045。播放端点为对应 WASAPI render，额外补足静音使端点保持活跃，采集目标包含边界。

| 运行 | 实际帧数 | PCM 时长 s | 墙钟耗时 s | 原始 PCM 字节 | 溢出事件/读取异常 |
| --- | ---: | ---: | ---: | ---: | --- |
| active_silence | 144000 | 3 | 3.250 | 1152000 | 0 / 0 |
| signal10_final | 528000 | 11 | 11.890 | 4224000 | 0 / 0 |
| signal60_final | 2928000 | 61 | 61.938 | 23424000 | 0 / 0 |
| stop | 95232 | 1.984 | 2.063 | 761856 | 0 / 0 |
| interrupt | 95232 | 1.984 | 2.062 | 761856 | 0 / 0 |
| cache_limit | 48000 | 1 | 5.234 | 384000 | 0 / 0 |
| repeat_1/2/3（各次） | 47104 | 0.981333 | 1.078 | 376832 | 0 / 0 |

60 秒测试缓存原始 PCM 23,424,000 字节（约 22.34 MiB），合并后的 Float32 数组同为 23,424,000 字节。以上是实际 PCM payload 大小，缓存外的 Python 对象、合并复制、验证内存和操作系统进程 RSS 不包含在该数字中。后续运行额外记录 chunks 的 Python 对象占用估算；进程 RSS 峰值 NOT_TESTED。缓存限制测试目标 5 秒、最大缓存 1 秒，回调达到 48000 帧即请求结束，测试播放完毕后关闭流，故墙钟耗时 5.234 秒。

| 指标 | signal10_final | signal60_final |
| --- | --- | --- |
| WAV 子类型及编解码 | FLOAT / pcm_f32le | FLOAT / pcm_f32le |
| 峰值 | 0.1289026 | 0.1289026 |
| RMS L/R | 0.0498722 / 0.0548190 | 0.0518759 / 0.0570214 |
| 静音帧占比（两声道均 abs < 1e-5） | 29.52% | 23.74% |
| NaN / Inf / abs≥1 削波 | 0 / 0 / 0 | 0 / 0 / 0 |
| 内存 PCM 与 WAV 回读 | 完全一致 | 完全一致 |
| 第一个左声道标记偏移 | 16866 帧 | 17346 帧 |
| 其余左声道标记相对预期偏移 | 全部 0 帧 | 全部 0 帧 |
| 最低标记相关系数 | 0.985905 | 0.985905 |
| 声道交换 / 缺失标记 / 可疑时间跳变 | 否 / 0 / 0 | 否 / 0 / 0 |

上述数字来自相应 capture_metadata.json 和 capture_validation.json，FFprobe 实际规格见 ffprobe_results.json。采集的峰值高于生成信号峰值，表明端到端电平存在变化，原因未单独测定（系统增益、效果等可能因素），不能宣称端到端音质无损。WAV 写出本身对已捕获 Float32 PCM 无额外量化或有损编码。

两个最终信号试验分别记录 384、640 帧目标边界后的截取，明确计数并安全结束。这些帧是目标时长外的尾部回调数据，不属于目标内检测到的丢帧。已检测到的溢出事件为 0，已检测到的标记间跳变为 0；PortAudio 未提供丢失帧精确数量（reported_lost_frames=null）。周期标记可检测一部分时间偏移或缺失，不能证明所有采样帧均连续，尤其可能漏检整周期长度的错位及标记之间的局部损坏。音质 A/B、精确丢帧数及长时间漂移 NOT_TESTED。

停止和中断运行都记录 callback_stopped=true、stream_closed=true、manager_terminated=true。PortAudio 内部回调线程由流生命周期管理，未额外创建捕获工作线程；通过 is_active、close、terminate 成功以及之后可重新打开设备验证其释放。物理设备拔出、系统挂起及实际硬件缓冲溢出 NOT_TESTED；模拟回调溢出与非法长度单元测试 PASS。受控中断是主动抛出 KeyboardInterrupt 走清理路径，实际键盘 Ctrl+C 按键本轮 NOT_TESTED。

## 7 保留的失败及重试记录

| 运行目录（后缀） | 状态 | 说明 |
| --- | --- | --- |
| silence_b550cc | PASS（文件技术规格） | 3 秒实际系统 PCM，峰值 0.986843，静音条件 FAIL；当时有其他音频 |
| signal10_e1839a | FAIL | 初次代码调用默认设备 API 选择方向有误，未产出帧；修复为 WASAPI host 的 defaultOutputDevice |
| signal10_retry_ae0b5e | FAIL | 捕获 11 秒，但混入其他声音，合成标记未可靠识别 |
| silence_probe_3133a3 | FAIL | 静音比例 0，其他音频尚未暂停 |
| hdmi_silence_93c0a1 | FAIL | 非默认 HDMI 空闲端点无回调，超时安全释放 |
| clean_silence_ac900d | FAIL | 用户暂停音乐后默认端点也无回调，超时安全释放 |
| active_silence_15be9e | PASS | 向相同 render endpoint 播放全零 PCM，使活跃静音采集可验证 |
| signal10_clean_d5aa2e | FAIL（时长） | 10 个参考标记 PASS，但端点停止渲染后无回调，目标 11 秒仅获得 10.56 秒，墙钟超时 |
| signal10_final_33e2c5 / signal60_final_12f9c7 | PASS | 播放侧补足首尾静音，完整帧数、标记、文件与清理均通过 |
| invalid_device_33f969 | FAIL（预期） | 非法设备索引被拒绝，manager_terminated=true，未建立捕获流；G 的错误处理测试 PASS |

每次运行使用独立时间戳和随机后缀目录，所有结果保留。上述早期混音捕获只做数据统计，未读取音乐平台登录信息、缓存或密钥。报告中的最终验收使用用户暂停其他音频后生成的确定性信号。

## 8 实际执行命令

在项目根目录执行，以下省略仅用于显示 JSON 的 PowerShell 过滤命令。

```powershell
Get-Location
Get-Content docs/PROJECT_CURRENT_STATUS_AUDIT.md -Raw -Encoding UTF8
Get-Content docs/PROJECT_ARCHITECTURE.md -Raw -Encoding UTF8
Get-Content docs/PORTABLE.md -Raw -Encoding UTF8
Get-CimInstance Win32_OperatingSystem
& runtime/python.exe -E -B -c 'import sys,numpy,soundfile; print(sys.version,numpy.__version__,soundfile.__version__)'
# 实验前用 Python hashlib.file_digest(..., "sha256") 创建完整原有文件清单
& runtime/python.exe -I -B -m pip --disable-pip-version-check install --no-deps --no-cache-dir --only-binary=:all: --target experiments/phase03_wasapi_capture/_deps PyAudioWPatch==0.2.12.9
$exp='experiments/phase03_wasapi_capture'
& runtime/python.exe -E -B "$exp/device_inspector.py" | Set-Content -Encoding utf8 "$exp/output/devices.json"
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 3 --label silence
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 11 --play-test --label signal10
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 11 --play-test --label signal10_retry
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 2 --label silence_probe --expect-silence
# HDMI 索引从本次 devices.json 中按 NVIDIA High Definition Audio 匹配取得
& runtime/python.exe -E -B "$exp/run_capture_test.py" --device 36 --seconds 3 --label hdmi_silence --expect-silence
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 3 --label clean_silence --expect-silence
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 3 --label active_silence --play-silence
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 11 --play-test --label signal10_clean
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 11 --play-test --label signal10_final
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 61 --play-test --label signal60_final
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 15 --stop-after 2 --play-silence --label stop
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 15 --stop-after 2 --play-silence --interrupt --label interrupt
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 15 --device 999999 --label invalid_device
& runtime/python.exe -E -B "$exp/run_capture_test.py" --seconds 5 --max-seconds 1 --play-silence --label cache_limit
# 同一 Python 进程调用 run("repeat_"+str(i),10,stop_after=1,expect_silence=True,play_silence=True)，i=1..3
# 对每个实际 WAV 调用：
& tools/ffmpeg/ffprobe.exe -v error -select_streams a:0 -show_entries stream=codec_name,sample_fmt,sample_rate,channels,bits_per_sample,duration -of json <WAV路径>
& runtime/python.exe -E -B -m unittest discover -s "$exp/tests" -v
& runtime/python.exe -E -B "$exp/check_integrity.py"
```

单元测试曾在默认端点混音阻塞期间独立执行，最终在全部实际捕获和 FFprobe 验证之后再次执行，7/7 PASS。

## 9 完整性与验收

实验开始前创建 SHA-256 清单，覆盖项目根文件和 scripts、web、launcher、models、runtime、tools、docs 的全部文件（包含模型和整个便携环境）。实验结束后重算同一范围，比较结果 PASS。前后各 12620 个文件，新增 0、缺失 0、哈希变化 0。证据见 [integrity_comparison.json](integrity_comparison.json)、[integrity_before.json](integrity_before.json)、[integrity_after.json](integrity_after.json)。所有新持久化项目文件限于 experiments/phase03_wasapi_capture。

验收必要条件全部达到：

- PASS 默认 Loopback 设备实际识别。
- PASS 真实系统播放数字信号采集。
- PASS 完整 PCM 内存缓存以及明确的限额结束。
- PASS 实际 Float32 WAV 输出和回读校验。
- PASS 正常、主动及受控异常清理和重复打开。
- PASS 7 项单元测试。
- PASS 原有业务文件及运行环境完整性。
- PASS Markdown 执行报告。

### 已知问题与未完成事项

- 空闲渲染端点可能不发 PCM；未解决静音时钟补偿，记录超时，不补伪造采样。
- 默认系统回环包含其他程序声音，隔离采集 NOT_TESTED。后续应先确认实际音源隔离策略。
- 已检测到的异常及溢出计数不能用于证明零丢帧，完整时间戳/连续性和音质 A/B 尚待验证。
- 错误处理已经覆盖无效设备、受控 KeyboardInterrupt、模拟回调溢出与异常长度；真实拔插设备、驱动重置、系统休眠及高压力长期运行 NOT_TESTED。
- 本轮只验证默认 48 kHz Float32 立体声实际活跃捕获；其他设备和采样格式的实际长时捕获 NOT_TESTED。
- 后续建议在单独阶段实施端到端音质 A/B、全样本时间对齐和系统音效/增益影响测量，再讨论系统音源与 AI 推理接口。

本阶段完成，到此停止，未进入下一阶段开发。
