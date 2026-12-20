using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Web.Script.Serialization;
using System.Windows.Forms;

[assembly: AssemblyTitle("Star Studio Setup")]
[assembly: AssemblyDescription("Star Studio Photoshop plugin installer")]
class Setup {
    const string Id = "local.astro.starlayers";
    static readonly string Uxp = Path.Combine(Environment.GetFolderPath(
        Environment.SpecialFolder.ApplicationData), "Adobe", "UXP");

    static string Hash(Stream input) {
        using (input)
        using (var digest = SHA256.Create()) return Convert.ToBase64String(digest.ComputeHash(input));
    }

    static void Extract(ZipArchive zip, string root) {
        Directory.CreateDirectory(root);
        foreach (var entry in zip.Entries) {
            string path = Path.GetFullPath(Path.Combine(root, entry.FullName));
            if (!path.StartsWith(root + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                throw new IOException("Invalid package path.");
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            for (var parent = Directory.GetParent(path); parent != null; parent = parent.Parent) {
                if ((parent.Attributes & FileAttributes.ReparsePoint) != 0)
                    throw new IOException("安装目录包含链接，请改用 ZIP 解压到独立目录。");
                if (parent.FullName.Equals(root, StringComparison.OrdinalIgnoreCase)) break;
            }
            // Retry an interrupted install without replacing a user's modified files.
            if (!File.Exists(path)) entry.ExtractToFile(path, false);
            else if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0 ||
                     Hash(entry.Open()) != Hash(File.OpenRead(path)))
                throw new IOException("安装目录中已有不同的文件，未覆盖。\n" + path);
        }
    }

    static void Run(string root, string exe, string args, string log) {
        using (var process = Process.Start(new ProcessStartInfo {
            FileName = exe, Arguments = args, WorkingDirectory = root,
            UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true
        })) {
            var output = process.StandardOutput.ReadToEndAsync();
            var error = process.StandardError.ReadToEndAsync();
            process.WaitForExit();
            var path = Path.Combine(root, "artifacts", log);
            File.WriteAllText(path, output.Result + error.Result);
            if (process.ExitCode != 0)
                throw new IOException("安装未完成 (" + process.ExitCode + ")。请查看日志\n" + path);
        }
    }

    static bool Matches(string root, string installed) {
        foreach (string file in Directory.GetFiles(Path.Combine(root, "plugin"))) {
            var target = Path.Combine(installed, Path.GetFileName(file));
            if (!File.Exists(target) || Hash(File.OpenRead(target)) != Hash(File.OpenRead(file))) return false;
        }
        return true;
    }

    static void Install(string root, string version, string upia) {
        Directory.CreateDirectory(Path.Combine(root, "artifacts"));
        Run(root, Path.Combine(root, "runtime", "StarStudioBridge.exe"), "--prepare", "prepare.log");
        var installed = Path.Combine(Uxp, "Plugins", "External", Id + "_" + version);
        if (Matches(root, installed)) return;
        if (Directory.Exists(installed))
            throw new IOException("检测到同版面板指向其他目录。请先核对原安装和设置，未卸载任何面板。");
        var settings = new Dictionary<string, byte[]>();
        var storage = Path.Combine(Uxp, "PluginsStorage", "PHSP");
        if (Directory.Exists(storage)) foreach (var host in Directory.GetDirectories(storage)) {
            string path = Path.Combine(host, "External", Id, "PluginData", "model-settings.json");
            if (File.Exists(path)) settings[path] = File.ReadAllBytes(path);
        }
        try {
            Run(root, upia, "/install \"" + Path.Combine(root, "StarStudio.ccx") + "\"", "install.log");
        } finally {
            foreach (var pair in settings) if (!File.Exists(pair.Key)) {
                Directory.CreateDirectory(Path.GetDirectoryName(pair.Key));
                File.WriteAllBytes(pair.Key, pair.Value);
            }
        }
        if (!Matches(root, installed))
            throw new IOException("未能确认 Adobe 安装的面板与本包一致。请查看安装目录中的使用说明.md。\n" + root);
    }

    [STAThread]
    static int Main(string[] args) {
        bool extract = args.Length == 2 && args[0] == "--extract-only";
        bool quiet = args.Length == 1 && args[0] == "--quiet";
        if (args.Length > 0 && !extract && !quiet) return 2;
        try {
            string version, root;
            string upia = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonProgramFiles),
                "Adobe", "Adobe Desktop Common", "RemoteComponents", "UPI", "UnifiedPluginInstallerAgent", "UnifiedPluginInstallerAgent.exe");
            using (Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
            using (ZipArchive zip = new ZipArchive(payload, ZipArchiveMode.Read)) {
                using (var reader = new StreamReader(zip.GetEntry("plugin/manifest.json").Open())) {
                    var meta = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(reader.ReadToEnd());
                    version = new Version((string)meta["version"]).ToString(3);
                    if ((string)meta["id"] != Id || version != (string)meta["version"]) throw new IOException("Invalid panel.");
                }
                root = extract ? Path.GetFullPath(args[1]) : Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "StarStudio", version);
                if (extract && Directory.Exists(root)) throw new IOException("Extraction target must not exist.");
                if (!extract) {
                    if (!File.Exists(upia)) throw new IOException("请先安装 Creative Cloud 桌面应用并至少启动一次 Photoshop。");
                    if (Process.GetProcessesByName("Photoshop").Length != 0)
                        throw new IOException("请先保存工程并退出 Photoshop，再重新运行安装程序。");
                    if (!quiet && MessageBox.Show("安装 Star Studio " + version + "，升级同名日用面板。\n" + root +
                        "\n\n本包未签名，StarNet 需另行获取。确认继续？", "Star Studio",
                        MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return 2;
                }
                Extract(zip, root);
            }
            if (extract) return 0;
            Install(root, version, upia);
            if (!quiet) MessageBox.Show("安装完成。请打开 Photoshop → 增效工具 → Star Studio。\n连接后应显示「面板与后台 " +
                version + "」。\n\n" + root, "Star Studio", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 0;
        } catch (Exception e) {
            if (quiet || extract) Console.Error.WriteLine(e.Message);
            else MessageBox.Show(e.Message, "Star Studio", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
