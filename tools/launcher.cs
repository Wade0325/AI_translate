// 內建 csc 僅支援 C# 5 語法（無字串插值、無 ?. 運算子、無 nameof）

using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

[assembly: AssemblyTitle(Launcher.AppName)]
[assembly: AssemblyProduct(Launcher.AppName)]
[assembly: AssemblyCopyright("Copyright 2026 Wade")]

static class Launcher
{
    internal const string AppName = "Mimiji";
    const string ExeName = AppName + ".exe";
    const string IssuesUrl = "https://github.com/Wade0325/AI_translate/issues";
    const int DefaultHealthTimeoutSeconds = 180;
    const int SecondInstanceCloseSeconds = 5;
    const string VcRedistUrl = "https://aka.ms/vc14/vc_redist.x64.exe";
    static readonly string[] VcRuntimeDlls = { "msvcp140.dll", "vcomp140.dll" };
    const int VcRuntimeMinMajor = 14;
    const int VcRuntimeMinMinor = 38;

    static Process _server;
    static Mutex _instance;
    static string _urlFile;

    static int Main(string[] args)
    {
        try { Console.OutputEncoding = Encoding.UTF8; } catch (Exception) { }
        try { Console.Title = AppName; } catch (Exception) { }

        string root = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
        try
        {
            return Run(root);
        }
        catch (LaunchFailure e)
        {
            Fail(e.Lines);
            return e.ExitCode;
        }
        catch (Exception e)
        {
            Log.Detail("未預期的例外：" + e);
            Fail(new string[] {
                "啟動器發生未預期的錯誤（" + e.GetType().Name + "）：" + e.Message,
            });
            return 1;
        }
        finally
        {
            ReleaseInstance();
        }
    }

    static int Run(string root)
    {
        string python = Path.Combine(root, "runtime", "python.exe");
        string backend = Path.Combine(root, "backend");
        string dataDir = Path.Combine(root, "data");
        string version = ReadVersion(backend);

        Log.Detail(string.Format(CultureInfo.InvariantCulture,
            "啟動器開始：版本 {0}，Windows {1}，.NET {2}，行程 {3}",
            version, WindowsVersion(), Environment.Version,
            Process.GetCurrentProcess().Id));
        Log.Detail("程式資料夾：" + root);

        if (!File.Exists(python) || !Directory.Exists(backend))
            throw new LaunchFailure(
                "找不到 runtime\\python.exe 或 backend\\：檔案不完整。",
                "請確認已把整個 zip 解壓縮（在 zip 上按右鍵 →「全部解壓縮」），再執行解壓後資料夾裡的 "
                    + ExeName + "；不要直接在 zip 裡雙擊。");

        CreateFolder(dataDir);
        CheckWritable(dataDir);
        Log.Start(Path.Combine(dataDir, "logs"));

        _urlFile = Path.Combine(dataDir, "launcher-url.txt");
        if (!AcquireInstance(root))
            return ShowRunningInstance(version);

        bool vcWarned = WarnVcRuntime();
        if (Provision(root, python) && vcWarned)
            RecheckVcRuntime();

        int port = PickPort(8000);
        string baseUrl = string.Format(CultureInfo.InvariantCulture, "http://127.0.0.1:{0}", port);
        WriteUrlFile(baseUrl);

        Log.Info("正在啟動 " + AppName + " 伺服器 (port " + port + ") ...");
        Log.Info("首次啟動需載入模型函式庫，可能需要一兩分鐘，請稍候。");

        IntPtr job = CreateKillOnCloseJob();

        var psi = new ProcessStartInfo();
        psi.FileName = python;
        // -s：不載入使用者自己裝的套件（%APPDATA%\Python\Python311\site-packages 與那裡的 .pth）。
        // python311._pth 只開了隔離模式，沒有關掉使用者的 site-packages。不用 -I：它會連 PYTHON* 環境變數一起忽略，
        // 下面設的 PYTHONIOENCODING 就失效了
        psi.Arguments = string.Format(CultureInfo.InvariantCulture,
            "-s -m uvicorn main:app --no-use-colors --host 127.0.0.1 --port {0}", port);
        psi.WorkingDirectory = backend;
        psi.UseShellExecute = false;
        psi.EnvironmentVariables["APP_MODE"] = "standalone";
        psi.EnvironmentVariables["AIT_DATA_DIR"] = dataDir;
        psi.EnvironmentVariables["AIT_FFMPEG_DIR"] = Path.Combine(root, "bin");
        psi.EnvironmentVariables["AIT_STATIC_DIR"] = Path.Combine(root, "frontend", "dist");
        psi.EnvironmentVariables["HF_HOME"] = Path.Combine(dataDir, "models", "hf_cache");
        psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";

        _server = StartProcess(psi, "runtime\\python.exe");
        if (job != IntPtr.Zero)
            AssignProcessToJobObject(job, _server.Handle);

        int timeout = HealthTimeoutSeconds();
        DateTime started = DateTime.UtcNow;
        Health health = WaitForHealth(baseUrl + "/api/v1/health", timeout);
        if (health == Health.Exited)
            throw new LaunchFailure(
                "伺服器還沒就緒就結束了（結束代碼 " + ExitCodeText(_server.ExitCode) + "）。",
                "上方視窗裡伺服器印出的最後幾行通常就是原因。");
        if (health == Health.TimedOut)
            throw new LaunchFailure(
                "伺服器在 " + timeout + " 秒內沒有就緒，已經停止它。",
                "電腦較慢，或防毒軟體正在掃描剛下載的套件時，第一次啟動可能超過這個時間：請再執行一次 "
                    + ExeName + "。",
                "一直如此的話，請看上方視窗裡伺服器印出的訊息。");

        Log.Detail(string.Format(CultureInfo.InvariantCulture,
            "伺服器在 {0:0} 秒後就緒", (DateTime.UtcNow - started).TotalSeconds));
        Console.WriteLine();
        string pageUrl = PageUrl(baseUrl, version);
        Log.Info("伺服器已就緒：" + pageUrl);
        Log.Info("關閉此視窗即停止 " + AppName + "。");
        OpenBrowser(pageUrl);

        _server.WaitForExit();
        int code = _server.ExitCode;
        var failure = new LaunchFailure(
            "伺服器意外停止了（結束代碼 " + ExitCodeText(code) + "）。",
            "如果有進行中的轉錄，它已經中斷；重新執行 " + ExeName + " 之後會記成失敗，可以再重新轉錄。",
            "上方視窗裡伺服器印出的最後幾行通常就是原因。");
        failure.ExitCode = code != 0 ? code : 1;
        throw failure;
    }

