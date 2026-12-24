using System;
using System.Collections.Generic;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows.Forms;

// 界面缩放规则（预览与后续合入共用）
//   设计尺寸固定 520x424 逻辑像素，实际像素 = 设计 x s。
//   s = max(DPI 比例, 占屏比例)，再用"屏幕放得下"的上限压住，最后夹在 0.85~2.20。
//   - DPI 比例：保证框永远不小于系统给的字号，不然 150% 下字会顶出框。
//   - 占屏比例：4K 不开缩放时按屏放大，避免整个界面小得像贴纸。
//   - 上限：小屏 + 高缩放时不超出工作区（这是旧代码 Math.Max(sDpi, ...) 的坑）。
static class UiScale
{
    [DllImport("user32.dll")]
    static extern uint GetDpiForWindow(IntPtr hwnd);

    public const int DesignW = 520;
    public const int DesignH = 424;

    public const float MinS = 0.85f;
    public const float MaxS = 2.20f;
    public const float HeightRatio = 0.42f;   // 目标：占工作区高度约 42%
    public const float FitW = 0.90f;          // 最多占工作区宽度 90%
    public const float FitH = 0.88f;          // 最多占工作区高度 88%

    public static float Dpi(Form f)
    {
        try
        {
            if (f != null && f.IsHandleCreated)
            {
                uint d = GetDpiForWindow(f.Handle);
                if (d >= 72 && d <= 480) return d / 96f;
            }
        }
        catch { }
        try { using (var g = Graphics.FromHwnd(IntPtr.Zero)) return g.DpiX / 96f; }
        catch { }
        return 1f;
    }

    public static float FitMax(Rectangle wa)
    {
        float byW = wa.Width * FitW / DesignW;
        float byH = wa.Height * FitH / DesignH;
        return Math.Min(byW, byH);
    }

    public static float Compute(Rectangle wa, float dpi)
    {
        float occupancy = wa.Height * HeightRatio / DesignH;
        float s = Math.Max(dpi, occupancy);
        float fit = FitMax(wa);
        if (s > fit) s = fit;
        if (s < MinS) s = MinS;
        if (s > MaxS) s = MaxS;
        return s;
    }

    public static string Explain(Rectangle wa, float dpi, float s)
    {
        float occupancy = wa.Height * HeightRatio / DesignH;
        return string.Format(
            "work={0}x{1} dpi={2:0.##} occupancy={3:0.###} fitMax={4:0.###} -> s={5:0.###} => {6}x{7} px",
            wa.Width, wa.Height, dpi, occupancy, FitMax(wa), s,
            (int)Math.Round(DesignW * s), (int)Math.Round(DesignH * s));
    }

    // 控件坐标与尺寸按 s 缩放（递归）。用四舍五入而不是截断，
    // 否则 1.25 / 1.5 这类非整数倍会一点点把控件挤窄，累积到右边就压字。
    public static void ScaleAll(Control parent, float s)
    {
        foreach (Control c in parent.Controls)
        {
            var b = c.Bounds;
            c.Bounds = new Rectangle(
                (int)Math.Round(b.X * s), (int)Math.Round(b.Y * s),
                (int)Math.Round(b.Width * s), (int)Math.Round(b.Height * s));
            if (c.HasChildren) ScaleAll(c, s);
        }
    }

    // 缩完之后把"字比框宽"的那几个补齐：只加宽，不动位置，不动多行说明文字
    public static void FitTexts(Control parent)
    {
        foreach (Control c in parent.Controls)
        {
            if (c.HasChildren) FitTexts(c);
            if (c.Height >= 32) continue;                 // 多行说明，靠换行，不算溢出
            if (c is TextBox || c is NumericUpDown || c is TrackBar || c is ComboBox) continue;

            string t = c.Text;
            if (string.IsNullOrEmpty(t)) continue;

            int pad = 4;
            if (c is CheckBox || c is RadioButton) pad = 20;
            else if (c is Button) pad = 12;

            Size need = TextRenderer.MeasureText(t, c.Font, new Size(int.MaxValue, int.MaxValue),
                TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix);
            int want = need.Width + pad;
            if (want > c.Width)
            {
                if (c is Button) c.Width = want;          // 按钮自己长宽，不压别人
                else c.Width = want;                      // 标签/勾选：加宽到刚好放下
            }
        }
    }

    // 字号只按 s / dpi 缩放：系统已经按 DPI 把字放大了，这里只补"超出 DPI 的那部分"
    public static void ScaleFonts(Control root, float ratio)
    {
        if (ratio <= 0f || Math.Abs(ratio - 1f) < 0.001f) return;
        var list = new List<KeyValuePair<Control, Font>>();
        Collect(root, list);
        for (int i = 0; i < list.Count; i++)
        {
            Control c = list[i].Key; Font f = list[i].Value;
            try { c.Font = new Font(f.FontFamily, Math.Max(6f, f.SizeInPoints * ratio), f.Style); } catch { }
        }
    }

    static void Collect(Control c, List<KeyValuePair<Control, Font>> list)
    {
        list.Add(new KeyValuePair<Control, Font>(c, c.Font));
        foreach (Control ch in c.Controls) Collect(ch, list);
    }
}