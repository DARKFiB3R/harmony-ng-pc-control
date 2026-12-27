// ng-pc's window. It shows PC Control's page (served by pc_control.py on 127.0.0.1)
// and, inside the GitHub tab's pane, GitHub itself: a second WebView2 view that is part of
// this window, placed over the pane. GitHub runs there as an ordinary top-level page, exactly
// as in an Edge tab, so nothing about GitHub is changed or worked around.
//
// The page tells this window where the pane is and what to open (window.chrome.webview
// messages); this window tells the page what GitHub is showing. A link to a site other than
// GitHub, clicked in the pane, is handed to the page, which asks before opening it in your
// normal browser. Sign-in redirects (Google, Apple, company single sign-on) aren't clicks,
// so they go through as in any browser.
//
//   PCControlHost.exe --url http://127.0.0.1:8950/?t=... --data <folder for the views' data>

using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace PCControlHost
{
    static class Program
    {
        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        static extern int SetCurrentProcessExplicitAppUserModelID(string appId);

        public const string AppId = "DARKFiB3R.ngpc";

        [STAThread]
        static void Main(string[] args)
        {
            string url = null, data = null;
            for (int i = 0; i + 1 < args.Length; i++)
            {
                if (args[i] == "--url") url = args[++i];
                else if (args[i] == "--data") data = args[++i];
            }
            if (url == null || !url.StartsWith("http://127.0.0.1:"))
            {
                MessageBox.Show("Start ng-pc with ng-pc.cmd (or its Start menu shortcut).", "ng-pc");
                return;
            }
            data = data ?? Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", "..", ".webview");
            SetCurrentProcessExplicitAppUserModelID(AppId);   // its own taskbar button and icon
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm(url, Path.GetFullPath(data)));
        }
    }

    sealed class MainForm : Form
    {
        const string Title = "ng\u00b7pc";     // shown in the title bar (the dot written as an escape)
        readonly string startUrl, dataFolder, origin;
        readonly WebView2 ui = new WebView2 { Dock = DockStyle.Fill };
        readonly WebView2 gh = new WebView2 { Visible = false };
        bool paneWanted;                 // the page wants GitHub showing (pane open and visible)

        public MainForm(string url, string data)
        {
            startUrl = url;
            dataFolder = data;
            origin = new Uri(url).GetLeftPart(UriPartial.Authority);
            Text = Title;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
            BackColor = Color.FromArgb(0x12, 0x14, 0x19);
            ui.DefaultBackgroundColor = BackColor;
            gh.DefaultBackgroundColor = Color.FromArgb(0x0d, 0x11, 0x17);
            Controls.Add(gh);
            Controls.Add(ui);
            gh.BringToFront();
            PlaceOnScreen();
            FormClosed += (s, e) => floating?.Dispose();
            Load += async (s, e) => await Start();
        }

        [DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            int dark = 1;                                      // a dark title bar, like the page
            DwmSetWindowAttribute(Handle, 20, ref dark, 4);    // DWMWA_USE_IMMERSIVE_DARK_MODE
        }

        // The same size as the Edge app window it replaces (1070 x 1376 at 100 % scaling), never
        // taller or wider than the screen's work area.
        void PlaceOnScreen()
        {
            StartPosition = FormStartPosition.Manual;
            var wa = Screen.PrimaryScreen.WorkingArea;
            float scale;
            using (var g = Graphics.FromHwnd(IntPtr.Zero)) scale = g.DpiX / 96f;
            int w = Math.Min((int)(1070 * scale), wa.Width), h = Math.Min((int)(1376 * scale), wa.Height);
            Bounds = new Rectangle(wa.X + Math.Min((int)(40 * scale), Math.Max(0, wa.Width - w)), wa.Y, w, h);
        }

        async System.Threading.Tasks.Task Start()
        {
            var env = await CoreWebView2Environment.CreateAsync(null, dataFolder, new CoreWebView2EnvironmentOptions());
            await ui.EnsureCoreWebView2Async(env);
            await gh.EnsureCoreWebView2Async(env);

            var u = ui.CoreWebView2;
            u.Settings.IsStatusBarEnabled = false;
            u.Settings.IsPasswordAutosaveEnabled = false;
            u.Settings.IsGeneralAutofillEnabled = false;
            u.DocumentTitleChanged += (s, e) => Text = string.IsNullOrEmpty(u.DocumentTitle) ? Title : u.DocumentTitle;
            u.WebMessageReceived += FromPage;
            u.NavigationStarting += (s, e) =>
            {
                // The app's own page only; anything else goes to your browser.
                if (!e.Uri.StartsWith(origin + "/")) { e.Cancel = true; OpenInBrowser(e.Uri); }
            };
            u.NewWindowRequested += (s, e) =>
            {
                e.Handled = true;
                if (IsGitHub(e.Uri)) OpenGitHub(e.Uri); else OpenInBrowser(e.Uri);
            };

            var g = gh.CoreWebView2;
            g.Settings.IsPasswordAutosaveEnabled = false;   // the view doesn't keep your GitHub password
            g.Settings.IsGeneralAutofillEnabled = false;
            g.Settings.IsStatusBarEnabled = true;           // link addresses on hover, as in a browser
            g.NavigationStarting += (s, e) =>
            {
                // A link you click to another site: ask the page (it offers your browser).
                if (e.IsUserInitiated && !e.IsRedirected && !IsGitHub(e.Uri) && !e.Uri.StartsWith("about:"))
                {
                    e.Cancel = true;
                    ToPage("{\"type\":\"askExternal\",\"url\":" + Json(e.Uri) + "}");
                }
            };
            g.NewWindowRequested += (s, e) =>
            {
                // Links that would open a new window open in the pane (GitHub) or are offered to your browser.
                e.Handled = true;
                if (IsGitHub(e.Uri)) g.Navigate(e.Uri);
                else ToPage("{\"type\":\"askExternal\",\"url\":" + Json(e.Uri) + "}");
            };
            g.SourceChanged += (s, e) => TellPage();
            g.NavigationCompleted += async (s, e) =>
            {
                // Who is signed in: GitHub's own <meta name="user-login"> (empty when signed out).
                try
                {
                    string r = await g.ExecuteScriptAsync("(document.querySelector('meta[name=\"user-login\"]') || {}).content || ''");
                    if (r != null && r.Length >= 2 && r != "\"\"")
                        ToPage("{\"type\":\"ghLogin\",\"login\":" + r + "}");
                }
                catch { }
            };
            g.DocumentTitleChanged += (s, e) => TellPage();
            g.HistoryChanged += (s, e) => TellPage();
            g.ProcessFailed += (s, e) => ToPage("{\"type\":\"ghFailed\",\"kind\":" + Json(e.ProcessFailedKind.ToString()) + "}");

            u.Navigate(startUrl);
        }

        static bool IsGitHub(string uri)
        {
            if (!Uri.TryCreate(uri, UriKind.Absolute, out var x) || x.Scheme != "https") return false;
            string h = x.Host.ToLowerInvariant();
            return h == "github.com" || h.EndsWith(".github.com") || h == "githubusercontent.com" || h.EndsWith(".githubusercontent.com");
        }

        void OpenGitHub(string uri)
        {
            if (!IsGitHub(uri)) return;
            gh.CoreWebView2?.Navigate(uri);
            if (floating != null) ShowGitHubWindow();
        }

        static void OpenInBrowser(string uri)
        {
            if (Uri.TryCreate(uri, UriKind.Absolute, out var x) && (x.Scheme == "https" || x.Scheme == "http"))
                Process.Start(new ProcessStartInfo(x.AbsoluteUri) { UseShellExecute = true });
        }

        void TellPage()
        {
            var g = gh.CoreWebView2;
            if (g == null) return;
            if (floating != null && !floating.IsDisposed) backButton.Enabled = g.CanGoBack;
            ToPage("{\"type\":\"gh\",\"url\":" + Json(g.Source) + ",\"title\":" + Json(g.DocumentTitle) +
                   ",\"canGoBack\":" + (g.CanGoBack ? "true" : "false") + "}");
        }

        void ToPage(string json) { try { ui.CoreWebView2?.PostWebMessageAsJson(json); } catch { } }

        // Messages from PC Control's page.
        void FromPage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            if (!e.Source.StartsWith(origin + "/")) return;      // only the app's own page
            string json = e.WebMessageAsJson;
            switch (Field(json, "type"))
            {
                case "hello":
                    ToPage("{\"type\":\"host\",\"version\":\"1.0\",\"pickShotsFolder\":true,\"paneModes\":true}");
                    if (floating != null) ReportPosition("float");
                    else if (docked) ReportPosition("right");
                    TellPage();
                    ReportWidth();
                    break;
                case "toggleWide":
                    BeginInvoke(new Action(() => ToggleWidth(ui.ZoomFactor * DeviceDpi / 96.0)));
                    break;
                case "position":
                    string mode = Field(json, "mode");
                    double scale = Num(json, "dpr");
                    BeginInvoke(new Action(() => PositionGitHub(mode, scale)));
                    break;
                case "pane":      // where the pane is, in the page's CSS pixels
                    paneWanted = Field(json, "visible") == "true";
                    PlacePane(Num(json, "x"), Num(json, "y"), Num(json, "w"), Num(json, "h"), Num(json, "dpr"));
                    break;
                case "pickShotsFolder":
                    // Open the modal picker after returning from the WebView message callback.
                    BeginInvoke(new Action(() => PickShotsFolder(Field(json, "folder"))));
                    break;
                case "open": OpenGitHub(Field(json, "url")); break;
                case "back": if (gh.CoreWebView2?.CanGoBack == true) gh.CoreWebView2.GoBack(); break;
                case "reload": gh.CoreWebView2?.Reload(); break;
                case "close": gh.CoreWebView2?.Navigate("about:blank"); break;
                case "external": OpenInBrowser(Field(json, "url")); break;
            }
        }

        Form floating;
        Button backButton;
        bool docked, wide;
        Rectangle compactBounds, beforeDock;

        void ReportWidth()
        {
            ToPage("{\"type\":\"width\",\"wide\":" + (wide ? "true" : "false") + "}");
        }

        void ReportPosition(string mode)
        {
            ToPage("{\"type\":\"position\",\"mode\":" + Json(mode) + "}");
        }

        Rectangle WithWidth(Rectangle bounds, int width)
        {
            var area = Screen.FromRectangle(bounds).WorkingArea;
            width = Math.Min(width, area.Width);
            int left = Math.Max(area.Left, Math.Min(bounds.Left, area.Right - width));
            return new Rectangle(left, bounds.Top, width, bounds.Height);
        }

        // Docking borrows room for the pane without changing the chosen console size.
        void SetDocked(bool right, double scale)
        {
            if (right == docked) return;
            docked = right;
            if (right)
            {
                beforeDock = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
                if (WindowState == FormWindowState.Normal)
                    Bounds = WithWidth(beforeDock, beforeDock.Width + (int)Math.Ceiling(650 * scale));
            }
            else if (!beforeDock.IsEmpty)
            {
                if (WindowState != FormWindowState.Normal) WindowState = FormWindowState.Normal;
                Bounds = beforeDock;
            }
        }

        void ToggleWidth(double scale)
        {
            if (WindowState != FormWindowState.Normal) WindowState = FormWindowState.Normal;
            bool restoreDock = docked;
            if (restoreDock) SetDocked(false, scale);
            if (!wide)
            {
                compactBounds = Bounds;
                Bounds = WithWidth(Bounds, Math.Max(Width, (int)Math.Ceiling(1640 * scale)));
            }
            else Bounds = compactBounds;
            wide = !wide;
            if (restoreDock) SetDocked(true, scale);
            ReportWidth();
        }

        void ShowGitHubWindow()
        {
            if (floating.WindowState == FormWindowState.Minimized) floating.WindowState = FormWindowState.Normal;
            floating.Activate();
        }

        void PositionGitHub(string mode, double dpr)
        {
            if (IsDisposed || Disposing) return;
            double scale = dpr > 0 && dpr <= 8 ? dpr : DeviceDpi / 96.0;
            if (mode == "float" && floating != null)
            {
                ShowGitHubWindow();
                return;
            }
            if (mode != "tab" && mode != "right" && mode != "float") return;
            gh.Visible = false;
            if (floating != null)
            {
                // Move the existing control out before disposing its temporary parent.
                var previous = floating;
                floating = null;
                gh.Dock = DockStyle.None;
                Controls.Add(gh);
                gh.BringToFront();
                previous.Dispose();
                Activate();
            }
            SetDocked(mode == "right", scale);
            if (mode == "float") FloatGitHub(scale);
            ReportPosition(mode);
        }

        void FloatGitHub(double scale)
        {
            var area = Screen.FromControl(this).WorkingArea;
            int width = Math.Min((int)(760 * scale), area.Width);
            int x = Math.Max(area.Left, Math.Min(Right + 8, area.Right - width));
            var window = new Form {
                Text = "GitHub  ·  " + Title, Icon = Icon, BackColor = BackColor,
                StartPosition = FormStartPosition.Manual,
                MinimumSize = new Size(460, 280),
                Bounds = new Rectangle(x, Math.Max(area.Top, Math.Min(Top, area.Bottom - Height)),
                                       width, Math.Min(Height, area.Height))
            };
            window.HandleCreated += (s, e) => {
                int dark = 1;
                DwmSetWindowAttribute(window.Handle, 20, ref dark, 4);
            };
            window.FormClosing += (s, e) => {
                if (e.CloseReason != CloseReason.UserClosing || floating != window) return;
                e.Cancel = true;
                BeginInvoke(new Action(() => {
                    if (floating == window) PositionGitHub("tab", 0);
                }));
            };
            var bar = new FlowLayoutPanel {
                Dock = DockStyle.Top, AutoSize = true, BackColor = BackColor, Padding = new Padding(4)
            };
            Button ActionButton(string label, Action action)
            {
                var button = new Button {
                    Text = label, AutoSize = true, FlatStyle = FlatStyle.Flat,
                    BackColor = Color.FromArgb(38, 42, 52), ForeColor = Color.White
                };
                button.FlatAppearance.BorderColor = Color.FromArgb(57, 62, 75);
                button.Click += (s, e) => action();
                bar.Controls.Add(button);
                return button;
            }
            backButton = ActionButton("‹ Back", () => {
                if (gh.CoreWebView2.CanGoBack) gh.CoreWebView2.GoBack();
            });
            backButton.Enabled = gh.CoreWebView2.CanGoBack;
            ActionButton("Open in browser", () => ToPage("{\"type\":\"paneAction\",\"action\":\"browser\"}"));
            ActionButton("Dock right", () => PositionGitHub("right", ui.ZoomFactor * DeviceDpi / 96.0));
            ActionButton("Return to tab", () => PositionGitHub("tab", 0));
            floating = window;
            window.Controls.Add(bar);
            window.Show();
            window.Controls.Add(gh);
            gh.Dock = DockStyle.Fill;
            gh.BringToFront();
            gh.Visible = true;
            gh.Focus();
        }

        void PickShotsFolder(string folder)
        {
            try
            {
                var path = ScreenshotFolderPicker.Show(Handle, folder);
                if (path != null)
                    ToPage("{\"type\":\"shotsFolder\",\"folder\":" + Json(path) + "}");
            }
            catch (System.Runtime.InteropServices.COMException ex)
            {
                ToPage("{\"type\":\"shotsFolderError\",\"message\":" + Json("Could not open the folder picker: " + ex.Message) + "}");
            }
        }

        void PlacePane(double x, double y, double w, double h, double dpr)
        {
            if (floating != null) return; // the tab's placeholder is hidden while detached
            if (!paneWanted || w < 20 || h < 20) { gh.Visible = false; return; }
            // CSS pixels -> this window's pixels: the page's own devicePixelRatio, which includes
            // the monitor's scaling (120 % here) and any zoom.
            double s = dpr > 0 ? dpr : ui.ZoomFactor * DeviceDpi / 96.0;
            var r = new Rectangle((int)Math.Round(x * s), (int)Math.Round(y * s), (int)Math.Round(w * s), (int)Math.Round(h * s));
            r.Offset(ui.Left, ui.Top);
            if (gh.Bounds != r) gh.Bounds = r;
            if (!gh.Visible) { gh.Visible = true; gh.BringToFront(); }
        }

        // ---- tiny JSON helpers (the messages are flat objects of strings, numbers and booleans)
        static string Json(string s)
        {
            var b = new StringBuilder("\"");
            foreach (char c in s ?? "")
            {
                if (c == '"' || c == '\\') b.Append('\\').Append(c);
                else if (c < ' ') b.AppendFormat("\\u{0:x4}", (int)c);
                else b.Append(c);
            }
            return b.Append('"').ToString();
        }

        static string Field(string json, string name)
        {
            string key = "\"" + name + "\":";
            int i = json.IndexOf(key, StringComparison.Ordinal);
            if (i < 0) return null;
            i += key.Length;
            while (i < json.Length && json[i] == ' ') i++;
            if (i < json.Length && json[i] == '"')
            {
                var b = new StringBuilder();
                for (i++; i < json.Length && json[i] != '"'; i++)
                {
                    if (json[i] == '\\' && i + 1 < json.Length)
                    {
                        char n = json[++i];
                        if (n == 'u' && i + 4 < json.Length) { b.Append((char)Convert.ToInt32(json.Substring(i + 1, 4), 16)); i += 4; }
                        else b.Append(n == 'n' ? '\n' : n == 't' ? '\t' : n);
                    }
                    else b.Append(json[i]);
                }
                return b.ToString();
            }
            int j = i;
            while (j < json.Length && ",}".IndexOf(json[j]) < 0) j++;
            return json.Substring(i, j - i).Trim();
        }

        static double Num(string json, string name) =>
            double.TryParse(Field(json, name), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var v) ? v : 0;
    }
}
