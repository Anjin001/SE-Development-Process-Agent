// SE-Agent Windows desktop host. Compatible with the in-box .NET Framework compiler.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyTitle("SE-Agent 桌面工作台")]
[assembly: AssemblyProduct("SE-Agent")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

namespace SeAgent
{
    internal static class Program
    {
        public static string Profile, LibraryHome;
        public static string SelectedDatabase, StartupDatabase, StartupTarget;
        // The overview hands off only opaque IDs. The main window resolves the
        // registered library and renders a record without submitting an action.
        public static bool IsTarget(string text) {
            return text!=null && text.Length<100 &&
                System.Text.RegularExpressions.Regex.IsMatch(text,@"\A(default|[a-f0-9]{24}):[a-f0-9]{32}:(project:0|(workflow|task|cli):[1-9][0-9]{0,14})\z");
        }
        public static string PendingFile { get { return Path.Combine(Profile,"OpenLibrary.request"); } }
        public static string Hash(string text) {
            using(var hash=SHA256.Create())
                return BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(text))).Replace("-","").ToLowerInvariant();
        }
        internal static string InstanceId(string key) {
            return Hash(key.ToUpperInvariant()).Substring(0,24).ToUpperInvariant();
        }
        // Signal the existing editor only. Never start a second writer or
        // forward file paths supplied by the page.
        internal static bool WakeEditor(string database) {
            string id=InstanceId(Path.GetFullPath(database));
            EventWaitHandle wake;
            if(!EventWaitHandle.TryOpenExisting(@"Local\SE-Agent-Wake-"+id,
                System.Security.AccessControl.EventWaitHandleRights.Modify,out wake))return false;
            using(wake)return wake.Set();
        }
        public static bool Verify,Protect,Watch;
        public static int ExitCode = 0;
        public static string Root { get { return AppDomain.CurrentDomain.BaseDirectory; } }
        public static string GetOption(string[] args, string name)
        {
            int index = Array.IndexOf(args,name);
            if (index < 0) return null;
            if (index + 1 == args.Length || String.IsNullOrWhiteSpace(args[index+1]))
                throw new ArgumentException("缺少启动参数 " + name);
            return Path.GetFullPath(args[index+1]);
        }
        [STAThread]
        public static int Main(string[] args)
        {
            if (args.Length == 2 && args[0] == "--check-offline-forms")
                return DesktopProbe.OfflineForms(args[1]);
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            if (args.Length == 2 && args[0] == "--check-isolated-ui")
                return DesktopProbe.Run(args[1]);
            try {
                Verify=Array.IndexOf(args,"--verify")>=0;
                Profile=GetOption(args,"--profile") ?? Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"SE-Agent","Studio");
                LibraryHome=GetOption(args,"--library-home") ?? Profile;
                if (Verify && GetOption(args,"--profile")==null)
                    throw new ArgumentException("启动自检需要独立测试目录。");
                SelectedDatabase=GetOption(args,"--db");
                Protect=Array.IndexOf(args,"--protect")>=0;
                Watch=Array.IndexOf(args,"--monitor")>=0;
                int target=Array.IndexOf(args,"--target");
                if(target>=0) {
                    if(Watch||Verify||SelectedDatabase!=null||target+1>=args.Length||!IsTarget(args[target+1]))
                        throw new ArgumentException("无法定位这条项目记录，请从进度总览重新选择。");
                    StartupTarget=args[target+1];
                }
                if(Watch) {
                    if(SelectedDatabase!=null||Verify||Protect)
                        throw new ArgumentException("进度总览独立于工作台运行。");
                    Profile=Path.Combine(LibraryHome,"Overview");
                }
                if(Protect && SelectedDatabase==null) throw new ArgumentException("需要指定工作台文件。");
                if (SelectedDatabase!=null && !File.Exists(SelectedDatabase))
                    throw new FileNotFoundException("找不到选择的工作台数据库。");
                // Opening a trusted history file is an intent for the main
                // desktop. It never becomes the default home for new projects.
                if(Protect && !Verify) {
                    StartupDatabase=SelectedDatabase;
                    Profile=LibraryHome;
                    Protect=false; SelectedDatabase=null;
                }
                string suffix=InstanceId(Watch ? "progress:"+LibraryHome : SelectedDatabase ?? Path.Combine(Profile,"workbench.sqlite3"));
                Directory.CreateDirectory(Profile);
                bool isFirst;
                using (var mutex=new Mutex(true,@"Local\SE-Agent-"+suffix,out isFirst))
                using (var wake=new EventWaitHandle(false,EventResetMode.AutoReset,@"Local\SE-Agent-Wake-"+suffix))
                {
                    if(!isFirst) {
                        // Forward only opaque record IDs, never a path to
                        // mount. A new file is always selected in the native picker.
                        if(StartupTarget!=null) {
                            File.WriteAllText(PendingFile,StartupTarget,Encoding.ASCII);
                        } else if(StartupDatabase!=null) {
                            string id=Hash(StartupDatabase.ToLowerInvariant()).Substring(0,24);
                            File.WriteAllText(PendingFile,id,Encoding.ASCII);
                        }
                        wake.Set(); return 0;
                    }
                    using(var win=new StudioWindow(wake)) { Application.Run(win); }
                    mutex.ReleaseMutex();
                }
                return ExitCode;
            } catch (Exception exc) { Fail(exc.Message); return 1; }
        }
        public static void Fail(string text)
        {
            ExitCode=1;
            if(Verify && Directory.Exists(Profile)) File.WriteAllText(Path.Combine(Profile,"self-check-error.txt"),text);
            else MessageBox.Show(text, "SE-Agent 启动失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    internal sealed class StudioWindow : Form
    {
        readonly WebView2 view = new WebView2();
        readonly Label loading = new Label();
        readonly NotifyIcon tray = new NotifyIcon();
        readonly EventWaitHandle signal;
        readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
        readonly JavaScriptSerializer json=new JavaScriptSerializer();
        readonly Button back = new Button();
        readonly string key;
        Process server;
        string authority;
        bool stopping,ready,closing;
        int checks;

        public StudioWindow(EventWaitHandle wake)
        {
            signal=wake;
            Text="SE-Agent  ·  "+(Program.Watch?"进度总览":Program.SelectedDatabase==null?"研发工作台":
                new FileInfo(Program.SelectedDatabase).Directory.Name+"  ·  "+Path.GetFileName(Program.SelectedDatabase));
            Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            Font=new Font("Microsoft YaHei UI",9);
            StartPosition=FormStartPosition.CenterScreen;
            Rectangle area=Screen.PrimaryScreen.WorkingArea;
            Size=new Size(Math.Min(1500,(int)(area.Width*.92)),Math.Min(978,(int)(area.Height*.91)));
            MinimumSize=new Size(Math.Min(area.Width,940),Math.Min(area.Height,640));
            BackColor=Color.FromArgb(245,248,253);
            AutoScaleMode=AutoScaleMode.Dpi;
            if(Program.Verify) { ShowInTaskbar=false; Opacity=0; Size=new Size(1360,870); }
            byte[] token=new byte[32];
            using(var rng=RandomNumberGenerator.Create()) rng.GetBytes(token);
            key=BitConverter.ToString(token).Replace("-","").ToLowerInvariant();
            view.Dock=DockStyle.Fill;
            view.DefaultBackgroundColor=BackColor;
            loading.Dock=DockStyle.Fill;
            loading.TextAlign=ContentAlignment.MiddleCenter;
            loading.ForeColor=Color.FromArgb(31,85,176);
            loading.Font=new Font("Microsoft YaHei UI",15,FontStyle.Regular);
            loading.Text="SE-Agent\r\n\r\n正在开启本地工作台…";
            back.Dock=DockStyle.Top;
            back.Text="←  返回桌面工作台";
            back.TextAlign=ContentAlignment.MiddleLeft;
            back.FlatStyle=FlatStyle.Flat;
            back.FlatAppearance.BorderSize=0;
            back.Height=37;
            back.Padding=new Padding(12,0,0,0);
            back.ForeColor=loading.ForeColor;
            back.Visible=false;
            back.Click+=delegate { view.CoreWebView2.Navigate(authority+"/desktop#projects"); };
            Controls.Add(view); Controls.Add(back); Controls.Add(loading);
            loading.BringToFront();
            tray.Icon=Icon;
            tray.Text=Program.Watch?"SE-Agent 进度总览":"SE-Agent 研发工作台";
            tray.DoubleClick+=delegate { RestoreWindow(); };
            var menu=new ContextMenuStrip();
            menu.Items.Add("显示工作台",null,delegate { RestoreWindow(); });
            menu.Items.Add("退出（运行中保留后台）",null,delegate { Close(); });
            tray.ContextMenuStrip=menu;
            timer.Interval=600;
            timer.Tick+=delegate {
                if(signal.WaitOne(0)) RestoreWindow();
                if(ready&&!Program.Watch&&!Program.Verify&&!stopping&&File.Exists(Program.PendingFile)) {
                    try {
                        string id=File.ReadAllText(Program.PendingFile,Encoding.ASCII);
                        bool fresh=(DateTime.UtcNow-File.GetLastWriteTimeUtc(Program.PendingFile)).TotalSeconds<45;
                        File.Delete(Program.PendingFile);
                        if(fresh&&System.Text.RegularExpressions.Regex.IsMatch(id,"^[a-f0-9]{24}$"))
                            NotifyLibrary(id);
                        else if(fresh && Program.IsTarget(id)) NotifyTarget(id);
                    } catch(IOException) {} catch(UnauthorizedAccessException) {}
                }
                if(ready && !stopping && server!=null && server.HasExited) {
                    ready=false;
                    RestoreWindow();
                    loading.Text="本地服务已停止。请关闭窗口后重新启动应用，已保存的项目记录会保留。";
                    loading.Visible=true; loading.BringToFront();
                }
            };
            timer.Start();
            Shown+=async delegate { await StartAsync(); };
            FormClosing+=OnClosing;
        }
        void RestoreWindow()
        {
            if(Program.Verify)return;
            ShowInTaskbar=true; Show();
            if(WindowState==FormWindowState.Minimized) WindowState=FormWindowState.Normal;
            Activate(); tray.Visible=false;
        }

        static string Quote(string path)
        {
            if(path.IndexOf('"')>=0) throw new ArgumentException("路径包含无效字符。");
            return "\""+path.TrimEnd('\\')+"\"";
        }
        async Task StartAsync()
        {
            try {
                string python=Path.Combine(Program.Root,"runtime","python.exe");
                string launch=Path.Combine(Program.Root,"app","start.py");
                var psi=new ProcessStartInfo(python,"-I -B -u "+Quote(launch)+" --profile "+Quote(Program.Profile));
                psi.Arguments+=" --library-home "+Quote(Program.LibraryHome);
                if (Program.SelectedDatabase != null) psi.Arguments+=" --db "+Quote(Program.SelectedDatabase);
                if (Program.Watch) psi.Arguments+=" --monitor";
                if (Program.Protect) psi.Arguments+=" --protect";
                if (Program.Verify) psi.Arguments+=" --verify-runtime";
                psi.CreateNoWindow=true;psi.UseShellExecute=false;psi.WorkingDirectory=Program.Profile;
                psi.WindowStyle=ProcessWindowStyle.Hidden;
                psi.RedirectStandardInput=true;psi.RedirectStandardOutput=true;psi.RedirectStandardError=true;
                psi.StandardOutputEncoding=Encoding.UTF8;psi.StandardErrorEncoding=Encoding.UTF8;
                psi.EnvironmentVariables.Remove("PYTHONPATH");
                psi.EnvironmentVariables.Remove("PYTHONHOME");
                server=new Process();server.StartInfo=psi;
                var hello=new TaskCompletionSource<string>();
                server.OutputDataReceived+=delegate(object sender,DataReceivedEventArgs ev) {
                    if(ev.Data==null)hello.TrySetResult("ERROR 本地服务未能启动，请检查应用目录和依赖。");
                    else if(ev.Data.StartsWith("READY ")||ev.Data.StartsWith("ERROR ")) hello.TrySetResult(ev.Data);
                };
                server.ErrorDataReceived+=delegate(object sender,DataReceivedEventArgs ev) {
                    if(!Program.Verify || String.IsNullOrWhiteSpace(ev.Data)) return;
                    try { File.AppendAllText(Path.Combine(Program.Profile,"server-test.log"),ev.Data+"\n"); } catch(IOException) {}
                };
                server.Start();server.BeginOutputReadLine();server.BeginErrorReadLine();
                server.StandardInput.WriteLine(key);server.StandardInput.Flush();
                string cache=Path.Combine(Program.Profile,"View");
                var engine=CoreWebView2Environment.CreateAsync(null,cache);
                if(await Task.WhenAny(hello.Task,Task.Delay(90000))!=hello.Task)
                    throw new Exception("本地工作台启动超时，请检查数据目录是否可访问。");
                string line=await hello.Task;
                int port;
                if(!line.StartsWith("READY ")||!Int32.TryParse(line.Substring(6),out port))
                    throw new InvalidOperationException(line.StartsWith("ERROR ")?line.Substring(6):"启动响应无效。");
                if(stopping||IsDisposed)return;
                authority="http://127.0.0.1:"+port;
                await view.EnsureCoreWebView2Async(await engine);
                var web=view.CoreWebView2;
                web.Settings.AreDevToolsEnabled=false;
                web.Settings.AreHostObjectsAllowed=false;
                web.Settings.IsStatusBarEnabled=false;
                web.Settings.AreDefaultContextMenusEnabled=true;
                web.Settings.IsWebMessageEnabled=true;
                web.Settings.IsPasswordAutosaveEnabled=false;
                web.Settings.IsGeneralAutofillEnabled=false;
                web.Settings.IsZoomControlEnabled=true;
                web.AddWebResourceRequestedFilter("*",CoreWebView2WebResourceContext.All);
                web.WebResourceRequested+=delegate(object sender,CoreWebView2WebResourceRequestedEventArgs ev) {
                    if(Local(ev.Request.Uri)) ev.Request.Headers.SetHeader("X-SE-Desktop",key);
                };
                web.NavigationStarting+=delegate(object sender,CoreWebView2NavigationStartingEventArgs ev) {
                    if(!Local(ev.Uri))ev.Cancel=true;
                };
                web.SourceChanged+=delegate {
                    Uri uri;
                    back.Visible=Uri.TryCreate(web.Source,UriKind.Absolute,out uri)&&Local(web.Source)&&uri.AbsolutePath!="/desktop";
                };
                web.NewWindowRequested+=delegate(object sender,CoreWebView2NewWindowRequestedEventArgs ev){
                    ev.Handled=true;
                    if(Local(ev.Uri))web.Navigate(ev.Uri);
                };
                web.PermissionRequested+=delegate(object sender,CoreWebView2PermissionRequestedEventArgs ev) {
                    if(ev.PermissionKind==CoreWebView2PermissionKind.ClipboardRead && Local(ev.Uri) && ev.IsUserInitiated)return;
                    ev.State=CoreWebView2PermissionState.Deny;
                };
                web.WebMessageReceived+=OnNative;
                web.NavigationCompleted+=OnReady;
                web.ProcessFailed+=delegate {
                    if(!stopping){loading.Text="界面进程已退出，后台项目记录仍会保留。请重启应用。";loading.Show();loading.BringToFront();}
                };
                web.Navigate(authority+"/desktop#projects");
            } catch(Exception ex) { Abort(ex.Message); }
        }
        bool Local(string url)
        {
            Uri uri;
            return Uri.TryCreate(url,UriKind.Absolute,out uri) && uri.GetLeftPart(UriPartial.Authority)==authority && uri.UserInfo.Length==0;
        }

        async Task<Dictionary<string,object>> ReadService(string path)
        {
            using(var client = new WebClient()) {
                client.Proxy=null;
                client.Headers.Add("X-SE-Desktop",key);
                client.Encoding=Encoding.UTF8;
                string body=await client.DownloadStringTaskAsync(new Uri(authority+path));
                return json.Deserialize<Dictionary<string,object>>(body);
            }
        }
        async void OnNative(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            if (!Local(e.Source)||new Uri(e.Source).AbsolutePath!="/desktop")return;
            try {
                var msg=json.Deserialize<Dictionary<string,string>>(e.WebMessageAsJson);
                if(msg==null || !msg.ContainsKey("action"))return;
                if(Program.Watch && msg["action"]=="openTarget" && !Program.Verify){
                    string target;
                    if(msg.TryGetValue("target",out target) && Program.IsTarget(target))
                        Launch("--profile "+Quote(Program.LibraryHome)+" --target "+target);
                    return;
                }
                if(Program.Watch && msg["action"]!="recentLibrary" && msg["action"]!="defaultLibrary") return;
                if(msg["action"]=="monitor"&&!Program.Verify) {
                    Launch("--monitor --library-home "+Quote(Program.LibraryHome));
                } else if(msg["action"]=="folder") {
                    string field=msg["field"];
                    if(field!="directory" && field!="delivery")return;
                    using(var dialog=new FolderBrowserDialog()){
                        dialog.Description=field=="directory"?"选择项目工作目录":"选择交付目录";
                        if(dialog.ShowDialog(this)==DialogResult.OK){
                            view.CoreWebView2.PostWebMessageAsJson(json.Serialize(new {action="folder",field=field,path=dialog.SelectedPath}));
                        }
                    }
                } else if (msg["action"]=="library"&&!Program.Verify) {
                    await ChooseLibrary();
                } else if (msg["action"]=="previewChoose"&&!Program.Verify) {
                    await ChoosePreview(msg);
                } else if (msg["action"]=="currentFolder"&&!Program.Verify) {
                    OpenFolder(Path.GetDirectoryName(CurrentDatabase));
                } else if (msg["action"]=="defaultLibrary"&&!Program.Verify) {
                    if(!String.Equals(CurrentDatabase,HomeDatabase,StringComparison.OrdinalIgnoreCase))
                        Launch("--profile "+Quote(Program.LibraryHome));
                } else if (msg["action"]=="wakeOwner"&&!Program.Verify&&!Program.Watch) {
                    string uid;
                    if(!msg.TryGetValue("id",out uid)||uid==null||!System.Text.RegularExpressions.Regex.IsMatch(uid,@"\A[a-f0-9]{24}\z"))return;
                    bool ok=false;
                    try {
                        var registered=await ReadService("/native/library/"+uid);
                        ok=Program.WakeEditor((string)registered["database"]);
                    } catch (WebException) {
                        // The shortcut may have been removed while this view was open.
                    } catch (UnauthorizedAccessException) {}
                    if(!stopping&&!IsDisposed)
                        view.CoreWebView2.PostWebMessageAsJson(json.Serialize(new {action="ownerStatus",id=uid,ok=ok}));
                } else if (msg["action"]=="recentLibrary"&&!Program.Verify) {
                    string uid=msg["id"];
                    if(!System.Text.RegularExpressions.Regex.IsMatch(uid,"^[a-f0-9]{24}$"))return;
                    var doc=await ReadService("/native/library/"+uid);
                    if(Program.Watch) Launch("--db "+Quote((string)doc["database"])+" --protect --library-home "+Quote(Program.LibraryHome));
                    else NotifyLibrary(uid);
                } else if (msg["action"]=="libraryTitle"&&!Program.Watch) {
                    string title=msg["name"].Replace("\r"," ").Replace("\n"," ").Trim();
                    if(title.Length>0) Text="SE-Agent  ·  "+title.Substring(0,Math.Min(title.Length,80));
                } else if (msg["action"]=="data") {
                    OpenFolder(Program.Profile);
                } else if (msg["action"]=="release") {
                    string pid=msg["project"], release=msg["release"];
                    if (!System.Text.RegularExpressions.Regex.IsMatch(pid,"^[a-f0-9]{32}$")||
                        !System.Text.RegularExpressions.Regex.IsMatch(release,"^[a-f0-9]{16}$"))return;
                    string scope;
                    msg.TryGetValue("library",out scope);
                    if(!String.IsNullOrEmpty(scope)&&!System.Text.RegularExpressions.Regex.IsMatch(scope,"^[a-f0-9]{24}$"))return;
                    var doc=await ReadService((String.IsNullOrEmpty(scope)?"":"/lib/"+scope)+"/native/release/"+pid+"/"+release);
                    OpenFolder((string)doc["directory"]);
                }
            } catch(Exception failure) {
                if(!Program.Verify)MessageBox.Show(this,failure.Message,"未能打开所选位置",MessageBoxButtons.OK,MessageBoxIcon.Information);
            }
        }
        string CurrentDatabase { get { return Program.SelectedDatabase??Path.Combine(Program.Profile,"workbench.sqlite3"); } }
        string HomeDatabase { get { return Path.Combine(Program.LibraryHome,"workbench.sqlite3"); } }
        void Launch(string arguments)
        {
            using(var child=Process.Start(new ProcessStartInfo(Application.ExecutablePath,arguments){
                UseShellExecute=false,WorkingDirectory=Program.Root
            })) {}
        }
        void NotifyTarget(string target)
        {
            if(stopping||IsDisposed||!Program.IsTarget(target))return;
            var web=view.CoreWebView2;
            if(!Local(web.Source)||new Uri(web.Source).AbsolutePath!="/desktop")return;
            web.PostWebMessageAsJson(json.Serialize(new {action="openTarget",target=target}));
        }
        void NotifyLibrary(string id)
        {
            if(stopping||IsDisposed)return;
            var web=view.CoreWebView2;
            if(!Local(web.Source)||new Uri(web.Source).AbsolutePath!="/desktop")return;
            web.PostWebMessageAsJson(json.Serialize(new {action="openLibrary",id=id}));
        }
        async Task OpenLibrary(string file)
        {
            string path=Path.GetFullPath(file);
            if(path.StartsWith(@"\\")||!File.Exists(path))
                throw new InvalidOperationException("本机找不到工作台文件，请重新选择主数据库。");
            if(String.Equals(path,HomeDatabase,StringComparison.OrdinalIgnoreCase)) {
                NotifyLibrary("");return;
            }
            using(var client=new WebClient()) {
                client.Proxy=null;
                client.Encoding=Encoding.UTF8;
                client.Headers.Add("X-SE-Desktop",key);
                client.Headers.Add("X-SE-Chooser",Program.Hash("choose:"+key));
                client.Headers.Add("Content-Type","application/json");
                try {
                    var data=await client.UploadStringTaskAsync(new Uri(authority+"/native/hub/attach"),"POST",json.Serialize(new {path=path}));
                    NotifyLibrary((string)json.Deserialize<Dictionary<string,object>>(data)["id"]);
                } catch(WebException) {
                    throw new InvalidOperationException("无法读取项目库。请在本机选择原工作台的 workbench.sqlite3 主数据库。");
                }
            }
        }
        async Task ChoosePreview(Dictionary<string,string> msg)
        {
            string request=msg["request"];
            bool bound=false;
            string error="";
            try {
                using(var dialog=new OpenFileDialog()) {
                    dialog.Title="为这一轮选择本机成品 · 只记录位置，不修改交付文件";
                    dialog.Filter="可预览的成品|*.exe;*.zip;*.html;*.htm;*.pdf";
                    dialog.CheckFileExists=true;
                    dialog.RestoreDirectory=true;
                    if(dialog.ShowDialog(this)!=DialogResult.OK)return;
                    using(var client=new WebClient()){
                        client.Proxy=null;
                        client.Encoding=Encoding.UTF8;
                        client.Headers.Add("X-SE-Desktop",key);
                        client.Headers.Add("X-SE-Chooser",Program.Hash("choose:"+key));
                        client.Headers.Add("Content-Type","application/json");
                        var data=new {library=msg["library"],job=msg["job"],release=msg["release"],path=dialog.FileName};
                        await client.UploadStringTaskAsync(new Uri(authority+"/native/project-preview"),"POST",json.Serialize(data));
                        bound=true;
                    }
                }
            } catch(WebException ex) {
                error="无法添加此入口。请检查项目版本和文件是否完整。";
                if(ex.Response!=null)using(var reader=new StreamReader(ex.Response.GetResponseStream(),Encoding.UTF8)){
                    var response=json.Deserialize<Dictionary<string,object>>(reader.ReadToEnd());
                    object detail;
                    if(response.TryGetValue("error",out detail) && detail is Dictionary<string,object>)
                        error=(string)((Dictionary<string,object>)detail)["message"];
                }
            } finally {
                var web=view.CoreWebView2;
                if(!stopping && !IsDisposed && web!=null && Local(web.Source) && new Uri(web.Source).AbsolutePath=="/desktop")
                    web.PostWebMessageAsJson(json.Serialize(new {action="previewChosen",request=request,bound=bound,error=error}));
            }
        }
        async Task ChooseLibrary()
        {
            using(var dialog=new OpenFileDialog()){
                dialog.Title="选择工作台主数据库 · 在当前窗口加入项目";
                dialog.Filter="工作台数据库 (*.sqlite3, *.db, *.sqlite)|*.sqlite3;*.db;*.sqlite|所有文件 (*.*)|*.*";
                dialog.CheckFileExists=true;
                dialog.RestoreDirectory=true;
                if(dialog.ShowDialog(this)!=DialogResult.OK)return;
                await OpenLibrary(dialog.FileName);
            }
        }
        void OpenFolder(string directory)
        {
            if(!Path.IsPathRooted(directory) || directory.StartsWith(@"\\") || !Directory.Exists(directory))
                throw new InvalidOperationException("所选目录不在本机或已经移动。");
            Process.Start(new ProcessStartInfo(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows),"explorer.exe"),Quote(directory)){
                UseShellExecute=false
            });
        }
        async void OnReady(object sender,CoreWebView2NavigationCompletedEventArgs e)
        {
            if(stopping||IsDisposed)return;
            if(!e.IsSuccess){
                if(e.WebErrorStatus==CoreWebView2WebErrorStatus.OperationCanceled)return;
                Abort("工作台加载失败，错误码 "+e.WebErrorStatus);return;
            }
            loading.Hide();ready=true;
            if(Program.StartupTarget!=null) {
                string target=Program.StartupTarget;
                Program.StartupTarget=null;
                NotifyTarget(target);
            }
            if(Program.StartupDatabase!=null) {
                string file=Program.StartupDatabase;
                Program.StartupDatabase=null;
                try { await OpenLibrary(file); }
                catch(Exception ex) { MessageBox.Show(this,ex.Message,"未能加入项目",MessageBoxButtons.OK,MessageBoxIcon.Information); }
            }
            if(!Program.Verify||checks++>0)return;
            try {
                var web=view.CoreWebView2;
                string state="null";
                for(int n=0;n<120;n++){
                    if(stopping)return;
                    await Task.Delay(250);
                    state=await web.ExecuteScriptAsync(@"(()=> {
                       const t = document.querySelector('#content h1');
                       if(!t||t.textContent!=='我的项目'||!document.querySelector('[data-action=new]'))return null;
                       return { projectList: t.textContent, title:document.title, tabs:[...document.querySelectorAll('#rail a')].map(a=>a.innerText), desktop:!!window.chrome.webview };
                    })()");
                    if(state!="null") break;
                }
                if(state=="null") {
                    string why=await web.ExecuteScriptAsync("document.body.innerText.slice(0,320)");
                    throw new Exception("未显示项目列表。 "+why);
                }
                var status=await ReadService("/native/status");
                using(var file=File.Create(Path.Combine(Program.Profile,"project-list.png"))){
                    await web.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,file);
                }
                bool previewChecked=false;
                if(await web.ExecuteScriptAsync("!!document.querySelector('#cards .projectcard')")=="true") {
                    await web.ExecuteScriptAsync("document.querySelector('#cards .projectPreview')?.click()");
                    for(int n=0;n<80;n++) {
                        await Task.Delay(150);
                        if(await web.ExecuteScriptAsync(@"!!document.querySelector(
                            '#panel[open] .pv-version[aria-pressed=true]') &&
                            !!document.querySelector('#panel[open] .pv-heading')")=="true") {
                            previewChecked=true;
                            break;
                        }
                    }
                    if(!previewChecked)throw new Exception("未能在预览项目中选择版本。");
                    using(var file=File.Create(Path.Combine(Program.Profile,"project-preview.png"))){
                        await web.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,file);
                    }
                    await web.ExecuteScriptAsync("document.querySelector('#panel .diahead [data-action=close]').click()");
                    await Task.Delay(200);
                }
                await web.ExecuteScriptAsync("document.querySelector('[data-action=new]').click()");
                await Task.Delay(340);
                string form=await web.ExecuteScriptAsync("!!document.querySelector('#panel[open] [data-form=new] textarea[name=goal]')");
                if(form!="true") throw new Exception("项目创建界面无法打开。");
                bool denied=false;
                using(var external=new WebClient()){
                    external.Proxy=null;
                    try { await external.DownloadStringTaskAsync(new Uri(authority+"/workspace/studio?view=projects")); }
                    catch(WebException problem){
                        using(var result=problem.Response as HttpWebResponse) { denied=result!=null&&(int)result.StatusCode==403; }
                    }
                }
                if(!denied)throw new Exception("缺少桌面会话标识的访问未被阻止。");
                File.WriteAllText(Path.Combine(Program.Profile,"self-check.json"),json.Serialize(new {
                    projectList=json.DeserializeObject(state),newProject=true,sessionBound=denied,idle=!(bool)status["busy"],
                    webview=web.Environment.BrowserVersionString,previewChooser=previewChecked
                }));
                Close();
            }catch(Exception ex){Abort(ex.Message);}
        }
        void Abort(string message)
        {
            if(stopping||IsDisposed)return;
            Program.Fail(message);ready=false;Close();
        }
        async void OnClosing(object sender, FormClosingEventArgs e)
        {
            if(stopping)return;
            if(e.CloseReason==CloseReason.WindowsShutDown || e.CloseReason==CloseReason.TaskManagerClosing) {
                stopping=true;SendStop();return;
            }
            e.Cancel=true;
            if(closing)return;
            closing=true;
            if(ready && server!=null && !server.HasExited){
                try {
                    var status=await ReadService("/native/status");
                    if((bool)status["busy"]&&!Program.Verify){
                        tray.Visible=true;ShowInTaskbar=false;Hide();
                        tray.ShowBalloonTip(4000,"SE-Agent 正在后台工作","双击托盘图标可回到项目，关闭窗口不会中断当前开发。",ToolTipIcon.Info);
                        closing=false;return;
                    }
                } catch(Exception) {
                    if(server!=null&&!server.HasExited&&!Program.Verify){
                        if(MessageBox.Show(this,"暂时无法确认运行状态。退出可能中断当前工作，仍要退出吗？",
                           "SE-Agent",MessageBoxButtons.YesNo,MessageBoxIcon.Warning)!=DialogResult.Yes){closing=false;return;}
                    }
                }
            }
            stopping=true;
            timer.Stop();tray.Visible=false;
            SendStop();
            if(server!=null){
                try { await Task.Run(()=>server.WaitForExit(10000)); } catch(InvalidOperationException){}
            }
            if(!IsDisposed)BeginInvoke((Action)(()=>Close()));
        }
        void SendStop(){
            try{if(server!=null&&!server.HasExited){server.StandardInput.WriteLine("stop");server.StandardInput.Close();}}
            catch(IOException){} catch(InvalidOperationException){}
        }
        protected override void Dispose(bool disposing)
        {
            if(disposing){
                timer.Dispose();tray.Dispose();
                if(server!=null) {SendStop();server.Dispose();}
            }
            base.Dispose(disposing);
        }
    }
}
