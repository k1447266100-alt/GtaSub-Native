using System;
using System.Collections.Generic;
using System.Drawing;
using System.Windows.Forms;

// 把真实的 SettingsForm 从「600×840 竖长条 + 几个子弹窗」重排成六页签（设计尺寸 520×424）。
// 做法：控件对象一个都不重建，只换父容器 + 改坐标，所以 Apply / SyncFromStyle / 事件全都不受影响。
// 控件定位靠「原父容器 + 原来的 Left/Top」这一对唯一坐标，不需要新加字段名。
static class UiTabs
{
    public const int DW = 520;      // 设计宽
    public const int DH = 424;      // 设计高
    const int TabTop = 10;
    const int PageTop = 50;
    public const int FooterH = 38;

    static Panel[] pages;
    public static Panel[] Pages { get { return pages; } }
    static CheckBox[] tabs;
    static Form host;
    static Button updBtn;
    static float scale = 1f;
    static bool switching;
    public static int Cur;
    public static int CapH;      // 自绘标题栏高度（页签/页都按它下移）

    public static readonly List<string> Misses = new List<string>();
    public static string Err = "";

    // 原面板出图时用的缩放（639/600），表里的坐标都是按它量出来的
    const double KSCALE = 1.0657;

    static int S(int v) { return (int)Math.Round(v * scale); }

    public static void Build(SettingsForm f, float s)
    {
        if (f == null || pages != null) return;
        try { BuildCore(f, s); }
        catch (Exception ex) { Err = ex.ToString(); if (f != null) f.TabsLayout = false; }
    }

    static void BuildCore(SettingsForm f, float s)
    {
        host = f;
        scale = s;

        // 先让主题把自绘标题栏建好（它会把已有子控件整体下推 44px、并把窗口改成无边框）。
        // 顺序反了的话，页签/页会被推到标题栏上面去。
        try { Theme2.Prepare(f); } catch { }
        int cap = CaptionH(f);
        CapH = cap;

        var gs = Group(f, "字幕");
        var gm = Group(f, "歌词");
        var gse = Group(f, "英文字幕");
        var gp = Group(f, "警情面板");
        var gd = Group(f, "显示");
        var gb = Group(f, "识别分支");
        var en = enPanel(gse);

        string[] names = { "字幕", "歌词", "英文", "警用", "识别", "系统" };
        tabs = new CheckBox[names.Length];
        for (int i = 0; i < names.Length; i++)
        {
            var cb = new CheckBox
            {
                Text = names[i],
                Appearance = Appearance.Button,
                TextAlign = ContentAlignment.MiddleCenter,
                Bounds = new Rectangle(S(12 + i * 82), cap + S(TabTop), S(80), S(30)),
                Font = f.Font
            };
            cb.Click += OnTabClick;
            f.Controls.Add(cb);
            cb.BringToFront();
            tabs[i] = cb;
        }

        pages = new Panel[names.Length];
        for (int i = 0; i < names.Length; i++)
        {
            var p = new Panel
            {
                Bounds = new Rectangle(S(4), cap + S(PageTop), S(DW - 8), S(DH - PageTop - FooterH)),
                BackColor = f.BackColor,
                Visible = i == 0
            };
            f.Controls.Add(p);
            p.BringToFront();
            pages[i] = p;
        }

        BuildCaptions(gs, pages[0]);
        BuildLyrics(gm, pages[1]);
        BuildEnglish(en, pages[2]);
        BuildPolice(gp, pages[3]);
        BuildBranches(gb, pages[4]);
        BuildSystem(f, gd, pages[5]);

        // 原来的分组框已经搬空，藏起来（留着当控件仓库，控件对象不能删）
        foreach (var c in new Control[] { gs, gm, gse, gp, gd, gb }) if (c != null) c.Visible = false;

        // 底部三键
        var reset = ByText(f, "恢复默认");
        var close = ByText(f, "关闭面板");
        var quit = ByText(f, "退出 GtaSub");
        Put(reset, f, 12, DH - FooterH + 4, 120, 30);
        Put(close, f, DW - 268, DH - FooterH + 4, 120, 30);
        Put(quit, f, DW - 132, DH - FooterH + 4, 124, 30);
        foreach (var b in new Control[] { reset, close, quit }) if (b != null) b.Top += cap;

        // 「检查更新…」放底栏中间的空位（恢复默认与关闭面板之间）：检查/下载/应用更新
        var upd = new Button
        {
            Text = "检查更新…",
            FlatStyle = FlatStyle.Flat,
            UseVisualStyleBackColor = false,
            Font = f.Font
        };
        Put(upd, f, 137, DH - FooterH + 4, 110, 30);
        upd.Top += cap;
        upd.Click += delegate { try { UpdUI.Show(f); } catch (Exception ex) { MessageBox.Show(ex.Message, "检查更新"); } };
        BtnTone(upd);
        updBtn = upd;
        RefreshUpdBadge();
        try { Upd.Changed += OnUpdChanged; } catch { }

        var tip = ByText(f, "Shift+F5 布局");
        if (tip == null) tip = ByText(f, "Shift + F5 布局");
        if (tip != null) tip.Visible = false;

        f.AutoScroll = false;
        f.AutoScrollMinSize = Size.Empty;
        f.ClientSize = new Size(S(DW), cap + S(DH));
        f.TabsLayout = true;

        Select(0);
        try { Theme2.Apply(f); } catch { }
        for (int i = 0; i < tabs.Length; i++) TabTone(tabs[i]);
        foreach (var b in new Control[] { reset, close, quit }) BtnTone(b as Button);
        FixOverlays(f);
        try { Theme2.Changed += OnThemeChanged; } catch { }
        try
        {
            f.FormClosed += delegate
            {
                try { Theme2.Changed -= OnThemeChanged; } catch { }
                try { Upd.Changed -= OnUpdChanged; } catch { }
                if (updBtn != null && ReferenceEquals(updBtn, upd)) updBtn = null;
            };
        }
        catch { }
        try { f.Shown += delegate { InvalidateAll(f); }; } catch { }
    }