    static void Fail(string[] lines)
    {
        StopServer();
        ReleaseInstance();

        Console.Error.WriteLine();
        foreach (string line in lines)
            Log.Error(line);
        Console.Error.WriteLine();
        if (Log.Folder != null)
        {
            Log.Error("日誌在：" + Log.Folder);
            Log.Error("（launcher-日期.log 是啟動器的，app-日期.log 是伺服器的）");
            Log.Error("需要協助時，請到 " + IssuesUrl + " 回報，並附上這個資料夾裡今天的日誌檔。");
        }
        else
        {
            Log.Error("日誌沒有寫成：" + (Log.Problem ?? "還沒開始寫日誌就出錯了").TrimEnd('。', '.') + "。");
            Log.Error("需要協助時，請到 " + IssuesUrl + " 回報，並附上這個視窗的內容。");
        }
        Pause();
    }

    static void StopServer()
    {
        try
        {
            if (_server != null && !_server.HasExited)
                _server.Kill();
        }
        catch (Exception) { }
    }

    static void Pause()
    {
        Console.WriteLine("按任意鍵關閉...");
        try
        {
            while (Console.KeyAvailable)
                Console.ReadKey(true);
            Console.ReadKey(true);
        }
        catch (Exception) { }
    }

    static string ExitCodeText(int code)
    {
        uint value = unchecked((uint)code);
        if (value < 0xC0000000)
            return code.ToString(CultureInfo.InvariantCulture);
        string text = string.Format(CultureInfo.InvariantCulture, "0x{0:X8}", value);
        string meaning = null;
        switch (value)
        {
            case 0xC0000005: meaning = "記憶體存取違規"; break;
            case 0xC0000017: meaning = "記憶體不足"; break;
            case 0xC00000FD: meaning = "堆疊溢位"; break;
            case 0xC0000135: meaning = "找不到需要的 DLL"; break;
            case 0xC000013A: meaning = "被 Ctrl+C 中斷"; break;
            case 0xC0000409: meaning = "程式自行緊急中止"; break;
        }
        return meaning == null ? text : text + "，" + meaning;
    }

    static bool AcquireInstance(string root)
    {
        string name = "Local\\" + AppName + "-launcher-" + PathHash(root);
        bool createdNew;
        Mutex mutex;
        try
        {
            mutex = new Mutex(true, name, out createdNew);
        }
        catch (UnauthorizedAccessException)
        {
            return false;
        }
        if (!createdNew)
        {
            bool owned;
            try { owned = mutex.WaitOne(0); }
            catch (AbandonedMutexException) { owned = true; } // 上一個實例沒收尾就結束了
            if (!owned)
            {
                mutex.Close();
                return false;
            }
        }
        _instance = mutex;
        return true;
    }

    static void ReleaseInstance()
    {
        if (_instance == null)
            return;
        try { if (_urlFile != null) File.Delete(_urlFile); } catch (Exception) { }
        try { _instance.ReleaseMutex(); } catch (Exception) { }
        _instance.Close();
        _instance = null;
    }

