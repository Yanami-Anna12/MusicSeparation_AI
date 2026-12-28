using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal static class Program
{
    [STAThread]
    private static void Main(string[] args)
    {
        bool cpu = Array.IndexOf(args, "--cpu") >= 0;
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string webViewFiles = Path.Combine(root, "tools", "webview2");
        Environment.SetEnvironmentVariable("PATH", webViewFiles + ";" + Environment.GetEnvironmentVariable("PATH"));
        string key;
        using (SHA256 hash = SHA256.Create())
            key = Convert.ToBase64String(hash.ComputeHash(Encoding.UTF8.GetBytes(root.ToUpperInvariant())));
        bool created;
        using (Mutex mutex = new Mutex(true, "Local\\MusicSplit-" + key.Replace('/', '_'), out created))
        {
            if (!created)
            {
                MessageBox.Show("MusicSplit 已在运行，请使用当前启动窗口。", "MusicSplit", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new Launcher(root, cpu, key.Replace('/', '_').Replace('+', '-').TrimEnd('=')));
        }
    }
}

internal sealed class Launcher : Form
{
    private readonly string root;
    private readonly bool cpu;
    private readonly string profileKey;
    private readonly Label status = new Label();
    private readonly Panel startupPanel = new Panel();
    private readonly ProgressBar startupProgress = new ProgressBar();
    private readonly Label startupDetail = new Label();
    private readonly Button startupRetry = new Button();
    private readonly object logLock = new object();
    private readonly object startupLogLock = new object();
    private readonly Stopwatch startupClock = Stopwatch.StartNew();
    private string lastStartupStage;
    private long lastStartupLog;
    private WebView2 workspace;
    private Process backend;
    private ProcessJob processJob;
    private string url;
    private volatile bool closing;

    public Launcher(string root, bool cpu, string profileKey)
    {
        this.root = root;
        this.cpu = cpu;
        this.profileKey = profileKey;
        Text = "MusicSplit 音频分轨";
        Icon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(1260, 840);
        MinimumSize = new Size(800, 600);
        AutoScaleMode = AutoScaleMode.Dpi;
        BackColor = Color.FromArgb(16, 18, 24);
        Font = new Font("Microsoft YaHei UI", 9F);

        startupPanel.Dock = DockStyle.Fill;
        TableLayoutPanel layout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 3, RowCount = 5 };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 20));
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 60));
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 20));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 35));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 60));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 28));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 70));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 65));
        status.Dock = DockStyle.Fill;
        status.TextAlign = ContentAlignment.MiddleCenter;
        status.ForeColor = Color.FromArgb(234, 237, 245);
        status.BackColor = BackColor;
        status.Font = new Font(Font.FontFamily, 13F);
        status.Text = "正在启动 MusicSplit……";
        startupProgress.Dock = DockStyle.Fill;
        startupProgress.Style = ProgressBarStyle.Marquee;
        startupProgress.MarqueeAnimationSpeed = 30;
        startupDetail.Dock = DockStyle.Fill;
        startupDetail.TextAlign = ContentAlignment.TopCenter;
        startupDetail.ForeColor = Color.FromArgb(167, 174, 206);
        startupRetry.Text = "重试";
        startupRetry.Visible = false;
        startupRetry.Anchor = AnchorStyles.Top;
        startupRetry.Click += async delegate
        {
            startupRetry.Visible = false;
            await StartApplication();
        };
        layout.Controls.Add(status, 1, 1);
        layout.Controls.Add(startupProgress, 1, 2);
        layout.Controls.Add(startupDetail, 1, 3);
        layout.Controls.Add(startupRetry, 1, 4);
        startupPanel.Controls.Add(layout);
        Controls.Add(startupPanel);
        Shown += async delegate { await StartApplication(); };
    }

    private async Task StartApplication()
    {
        try
        {
            Directory.CreateDirectory(Path.Combine(root, "logs"));
            File.AppendAllText(LogPath, "MusicSplit startup " + DateTime.Now.ToString("s") + Environment.NewLine, Encoding.UTF8);
            string overlay = Path.Combine(root, "runtime-overlay.txt");
            if (File.Exists(overlay))
                foreach (string file in File.ReadAllLines(overlay))
                    if (!File.Exists(Path.Combine(root, file)))
                        throw new FileNotFoundException("便携包不完整。请将主 ZIP 和 runtime-cuda ZIP 解压到同一位置，然后重新启动。");
            await EnsureWebViewRuntime();
            if (closing) return;
            SetStartup("环境检测", "正在检查已有分轨运行环境。", null);
            string python = await ResolvePython();
            if (closing) return;

            string profile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "MusicSplit", "WebView2", profileKey);
            workspace = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = BackColor };
            Controls.Add(workspace);
            startupPanel.BringToFront();
            CoreWebView2Environment environment = await CoreWebView2Environment.CreateAsync(null, profile);
            if (closing) return;
            await workspace.EnsureCoreWebView2Async(environment);
            if (closing) return;

            CoreWebView2 core = workspace.CoreWebView2;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.AreDevToolsEnabled = false;
            core.NavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs args)
            {
                if (!IsWorkspaceAddress(args.Uri)) args.Cancel = true;
            };
            core.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs args) { args.Handled = true; };
            core.DownloadStarting += OnDownloadStarting;
            core.NavigationCompleted += delegate(object sender, CoreWebView2NavigationCompletedEventArgs args)
            {
                if (closing) return;
                if (args.IsSuccess)
                {
                    startupPanel.Visible = false;
                    WriteLog("Embedded workspace loaded.");
                }
                else Fail("工作台加载失败，请关闭应用后重试。" + args.WebErrorStatus);
            };
            core.ProcessFailed += delegate { if (!closing) Fail("应用界面进程已停止，请关闭应用后重试。"); };
            SetStartup("初始化完成", "正在启动本地分轨服务。", 100);
            StartBackend(python);
        }
        catch (Exception error)
        {
            if (closing) return;
            WriteLog(error.ToString());
            Fail("启动失败：" + error.Message + "\r\n请查看 logs\\launcher.log。");
        }
    }

    private async Task EnsureWebViewRuntime()
    {
        try
        {
            CoreWebView2Environment.GetAvailableBrowserVersionString();
            return;
        }
        catch (WebView2RuntimeNotFoundException) { }

        string installer = Path.Combine(root, "tools", "webview2", "MicrosoftEdgeWebView2RuntimeInstallerX64.exe");
        if (!File.Exists(installer))
        {
            if (MessageBox.Show("此电脑缺少 WebView2。是否打开微软官方下载安装页面？安装后请重新打开 MusicSplit。",
                "MusicSplit", MessageBoxButtons.YesNo, MessageBoxIcon.Information) == DialogResult.Yes)
                Process.Start(new ProcessStartInfo("https://developer.microsoft.com/microsoft-edge/webview2/") { UseShellExecute = true });
            throw new InvalidOperationException("请安装 Microsoft WebView2 Evergreen Runtime 后重试。");
        }
        if (MessageBox.Show("此电脑尚未安装 WebView2 界面运行组件。是否使用随应用提供的离线安装包安装？",
            "MusicSplit", MessageBoxButtons.YesNo, MessageBoxIcon.Information) != DialogResult.Yes)
            throw new InvalidOperationException("需要安装 WebView2 才能显示应用界面。");
        SetStartup("依赖安装", "正在安装 WebView2 界面运行组件。", null);
        int exitCode = await Task.Run(delegate
        {
            using (Process setup = Process.Start(new ProcessStartInfo(installer, "/silent /install") { UseShellExecute = true }))
            {
                setup.WaitForExit();
                return setup.ExitCode;
            }
        });
        if (exitCode != 0)
            throw new InvalidOperationException("WebView2 安装失败（" + exitCode + "）。");
        CoreWebView2Environment.GetAvailableBrowserVersionString();
    }

    private ProcessStartInfo PythonInfo(string python, string arguments, bool forceCpu)
    {
        string runtime = Path.GetDirectoryName(python);
        ProcessStartInfo info = new ProcessStartInfo(python, arguments);
        info.WorkingDirectory = root;
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.RedirectStandardOutput = true;
        info.RedirectStandardError = true;
        info.StandardOutputEncoding = Encoding.UTF8;
        info.StandardErrorEncoding = Encoding.UTF8;
        info.EnvironmentVariables.Remove("PYTHONHOME");
        info.EnvironmentVariables.Remove("PYTHONPATH");
        info.EnvironmentVariables.Remove("CONDA_PREFIX");
        info.EnvironmentVariables["MUSICSEP_DEVICE"] = forceCpu ? "cpu" : "auto";
        if (forceCpu) info.EnvironmentVariables["CUDA_VISIBLE_DEVICES"] = "-1";
        info.EnvironmentVariables["PATH"] = String.Join(";", new string[] {
            runtime, Path.Combine(runtime, "Library", "bin"), Path.Combine(runtime, "Scripts"),
            Path.Combine(root, "tools", "ffmpeg"), info.EnvironmentVariables["PATH"]
        });
        return info;
    }

    private async Task<string> ResolvePython()
    {
        string location = Path.Combine(root, "runtime-location.txt");
        string managed = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MusicSplit", "r");
        if (File.Exists(location))
        {
            string saved = File.ReadAllText(location).Trim();
            if (Path.IsPathRooted(saved)) managed = saved;
        }
        string nearby = Path.Combine(root, "runtime", "python.exe");
        string configured = Environment.GetEnvironmentVariable("MUSICSEP_PYTHON_EXE");
        string legacy = Path.Combine(root, "runtime-managed");
        string preferred = cpu ? "cpu" : "cuda";
        string fallback = cpu ? "cuda" : "cpu";
        string[] candidates = { configured, nearby, ManagedPython(managed, preferred), ManagedPython(legacy, preferred),
                                ManagedPython(managed, fallback), ManagedPython(legacy, fallback) };
        foreach (string candidate in candidates)
        {
            if (await Task.Run(() => RuntimeReady(candidate, false)))
            {
                WriteLog("Reusing Python runtime: " + candidate);
                return candidate;
            }
            if (closing) throw new OperationCanceledException();
        }
        while (!closing)
        {
            DialogResult pathChoice = MessageBox.Show("运行环境位置：\r\n" + managed +
                "\r\n\r\n是：使用此位置。\r\n否：选择其他磁盘或目录。\r\n取消：暂不安装。",
                "MusicSplit 安装位置", MessageBoxButtons.YesNoCancel, MessageBoxIcon.Information);
            if (pathChoice == DialogResult.Cancel) throw new OperationCanceledException("尚未初始化运行环境。");
            if (pathChoice == DialogResult.No)
            {
                using (FolderBrowserDialog picker = new FolderBrowserDialog { Description = "选择一个较短的目录，运行环境将放在其中的 MSr 子目录。" })
                {
                    if (picker.ShowDialog(this) != DialogResult.OK) continue;
                    managed = Path.Combine(picker.SelectedPath, "MSr");
                }
            }
            DialogResult choice = MessageBox.Show(
                "需要联网初始化 Python 与 PyTorch。位置：\r\n" + managed +
                "\r\n\r\n是：安装 NVIDIA CUDA 版（约 3.5 GB 下载，预留 10 GB）。" +
                "\r\n否：安装 CPU 版（约 0.9 GB 下载，预留 4 GB）。\r\n取消：暂不安装。" +
                "\r\n组件从 Astral、PyTorch 和 PyPI 获取，适用各自的许可。模型另行导入。",
                "初始化 MusicSplit", MessageBoxButtons.YesNoCancel, MessageBoxIcon.Information);
            if (choice == DialogResult.Cancel) throw new InvalidOperationException("尚未初始化运行环境。重新打开应用可以安装。");
            bool useCuda = choice == DialogResult.Yes;
            string selected = ManagedPython(managed, useCuda ? "cuda" : "cpu");
            SetStartup("环境检测", "正在检查安装位置和磁盘空间。", null);
            try
            {
                CheckInstallTarget(selected, useCuda);
                File.WriteAllText(location, managed, new UTF8Encoding(false));
                await Task.Run(() => InstallPython(selected, useCuda));
                return selected;
            }
            catch (Exception error)
            {
                WriteLog(error.ToString());
                if (closing || MessageBox.Show(error.Message + "\r\n详见 logs\\launcher.log。是否重试？",
                    "MusicSplit 初始化失败", MessageBoxButtons.RetryCancel, MessageBoxIcon.Warning) != DialogResult.Retry) throw;
            }
        }
        throw new OperationCanceledException();
    }

    private static string ManagedPython(string directory, string tier)
    {
        return Path.Combine(directory, tier, "python", "python.exe");
    }

    private static void CheckInstallTarget(string python, bool useCuda)
    {
        string absolute = Path.GetFullPath(python);
        // The pinned wheels currently use relative paths up to 143 characters.
        // Reserve 180 for wheel members and Windows/pip temporary filenames.
        int projected = Path.GetDirectoryName(absolute).Length + 1 + 180;
        if (projected >= 260)
            throw new PathTooLongException("运行环境的预计路径为 " + projected + " 字符。请重试并选择更短的安装目录，例如 D:\\Apps。");
        long minimum = (useCuda ? 10L : 4L) * 1024 * 1024 * 1024;
        if (new DriveInfo(Path.GetPathRoot(absolute)).AvailableFreeSpace < minimum)
            throw new IOException("可用磁盘空间不足。请重试并选择其他磁盘或较短的目录。");
    }

    private bool RuntimeReady(string python, bool cudaBuild)
    {
        if (String.IsNullOrWhiteSpace(python) || !Path.IsPathRooted(python) || !File.Exists(python)) return false;
        SetStartup("环境校验", "正在检查 Python、PyTorch 和分轨依赖。", null);
        string probe = Path.Combine(root, "scripts", "check_managed_runtime.py");
        string legacy = File.Exists(Path.Combine(Path.GetDirectoryName(python), "Scripts", "conda-unpack-script.py")) ? " --legacy-portable" : "";
        try { return RunSetup(PythonInfo(python, "-I -B \"" + probe + "\"" + (cudaBuild ? " --cuda" : "") + legacy, !cudaBuild), 90, null) == 0; }
        catch (Exception error) { WriteLog(error.Message); return false; }
    }

    private void SetStartup(string stage, string detail, int? percent)
    {
        lock (startupLogLock)
        {
            long now = startupClock.ElapsedMilliseconds;
            if (stage != lastStartupStage || now - lastStartupLog >= 5000)
            {
                WriteLog("[初始化] " + stage + " · " + detail.Replace("\r\n", " ") + (percent.HasValue ? " · " + percent + "%" : ""));
                lastStartupStage = stage;
                lastStartupLog = now;
            }
        }
        Action update = delegate
        {
            if (closing || IsDisposed) return;
            status.Text = stage;
            startupDetail.Text = detail;
            if (percent.HasValue)
            {
                startupProgress.Style = ProgressBarStyle.Continuous;
                startupProgress.Value = Math.Max(0, Math.Min(100, percent.Value));
            }
            else startupProgress.Style = ProgressBarStyle.Marquee;
        };
        if (InvokeRequired) OnUi(update); else update();
    }

    private static string TransferDetail(long received, long total, double speed)
    {
        string size = (received / 1048576.0).ToString("F1") + " MiB";
        if (total > 0) size += " / " + (total / 1048576.0).ToString("F1") + " MiB";
        string eta = total > 0 && speed > 0 ? TimeSpan.FromSeconds(Math.Min(86400, Math.Max(0, total - received) / speed)).ToString(@"hh\:mm\:ss") : "未知";
        return size + " · " + (speed / 1048576.0).ToString("F1") + " MiB/s · 预计剩余 " + eta;
    }

    private int RunSetup(ProcessStartInfo info, int seconds, ProcessJob group, string stage = null)
    {
        using (Process process = new Process { StartInfo = info })
        {
            Stopwatch clock = Stopwatch.StartNew();
            long previous = 0;
            double previousTime = 0;
            string currentFile = "依赖文件";
            object progressLock = new object();
            Action<string> output = delegate(string line)
            {
                WriteLog(line);
                if (stage == null || line == null) return;
                lock (progressLock)
                {
                    if (line.StartsWith("Downloading ") || line.StartsWith("Using cached "))
                        currentFile = line.Split(' ')[1];
                    Match progress = Regex.Match(line, @"^Progress (\d+) of (\d+)$");
                    long received, total;
                    if (progress.Success && Int64.TryParse(progress.Groups[1].Value, out received) &&
                        Int64.TryParse(progress.Groups[2].Value, out total))
                    {
                        double now = clock.Elapsed.TotalSeconds;
                        double speed = received >= previous && now > previousTime ? (received - previous) / (now - previousTime) : 0;
                        previous = received; previousTime = now;
                        SetStartup("依赖下载", stage + " · " + currentFile + "\r\n" + TransferDetail(received, total, speed),
                            total > 0 ? (int?)(100.0 * received / total) : null);
                    }
                    else if (line.StartsWith("Installing collected packages"))
                        SetStartup("依赖安装", stage + " · 正在安装已下载的依赖。", null);
                    else if (line.StartsWith("Downloading ") || line.StartsWith("Using cached "))
                    {
                        previous = 0; previousTime = clock.Elapsed.TotalSeconds;
                        SetStartup("依赖下载", stage + " · " + currentFile, null);
                    }
                }
            };
            process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs args) { output(args.Data); };
            process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs args) { output(args.Data); };
            process.Start();
            try
            {
                if (group != null) group.Add(process);
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                if (!process.WaitForExit(seconds * 1000)) throw new TimeoutException("运行环境初始化步骤超时。");
                process.WaitForExit();
                return process.ExitCode;
            }
            finally { if (!process.HasExited) process.Kill(); }
        }
    }

    private void DownloadPython(string url, string archive)
    {
        ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
        HttpWebRequest request = (HttpWebRequest)WebRequest.Create(url);
        request.UserAgent = "MusicSplit-Launcher";
        request.Timeout = 60000;
        request.ReadWriteTimeout = 60000;
        SetStartup("文件下载", "正在连接 Python 发布源。", null);
        using (HttpWebResponse response = (HttpWebResponse)request.GetResponse())
        {
            if (response.ResponseUri.Scheme != "https") throw new IOException("Python 下载重定向不是 HTTPS。");
            long total = response.ContentLength, received = 0;
            Stopwatch clock = Stopwatch.StartNew();
            long lastUpdate = -500;
            using (Stream source = response.GetResponseStream())
            using (FileStream destination = File.Create(archive + ".part"))
            {
                byte[] buffer = new byte[128 * 1024];
                int count;
                while ((count = source.Read(buffer, 0, buffer.Length)) > 0)
                {
                    if (closing) throw new OperationCanceledException();
                    destination.Write(buffer, 0, count);
                    received += count;
                    if (clock.ElapsedMilliseconds - lastUpdate >= 250 || received == total)
                    {
                        lastUpdate = clock.ElapsedMilliseconds;
                        SetStartup("文件下载", "Python 运行环境 · " + TransferDetail(received, total, received / Math.Max(.01, clock.Elapsed.TotalSeconds)),
                            total > 0 ? (int?)(100.0 * received / total) : null);
                    }
                }
            }
            if (total >= 0 && received != total) throw new IOException("Python 下载不完整，请重试。");
        }
        File.Move(archive + ".part", archive);
    }

    private void InstallPython(string python, bool useCuda)
    {
        const string url = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.11.18%2B20261215-x86_64-pc-windows-msvc-install_only.tar.gz";
        const string sha = "5a58e2f6b1dae96d8c6494b9d6452ef428498a6513a6097a157a6569f7aeb489";
        string slot = Path.GetDirectoryName(Path.GetDirectoryName(python));
        CheckInstallTarget(python, useCuda);
        string requirements = Path.Combine(root, "requirements.lock.txt");
        if (!File.Exists(requirements)) throw new FileNotFoundException("缺少 requirements.lock.txt，请重新解压启动包。");
        Directory.CreateDirectory(slot);
        using (FileStream installLock = new FileStream(Path.Combine(slot, "install.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None))
        using (ProcessJob group = new ProcessJob())
        {
            setupJob = group;
            try
            {
                // Another copy may have initialized the same user-level slot while we prompted.
                if (RuntimeReady(python, useCuda)) return;
                bool repair = File.Exists(python);
                if (!File.Exists(python))
                {
                    string archive = Path.Combine(slot, "python-3.11.18.tar.gz");
                    if (!File.Exists(archive))
                        DownloadPython(url, archive);
                    SetStartup("文件校验", "正在验证 Python 归档 SHA-256。", null);
                    using (SHA256 checksum = SHA256.Create())
                    using (FileStream file = File.OpenRead(archive))
                        if (!String.Equals(BitConverter.ToString(checksum.ComputeHash(file)).Replace("-", ""), sha, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("Python 下载校验失败。请移走未通过校验的初始化归档后重试。\r\n" + archive);
                    string tar = Path.Combine(Environment.SystemDirectory, "tar.exe");
                    ProcessStartInfo extract = PythonInfo(tar, "-xf \"" + archive + "\" -C \"" + slot + "\"", false);
                    SetStartup("文件解压", "正在解压 Python 运行环境。", null);
                    if (RunSetup(extract, 240, group) != 0 || !File.Exists(python)) throw new IOException("无法解压 Python 运行环境。");
                }
                string tier = useCuda ? "cu121" : "cpu";
                string lockPath = Path.Combine(slot, "pypi.lock.txt");
                File.WriteAllLines(lockPath, Array.FindAll(File.ReadAllLines(requirements), line =>
                    !line.StartsWith("--") && !Regex.IsMatch(line, @"^(torch|torchaudio|torchvision)==")), new UTF8Encoding(false));
                string pip = "-I -B -m pip --isolated --disable-pip-version-check install --only-binary=:all: --no-deps --progress-bar raw --no-color ";
                string wheels = Path.Combine(Path.GetDirectoryName(slot), "wheels");
                string local = Directory.Exists(wheels) ? "--find-links \"" + wheels + "\" " : "";
                SetStartup("依赖安装", "正在准备 PyTorch 依赖。", null);
                if (RunSetup(PythonInfo(python, pip + (repair ? "--ignore-installed " : "") + local + "--index-url https://download.pytorch.org/whl/" + tier + " " +
                    " torch==2.5.1+" + tier + " torchvision==0.20.1+" + tier + " torchaudio==2.5.1+" + tier, !useCuda), 7200, group, "PyTorch") != 0 ||
                    RunSetup(PythonInfo(python, pip + local + "--index-url https://pypi.org/simple -r \"" + lockPath + "\"", !useCuda), 3600, group, "分轨依赖") != 0 ||
                    RunSetup(PythonInfo(python, "-I -B -m pip check", !useCuda), 60, group, "依赖校验") != 0 || !RuntimeReady(python, useCuda))
                    throw new InvalidOperationException("依赖安装或兼容性检查失败。已安装的文件会在重试时复用。");
            }
            finally { setupJob = null; }
        }
    }

    private ProcessJob setupJob;

    private void StartBackend(string python)
    {
        try
        {
            string script = Path.Combine(root, "scripts", "launch_app.py");
            if (!File.Exists(python) || !File.Exists(script))
                throw new FileNotFoundException("缺少随应用提供的运行环境，请完整保留 MusicSplit 文件夹。");
            bool bundled = String.Equals(python, Path.Combine(root, "runtime", "python.exe"), StringComparison.OrdinalIgnoreCase) &&
                File.Exists(Path.Combine(root, "runtime", "Scripts", "conda-unpack-script.py"));
            ProcessStartInfo info = PythonInfo(python, "-E -B -u \"" + script + "\"" + (bundled ? "" : " --external-runtime"), cpu);

            processJob = new ProcessJob();
            backend = new Process { StartInfo = info, EnableRaisingEvents = true };
            backend.OutputDataReceived += delegate(object sender, DataReceivedEventArgs args) { OnOutput(args.Data); };
            backend.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs args) { WriteLog(args.Data); };
            backend.Exited += delegate { OnUi(delegate { if (!closing) Fail("本地服务已停止，请查看 logs\\launcher.log。"); }); };
            backend.Start();
            processJob.Add(backend);
            backend.BeginOutputReadLine();
            backend.BeginErrorReadLine();
        }
        catch (Exception error)
        {
            WriteLog(error.ToString());
            if (backend != null)
            {
                try { if (!backend.HasExited) backend.Kill(); } catch (InvalidOperationException) { }
            }
            Fail(error.Message);
        }
    }

    private string LogPath { get { return Path.Combine(root, "logs", "launcher.log"); } }

    private void WriteLog(string line)
    {
        if (line == null) return;
        try { lock (logLock) File.AppendAllText(LogPath, line + Environment.NewLine, Encoding.UTF8); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private void OnOutput(string line)
    {
        if (line == null) return;
        WriteLog(line);
        const string prefix = "MusicSeparation_AI: ";
        if (!line.StartsWith(prefix, StringComparison.Ordinal)) return;
        Uri address;
        if (!Uri.TryCreate(line.Substring(prefix.Length), UriKind.Absolute, out address) ||
            address.Scheme != "http" || address.Host != "127.0.0.1") return;
        OnUi(delegate
        {
            if (closing) return;
            url = address.AbsoluteUri;
            status.Text = "正在加载分轨工作台……";
            workspace.CoreWebView2.Navigate(url);
        });
    }

    private void OnUi(Action action)
    {
        if (!IsHandleCreated || IsDisposed) return;
        try { BeginInvoke(action); } catch (InvalidOperationException) { }
    }

    private void Fail(string message)
    {
        startupPanel.Visible = true;
        startupPanel.BringToFront();
        startupProgress.Style = ProgressBarStyle.Continuous;
        startupProgress.Value = 0;
        status.Text = "启动失败";
        startupDetail.Text = message;
        startupRetry.Visible = workspace == null && backend == null;
    }

    private bool IsWorkspaceAddress(string address)
    {
        Uri target;
        return url != null && Uri.TryCreate(address, UriKind.Absolute, out target) &&
            target.Scheme == "http" && target.Host == "127.0.0.1" && target.Port == new Uri(url).Port;
    }

    private void OnDownloadStarting(object sender, CoreWebView2DownloadStartingEventArgs args)
    {
        args.Handled = true;
        if (!IsWorkspaceAddress(args.DownloadOperation.Uri))
        {
            args.Cancel = true;
            return;
        }
        CoreWebView2Deferral deferral = args.GetDeferral();
        // Return from the WebView2 callback before displaying modal native UI.
        BeginInvoke(new Action(delegate
        {
            try
            {
                if (closing) { args.Cancel = true; return; }
                using (SaveFileDialog dialog = new SaveFileDialog())
                {
                    dialog.Title = "保存音轨";
                    dialog.FileName = Path.GetFileName(args.ResultFilePath);
                    dialog.DefaultExt = Path.GetExtension(dialog.FileName).TrimStart('.');
                    dialog.InitialDirectory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads");
                    dialog.OverwritePrompt = true;
                    if (dialog.ShowDialog(this) == DialogResult.OK) args.ResultFilePath = dialog.FileName;
                    else args.Cancel = true;
                }
            }
            catch (Exception error)
            {
                args.Cancel = true;
                WriteLog(error.ToString());
            }
            finally { deferral.Complete(); }
        }));
    }

    private bool ActiveJob()
    {
        if (url == null) return false;
        try
        {
            HttpWebRequest request = (HttpWebRequest)WebRequest.Create(url + "api/jobs");
            request.Proxy = null;
            request.Timeout = 2000;
            request.ReadWriteTimeout = 2000;
            using (WebResponse response = request.GetResponse())
            using (StreamReader reader = new StreamReader(response.GetResponseStream()))
                return Regex.IsMatch(reader.ReadToEnd(), "\"status\"\\s*:\\s*\"(uploading|queued|running)\"");
        }
        catch (WebException) { return false; }
    }

    protected override void OnFormClosing(FormClosingEventArgs args)
    {
        if (args.CloseReason == CloseReason.UserClosing && ActiveJob() &&
            MessageBox.Show("仍有分轨任务在运行。确定退出并停止任务？", "MusicSplit", MessageBoxButtons.YesNo, MessageBoxIcon.Warning) != DialogResult.Yes)
        {
            args.Cancel = true;
            return;
        }
        closing = true;
        if (setupJob != null) setupJob.Dispose();
        if (workspace != null) workspace.Dispose();
        if (processJob != null) processJob.Dispose();
        if (backend != null) backend.Dispose();
        base.OnFormClosing(args);
    }
}

// Windows job objects ensure the backend and every inference subprocess stop
// when this launcher exits, including when the launcher is closed unexpectedly.
internal sealed class ProcessJob : IDisposable
{
    private IntPtr handle;
    [StructLayout(LayoutKind.Sequential)] private struct BasicLimits
    {
        public long ProcessTime, JobTime;
        public uint Flags;
        public UIntPtr MinWorkingSet, MaxWorkingSet;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
    }
    [StructLayout(LayoutKind.Sequential)] private struct IoCounters
    {
        public ulong ReadOperations, WriteOperations, OtherOperations, ReadBytes, WriteBytes, OtherBytes;
    }
    [StructLayout(LayoutKind.Sequential)] private struct ExtendedLimits
    {
        public BasicLimits Basic;
        public IoCounters Io;
        public UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
    }
    [DllImport("kernel32.dll", SetLastError = true)] private static extern IntPtr CreateJobObject(IntPtr attributes, string name);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool SetInformationJobObject(IntPtr job, int type, ref ExtendedLimits information, uint length);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool CloseHandle(IntPtr value);

    public ProcessJob()
    {
        handle = CreateJobObject(IntPtr.Zero, null);
        ExtendedLimits limits = new ExtendedLimits();
        limits.Basic.Flags = 0x00002000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (handle == IntPtr.Zero || !SetInformationJobObject(handle, 9, ref limits, (uint)Marshal.SizeOf(typeof(ExtendedLimits))))
        {
            int error = Marshal.GetLastWin32Error();
            Dispose();
            throw new System.ComponentModel.Win32Exception(error);
        }
    }

    public void Add(Process process)
    {
        if (!AssignProcessToJobObject(handle, process.Handle))
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
    }

    public void Dispose()
    {
        if (handle != IntPtr.Zero) { CloseHandle(handle); handle = IntPtr.Zero; }
    }
}