    // 自动更新状态变了（后台检查/下载完）：底栏按钮显示「新版 vX」
    static void OnUpdChanged()
    {
        var f = host;
        if (f == null || f.IsDisposed) return;
        try { if (f.IsHandleCreated) f.BeginInvoke((Action)RefreshUpdBadge); } catch { }
    }

    static void RefreshUpdBadge()
    {
        var b = updBtn;
        if (b == null || b.IsDisposed) return;
        if (Upd.HasNew && !string.IsNullOrEmpty(Upd.LatestVer))
        {
            b.Text = "新版 v" + Upd.LatestVer;
            SetBadgeAccent(b, true);
        }
        else if (Upd.EngineHasNew)
        {
            b.Text = "引擎有更新…";
            SetBadgeAccent(b, true);
        }
        else
        {
            b.Text = "检查更新…";
            BtnTone(b);
        }
        b.Invalidate();
    }

    static void SetBadgeAccent(Button b, bool on)
    {
        b.FlatStyle = FlatStyle.Flat;
        b.FlatAppearance.BorderSize = 1;
        b.FlatAppearance.BorderColor = Theme2.PAccentInk;
        b.BackColor = Theme2.PAccentSoft;
        b.ForeColor = Theme2.PAccentInk;
        b.UseVisualStyleBackColor = false;
    }

    // 深/浅切换后：页底色、自建标签字色、页签与底键配色全都要跟着换一遍
    static void OnThemeChanged()
    {
        var f = host;
        if (f == null || f.IsDisposed) return;
        try
        {
            for (int i = 0; i < pages.Length; i++)
            {
                if (pages[i] == null) continue;
                pages[i].BackColor = f.BackColor;
            }
            Recolor(f);
            if (tabs != null) for (int i = 0; i < tabs.Length; i++) TabTone(tabs[i]);
            foreach (var txt in new string[] { "恢复默认", "关闭面板", "退出 GtaSub" }) BtnTone(ByText(f, txt) as Button);
            RefreshUpdBadge();
            FixOverlays(f);
            InvalidateAll(f);
        }
        catch { }
    }

    static void Recolor(Control root)
    {
        foreach (Control c in root.Controls)
        {
            var tg = c.Tag as string;
            if (tg == "t2-tabtext") c.ForeColor = Theme2.PBtnFg;
            else if (tg == "t2-tabtext2") c.ForeColor = Theme2.PBtnFgDim;
            if (c.HasChildren) Recolor(c);
        }
    }

    static void InvalidateAll(Control root)
    {
        foreach (Control c in root.Controls) { try { c.Invalidate(); } catch { } if (c.HasChildren) InvalidateAll(c); }
    }

    // 主题给数字框 / 滑条套的替身控件，搬完家后可见性还停在旧状态，统一点亮并对齐到宿主
    static void FixOverlays(Control root)
    {
        foreach (Control c in root.Controls)
        {
            string tn = c.GetType().Name;
            if (tn == "SkinNum" || tn == "SkinTrack")
            {
                c.Visible = true;
                c.BringToFront();
            }
            if (c.HasChildren) FixOverlays(c);
        }
    }

