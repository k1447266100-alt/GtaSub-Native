using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

// GtaSub 自动更新：主程序 exe 自更新（启动时自动查 + 手动检查），从自己域名上的 latest.json 取清单。
//
// 域名目录里放两个文件：
//   latest.json          清单（version / notes / url / sha256 / size）
//   GtaSub_<版本>.exe    新版本主程序
// latest.json 例子：
//   { "version": "1.6.3", "notes": "更新说明", "url": "GtaSub_1.6.3.exe", "sha256": "…", "size": 582656 }
// url 可以写相对清单地址的文件名，也可以写完整 https 地址。
//
// 流程：后台取清单 → 远端版本比 Program.Ver 新 → 下载到 GtaSub.update.exe 并校验 sha256 →
// 写 sidecar GtaSub.update.json → 下次启动（或点「立即更新并重启」）时：
//   把正在跑的 GtaSub.exe 改名成 GtaSub.exe.old（Windows 允许改运行中 exe 的名字），
//   把新 exe 挪成 GtaSub.exe，再用隐藏的 cmd 等本进程退出后拉起新 exe。
static class Upd
{
    // 你的域名上的清单地址，例如 https://abc.com/gtasub/latest.json；ini 的 update_url 优先
    #if NATIVE_BUILD
    public const string DefaultFeed = "https://gallery.439999.asia/gtasub/native/latest.json";
#else
    public const string DefaultFeed = "https://gallery.439999.asia/gtasub/latest.json";
#endif

    public static string FeedUrl = "";
    public static bool AutoCheck = true;
    public static string[] StartupArgs = new string[0];

    // 「关于」链接（界面右上显示，可点开浏览器）
    public const string BiliUrl = "https://space.bilibili.com/142544259";
    public const string RepoUrl = "https://github.com/k1447266100-alt/GtaSub";
    public const string UpstreamUrl = "https://github.com/liusihang/Veyra-LocalizationPlus";
    // 网盘下载（引擎/字幕库整包），清单 pan/quark 字段没给时用默认值
    public const string DefaultPanUrl = "https://pan.baidu.com/s/1uiTvqkgPl-2NcUTy-6J3rA?pwd=9qgw";
    public const string DefaultQuarkUrl = "https://pan.quark.cn/s/84172d334048";
    public const string DefaultPanCode = "9qgw";
    public const string DefaultQuarkCode = "WKmx";

    public static bool HasNew;        // 清单里的版本比本机新
    public static bool Ready;         // 新 exe 已下载并通过 sha256 校验，躺在 UpdateExe
    public static string LatestVer = "";
    public static int LatestRev;      // 同版本小修修订号（Ver 相同时靠它判断新旧）
    public static string LatestNotes = "";
    public static string LatestPage = "";   // 其他文件（引擎/字幕库等）的下载网址，清单里的 page 字段
    public static string LatestPan = "";    // 百度网盘下载网址，清单里的 pan 字段（空则用 DefaultPanUrl）
    public static string LatestQuark = "";  // 夸克网盘下载网址，清单里的 quark 字段（空则用 DefaultQuarkUrl）
    public static string LatestPanCode = "";    // 百度网盘提取码，清单 pan_code 字段
    public static string LatestQuarkCode = "";  // 夸克网盘提取码，清单 quark_code 字段
    public static string LatestUrl = "";
    public static string LatestSha = "";
    public static long LatestSize;

    // 其他文件（插件引擎）：本机读 GameSub\engine-build.txt，和清单里的 engine 字段比
    public static string LocalEngine = "";
    public static string LatestEngine = "";
    public static bool EngineHasNew;
    public static string StatusText = "";
    public static string LastError = "";
    public static int Progress = -1;

    public static event Action Changed;

    static readonly object gate = new object();
    static bool working;

    public static string Dir { get { return AppDomain.CurrentDomain.BaseDirectory; } }
    public static string UpdateExe { get { return Path.Combine(Dir, "GtaSub.update.exe"); } }
    public static string UpdateMeta { get { return Path.Combine(Dir, "GtaSub.update.json"); } }
    public static string ExePath
    {
        get
        {
            try
            {
                string p = Application.ExecutablePath;
                if (!string.IsNullOrEmpty(p)) return p;
            }
            catch { }
            #if NATIVE_BUILD
            return Path.Combine(Dir, "GtaSubNative.exe");
#else
            return Path.Combine(Dir, "GtaSub.exe");
#endif
        }
    }

    public static string FeedEffective
    {
        get
        {
            string f = (FeedUrl ?? "").Trim();
            return f.Length > 0 ? f : (DefaultFeed ?? "");
        }
    }

    public static bool Busy { get { lock (gate) return working; } }

    public static void Log(string s)
    {
        try
        {
            File.AppendAllText(Path.Combine(Dir, "update.log"),
                DateTime.Now.ToString("MM-dd HH:mm:ss ") + s + Environment.NewLine, Encoding.UTF8);
        }
        catch { }
    }

    static void Fire()
    {
        var h = Changed;
        if (h != null) { try { h(); } catch { } }
    }

    public static void LoadIni(Dictionary<string, string> ini)
    {
        string v;
        if (ini != null && ini.TryGetValue("update_url", out v) && v != null) FeedUrl = v.Trim();
        if (ini != null && ini.TryGetValue("auto_update", out v) && v != null)
            AutoCheck = !v.Trim().Equals("off", StringComparison.OrdinalIgnoreCase);
        ReadLocalEngine(ini);
    }

