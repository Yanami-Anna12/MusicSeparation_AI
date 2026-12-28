# MusicSeparation_AI v0.1.4

Windows x64 轻量在线版。

- 修复 SW 6stem 默认下载经过系统代理时的连接处理，支持 CKPT 与 YAML 的 HTTPS 重定向和续传。
- SW 下载错误及异常链记录在 logs/sw6-download.log，签名参数已脱敏。
- 保留双轨、快速六轨、高质量六轨和模型中心。模型权重不随包提供。

首次运行需联网初始化运行环境并安装 WebView2。模型使用需遵守各自许可。安装程序未签名。系统静态代理受支持，PAC/WPAD 自动脚本暂不支持。

已通过独立目录真实系统代理下载、哈希校验和 CPU 六轨分离。GUI 点击流程尚未自动验收。请使用 SHA256SUMS.txt 校验附件。