    // 页签配色：选中 = 浅强调底 + 深强调字，未选中 = 常规按钮底
    static void TabTone(CheckBox cb)
    {
        if (cb == null) return;
        cb.FlatStyle = FlatStyle.Flat;
        cb.FlatAppearance.BorderSize = 1;
        cb.FlatAppearance.CheckedBackColor = Theme2.PAccentSoft;
        cb.FlatAppearance.MouseOverBackColor = Theme2.PBtnBorder;
        cb.BackColor = cb.Checked ? Theme2.PAccentSoft : Theme2.PBtnBg;
        cb.ForeColor = cb.Checked ? Theme2.PAccentInk : Theme2.PBtnFg;
        cb.FlatAppearance.BorderColor = cb.Checked ? Theme2.PAccentInk : Theme2.PBtnBorder;
        cb.Invalidate();
    }

    static void BtnTone(Button b)
    {
        if (b == null) return;
        b.FlatStyle = FlatStyle.Flat;
        b.FlatAppearance.BorderSize = 1;
        b.FlatAppearance.BorderColor = Theme2.PBtnBorder;
        b.BackColor = Theme2.PBtnBg;
        b.ForeColor = Theme2.PBtnFg;
        b.UseVisualStyleBackColor = false;
        b.Invalidate();
    }

    // 「退出」按钮在 Build 之后才创建，这里补一次定位与配色
    public static void PlaceQuit(Button b, float s)
    {
        if (b == null) return;
        b.Left = (int)Math.Round((DW - 132) * s);
        b.Top = (int)Math.Round((DH - FooterH + 4) * s) + CapH;
        b.Width = (int)Math.Round(124 * s);
        b.Height = (int)Math.Round(30 * s);
        BtnTone(b);
        try { b.BringToFront(); } catch { }
    }

    static int CaptionH(Form f)
    {
        foreach (Control c in f.Controls)
            if (c.Tag as string == "t2-caption") return c.Height;
        return 0;
    }

    static void OnTabClick(object sender, EventArgs e)
    {
        if (switching) return;
        var cb = sender as CheckBox;
        if (cb == null) return;
        int i = Array.IndexOf(tabs, cb);
        if (i >= 0) Select(i);
    }

    public static void Select(int i)
    {
        if (pages == null) return;
        switching = true;
        Cur = i;
        for (int k = 0; k < pages.Length; k++)
        {
            tabs[k].Checked = k == i;
            TabTone(tabs[k]);
            pages[k].Visible = k == i;
            if (k == i) pages[k].BringToFront();
        }
        switching = false;
        // 主题的替身控件会按"宿主当时是否可见"再同步一遍，切页后统一补一次
        FixOverlays(host != null ? (Control)host : (Control)pages[i]);
    }

    // ---------- 页 1：字幕 ----------
    static void BuildCaptions(Control gs, Panel p)
    {
        if (gs == null) return;
        Lab(p, "字号", 10, 10, 36);
        Put(G(gs, 81, 61), p, 48, 10, 56, 24);
        Lab(p, "颜色", 112, 10, 36);
        Put(G(gs, 268, 59), p, 150, 8, 74, 29);
        Lab(p, "电台描边", 232, 10, 62);
        Put(G(gs, 415, 61), p, 296, 10, 52, 24);
        Lab(p, "路人描边", 352, 10, 62);
        Put(G(gs, 545, 61), p, 416, 10, 52, 24);

        Lab(p, "电台", 10, 48, 38);
        Put(G(gs, 66, 100), p, 52, 48, 54, 27, true);
        Put(G(gs, 112, 100), p, 106, 48, 54, 27, true);
        Put(G(gs, 172, 100), p, 160, 48, 54, 27, true);
        Lab(p, "电台透明度", 220, 48, 78);
        Bar(G(gs, 302, 95), p, 302, 46, 140, 26);
        Put(G(gs, 520, 102), p, 446, 48, 50, 24);

        Lab(p, "路人", 10, 82, 38);
        Put(G(gs, 66, 134), p, 52, 82, 54, 27, true);
        Put(G(gs, 112, 134), p, 106, 82, 54, 27, true);
        Put(G(gs, 172, 134), p, 160, 82, 54, 27, true);
        Lab(p, "路人透明度", 220, 82, 78);
        Bar(G(gs, 302, 130), p, 302, 80, 140, 26);
        Put(G(gs, 520, 136), p, 446, 82, 50, 24);

        Lab(p, "前缀", 10, 116, 38);
        Put(G(gs, 81, 159), p, 52, 116, 120, 26);
        Put(G(gs, 213, 159), p, 176, 116, 120, 26);
        Lab(p, "中英间距", 302, 116, 62);
        Put(ByName(gs, "subEnGap"), p, 366, 116, 56, 24);
        Lab(p, "px", 426, 116, 20);

        Put(G(gs, 347, 193), p, 10, 150, 112, 26);
        Put(G(gs, 451, 193), p, 124, 150, 52, 26, true);
        Put(G(gs, 507, 193), p, 180, 150, 52, 26, true);
        // 新/旧渲染样式切换：放这一行右侧空位（关=PR9 之前的旧描边/旧歌词排版）
        Put(G(gs, 373, 23), p, 240, 150, 244, 26);

        // 开关行：显示字幕（总开关）不再孤零零占页首一行，和两个演示键并排放到最下面一行
        Put(G(gs, 19, 25), p, 10, 186, 150, 28);
        Put(G(gs, 19, 193), p, 170, 186, 150, 28);
        Put(G(gs, 155, 193), p, 330, 186, 150, 28);

        Hint(p, "中英间距：正数更松、负数更紧，0 = 默认。「自由布局」里拖：左键挪、右键上下拖 / 滚轮缩放、双击复位，松手即存。", 10, 236, 490, 40);

        HotBar(p);
    }