    // 从 engine-build.txt 第一行提取版本，如 "GtaSub 插件引擎 1.6.2 build 6（2026-12-15）" → "1.6.2 build 6"
    static string ParseEngineVer(string line)
    {
        if (string.IsNullOrEmpty(line)) return "";
        var m = Regex.Match(line, @"(\d+(?:\.\d+)+)\s*build\s*(\d+)", RegexOptions.IgnoreCase);
        if (m.Success) return m.Groups[1].Value + " build " + m.Groups[2].Value;
        return "";
    }

    public static string ReadLocalEngine(Dictionary<string, string> ini)
    {
        try
        {
            var dirs = new List<string>();
            string k;
            if (ini != null && ini.TryGetValue("app", out k) && !string.IsNullOrEmpty(k))
            {
                string p = Path.GetDirectoryName(k.Trim());
                if (!string.IsNullOrEmpty(p)) dirs.Add(p);
            }
            if (ini != null && ini.TryGetValue("config", out k) && !string.IsNullOrEmpty(k))
            {
                string p = Path.GetDirectoryName(k.Trim());
                if (!string.IsNullOrEmpty(p)) dirs.Add(p);
            }
            dirs.Add(Path.Combine(Dir, "GameSub"));
            dirs.Add(Dir);
            foreach (string d in dirs)
            {
                try
                {
                    string f = Path.Combine(d, "engine-build.txt");
                    if (!File.Exists(f)) continue;
                    string first = "";
                    using (var sr = new StreamReader(f, Encoding.UTF8))
                    {
                        string line;
                        while ((line = sr.ReadLine()) != null)
                        {
                            if (line.Trim().Length > 0) { first = line.Trim(); break; }
                        }
                    }
                    string ver = ParseEngineVer(first);
                    // 1.6.2 补丁包只含 5 个 py、没有更新 engine-build.txt；文件已经换成 1.6.2 时就按 1.6.2 build 6 算，避免误报“引擎有更新”
                    try
                    {
                        string marker = Path.Combine(Path.Combine(Path.Combine(d, "app"), "gamesub"), "police_reset_audio.py");
                        if (File.Exists(marker) && CompareEngineVer(ver, "1.6.2 build 6") < 0) ver = "1.6.2 build 6";
                    }
                    catch { }
                    if (ver.Length > 0) { LocalEngine = ver; return ver; }
                }
                catch { }
            }
        }
        catch { }
        LocalEngine = "";
        return "";
    }

    // "1.6.2 build 6" 这种：按所有数字段依次比较（主版本 + build 号）
    static int[] NumParts(string v)
    {
        var list = new List<int>();
        if (string.IsNullOrEmpty(v)) return list.ToArray();
        foreach (Match m in Regex.Matches(v, @"\d+"))
        {
            int x;
            if (int.TryParse(m.Value, NumberStyles.Integer, CultureInfo.InvariantCulture, out x)) list.Add(x);
        }
        return list.ToArray();
    }

    public static int CompareEngineVer(string a, string b)
    {
        int[] pa = NumParts(a), pb = NumParts(b);
        int n = Math.Max(pa.Length, pb.Length);
        for (int i = 0; i < n; i++)
        {
            int x = i < pa.Length ? pa[i] : 0, y = i < pb.Length ? pb[i] : 0;
            if (x != y) return x < y ? -1 : 1;
        }
        return 0;
    }

    // ---------------- 版本比较 ----------------
    static int[] VerParts(string v)
    {
        v = (v ?? "").Trim();
        if (v.StartsWith("v", StringComparison.OrdinalIgnoreCase)) v = v.Substring(1);
        int cut = v.IndexOfAny(new char[] { '-', '+', ' ' });
        if (cut >= 0) v = v.Substring(0, cut);
        string[] ss = v.Split('.');
        var list = new List<int>();
        for (int i = 0; i < ss.Length; i++)
        {
            int x;
            if (int.TryParse(ss[i], NumberStyles.Integer, CultureInfo.InvariantCulture, out x)) list.Add(x);
            else break;
        }
        return list.ToArray();
    }

    // a > b 返回 1，相等 0，a < b 返回 -1
    public static int CompareVer(string a, string b)
    {
        int[] pa = VerParts(a), pb = VerParts(b);
        int n = Math.Max(pa.Length, pb.Length);
        for (int i = 0; i < n; i++)
        {
            int x = i < pa.Length ? pa[i] : 0, y = i < pb.Length ? pb[i] : 0;
            if (x != y) return x < y ? -1 : 1;
        }
        return 0;
    }

    // 同版本号的小修靠修订号比较：版本高优先；版本相同再看 rev 是否更大
    public static bool IsNewer(string ver, int rev, string curVer, int curRev)
    {
        int c = CompareVer(ver, curVer);
        if (c != 0) return c > 0;
        return rev > curRev;
    }

    // 界面显示：主版本号保持不变，小修只附加「修订 N」
    public static string VerLabel(string ver, int rev)
    {
        return rev > 0 ? ((ver ?? "") + "（修订 " + rev + "）") : (ver ?? "");
    }

    // ---------------- HTTP ----------------
    static void EnsureTls()
    {
        try { ServicePointManager.SecurityProtocol |= (SecurityProtocolType)3072; } catch { }
    }

    static string DStr(Dictionary<string, object> d, params string[] keys)
    {
        if (d == null) return "";
        foreach (string k in keys)
        {
            object o;
            if (d.TryGetValue(k, out o) && o != null)
            {
                string s = o as string;
                if (s != null) return s.Trim();
                if (!(o is Dictionary<string, object>) && !(o is System.Collections.IEnumerable)) return Convert.ToString(o, CultureInfo.InvariantCulture).Trim();
            }
        }
        return "";
    }