    static string PathHash(string path)
    {
        byte[] bytes = Encoding.UTF8.GetBytes(
            Path.GetFullPath(path).TrimEnd('\\', '/').ToUpperInvariant());
        using (var sha = SHA256.Create())
        {
            byte[] hash = sha.ComputeHash(bytes);
            var text = new StringBuilder();
            for (int i = 0; i < 8; i++)
                text.Append(hash[i].ToString("x2", CultureInfo.InvariantCulture));
            return text.ToString();
        }
    }

    static void WriteUrlFile(string url)
    {
        try
        {
            File.WriteAllText(_urlFile, url);
        }
        catch (Exception e)
        {
            Log.Detail("無法寫入 " + _urlFile + "：" + e.Message);
        }
    }

    static int ShowRunningInstance(string version)
    {
        string url = ReadUrlFile();
        Log.Detail("已有實例在執行；記下的網址：" + (url ?? "（沒有）"));
        if (url != null && Probe(url + "/api/v1/health"))
        {
            string pageUrl = PageUrl(url, version);
            Log.Info(AppName + " 已經在執行，不會再啟動第二個。");
            Log.Info("已在瀏覽器開啟：" + pageUrl);
            OpenBrowser(pageUrl);
            Console.WriteLine("這個視窗 " + SecondInstanceCloseSeconds + " 秒後自動關閉。");
            Thread.Sleep(SecondInstanceCloseSeconds * 1000);
            return 0;
        }
        Log.Info(AppName + " 已經在另一個視窗啟動中，不會再啟動第二個。");
        Log.Info("首次佈建可能要數分鐘到數十分鐘；就緒後那個視窗會自動開啟瀏覽器，請切換到那個視窗查看進度。");
        Pause();
        return 0;
    }

    static string ReadUrlFile()
    {
        try
        {
            string url = File.ReadAllText(_urlFile).Trim();
            const string prefix = "http://127.0.0.1:";
            int port;
            if (url.StartsWith(prefix, StringComparison.Ordinal)
                && int.TryParse(url.Substring(prefix.Length), NumberStyles.None,
                                CultureInfo.InvariantCulture, out port)
                && port > 0 && port < 65536)
                return url;
        }
        catch (Exception) { }
        return null;
    }

    // 瀏覽器照網址存畫面，v0.1.0 又沒有要它每次都問伺服器，升級後開同一個網址會直接拿到之前存的舊畫面
    static string PageUrl(string baseUrl, string version)
    {
        return baseUrl + "/?v=" + Uri.EscapeDataString(version);
    }

    static void OpenBrowser(string url)
    {
        Log.Detail("開啟瀏覽器：" + url);
        if (Environment.GetEnvironmentVariable("AIT_LAUNCHER_NO_BROWSER") == "1")
            return;
        try
        {
            Process.Start(url);
        }
        catch (Exception e)
        {
            Log.Detail("無法開啟瀏覽器：" + e.Message);
            Log.Info("無法自動開啟瀏覽器，請自己在瀏覽器開啟 " + url);
        }
    }

    // uv 自己下載時，中斷就要從頭再來。
    // 不放 uv 預設的 %LOCALAPPDATA%\uv\cache：程式資料夾在 D: 這類另一顆磁碟時，會在 C: 另外留下約 8 GB。
    // --link-mode hardlink 寫明，使用者自己設的 UV_LINK_MODE=symlink 才不會讓裝好的套件指向等一下要清掉的快取