    // ---------- 页 2：歌词 ----------
    static void BuildLyrics(Control gm, Panel p)
    {
        if (gm == null) return;
        Lab(p, "字号", 10, 10, 36);
        Put(G(gm, 81, 61), p, 48, 10, 56, 24);
        Lab(p, "本行", 112, 10, 36);
        Put(G(gm, 228, 59), p, 150, 8, 74, 29);
        Lab(p, "上下行", 232, 10, 52);
        Put(G(gm, 379, 59), p, 288, 8, 74, 29);
        Lab(p, "歌名", 368, 10, 40);
        Put(G(gm, 513, 59), p, 412, 8, 74, 29);

        Lab(p, "对齐", 10, 48, 38);
        Put(G(gm, 81, 100), p, 52, 48, 54, 27, true);
        Put(G(gm, 159, 100), p, 106, 48, 54, 27, true);
        Put(G(gm, 238, 100), p, 160, 48, 54, 27, true);
        Lab(p, "描边", 220, 48, 38);
        Put(G(gm, 360, 100), p, 260, 48, 52, 24);
        Put(G(gm, 422, 98), p, 366, 48, 118, 27);

        // 开关行：三个勾选从页首挪到样式行下面，固定框开关紧跟其后
        Put(G(gm, 19, 25), p, 10, 92, 104, 26);
        Put(G(gm, 144, 25), p, 118, 92, 88, 26);
        if (SettingsForm.DetectNativeEdition())
        {
            // 原生版用不上「只显示自己放的」（外挂版声道判据），改用「只认正在出声的电台」
            Put(G(gm, 19, 164), p, 10, 158, 300, 26);
        }
        else
        {
            Put(G(gm, 255, 25), p, 210, 92, 170, 26);
        }

        Put(G(gm, 19, 130), p, 10, 128, 224, 26);
        Put(G(gm, 319, 132), p, 238, 128, 250, 24);
        // 原生版专属：电台识别范围约束（只认实际在出声的电台音频流）
        if (SettingsForm.DetectNativeEdition())
            Put(G(gm, 19, 164), p, 10, 158, 300, 26);

        Hint(p, "「歌词微调…」里是 7 条滑块：宽度、高低、本句 / 相邻句 / 歌名不透明度、行距、弧度。", 10, 188, 490, 36);
        Hint(p, "「自由布局」里可以拖歌词面板；双击它清掉手动位置，回到上面选的贴左 / 贴右。", 10, 226, 490, 36);

        HotBar(p);
    }

    // ---------- 页 3：英文（原来在子弹窗里的五行表） ----------
    static void BuildEnglish(Control en, Panel p)
    {
        if (en == null) return;
        // 表头贴着页顶：原来空出小半页，表头孤零零吊在中间
        Lab(p, "字号", 100, 8, 56);
        Lab(p, "描边", 160, 8, 56);
        Lab(p, "透明(%)", 220, 8, 62);
        Lab(p, "颜色", 286, 8, 80);

        // 五行等距 29：行首标签给到 86 宽，"警用副条"这种四字不再挤；底部给全量热键行腾出两行
        int[] ys = { 29, 57, 85, 112, 140 };
        for (int i = 0; i < ys.Length; i++)
        {
            int y = 32 + i * 29;
            int sy = ys[i];
            Put(G(en, 19, sy), p, 10, y, 86, 26);
            Put(G(en, 106, sy - 4), p, 100, y, 56, 26);
            Put(G(en, 208, sy - 4), p, 160, y, 56, 26);
            Put(G(en, 311, sy - 4), p, 220, y, 62, 26);
            Put(G(en, 396, sy - 4), p, 286, y, 80, 26);
        }

        // 说明紧跟表格：0 和 -1 这两个约定本来就是填表时要看的
        Hint(p, "字号填 0 = 按对应中文字号自动取比例；描边填 -1 = 跟随中文。", 10, 178, 490, 20);

        Put(G(en, 19, 159), p, 10, 201, 400, 24);
        Put(G(en, 362, 159), p, 10, 227, 400, 24);

        Lab(p, "英文对齐", 10, 256, 62);
        int ax = 76;
        foreach (var pos in new int[][] { new int[] { 106, 189 }, new int[] { 168, 189 }, new int[] { 215, 189 }, new int[] { 277, 189 } })
        {
            Put(G(en, pos[0], pos[1]), p, ax, 254, 58, 26, true);
            ax += 62;
        }

        HotBar(p);
    }

