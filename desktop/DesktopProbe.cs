// Self-check of the installed controls in an empty, restricted desktop.
// One disposable application, no project, server, profile or external URL.
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace SeAgent
{
    internal static class DesktopProbe
    {
        static string Observe(Action check)
        {
            try { check(); return "ok"; }
            catch (Exception ex) { return Code(ex); }
        }

        static string Code(Exception ex) { return "0x" + ex.HResult.ToString("X8"); }

        // The offline profile can create a window yet fail during localised
        // framework resource lookup or disposal. Exercise the entire lifecycle
        // in an empty app. Do not change the user's culture or intercept errors
        // in the project being tested.
        internal static int OfflineForms(string nonce)
        {
            if (!System.Text.RegularExpressions.Regex.IsMatch(nonce, @"\A[a-f0-9]{24}\z"))
                return 2;
            var resources = Observe(delegate {
                var message = new ObjectDisposedException("probe").Message;
                if (String.IsNullOrEmpty(message)) throw new InvalidOperationException();
            });
            var forms = Observe(delegate {
                Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);
                Application.EnableVisualStyles();
                bool closed = false;
                using (var form = new Form {ShowInTaskbar=false}) {
                    form.FormClosed += delegate { closed = true; };
                    form.Shown += delegate { form.BeginInvoke(new Action(form.Close)); };
                    form.ShowDialog();
                }
                if (!closed) throw new InvalidOperationException();
            });
            // Only the ASCII nonce and known result codes are emitted. The
            // normal JSON serializer may itself need the missing resources.
            using (var output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)))
                output.WriteLine("{\"marker\":\"" + nonce + "\",\"resources\":\"" + resources
                                 + "\",\"forms\":\"" + forms + "\"}");
            return 0;
        }

        static async Task<string> Render(WebView2 view, string data, string nonce)
        {
            var env = await CoreWebView2Environment.CreateAsync(null, data);
            await view.EnsureCoreWebView2Async(env);
            var ready = new TaskCompletionSource<bool>();
            view.NavigationCompleted += (sender, args) => ready.TrySetResult(args.IsSuccess);
            view.NavigateToString("<button onclick=\"this.innerText='" + nonce + "'\">check</button>");
            if (!await ready.Task) return "navigation";
            var value = await view.ExecuteScriptAsync(
                "var b=document.querySelector('button');b.click();b.innerText");
            return value == "\"" + nonce + "\"" ? "ok" : "content";
        }

        internal static int Run(string nonce)
        {
            // Accept only an unpredictable marker chosen by the workbench.
            if (!System.Text.RegularExpressions.Regex.IsMatch(nonce, @"\A[a-f0-9]{24}\z"))
                return 2;
            var result = new Dictionary<string, string>();
            result["marker"] = nonce;
            result["controls"] = "unobserved";
            result["view"] = "unobserved";
            try {
                result["path"] = Observe(delegate {
                    for (var dir = new DirectoryInfo(Program.Root); dir != null; dir = dir.Parent)
                        File.GetAttributes(dir.FullName);
                });
                result["mutex"] = Observe(delegate {
                    using (var mutex = new Mutex(false, @"Local\SE-Check-" + nonce))
                    using (var copy = Mutex.OpenExisting(@"Local\SE-Check-" + nonce)) {
                        if (!copy.WaitOne(0)) throw new InvalidOperationException();
                        copy.ReleaseMutex();
                    }
                });
                using (var form = new Form {ShowInTaskbar=false})
                using (var timer = new System.Windows.Forms.Timer {Interval=15000}) {
                    var button = new Button {Dock=DockStyle.Top, Text="SE-Agent"};
                    button.Click += (sender, args) => result["controls"]="ok";
                    form.Controls.Add(button);
                    timer.Tick += (sender, args) => {
                        result["view"]="timeout";
                        form.Close();
                    };
                    form.Shown += async delegate {
                        timer.Start();
                        try {
                            button.PerformClick();
                            var view = new WebView2 { Dock=DockStyle.Fill };
                            form.Controls.Add(view);
                            var cache=Path.Combine(Path.GetTempPath(), "se-view-" + nonce);
                            result["view"] = await Render(view, cache, nonce);
                        } catch (Exception ex) { result["view"] = Code(ex); }
                        if (!form.IsDisposed) form.Close();
                    };
                    Application.Run(form);
                }
            } catch (Exception ex) { result["controls"] = Code(ex); }
            using (var output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)))
                output.WriteLine(new JavaScriptSerializer().Serialize(result));
            return 0;
        }
    }
}