    static bool Provision(string root, string python)
    {
        string sentinel = Path.Combine(root, "runtime", ".provisioned");
        string downloads = Path.Combine(root, "runtime", "downloads");
        string uv = Path.Combine(root, "bin", "uv.exe");
        string cache = Path.Combine(root, "runtime", "uv-cache");
        if (File.Exists(sentinel))
        {
            RemoveDownloads(downloads);
            RemoveStaticLibraries(root);
            RemoveUvCache(root, uv, cache);
            return false;
        }

        string prefetch = Path.Combine(root, "bin", "prefetch_wheels.py");
        string requirements = Path.Combine(root, "backend", "requirements-standalone.txt");
        if (!File.Exists(uv) || !File.Exists(prefetch) || !File.Exists(requirements))
            throw new LaunchFailure(
                "找不到 bin\\uv.exe、bin\\prefetch_wheels.py 或 backend\\requirements-standalone.txt：檔案不完整。",
                "請重新解壓縮整個 zip；防毒軟體隔離了 uv.exe 時，請到隔離區還原，"
                    + "並把這個資料夾加入防毒軟體的排除清單。");

        Log.Info("═══════════════════════════════════════════════════════");
        Log.Info(" 首次啟動：正在下載執行環境（約 3.5 GB，含 PyTorch）");
        Log.Info(" 過程視網速需要數分鐘到數十分鐘；中斷後重新執行，會從中斷的地方接著下載。");
        Log.Info(" 沒有 NVIDIA 顯卡的電腦也會下載這些，只用 Gemini 時大部分用不到。");
        Log.Info("═══════════════════════════════════════════════════════");
        Log.Detail("首次佈建開始；可用空間：" + FreeSpaceText(root));

        PrefetchWheels(root, python, prefetch, downloads);

        var psi = new ProcessStartInfo();
        psi.FileName = uv;
        psi.Arguments = string.Format(
            "pip install --python \"{0}\" --target \"{1}\" --cache-dir \"{2}\" --link-mode hardlink"
                + " -r \"{3}\" --find-links \"{4}\"",
            python,
            Path.Combine(root, "runtime", "Lib", "site-packages"),
            cache,
            requirements,
            downloads);
        psi.WorkingDirectory = root;
        psi.UseShellExecute = false;

        DateTime started = DateTime.UtcNow;
        Process p = StartProcess(psi, "bin\\uv.exe");
        p.WaitForExit();
        Log.Detail(string.Format(CultureInfo.InvariantCulture,
            "uv 結束，代碼 {0}，花了 {1:0} 秒；可用空間：{2}",
            p.ExitCode, (DateTime.UtcNow - started).TotalSeconds, FreeSpaceText(root)));
        if (p.ExitCode != 0)
            throw new LaunchFailure(
                "執行環境佈建失敗（uv 結束代碼 " + ExitCodeText(p.ExitCode) + "）。"
                    + "上方視窗裡 uv 印出的最後幾行通常就是原因。常見的原因：",
                "  1. 網路中斷或不穩：PyTorch 與已下載完的套件會保留，重新執行 " + ExeName
                    + " 會接著下載其餘的套件。",
                "  2. 磁碟空間不足：目前 " + FreeSpaceText(root) + "；清出空間後再試。",
                "  3. 防毒軟體攔下了下載或解壓的檔案：把這個資料夾加入防毒軟體的排除清單後再試。",
                "  4. 公司或學校的網路擋了下載（防火牆、代理伺服器）：換一個網路再試。",
                "  5. 資料夾的路徑太長：把整個資料夾移到較短的路徑（例如 D:\\Mimiji）後再試。");

        RemoveDownloads(downloads);
        RemoveStaticLibraries(root);
        WriteFile(sentinel, DateTime.Now.ToString("o", CultureInfo.InvariantCulture));
        Log.Info("執行環境佈建完成。");
        RemoveUvCache(root, uv, cache);
        return true;
    }

    // torch 從 System32 載入 msvcp140.dll 等 DLL，免安裝版只附 vcruntime140*.dll

    static bool WarnVcRuntime()
    {
        string problem = VcRuntimeProblem(SystemFolder());
        if (problem == null)
            return false;
        Log.Info("───────────────────────────────────────────────────────");
        Log.Info(" " + problem + "。");
        Log.Info(" 本機轉錄要用它，用顯卡或 CPU 都一樣；只用 Gemini 的話可以不裝。");
        Log.Info(" 請下載安裝（需要系統管理員權限）：" + VcRedistUrl);
        Log.Info(" 在伺服器啟動之前裝好就不必重新開啟；之後才裝的話，裝好後關閉這個視窗，");
        Log.Info(" 再執行一次 " + ExeName + "。");
        Log.Info("───────────────────────────────────────────────────────");
        return true;
    }

    static void RecheckVcRuntime()
    {
        if (VcRuntimeProblem(SystemFolder()) == null)
            Log.Info("已經裝好 Microsoft Visual C++ 可轉散發套件。");
        else
            WarnVcRuntime();
    }

    static string VcRuntimeProblem(string system)
    {
        foreach (string dll in VcRuntimeDlls)
        {
            if (!File.Exists(Path.Combine(system, dll)))
            {
                Log.Detail("System32 沒有 " + dll);
                return "這台電腦沒有 Microsoft Visual C++ 可轉散發套件";
            }
        }
        string path = Path.Combine(system, VcRuntimeDlls[0]);
        FileVersionInfo info;
        try
        {
            info = FileVersionInfo.GetVersionInfo(path);
        }
        catch (Exception e)
        {
            Log.Detail("讀不到 " + VcRuntimeDlls[0] + " 的版本：" + e.Message);
            return null;
        }
        int major = info.FileMajorPart, minor = info.FileMinorPart;
        Log.Detail(string.Format(CultureInfo.InvariantCulture, "{0} 的版本：{1}",
            VcRuntimeDlls[0], info.FileVersion));
        if (major == 0 && minor == 0)
            return null;
        if (major > VcRuntimeMinMajor || (major == VcRuntimeMinMajor && minor >= VcRuntimeMinMinor))
            return null;
        return string.Format(CultureInfo.InvariantCulture,
            "這台電腦的 Microsoft Visual C++ 可轉散發套件太舊（目前 {0}.{1}，需要 {2}.{3} 以上）",
            major, minor, VcRuntimeMinMajor, VcRuntimeMinMinor);
    }

