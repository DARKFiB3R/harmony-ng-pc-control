// Per-user Windows installer. The release job fills in the version and ZIP digest.
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Security.Cryptography;
using Microsoft.Win32;

static class Installer
{
    const string Version = "@@VERSION@@";
    const string ExpectedHash = "@@SHA256@@";
    const string Repo = "DARKFiB3R/harmony-ng-pc-control";
    static readonly string Local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
    static readonly string Destination = Path.Combine(Local, @"Programs\ng-pc");

    static int Main(string[] args)
    {
        bool unattended = Array.Exists(args, a => a.Equals("-Yes", StringComparison.OrdinalIgnoreCase));
        try
        {
            if (ExpectedHash.Length != 64) throw new InvalidOperationException("Download the Windows installer from Releases.");
            Console.WriteLine("ng-pc " + Version + " setup");
            Console.WriteLine("Close ng-pc before updating. Setup will:");
            Console.WriteLine("  - Download and verify the release ZIP from GitHub.");
            Console.WriteLine("  - Install Python 3.13 and WebView2 with winget if missing.");
            Console.WriteLine("  - Install to " + Destination + " and add a Start menu shortcut.");
            Console.WriteLine("Your settings, sign-ins and backups are kept.");
            if (!unattended)
            {
                Console.Write("Press Enter to install, or type N and Enter to cancel: ");
                string answer = Console.ReadLine();
                if (answer == null || answer.Trim().Length != 0) return 0;
            }
            Install();
            Console.WriteLine("Done. Open ng-pc from the Start menu.");
            return 0;
        }
        catch (Exception e)
        {
            Console.Error.WriteLine("Installation failed: " + e.Message);
            return 1;
        }
        finally
        {
            if (!unattended && !Console.IsInputRedirected)
            {
                Console.Write("Press Enter to close.");
                Console.ReadLine();
            }
        }
    }

