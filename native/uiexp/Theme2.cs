// Theme2 —— 实验版：自绘标题栏 + 圆角卡片（不依赖群组控件自带绘制）
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

static class Theme2
{
    struct Pal
    {
        public Color WinBg, CardBg, CardBorder, CapBg, TextMain, TextDim;
        public Color BtnBg, BtnBorder, BtnHover, BtnDown, FieldBg, FieldFg, Accent;
        // 输入框和滑条槽的描边：浅色下输入框是纯白，和卡片同色，边框必须比按钮边框深一级才看得见。
        public Color FieldBorder;
        // 选中/强调件的两级色：Soft 是底、Ink 是字和边。
        // 深色主题用"亮青底+近黑字"，浅色主题必须反过来用"浅青底+深青字"，
        // 否则深青实心块压在浅色界面上会像从深色主题里剪出来的。
        public Color AccentSoft, AccentInk;
    }

    static Pal Dark = new Pal
    {
        WinBg = Color.FromArgb(0x0D, 0x11, 0x17),
        CardBg = Color.FromArgb(0x16, 0x1B, 0x22),
        CardBorder = Color.FromArgb(0x30, 0x36, 0x3D),
        CapBg = Color.FromArgb(0x16, 0x1B, 0x22),
        TextMain = Color.FromArgb(0xE6, 0xED, 0xF3),
        TextDim = Color.FromArgb(0x8B, 0x94, 0x9E),
        BtnBg = Color.FromArgb(0x21, 0x26, 0x2D),
        BtnBorder = Color.FromArgb(0x30, 0x36, 0x3D),
        BtnHover = Color.FromArgb(0x2D, 0x33, 0x3B),
        BtnDown = Color.FromArgb(0x1A, 0x1F, 0x26),
        FieldBg = Color.FromArgb(0x0D, 0x11, 0x17),
        FieldFg = Color.FromArgb(0xE6, 0xED, 0xF3),
        FieldBorder = Color.FromArgb(0x30, 0x36, 0x3D),
        Accent = Color.FromArgb(0x2D, 0xD4, 0xBF),
        // 深色：亮青实心底 + 近黑字（Radix teal4 那种亮底配深字）
        AccentSoft = Color.FromArgb(0x2D, 0xD4, 0xBF),
        AccentInk = Color.FromArgb(0x08, 0x14, 0x16)
    };

    // 浅色不自己编，直接照两套成熟规范取值：
    //   中性层（窗底/卡片/边框/文字）= Catppuccin Latte 官方调色板
    //     base #EFF1F5 画布 · mantle #E6E9EF 次级面 · crust #DCE0E8 更深一级
    //     surface0 #CCD0DA 边框 · surface1 #BCC0CC 按下 · text #4C4F69 · subtext0 #6C6F85
    //     Catppuccin 官方对 Latte 的说明就是"卡片用纯白，从 base 画布上浮起来"，正合此处。
    //   强调层 = Radix Colors 的 teal 阶梯（每级都有明确语义）
    //     teal3 #E7F9F5 浅底 · teal6 #AFDFD7 浅底描边 · teal9 #12A594/teal11 #067A6F 实色与可读字
    static Pal Light = new Pal
    {
        WinBg = Color.FromArgb(0xEF, 0xF1, 0xF5),        // Latte base
        CardBg = Color.FromArgb(0xFF, 0xFF, 0xFF),       // 纯白卡片
        CardBorder = Color.FromArgb(0xCC, 0xD0, 0xDA),   // Latte surface0
        CapBg = Color.FromArgb(0xE6, 0xE9, 0xEF),        // Latte mantle
        TextMain = Color.FromArgb(0x4C, 0x4F, 0x69),     // Latte text
        TextDim = Color.FromArgb(0x6C, 0x6F, 0x85),      // Latte subtext0
        BtnBg = Color.FromArgb(0xE6, 0xE9, 0xEF),        // Latte mantle
        BtnBorder = Color.FromArgb(0xCC, 0xD0, 0xDA),    // Latte surface0
        BtnHover = Color.FromArgb(0xDC, 0xE0, 0xE8),     // Latte crust
        BtnDown = Color.FromArgb(0xBC, 0xC0, 0xCC),      // Latte surface1
        FieldBg = Color.FromArgb(0xFF, 0xFF, 0xFF),
        FieldFg = Color.FromArgb(0x4C, 0x4F, 0x69),
        FieldBorder = Color.FromArgb(0xBC, 0xC0, 0xCC),  // Latte surface1
        Accent = Color.FromArgb(0x17, 0x92, 0x99),       // Latte teal
        AccentSoft = Color.FromArgb(0xE7, 0xF9, 0xF5),   // Radix teal3
        AccentInk = Color.FromArgb(0x06, 0x7A, 0x6F)     // Radix teal11
    };

    public static bool IsDark = false;
    public static event Action Changed;   // 主题切换完成（深↔浅）后通知外面自己刷一遍配色
    static Pal cur;

    // 给"面板自己新建的控件"用的调色出口（页签、底部按钮这类 Tab 重排时临时建的控件，
    // 主题的自动套色是按旧控件缓存算的，新控件直接问调色板最稳）
    public static Color PBtnBg { get { return cur.BtnBg; } }
    public static Color PBtnFg { get { return cur.TextMain; } }
    public static Color PBtnBorder { get { return cur.BtnBorder; } }
    public static Color PAccentSoft { get { return cur.AccentSoft; } }
    public static Color PAccentInk { get { return cur.AccentInk; } }
    public static Color PWinBg { get { return cur.WinBg; } }
    public static Color PCardBg { get { return cur.CardBg; } }
    public static Color PBtnFgDim { get { return cur.TextDim; } }

    static readonly List<Form> done = new List<Form>();
    static readonly HashSet<Form> prepared = new HashSet<Form>();
    static readonly HashSet<Form> built = new HashSet<Form>();
    static readonly HashSet<Control> carded = new HashSet<Control>();
    static readonly HashSet<Control> rounded = new HashSet<Control>();
    static readonly HashSet<Control> wired = new HashSet<Control>();
    static readonly HashSet<Form> hooked = new HashSet<Form>();
    static readonly Dictionary<Control, Color> origBg = new Dictionary<Control, Color>();
    static readonly Dictionary<Control, Color> origFg = new Dictionary<Control, Color>();
    static Timer watch;
    static string iniPath;

    static Font TitleFont = new Font("Microsoft YaHei UI", 10.5f, FontStyle.Bold);