    static string SystemFolder()
    {
        string folder = Environment.GetEnvironmentVariable("AIT_LAUNCHER_SYSTEM_DIR");
        return string.IsNullOrEmpty(folder) ? Environment.SystemDirectory : folder;
    }

    static void PrefetchWheels(string root, string python, string script, string downloads)
    {
        var psi = new ProcessStartInfo();
        psi.FileName = python;
        psi.Arguments = string.Format("-I -X utf8 \"{0}\" \"{1}\"", script, downloads);
        psi.WorkingDirectory = root;
        psi.UseShellExecute = false;

        DateTime started = DateTime.UtcNow;
        Process p = StartProcess(psi, "runtime\\python.exe");
        p.WaitForExit();
        Log.Detail(string.Format(CultureInfo.InvariantCulture,
            "下載 PyTorch 結束，代碼 {0}，花了 {1:0} 秒；可用空間：{2}",
            p.ExitCode, (DateTime.UtcNow - started).TotalSeconds, FreeSpaceText(root)));
        const string reason = "原因在上方視窗的最後幾行";
        switch (p.ExitCode)
        {
            case 0:
                return;
            case 2:
                throw new LaunchFailure(
                    "PyTorch 沒有下載完（" + reason + "）。",
                    "已下載的部分會保留：網路恢復後重新執行 " + ExeName + "，會從中斷的地方接著下載。",
                    "一直如此的話，公司或學校的網路可能擋了下載（防火牆、代理伺服器）：換一個網路再試。");
            case 3:
                throw new LaunchFailure(
                    "下載的 PyTorch 和預期的不同，已經刪掉（" + reason + "）。",
                    "請重新執行 " + ExeName + " 再下載一次；一直如此的話，可能是網路上的代理伺服器"
                        + "改動了下載的內容，請換一個網路再試。");
            case 4:
                throw new LaunchFailure(
                    "PyTorch 下載到一半時寫不進資料夾（" + reason + "）。目前 "
                        + FreeSpaceText(root) + "。",
                    "已下載的部分會保留：清出磁碟空間後重新執行 " + ExeName + "，會從中斷的地方接著下載。",
                    "防毒軟體攔下了下載的檔案時，請把這個資料夾加入防毒軟體的排除清單後再試。");
            case 5:
                return;
            default:
                Log.Info("沒有預先下載 PyTorch（結束代碼 " + ExitCodeText(p.ExitCode)
                    + "），改由 uv 下載；這次中斷的話，PyTorch 要從頭下載。");
                return;
        }
    }

    static void RemoveDownloads(string downloads)
    {
        if (!Directory.Exists(downloads))
            return;
        try
        {
            Directory.Delete(downloads, true);
            Log.Detail("已刪除首次佈建下載的檔案：" + downloads);
        }
        catch (Exception e)
        {
            if (!IsIoProblem(e))
                throw;
            Log.Detail("刪不掉首次佈建下載的檔案（下次啟動再刪）：" + downloads + "：" + e.Message);
        }
    }

    // 不用 Directory.Delete：快取裡的路徑比 site-packages 的長約 20 個字，.NET Framework 遇到超過
    // 260 字元的路徑會失敗，uv 不會
    static void RemoveUvCache(string root, string uv, string cache)
    {
        if (!Directory.Exists(cache))
            return;
        Log.Info("正在清掉首次佈建時暫存的檔案，請稍候。");
        var psi = new ProcessStartInfo();
        psi.FileName = uv;
        psi.Arguments = string.Format("cache clean --quiet --cache-dir \"{0}\"", cache);
        psi.WorkingDirectory = root;
        psi.UseShellExecute = false;

        DateTime started = DateTime.UtcNow;
        int code;
        try
        {
            using (Process p = Process.Start(psi))
            {
                p.WaitForExit();
                code = p.ExitCode;
            }
        }
        catch (Win32Exception e)
        {
            Log.Detail("無法執行 bin\\uv.exe，這次沒有清 uv 的下載快取（下次啟動再清）："
                + e.NativeErrorCode + "：" + e.Message);
            return;
        }
        Log.Detail(string.Format(CultureInfo.InvariantCulture,
            "清 uv 的下載快取（{0}）結束，代碼 {1}，花了 {2:0} 秒；可用空間：{3}",
            cache, ExitCodeText(code), (DateTime.UtcNow - started).TotalSeconds, FreeSpaceText(root)));
        if (code != 0 || Directory.Exists(cache))
            Log.Detail("uv 的下載快取沒有清乾淨，下次啟動再清：" + cache);
    }