    static void Install()
    {
        string temp = Directory.CreateDirectory(Path.Combine(Path.GetTempPath(), "ng-pc-" + Guid.NewGuid())).FullName;
        try
        {
            string name = "ng-pc-" + Version + ".zip";
            string zip = Path.Combine(temp, name);
            string url = "https://github.com/" + Repo + "/releases/download/" + Version + "/" + name;
            string localZip = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, name);
            if (File.Exists(localZip))
            {
                Console.WriteLine("Checking " + name + " beside the installer.");
                File.Copy(localZip, zip);
            }
            else
            {
                Console.WriteLine("Downloading " + name);
                string curl = Path.Combine(Environment.SystemDirectory, "curl.exe");
                if (!File.Exists(curl) || Run(curl, "-q --fail --silent --show-error --location --proto =https --retry 2 --output \"" + zip + "\" " + url) != 0)
                {
                    ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
                    using (var client = new WebClient())
                    {
                        client.Headers[HttpRequestHeader.UserAgent] = "ng-pc-installer/" + Version;
                        client.DownloadFile(url, zip);
                    }
                }
            }
            using (var sha = SHA256.Create())
            using (var input = File.OpenRead(zip))
            {
                var digest = BitConverter.ToString(sha.ComputeHash(input)).Replace("-", "");
                if (!digest.Equals(ExpectedHash, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("ZIP SHA-256 mismatch. Download the installer again from Releases.");
            }
            Console.WriteLine("ZIP SHA-256 verified.");
            ZipFile.ExtractToDirectory(zip, temp);
            string source = Path.Combine(temp, "ng-pc");
            string python = FindPython();
            if (python == null)
            {
                Winget("Python.Python.3.13", " --scope user");
                python = FindPython();
                if (python == null) throw new Exception("Install Python 3.13 from python.org and try again.");
            }
            if (!HasWebView() && !Winget("Microsoft.EdgeWebView2Runtime", ""))
                Console.WriteLine("WebView2 unavailable. ng-pc will try an Edge app window.");

            Console.WriteLine("Installing to " + Destination);
            foreach (string file in Directory.EnumerateFiles(source, "*", SearchOption.AllDirectories))
            {
                string dest = Path.Combine(Destination, file.Substring(source.Length + 1));
                Directory.CreateDirectory(Path.GetDirectoryName(dest));
                File.Copy(file, dest, true);
            }
            if (Run(python, "\"" + Path.Combine(Destination, "pc_control.py") + "\" --make-shortcut") != 0)
                throw new Exception("Could not create the Start menu shortcut.");
        }
        finally
        {
            try { Directory.Delete(temp, true); }
            catch (IOException) { Console.WriteLine("Could not clean up " + temp); }
        }
    }

    static int Run(string exe, string arguments)
    {
        using (var child = Process.Start(new ProcessStartInfo(exe, arguments) { UseShellExecute = false }))
        {
            child.WaitForExit();
            return child.ExitCode;
        }
    }

    static bool Winget(string package, string scope)
    {
        string winget = Path.Combine(Local, @"Microsoft\WindowsApps\winget.exe");
        if (!File.Exists(winget)) throw new Exception("Install App Installer from the Microsoft Store and try again.");
        Console.WriteLine("Installing " + package);
        return Run(winget, "install --id " + package + " --exact --source winget --silent" + scope +
                   " --accept-package-agreements --accept-source-agreements") == 0;
    }

    static bool HasWebView()
    {
        const string client = @"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}";
        foreach (var root in new[] { @"HKEY_LOCAL_MACHINE\SOFTWARE\WOW6432Node\",
                                     @"HKEY_LOCAL_MACHINE\SOFTWARE\", @"HKEY_CURRENT_USER\SOFTWARE\" })
        {
            var version = Registry.GetValue(root + client, "pv", null) as string;
            if (!String.IsNullOrEmpty(version) && Char.IsDigit(version[0])) return true;
        }
        return false;
    }

    static string FindPython()
    {
        // Consult the per-user and system registrations and PATH, including installs without py.exe.
        const string key = @"\SOFTWARE\Python\PythonCore\3.13\InstallPath";
        var candidates = new System.Collections.Generic.List<string>();
        foreach (var hive in new[] { "HKEY_CURRENT_USER", "HKEY_LOCAL_MACHINE" })
        {
            var path = Registry.GetValue(hive + key, "", null) as string;
            if (!String.IsNullOrEmpty(path)) candidates.Add(Path.Combine(path, "python.exe"));
        }
        candidates.Add(Path.Combine(Local, @"Programs\Python\Python313\python.exe"));
        foreach (var dir in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
        {
            var path = dir.Trim().Trim('"');
            if (Path.IsPathRooted(path) && !path.EndsWith(@"\Microsoft\WindowsApps", StringComparison.OrdinalIgnoreCase))
                candidates.Add(Path.Combine(path, "python.exe"));
        }
        foreach (string exe in candidates)
        {
            if (!File.Exists(exe)) continue;
            var version = FileVersionInfo.GetVersionInfo(exe);
            if (version.ProductMajorPart != 3 || version.ProductMinorPart != 13) continue;
            // Windows' built-in Authenticode check, before running the selected interpreter.
            string shell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            var check = new ProcessStartInfo(shell, "-NoProfile -NonInteractive -Command \""
                + "$ErrorActionPreference='Stop'; $s=Get-AuthenticodeSignature -LiteralPath $env:PCC_PYTHON; "
                + "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'Python Software Foundation') { exit 1 }\"")
                { UseShellExecute = false };
            check.EnvironmentVariables["PCC_PYTHON"] = exe;
            // Resolve the Windows signature cmdlet from Windows PowerShell even when launched from pwsh.
            check.EnvironmentVariables["PSModulePath"] = Path.Combine(Path.GetDirectoryName(shell), "Modules");
            using (var p = Process.Start(check))
            {
                p.WaitForExit();
                if (p.ExitCode != 0) throw new Exception("Could not verify the Python Software Foundation signature on " + exe);
            }
            Console.WriteLine("Verified Python 3.13: " + exe);
            return exe;
        }
        return null;
    }
}