    // ---------- 页 4：警用 ----------
    static void BuildPolice(Control gp, Panel p)
    {
        if (gp == null) return;
        // 卡片参数排上面，四路开关排在下面
        Lab(p, "卡片大小", 10, 10, 66);
        Put(G(gp, 89, 138), p, 76, 10, 62, 24);
        Lab(p, "%", 140, 10, 22);
        Lab(p, "描边", 168, 10, 36);
        Put(G(gp, 221, 138), p, 206, 10, 54, 24);
        Put(G(gp, 298, 138), p, 268, 10, 234, 26);

        Lab(p, "卡片位置", 10, 44, 62);
        Put(G(gp, 89, 172), p, 76, 44, 88, 27, true);
        Put(G(gp, 191, 172), p, 164, 44, 88, 27, true);
        Put(G(gp, 294, 172), p, 252, 44, 88, 27, true);

        Lab(p, "卡片对齐", 10, 78, 62);
        Put(G(gp, 93, 206), p, 76, 78, 50, 26, true);
        Put(G(gp, 159, 206), p, 126, 78, 50, 26, true);
        Put(G(gp, 225, 206), p, 176, 78, 50, 26, true);
        Lab(p, "卡片宽度", 236, 78, 62);
        Put(G(gp, 396, 204), p, 300, 78, 62, 24);
        Lab(p, "0 = 自动", 366, 78, 76);

        Lab(p, "卡片透明度", 10, 112, 72);
        Bar(G(gp, 102, 243), p, 86, 110, 200, 26);
        Put(G(gp, 515, 247), p, 292, 112, 60, 24);

        Put(G(gp, 19, 25), p, 10, 150, 360, 26);
        Put(G(gp, 19, 53), p, 10, 178, 370, 26);
        Put(G(gp, 19, 81), p, 10, 206, 262, 26);
        Put(G(gp, 422, 81), p, 340, 206, 112, 27);
        Put(G(gp, 19, 108), p, 10, 234, 320, 26);
        Put(G(gp, 422, 106), p, 340, 234, 112, 27);

        HotBar(p);
    }

    // ---------- 页 5：识别 ----------
    static void BuildBranches(Control gb, Panel p)
    {
        if (gb == null) return;
        bool native = SettingsForm.DetectNativeEdition();
        if (native)
        {
            // 原生版：只留探针路线用得到的项（步长 / 识别强度 / 聚焦键都是外挂版专属，不显示）
            Lab(p, "路人距离", 10, 20, 66);
            Put(G(gb, 100, 122), p, 80, 16, 64, 24);
            Lab(p, "米（0=不限）", 148, 20, 86);
            Lab(p, "闲聊组数", 242, 20, 66);
            Put(G(gb, 100, 83), p, 314, 16, 56, 24);
            Lab(p, "组（0=不限）", 374, 20, 86);

            Lab(p, "识别分支", 10, 66, 64);
            Put(G(gb, 19, 25), p, 80, 64, 100, 26);
            Put(G(gb, 159, 25), p, 186, 64, 100, 26);
            Put(G(gb, 300, 25), p, 292, 64, 100, 26);
            Put(G(gb, 441, 25), p, 390, 64, 100, 26);

            Hint(p, "原生版：改完路人限制 / 分支要点「应用到引擎（重启）」生效。", 10, 108, 500, 22);
            Hint(p, "听歌或电台节目期间不显示路人闲聊；警用不受距离和组数影响。", 10, 132, 500, 22);
            Put(G(gb, 428, 55), p, 184, 176, 152, 32);
            HotBar(p);
            return;
        }

        // 外挂版：音频识别路线的参数 + 聚焦键；原生版的路人距离 / 组数不显示
        Lab(p, "识别步长", 10, 12, 66);
        var stepPanel = G(gb, 98, 85);
        if (stepPanel != null)
        {
            Put(stepPanel, p, 80, 10, 434, 30);
            LayoutRadios(stepPanel, new int[] { 0, 146, 274 }, new int[] { 142, 124, 152 });
        }

        Lab(p, "路人识别", 10, 50, 66);
        var npcPanel = G(gb, 98, 155);
        if (npcPanel != null)
        {
            Put(npcPanel, p, 80, 48, 240, 30);
            LayoutRadios(npcPanel, new int[] { 0, 76, 152 }, new int[] { 72, 72, 62 });
        }

        Lab(p, "聚焦键（按住）", 10, 88, 112);
        Lab(p, "步行", 126, 88, 34);
        Put(G(gb, 174, 187), p, 162, 86, 78, 24);
        Lab(p, "车上", 246, 88, 34);
        Put(G(gb, 324, 187), p, 282, 86, 78, 24);
        Put(G(gb, 430, 187), p, 368, 88, 132, 26);

        // 识别分支这组开关挪到样式行下面
        Lab(p, "识别分支", 10, 126, 64);
        Put(G(gb, 19, 25), p, 80, 124, 100, 26);
        Put(G(gb, 159, 25), p, 186, 124, 100, 26);
        Put(G(gb, 300, 25), p, 292, 124, 100, 26);
        Put(G(gb, 441, 25), p, 390, 124, 100, 26);

        // 「应用到引擎」紧跟在说明下方
        Put(G(gb, 428, 55), p, 340, 216, 152, 30);

        Hint(p, "改完分支 / 步长要点「应用到引擎（重启）」才写进 engine.json。", 10, 166, 490, 22);
        Hint(p, "0.5 秒档和 1.0 秒档占用几乎一样；0.25 秒最跟手，但多吃约六成 CPU。", 10, 190, 490, 22);

        HotBar(p);
    }