    // torch 的 wheel 帶著約 2.8 GB 的 .lib 靜態庫，只有編譯要連結 torch 的 C++ 擴充時才用得到，app 執行時用不到
    static void RemoveStaticLibraries(string root)
    {
        string folder = Path.Combine(root, "runtime", "Lib", "site-packages", "torch", "lib");
        string[] files;
        try
        {
            if (!Directory.Exists(folder))
                return;
            files = Directory.GetFiles(folder);
        }
        catch (Exception e)
        {
            if (!IsIoProblem(e))
                throw;
            Log.Detail("列不出 torch\\lib 的檔案，這次沒有刪 .lib：" + e.GetType().Name + "：" + e.Message);
            return;
        }

        int removed = 0;
        long freed = 0;
        var failed = new List<string>();
        foreach (string file in files)
        {
            // 不用 GetFiles(folder, "*.lib")：三個字的副檔名也會比對到 .libx 這類，以及短檔名
            if (!string.Equals(Path.GetExtension(file), ".lib", StringComparison.OrdinalIgnoreCase))
                continue;
            try
            {
                long size = new FileInfo(file).Length;
                File.Delete(file);
                removed++;
                freed += size;
            }
            catch (Exception e)
            {
                if (!IsIoProblem(e))
                    throw;
                failed.Add(Path.GetFileName(file) + "（" + e.GetType().Name + "：" + e.Message + "）");
            }
        }
        if (removed > 0)
            Log.Detail(string.Format(CultureInfo.InvariantCulture,
                "刪掉 torch\\lib 裡執行時用不到的 .lib：{0} 個，{1:N0} 位元組", removed, freed));
        if (failed.Count > 0)
            Log.Detail(string.Format(CultureInfo.InvariantCulture,
                "torch\\lib 裡有 {0} 個 .lib 刪不掉，下次啟動再試：{1}",
                failed.Count, string.Join("、", failed.ToArray())));
    }

    static string FreeSpaceText(string root)
    {
        try
        {
            string drive = Path.GetPathRoot(Path.GetFullPath(root));
            if (string.IsNullOrEmpty(drive))
                return "（查不到）";
            long free = new DriveInfo(drive).AvailableFreeSpace;
            return string.Format(CultureInfo.InvariantCulture,
                "{0} 剩 {1:0.0} GB 可用", drive.TrimEnd('\\'), free / 1073741824.0);
        }
        catch (Exception)
        {
            return "（查不到）";
        }
    }

    static void CreateFolder(string path)
    {
        try
        {
            Directory.CreateDirectory(path);
        }
        catch (Exception e)
        {
            if (!IsIoProblem(e))
                throw;
            throw IoFailure("無法建立資料夾：" + path, e);
        }
    }

    static void CheckWritable(string folder)
    {
        string probe = Path.Combine(folder, ".launcher-write-test");
        try
        {
            File.WriteAllText(probe, "");
            File.Delete(probe);
        }
        catch (Exception e)
        {
            if (!IsIoProblem(e))
                throw;
            throw IoFailure("無法寫入資料夾：" + folder, e);
        }
    }

    static void WriteFile(string path, string content)
    {
        try
        {
            File.WriteAllText(path, content);
        }
        catch (Exception e)
        {
            if (!IsIoProblem(e))
                throw;
            throw IoFailure("無法寫入檔案：" + path, e);
        }
    }

    static bool IsIoProblem(Exception e)
    {
        return e is IOException || e is UnauthorizedAccessException || e is NotSupportedException
            || e is System.Security.SecurityException;
    }

    static LaunchFailure IoFailure(string what, Exception e)
    {
        Log.Detail(what + "：" + e.GetType().Name + "：" + e.Message);
        string[] reason = IoReason(e);
        return new LaunchFailure(what, "原因：" + reason[0], reason[1]);
    }

    static string[] IoReason(Exception e)
    {
        const string move = "請把整個資料夾移到可以寫入的位置（例如 D:\\Mimiji），不要放在 C:\\Program Files 底下，再重新執行。";
        if (e is UnauthorizedAccessException || e is System.Security.SecurityException)
            return new string[] { "沒有寫入權限（存取被拒）。", move };
        if (e is PathTooLongException)
            return new string[] { "路徑太長。", "請把整個資料夾移到較短的路徑（例如 D:\\Mimiji）後再試。" };
        if (e is DriveNotFoundException || e is DirectoryNotFoundException)
            return new string[] { "上層資料夾或磁碟不存在（隨身碟或網路磁碟被移除了嗎？）。", move };
        switch (Marshal.GetHRForException(e) & 0xFFFF)
        {
            case 39:
            case 112:
                return new string[] { "磁碟空間不足。", "請清出磁碟空間後再試。" };
            case 32:
            case 33:
                return new string[] { "檔案被其他程式占用（例如防毒軟體正在掃描）。", "請稍等一下再試，或重新開機後再試。" };
            case 80:
            case 183:
                return new string[] { "那個位置已經有一個同名的檔案。", "請把那個檔案改名或移走後再試。" };
            case 19:
                return new string[] { "磁碟有寫入保護。", move };
        }
        return new string[] { e.Message, move };
    }

