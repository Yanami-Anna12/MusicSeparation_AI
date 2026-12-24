# 多平台加密音频兼容

应用将用户提交的本地加密文件还原为原始音频容器，对完整解码进行验证后才发布文件或进入 AI 分轨。解密不进行额外音频有损编码。

| 平台 | 登记的扩展名 | 测试状态 |
| --- | --- | --- |
| QQ 音乐 | MFLAC、MFLAC0/1/2/A/H/L/M，MGG、MGG0/1/2/A/H/L/M | MFLAC、MGG MusicEx V1 已用真实本地文件验证；其他变体依赖对应密钥及 CLI，真实样本待验证 |
| QQ 音乐及旧版格式 | QMC0/2/3/4/6/8、QMCFLAC、QMCOGG、MMP4、TKM、TM0/2/3/6、BKCMP3/BKCM4A/BKCFLAC/BKCWAV/BKCAPE/BKCOGG/BKCWMA、六进制扩展名 666c6163/6d3461/6d7033/6f6767/776176 | QMCFLAC 静态密钥以合成静音样本验证，其他版本等待样本 |
| 网易云音乐 | NCM | 合成静音 NCM 容器解密及原始 PCM 回读验证通过，真实下载样本待验证 |
| 酷狗音乐 | KGM、KGMA、VPR、KGM.FLAC、VPR.FLAC | 合成 KGM V3/VPR 静音样本逐项验证通过，真实下载样本待验证 |
| 酷狗音乐 | KGG（KGM V5） | CLI 已登记，需对应客户端的本地 KGMusicV3.db 和该文件密钥，真实解密待验证 |

登记范围与 v0.2.20 的 supported-ext 输出对照检查通过。后缀仅代表有对应的解析器，具体密钥、加密版本、完整性及容器仍须逐文件验证。目前不承诺未知版本或缺少密钥的文件可解析。

## 使用

将文件拖入 MusicSplit，选择仅解密原始音频、双轨或六轨即可。仅解密输出实际恢复的原始格式（如 FLAC、OGG、MP3）。FLAC 延续原始 PCM 校验；其他标准容器执行 FFprobe 参数检查及 FFmpeg 严格完整解码验证。压缩编码的原始内容不会被重新编码。

QQ MusicEx V1 优先使用现有的授权客户端密钥流程，失败时尝试本地兼容组件。其它 QQ 格式先尝试离线解析，必要时才调用本地 QMPC MMKV 辅助组件。密钥和辅助工具原始输出不写入日志。酷狗 KGG 默认查找当前 Windows 用户 AppData/Roaming/Kugou8/KGMusicV3.db；自定义数据库位置可通过 MUSICSEP_KGG_DB 环境变量设置。

## 组件与重新构建

本地目录 tools/unlock_music 包含两个 MIT 许可的第三方 Windows 工具、许可证及来源记录 SOURCE.txt。应用调用单个本地文件，不启用网络元数据更新和源文件删除。

- [Unlock Music CLI v0.2.20 Windows x64](https://git.um-react.app/um/cli/releases/tag/v0.2.20)，压缩包发布者 SHA-256 a539b4f0ccb2c3238f977218693a99682d170eb700b012cf447f6f1cfe82cf88。
- [QMPC MMKV CLI v1.0.6 Windows x64](https://git.um-react.app/um/qmpc-mmkv/releases/tag/v1.0.6)，官方压缩包实际 SHA-256 63f1cbe6c5429c023d4021ab76a886afd870caaca259b702d479C76F1531D15E（发布者未提供单独校验文件）。

重新克隆源码时，按上面两个发行页下载同版本 Windows x64 压缩包，校验后将 um.exe、qmpc-mmkv-cli.exe 及相应许可证放入 tools/unlock_music；便携打包脚本会自动复制该目录。保留现有 FFmpeg 与 Python 运行环境。合成回归测试命令：

```powershell
& runtime/python.exe -E -B -m unittest discover -s tests -p test_encrypted_audio.py -v
```

仅使用已有本地音频及程序生成的静音测试数据，未下载任何音乐。