    public class CheckResult
    {
        public bool ok, hasNew;
        public string ver = "", notes = "", url = "", sha = "", page = "", engine = "", pan = "", quark = "", panCode = "", quarkCode = "", err = "";
        public int rev;
        public long size;
    }

    public static CheckResult FetchManifest(string feed)
    {
        var r = new CheckResult();
        try
        {
            if (string.IsNullOrEmpty(feed)) { r.err = "没填更新地址"; return r; }
            Uri u;
            if (!Uri.TryCreate(feed, UriKind.Absolute, out u) || (u.Scheme != "http" && u.Scheme != "https"))
            { r.err = "更新地址格式不对（要 http/https 开头）"; return r; }
            EnsureTls();
            string url = feed + (feed.IndexOf('?') >= 0 ? "&" : "?") + "t=" + DateTime.UtcNow.Ticks.ToString(CultureInfo.InvariantCulture);
            var req = (HttpWebRequest)WebRequest.Create(url);
            req.Method = "GET";
            req.Timeout = 8000;
            req.ReadWriteTimeout = 8000;
            req.UserAgent = "GtaSub/" + Program.Ver;
            req.AllowAutoRedirect = true;
            req.CachePolicy = new System.Net.Cache.RequestCachePolicy(System.Net.Cache.RequestCacheLevel.NoCacheNoStore);
            string body;
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var rs = resp.GetResponseStream())
            using (var sr = new StreamReader(rs, Encoding.UTF8))
                body = sr.ReadToEnd();
            var ser = new JavaScriptSerializer { MaxJsonLength = 2 * 1024 * 1024 };
            var doc = ser.Deserialize<Dictionary<string, object>>(body);
            if (doc == null) { r.err = "更新清单是空的"; return r; }
            Dictionary<string, object> exeObj = null;
            object eo;
            if (doc.TryGetValue("exe", out eo)) exeObj = eo as Dictionary<string, object>;
            r.ver = DStr(doc, "version", "ver", "v");
            int rev;
            if (int.TryParse(DStr(doc, "rev", "revision", "build"), NumberStyles.Integer, CultureInfo.InvariantCulture, out rev) && rev > 0) r.rev = rev;
            r.notes = DStr(doc, "notes", "changelog", "desc", "description");
            r.url = DStr(doc, "url", "download", "download_url", "file");
            r.sha = DStr(doc, "sha256", "hash", "sha");
            r.page = DStr(doc, "page", "release", "release_url", "site", "home");
            r.engine = DStr(doc, "engine", "engine_version", "engine_build");
            r.pan = DStr(doc, "pan", "netdisk", "net_disk", "pan_url", "baidu", "baidupan");
            r.quark = DStr(doc, "quark", "pan_quark", "quark_url", "quarkpan", "quark_pan");
            r.panCode = DStr(doc, "pan_code", "baidu_code", "pan_pwd");
            r.quarkCode = DStr(doc, "quark_code", "quark_pwd", "quarkcode");
            string szs = DStr(doc, "size", "bytes");
            if (exeObj != null)
            {
                if (r.url.Length == 0) r.url = DStr(exeObj, "url", "download", "file");
                if (r.sha.Length == 0) r.sha = DStr(exeObj, "sha256", "hash", "sha");
                if (szs.Length == 0) szs = DStr(exeObj, "size", "bytes");
            }
            long sz;
            if (long.TryParse(szs, NumberStyles.Integer, CultureInfo.InvariantCulture, out sz)) r.size = sz;
            if (r.ver.Length == 0) { r.err = "更新清单里没有版本号"; return r; }
            if (r.url.Length == 0) { r.err = "更新清单里没有下载地址"; return r; }
            if (!Uri.IsWellFormedUriString(r.url, UriKind.Absolute))
                r.url = new Uri(new Uri(feed), r.url).ToString();
            if (r.page.Length > 0)
            {
                try
                {
                    if (!Uri.IsWellFormedUriString(r.page, UriKind.Absolute))
                        r.page = new Uri(new Uri(feed), r.page).ToString();
                    Uri pu;
                    if (!Uri.TryCreate(r.page, UriKind.Absolute, out pu) || (pu.Scheme != "http" && pu.Scheme != "https"))
                        r.page = "";
                }
                catch { r.page = ""; }
            }
            if (r.pan.Length > 0)
            {
                try
                {
                    if (!Uri.IsWellFormedUriString(r.pan, UriKind.Absolute))
                        r.pan = new Uri(new Uri(feed), r.pan).ToString();
                    Uri pu2;
                    if (!Uri.TryCreate(r.pan, UriKind.Absolute, out pu2) || (pu2.Scheme != "http" && pu2.Scheme != "https"))
                        r.pan = "";
                }
                catch { r.pan = ""; }
            }
            if (r.quark.Length > 0)
            {
                try
                {
                    if (!Uri.IsWellFormedUriString(r.quark, UriKind.Absolute))
                        r.quark = new Uri(new Uri(feed), r.quark).ToString();
                    Uri pu3;
                    if (!Uri.TryCreate(r.quark, UriKind.Absolute, out pu3) || (pu3.Scheme != "http" && pu3.Scheme != "https"))
                        r.quark = "";
                }
                catch { r.quark = ""; }
            }
            r.hasNew = IsNewer(r.ver, r.rev, Program.Ver, Program.Rev);
            r.ok = true;
        }
        catch (WebException we)
        {
            r.err = we.Status == WebExceptionStatus.Timeout ? "连接超时" : ("连不上服务器（" + we.Status + "）");
        }
        catch (Exception ex) { r.err = ex.Message; }
        return r;
    }

    static string Sha256Of(string path)
    {
        using (var sha = SHA256.Create())
        using (var fs = File.OpenRead(path))
        {
            byte[] h = sha.ComputeHash(fs);
            var sb = new StringBuilder(h.Length * 2);
            for (int i = 0; i < h.Length; i++) sb.Append(h[i].ToString("x2", CultureInfo.InvariantCulture));
            return sb.ToString();
        }
    }

    public static bool Download(string url, string expectSha, long expectSize, out string err)
    {
        err = "";
        string part = UpdateExe + ".part";
        try
        {
            if (string.IsNullOrEmpty(url)) { err = "没有下载地址"; return false; }
            EnsureTls();
            var req = (HttpWebRequest)WebRequest.Create(url);
            req.Method = "GET";
            req.Timeout = 15000;
            req.ReadWriteTimeout = 20000;
            req.UserAgent = "GtaSub/" + Program.Ver;
            req.AllowAutoRedirect = true;
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var rs = resp.GetResponseStream())
            using (var fs = new FileStream(part, FileMode.Create, FileAccess.Write, FileShare.None))
            {
                long total = resp.ContentLength;
                byte[] buf = new byte[65536];
                long got = 0; int n; int lastPct = -1;
                while ((n = rs.Read(buf, 0, buf.Length)) > 0)
                {
                    fs.Write(buf, 0, n);
                    got += n;
                    if (total > 0)
                    {
                        int pct = (int)(got * 100 / total);
                        if (pct > 100) pct = 100;
                        if (pct != lastPct) { lastPct = pct; lock (gate) Progress = pct; Fire(); }
                    }
                }
            }
            long gotLen = new FileInfo(part).Length;
            if (expectSize > 0 && gotLen != expectSize)
            {
                try { File.Delete(part); } catch { }
                err = "下载的大小不对（" + gotLen + " ≠ " + expectSize + "）";
                lock (gate) Progress = -1;
                return false;
            }
            string sha = Sha256Of(part);
            if (!string.IsNullOrEmpty(expectSha) && !sha.Equals(expectSha.Trim(), StringComparison.OrdinalIgnoreCase))
            {
                try { File.Delete(part); } catch { }
                err = "sha256 校验没通过（文件损坏或被改动）";
                lock (gate) Progress = -1;
                return false;
            }
            try { if (File.Exists(UpdateExe)) File.Delete(UpdateExe); } catch { }
            File.Move(part, UpdateExe);
            var meta = new Dictionary<string, object>();
            meta["version"] = LatestVer ?? "";
            meta["rev"] = LatestRev;
            meta["sha256"] = sha;
            meta["size"] = gotLen;
            meta["notes"] = LatestNotes ?? "";
            meta["page"] = LatestPage ?? "";
            meta["date"] = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss");
            File.WriteAllText(UpdateMeta, new JavaScriptSerializer().Serialize(meta), new UTF8Encoding(false));
            lock (gate) { Ready = true; Progress = -1; }
            Fire();
            return true;
        }
        catch (Exception ex)
        {
            try { if (File.Exists(part)) File.Delete(part); } catch { }
            lock (gate) Progress = -1;
            err = ex is WebException && ((WebException)ex).Status == WebExceptionStatus.Timeout ? "下载超时" : ex.Message;
            return false;
        }
    }

    // ---------------- 检查 + 下载（后台线程，单任务） ----------------
    public static void CheckAndDownloadAsync(bool notifyWhenDone)
    {
        lock (gate)
        {
            if (working) return;
            working = true;
            Progress = -1;
            LastError = "";
            StatusText = "正在检查更新…";
        }
        Fire();
        var th = new Thread(delegate()
        {
            try
            {
                CheckResult r = FetchManifest(FeedEffective);
                if (!r.ok)
                {
                    lock (gate) { LastError = r.err; StatusText = "检查失败：" + r.err; }
                    Log("check failed: " + r.err);
                    return;
                }
                bool engNew = r.engine.Length > 0 && LocalEngine.Length > 0 && CompareEngineVer(r.engine, LocalEngine) > 0;
                if (!r.hasNew)
                {
                    lock (gate)
                    {
                        HasNew = false; LatestVer = r.ver; LatestRev = r.rev; LatestPage = r.page ?? ""; LatestPan = r.pan ?? ""; LatestQuark = r.quark ?? ""; LatestPanCode = r.panCode ?? ""; LatestQuarkCode = r.quarkCode ?? "";
                        LatestEngine = r.engine ?? ""; EngineHasNew = engNew;
                        if (engNew)
                            StatusText = "主程序已是最新版本（v" + VerLabel(Program.Ver, Program.Rev) + "）；其他文件（插件引擎）有新版本（" + LocalEngine + " → " + r.engine + "），可从下方网盘下载。";
                        else
                            StatusText = "已是最新版本（v" + VerLabel(Program.Ver, Program.Rev) + "）";
                    }
                    Log("check: up to date, local=" + Program.Ver + ".r" + Program.Rev + " remote=" + r.ver + ".r" + r.rev + " engine=" + LocalEngine + "->" + r.engine);
                    if (engNew) { try { Hud.SetTrayUpdateLabel("其他文件（引擎）有新版本，点击查看…"); } catch { } }
                    return;
                }
                lock (gate)
                {
                    HasNew = true;
                    LatestVer = r.ver;
                    LatestRev = r.rev;
                    LatestNotes = r.notes ?? "";
                    LatestPage = r.page ?? "";
                    LatestPan = r.pan ?? "";
                    LatestQuark = r.quark ?? "";
                    LatestPanCode = r.panCode ?? "";
                    LatestQuarkCode = r.quarkCode ?? "";
                    LatestEngine = r.engine ?? "";
                    EngineHasNew = engNew;
                    LatestUrl = r.url;
                    LatestSha = r.sha;
                    LatestSize = r.size;
                    StatusText = "发现新版本 v" + VerLabel(r.ver, r.rev) + "，正在下载…";
                    Progress = 0;
                }
                Log("check: found v" + r.ver + ".r" + r.rev + " -> " + r.url);
                Fire();
                string err;
                bool ok = Download(r.url, r.sha, r.size, out err);
                if (ok)
                {
                    lock (gate) { StatusText = "新版本 v" + VerLabel(LatestVer, LatestRev) + " 已下载并通过校验"; LastError = ""; }
                    Log("downloaded v" + r.ver + ".r" + r.rev + " ok");
                    try { Hud.SetTrayUpdateLabel("发现新版本 v" + VerLabel(r.ver, r.rev) + "，点击更新…"); } catch { }
                    if (notifyWhenDone)
                    {
                        try
                        {
                            Hud.TrayTip("GtaSub 更新",
                                "发现新版本 v" + VerLabel(r.ver, r.rev) + "，已下载完成。\n点击这个气泡，或右键托盘图标 →「检查更新…」安装。");
                        }
                        catch { }
                    }
                }
                else
                {
                    lock (gate) { LastError = err; StatusText = "下载失败：" + err; }
                    Log("download failed: " + err);
                }
            }
            catch (Exception ex)
            {
                lock (gate) { LastError = ex.Message; StatusText = "检查失败：" + ex.Message; }
            }
            finally
            {
                lock (gate) { working = false; }
                Fire();
            }
        });
        th.IsBackground = true;
        th.Start();
    }

    public static void AutoCheckOnStartup()
    {
        try
        {
            if (!AutoCheck) return;
            if (FeedEffective.Length == 0) return;
            // 启动后缓 6 秒再查，别和启动时的引擎/采集抢
            var t = new System.Windows.Forms.Timer { Interval = 6000 };
            t.Tick += delegate
            {
                try { t.Stop(); t.Dispose(); } catch { }
                CheckAndDownloadAsync(true);
            };
            t.Start();
        }
        catch { }
    }

    // ---------------- 应用已下载的更新 ----------------
    public static bool PendingValid(out string ver, out int rev, out string notes, out string page)
    {
        ver = ""; rev = 0; notes = ""; page = "";
        try
        {
            if (!File.Exists(UpdateExe) || !File.Exists(UpdateMeta)) return false;
            var ser = new JavaScriptSerializer { MaxJsonLength = 2 * 1024 * 1024 };
            var d = ser.Deserialize<Dictionary<string, object>>(File.ReadAllText(UpdateMeta, Encoding.UTF8));
            if (d == null) return false;
            string sha = DStr(d, "sha256"); ver = DStr(d, "version"); notes = DStr(d, "notes"); page = DStr(d, "page");
            int rv;
            if (int.TryParse(DStr(d, "rev", "revision", "build"), NumberStyles.Integer, CultureInfo.InvariantCulture, out rv) && rv > 0) rev = rv;
            if (sha.Length == 0 || ver.Length == 0) return false;
            if (!Sha256Of(UpdateExe).Equals(sha, StringComparison.OrdinalIgnoreCase)) return false;
            return true;
        }
        catch { return false; }
    }

    public static void DeletePending()
    {
        try { if (File.Exists(UpdateExe)) File.Delete(UpdateExe); } catch { }
        try { if (File.Exists(UpdateMeta)) File.Delete(UpdateMeta); } catch { }
        lock (gate) { Ready = false; }
        Fire();
    }

    static bool SwapInPlace(string exe, out string err)
    {
        err = "";
        try
        {
            string old = exe + ".old";
            try { if (File.Exists(old)) File.Delete(old); } catch { }
            try { File.Move(exe, old); }
            catch (Exception ex) { err = "旧版改不了名：" + ex.Message; return false; }
            try { File.Move(UpdateExe, exe); }
            catch (Exception ex)
            {
                try { File.Move(old, exe); } catch { }
                err = "新版放不进去：" + ex.Message;
                return false;
            }
            try { if (File.Exists(UpdateMeta)) File.Delete(UpdateMeta); } catch { }
            Log("swapped -> " + exe);
            return true;
        }
        catch (Exception ex) { err = ex.Message; return false; }
    }

    static string QuoteArg(string a)
    {
        if (a == null) a = "";
        return "\"" + a.Replace("\"", "\\\"") + "\"";
    }

    // 用隐藏的 cmd 等本进程退出后再拉起新 exe（ping 当延时，不闪黑框）
    static void RestartSelf(string exe, string[] args)
    {
        try
        {
            string argline = "";
            if (args != null) for (int i = 0; i < args.Length; i++) argline += " " + QuoteArg(args[i]);
            string cmd = "/c ping -n 4 127.0.0.1 >nul & start \"\" " + QuoteArg(exe) + argline;
            var psi = new ProcessStartInfo("cmd.exe", cmd);
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.WindowStyle = ProcessWindowStyle.Hidden;
            Process.Start(psi);
        }
        catch (Exception ex) { Log("restart failed: " + ex.Message); }
    }

    // 启动时调用：上次下好的更新还在 → 换文件 + 拉起新版，返回 true 表示本进程应直接退出
    public static bool ApplyPendingAtStartup(string[] args)
    {
        try
        {
            string old = ExePath + ".old";
            try { if (File.Exists(old)) File.Delete(old); } catch { }
        }
        catch { }
        string ver, notes, page;
        int rev;
        if (!PendingValid(out ver, out rev, out notes, out page))
        {
            // 留着的残件（校验失败/旧版）：清掉，别每次都白扫一遍
            try { if (File.Exists(UpdateExe) || File.Exists(UpdateMeta)) { try { File.Delete(UpdateExe); } catch { } try { File.Delete(UpdateMeta); } catch { } } } catch { }
            return false;
        }
        if (!IsNewer(ver, rev, Program.Ver, Program.Rev))
        {
            try { DeletePending(); } catch { }
            return false;
        }
        string exe = ExePath;
        string err;
        if (!SwapInPlace(exe, out err))
        {
            Log("startup apply failed: " + err);
            return false;   // 保留原样继续正常启动，文件还在下回再试
        }
        Log("startup applied v" + VerLabel(ver, rev));
        RestartSelf(exe, args);
        return true;
    }

    // 对话框里点「立即更新并重启」：换文件 + 拉起新版；成功后调用方退出本进程
    public static bool ApplyPendingNow(out string err)
    {
        err = "";
        string ver, notes, page;
        int rev;
        if (!PendingValid(out ver, out rev, out notes, out page)) { err = "更新文件不见了或校验没通过，请重新检查更新"; return false; }
        if (!IsNewer(ver, rev, Program.Ver, Program.Rev)) { err = "更新包不比当前版本新，请重新检查更新"; return false; }
        string exe = ExePath;
        if (!SwapInPlace(exe, out err)) return false;
        Log("manual applied v" + VerLabel(ver, rev));
        RestartSelf(exe, StartupArgs);
        return true;
    }
}