    static Process StartProcess(ProcessStartInfo psi, string shownName)
    {
        try
        {
            return Process.Start(psi);
        }
        catch (Win32Exception e)
        {
            Log.Detail("無法執行 " + psi.FileName + "：錯誤 " + e.NativeErrorCode + "：" + e.Message);
            string reason;
            switch (e.NativeErrorCode)
            {
                case 2:    reason = "檔案不見了"; break;
                case 5:    reason = "存取被拒"; break;
                case 225:  reason = "防毒軟體判定它有病毒而攔下"; break;
                case 1260: reason = "被系統原則封鎖"; break;
                case 4551: reason = "被應用程式控制原則（例如「智慧型應用程式控制」）封鎖"; break;
                default:   reason = e.Message; break;
            }
            throw new LaunchFailure(
                "無法執行 " + shownName + "：" + reason + "（錯誤 " + e.NativeErrorCode + "）。",
                "防毒軟體可能隔離或攔下了它：請到防毒軟體的隔離區還原，並把這個資料夾加入排除清單；"
                    + "或重新解壓縮整個 zip。");
        }
    }

    // Environment.OSVersion 在沒有宣告支援 Windows 10 的 exe 裡會被降成 6.2.9200（Windows 8）；
    // RtlGetVersion 不受相容性設定影響
    static string WindowsVersion()
    {
        try
        {
            var info = new OSVERSIONINFOEX();
            info.dwOSVersionInfoSize = Marshal.SizeOf(typeof(OSVERSIONINFOEX));
            if (RtlGetVersion(ref info) == 0)
                return string.Format(CultureInfo.InvariantCulture, "{0}.{1}.{2}",
                    info.dwMajorVersion, info.dwMinorVersion, info.dwBuildNumber);
        }
        catch (Exception) { }
        return Environment.OSVersion.Version.ToString();
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct OSVERSIONINFOEX
    {
        public int dwOSVersionInfoSize, dwMajorVersion, dwMinorVersion, dwBuildNumber, dwPlatformId;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        public string szCSDVersion;
        public ushort wServicePackMajor, wServicePackMinor, wSuiteMask;
        public byte wProductType, wReserved;
    }

    [DllImport("ntdll.dll")]
    static extern int RtlGetVersion(ref OSVERSIONINFOEX info);

    static string ReadVersion(string backend)
    {
        string version = "";
        try { version = File.ReadAllText(Path.Combine(backend, "VERSION")).Trim(); }
        catch (Exception) { }
        return version == "" ? "dev" : version;
    }

    static int PickPort(int preferred)
    {
        try
        {
            var probe = new TcpListener(IPAddress.Loopback, preferred);
            probe.Start();
            probe.Stop();
            return preferred;
        }
        catch (SocketException)
        {
            var any = new TcpListener(IPAddress.Loopback, 0);
            any.Start();
            int port = ((IPEndPoint)any.LocalEndpoint).Port;
            any.Stop();
            return port;
        }
    }

    static int HealthTimeoutSeconds()
    {
        int seconds;
        string text = Environment.GetEnvironmentVariable("AIT_LAUNCHER_HEALTH_TIMEOUT");
        if (int.TryParse(text, NumberStyles.None, CultureInfo.InvariantCulture, out seconds)
            && seconds > 0)
            return seconds;
        return DefaultHealthTimeoutSeconds;
    }

    enum Health { Ready, Exited, TimedOut }

    static Health WaitForHealth(string url, int timeoutSeconds)
    {
        DateTime deadline = DateTime.UtcNow.AddSeconds(timeoutSeconds);
        while (DateTime.UtcNow < deadline)
        {
            if (_server.HasExited)
                return Health.Exited;
            if (Probe(url))
                return Health.Ready;
            Thread.Sleep(1500);
        }
        return _server.HasExited ? Health.Exited : Health.TimedOut;
    }

    static bool Probe(string url)
    {
        try
        {
            var req = (HttpWebRequest)WebRequest.Create(url);
            req.Timeout = 2000;
            req.Proxy = null;
            using (var resp = (HttpWebResponse)req.GetResponse())
                return (int)resp.StatusCode == 200;
        }
        catch (WebException) { return false; }
    }

    [StructLayout(LayoutKind.Sequential)]
    struct IO_COUNTERS
    {
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
        public long PerProcessUserTimeLimit, PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit, JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed, PeakJobMemoryUsed;
    }

    const int JobObjectExtendedLimitInformation = 9;
    const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr CreateJobObject(IntPtr attrs, string name);

    [DllImport("kernel32.dll")]
    static extern bool SetInformationJobObject(
        IntPtr job, int infoClass, ref JOBOBJECT_EXTENDED_LIMIT_INFORMATION info, uint size);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    static IntPtr CreateKillOnCloseJob()
    {
        try
        {
            IntPtr job = CreateJobObject(IntPtr.Zero, null);
            if (job == IntPtr.Zero)
                return IntPtr.Zero;
            var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            SetInformationJobObject(
                job, JobObjectExtendedLimitInformation, ref info,
                (uint)Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION)));
            return job;
        }
        catch (Exception)
        {
            return IntPtr.Zero;
        }
    }
}

