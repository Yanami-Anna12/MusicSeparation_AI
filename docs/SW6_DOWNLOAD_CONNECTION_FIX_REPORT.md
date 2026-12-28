# SW 6stem 下载连接专项排查

## 结论

已修复 SW 默认来源经系统代理请求的传输方式，并增加具体错误和脱敏 traceback 日志。独立目录中通过应用本地 API 完成了真实 CKPT、YAML 下载、校验、安装和一次六轨分离。**真实 GUI 点击验收尚未完成**，因此不能认定用户截图中的异常已在 GUI 中消失。

## 定位与证据

- 原来的 PublicHTTPS（scripts/model_manager.py）先在本机解析目标域名，经代理 CONNECT 到选定的数字 IP，再使用原域名做 TLS。连接与读取超时均为 6 秒。代理看不到目标域名，可能影响按域名匹配的代理规则。
- 原来的 download_weight 将 requests 异常统一转换为 RequestException，再转换为通用提示，并丢弃异常链。截图本身不足以确定该用户机器上具体是 DNS、TLS、超时还是 CDN 故障。
- 本机旧传输实际出现过读取超时，底层为 TimeoutError；另一轮通过系统代理访问 CKPT 的 HF CDN 重定向得到 HTTP 502。随后旧传输在 15 秒探测中成功收到 206，说明故障也有间歇性。不能证明数字 IP CONNECT 是截图的唯一根因。
- 本机系统代理来自 Windows 静态代理设置，代理端为本机 HTTP CONNECT。测试进程未设置代理环境变量。Python 的 requests 在默认信任环境时可以读取 Windows 代理；原实现则通过 getproxies 手工取得配置并自行建立连接。启动器通过 PythonInfo 启动 Python，继承进程环境并移除部分 Python/Conda 变量。未能读取到出错 GUI 进程的实际运行状态。

## 修改

- scripts/model_manager.py 的 SW 预设下载使用 requests 的主机名代理连接，保持 TLS 证书验证，按固定 HF/CDN 主机名单逐跳检查 HTTPS 重定向。自定义地址继续使用原有公共 IP 检查传输。其他模型下载路径保持不变。
- 系统模式优先使用 Windows 静态代理，并检查静态绕过规则；无静态配置时回退 Python 代理配置。未实现 PAC/WPAD 自动脚本解析。CKPT 和 YAML 使用同一选定网络模式。
- SW 连接超时调整为 15 秒，读取超时为 45 秒。保留 Range 续传、重试、固定大小和 SHA-256 校验、安全模型结构校验及双文件安装后才显示已安装的机制。未改动推理算法。
- 下载请求、重定向状态、网络模式、代理来源、异常类型及完整异常链写入 logs/sw6-download.log。签名查询参数和 URL 凭据会脱敏。错误提示包含实际异常信息和日志位置。
- 新增 tests/test_sw6_download_transport.py，检查脱敏、代理主机名连接与重定向拦截。web/server.py 的现有接口继续传递 network 参数，无需修改。

## 实际网络与安装验证

使用项目 runtime/python.exe，在独立临时目录创建 ModelStore，通过真实 WebServer 的 POST /api/models/six_sw/download 选择 system。请求使用用户当前系统代理，没有修改系统代理或证书设置。实际下载日志保存在 logs/sw6-verification-20261228-154547.log。测试结束后临时目录自动清理，用户已有模型和环境未改动。

| 检查 | 结果 |
| --- | --- |
| YAML 来源 | PASS，HF resolve 返回 307，resolve-cache 返回 200，4,852 字节 |
| CKPT 来源 | PASS，HF resolve 返回 302，us.aws.cdn.hf.co 返回 200，699,412,152 字节 |
| 下载及 SHA-256 | PASS，两个文件均通过固定大小和 SHA-256 校验 |
| 安装状态 | PASS，API 返回 completed，模型状态 ready |
| 安全加载及六轨分离 | PASS，应用 API 使用 44.1 kHz、双声道、1 秒合成音频，CPU 完成，validation 为 PASS，输出六个 WAV |
| 当前代码的 Range 探测 | PASS，使用 -E -B 启动便携 Python；YAML 返回 206，CKPT 返回 bytes 123-699412151/699412152，均实际读取 1 字节 |
| GUI 中选择系统代理并点击下载 | BLOCKED，电脑操作工具初始化和重置后均报 failed to write kernel assets: 系统找不到指定的路径。 (os error 3) |

完整下载测试在最后补充 Windows 代理来源及绕过日志后未重复执行。随后确认本机 HF 与 CDN 的静态代理绕过均为 False，并用最终代码完成上述真实 Range 请求。Range 探测不等于完整中断续传测试。GUI 的实际点击、进度显示及重试交互仍需用户重启软件后验证。

## 旧传输实际异常

以下为旧代码探测 CKPT 时捕获的 traceback。为避免暴露本机路径，项目根目录以 <项目> 表示。该异常来自本机探测，不能替代用户 GUI 的原始日志。

~~~text
Traceback (most recent call last):
  File "<项目>\\runtime\\Lib\\http\\client.py", line 1443, in getresponse
    response.begin()
  File "<项目>\\runtime\\Lib\\http\\client.py", line 337, in begin
    version, status, reason = self._read_status()
                              ^^^^^^^^^^^^^^^^^^^
  File "<项目>\\runtime\\Lib\\http\\client.py", line 298, in _read_status
    line = str(self.fp.readline(_MAXLINE + 1), "iso-8859-1")
               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "<项目>\\runtime\\Lib\\socket.py", line 718, in readinto
    return self._sock.recv_into(b)
           ^^^^^^^^^^^^^^^^^^^^^^^
  File "<项目>\\runtime\\Lib\\ssl.py", line 1327, in recv_into
    return self.read(nbytes, buffer)
           ^^^^^^^^^^^^^^^^^^^^^^^^^
  File "<项目>\\runtime\\Lib\\ssl.py", line 1179, in read
    return self._sslobj.read(len, buffer)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
TimeoutError: The read operation timed out

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "<stdin>", line 18, in <module>
  File "<项目>\\scripts\\model_manager.py", line 126, in get
    raise requests.RequestException(f"连接下载地址失败（{type(exc).__name__}）。") from exc
requests.exceptions.RequestException: 连接下载地址失败（TimeoutError）。
~~~

旧代码另一次直连探测出现 urllib3.exceptions.ConnectTimeoutError。系统代理通过普通 requests 跟随重定向的一次探测返回 CDN HTTP 502，后续完整下载成功。外部网络和 CDN 仍可能间歇失败。

## 测试与遗留

- 运行 python.exe -E -B -m unittest discover -s tests -p test_sw6_download_transport.py -v，3 项通过。
- 运行 python.exe -E -B -m unittest discover -s tests -p test_model_center.py -v，14 项通过。该组含模拟测试，真实下载结果见上表。
- git diff --check 通过。
- 未构建 EXE，未发布 Release。已有发行包不会自动包含本次源码修改。若 GUI 再次失败，请提供 logs/sw6-download.log 中对应时段的脱敏日志。