    public static void Enable()
    {
        iniPath = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "theme.ini");
        try
        {
            if (File.Exists(iniPath)) IsDark = File.ReadAllText(iniPath).Contains("dark=1");
        }
        catch { }
        cur = IsDark ? Dark : Light;
        // 关键：在所有窗口"将要显示"的那一刻立刻套色，而不是靠 20ms 轮询。
        // 轮询那版每个对话框都要先白一下（最多 20ms 才被套上），窗口越大白得越明显，
        // 这就是"不同设置窗口闪的样子还不一样"的直接原因。
        try { Application.AddMessageFilter(new ShowFilter()); } catch { }
        watch = new Timer { Interval = 20 };
        watch.Tick += delegate { try { Sweep(); } catch { } };
        watch.Start();
    }

    static bool inFilter;

    sealed class ShowFilter : IMessageFilter
    {
        public bool PreFilterMessage(ref Message m)
        {
            if (m.Msg == 0x0018 && (int)m.WParam != 0) // WM_SHOWWINDOW，显示之前
            {
                if (inFilter) return false;
                var f = Control.FromHandle(m.HWnd) as Form;
                if (f != null)
                {
                    inFilter = true;
                    try { AutoApply(f); } catch (Exception ex) { Log("FILTERFAIL :: " + ex.GetType().Name + " :: " + ex.Message + " :: " + (ex.StackTrace ?? "")); }
                    inFilter = false;
                }
            }
            return false;
        }
    }

    static void AutoApply(Form f)
    {
        if (f == null || f.IsDisposed) return;
        if (done.Contains(f)) return;
        string tn = f.GetType().Name;
        if (tn == "Hud" || tn == "MusicHud" || tn == "GuideForm" || tn == "DiagBar") return;
        done.Add(f);
        // 所有经 Show 出现的窗（弹窗+引擎直开的主面板）统一走"隐形→画完→一步显形"：
        // WM_SHOWWINDOW 是 PreFilter，在窗口画第一帧之前——此刻把 Opacity 压到 0
        // （用 WinForms 自己的属性管，不会被 Show 清掉），套完色、画好再显形。
        // 录屏 5.52s 那帧的半透明白影就是弹窗"先画白再套色"造成的，这招直接掐掉。
        // ★ 但已经 Prepare() 过的弹窗（首帧实测已 0% 白）绝不能再压 Opacity：
        //   半透明叠加 WS_EX_COMPOSITED 会让文字下面残留白块，还会造成"正在加载"的空窗感。
        //   对它们只补一次色即可，直接以成品显示。
        if (!IsPrepared(f))
        {
            try { f.Opacity = 0; } catch { }
            try { Apply(f); } catch (Exception ex) { Log("AUTOFAIL " + tn + " :: " + ex.GetType().Name + " :: " + ex.Message + " :: " + (ex.StackTrace ?? "")); }
            ScheduleRestyle(f);
            ScheduleReveal(f);
        }
        else
        {
            // Prepare 过的窗：首帧已是深色成品，所以不压 Opacity（避免"加载感"和字下白块）。
            // 但像「设置…」这种在显示后还继续补建控件（LayoutPanels/折叠展开）的大窗，
            // Prepare 只快照到显示那一刻已有的部分，后建的会露白——所以仍要挂 ScheduleRestyle
            // 在 8ms 内追色。简单窗（调整字幕）首帧全深，追色循环空转几拍即停，无副作用。
            try { Apply(f); } catch { }
            ScheduleRestyle(f);
        }
    }

    static void ScheduleReveal(Form f)
    {
        try
        {
            var t = new Timer { Interval = 16 };
            int n = 0;
            t.Tick += delegate
            {
                n++;
                try
                {
                    if (f.IsDisposed) { t.Stop(); t.Dispose(); return; }
                    // 显形门槛提高：不光"画出来了"，还要"没有大片白"（mean<165）。
                    // 之前画到一半（白底没被套色盖完）就露出，正是你看到的整窗白闪。
                    if (n >= 3 && (n >= 120 || SurfaceSettled(f)))
                    {
                        f.Opacity = 1;
                        t.Stop(); t.Dispose();
                    }
                }
                catch { try { f.Opacity = 1; t.Stop(); t.Dispose(); } catch { } }
            };
            t.Start();
        }
        catch { try { f.Opacity = 1; } catch { } }
    }

    // 探针：已成型且非白底（弹窗显形专用）
    static bool SurfaceSettled(Form f)
    {
        try
        {
            int w = f.Width, h = f.Height;
            if (w <= 20 || h <= 20) return false;
            if (w > 1600) w = 1600; if (h > 1200) h = 1200;
            var bmp = new Bitmap(w, h);
            using (var g = Graphics.FromImage(bmp))
            {
                IntPtr hdc = g.GetHdc();
                try { PrintWindow(f.Handle, hdc, 0); } finally { g.ReleaseHdc(hdc); }
            }
            long sum = 0, sum2 = 0; int n = 0;
            for (int y = 8; y < h - 8; y += 9)
                for (int x = 8; x < w - 8; x += 9)
                {
                    Color c = bmp.GetPixel(x, y);
                    int l = (c.R * 30 + c.G * 59 + c.B * 11) / 100;
                    sum += l; sum2 += (long)l * l; n++;
                }
            bmp.Dispose();
            if (n == 0) return false;
            double mean = (double)sum / n;
            double var = (double)sum2 / n - mean * mean;
            bool ok = var > 140 && mean < 165;
            Log("settleProbe var=" + (int)var + " mean=" + (int)mean + " ok=" + ok);
            return ok;
        }
        catch { return false; }
    }

    static void ScheduleRestyle(Form f)
    {
        try
        {
            // 8ms 一补：下拉框这类原生控件首帧露白最多存活 8ms，肉眼不可见
            var t = new Timer { Interval = 8 };
            int n = 0;
            t.Tick += delegate
            {
                n++;
                try
                {
                    // 未显形的窗别提前停：构造期 Visible=false 是常态
                    if (n > 150 || f.IsDisposed) { t.Stop(); t.Dispose(); return; }
                    ApplyColors(f);
                }
                catch { try { t.Stop(); t.Dispose(); } catch { } }
            };
            t.Start();
        }
        catch { }
    }

    static void Sweep()
    {
        FormCollection forms;
        try { forms = Application.OpenForms; } catch { return; }
        for (int i = 0; i < forms.Count; i++)
        {
            Form f = null;
            try { f = forms[i]; } catch { }
            if (f == null || f.IsDisposed || !f.IsHandleCreated) continue;
            string tn = f.GetType().Name;
            if (tn == "Hud" || tn == "MusicHud" || tn == "GuideForm" || tn == "DiagBar") continue;
            if (done.Contains(f))
            {
                // 已处理过的窗：盯着控件树，数量一变（行内展开/异步补建的控件）就整窗补一次色。
                // 之前 done 名单把窗永久放行，「歌词微调 ▾」当场新建的一批控件没人套色，
                // 就是用户看到的"字上的白块"。只在结构变化时补，避免每 20ms 重绘闪烁。
                try
                {
                    int now = CountControls(f);
                    int last;
                    if (treeCount.TryGetValue(f, out last) && now != last)
                    {
                        treeCount[f] = now;
                        try { ApplyColors(f); } catch { }
                    }
                    else if (!treeCount.ContainsKey(f)) treeCount[f] = now;
                }
                catch { }
                continue;
            }
            // 关键修复：弹窗在构造阶段（还没 Show）就被本定时器先登记，之前这里只 Apply
            // 不压隐形，导致随后的 WM_SHOWWINDOW 撞上 done 直接放行 → 整窗白闪复活。
            // 现在未可见的窗一律先压 Opacity=0 再排显形，构造期间也不会露白。
            if (!IsMainPanel(f) && !f.Visible)
            {
                done.Add(f);
                try { f.Opacity = 0; } catch { }
                try { Apply(f); } catch { }
                try { ScheduleRestyle(f); } catch { }
                try { ScheduleReveal(f); } catch { }
                continue;
            }
            done.Add(f);
            try { treeCount[f] = CountControls(f); } catch { }
            try { Apply(f); } catch { }
            if (!IsMainPanel(f)) { try { ScheduleRestyle(f); } catch { } }
        }
    }

    static readonly Dictionary<Form, int> treeCount = new Dictionary<Form, int>();

    static int CountControls(Control root)
    {
        int c = 0;
        try
        {
            foreach (Control k in root.Controls)
            {
                c++;
                if (k.HasChildren) c += CountControls(k);
            }
        }
        catch { }
        return c;
    }

    // 弹窗显式预处理：在 ShowDialog 之前调用——此刻全部控件已建好但一帧都没画。
    // 关键：弹窗和主面板同源（都是 WinForms Form），主面板能根治白闪靠的是
    // "Opacity=0 完全隐身 -> 画完 -> 一步显形"；弹窗之前漏了这步，只套色不隐身，
    // DWM 在首帧合成时仍会拿窗口类的白底补一帧，这就是你看到的闪白。
    public static void Prepare(Form f)
    {
        if (f == null || f.IsDisposed) return;
        try { prepared.Add(f); } catch { }
        try { if (!done.Contains(f)) done.Add(f); } catch { }
        try { Apply(f); } catch { }
        try { RevealOnShown(f); } catch { }
    }

    // 弹窗专用显形：先 Opacity=0（窗口存在但 DWM 完全不合成），Shown 之后等第一帧
    // WM_PAINT 画完再一步 Opacity=1。中间没有任何半透明帧，所以既没有白闪，
    // 也没有之前"字下白块/加载感"（那是半透明叠加 WS_EX_COMPOSITED 造成的）。
    static void RevealOnShown(Form f)
    {
        try { f.Opacity = 0; } catch { }
        Log("RevealOnShown arm op=0 " + f.GetType().Name + " vis=" + f.Visible);
        bool revealed = false;
        EventHandler onShown = null;
        onShown = delegate
        {
            try { f.Shown -= onShown; } catch { }
            Log("RevealOnShown shown " + f.GetType().Name + " op=" + f.Opacity + " vis=" + f.Visible);
            // Shown 之后用 BeginInvoke 排队：等当前消息批处理完（含第一帧绘制）再显形
            try
            {
                f.BeginInvoke((Action)delegate
                {
                    if (revealed) return;
                    revealed = true;
                    try { Application.DoEvents(); } catch { }
                    try { if (!f.IsDisposed) f.Opacity = 1; } catch { }
                    Log("RevealOnShown reveal " + f.GetType().Name);
                });
            }
            catch { if (!revealed) { revealed = true; try { f.Opacity = 1; } catch { } } }
            // 兜底：120ms 内没排上队列也强制显形，杜绝"卡住不出现"
            var t = new Timer { Interval = 120 };
            t.Tick += delegate
            {
                try { t.Stop(); t.Dispose(); } catch { }
                if (!revealed) { revealed = true; try { if (!f.IsDisposed) f.Opacity = 1; } catch { } Log("RevealOnShown fallback " + f.GetType().Name); }
            };
            t.Start();
        };
        f.Shown += onShown;
    }

    // 已 Prepare 的窗首帧就是深色成品，禁止 ShowFilter 再压 Opacity=0 等显形——
    // 那段时间窗是"半透明+WS_EX_COMPOSITED"状态，文字下面会残留白块（加载感），
    // 对它们只需要补套色，不需要隐形闸门。
    public static bool IsPrepared(Form f)
    {
        try { return f != null && prepared.Contains(f); } catch { return false; }
    }

    public static void Apply(Form f)
    {
        f.SuspendLayout();
        try
        {
            if (!built.Contains(f))
            {
                built.Add(f);
                Buffered(f);
                if (IsMainPanel(f)) BuildCaption(f);
                f.FormClosed += delegate { Cleanup(f); };
            }
            if (!hooked.Contains(f))
            {
                hooked.Add(f);
                f.Shown += delegate
                {
                    try { DarkCaption(f); } catch { }
                    try { ResyncEmbedded(f); } catch { }
                    try { ApplyColors(f); } catch { }
                };
            }
            // 无条件关 DWM 出现动画：录屏证据（5.52s 半透明白影）表明子弹窗走了 ShowDialog，
            // 进 Apply 时 Visible 已经是 true，原来加 !f.Visible 导致弹窗从没被关动画。
            SoftFade(f);
            ApplyColors(f);
            DarkCaption(f);
            HookErase(f);
        }
        finally { f.ResumeLayout(true); }
    }

    static bool IsMainPanel(Form f)
    {
        return f.GetType().Name == "SettingsForm";
    }

    // 窗口显示前把自己渲染成一张图当背景：第一帧就是完整成品，不露白
    static readonly HashSet<Form> preRendered = new HashSet<Form>();

    public static void SoftFade(Form f)
    {
        // 不再手动设 layered 属性——那会和 WinForms 自己的 Opacity 管理打架（实测 WinForms
        // 在 Show 时会把咱们手动加的 layered 位清掉，之前"看不见面板"就是这么来的）。
        // 这里只关 DWM 的窗口出现动画，并用返回值写日志，确认调用真的成功。
        try
        {
            IntPtr h = f.Handle;
            int on = 1;
            int r1 = DwmSetWindowAttribute(h, 3 /*DWMWA_TRANSITIONS_FORCEDISABLED*/, ref on, 4);
            int nb = -1;
            try { DwmSetWindowAttribute(h, 34 /*DWMWA_BORDER_COLOR*/, ref nb, 4); } catch { }
            try
            {
                System.IO.File.AppendAllText(
                    System.IO.Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "reveal.log"),
                    DateTime.Now.ToString("HH:mm:ss.fff") + " SoftFade " + f.GetType().Name + " dwm3=" + r1 + "\r\n");
            }
            catch { }
        }
        catch { }
    }

    // 面板画面已经画好之后调用：现在不透明度由 WinForms 的 Opacity 属性管理，这里不用动。
    public static void Reveal(Form f)
    {
        try { if (f != null && !f.IsDisposed) f.Opacity = 1; } catch { }
    }

    // 正式用的显示入口：用 WinForms 自己的 Opacity 管 layered（实测手动 SetWindowLong 加 layered
    // 位会在 Show 时被 WinForms 清掉，反而弄出看不见面板的坑）。流程：
    // 完全不可见 -> Show -> 消息泵转到窗口真的画出内容 -> Opacity 一步到 1。
    // 用户看到的只有"没有 -> 完整深色"，中间任何帧都不露。
    static readonly System.Diagnostics.Stopwatch swp = System.Diagnostics.Stopwatch.StartNew();
    public static void ShowRevealed(Form f)
    {
        long t0 = swp.ElapsedMilliseconds;
        bool painted = false;
        try
        {
            Log("ShowRevealed enter visible=" + f.Visible + " op=" + f.Opacity);
            f.Opacity = 0;
            f.Show();
            for (int i = 0; i < 80; i++)
            {
                Application.DoEvents();
                if (i >= 3 && SurfacePainted(f)) { painted = true; break; }
                System.Threading.Thread.Sleep(12);
            }
            Application.DoEvents();
            f.Opacity = 1;
            Log("ShowRevealed done painted=" + painted + " ms=" + (swp.ElapsedMilliseconds - t0));
        }
        catch (Exception ex)
        {
            try { f.Opacity = 1; if (!f.Visible) f.Show(); } catch { }
            Log("ShowRevealed EX " + ex.Message);
        }
    }

    // PrintWindow 抓窗口自身画面，判断内容画出来没有：没画完是空白(方差≈0)，画完后有文字卡片(方差大且偏暗)。
    static bool SurfacePainted(Form f)
    {
        try
        {
            int w = f.Width, h = f.Height;
            if (w <= 0 || h <= 0) return false;
            var bmp = new Bitmap(w, h);
            using (Graphics g = Graphics.FromImage(bmp))
            {
                IntPtr hdc = g.GetHdc();
                try { PrintWindow(f.Handle, hdc, 0); } finally { g.ReleaseHdc(hdc); }
            }
            long sum = 0, sum2 = 0; int n = 0;
            for (int y = 10; y < h - 10; y += 13)
                for (int x = 10; x < w - 10; x += 13)
                {
                    Color c = bmp.GetPixel(x, y);
                    int l = (c.R * 30 + c.G * 59 + c.B * 11) / 100;
                    sum += l; sum2 += (long)l * l; n++;
                }
            bmp.Dispose();
            if (n == 0) return false;
            double mean = (double)sum / n;
            double var = (double)sum2 / n - mean * mean;
            bool ok = var > 140 && mean < 210;
            Log("paintProbe var=" + (int)var + " mean=" + (int)mean + " ok=" + ok);
            return ok;
        }
        catch { return false; }
    }

    [DllImport("user32.dll")]
    static extern bool PrintWindow(IntPtr hWnd, IntPtr hdc, uint flags);

    static string LogPath()
    {
        return System.IO.Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "reveal.log");
    }
    static void Log(string s)
    {
        try { System.IO.File.AppendAllText(LogPath(), DateTime.Now.ToString("HH:mm:ss.fff ") + s + "\r\n"); } catch { }
    }

    public static void PreRender(Form f)
    {
        if (preRendered.Contains(f)) return;
        try
        {
            f.CreateControl();
            int w = f.ClientSize.Width, h = f.ClientSize.Height;
            if (w <= 0 || h <= 0) return;
            var bmp = new Bitmap(w, h);
            f.DrawToBitmap(bmp, new Rectangle(0, 0, w, h));
            // 未显示的窗口画不出内容时会得到一张近白的空图，这种就不能拿来当背景
            bool ok = false;
            try
            {
                long sum = 0; int cnt = 0;
                for (int y = 0; y < h; y += 6)
                    for (int x = 0; x < w; x += 6)
                    {
                        Color c = bmp.GetPixel(x, y);
                        sum += (c.R + c.G + c.B) / 3; cnt++;
                    }
                ok = cnt > 0 && (sum / cnt) < 170;
            }
            catch { }
            if (!ok) { try { bmp.Dispose(); } catch { } return; }
            // 看一眼渲染结果是不是真的画上了（调试用，正式版可去掉）
            try
            {
                string dbg = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "GtaSubThemeProbe.png");
                bmp.Save(dbg, System.Drawing.Imaging.ImageFormat.Png);
            }
            catch { }
            preRendered.Add(f);
            f.BackgroundImage = bmp;
            f.BackgroundImageLayout = ImageLayout.None;
            // 控件都画好之后把临时背景撤掉（撤之前画面已经完全一致）
            f.Shown += delegate
            {
                var t = new Timer { Interval = 900 };
                t.Tick += delegate
                {
                    t.Stop();
                    t.Dispose();
                    try
                    {
                        if (f.IsDisposed) return;
                        f.BackgroundImage = null;
                        preRendered.Remove(f);
                        f.Invalidate(true);
                    }
                    catch { }
                };
                t.Start();
            };
        }
        catch { }
    }

    static void Cleanup(Form f)
    {
        done.Remove(f);
        built.Remove(f);
        hooked.Remove(f);
        EraseFix ef;
        if (EraseFix.Map.TryGetValue(f, out ef))
        {
            try { ef.ReleaseHandle(); } catch { }
            EraseFix.Map.Remove(f);
        }
        try { DropCarded(f.Controls); } catch { }
        try { ForgetOrig(f); } catch { }
        try
        {
            var dead = new List<TrackBar>();
            foreach (KeyValuePair<TrackBar, SkinTrack> kv in tracks)
                if (kv.Key.IsDisposed || kv.Value.IsDisposed) dead.Add(kv.Key);
            for (int i = 0; i < dead.Count; i++) tracks.Remove(dead[i]);
        }
        catch { }
    }

    // 窗体关了（子弹窗都是新建/销毁）：把它自己的控件从 origBg/origFg 里摘掉，
    // 否则这两张表会一直攥着已销毁的控件。只按本窗控件逐个 Remove，不做 Clear——
    // 主面板是单例、走 Hide() 不触发 FormClosed，它的原始色记录不能被误删。
    static void ForgetOrig(Control root)
    {
        if (root == null) return;
        int n;
        try { n = root.Controls.Count; } catch { return; }
        for (int i = 0; i < n; i++)
        {
            Control c = null;
            try { c = root.Controls[i]; } catch { }
            if (c == null) continue;
            origBg.Remove(c);
            origFg.Remove(c);
            if (c.HasChildren) ForgetOrig(c);
        }
    }

    static void DropCarded(Control.ControlCollection cs)
    {
        if (cs == null) return;
        for (int i = 0; i < cs.Count; i++)
        {
            Control c = cs[i];
            carded.Remove(c);
            rounded.Remove(c);
            wired.Remove(c);
            if (c.Controls != null && c.Controls.Count > 0) DropCarded(c.Controls);
        }
    }

    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int val, int size);

    [DllImport("user32.dll")]
    static extern bool SetWindowPos(IntPtr hWnd, IntPtr after, int x, int y, int cx, int cy, uint flags);

    [DllImport("user32.dll")]
    static extern bool GetClientRect(IntPtr hWnd, out RECT r);

    [DllImport("user32.dll")]
    static extern int FillRect(IntPtr hdc, ref RECT r, IntPtr brush);

    [DllImport("gdi32.dll")]
    static extern IntPtr CreateSolidBrush(int color);

    [DllImport("gdi32.dll")]
    static extern bool DeleteObject(IntPtr obj);

    [DllImport("user32.dll")]
    static extern int GetWindowLong(IntPtr h, int idx);

    [DllImport("user32.dll")]
    static extern int SetWindowLong(IntPtr h, int idx, int val);

    [DllImport("user32.dll")]
    static extern bool SetLayeredWindowAttributes(IntPtr h, uint key, byte alpha, uint flags);

    struct RECT { public int L, T, R, B; }

    // 拦截 WM_ERASEBKGND：窗口刚显示时系统会拿窗口类的白色背景刷擦一遍，那一帧就是"闪白"。
    // 这里自己用当前窗底色填，把白帧掐掉。只挂在实际窗口上，不影响 HUD 那几个键色窗。
    sealed class EraseFix : NativeWindow
    {
        public static readonly Dictionary<Form, EraseFix> Map = new Dictionary<Form, EraseFix>();

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == 0x0014 && m.WParam != IntPtr.Zero)
            {
                try
                {
                    RECT rc;
                    if (GetClientRect(Handle, out rc))
                    {
                        IntPtr br = CreateSolidBrush(ColorTranslator.ToWin32(cur.WinBg));
                        if (br != IntPtr.Zero)
                        {
                            FillRect(m.WParam, ref rc, br);
                            DeleteObject(br);
                        }
                    }
                    m.Result = (IntPtr)1;
                    return;
                }
                catch { }
            }
            base.WndProc(ref m);
        }
    }

    static void HookErase(Form f)
    {
        if (EraseFix.Map.ContainsKey(f)) return;
        if (!f.IsHandleCreated) return;
        var h = new EraseFix();
        try { h.AssignHandle(f.Handle); EraseFix.Map[f] = h; } catch { }
    }

    static void DarkCaption(Form f)
    {
        try
        {
            // 关掉 DWM 的新窗口过渡动画（淡入/缩放），否则窗口"出现"的那一刻是空的
            int tr = 1;
            DwmSetWindowAttribute(f.Handle, 3, ref tr, 4);
        }
        catch { }
        if (IsMainPanel(f)) return;
        try
        {
            int v = IsDark ? 1 : 0;
            if (DwmSetWindowAttribute(f.Handle, 20, ref v, 4) != 0)
                DwmSetWindowAttribute(f.Handle, 19, ref v, 4);
            SetWindowPos(f.Handle, IntPtr.Zero, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020 | 0x0010);
        }
        catch { }
    }

    // ---------------- 标题栏 ----------------
    static void BuildCaption(Form f)
    {
        int h = Math.Max(44, f.Font.Height + 26);
        var kids = new List<Control>();
        foreach (Control c in f.Controls) kids.Add(c);

        int oldW = f.Size.Width, oldH = f.Size.Height;
        f.FormBorderStyle = FormBorderStyle.None;
        foreach (Control c in kids) c.Top += h;
        f.ClientSize = new Size(oldW, oldH + h);

        var bar = new Panel
        {
            Left = 0, Top = 0,
            Width = f.ClientSize.Width, Height = h,
            Tag = "t2-caption",
            Text = f.Text,
            BackColor = cur.CapBg
        };
        bar.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
        Buffered(bar);
        bar.Paint += delegate(object s2, PaintEventArgs e2)
        {
            var p = (Panel)s2;
            var g = e2.Graphics;
            using (var br = new SolidBrush(cur.CapBg)) g.FillRectangle(br, p.ClientRectangle);
            using (var pen = new Pen(cur.CardBorder)) g.DrawLine(pen, 0, p.Height - 1, p.Width, p.Height - 1);
            using (var br = new SolidBrush(cur.TextMain))
                g.DrawString(p.Text, TitleFont, br, 16f, (p.Height - TitleFont.Height) / 2f - 1f);
        };

        var cl = new Panel { Width = 34, Height = 34, Cursor = Cursors.Hand, BackColor = Color.Transparent };
        cl.Anchor = AnchorStyles.Top | AnchorStyles.Right;
        cl.Left = f.ClientSize.Width - 40;
        cl.Top = (h - cl.Height) / 2;
        cl.Paint += delegate(object s2, PaintEventArgs e2)
        {
            var g = e2.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            using (var pen = new Pen(cur.TextDim, 1.6f))
            {
                g.DrawLine(pen, 12f, 12f, 23f, 23f);
                g.DrawLine(pen, 23f, 12f, 12f, 23f);
            }
        };
        cl.Click += delegate { try { f.Hide(); } catch { } };
        bar.Controls.Add(cl);

        f.Controls.Add(bar);
        bar.BringToFront();

        // 拖动
        Point off = Point.Empty;
        bool dragging = false;
        MouseEventHandler down = delegate(object s2, MouseEventArgs e2)
        {
            if (e2.Button != MouseButtons.Left) return;
            dragging = true;
            var pt = Cursor.Position;
            off = new Point(pt.X - f.Location.X, pt.Y - f.Location.Y);
        };
        MouseEventHandler move = delegate(object s2, MouseEventArgs e2)
        {
            if (!dragging) return;
            var pt = Cursor.Position;
            try { f.Location = new Point(pt.X - off.X, pt.Y - off.Y); } catch { }
        };
        MouseEventHandler up = delegate { dragging = false; };
        bar.MouseDown += down; bar.MouseMove += move; bar.MouseUp += up;
    }

    public static void SetDark(bool dark)
    {
        IsDark = dark;
        try { File.WriteAllText(iniPath, dark ? "dark=1" : "dark=0"); } catch { }
        cur = dark ? Dark : Light;
        foreach (Form f in done.ToArray())
        {
            try
            {
                if (f == null || f.IsDisposed) continue;
                SyncSwitches(f, dark);
                ApplyColors(f);
                DarkCaption(f);
            }
            catch { }
        }
        try { if (Changed != null) Changed(); } catch { }
    }

    // 色调开关（胶囊 Switch）挂在「系统」页里，点一下 深↔浅；状态由 SetDark 统一同步
    public static Control CreateThemeSwitch()
    {
        var sw = new Switch { Width = 74, Height = 32, Tag = "t2-themesw", On = IsDark };
        sw.Click += delegate { try { SetDark(sw.On); } catch { } };
        return sw;
    }

    static void SyncSwitches(Control root, bool dark)
    {
        if (root == null) return;
        int n;
        try { n = root.Controls.Count; } catch { return; }
        for (int i = 0; i < n; i++)
        {
            Control c = null;
            try { c = root.Controls[i]; } catch { }
            if (c == null) continue;
            var sw = c as Switch;
            if (sw != null && (sw.Tag as string) == "t2-themesw" && sw.On != dark) sw.On = dark;
            if (c.HasChildren) SyncSwitches(c, dark);
        }
    }

    // ---------------- 配色 ----------------
    static void ApplyColors(Form f)
    {
        f.BackColor = cur.WinBg;
        f.ForeColor = cur.TextMain;
        StyleAll(f.Controls);
        foreach (Control c in f.Controls)
        {
            if (c.Tag is string && (string)c.Tag == "t2-caption") { c.BackColor = cur.CapBg; c.Invalidate(); }
        }
        f.Invalidate(true);
    }

    static void StyleAll(Control.ControlCollection cs)
    {
        if (cs == null) return;
        // 先快照，避免 SkinNumber/SkinTrackBar 在遍历中往父容器加控件把集合改掉
        int n;
        try { n = cs.Count; } catch { return; }
        var list = new List<Control>(n);
        for (int i = 0; i < n; i++)
        {
            try { list.Add(cs[i]); } catch { }
        }
        for (int i = 0; i < list.Count; i++)
        {
            Control c = list[i];
            try { One(c); } catch { }
            try { if (c.Controls != null && c.Controls.Count > 0) StyleAll(c.Controls); } catch { }
        }
    }

    static Color OrigBg(Control c)
    {
        Color v;
        if (origBg.TryGetValue(c, out v)) return v;
        origBg[c] = c.BackColor;
        return c.BackColor;
    }

    static Color OrigFg(Control c)
    {
        Color v;
        if (origFg.TryGetValue(c, out v)) return v;
        origFg[c] = c.ForeColor;
        return c.ForeColor;
    }

    static void One(Control c)
    {
        var gb = c as GroupBox;
        if (gb != null) { SkinCard(gb); return; }

        var btn = c as Button;
        if (btn != null) { SkinButton(btn); return; }

        var cb = c as CheckBox;
        if (cb != null) { SkinToggle(cb); return; }
        var rb = c as RadioButton;
        if (rb != null) { SkinToggle(rb); return; }

        var tb = c as TextBox;
        if (tb != null) { tb.BackColor = cur.FieldBg; tb.ForeColor = cur.FieldFg; return; }
        var nud = c as NumericUpDown;
        if (nud != null) { SkinNumber(nud); return; }
        var combo = c as ComboBox;
        if (combo != null)
        {
            combo.FlatStyle = FlatStyle.Flat;
            combo.BackColor = cur.FieldBg;
            combo.ForeColor = cur.FieldFg;
            return;
        }
        var lb = c as ListBox;
        if (lb != null) { lb.BackColor = cur.FieldBg; lb.ForeColor = cur.FieldFg; return; }

        var lbl = c as Label;
        if (lbl != null)
        {
            lbl.BackColor = Color.Transparent;
            Color of = OrigFg(lbl);
            bool dim = of == SystemColors.GrayText || of == Color.Gray
                || (of.R > 100 && of.R < 150 && Math.Abs(of.R - of.G) < 14 && Math.Abs(of.G - of.B) < 14);
            lbl.ForeColor = dim ? cur.TextDim : cur.TextMain;
            return;
        }

        var tr = c as TrackBar;
        if (tr != null) { SkinTrackBar(tr); return; }

        var pan = c as Panel;
        if (pan != null)
        {
            if (pan.Tag is string && (string)pan.Tag == "t2-caption") return;
            Color ob = OrigBg(pan);
            if (ob == SystemColors.Control || ob == SystemColors.ControlLight || ob.A > 0 && ob.R < 60 && ob.G < 60 && ob.B < 60)
                pan.BackColor = Color.Transparent;
            return;
        }
    }

    // ---- 颜色选择按钮：普通按钮底 + 左侧一枚小圆角色块 + HEX 文案 ----
    // 以前选了颜色就把整块按钮染成那个色，浅色界面上一大块纯色（尤其是 #00FF80）很突兀。
    static readonly Dictionary<Button, Color> swatchCol = new Dictionary<Button, Color>();
    static readonly HashSet<Button> chipHooked = new HashSet<Button>();

    // c = Color.Empty 表示「默认」（跟随中文 / 未单独设色），只显示文字不画色块
    public static void SetColorButton(Button b, Color c)
    {
        if (b == null) return;
        try { swatchCol[b] = c; b.Tag = "t2-cswatch"; } catch { }
        try { ChipStyle(b); b.Invalidate(); } catch { }
    }

    static bool IsChipButton(Button b)
    {
        return b != null && (b.Tag as string) == "t2-cswatch";
    }

    static void ChipStyle(Button b)
    {
        b.FlatStyle = FlatStyle.Flat;
        b.FlatAppearance.BorderSize = 0;
        b.FlatAppearance.BorderColor = cur.BtnBorder;
        b.FlatAppearance.MouseOverBackColor = cur.BtnHover;
        b.FlatAppearance.MouseDownBackColor = cur.BtnDown;
        b.UseVisualStyleBackColor = false;
        b.BackColor = cur.BtnBg;
        b.ForeColor = cur.TextMain;
        RoundControl(b);
        RoundBorder(b);
        if (chipHooked.Add(b))
        {
            b.Paint += ChipPaint;
            b.MouseEnter += delegate { try { b.Invalidate(); } catch { } };
            b.MouseLeave += delegate { try { b.Invalidate(); } catch { } };
        }
    }

    static void ChipPaint(object s, PaintEventArgs e)
    {
        var b = (Button)s;
        var g = e.Graphics;
        if (b.Width < 12 || b.Height < 8) return;
        Color bg = cur.BtnBg;
        try { if (b.Enabled && b.ClientRectangle.Contains(b.PointToClient(Cursor.Position))) bg = cur.BtnHover; } catch { }
        using (var br = new SolidBrush(bg)) g.FillRectangle(br, b.ClientRectangle);
        try { DrawRim(b, g); } catch { }
        Color c = Color.Empty;
        swatchCol.TryGetValue(b, out c);
        string txt = b.Text ?? "";
        bool has = !c.IsEmpty;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        int chip = Math.Max(8, Math.Min(b.Height - 10, (int)Math.Round(b.Height * 0.42f)));
        Size ts = TextRenderer.MeasureText(txt, b.Font);
        int gap = has ? Math.Max(4, chip / 3) : 0;
        int total = (has ? chip + gap : 0) + ts.Width;
        if (total > b.Width - 6)
        {
            chip = Math.Max(6, chip - 4);
            gap = has ? Math.Max(2, gap - 1) : 0;
            total = (has ? chip + gap : 0) + ts.Width;
        }
        int x = Math.Max(3, (b.Width - total) / 2);
        int cy = b.Height / 2;
        if (has)
        {
            RectangleF cr = new RectangleF(x + 0.5f, cy - chip / 2f + 0.5f, chip - 1f, chip - 1f);
            using (var path = Round(cr, Math.Max(2f, chip * 0.28f)))
            {
                using (var fill = new SolidBrush(c)) g.FillPath(fill, path);
                int l = Luma(c);
                Color rim = l > 205 ? Color.FromArgb(120, 0, 0, 0)
                           : (l > 140 ? Color.FromArgb(70, 0, 0, 0) : Color.FromArgb(80, 255, 255, 255));
                using (var pen = new Pen(rim, 1f)) g.DrawPath(pen, path);
            }
            x += chip + gap;
        }
        g.SmoothingMode = SmoothingMode.Default;
        Color tc = has ? cur.TextMain : cur.TextDim;
        TextRenderer.DrawText(g, txt, b.Font, new Rectangle(x, 0, Math.Max(4, b.Width - x - 2), b.Height), tc,
            TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix
            | TextFormatFlags.NoPadding | TextFormatFlags.EndEllipsis);
    }

    static void SkinButton(Button b)
    {
        if (IsChipButton(b)) { ChipStyle(b); return; }
        Color ob = OrigBg(b);
        int mx = Math.Max(ob.R, Math.Max(ob.G, ob.B));
        int mn = Math.Min(ob.R, Math.Min(ob.G, ob.B));
        bool bluish = (ob.B - Math.Max(ob.R, ob.G)) >= 28;
        bool swatch = ob.A == 255 && (mx - mn) >= 45 && !bluish;
        b.FlatStyle = FlatStyle.Flat;
        b.FlatAppearance.BorderSize = 0;
        if (swatch)
        {
            b.FlatAppearance.BorderColor = cur.BtnBorder;
            b.ForeColor = Luma(ob) > 150 ? Color.FromArgb(30, 30, 30) : Color.White;
            b.FlatAppearance.MouseOverBackColor = ob;
            b.FlatAppearance.MouseDownBackColor = ob;
            b.BackColor = ob;
            RoundControl(b);
            RoundBorder(b);
            return;
        }
        b.BackColor = cur.BtnBg;
        b.ForeColor = cur.TextMain;
        b.FlatAppearance.BorderColor = cur.BtnBorder;
        b.FlatAppearance.MouseOverBackColor = cur.BtnHover;
        b.FlatAppearance.MouseDownBackColor = cur.BtnDown;
        RoundControl(b);
        RoundBorder(b);
    }

    // 圆角半径：控件越高给得越大，但不超过高度的四分之一
    static float CornerR(Control c)
    {
        float r = c.Height >= 30 ? 6f : 5f;
        return Math.Min(r, Math.Min(c.Width, c.Height) / 3f);
    }

    // 边框自己画成圆角路径，而不是让系统画方角再被 Region 切掉四个角。
    static readonly HashSet<Control> rimmed = new HashSet<Control>();

    static void RoundBorder(ButtonBase b)
    {
        if (rimmed.Contains(b)) return;
        rimmed.Add(b);
        b.FlatStyle = FlatStyle.Flat;
        b.FlatAppearance.BorderSize = 0;
        b.Paint += delegate(object s2, PaintEventArgs e2) { DrawRim(b, e2.Graphics); };
        b.Resize += delegate { try { b.Invalidate(); } catch { } };
    }

    static void DrawRim(ButtonBase b, Graphics g)
    {
        Color c;
        try { c = b.FlatAppearance.BorderColor; } catch { c = cur.BtnBorder; }
        if (b.Height < 6 || b.Width < 6) return;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var rc = new RectangleF(0.7f, 0.7f, b.Width - 1.8f, b.Height - 1.8f);
        using (var p = Round(rc, CornerR(b)))
        using (var pen = new Pen(c, 1.1f))
            g.DrawPath(pen, p);
    }

    static void RoundControl(Control c)
    {
        if (!rounded.Contains(c))
        {
            rounded.Add(c);
            c.Resize += delegate { try { ApplyRegion(c); } catch { } };
        }
        ApplyRegion(c);
    }

    static void ApplyRegion(Control c)
    {
        if (c.Width < 10 || c.Height < 10) return;
        // 圆角裁剪只负责把底色切圆；边框由 DrawRim 用同一条圆角路径自己画，
        // 所以不会再出现"左上角被切掉一块"的缺角。
        using (var p = Round(new RectangleF(0f, 0f, c.Width, c.Height), CornerR(c)))
        {
            Region old = c.Region;
            c.Region = new Region(p);
            if (old != null) old.Dispose();
        }
    }

    static void SkinToggle(ButtonBase b)
    {
        var cb = b as CheckBox;
        if (cb != null && cb.Appearance == Appearance.Button)
        {
            cb.FlatStyle = FlatStyle.Flat;
            cb.FlatAppearance.BorderSize = 0;
            cb.FlatAppearance.BorderColor = cur.BtnBorder;
            cb.FlatAppearance.CheckedBackColor = cur.AccentSoft;
            cb.FlatAppearance.MouseOverBackColor = cur.BtnHover;
            cb.FlatAppearance.MouseDownBackColor = cur.BtnDown;
            cb.BackColor = cur.BtnBg;
            cb.ForeColor = cur.TextMain;
            if (!wired.Contains(cb))
            {
                wired.Add(cb);
                cb.CheckedChanged += delegate { try { SegTone(cb); } catch { } };
            }
            SegTone(cb);
            RoundControl(cb);
            RoundBorder(cb);
            return;
        }
        if (cb != null) cb.FlatStyle = cb.FlatStyle;
        b.BackColor = Color.Transparent;
        b.ForeColor = cur.TextMain;
    }

    // 分段按钮：选中态不写死颜色，按当前主题的两级强调色走
    // 深色 = 亮青底 + 近黑字；浅色 = Radix teal3 浅底 + teal11 深青字 + 深青描边。
    // 之前浅色直接用深青实心 + 白字，是从深色主题搬过来的，压在浅色界面上很重。
    static void SegTone(CheckBox cb)
    {
        cb.ForeColor = cb.Checked ? cur.AccentInk : cur.TextMain;
        cb.FlatAppearance.CheckedBackColor = cur.AccentSoft;
        cb.FlatAppearance.BorderColor = cb.Checked ? cur.AccentInk : cur.BtnBorder;
        cb.Invalidate();
    }

    static readonly Dictionary<TrackBar, SkinTrack> tracks = new Dictionary<TrackBar, SkinTrack>();
    static readonly Dictionary<NumericUpDown, SkinNum> nums = new Dictionary<NumericUpDown, SkinNum>();

    static void SkinNumber(NumericUpDown nud)
    {
        SkinNum sn;
        if (!nums.TryGetValue(nud, out sn) || sn.IsDisposed)
        {
            if (nud.Parent == null) return;
            sn = new SkinNum(nud);
            nums[nud] = sn;
            nud.Parent.Controls.Add(sn);
            sn.Bounds = nud.Bounds;
            sn.Visible = nud.Visible;
            sn.Enabled = nud.Enabled;
            sn.BringToFront();
            // 不隐藏宿主（隐藏会让 Visible 语义失真、自绘框跟着看不见），缩到 1px 即可
            nud.TabStop = false;
            try { nud.Size = new Size(1, 1); } catch { nud.Visible = false; }
            nud.ValueChanged += delegate { try { sn.SyncText(); } catch { } };
            nud.VisibleChanged += delegate { try { sn.Visible = nud.Visible; } catch { } };
            nud.EnabledChanged += delegate { try { sn.Enabled = nud.Enabled; } catch { } };
        }
        sn.SyncText();
        sn.Invalidate();
    }

    // 窗体刚显示时 Visible 才可靠，重新同步一次嵌入控件的可见性
    static void ResyncEmbedded(Form f)
    {
        foreach (KeyValuePair<NumericUpDown, SkinNum> kv in nums)
        {
            try
            {
                if (kv.Key.FindForm() != f) continue;
                kv.Value.Visible = kv.Key.Visible;
                kv.Value.Enabled = kv.Key.Enabled;
            }
            catch { }
        }
        foreach (KeyValuePair<TrackBar, SkinTrack> kv in tracks)
        {
            try
            {
                if (kv.Key.FindForm() != f) continue;
                kv.Value.Visible = kv.Key.Visible;
                kv.Value.Enabled = kv.Key.Enabled;
            }
            catch { }
        }
    }

    static void SkinTrackBar(TrackBar tb)
    {
        SkinTrack st;
        if (!tracks.TryGetValue(tb, out st) || st.IsDisposed)
        {
            if (tb.Parent == null) return;
            st = new SkinTrack(tb);
            tracks[tb] = st;
            tb.Parent.Controls.Add(st);
            st.Bounds = tb.Bounds;
            st.Visible = tb.Visible;
            st.BringToFront();
            tb.TabStop = false;
            try { tb.Size = new Size(1, 1); } catch { tb.Visible = false; }
            tb.ValueChanged += delegate { try { st.Invalidate(); } catch { } };
            tb.VisibleChanged += delegate { try { st.Visible = tb.Visible; } catch { } };
        }
        st.Invalidate();
    }

    static void SkinCard(GroupBox g)
    {
        g.BackColor = cur.CardBg;
        if (!carded.Contains(g))
        {
            carded.Add(g);
            Buffered(g);
            g.Paint += CardPaint;
        }
        g.Invalidate();
    }

    static void CardPaint(object s, PaintEventArgs e)
    {
        var g = (GroupBox)s;
        var gfx = e.Graphics;
        gfx.SmoothingMode = SmoothingMode.AntiAlias;
        using (var bg = new SolidBrush(cur.WinBg)) gfx.FillRectangle(bg, g.ClientRectangle);
        var rc = new RectangleF(0.5f, 0.5f, g.Width - 1.5f, g.Height - 1.5f);
        using (var path = Round(rc, 8f))
        using (var fill = new SolidBrush(cur.CardBg))
        using (var pen = new Pen(cur.CardBorder))
        {
            gfx.FillPath(fill, path);
            gfx.DrawPath(pen, path);
        }
        // 深色下加一条顶部高光，卡片才有厚度
        if (cur.WinBg.R < 60)
        {
            using (var pen = new Pen(Color.FromArgb(16, 255, 255, 255)))
                gfx.DrawLine(pen, rc.X + 10f, rc.Y + 1f, rc.Right - 10f, rc.Y + 1f);
        }
        string t = g.Text ?? "";
        if (t.Length > 0)
        {
            var sz = gfx.MeasureString(t, g.Font);
            using (var bg = new SolidBrush(cur.CardBg))
                gfx.FillRectangle(bg, 8f, 0f, sz.Width + 20f, sz.Height * 0.88f);
            using (var dot = new SolidBrush(cur.Accent))
                gfx.FillEllipse(dot, 11f, 5f, 5f, 5f);
            using (var br = new SolidBrush(cur.TextMain))
                gfx.DrawString(t, g.Font, br, 21f, -1f);
        }
    }

    static GraphicsPath Round(RectangleF r, float rad)
    {
        var p = new GraphicsPath();
        float d = Math.Min(rad, Math.Min(r.Width, r.Height) / 2f);
        p.AddArc(r.X, r.Y, d, d, 180, 90);
        p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
        p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
        p.CloseFigure();
        return p;
    }

    static int Luma(Color c) { return (c.R * 299 + c.G * 587 + c.B * 114) / 1000; }

    static void Buffered(Control c)
    {
        try
        {
            var pi = typeof(Control).GetProperty("DoubleBuffered", BindingFlags.Instance | BindingFlags.NonPublic);
            if (pi != null) pi.SetValue(c, true, null);
        }
        catch { }
    }

    // ---------------- 自绘数字框（替掉系统白箭头） ----------------
    class SkinNum : Control
    {
        readonly NumericUpDown host;
        readonly TextBox edit;
        bool editing;
        int hot;

        public SkinNum(NumericUpDown h)
        {
            host = h;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                     | ControlStyles.UserPaint | ControlStyles.SupportsTransparentBackColor, true);
            BackColor = Color.Transparent;
            TabStop = false;
            Cursor = Cursors.IBeam;

            edit = new TextBox { Visible = false, BorderStyle = BorderStyle.None };
            edit.KeyDown += delegate(object s, KeyEventArgs e)
            {
                if (e.KeyCode == Keys.Enter) { Commit(); e.Handled = true; e.SuppressKeyPress = true; }
                else if (e.KeyCode == Keys.Escape) { Cancel(); e.Handled = true; e.SuppressKeyPress = true; }
                else if (e.KeyCode == Keys.Up) { Step(1); edit.Text = host.Text; edit.SelectAll(); e.Handled = true; e.SuppressKeyPress = true; }
                else if (e.KeyCode == Keys.Down) { Step(-1); edit.Text = host.Text; edit.SelectAll(); e.Handled = true; e.SuppressKeyPress = true; }
            };
            edit.LostFocus += delegate { if (editing) Commit(); };
            Controls.Add(edit);
        }

        public void SyncText() { if (!editing) Invalidate(); }

        void Step(int dir)
        {
            try
            {
                decimal inc = host.Increment > 0 ? host.Increment : 1m;
                decimal v = host.Value + dir * inc;
                if (v < host.Minimum) v = host.Minimum;
                if (v > host.Maximum) v = host.Maximum;
                host.Value = v;
            }
            catch { }
            Invalidate();
        }

        int Hit(MouseEventArgs e)
        {
            if (e.X < Width - 19) return 0;
            return e.Y < Height / 2 ? 1 : 2;
        }

        void BeginEdit()
        {
            editing = true;
            int eh = edit.PreferredHeight;
            edit.Bounds = new Rectangle(6, (Height - eh) / 2, Width - 26, eh);
            edit.Text = host.Text;
            edit.BackColor = cur.FieldBg;
            edit.ForeColor = cur.FieldFg;
            edit.Visible = true;
            edit.Focus();
            edit.SelectAll();
            Invalidate();
        }

        void Commit()
        {
            if (!editing) return;
            editing = false;
            decimal v;
            if (decimal.TryParse(edit.Text.Trim(), out v))
            {
                if (v < host.Minimum) v = host.Minimum;
                if (v > host.Maximum) v = host.Maximum;
                try { host.Value = v; } catch { }
            }
            edit.Visible = false;
            Invalidate();
        }

        void Cancel()
        {
            editing = false;
            edit.Visible = false;
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            var rc = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
            using (var p = Round(rc, 4f))
            using (var br = new SolidBrush(cur.FieldBg))
                g.FillPath(br, p);
            using (var p2 = Round(rc, 4f))
            using (var pen = new Pen(cur.FieldBorder))
                g.DrawPath(pen, p2);

            if (!editing)
            {
                var tr = new Rectangle(7, 0, Width - 27, Height);
                TextRenderer.DrawText(g, host.Text, Font, tr, cur.FieldFg,
                    TextFormatFlags.VerticalCenter | TextFormatFlags.Left | TextFormatFlags.NoPrefix);
            }

            float sepX = Width - 19f;
            using (var pen = new Pen(cur.CardBorder))
                g.DrawLine(pen, sepX, 4f, sepX, Height - 4f);

            float ax = Width - 10f;
            float ty = Height * 0.33f;
            float by = Height * 0.67f;
            using (var br = new SolidBrush(hot == 1 ? cur.Accent : cur.TextMain))
            {
                g.FillPolygon(br, new PointF[] {
                    new PointF(ax - 5f, ty + 2.4f), new PointF(ax + 5f, ty + 2.4f), new PointF(ax, ty - 2.4f) });
            }
            using (var br = new SolidBrush(hot == 2 ? cur.Accent : cur.TextMain))
            {
                g.FillPolygon(br, new PointF[] {
                    new PointF(ax - 5f, by - 2.4f), new PointF(ax + 5f, by - 2.4f), new PointF(ax, by + 2.4f) });
            }
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            int h = Hit(e);
            if (h != hot)
            {
                hot = h;
                Cursor = h == 0 ? Cursors.IBeam : Cursors.Hand;
                Invalidate();
            }
            base.OnMouseMove(e);
        }

        protected override void OnMouseLeave(EventArgs e)
        {
            if (hot != 0) { hot = 0; Invalidate(); }
            base.OnMouseLeave(e);
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            if (e.Button == MouseButtons.Left)
            {
                int h = Hit(e);
                if (h == 1 || h == 2)
                {
                    decimal oldV = host.Value;
                    Step(h == 1 ? 1 : -1);
                    try { if (oldV != host.Value) Hud.Log("[数字框] 三角点击 " + oldV + "->" + host.Value); } catch { }
                }
                else BeginEdit();
            }
            base.OnMouseDown(e);
        }

        protected override void OnMouseWheel(MouseEventArgs e)
        {
            if (!editing) Step(e.Delta > 0 ? 1 : -1);
            base.OnMouseWheel(e);
        }

        protected override void Dispose(bool disposing)
        {
            try { if (edit != null) edit.Dispose(); } catch { }
            base.Dispose(disposing);
        }
    }

    // ---------------- 自绘滑条（替掉系统的蓝色 TrackBar 外观） ----------------
    class SkinTrack : Control
    {
        readonly TrackBar host;
        bool drag;
        const int Pad = 8;
        const float Thick = 4f;
        const float Knob = 13f;

        public SkinTrack(TrackBar h)
        {
            host = h;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                     | ControlStyles.UserPaint | ControlStyles.SupportsTransparentBackColor, true);
            BackColor = Color.Transparent;
            Cursor = Cursors.Hand;
            TabStop = false;
        }

        float Ratio()
        {
            int span = host.Maximum - host.Minimum;
            if (span <= 0) return 0f;
            float r = (float)(host.Value - host.Minimum) / span;
            return r < 0f ? 0f : (r > 1f ? 1f : r);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float w = Width - Pad * 2f;
            float cy = Height / 2f;
            var bar = new RectangleF(Pad, cy - Thick / 2f, w, Thick);
            using (var path = Round(bar, Thick / 2f))
            using (var br = new SolidBrush(cur.FieldBorder))
                g.FillPath(br, path);

            float px = Pad + w * Ratio();
            if (px > Pad + 0.5f)
            {
                var done = new RectangleF(Pad, cy - Thick / 2f, px - Pad, Thick);
                using (var path = Round(done, Thick / 2f))
                using (var br = new SolidBrush(cur.Accent))
                    g.FillPath(br, path);
            }

            var knob = new RectangleF(px - Knob / 2f, cy - Knob / 2f, Knob, Knob);
            using (var br = new SolidBrush(cur.CardBg))
                g.FillEllipse(br, knob);
            using (var pen = new Pen(cur.Accent, 2.4f))
                g.DrawEllipse(pen, knob);
        }

        void SetFromX(int x)
        {
            float w = Width - Pad * 2f;
            float t = (x - Pad) / Math.Max(1f, w);
            if (t < 0f) t = 0f;
            if (t > 1f) t = 1f;
            int v = host.Minimum + (int)Math.Round(t * (host.Maximum - host.Minimum));
            if (v < host.Minimum) v = host.Minimum;
            if (v > host.Maximum) v = host.Maximum;
            host.Value = v;
            Invalidate();
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            if (e.Button == MouseButtons.Left) { drag = true; SetFromX(e.X); }
            base.OnMouseDown(e);
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            if (drag) SetFromX(e.X);
            base.OnMouseMove(e);
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            drag = false;
            base.OnMouseUp(e);
        }

        protected override void OnMouseWheel(MouseEventArgs e)
        {
            try
            {
                int step = host.SmallChange > 0 ? host.SmallChange : 1;
                int v = host.Value + (e.Delta > 0 ? step : -step);
                if (v < host.Minimum) v = host.Minimum;
                if (v > host.Maximum) v = host.Maximum;
                host.Value = v;
            }
            catch { }
            base.OnMouseWheel(e);
        }
    }

    // ---------------- 胶囊开关 ----------------
    class Switch : Control
    {
        bool on;
        float pos;
        float from;
        Timer anim;
        readonly System.Diagnostics.Stopwatch sw = new System.Diagnostics.Stopwatch();
        // 胶囊开关的配色也跟着主题走：深色用亮青，浅色用当前 accent（Latte 的 teal），
        // 关闭态底色浅色下要够浅，否则在浅色面板上像一块黑斑。
        static Color OnColor { get { return cur.Accent; } }
        static Color OffColor { get { return cur.WinBg.R < 60 ? Color.FromArgb(100, 100, 100) : Color.FromArgb(0xBC, 0xC0, 0xCC); } }
        static Color KnobOn { get { return cur.WinBg.R < 60 ? Color.FromArgb(12, 18, 20) : Color.FromArgb(0xFF, 0xFF, 0xFF); } }
        static Color KnobOff { get { return cur.WinBg.R < 60 ? Color.FromArgb(235, 235, 235) : Color.FromArgb(0xFF, 0xFF, 0xFF); } }

        public bool On
        {
            get { return on; }
            set { on = value; StartAnim(); }
        }

        public Switch()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                     | ControlStyles.UserPaint | ControlStyles.SupportsTransparentBackColor, true);
            Cursor = Cursors.Hand;
            BackColor = Color.Transparent;
            pos = 0f;
        }

        void StartAnim()
        {
            from = pos;
            sw.Restart();
            if (anim == null)
            {
                anim = new Timer { Interval = 8 };
                anim.Tick += delegate
                {
                    try
                    {
                        float t = (float)sw.ElapsedMilliseconds / 160f;
                        if (t > 1f) t = 1f;
                        float e = t * t * (3f - 2f * t);
                        float dst = on ? 1f : 0f;
                        pos = from + (dst - from) * e;
                        if (t >= 1f) { pos = dst; anim.Stop(); }
                        Invalidate();
                    }
                    catch { try { anim.Stop(); } catch { } }
                };
            }
            anim.Start();
        }

        protected override void OnClick(EventArgs e)
        {
            On = !on;
            base.OnClick(e);
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            if (pos == 0f && on) pos = 1f;
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var gfx = e.Graphics;
            gfx.SmoothingMode = SmoothingMode.AntiAlias;
            float w = Width, h = Height;
            var track = new RectangleF(0.5f, 0.5f, w - 1f, h - 1f);
            using (var path = Round(track, (h - 1f) / 2f))
            using (var br = new SolidBrush(Mix(OffColor, OnColor, pos)))
                gfx.FillPath(br, path);
            float d = h - 7f;
            float x = 3.5f + (w - d - 7f) * pos;
            using (var br = new SolidBrush(Mix(KnobOff, KnobOn, pos)))
                gfx.FillEllipse(br, x, 3.5f, d, d);
        }

        protected override void Dispose(bool disposing)
        {
            try { if (anim != null) { anim.Stop(); anim.Dispose(); } } catch { }
            base.Dispose(disposing);
        }

        static Color Mix(Color a, Color b, float t)
        {
            if (t < 0f) t = 0f; if (t > 1f) t = 1f;
            return Color.FromArgb(
                (int)(a.A + (b.A - a.A) * t),
                (int)(a.R + (b.R - a.R) * t),
                (int)(a.G + (b.G - a.G) * t),
                (int)(a.B + (b.B - a.B) * t));
        }
    }
}