// 检查更新对话框（沿用设置面板的浅/深主题；打开即自动查一次）
static class UpdUI
{
    static Form live;
    static Label lCur, lLatest, lStatus, lEngine;
    static TextBox tNotes;
    static LinkLabel lPan, lQuark, lAbout;
    static string panUrl = "", quarkUrl = "", panCode = "", quarkCode = "";
    static CheckBox cAuto;
    static Button bCheck, bApply;

    public static void Show(Form owner)
    {
        Form f = Build(owner);
        live = f;
        try { Upd.Changed += OnChanged; } catch { }
        try
        {
            f.ShowDialog(owner != null && owner.Visible ? owner : null);
        }
        finally
        {
            try { Upd.Changed -= OnChanged; } catch { }
            live = null;
            SaveFields();
        }
    }

    static void SaveFields()
    {
        try
        {
            if (cAuto != null) Upd.AutoCheck = cAuto.Checked;
            Program.SaveUpdatePrefsNow();
        }
        catch { }
    }

    static void OnChanged()
    {
        var f = live;
        if (f == null || f.IsDisposed) return;
        try { if (f.IsHandleCreated) f.BeginInvoke((Action)delegate { RefreshUi(); }); }
        catch { }
    }

    static void RefreshUi()
    {
        if (live == null || live.IsDisposed) return;
        try
        {
            bool has = Upd.HasNew && !string.IsNullOrEmpty(Upd.LatestVer);
            if (has)
            {
                lLatest.Text = "v" + Upd.VerLabel(Upd.LatestVer, Upd.LatestRev) + (Upd.Ready ? "（已下载）" : "");
                string notes = Upd.LatestNotes ?? "";
                notes = notes.Replace("\r\n", "\n").Replace("\r", "\n").Replace("\n", "\r\n");
                if (notes.Length == 0) notes = "（这个版本没写更新说明）";
                if (tNotes.Text != notes) tNotes.Text = notes;
            }
            else if (Upd.Busy) lLatest.Text = "检查中…";
            else if (!string.IsNullOrEmpty(Upd.LastError)) lLatest.Text = "检查失败";
            else if (!string.IsNullOrEmpty(Upd.LatestVer) && !Upd.IsNewer(Upd.LatestVer, Upd.LatestRev, Program.Ver, Program.Rev)) lLatest.Text = "v" + Upd.VerLabel(Upd.LatestVer, Upd.LatestRev) + "（已是最新）";
            else if (lLatest.Text == "检查中…") lLatest.Text = "—";
            bApply.Enabled = Upd.Ready;
            bool busy = Upd.Busy;
            bCheck.Enabled = !busy;
            bCheck.Text = busy ? "检查中…" : "检查更新";
            string st = Upd.StatusText ?? "";
            if (busy && Upd.Progress >= 0 && Upd.Progress < 100) st = "正在下载新版本… " + Upd.Progress + "%";
            if (st.Length == 0) st = "点「检查更新」看看有没有新版本。";
            lStatus.Text = st;
            // 其他文件（插件引擎）版本：本机 engine-build.txt ↔ 清单 engine 字段
            string le = Upd.LocalEngine ?? "", re = Upd.LatestEngine ?? "";
            if (re.Length > 0)
            {
                if (le.Length == 0) lEngine.Text = "最新 " + re;
                else if (Upd.CompareEngineVer(re, le) > 0) lEngine.Text = "本机 " + le + " → 最新 " + re + "（有新版本）";
                else lEngine.Text = "本机 " + le + "（已是最新）";
            }
            else lEngine.Text = le.Length > 0 ? ("本机 " + le) : "未检测到（GameSub\\engine-build.txt）";
            // 深色主题的 AccentInk 是给亮底按钮用的近黑字，链接得用亮青（AccentSoft）才看得见
            Color lc = Theme2.IsDark ? Theme2.PAccentSoft : Theme2.PAccentInk;
            ApplyLinkColor(lPan, lc);
            ApplyLinkColor(lQuark, lc);
            ApplyLinkColor(lAbout, lc);
            // 网盘下载（整包/大文件）：清单 pan 没给就用内置默认链接
            string pn = (Upd.LatestPan ?? "").Trim();
            if (pn.Length == 0) pn = Upd.DefaultPanUrl;
            if (pn.StartsWith("http://") || pn.StartsWith("https://"))
            {
                panUrl = pn;
                string pc = (Upd.LatestPanCode ?? "").Trim();
                if (pc.Length == 0)
                {
                    try
                    {
                        var mp = Regex.Match(pn, @"[?&]pwd=([^&#]+)", RegexOptions.IgnoreCase);
                        if (mp.Success) pc = mp.Groups[1].Value.Trim();
                    }
                    catch { }
                }
                if (pc.Length == 0) pc = Upd.DefaultPanCode;
                panCode = pc;
                lPan.Text = "网盘下载（百度网盘，提取码 " + pc + "）";
                lPan.Visible = true;
            }
            else { panUrl = ""; panCode = ""; lPan.Visible = false; }
            // 夸克网盘下载：清单 quark 没给就用内置默认链接
            string qk = (Upd.LatestQuark ?? "").Trim();
            if (qk.Length == 0) qk = Upd.DefaultQuarkUrl;
            if (qk.StartsWith("http://") || qk.StartsWith("https://"))
            {
                quarkUrl = qk;
                string qc = (Upd.LatestQuarkCode ?? "").Trim();
                if (qc.Length == 0) qc = Upd.DefaultQuarkCode;
                quarkCode = qc;
                lQuark.Text = "夸克网盘下载（提取码 " + qc + "）";
                lQuark.Visible = true;
            }
            else { quarkUrl = ""; quarkCode = ""; lQuark.Visible = false; }
        }
        catch { }
    }