class LaunchFailure : Exception
{
    public readonly string[] Lines;
    public int ExitCode = 1;

    public LaunchFailure(params string[] lines) : base(string.Join(" ", lines))
    {
        Lines = lines;
    }
}

static class Log
{
    const string Prefix = "launcher-";
    const string Suffix = ".log";
    const int KeepDays = 7;

    static readonly List<string> _pending = new List<string>();
    static readonly string _source = "[launcher " + Process.GetCurrentProcess().Id + "]";
    static Regex _home = HomePattern(HomeFolder());
    static Regex _user = UserPattern(UserName());

    public static string Folder;
    public static string Problem;

    public static void Start(string folder)
    {
        try
        {
            Directory.CreateDirectory(folder);
            Folder = folder;
            RemoveExpired(folder, DateTime.Now.Date);
        }
        catch (Exception e)
        {
            Folder = null;
            Problem = "無法建立 " + folder + "：" + e.Message;
            _pending.Clear();
            Console.Error.WriteLine("注意：日誌檔寫不進去，只顯示在這個視窗。" + Problem);
            return;
        }
        foreach (string line in _pending)
            Append(line);
        _pending.Clear();
        Detail("日誌檔寫在 " + folder);
    }

    public static void Info(string message)
    {
        Console.WriteLine(message);
        Write("INFO", message);
    }

    public static void Error(string message)
    {
        Console.Error.WriteLine(message);
        Write("ERROR", message);
    }

    public static void Detail(string message)
    {
        Write("INFO", message);
    }

    static void Write(string level, string message)
    {
        string line = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture)
            + " - " + level + " - " + _source + " - " + Deidentify(message);
        if (Folder == null)
        {
            if (Problem == null)
                _pending.Add(line);
            return;
        }
        Append(line);
    }

    static void Append(string line)
    {
        string path = Path.Combine(Folder,
            Prefix + DateTime.Now.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture) + Suffix);
        try
        {
            using (var stream = new FileStream(path, FileMode.Append, FileAccess.Write,
                                               FileShare.ReadWrite | FileShare.Delete))
            using (var writer = new StreamWriter(stream, new UTF8Encoding(false)))
                writer.WriteLine(line);
        }
        catch (Exception) { }
    }

    static void RemoveExpired(string folder, DateTime today)
    {
        DateTime oldestKept = today.AddDays(-(KeepDays - 1));
        foreach (string path in Directory.GetFiles(folder, Prefix + "*" + Suffix))
        {
            string name = Path.GetFileName(path);
            string day = name.Substring(Prefix.Length, name.Length - Prefix.Length - Suffix.Length);
            DateTime date;
            if (!DateTime.TryParseExact(day, "yyyy-MM-dd", CultureInfo.InvariantCulture,
                                        DateTimeStyles.None, out date))
                continue;
            if (date < oldestKept)
            {
                try { File.Delete(path); }
                catch (Exception) { }
            }
        }
    }

    public static string Deidentify(string text)
    {
        if (_home != null)
            text = _home.Replace(text, "~");
        if (_user != null)
            text = _user.Replace(text, "%USERNAME%");
        return text;
    }

    static string HomeFolder()
    {
        string home = Environment.GetEnvironmentVariable("USERPROFILE");
        if (string.IsNullOrEmpty(home))
            home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        return home;
    }

    static string UserName()
    {
        string name = Environment.GetEnvironmentVariable("USERNAME");
        if (string.IsNullOrEmpty(name))
            name = Environment.UserName;
        return name;
    }

    static Regex HomePattern(string home)
    {
        if (string.IsNullOrEmpty(home))
            return null;
        var parts = new List<string>();
        foreach (string part in Regex.Split(home, @"[\\/]"))
            if (part.Length > 0)
                parts.Add(Regex.Escape(part));
        bool rooted = home[0] == '/' || home[0] == '\\';
        if (parts.Count == 0 || (parts.Count == 1 && !rooted))
            return null;
        const string separator = @"[\\/]+";
        return new Regex(@"(?<![\w.\-])" + (rooted ? separator : "")
                             + string.Join(separator, parts.ToArray()) + NameEnd,
                         RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
    }

    const string NameEnd = @"(?![\w\-]|\.[\w\-])";

    static Regex UserPattern(string user)
    {
        if (string.IsNullOrEmpty(user))
            return null;
        return new Regex(@"(?<=[\\/])" + Regex.Escape(user) + NameEnd,
                         RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
    }
}