    // 面板里的几个单选按"原来的左右顺序"排开，不能按控件集合顺序（那是添加顺序，跟视觉顺序不一样）
    static void LayoutRadios(Control panel, int[] xs, int[] ws)
    {
        var arr = new List<Control>();
        foreach (Control c in panel.Controls) if (c is RadioButton) arr.Add(c);
        arr.Sort(delegate(Control a, Control b) { return a.Left.CompareTo(b.Left); });
        for (int i = 0; i < arr.Count && i < xs.Length; i++)
        {
            arr[i].Left = S(xs[i]);
            arr[i].Top = S(2);
            arr[i].Width = S(ws[i]);
            arr[i].Height = S(25);
        }
    }

    // ---------- 页 6：系统 ----------
    static void BuildSystem(Form f, Control gd, Panel p)
    {
        // 原生版由 GtaSub.asi 插件在游戏加载时自动拉起本程序，启动相关项不再需要：
        // 开机自启 / 随游戏一起打开（脚本钩子）直接从页面隐藏，只留四个运行期开关。
        // 手柄喇叭三态在 nativeOnly 纯探针模式下没有采集链路，也一并从页面隐藏。
        string[] keepPrefix = { "仅游戏内显示", "游戏退出后同时关闭", "启动时检查字幕库完整性", "诊断模式" };
        int y = 32;
        foreach (string prefix in keepPrefix)
        {
            Control hit = null;
            foreach (Control c in f.Controls)
            {
                if (!(c is CheckBox) || c.Top <= 600) continue;
                if (c.Text != null && c.Text.StartsWith(prefix)) { hit = c; break; }
            }
            if (hit != null)
            {
                Put(hit, p, 10, y, 490, 24);
                y += 24;
            }
        }
        foreach (Control c in f.Controls)
        {
            if (!(c is CheckBox)) continue;
            string tx = c.Text ?? "";
            if (tx.StartsWith("开机自动启动") || tx.StartsWith("随游戏一起打开"))
            {
                c.Parent = f;
                c.Visible = false;
            }
        }
        foreach (string nm in new string[] { "dualModeAuto", "dualModeOn", "dualModeOff" })
        {
            var dc = ByName(f, nm);
            if (dc != null) { dc.Parent = f; dc.Visible = false; }
        }

        // 「显示模式」这词没人看得懂：它管的其实是"字幕贴在哪块显示器上"。
        // 跟随游戏 = 跟游戏窗口所在的那块屏；记住位置 = 钉在用户把它拖过去的那块屏。
        // 这一行放最上面，六个开关整体往下挪
        Lab(p, "字幕放哪块屏", 10, 8, 100);
        if (gd != null)
        {
            var m1 = G(gd, 81, 14);
            var m2 = G(gd, 189, 14);
            if (m1 != null) { m1.Text = "跟游戏所在屏"; Put(m1, p, 116, 6, 130, 27, true); }
            if (m2 != null) { m2.Text = "钉在我放的屏"; Put(m2, p, 252, 6, 130, 27, true); }
            var mTip = new ToolTip { AutoPopDelay = 15000, InitialDelay = 250, ReshowDelay = 120 };
            if (m1 != null) mTip.SetToolTip(m1, "游戏窗口跑到哪块显示器，字幕就跟到哪块。\n只有一块屏的话，两个选项效果一样。");
            if (m2 != null) mTip.SetToolTip(m2, "字幕钉在你把它拖过去的那块显示器上，游戏换屏它也不动。\n双屏、想把字幕固定在副屏时用这个。");
        }

        // 两个弹窗入口排一行；「设置…」改成只开「游戏识别」小窗
        var more = ByText(f, "设置…");
        if (more != null)
        {
            more.Text = "游戏识别…";
            Put(more, p, 10, 140, 150, 32);
        }

        Hint(p, "插件随游戏加载会自动拉起本程序，游戏退出后自动关闭，无需设置开机自启或启动器挂钩。", 10, 180, 490, 34);
        Hint(p, "热键不习惯可以改，也能整个关掉 —— 点上面的「快捷键…」。", 10, 218, 490, 22);

        var hotBtn = new Button
        {
            Text = "快捷键…",
            Bounds = new Rectangle(S(166), S(140), S(100), S(32)),
            FlatStyle = FlatStyle.Flat,
            UseVisualStyleBackColor = false,
            Font = host != null ? host.Font : SystemFonts.DefaultFont
        };
        hotBtn.Click += delegate { try { HotkeyForm.Show(host); } catch (Exception ex) { MessageBox.Show(ex.Message, "快捷键"); } };
        p.Controls.Add(hotBtn);
        BtnTone(hotBtn);

        // 色调开关（深↔浅）：原来在自绘标题栏上，现挪到「系统」页最底下一行
        Lab(p, "深色模式", 10, 252, 60, 26);
        var toneSw = Theme2.CreateThemeSwitch();
        if (toneSw != null)
        {
            toneSw.Bounds = new Rectangle(S(70), S(254), S(46), S(22));
            p.Controls.Add(toneSw);
            toneSw.BringToFront();
        }
    }