    static void ApplyLinkColor(LinkLabel l, Color c)
    {
        try { l.LinkColor = c; l.ActiveLinkColor = c; l.VisitedLinkColor = c; } catch { }
    }

    // 点网盘链接前把提取码塞进剪贴板，打开网页直接 Ctrl+V 就行
    static void CopyToClipboard(string s)
    {
        try
        {
            if (!string.IsNullOrEmpty(s)) Clipboard.SetText(s.Trim());
        }
        catch { }
    }

    public static Form Build(Form owner)
    {
        float s = 1f;
        try
        {
            var wa = Screen.PrimaryScreen.WorkingArea;
            s = UiScale.Compute(wa, owner != null ? UiScale.Dpi(owner) : 96f);
        }
        catch { s = 1f; }
        if (s < 0.85f) s = 0.85f;
        if (s > 1.8f) s = 1.8f;
        Func<int, int> S = delegate(int v) { return (int)Math.Round(v * s); };

        var f = new Form();
        f.Text = "检查更新";
        f.FormBorderStyle = FormBorderStyle.FixedDialog;
        f.StartPosition = FormStartPosition.CenterScreen;
        f.MaximizeBox = false;
        f.MinimizeBox = false;
        f.ShowInTaskbar = false;
        f.ClientSize = new Size(S(500), S(412));
        f.Font = owner != null ? owner.Font : new Font("Microsoft YaHei UI", 9f);
        live = f;
        panUrl = "";
        quarkUrl = "";
        panCode = "";
        quarkCode = "";

        Func<string, int, int, int, int, Label> MkL = delegate(string txt, int x, int y, int w, int h)
        {
            var l = new Label
            {
                Text = txt, AutoSize = false,
                Bounds = new Rectangle(S(x), S(y), S(w), S(h)),
                TextAlign = ContentAlignment.MiddleLeft,
                Font = f.Font
            };
            f.Controls.Add(l);
            return l;
        };

        MkL("当前版本", 16, 14, 70, 22);
        lCur = MkL("v" + Program.Ver + (Program.Rev > 0 ? " r" + Program.Rev : ""), 92, 14, 110, 22);
        lCur.Font = new Font(f.Font, FontStyle.Bold);

        // 关于：B站主页 + 仓库 + 上游仓库（同一行右对齐，各项分别可点）
        string aboutText = "B站主页 · GitHub 仓库 · 上游仓库";
        lAbout = new LinkLabel
        {
            Text = aboutText,
            AutoSize = false,
            Bounds = new Rectangle(S(206), S(14), S(278), S(22)),
            TextAlign = ContentAlignment.MiddleRight,
            Font = f.Font
        };
        try
        {
            lAbout.Links.Clear();
            lAbout.Links.Add(0, 4, Upd.BiliUrl);
            int gi = aboutText.IndexOf("GitHub", StringComparison.Ordinal);
            int up = aboutText.IndexOf("上游仓库", StringComparison.Ordinal);
            if (gi >= 0)
            {
                int glen = up > gi ? (up - 3 - gi) : (aboutText.Length - gi);
                lAbout.Links.Add(gi, glen, Upd.RepoUrl);
            }
            if (up >= 0) lAbout.Links.Add(up, 4, Upd.UpstreamUrl);
            lAbout.LinkClicked += delegate(object s3, LinkLabelLinkClickedEventArgs e3)
            {
                try
                {
                    string u = e3.Link.LinkData as string;
                    if (!string.IsNullOrEmpty(u)) System.Diagnostics.Process.Start(u);
                }
                catch { }
            };
        }
        catch { }
        f.Controls.Add(lAbout);

        MkL("最新版本", 16, 40, 70, 22);
        lLatest = MkL("还没检查", 92, 40, 392, 22);

        MkL("插件引擎", 16, 66, 70, 22);
        lEngine = MkL("—", 92, 66, 392, 22);

        MkL("更新说明", 16, 94, 70, 22);
        tNotes = new TextBox
        {
            Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.None,
            Bounds = new Rectangle(S(16), S(118), S(468), S(120)),
            Font = f.Font, BorderStyle = BorderStyle.FixedSingle
        };
        f.Controls.Add(tNotes);

        lStatus = new Label
        {
            Text = "", AutoSize = false,
            Bounds = new Rectangle(S(16), S(244), S(468), S(44)),
            TextAlign = ContentAlignment.TopLeft,
            Font = f.Font
        };
        f.Controls.Add(lStatus);

        lPan = new LinkLabel
        {
            Text = "",
            AutoSize = false,
            Bounds = new Rectangle(S(16), S(290), S(468), S(20)),
            TextAlign = ContentAlignment.MiddleLeft,
            Font = f.Font,
            Visible = false
        };
        lPan.LinkClicked += delegate
        {
            try
            {
                CopyToClipboard(panCode);
                if (panUrl.Length > 0) System.Diagnostics.Process.Start(panUrl);
            }
            catch { }
        };
        f.Controls.Add(lPan);

        lQuark = new LinkLabel
        {
            Text = "",
            AutoSize = false,
            Bounds = new Rectangle(S(16), S(310), S(468), S(20)),
            TextAlign = ContentAlignment.MiddleLeft,
            Font = f.Font,
            Visible = false
        };
        lQuark.LinkClicked += delegate
        {
            try
            {
                CopyToClipboard(quarkCode);
                if (quarkUrl.Length > 0) System.Diagnostics.Process.Start(quarkUrl);
            }
            catch { }
        };
        f.Controls.Add(lQuark);

        cAuto = new CheckBox
        {
            Text = "启动时自动检查更新",
            AutoSize = false,
            Bounds = new Rectangle(S(14), S(334), S(260), S(24)),
            Checked = Upd.AutoCheck,
            Font = f.Font
        };
        f.Controls.Add(cAuto);

        Func<string, int, int, int, int, Button> MkB = delegate(string txt, int x, int y, int w, int h)
        {
            var b = new Button
            {
                Text = txt,
                Bounds = new Rectangle(S(x), S(y), S(w), S(h)),
                FlatStyle = FlatStyle.Flat,
                UseVisualStyleBackColor = false,
                Font = f.Font
            };
            f.Controls.Add(b);
            return b;
        };
        bCheck = MkB("检查更新", 16, 366, 110, 30);
        bApply = MkB("立即更新并重启", 136, 366, 150, 30);
        var bClose = MkB("关闭", 402, 366, 82, 30);

        bClose.Click += delegate { try { f.Close(); } catch { } };
        f.CancelButton = bClose;

        bCheck.Click += delegate
        {
            SaveFields();
            if (Upd.Busy) return;
            // 磁盘上有校验通过的待装更新就别清状态
            string pvx, pnx, pgx;
            int prvx;
            Upd.Ready = Upd.PendingValid(out pvx, out prvx, out pnx, out pgx) && Upd.IsNewer(pvx, prvx, Program.Ver, Program.Rev);
            if (!Upd.Ready) Upd.HasNew = false;
            lLatest.Text = "检查中…";
            if (!Upd.Ready) tNotes.Text = "";
            Upd.CheckAndDownloadAsync(false);
        };

        bApply.Click += delegate
        {
            if (!Upd.Ready || Upd.Busy) return;
            string err;
            if (!Upd.ApplyPendingNow(out err))
            {
                try { MessageBox.Show(f, "更新没换成：" + err + "\n\n点「检查更新」重新下载一次。", "检查更新"); } catch { }
                return;
            }
            try { f.Hide(); } catch { }
            try { Hud.QuitApp(); } catch { Application.Exit(); }
        };

        // 初始状态：先看磁盘上有没有上次下好的
        string pv, pn, pg;
        int pr;
        if (Upd.PendingValid(out pv, out pr, out pn, out pg) && Upd.IsNewer(pv, pr, Program.Ver, Program.Rev))
        {
            Upd.LatestVer = pv;
            Upd.LatestRev = pr;
            Upd.LatestNotes = pn;
            Upd.LatestPage = pg;
            Upd.HasNew = true;
            Upd.Ready = true;
            Upd.StatusText = "新版本 v" + Upd.VerLabel(pv, pr) + " 已下载并通过校验，点「立即更新并重启」生效。";
        }
        else if (!string.IsNullOrEmpty(Upd.StatusText) && Upd.HasNew)
        {
            // 保留启动时自动检查拿到的结果
        }
        else
        {
            Upd.Ready = false;
            if (Upd.FeedEffective.Length == 0)
                Upd.StatusText = "更新地址没配置，暂时无法检查更新。";
        }

        try { Theme2.Prepare(f); } catch { }

        // 打开就查一次（地址已配置、没在跑也没现成更新时）
        try
        {
            f.Shown += delegate { RefreshUi(); };
            if (Upd.FeedEffective.Length > 0 && !Upd.Busy && !Upd.Ready && !Upd.HasNew)
            {
                var t = new System.Windows.Forms.Timer { Interval = 200 };
                t.Tick += delegate
                {
                    try { t.Stop(); t.Dispose(); } catch { }
                    try
                    {
                        if (live == null || live.IsDisposed) return;
                        RefreshUi();
                        if (!Upd.Busy && !Upd.Ready && Upd.FeedEffective.Length > 0) Upd.CheckAndDownloadAsync(false);
                    }
                    catch { }
                };
                t.Start();
                f.FormClosed += delegate { try { t.Stop(); t.Dispose(); } catch { } };
            }
        }
        catch { }
        return f;
    }
}