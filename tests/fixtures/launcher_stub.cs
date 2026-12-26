// 用內建 csc 編譯，只能用 C# 5 語法。
// 輸出只用 ASCII，不受主控台碼頁影響。

using System;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Threading;

static class LauncherStub
{
    const int MaxSeconds = 60;

    static int Main(string[] args)
    {
        string exe = Assembly.GetExecutingAssembly().Location;
        string name = Path.GetFileNameWithoutExtension(exe).ToLowerInvariant();
        string root = Path.GetDirectoryName(Path.GetDirectoryName(exe));
        File.AppendAllText(Path.Combine(root, "stub-calls.txt"),
            name + " " + System.Diagnostics.Process.GetCurrentProcess().Id + " "
                + string.Join(" ", args) + Environment.NewLine);

        if (name == "python" && args.Length >= 2
            && args[args.Length - 2].EndsWith("prefetch_wheels.py", StringComparison.OrdinalIgnoreCase))
        {
            int code = ParseInt(Environment.GetEnvironmentVariable("LAUNCHER_STUB_PREFETCH_EXIT"), 0);
            string folder = args[args.Length - 1];
            Directory.CreateDirectory(folder);
            File.WriteAllText(Path.Combine(folder, code == 0 ? "torch-stub.whl" : "torch-stub.whl.part"), "stub");
            Console.Error.WriteLine("stub prefetch: exit " + code);
            return code;
        }

        if (name == "uv" && args.Length >= 2 && args[0] == "cache" && args[1] == "clean")
        {
            File.WriteAllText(Path.Combine(root, "stub-clean-saw-sentinel.txt"),
                File.Exists(Path.Combine(root, "runtime", ".provisioned")) ? "yes" : "no");
            int code = ParseInt(Environment.GetEnvironmentVariable("LAUNCHER_STUB_UV_CLEAN_EXIT"), 0);
            string cache = ArgAfter(args, "--cache-dir");
            if (code == 0 && cache != null && Directory.Exists(cache))
                Directory.Delete(cache, true);
            Console.Error.WriteLine("stub uv cache clean: exit " + code);
            return code;
        }

        if (name == "uv")
        {
            string cache = ArgAfter(args, "--cache-dir");
            if (cache != null)
            {
                string archive = Path.Combine(cache, "archive-v0");
                Directory.CreateDirectory(archive);
                File.WriteAllText(Path.Combine(archive, "torch-stub.py"), "stub");
            }
            string from = Environment.GetEnvironmentVariable("LAUNCHER_STUB_UV_COPY_FROM");
            string to = Environment.GetEnvironmentVariable("LAUNCHER_STUB_UV_COPY_TO");
            if (!string.IsNullOrEmpty(from) && !string.IsNullOrEmpty(to))
                foreach (string file in Directory.GetFiles(from))
                    File.Copy(file, Path.Combine(to, Path.GetFileName(file)), true);
            int code = ParseInt(Environment.GetEnvironmentVariable("LAUNCHER_STUB_UV_EXIT"), 0);
            Console.Error.WriteLine("stub uv: exit " + code);
            return code;
        }

        string mode = Environment.GetEnvironmentVariable("LAUNCHER_STUB_SERVER") ?? "serve";
        if (mode.StartsWith("exit:"))
        {
            Console.Error.WriteLine("stub server: failed to start");
            return ParseInt(mode.Substring(5), 1);
        }
        if (mode == "hang")
        {
            Thread.Sleep(MaxSeconds * 1000);
            return 99;
        }
        int exitAfterServing = -1;
        if (mode.StartsWith("serve-then-exit:"))
            exitAfterServing = ParseInt(mode.Substring("serve-then-exit:".Length), 1);
        return Serve(Port(args), exitAfterServing);
    }

    static int Serve(int port, int exitAfterServing)
    {
        var listener = new TcpListener(IPAddress.Loopback, port);
        listener.Start();
        Console.WriteLine("stub server: listening on " + port);
        DateTime deadline = DateTime.UtcNow.AddSeconds(MaxSeconds);
        while (DateTime.UtcNow < deadline)
        {
            if (!listener.Pending())
            {
                Thread.Sleep(20);
                continue;
            }
            using (TcpClient client = listener.AcceptTcpClient())
            {
                NetworkStream stream = client.GetStream();
                ReadRequest(stream);
                byte[] body = Encoding.ASCII.GetBytes("{\"status\":\"ok\"}");
                byte[] head = Encoding.ASCII.GetBytes(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                    + body.Length + "\r\nConnection: close\r\n\r\n");
                stream.Write(head, 0, head.Length);
                stream.Write(body, 0, body.Length);
                stream.Flush();
            }
            if (exitAfterServing >= 0)
            {
                Thread.Sleep(500);
                Console.Error.WriteLine("stub server: crashed");
                return exitAfterServing;
            }
        }
        return 98;
    }

    static string ArgAfter(string[] args, string name)
    {
        for (int i = 0; i + 1 < args.Length; i++)
            if (args[i] == name)
                return args[i + 1];
        return null;
    }

    static void ReadRequest(NetworkStream stream)
    {
        var text = new StringBuilder();
        var buffer = new byte[1024];
        while (text.ToString().IndexOf("\r\n\r\n", StringComparison.Ordinal) < 0)
        {
            int read = stream.Read(buffer, 0, buffer.Length);
            if (read <= 0)
                return;
            text.Append(Encoding.ASCII.GetString(buffer, 0, read));
        }
    }

    static int Port(string[] args)
    {
        for (int i = 0; i + 1 < args.Length; i++)
            if (args[i] == "--port")
                return int.Parse(args[i + 1]);
        throw new ArgumentException("no --port");
    }

    static int ParseInt(string text, int fallback)
    {
        int value;
        return int.TryParse(text, out value) ? value : fallback;
    }
}