    // ---------- 工具 ----------
    static Control Group(Control root, string textPrefix)
    {
        foreach (Control c in root.Controls)
            if (c is GroupBox && c.Text != null && c.Text.StartsWith(textPrefix)) return c;
        Misses.Add("group:" + textPrefix);
        return null;
    }

    static Control enPanel(Control gse)
    {
        if (gse == null) return null;
        foreach (Control c in gse.Controls)
            if (c is Panel) return c;
        Misses.Add("enPanel");
        return null;
    }

    static Control G(Control parent, int left, int top)
    {
        if (parent == null) return null;
        // 表里的坐标是从"缩放后的截图"上量的（×1.0657），控件本体是未缩放的设计坐标，先除回去
        int l = (int)Math.Round(left / KSCALE);
        int t = (int)Math.Round(top / KSCALE);
        Control best = null; int bestD = 999;
        foreach (Control c in parent.Controls)
        {
            // 主题给数字框 / 滑条套的自绘替身（SkinNum / SkinTrack）与宿主同坐标且叠在最上层，
            // 不跳过的话「字号 / 电台描边 / 路人描边」这里 G 会抓到替身搬去新页，真正的宿主留在
            // 隐藏的旧分组框里；窗体 Shown 时主题按宿主可见性同步，替身又被一起藏掉 →
            // 第一次打开字幕页只剩标签，数字框和滑条都不见了。
            string tn = c.GetType().Name;
            if (tn == "SkinNum" || tn == "SkinTrack") continue;
            int d = Math.Abs(c.Left - l) + Math.Abs(c.Top - t);
            if (d < bestD) { bestD = d; best = c; }
        }
        if (best != null && Math.Abs(best.Left - l) <= 4 && Math.Abs(best.Top - t) <= 4) return best;
        Misses.Add((parent.Text ?? parent.GetType().Name) + "@" + l + "," + t);
        return null;
    }

    static Control ByText(Control parent, string prefix)
    {
        foreach (Control c in parent.Controls)
            if (c.Text != null && c.Text.StartsWith(prefix)) return c;
        return null;
    }

    static Control ByName(Control root, string name)
    {
        foreach (Control c in root.Controls)
        {
            if (c.Name == name) return c;
            if (c.HasChildren) { var r = ByName(c, name); if (r != null) return r; }
        }
        return null;
    }

    static void Put(Control c, Control page, int x, int y, int w, int h, bool seg = false)
    {
        if (c == null) return;
        Control oldP = c.Parent;
        Rectangle oldB = c.Bounds;
        c.Parent = page;
        c.Bounds = new Rectangle(S(x), S(y), S(w), S(h));
        c.Visible = true;
        // 数字框 / 滑条被主题换成了"自绘替身"（SkinNum / SkinTrack，挂在原父容器上，按 Bounds 对齐）。
        // 控件搬走后替身留在旧容器里，页面上就只剩标签没有框——把它一起搬到新页并重新对齐。
        if (oldP != null && oldP != page) MoveOverlay(oldP, oldB, page, c.Bounds);
        if (seg && c is CheckBox)
        {
            var cb = (CheckBox)c;
            cb.Appearance = Appearance.Button;
            cb.TextAlign = ContentAlignment.MiddleCenter;
            cb.AutoSize = false;
        }
        if (c is CheckBox) ((CheckBox)c).AutoSize = false;
    }

    static void MoveOverlay(Control oldParent, Rectangle oldB, Control page, Rectangle newB)
    {
        var hits = new List<Control>();
        foreach (Control k in oldParent.Controls)
        {
            string tn = k.GetType().Name;
            if (tn != "SkinNum" && tn != "SkinTrack") continue;
            if (Math.Abs(k.Left - oldB.Left) <= 1 && Math.Abs(k.Top - oldB.Top) <= 1) hits.Add(k);
        }
        foreach (var k in hits)
        {
            try
            {
                oldParent.Controls.Remove(k);
                page.Controls.Add(k);
                k.Bounds = newB;
                k.Visible = true;
                k.BringToFront();
            }
            catch { }
        }
    }

    static void Bar(Control c, Control page, int x, int y, int w, int h)
    {
        if (c == null) return;
        var tb = c as TrackBar;
        if (tb != null) { tb.TickStyle = TickStyle.None; tb.AutoSize = false; }
        Put(c, page, x, y, w, h);
    }

    static void Lab(Control page, string text, int x, int y, int w, int h = 24)
    {
        var l = new Label
        {
            Text = text,
            AutoSize = false,
            TextAlign = ContentAlignment.MiddleLeft,
            Bounds = new Rectangle(S(x), S(y), S(w), S(h)),
            Tag = "t2-tabtext",
            Font = host != null ? host.Font : SystemFonts.DefaultFont,
            ForeColor = Theme2.PBtnFg
        };
        page.Controls.Add(l);
    }

    // 页脚那截空白不是留着好看的：把 7 个可自定义热键全列出来（F5~F11 按序排），
    // 改过键以后翻到哪页都能核对，不必特意回系统页。
    // 关掉的键（空串）自动不出现，所以不存在"写着一个按了没反应的键"。
    // 名称和「快捷键…」窗口保持一致并带一点说明，别再只写两个字让人猜。
    static void HotBar(Panel p)
    {
        string[][] all = new string[][]
        {
            new string[] { "自由布局", Style.HotLayout }, new string[] { "多路演示", Style.HotDemo },
            new string[] { "字幕总开关", Style.HotCaption }, new string[] { "打开设置", Style.HotSettings },
            new string[] { "歌词开关", Style.HotMusic }, new string[] { "仅游戏内显示", Style.HotFollow },
            new string[] { "英文歌词", Style.HotEnglish }
        };
        var font = host != null ? host.Font : SystemFonts.DefaultFont;
        var rows = new List<string>();
        string sep = " · ";
        string prefix = "热键    ";
        string cur = "";
        int ind = 52;
        try { ind = 10 + TextRenderer.MeasureText(prefix, font).Width + 2; } catch { }
        for (int i = 0; i < all.Length; i++)
        {
            string v = all[i][1];
            if (string.IsNullOrEmpty(v)) continue;
            string item = all[i][0] + " " + v;
            bool firstRow = rows.Count == 0;
            string head = cur.Length == 0 ? (firstRow ? prefix : "") : cur + sep;
            string cand = head + item;
            int maxW = firstRow ? S(500) : S(500 - ind);
            int cw = 0;
            try { cw = TextRenderer.MeasureText(cand, font).Width; } catch { cw = cand.Length * 9; }
            if (cur.Length > 0 && cw > maxW)
            {
                rows.Add(cur);
                cur = item;
            }
            else cur = cand;
        }
        if (cur.Length > 0) rows.Add(cur);
        for (int i = 0; i < rows.Count && i < 2; i++)
        {
            if (i == 0) Hint(p, rows[i], 10, 284, 500, 22);
            else Hint(p, rows[i], ind, 306, 500 - ind, 22);
        }
    }
    static void Hint(Control page, string text, int x, int y, int w, int h)
    {
        var l = new Label
        {
            Text = text,
            AutoSize = false,
            TextAlign = ContentAlignment.TopLeft,
            Bounds = new Rectangle(S(x), S(y), S(w), S(h)),
            Tag = "t2-tabtext2",
            ForeColor = Theme2.PBtnFgDim,
            Font = host != null ? host.Font : SystemFonts.DefaultFont
        };
        page.Controls.Add(l);
    }
}