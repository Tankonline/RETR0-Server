// Project RETR0 - control panel for the RETR0 server package ("RETR0 Server.exe").
//
// A window over the existing scripts. It does not replace them: every action runs retr0_server.cmd / client.cmd
// (the package's own wrappers for retr0_server.ps1 / client.ps1), adb, or an HTTP call to the local sync service, so the Python services and scripts stay plain files that can be edited
// and restarted without rebuilding this program. The exe must sit in the server package folder (next to
// retr0_server.ps1); it finds everything relative to its own location.
//
// Build (Windows' own C# compiler, .NET Framework 4.x, C# 5 syntax only):  tools\control_panel\build.cmd
// Independently written for Project RETR0. Listens on nothing; talks only to 127.0.0.1 and adb.
//
// UI (0.4): dark/light theme, left navigation rail, Overview screen, activity feed, "stopped unexpectedly" toast.
// Everything is drawn in code (GDI+ and Segoe MDL2 Assets / Segoe Fluent Icons glyphs); the RETRO logo is a small
// PNG embedded below as base64, so this stays one source file with no image files next to the exe.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Net;
using System.Net.NetworkInformation;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("RETR0 Server")]
[assembly: System.Reflection.AssemblyProduct("Project RETR0")]
[assembly: System.Reflection.AssemblyVersion("0.5.0.0")]

namespace Retr0
{
    static class Program
    {
        [DllImport("user32.dll")]
        static extern bool SetProcessDPIAware();

        [STAThread]
        static void Main()
        {
            try { SetProcessDPIAware(); } catch { }   // crisp text at 125/150 % instead of a stretched bitmap
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            float scale = 1f;
            try { using (var g = Graphics.FromHwnd(IntPtr.Zero)) scale = g.DpiX / 96f; } catch { }
            Ui.Init(scale);
            string root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            if (!File.Exists(Path.Combine(root, "retr0_server.ps1")))
            {
                MessageBox.Show("RETR0 Server.exe must be in the server package folder, next to retr0_server.ps1.\n\n" +
                                "Folder: " + root, "RETR0 Server", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            Application.Run(new MainForm(root));
        }
    }

    sealed class Product
    {
        public int Id; public string Currency; public long Amount;
        public Product(int id, string currency, long amount) { Id = id; Currency = currency; Amount = amount; }
        public override string ToString()
        {
            return string.Format("{0:N0} {1}   (product {2}, {3})", Amount, Currency, Id,
                Currency == "Gold" ? "claim from Notifications" : "credited at once with a popup");
        }
    }

    // ====================================================================== look and feel
    sealed class Theme
    {
        public bool Dark;
        public Color Bg, Rail, Card, Card2, Line, Ink, Mut, Dim, Acc, Ok, Warn, Bad, Hdr, Input;

        public static readonly Theme DarkTheme = new Theme
        {
            Dark = true, Bg = C(0x0f1216), Rail = C(0x13171c), Card = C(0x181d24), Card2 = C(0x1e242d), Line = C(0x283039),
            Ink = C(0xe7eaf0), Mut = C(0x8d97a6), Dim = C(0x5d6672), Acc = C(0x4c9aff), Ok = C(0x2fbf71),
            Warn = C(0xf0a83a), Bad = C(0xef5350), Hdr = C(0x0b0e12), Input = C(0x0f1216)
        };
        public static readonly Theme LightTheme = new Theme
        {
            Dark = false, Bg = C(0xf3f4f6), Rail = C(0xe9ebef), Card = C(0xffffff), Card2 = C(0xf6f7f9), Line = C(0xdde1e7),
            Ink = C(0x1a1f27), Mut = C(0x5b6573), Dim = C(0x8a94a2), Acc = C(0x0b67d6), Ok = C(0x178a50),
            Warn = C(0xb26a00), Bad = C(0xc62828), Hdr = C(0xffffff), Input = C(0xffffff)
        };
        public static Theme T = DarkTheme;

        // The output console and log view stay dark in both themes.
        public static readonly Color ConBg = C(0x0a0c0f), ConInk = C(0xc8ced8), ConCmd = C(0x7fb6ff), ConOk = C(0x59d08f),
                                     ConErr = C(0xff7b78), ConDim = C(0x6b7684), ConWarn = C(0xf0a83a);

        public static Color C(int rgb) { return Color.FromArgb(255, (rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255); }

        public static Color Mix(Color a, Color b, double t)
        {
            return Color.FromArgb(255, (int)(a.R + (b.R - a.R) * t), (int)(a.G + (b.G - a.G) * t), (int)(a.B + (b.B - a.B) * t));
        }
    }

    // Segoe MDL2 Assets (Windows 10) / Segoe Fluent Icons (Windows 11) code points.
    static class G
    {
        public const string Overview = "", Server = "", Phone = "", Gift = "", Folder = "",
            Doc = "", Play = "", Stop = "", Restart = "", Info = "", Theme = "",
            Warn = "", Copy = "", Clear = "", Down = "", Up = "", Send = "",
            Edit = "", Devices = "", Check = "", Undo = "", Repair = "", Delete = "",
            OpenFile = "", OpenFolder = "", Console = "", Timer = "\uE916", Tablet = "\uE70A",
            Shop = "\uE719", Shield = "\uEA18", People = "\uE716", Settings = "\uE713",
            Team = "\uE902", Assets = "\uE7B8";
    }

    static class Ui
    {
        public static float S = 1f;
        public static Font Body, Small, Semi, SemiSmall, H1, Title, Big, Mono, MonoSmall, Tag, Glyph, GlyphBig;
        public const TextFormatFlags Line = TextFormatFlags.NoPrefix | TextFormatFlags.VerticalCenter |
                                            TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPadding;
        public const TextFormatFlags Wrap = TextFormatFlags.NoPrefix | TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl;

        public static void Init(float scale)
        {
            S = scale <= 0 ? 1f : scale;
            Body = new Font("Segoe UI", 9.5f); Small = new Font("Segoe UI", 8.75f);
            Semi = new Font("Segoe UI Semibold", 9.5f); SemiSmall = new Font("Segoe UI Semibold", 8.25f);
            H1 = new Font("Segoe UI Semibold", 15f); Title = new Font("Segoe UI Semibold", 14.5f); Big = new Font("Segoe UI Semibold", 14f);
            Tag = new Font("Segoe UI Semibold", 6.75f);
            Mono = Pick(new[] { "Cascadia Mono", "Consolas" }, 9.5f) ?? new Font("Courier New", 9.5f);
            MonoSmall = Pick(new[] { "Cascadia Mono", "Consolas" }, 9f) ?? new Font("Courier New", 9f);
            Glyph = Pick(new[] { "Segoe Fluent Icons", "Segoe MDL2 Assets" }, 10f);      // null = no icons, text only
            GlyphBig = Pick(new[] { "Segoe Fluent Icons", "Segoe MDL2 Assets" }, 12f);
        }

        static Font Pick(string[] names, float size)
        {
            foreach (var n in names)
            {
                var f = new Font(n, size);
                if (string.Equals(f.Name, n, StringComparison.OrdinalIgnoreCase)) return f;
                f.Dispose();
            }
            return null;
        }

        public static int P(int v) { return (int)Math.Round(v * S); }

        public static GraphicsPath Round(RectangleF r, float rad)
        {
            var p = new GraphicsPath();
            float d = Math.Min(rad * 2, Math.Min(r.Width, r.Height));
            if (d <= 0) { p.AddRectangle(r); return p; }
            p.AddArc(r.X, r.Y, d, d, 180, 90);
            p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }

        public static void FillRound(Graphics g, Color c, RectangleF r, float rad)
        {
            using (var b = new SolidBrush(c)) using (var p = Round(r, rad)) g.FillPath(b, p);
        }

        public static void DrawRound(Graphics g, Color c, RectangleF r, float rad, float width)
        {
            using (var pen = new Pen(c, width)) using (var p = Round(r, rad)) g.DrawPath(pen, p);
        }

        public static void Dot(Graphics g, Color c, float cx, float cy, float r)
        {
            using (var b = new SolidBrush(c)) g.FillEllipse(b, cx - r, cy - r, r * 2, r * 2);
        }

        public static void Smooth(Graphics g) { g.SmoothingMode = SmoothingMode.AntiAlias; g.PixelOffsetMode = PixelOffsetMode.HighQuality; }

        public static int TextW(string s, Font f)
        {
            if (string.IsNullOrEmpty(s)) return 0;
            return TextRenderer.MeasureText(s, f, new Size(int.MaxValue, int.MaxValue), TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding).Width;
        }

        public static void Text(Graphics g, string s, Font f, Color c, Rectangle r) { TextRenderer.DrawText(g, s ?? "", f, r, c, Line); }
        public static void TextRight(Graphics g, string s, Font f, Color c, Rectangle r) { TextRenderer.DrawText(g, s ?? "", f, r, c, Line | TextFormatFlags.Right); }

        public static void Icon(Graphics g, string glyph, Color c, Rectangle r, Font f)
        {
            if (f == null || string.IsNullOrEmpty(glyph)) return;
            TextRenderer.DrawText(g, glyph, f, r, c, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter |
                                                    TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.SingleLine);
        }

        public static Color Surface(Control c) { return c.Parent != null ? c.Parent.BackColor : Theme.T.Bg; }

        public static void UserPainted(Control c)
        {
            typeof(Control).GetMethod("SetStyle", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)
                .Invoke(c, new object[] { ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint |
                                          ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true });
        }
    }

    static class Native
    {
        [DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);
        [DllImport("uxtheme.dll", CharSet = CharSet.Unicode)]
        static extern int SetWindowTheme(IntPtr hwnd, string app, string idList);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        static extern IntPtr SendMessage(IntPtr hwnd, int msg, IntPtr wParam, string lParam);

        // Dark title bar on Windows 10 20H1+ / 11 (attribute 20; 19 on older 10 builds). Does nothing elsewhere.
        public static void DarkTitleBar(Form f, bool dark)
        {
            try
            {
                int v = dark ? 1 : 0;
                if (DwmSetWindowAttribute(f.Handle, 20, ref v, 4) != 0) DwmSetWindowAttribute(f.Handle, 19, ref v, 4);
            }
            catch { }
        }

        // Dark scroll bars on lists and text boxes (Windows 10 1809+). Does nothing elsewhere.
        public static void Scrollbars(Control c, bool dark)
        {
            try { SetWindowTheme(c.Handle, dark ? "DarkMode_Explorer" : "Explorer", null); } catch { }
        }

        public static void Cue(TextBox t, string text)
        {
            try { SendMessage(t.Handle, 0x1501, (IntPtr)1, text); } catch { }   // EM_SETCUEBANNER
        }
    }

    // ====================================================================== controls
    interface IMeasure { int MeasureHeight(int width); }

    enum BtnKind { Normal, Primary, Go, Danger, DangerOutline, Chip }

    sealed class UiButton : Button
    {
        BtnKind kind; bool large, hot, pressed, selected; string glyph;
        public int MinWidth;

        public UiButton(string text, string glyph, BtnKind kind, bool large)
        {
            Ui.UserPainted(this);
            this.glyph = glyph; this.kind = kind; this.large = large;
            Text = text;
            Font = large ? Ui.Semi : Ui.Body;
            Cursor = Cursors.Hand;
            FlatStyle = FlatStyle.Flat; FlatAppearance.BorderSize = 0; UseVisualStyleBackColor = false;
            MinWidth = kind == BtnKind.Chip || string.IsNullOrEmpty(text) ? 0 : Ui.P(large ? 112 : 92);
            Margin = new Padding(0, 0, Ui.P(8), Ui.P(8));
            Size = GetPreferredSize(Size.Empty);
        }

        public BtnKind Kind { get { return kind; } set { if (kind != value) { kind = value; Invalidate(); } } }
        public bool Selected { get { return selected; } set { if (selected != value) { selected = value; Invalidate(); } } }
        public string Glyph { get { return glyph; } set { glyph = value; Invalidate(); } }
        bool HasGlyph { get { return Ui.Glyph != null && !string.IsNullOrEmpty(glyph); } }

        public override Size GetPreferredSize(Size proposed)
        {
            int h = Ui.P(large ? 40 : kind == BtnKind.Chip ? 30 : 32);
            bool hasText = !string.IsNullOrEmpty(Text);
            if (!hasText) return new Size(h, h);
            int w = Ui.P(kind == BtnKind.Chip ? 12 : 14) * 2 + Ui.TextW(Text, Font);
            if (HasGlyph) w += Ui.P(16) + Ui.P(7);
            return new Size(Math.Max(w, MinWidth), h);
        }

        public void Fit() { Size = GetPreferredSize(Size.Empty); }

        protected override void OnMouseEnter(EventArgs e) { hot = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { hot = false; pressed = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnMouseDown(MouseEventArgs e) { if (e.Button == MouseButtons.Left) { pressed = true; Invalidate(); } base.OnMouseDown(e); }
        protected override void OnMouseUp(MouseEventArgs e) { pressed = false; Invalidate(); base.OnMouseUp(e); }
        protected override void OnEnabledChanged(EventArgs e) { Invalidate(); base.OnEnabledChanged(e); }

        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; var surface = Ui.Surface(this);
            g.Clear(surface); Ui.Smooth(g);
            Color bg, border, fg; bool filled = false;
            switch (kind)
            {
                case BtnKind.Primary: bg = border = t.Acc; fg = Color.White; filled = true; break;
                case BtnKind.Go: bg = border = t.Ok; fg = Color.White; filled = true; break;
                case BtnKind.Danger: bg = border = t.Bad; fg = Color.White; filled = true; break;
                case BtnKind.DangerOutline: bg = surface; border = Theme.Mix(surface, t.Bad, 0.6); fg = t.Bad; break;
                case BtnKind.Chip:
                    bg = selected ? Theme.Mix(t.Card, t.Acc, 0.16) : t.Card2;
                    border = selected ? Theme.Mix(t.Card, t.Acc, 0.55) : t.Line;
                    fg = selected ? t.Acc : t.Ink; break;
                default: bg = t.Card2; border = t.Line; fg = t.Ink; break;
            }
            if (!Enabled) { fg = t.Dim; if (filled) { bg = t.Card2; border = t.Line; } }
            else if (pressed) bg = filled ? Theme.Mix(bg, Color.Black, 0.15) : Theme.Mix(bg, t.Acc, 0.14);
            else if (hot) { if (filled) bg = Theme.Mix(bg, Color.White, 0.12); else border = kind == BtnKind.DangerOutline ? t.Bad : t.Acc; }

            float rad = Ui.P(5);
            var r = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
            Ui.FillRound(g, bg, r, rad);
            Ui.DrawRound(g, border, r, rad, 1f);
            if (Focused && ShowFocusCues)
                Ui.DrawRound(g, filled ? Color.White : t.Acc, new RectangleF(2.5f, 2.5f, Width - 5.5f, Height - 5.5f), rad - 2, 1f);

            bool hasText = !string.IsNullOrEmpty(Text);
            int gw = HasGlyph ? Ui.P(16) : 0, gap = HasGlyph && hasText ? Ui.P(7) : 0;
            int tw = hasText ? Ui.TextW(Text, Font) : 0;
            int x = Math.Max(Ui.P(8), (Width - gw - gap - tw) / 2);
            if (!hasText) x = (Width - gw) / 2;
            if (HasGlyph) Ui.Icon(g, glyph, fg, new Rectangle(x, 0, gw, Height), Ui.Glyph);
            if (hasText) Ui.Text(g, Text, Font, fg, new Rectangle(x + gw + gap, 0, Math.Max(0, Width - x - gw - gap - Ui.P(6)), Height));
        }
    }

    sealed class Toggle : CheckBox
    {
        public Toggle(string text, bool on, int height)
        {
            Ui.UserPainted(this);
            Text = text; Checked = on; AutoSize = false; Font = Ui.Body; Cursor = Cursors.Hand;
            Size = new Size(Ui.P(34) + Ui.P(9) + Ui.TextW(text, Font) + Ui.P(6), height);
            Margin = new Padding(0, 0, Ui.P(14), Ui.P(8));
        }

        protected override void OnCheckedChanged(EventArgs e) { base.OnCheckedChanged(e); Invalidate(); }

        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics;
            g.Clear(Ui.Surface(this)); Ui.Smooth(g);
            int w = Ui.P(34), h = Ui.P(18), y = (Height - h) / 2;
            var track = new RectangleF(1, y, w, h);
            Ui.FillRound(g, Checked ? t.Acc : t.Dim, track, h / 2f);
            if (Focused && ShowFocusCues) Ui.DrawRound(g, t.Ink, RectangleF.Inflate(track, 1.5f, 1.5f), h / 2f + 1.5f, 1f);
            float k = h - Ui.P(6), kx = Checked ? 1 + w - Ui.P(3) - k : 1 + Ui.P(3);
            using (var b = new SolidBrush(Color.White)) g.FillEllipse(b, kx, y + Ui.P(3), k, k);
            Ui.Text(g, Text, Font, Enabled ? t.Ink : t.Dim, new Rectangle(w + Ui.P(9), 0, Width - w - Ui.P(9), Height));
        }
    }

    // Grey explanatory text under a row of buttons.
    sealed class Hint : Label
    {
        public Hint(string text) { Text = text; AutoSize = false; Font = Ui.Body; UseMnemonic = false; ForeColor = Theme.T.Mut; }
    }

    // A rounded panel that stacks its rows top to bottom and sizes them itself (one row can fill the rest).
    class Card : Panel, IMeasure
    {
        public string Title, Note; public bool Danger; public Control FillRow; public int FillMin;
        readonly List<Control> rows = new List<Control>();

        public Card(string title, string note)
        {
            Title = title; Note = note; DoubleBuffered = true; ResizeRedraw = true;
            int p = Ui.P(16);
            Padding = new Padding(p, title != null ? Ui.P(44) : Ui.P(14), p, Ui.P(12));
            FillMin = Ui.P(130);
        }

        public T Add<T>(T c) where T : Control { rows.Add(c); Controls.Add(c); return c; }
        public void SetNote(string note) { if (note != Note) { Note = note; Invalidate(); } }
        static int Gap { get { return Ui.P(8); } }

        static int RowHeight(Control c, int w)
        {
            var m = c as IMeasure; if (m != null) return m.MeasureHeight(w);
            var f = c as FlowLayoutPanel; if (f != null) return f.GetPreferredSize(new Size(Math.Max(1, w), 0)).Height;
            var l = c as Label;
            if (l != null) return TextRenderer.MeasureText(l.Text, l.Font, new Size(Math.Max(1, w), int.MaxValue), Ui.Wrap).Height + Ui.P(2);
            return c.Height;
        }

        public int MeasureHeight(int width)
        {
            int w = width - Padding.Horizontal, h = Padding.Vertical;
            for (int i = 0; i < rows.Count; i++)
                h += (i > 0 ? Gap : 0) + (rows[i] == FillRow ? FillMin : RowHeight(rows[i], w));   // never the fill row's current height
            return h;
        }

        protected override void OnLayout(LayoutEventArgs e)
        {
            int w = Math.Max(0, ClientSize.Width - Padding.Horizontal);
            int after = 0; bool seen = false;
            foreach (var c in rows) { if (seen) after += Gap + RowHeight(c, w); if (c == FillRow) seen = true; }
            int y = Padding.Top;
            foreach (var c in rows)
            {
                int h = c == FillRow ? Math.Max(Ui.P(60), ClientSize.Height - Padding.Bottom - y - after) : RowHeight(c, w);
                c.SetBounds(Padding.Left, y, w, h);
                y += h + Gap;
            }
        }

        protected override void OnPaintBackground(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics;
            g.Clear(Ui.Surface(this)); Ui.Smooth(g);
            var r = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
            Ui.FillRound(g, BackColor, r, Ui.P(8));
            Ui.DrawRound(g, Danger ? Theme.Mix(t.Card, t.Bad, 0.55) : t.Line, r, Ui.P(8), 1f);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            if (Title == null) return;
            var t = Theme.T; var g = e.Graphics;
            int x = Padding.Left, y = Ui.P(12), h = Ui.P(22), right = Width - Padding.Right;
            if (Danger && Ui.Glyph != null) { Ui.Icon(g, G.Warn, t.Bad, new Rectangle(x, y, Ui.P(16), h), Ui.Glyph); x += Ui.P(24); }
            int tw = Ui.TextW(Title, Ui.Semi) + Ui.P(2);
            Ui.Text(g, Title, Ui.Semi, Danger ? t.Bad : t.Ink, new Rectangle(x, y, Math.Min(tw, right - x), h));
            if (!string.IsNullOrEmpty(Note))
                Ui.TextRight(g, Note, Ui.Small, t.Mut, new Rectangle(x + tw + Ui.P(12), y, Math.Max(0, right - x - tw - Ui.P(12)), h));
        }
    }

    // A scrollable screen laid out on a 12-column grid. Cells in a row share one height; a "fill" row takes the
    // leftover height. Below ~620 px of width every cell gets its own line.
    sealed class Page : Panel
    {
        sealed class Cell { public Control C; public int Span; }
        sealed class Row { public List<Cell> Cells = new List<Cell>(); public bool Fill; }
        sealed class Placed { public Control C; public int X, W; }
        sealed class Line { public List<Placed> Items = new List<Placed>(); public bool Fill; public int H; }

        readonly List<Row> rows = new List<Row>();
        readonly HashSet<Control> hidden = new HashSet<Control>();
        bool busy;

        public Page()
        {
            AutoScroll = true; DoubleBuffered = true; Dock = DockStyle.Fill; Visible = false;
            Padding = new Padding(Ui.P(18), Ui.P(14), Ui.P(18), Ui.P(16));
        }

        public void AddRow(bool fill, params object[] spanThenControl)
        {
            var r = new Row { Fill = fill };
            for (int i = 0; i + 1 < spanThenControl.Length; i += 2)
            {
                var c = (Control)spanThenControl[i + 1];
                r.Cells.Add(new Cell { Span = (int)spanThenControl[i], C = c });
                Controls.Add(c);
            }
            rows.Add(r);
        }

        public void SetHidden(Control c, bool hide)
        {
            bool changed = hide ? hidden.Add(c) : hidden.Remove(c);
            c.Visible = !hide;
            if (changed) PerformLayout();
        }

        protected override void OnSizeChanged(EventArgs e) { base.OnSizeChanged(e); PerformLayout(); }

        static int Measure(Control c, int w) { var m = c as IMeasure; return m != null ? m.MeasureHeight(w) : c.Height; }

        protected override void OnLayout(LayoutEventArgs e)
        {
            if (busy) return;
            busy = true;
            try
            {
                for (int pass = 0; pass < 3; pass++)
                {
                    int before = ClientSize.Width;
                    Arrange();
                    // ScrollableControl.OnLayout applies AutoScrollMinSize (shows/hides the scrollbar). Without this
                    // call a page taller than the window had no scrollbar at all (Save editor after run 57's card).
                    base.OnLayout(e);
                    if (ClientSize.Width == before) break;
                }
            }
            finally { busy = false; }
        }

        void Arrange()
        {
            int gap = Ui.P(12), W = Math.Max(Ui.P(200), ClientSize.Width - Padding.Horizontal);
            bool narrow = W < Ui.P(620);
            var lines = new List<Line>();
            foreach (var r in rows)
            {
                var vis = r.Cells.Where(c => !hidden.Contains(c.C)).ToList();
                if (vis.Count == 0) continue;
                if (narrow)
                {
                    foreach (var c in vis)
                    {
                        var ln = new Line { Fill = r.Fill && c == vis[vis.Count - 1] };
                        ln.Items.Add(new Placed { C = c.C, X = 0, W = W });
                        lines.Add(ln);
                    }
                }
                else
                {
                    var ln = new Line { Fill = r.Fill };
                    int total = vis.Sum(c => c.Span), avail = W - gap * (vis.Count - 1), x = 0;
                    for (int i = 0; i < vis.Count; i++)
                    {
                        int w = i == vis.Count - 1 ? W - x : (int)(avail * (double)vis[i].Span / total);
                        ln.Items.Add(new Placed { C = vis[i].C, X = x, W = w });
                        x += w + gap;
                    }
                    lines.Add(ln);
                }
            }
            int fixedH = Padding.Vertical + gap * Math.Max(0, lines.Count - 1), fills = 0;
            foreach (var ln in lines)
            {
                ln.H = ln.Items.Max(p => Measure(p.C, p.W));
                if (ln.Fill) fills++; else fixedH += ln.H;
            }
            if (fills > 0)
            {
                // A fill row (a list or log card) never shrinks below FillMin: in a short window it used to squeeze
                // to its header, the rows under the fold were cut off and the page had nothing to scroll. Now the
                // page grows past the window and scrolls instead.
                int share = (ClientSize.Height - fixedH) / fills, fillMin = Ui.P(300);
                foreach (var ln in lines) if (ln.Fill) ln.H = Math.Max(Math.Max(ln.H, fillMin), share);
            }
            int y = Padding.Top; var off = AutoScrollPosition;
            foreach (var ln in lines)
            {
                foreach (var p in ln.Items) p.C.SetBounds(Padding.Left + p.X + off.X, y + off.Y, p.W, ln.H);
                y += ln.H + gap;
            }
            int height = y - gap + Padding.Bottom;
            var want = new Size(0, height > ClientSize.Height ? height : 0);
            if (AutoScrollMinSize != want) AutoScrollMinSize = want;
        }
    }

    sealed class PageTitle : Control, IMeasure
    {
        readonly string sub;
        public PageTitle(string title, string sub) { Ui.UserPainted(this); Text = title; this.sub = sub; TabStop = false; }
        public int MeasureHeight(int width) { return Ui.P(32); }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; g.Clear(Ui.Surface(this));
            int tw = Ui.TextW(Text, Ui.H1) + Ui.P(4);
            Ui.Text(g, Text, Ui.H1, t.Ink, new Rectangle(0, 0, tw, Height));
            Ui.Text(g, sub, Ui.Small, t.Mut, new Rectangle(tw + Ui.P(10), Ui.P(3), Math.Max(0, Width - tw - Ui.P(10)), Height));
        }
    }

    // Big status line: coloured dot, "Running", and a quieter detail.
    sealed class StateLine : Control, IMeasure
    {
        Color dot = Color.Gray; string big = "Checking…", small = "";
        public StateLine() { Ui.UserPainted(this); TabStop = false; }
        public void Set(Color d, string b, string s)
        {
            if (d == dot && b == big && s == small) return;
            dot = d; big = b; small = s; Invalidate();
        }
        public int MeasureHeight(int width) { return Ui.P(38); }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; g.Clear(Ui.Surface(this)); Ui.Smooth(g);
            Ui.Dot(g, dot, Ui.P(7), Height / 2f, Ui.P(6));
            int bw = Ui.TextW(big, Ui.Big) + Ui.P(4);
            Ui.Text(g, big, Ui.Big, t.Ink, new Rectangle(Ui.P(22), 0, bw, Height));
            Ui.Text(g, small, Ui.Body, t.Mut, new Rectangle(Ui.P(22) + bw + Ui.P(8), Ui.P(3), Math.Max(0, Width - bw - Ui.P(30)), Height));
        }
    }

    sealed class ServiceTiles : Control, IMeasure
    {
        public readonly string[] Names = { "DNS", "CDN", "Sync", "Emulator" };
        public readonly bool[] On = new bool[4];
        public readonly string[] Detail = { "", "", "", "" };
        public bool Known;
        public ServiceTiles() { Ui.UserPainted(this); TabStop = false; }
        int Cols(int w) { return w < Ui.P(460) ? 2 : 4; }
        public int MeasureHeight(int width) { int rows = 4 / Cols(width); return rows * Ui.P(54) + (rows - 1) * Ui.P(8); }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; g.Clear(Ui.Surface(this)); Ui.Smooth(g);
            int cols = Cols(Width), gap = Ui.P(8), w = (Width - gap * (cols - 1)) / cols, h = Ui.P(54);
            for (int i = 0; i < 4; i++)
            {
                int x = (i % cols) * (w + gap), y = (i / cols) * (h + gap);
                var r = new RectangleF(x + 0.5f, y + 0.5f, w - 1, h - 1);
                Ui.FillRound(g, t.Card2, r, Ui.P(7)); Ui.DrawRound(g, t.Line, r, Ui.P(7), 1f);
                Ui.Dot(g, !Known ? t.Dim : On[i] ? t.Ok : t.Bad, x + Ui.P(16), y + Ui.P(18), Ui.P(4));
                Ui.Text(g, Names[i], Ui.Semi, t.Ink, new Rectangle(x + Ui.P(26), y + Ui.P(7), w - Ui.P(32), Ui.P(22)));
                Ui.Text(g, Detail[i], Ui.Small, t.Mut, new Rectangle(x + Ui.P(12), y + Ui.P(28), w - Ui.P(18), Ui.P(20)));
            }
        }
    }

    sealed class SubHeader : Control, IMeasure
    {
        readonly string link; Rectangle linkRect;
        public event EventHandler LinkClicked;
        public SubHeader(string text, string link) { Ui.UserPainted(this); Text = text; this.link = link; TabStop = false; }
        public int MeasureHeight(int width) { return Ui.P(26); }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; g.Clear(Ui.Surface(this));
            Ui.Text(g, Text, Ui.Semi, t.Ink, new Rectangle(0, 0, Width / 2, Height));
            int lw = Ui.TextW(link, Ui.Body) + Ui.P(2);
            linkRect = new Rectangle(Width - lw, 0, lw, Height);
            Ui.Text(g, link, Ui.Body, t.Acc, linkRect);
        }
        protected override void OnMouseMove(MouseEventArgs e) { Cursor = linkRect.Contains(e.Location) ? Cursors.Hand : Cursors.Default; base.OnMouseMove(e); }
        protected override void OnMouseClick(MouseEventArgs e)
        {
            if (linkRect.Contains(e.Location) && LinkClicked != null) LinkClicked(this, EventArgs.Empty);
            base.OnMouseClick(e);
        }
    }

    sealed class Banner : Control, IMeasure
    {
        public Banner(string text) { Ui.UserPainted(this); Text = text; TabStop = false; }
        public int MeasureHeight(int width) { return Ui.P(38); }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; g.Clear(Ui.Surface(this)); Ui.Smooth(g);
            Ui.FillRound(g, Theme.Mix(t.Bg, t.Warn, t.Dark ? 0.16 : 0.12), new RectangleF(0, 0, Width - 1, Height - 1), Ui.P(6));
            Ui.Icon(g, G.Warn, t.Warn, new Rectangle(Ui.P(10), 0, Ui.P(18), Height), Ui.Glyph);
            Ui.Text(g, Text, Ui.Body, t.Warn, new Rectangle(Ui.P(36), 0, Width - Ui.P(44), Height));
        }
    }

    sealed class DangerRow : Panel, IMeasure
    {
        readonly string title, desc; readonly UiButton button;
        public DangerRow(string title, string desc, UiButton button)
        {
            this.title = title; this.desc = desc; this.button = button;
            DoubleBuffered = true; ResizeRedraw = true;
            button.Margin = Padding.Empty;
            Controls.Add(button);
        }
        int TextWidth(int w) { return Math.Max(Ui.P(80), w - button.Width - Ui.P(20)); }
        public int MeasureHeight(int w)
        {
            int h = Ui.P(12) + Ui.P(22) + TextRenderer.MeasureText(desc, Ui.Body, new Size(TextWidth(w), int.MaxValue), Ui.Wrap).Height + Ui.P(10);
            return Math.Max(h, button.Height + Ui.P(24));
        }
        protected override void OnLayout(LayoutEventArgs e) { if (button == null) return; button.Location = new Point(Width - button.Width, (Height - button.Height) / 2 + Ui.P(2)); }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics;
            using (var p = new Pen(Theme.Mix(BackColor, t.Bad, 0.3))) g.DrawLine(p, 0, 0, Width, 0);
            int tw = TextWidth(Width);
            Ui.Text(g, title, Ui.Semi, t.Ink, new Rectangle(0, Ui.P(12), tw, Ui.P(22)));
            TextRenderer.DrawText(g, desc, Ui.Body, new Rectangle(0, Ui.P(34), tw, Height - Ui.P(34)), t.Mut, Ui.Wrap);
        }
    }

    // Label above an input, for the custom gift row.
    sealed class FieldBox : Panel
    {
        public FieldBox(string label, Control input, int width)
        {
            var l = new Hint(label) { Location = Point.Empty, Size = new Size(width, Ui.P(19)), Font = Ui.Small };
            input.Location = new Point(0, Ui.P(20)); input.Width = width; input.Margin = Padding.Empty;
            Controls.Add(l); Controls.Add(input);
            Size = new Size(width, Ui.P(20) + input.Height);
            Margin = new Padding(0, 0, Ui.P(10), Ui.P(8));
        }
    }

    sealed class NavButton : Button
    {
        readonly string glyph; string badge; bool selected, hot;
        public readonly string Key;
        public NavButton(string key, string text, string glyph)
        {
            Ui.UserPainted(this);
            Key = key; Text = text; this.glyph = glyph;
            Font = Ui.Body; Cursor = Cursors.Hand; FlatStyle = FlatStyle.Flat; FlatAppearance.BorderSize = 0;
        }
        public bool Selected { get { return selected; } set { if (selected != value) { selected = value; Invalidate(); } } }
        // The rail repaints too: a collapsed group header shows a dot when one of its pages has a badge.
        public string Badge { get { return badge; } set { if (badge != value) { badge = value; Invalidate(); if (Parent != null) Parent.Invalidate(true); } } }
        protected override void OnMouseEnter(EventArgs e) { hot = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { hot = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; g.Clear(Ui.Surface(this)); Ui.Smooth(g);
            if (selected || hot) Ui.FillRound(g, t.Card2, new RectangleF(0, 0, Width - 1, Height - 1), Ui.P(6));
            if (selected) Ui.FillRound(g, t.Acc, new RectangleF(0, Ui.P(10), Ui.P(3), Height - Ui.P(20)), 1.5f);
            if (Focused && ShowFocusCues) Ui.DrawRound(g, t.Acc, new RectangleF(1, 1, Width - 3, Height - 3), Ui.P(6), 1f);
            Color fg = selected || hot ? t.Ink : t.Mut;
            Ui.Icon(g, glyph, fg, new Rectangle(Ui.P(12), 0, Ui.P(18), Height), Ui.Glyph);
            int x = Ui.Glyph != null ? Ui.P(42) : Ui.P(14), right = Width - Ui.P(8);
            if (!string.IsNullOrEmpty(badge))
            {
                int bw = Ui.TextW(badge, Ui.SemiSmall) + Ui.P(14), bh = Ui.P(18);
                var br = new RectangleF(right - bw, (Height - bh) / 2f, bw, bh);
                Ui.FillRound(g, Theme.Mix(t.Rail, t.Warn, t.Dark ? 0.2 : 0.14), br, bh / 2f);
                TextRenderer.DrawText(g, badge, Ui.SemiSmall, Rectangle.Round(br), t.Warn,
                    TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine);
                right -= bw + Ui.P(6);
            }
            Ui.Text(g, Text, selected ? Ui.Semi : Ui.Body, fg, new Rectangle(x, 0, Math.Max(0, right - x), Height));
        }
    }

    // A collapsible category header in the rail ("SERVER", "DEVICES", ...). Click toggles its pages.
    sealed class NavGroup : Button
    {
        bool expanded = true, hot;
        public readonly List<NavButton> Items = new List<NavButton>();
        public NavGroup(string title)
        {
            Ui.UserPainted(this);
            Text = title; Font = Ui.SemiSmall; Cursor = Cursors.Hand; FlatStyle = FlatStyle.Flat; FlatAppearance.BorderSize = 0;
        }
        public bool Expanded { get { return expanded; } set { if (expanded != value) { expanded = value; Invalidate(); } } }
        protected override void OnMouseEnter(EventArgs e) { hot = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { hot = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; g.Clear(Ui.Surface(this)); Ui.Smooth(g);
            if (hot) Ui.FillRound(g, t.Card2, new RectangleF(0, 0, Width - 1, Height - 1), Ui.P(6));
            if (Focused && ShowFocusCues) Ui.DrawRound(g, t.Acc, new RectangleF(1, 1, Width - 3, Height - 3), Ui.P(6), 1f);
            Color fg = hot ? t.Ink : t.Dim;
            // chevron: down when open, right when closed
            float cx = Ui.P(21), cy = Height / 2f, s = Ui.P(4);
            using (var p = new Pen(fg, Math.Max(1.2f, Ui.P(1) * 1.4f)))
            {
                if (expanded) g.DrawLines(p, new[] { new PointF(cx - s, cy - s / 2), new PointF(cx, cy + s / 2), new PointF(cx + s, cy - s / 2) });
                else g.DrawLines(p, new[] { new PointF(cx - s / 2, cy - s), new PointF(cx + s / 2, cy), new PointF(cx - s / 2, cy + s) });
            }
            int x = Ui.Glyph != null ? Ui.P(42) : Ui.P(32), right = Width - Ui.P(10);
            if (!expanded && Items.Any(i => !string.IsNullOrEmpty(i.Badge)))
            {
                float d = Ui.P(8);
                using (var b = new SolidBrush(t.Warn)) g.FillEllipse(b, right - d, cy - d / 2, d, d);
                right -= Ui.P(16);
            }
            Ui.Text(g, Text.ToUpperInvariant(), Ui.SemiSmall, fg, new Rectangle(x, 0, Math.Max(0, right - x), Height));
        }
    }

    sealed class Rail : Panel
    {
        public readonly List<NavButton> Items = new List<NavButton>();
        public readonly List<NavGroup> Groups = new List<NavGroup>();
        readonly List<Control> order = new List<Control>();
        readonly Dictionary<NavButton, NavGroup> groupOf = new Dictionary<NavButton, NavGroup>();
        NavGroup current;
        readonly string folder;
        public Rail(string folder)
        {
            this.folder = folder; Dock = DockStyle.Left; Width = Ui.P(200); DoubleBuffered = true; ResizeRedraw = true;
        }
        public NavButton Add(NavButton b)
        {
            Items.Add(b); order.Add(b); Controls.Add(b);
            if (current != null) { current.Items.Add(b); groupOf[b] = current; }
            return b;
        }
        // Pages added after this go under the header until the next Group() or EndGroup().
        public NavGroup Group(string title)
        {
            var g = new NavGroup(title);
            g.Click += delegate { g.Expanded = !g.Expanded; PerformLayout(); };
            Groups.Add(g); order.Add(g); Controls.Add(g); current = g;
            return g;
        }
        public void EndGroup() { current = null; }
        // Opens the group holding a page, so the selected page is never hidden.
        public void Reveal(NavButton b)
        {
            NavGroup g;
            if (groupOf.TryGetValue(b, out g) && !g.Expanded) { g.Expanded = true; PerformLayout(); }
        }
        protected override void OnLayout(LayoutEventArgs e)
        {
            int y = Ui.P(10), w = Width - Ui.P(17);
            foreach (var c in order)
            {
                var g = c as NavGroup;
                if (g != null) { y += Ui.P(6); g.SetBounds(Ui.P(8), y, w, Ui.P(28)); y += Ui.P(30); continue; }
                var b = (NavButton)c; NavGroup owner;
                bool show = !groupOf.TryGetValue(b, out owner) || owner.Expanded;
                b.Visible = show;
                if (show) { b.SetBounds(Ui.P(8), y, w, Ui.P(36)); y += Ui.P(38); }
            }
            Invalidate();
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics;
            using (var p = new Pen(t.Line)) { g.DrawLine(p, Width - 1, 0, Width - 1, Height); g.DrawLine(p, Ui.P(8), Height - Ui.P(52), Width - Ui.P(9), Height - Ui.P(52)); }
            Ui.Text(g, "Folder", Ui.Small, t.Dim, new Rectangle(Ui.P(16), Height - Ui.P(46), Width - Ui.P(24), Ui.P(18)));
            TextRenderer.DrawText(g, folder, Ui.MonoSmall, new Rectangle(Ui.P(16), Height - Ui.P(27), Width - Ui.P(24), Ui.P(20)), t.Mut,
                TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine | TextFormatFlags.PathEllipsis | TextFormatFlags.NoPadding);
        }
    }

    sealed class HeaderBar : Panel
    {
        readonly Image logo;
        public readonly UiButton ThemeButton;
        public readonly bool[] Lights = new bool[4];
        public bool Known, EmuKnown;
        public string PillText = "Checking…", PillDetail = "";
        public Color PillColor = Color.Gray;
        static readonly string[] names = { "DNS", "CDN", "Sync", "Emulator" }, ports = { "", ":8780", ":8781", "" };

        public HeaderBar(Image logo)
        {
            this.logo = logo; Dock = DockStyle.Top; Height = Ui.P(76); DoubleBuffered = true; ResizeRedraw = true;
            ThemeButton = new UiButton("", G.Theme, BtnKind.Normal, false);
            if (Ui.Glyph == null) { ThemeButton.Text = "Theme"; ThemeButton.Fit(); }
            Controls.Add(ThemeButton);
        }

        protected override void OnLayout(LayoutEventArgs e)
        {
            if (ThemeButton == null) return;
            ThemeButton.Location = new Point(Width - Ui.P(16) - ThemeButton.Width, (Height - ThemeButton.Height) / 2);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; Ui.Smooth(g);
            using (var p = new Pen(t.Line)) g.DrawLine(p, 0, Height - 1, Width, Height - 1);
            int x = Ui.P(14);
            if (logo != null)
            {
                int h = Ui.P(54), w = logo.Width * h / logo.Height;
                var r = new Rectangle(x, (Height - h) / 2, w, h);
                if (!t.Dark) Ui.FillRound(g, Color.FromArgb(11, 14, 18), RectangleF.Inflate(r, Ui.P(4), 0), Ui.P(7));
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                g.DrawImage(logo, r);
                x += w + Ui.P(10);
            }
            else
            {
                int lw = Ui.TextW("RETR0", Ui.Title);
                Ui.Text(g, "RETR0", Ui.Title, t.Ink, new Rectangle(x, 0, lw + 4, Height));
                x += lw + Ui.P(8);
            }

            // right to left: theme button, service chips, then the server pill after the title
            int right = ThemeButton.Left - Ui.P(12);
            var cw = new int[4]; int chipsW = Ui.P(6) * 3;
            for (int i = 0; i < 4; i++)
            {
                cw[i] = Ui.P(10) + Ui.P(8) + Ui.P(7) + Ui.TextW(names[i], Ui.Body) + (ports[i].Length > 0 ? Ui.P(3) + Ui.TextW(ports[i], Ui.Small) : 0) + Ui.P(11);
                chipsW += cw[i];
            }
            const string title = "SERVER", sub = "Project RETR0 · local preservation server · 127.0.0.1";
            int titleW = Ui.TextW(title, Ui.Title), subW = Ui.TextW(sub, Ui.Small);
            int pillCore = Ui.P(38) + Ui.TextW(PillText, Ui.Semi) + Ui.P(14);
            int detailW = PillDetail.Length > 0 ? Ui.P(6) + Ui.TextW(PillDetail, Ui.Small) : 0;
            int chipsX = right - chipsW;
            bool showSub = x + Math.Max(titleW, subW) + Ui.P(20) + pillCore + detailW + Ui.P(16) <= chipsX;
            int textW = showSub ? Math.Max(titleW, subW) : titleW;
            bool showDetail = x + textW + Ui.P(20) + pillCore + detailW + Ui.P(16) <= chipsX;
            bool showPill = x + textW + Ui.P(20) + pillCore + Ui.P(16) <= chipsX;

            if (showSub)
            {
                Ui.Text(g, title, Ui.Title, t.Ink, new Rectangle(x, Height / 2 - Ui.P(24), titleW + 4, Ui.P(28)));
                Ui.Text(g, sub, Ui.Small, t.Mut, new Rectangle(x, Height / 2 + Ui.P(3), subW + 4, Ui.P(20)));
            }
            else Ui.Text(g, title, Ui.Title, t.Ink, new Rectangle(x, 0, titleW + 4, Height));
            x += textW + Ui.P(20);

            if (showPill)
            {
                int pw = pillCore + (showDetail ? detailW : 0), ph = Ui.P(34);
                var pr = new RectangleF(x, (Height - ph) / 2f, pw, ph);
                Ui.FillRound(g, Theme.Mix(t.Hdr, PillColor, t.Dark ? 0.16 : 0.11), pr, ph / 2f);
                float cx = x + Ui.P(18), cy = Height / 2f;
                Ui.Dot(g, Theme.Mix(t.Hdr, PillColor, 0.35), cx, cy, Ui.P(9));
                Ui.Dot(g, PillColor, cx, cy, Ui.P(6));
                int tx = x + Ui.P(32), ptw = Ui.TextW(PillText, Ui.Semi) + Ui.P(2);
                Ui.Text(g, PillText, Ui.Semi, PillColor, new Rectangle(tx, 0, ptw, Height));
                if (showDetail) Ui.Text(g, PillDetail, Ui.Small, t.Mut, new Rectangle(tx + ptw + Ui.P(6), Ui.P(1), detailW, Height));
            }

            int chx = chipsX, chh = Ui.P(30), chy = (Height - chh) / 2;
            for (int i = 0; i < 4; i++)
            {
                var r = new RectangleF(chx + 0.5f, chy + 0.5f, cw[i] - 1, chh - 1);
                Ui.FillRound(g, t.Card, r, Ui.P(6)); Ui.DrawRound(g, t.Line, r, Ui.P(6), 1f);
                bool known = i == 3 ? EmuKnown : Known;
                Ui.Dot(g, !known ? t.Dim : Lights[i] ? t.Ok : t.Bad, chx + Ui.P(14), Height / 2f, Ui.P(4));
                int nx = chx + Ui.P(25), nw = Ui.TextW(names[i], Ui.Body) + 2;
                Ui.Text(g, names[i], Ui.Body, t.Ink, new Rectangle(nx, 0, nw, Height));
                if (ports[i].Length > 0) Ui.Text(g, ports[i], Ui.Small, t.Mut, new Rectangle(nx + nw + Ui.P(1), Ui.P(1), cw[i], Height));
                chx += cw[i] + Ui.P(6);
            }
        }
    }

    sealed class DockBar : Panel
    {
        public string Status = ""; public bool Busy; public float Angle;
        public readonly FlowLayoutPanel Buttons;
        public DockBar()
        {
            Dock = DockStyle.Top; Height = Ui.P(40); DoubleBuffered = true; ResizeRedraw = true;
            Buttons = new FlowLayoutPanel { Dock = DockStyle.Right, FlowDirection = FlowDirection.RightToLeft, WrapContents = false,
                                            AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Padding = new Padding(0, Ui.P(5), Ui.P(6), 0) };
            Controls.Add(Buttons);
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; Ui.Smooth(g);
            using (var p = new Pen(t.Line)) g.DrawLine(p, 0, 0, Width, 0);
            int x = Ui.P(12);
            if (Ui.Glyph != null) { Ui.Icon(g, G.Console, t.Mut, new Rectangle(x, 0, Ui.P(16), Height), Ui.Glyph); x += Ui.P(24); }
            int ow = Ui.TextW("Output", Ui.Semi) + Ui.P(2);
            Ui.Text(g, "Output", Ui.Semi, t.Ink, new Rectangle(x, 0, ow, Height));
            x += ow + Ui.P(14);
            int right = Buttons.Left - Ui.P(8);
            if (Busy)
            {
                int s = Ui.P(12);
                using (var pen = new Pen(t.Acc, Math.Max(2f, Ui.S * 2f))) g.DrawArc(pen, x, (Height - s) / 2f, s, s, Angle, 270);
                x += s + Ui.P(8);
            }
            Ui.Text(g, Status, Ui.Body, Busy ? t.Acc : t.Mut, new Rectangle(x, 0, Math.Max(0, right - x), Height));
        }
    }

    sealed class Toast : Panel
    {
        public string Title = "", Body = "";
        public readonly FlowLayoutPanel Actions;
        public Toast()
        {
            Size = new Size(Ui.P(380), Ui.P(112)); DoubleBuffered = true; ResizeRedraw = true; Visible = false;
            Actions = new FlowLayoutPanel { Location = new Point(Ui.P(44), Ui.P(68)), Size = new Size(Ui.P(330), Ui.P(36)), WrapContents = false };
            Controls.Add(Actions);
        }
        protected override void OnSizeChanged(EventArgs e)
        {
            base.OnSizeChanged(e);
            using (var p = Ui.Round(new RectangleF(0, 0, Width, Height), Ui.P(8))) Region = new Region(p);
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; Ui.Smooth(g);
            Ui.DrawRound(g, t.Line, new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f), Ui.P(8), 1f);
            using (var b = new SolidBrush(t.Warn)) g.FillRectangle(b, 0, 0, Ui.P(4), Height);
            Ui.Icon(g, G.Warn, t.Warn, new Rectangle(Ui.P(14), Ui.P(12), Ui.P(20), Ui.P(22)), Ui.GlyphBig);
            Ui.Text(g, Title, Ui.Semi, t.Ink, new Rectangle(Ui.P(44), Ui.P(12), Width - Ui.P(54), Ui.P(22)));
            TextRenderer.DrawText(g, Body, Ui.Small, new Rectangle(Ui.P(44), Ui.P(34), Width - Ui.P(54), Ui.P(34)), t.Mut, Ui.Wrap);
        }
    }

    enum FeedKind { Info, Good, Bad, Quiet, Accent }
    sealed class FeedItem { public DateTime When; public string Text; public FeedKind Kind; }

    sealed class FeedList : ListBox
    {
        public FeedList()
        {
            DrawMode = DrawMode.OwnerDrawFixed; ItemHeight = Math.Min(255, Ui.P(26)); BorderStyle = BorderStyle.None;
            IntegralHeight = false; SelectionMode = SelectionMode.None; Font = Ui.Body;
        }
        public void Push(FeedItem f) { Items.Insert(0, f); if (Items.Count > 300) Items.RemoveAt(Items.Count - 1); }
        protected override void OnDrawItem(DrawItemEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; var r = e.Bounds;
            using (var b = new SolidBrush(t.Card)) g.FillRectangle(b, r);
            if (e.Index < 0 || e.Index >= Items.Count) return;
            var f = (FeedItem)Items[e.Index];
            using (var p = new Pen(t.Line)) g.DrawLine(p, r.Left, r.Bottom - 1, r.Right, r.Bottom - 1);
            Ui.Text(g, f.When.ToString("HH:mm"), Ui.MonoSmall, t.Dim, new Rectangle(r.X, r.Y, Ui.P(46), r.Height));
            Color c = f.Kind == FeedKind.Good ? t.Ok : f.Kind == FeedKind.Bad ? t.Bad : f.Kind == FeedKind.Accent ? t.Acc : f.Kind == FeedKind.Quiet ? t.Dim : t.Mut;
            Ui.Smooth(g); Ui.Dot(g, c, r.X + Ui.P(56), r.Y + r.Height / 2f, Ui.P(4)); g.SmoothingMode = SmoothingMode.None;
            Ui.Text(g, f.Text, Ui.Body, t.Ink, new Rectangle(r.X + Ui.P(68), r.Y, r.Width - Ui.P(70), r.Height));
        }
    }

    // Details ListView with themed header, row lines, status badges and file-type tags.
    sealed class ThemedList : ListView
    {
        public int BadgeColumn = -1, MutedColumn = -1, LastMin = Ui.P(120); public bool TypeTags;
        readonly ImageList rowHeight = new ImageList();
        bool fitting;

        public ThemedList()
        {
            OwnerDraw = true; View = View.Details; FullRowSelect = true; DoubleBuffered = true; BorderStyle = BorderStyle.None;
            HeaderStyle = ColumnHeaderStyle.Nonclickable; MultiSelect = false; HideSelection = false; ShowItemToolTips = true;
            rowHeight.ImageSize = new Size(1, Math.Min(256, Ui.P(26))); SmallImageList = rowHeight;
            Font = Ui.Body;
        }

        // The last column always reaches the right edge, so no unpainted header strip is left over.
        public void FitLastColumn()
        {
            if (Columns.Count == 0 || fitting) return;
            fitting = true;
            try
            {
                int used = 0;
                for (int i = 0; i < Columns.Count - 1; i++) used += Columns[i].Width;
                int w = Math.Max(LastMin, ClientSize.Width - used);
                if (Columns[Columns.Count - 1].Width != w) Columns[Columns.Count - 1].Width = w;
            }
            finally { fitting = false; }
        }

        protected override void OnSizeChanged(EventArgs e) { base.OnSizeChanged(e); FitLastColumn(); }

        static TextFormatFlags Align(HorizontalAlignment a) { return Ui.Line | (a == HorizontalAlignment.Right ? TextFormatFlags.Right : 0); }

        protected override void OnDrawColumnHeader(DrawListViewColumnHeaderEventArgs e)
        {
            var t = Theme.T;
            using (var b = new SolidBrush(t.Card)) e.Graphics.FillRectangle(b, e.Bounds);
            using (var p = new Pen(t.Line)) e.Graphics.DrawLine(p, e.Bounds.Left, e.Bounds.Bottom - 1, e.Bounds.Right, e.Bounds.Bottom - 1);
            TextRenderer.DrawText(e.Graphics, e.Header.Text, Ui.SemiSmall, Rectangle.Inflate(e.Bounds, -Ui.P(8), 0), t.Mut, Align(e.Header.TextAlign));
        }

        protected override void OnDrawItem(DrawListViewItemEventArgs e) { }

        protected override void OnDrawSubItem(DrawListViewSubItemEventArgs e)
        {
            var t = Theme.T; var g = e.Graphics; var r = e.Bounds;
            using (var b = new SolidBrush(e.Item.Selected ? Theme.Mix(t.Card, t.Acc, t.Dark ? 0.22 : 0.14) : t.Card)) g.FillRectangle(b, r);
            using (var p = new Pen(t.Line)) g.DrawLine(p, r.Left, r.Bottom - 1, r.Right, r.Bottom - 1);
            string text = e.SubItem.Text ?? "";
            bool dim = e.Item.Name == "dim";
            var inner = Rectangle.Inflate(r, -Ui.P(8), 0);
            if (e.ColumnIndex == BadgeColumn && text.Length > 0) { Badge(g, text, inner); return; }
            if (TypeTags && e.ColumnIndex == 0)
            {
                string ext = Path.GetExtension(text).TrimStart('.').ToUpperInvariant();
                if (ext.Length > 4) ext = ext.Substring(0, 4);
                var tr = new Rectangle(inner.X, r.Y + (r.Height - Ui.P(16)) / 2, Ui.P(32), Ui.P(16));
                Ui.Smooth(g); Ui.FillRound(g, TagColor(ext), tr, Ui.P(3)); g.SmoothingMode = SmoothingMode.None;
                TextRenderer.DrawText(g, ext, Ui.Tag, tr, Color.White, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter |
                                                                       TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.SingleLine);
                inner = new Rectangle(inner.X + Ui.P(40), inner.Y, inner.Width - Ui.P(40), inner.Height);
            }
            Color fg = dim ? t.Dim : e.ColumnIndex == MutedColumn ? t.Mut : t.Ink;
            TextRenderer.DrawText(g, text, Font, inner, fg, Align(Columns[e.ColumnIndex].TextAlign));
        }

        static Color TagColor(string ext)
        {
            switch (ext)
            {
                case "PS1": return Theme.C(0x2f6fd6);
                case "CMD": return Theme.C(0x5b6573);
                case "PY": return Theme.C(0x2f8f5b);
                case "MD": return Theme.C(0x8a5cc7);
                case "JSON": return Theme.C(0xb26a00);
                default: return Theme.C(0x5d6672);
            }
        }

        static void Badge(Graphics g, string text, Rectangle inner)
        {
            var t = Theme.T;
            Color c = text == "delivered" || text == "running" ? t.Ok : text == "pending" ? t.Warn : t.Mut;
            int w = Ui.TextW(text, Ui.SemiSmall) + Ui.P(18), h = Ui.P(20);
            var br = new RectangleF(inner.X, inner.Y + (inner.Height - h) / 2f, Math.Min(w, inner.Width), h);
            Ui.Smooth(g); Ui.FillRound(g, Theme.Mix(t.Card, c, t.Dark ? 0.18 : 0.12), br, h / 2f); g.SmoothingMode = SmoothingMode.None;
            TextRenderer.DrawText(g, text, Ui.SemiSmall, Rectangle.Round(br), c,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine);
        }
    }

    sealed class ThemedCombo : ComboBox
    {
        public ThemedCombo()
        {
            DropDownStyle = ComboBoxStyle.DropDownList; DrawMode = DrawMode.OwnerDrawFixed; FlatStyle = FlatStyle.Flat;
            Font = Ui.Body; ItemHeight = Math.Min(255, Ui.P(22));
        }
        protected override void OnDrawItem(DrawItemEventArgs e)
        {
            var t = Theme.T;
            bool sel = (e.State & DrawItemState.Selected) != 0 && (e.State & DrawItemState.ComboBoxEdit) == 0;
            using (var b = new SolidBrush(sel ? Theme.Mix(t.Input, t.Acc, 0.3) : t.Input)) e.Graphics.FillRectangle(b, e.Bounds);
            if (e.Index >= 0)
                TextRenderer.DrawText(e.Graphics, GetItemText(Items[e.Index]), Font, Rectangle.Inflate(e.Bounds, -Ui.P(4), 0), t.Ink, Ui.Line);
        }
    }

    sealed class MenuRenderer : ToolStripProfessionalRenderer
    {
        protected override void OnRenderToolStripBackground(ToolStripRenderEventArgs e)
        {
            using (var b = new SolidBrush(Theme.T.Card)) e.Graphics.FillRectangle(b, e.AffectedBounds);
        }
        protected override void OnRenderToolStripBorder(ToolStripRenderEventArgs e)
        {
            using (var p = new Pen(Theme.T.Line)) e.Graphics.DrawRectangle(p, 0, 0, e.ToolStrip.Width - 1, e.ToolStrip.Height - 1);
        }
        protected override void OnRenderImageMargin(ToolStripRenderEventArgs e)
        {
            using (var b = new SolidBrush(Theme.T.Card)) e.Graphics.FillRectangle(b, e.AffectedBounds);
        }
        protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs e)
        {
            var t = Theme.T;
            using (var b = new SolidBrush(e.Item.Selected ? Theme.Mix(t.Card, t.Acc, 0.22) : t.Card))
                e.Graphics.FillRectangle(b, new Rectangle(Point.Empty, e.Item.Size));
        }
        protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e) { e.TextColor = Theme.T.Ink; base.OnRenderItemText(e); }
    }

    // ====================================================================== main window
    sealed class MainForm : Form
    {
        readonly string root;
        readonly RichTextBox output = new RichTextBox();
        readonly System.Windows.Forms.Timer statusTimer = new System.Windows.Forms.Timer();
        readonly System.Windows.Forms.Timer logTimer = new System.Windows.Forms.Timer();
        readonly System.Windows.Forms.Timer spinTimer = new System.Windows.Forms.Timer();
        readonly System.Windows.Forms.Timer toastTimer = new System.Windows.Forms.Timer();
        readonly Toggle chkSync = new Toggle("With sync", true, Ui.P(40));
        readonly Toggle chkSyncOverview = new Toggle("With sync", true, Ui.P(32));
        readonly Toggle chkLan = new Toggle("LAN mode", false, Ui.P(40));
        readonly Toggle chkLanOverview = new Toggle("LAN mode", false, Ui.P(32));
        readonly ThemedList lvDevices = new ThemedList();
        bool lanOn, modeSynced; string lanIps = "";
        readonly ThemedCombo cboProduct = new ThemedCombo();
        readonly ThemedList lvGifts = new ThemedList(), lvFiles = new ThemedList(), lvServices = new ThemedList(), lvRecent = new ThemedList();
        readonly ThemedCombo cboLog = new ThemedCombo();
        readonly RichTextBox logView = new RichTextBox();
        readonly Toggle chkFollow = new Toggle("Follow (refresh every 2 s)", true, Ui.P(32));
        readonly Toggle chkWrap = new Toggle("Wrap", false, Ui.P(32));
        readonly TextBox txtHighlight = new TextBox(), txtFileFilter = new TextBox();
        readonly Hint logInfo = new Hint("");
        readonly NumericUpDown numGold = new NumericUpDown(), numMoney = new NumericUpDown(), numMDollars = new NumericUpDown();
        readonly TextBox txtCars = new TextBox(), txtMessage = new TextBox();
        readonly ToolTip tips = new ToolTip();
        readonly ContextMenuStrip fileMenu = new ContextMenuStrip();
        volatile bool adbBusy;
        static readonly string userSerial = Environment.GetEnvironmentVariable("ANDROID_SERIAL");   // set by the user: respected
        int running;

        // new UI parts
        HeaderBar header; Rail rail; Panel host; SplitContainer split; DockBar dockBar; Toast toast; FeedList feed;
        StateLine ovServer, ovEmu; ServiceTiles tiles; Banner serverBanner; Page emuPage; Card giftsCard;
        UiButton btnCollapse; readonly List<UiButton> startButtons = new List<UiButton>();
        readonly Dictionary<string, Page> pages = new Dictionary<string, Page>();
        readonly Dictionary<string, UiButton> giftChips = new Dictionary<string, UiButton>();
        string currentPage = "";
        bool dockCollapsed; int dockSaved;
        string lastStarted = "", lastFinished = "Ready";
        string toastLog = "sync.log";

        // live status (from PID files + listening ports, and adb get-state)
        sealed class Svc { public string Key, Short, Name, Addr, Log; public bool On; public int Pid; public DateTime Since; }
        readonly Svc[] svcs =
        {
            new Svc { Key = "dns", Short = "DNS", Name = "DNS logger", Addr = "127.0.0.1 (udp 53)", Log = "dns.err.log" },
            new Svc { Key = "cdn", Short = "CDN :8780", Name = "CDN (recorder_server)", Addr = "127.0.0.1:8780", Log = "cdn.err.log" },
            new Svc { Key = "sync", Short = "Sync :8781", Name = "Sync (retr0_local_service)", Addr = "127.0.0.1:8781", Log = "sync.log" },
            // index 3: started only With sync (retr0_server.ps1); listens on UDP 60000-60002
            new Svc { Key = "mp", Short = "Multiplayer", Name = "Multiplayer (mp_udp_logger)", Addr = "udp 60000-60002", Log = "mp.err.log" },
        };
        bool statusKnown, emuKnown, emuOn; string emuState = "";
        DateTime lastServerCommand = DateTime.MinValue, stoppedAt = DateTime.MinValue;

        // gifts
        sealed class GiftRow { public long Id; public string Status, Product, Reward, Queued, Delivered, Note; }
        List<GiftRow> gifts = new List<GiftRow>();
        // players (run 40): one game install on one device, as the sync service saw it (state.json "players")
        sealed class PlayerRow { public string Key, Name, Model, Address; public long LastSeen; public int Waiting; }
        sealed class TargetItem
        {
            public string Query, Label;
            public override string ToString() { return Label; }
        }
        List<PlayerRow> players = new List<PlayerRow>();
        readonly ThemedCombo cboTarget = new ThemedCombo();
        readonly TextBox txtTargetName = new TextBox();
        readonly ThemedList lvPlayers = new ThemedList();
        string giftFilter = "all";
        DateTime giftStamp = DateTime.MinValue;
        Dictionary<long, string> giftSeen;

        // files and logs
        readonly List<string[]> fileRows = new List<string[]>();
        string lastLogKey;

        // Store catalogue currency packages (the owner's seed data, STORE_PRESERVATION_GRANTS.md SP-06). The server
        // re-checks every id against the catalogue and takes the amount from there; this list is only the menu.
        static readonly Product[] Products = {
            new Product(10051, "Gold", 16), new Product(10052, "Gold", 42), new Product(10053, "Gold", 87),
            new Product(10054, "Gold", 183), new Product(10055, "Gold", 476), new Product(10056, "Gold", 1019),
            new Product(10045, "R$", 50000), new Product(10046, "R$", 140000), new Product(10047, "R$", 300000),
            new Product(10048, "R$", 700000), new Product(10049, "R$", 2000000), new Product(10050, "R$", 5000000),
            new Product(10461, "M$", 45000), new Product(10462, "M$", 115000), new Product(10463, "M$", 250000),
            new Product(10464, "M$", 520000), new Product(10465, "M$", 1350000), new Product(10466, "M$", 3000000),
        };

        public MainForm(string root)
        {
            this.root = root;
            Text = "RETR0 Server";
            Font = Ui.Body;
            AutoScaleMode = AutoScaleMode.None;   // sizes are already scaled by Ui.P
            var wa = Screen.PrimaryScreen.WorkingArea;
            Size = new Size(Math.Min(Ui.P(1180), wa.Width), Math.Min(Ui.P(800), wa.Height));
            MinimumSize = new Size(Math.Min(Ui.P(900), wa.Width), Math.Min(Ui.P(600), wa.Height));
            StartPosition = FormStartPosition.CenterScreen;
            var logo = LoadLogo();
            var icon = MakeIcon(logo);
            if (icon != null) Icon = icon;
            else try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            header = new HeaderBar(logo);
            header.ThemeButton.Click += delegate { ApplyTheme(!Theme.T.Dark); };
            tips.SetToolTip(header.ThemeButton, "Switch light / dark theme");
            Controls.Add(BuildBody());
            Controls.Add(header);

            statusTimer.Interval = 4000;
            statusTimer.Tick += delegate { RefreshStatus(); if (currentPage == "mp") LoadMp(); };
            statusTimer.Start();
            logTimer.Interval = 2000;
            logTimer.Tick += delegate { if (chkFollow.Checked && currentPage == "lg") LoadLog(); };
            logTimer.Start();
            spinTimer.Interval = 70;
            spinTimer.Tick += delegate { dockBar.Angle = (dockBar.Angle + 24) % 360; dockBar.Invalidate(); };
            toastTimer.Interval = 30000;
            toastTimer.Tick += delegate { HideToast(); };

            ApplyColors();
            ShowPage("ov");
            Shown += delegate
            {
                ApplyNativeTheme();
                try
                {
                    split.Panel1MinSize = Ui.P(240);
                    split.Panel2MinSize = dockBar.Height;
                    split.SplitterDistance = Math.Max(split.Panel1MinSize, split.Height - split.SplitterWidth - Ui.P(170));
                }
                catch { }
                RefreshStatus();
                LoadSales(false);
                Log("RETR0 Server control panel. Folder: " + root);
                Feed("Control panel opened", FeedKind.Quiet);
                UpdateDock();
            };
        }

        // ------------------------------------------------------------------ layout
        Control BuildBody()
        {
            split = new SplitContainer { Dock = DockStyle.Fill, Orientation = Orientation.Horizontal, FixedPanel = FixedPanel.Panel2,
                                         SplitterWidth = Math.Max(4, Ui.P(5)), TabStop = false };
            host = new Panel { Dock = DockStyle.Fill };
            rail = new Rail(root);
            split.Panel1.Controls.Add(host);
            split.Panel1.Controls.Add(rail);

            // Rail categories (owner, 2026-12-04: "organising the left side here into drop down catagories").
            // Groups start closed; the group of the page on screen opens itself, a click on a header toggles it.
            AddPage("ov", "Overview", G.Overview, OverviewPage());
            rail.Group("Server");
            AddPage("sv", "Server", G.Server, ServerPage());
            AddPage("ss", "Server settings", G.Settings, SettingsPage());
            AddPage("mp", "Multiplayer", G.Devices, MultiplayerPage());
            AddPage("fl", "Files", G.Folder, FilesPage());
            AddPage("lg", "Logs", G.Doc, LogsPage());
            rail.Group("Devices");
            AddPage("em", "Emulator & client", G.Phone, ClientPage());
            AddPage("ph", "Phone & tablet", G.Tablet, PhonePage());
            AddPage("ap", "APK patcher", G.Repair, PatcherPage());
            rail.Group("Players & saves");
            AddPage("pl", "Players & leaderboards", G.People, PlayersPage());
            AddPage("rt", "Race Teams", G.Team, RaceTeamsPage());
            AddPage("se", "Save editor", G.Edit, SaveEditorPage());
            AddPage("gf", "Gifts", G.Gift, GiftsPage());
            rail.Group("Store & content");
            AddPage("st", "Store & sales", G.Shop, StorePage());
            AddPage("sg", "Store grants", G.Shield, GrantsPage());
            AddPage("wt", "Time trials", G.Timer, TimeTrialPage());
            AddPage("as", "Assets", G.Assets, AssetsPage());
            rail.EndGroup();
            foreach (var g in rail.Groups) g.Expanded = false;

            toast = new Toast { Anchor = AnchorStyles.Bottom | AnchorStyles.Right };
            Btn(toast.Actions, "Restart server", G.Restart, BtnKind.Primary, delegate { HideToast(); ServerCommand("restart" + SyncArg(), "Restart server"); }).Margin = new Padding(0, 0, Ui.P(6), 0);
            Btn(toast.Actions, "Show log", null, BtnKind.Chip, delegate { HideToast(); ShowLog(toastLog); }).Margin = new Padding(0, 0, Ui.P(6), 0);
            Btn(toast.Actions, "Dismiss", null, BtnKind.Chip, delegate { HideToast(); });
            host.Controls.Add(toast);
            host.Resize += delegate { PlaceToast(); };

            dockBar = new DockBar();
            btnCollapse = Btn(dockBar.Buttons, "Collapse", G.Down, BtnKind.Chip, delegate { ToggleDock(); });
            Btn(dockBar.Buttons, "Clear", G.Clear, BtnKind.Chip, delegate { output.Clear(); });
            Btn(dockBar.Buttons, "Copy", G.Copy, BtnKind.Chip, delegate { try { if (output.TextLength > 0) Clipboard.SetText(output.Text); } catch { } });
            foreach (Control b in dockBar.Buttons.Controls) b.Margin = new Padding(Ui.P(6), 0, 0, 0);
            output.ReadOnly = true; output.WordWrap = false; output.ScrollBars = RichTextBoxScrollBars.Both; output.DetectUrls = false;
            output.Dock = DockStyle.Fill; output.Font = Ui.Mono; output.BorderStyle = BorderStyle.None;
            output.BackColor = Theme.ConBg; output.ForeColor = Theme.ConInk;
            var console = new Panel { Dock = DockStyle.Fill, BackColor = Theme.ConBg, Padding = new Padding(Ui.P(12), Ui.P(6), 0, 0) };
            console.Controls.Add(output);
            split.Panel2.Controls.Add(console);
            split.Panel2.Controls.Add(dockBar);
            return split;
        }

        void AddPage(string key, string title, string glyph, Page page)
        {
            pages[key] = page;
            host.Controls.Add(page);
            var nav = rail.Add(new NavButton(key, title, glyph));
            nav.Click += delegate { ShowPage(key); };
        }

        void ShowPage(string key)
        {
            if (currentPage == key) return;
            currentPage = key;
            foreach (var kv in pages) if (kv.Key != key) kv.Value.Visible = false;
            pages[key].Visible = true; pages[key].BringToFront();
            if (toast.Visible) toast.BringToFront();
            foreach (var n in rail.Items) { n.Selected = n.Key == key; if (n.Selected) rail.Reveal(n); }
            if (key == "gf") LoadGifts();
            if (key == "ov") LoadSales(false);
            if (key == "st") LoadSales();
            if (key == "sg") LoadApks();
            if (key == "pl") LoadPlayersPage();
            if (key == "rt") LoadRaceTeams();
            if (key == "se") LoadCloudSaves();
            if (key == "as") LoadAssets();
            if (key == "ss") { LoadServerVars(); LoadIps(); }
            if (key == "mp") LoadMp();
            if (key == "ph") LoadPhones();
            if (key == "fl") LoadFiles();
            if (key == "lg") LoadLog();
            if (key == "sv") LoadDevices();
            if (key == "wt" && !wttLoaded) { wttLoaded = true; WttRefresh(true); }
            if (key == "se" && !saveStatusLoaded) { saveStatusLoaded = true; SaveTool("status", "Save editor status", true, delegate { LoadSaveFields(); }); }
        }

        static FlowLayoutPanel Flow()
        {
            return new FlowLayoutPanel { WrapContents = true, AutoSize = false, Margin = Padding.Empty, Padding = Padding.Empty };
        }

        static UiButton Btn(Control parent, string text, string glyph, BtnKind kind, EventHandler click, bool large = false)
        {
            var b = new UiButton(text, glyph, kind, large);
            if (click != null) b.Click += click;
            parent.Controls.Add(b);
            return b;
        }

        Page OverviewPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Overview", "Everything at a glance. Every button runs the same command as on its own screen."));

            var server = new Card("Server", "dns · cdn · sync");
            ovServer = server.Add(new StateLine());
            var f = server.Add(Flow());
            chkSyncOverview.Margin = new Padding(0, 0, Ui.P(14), Ui.P(8));
            f.Controls.Add(chkSyncOverview);
            chkSyncOverview.CheckedChanged += delegate { if (chkSync.Checked != chkSyncOverview.Checked) chkSync.Checked = chkSyncOverview.Checked; };
            chkLanOverview.Margin = new Padding(0, 0, Ui.P(14), Ui.P(8));
            f.Controls.Add(chkLanOverview);
            chkLanOverview.CheckedChanged += delegate { if (chkLan.Checked != chkLanOverview.Checked) chkLan.Checked = chkLanOverview.Checked; };
            tips.SetToolTip(chkLanOverview, "Let phones and tablets on your home network connect (applies on Start / Restart)");
            ServerButtons(f, false);

            var emu = new Card("Emulator & game", null);
            ovEmu = emu.Add(new StateLine());
            var f2 = emu.Add(Flow());
            Btn(f2, "Play", G.Play, BtnKind.Primary, delegate { RunScript("client.cmd", "play", "Play"); });
            Btn(f2, "Client status", G.Info, BtnKind.Normal, delegate { RunScript("client.cmd", "status", "Client status"); });
            p.AddRow(false, 7, server, 5, emu);
            p.AddRow(false, 12, OverviewStoreCard());

            var services = new Card("Services", null);
            tiles = services.Add(new ServiceTiles());
            var sub = services.Add(new SubHeader("Recent gifts", "All gifts →"));
            sub.LinkClicked += delegate { ShowPage("gf"); };
            lvRecent.BadgeColumn = 1;
            lvRecent.Columns.Add("Gift", Ui.P(56), HorizontalAlignment.Right);
            lvRecent.Columns.Add("Status", Ui.P(100));
            lvRecent.Columns.Add("Reward", Ui.P(150));
            lvRecent.Columns.Add("Queued", Ui.P(130));
            lvRecent.DoubleClick += delegate { ShowPage("gf"); };
            services.Add(lvRecent); services.FillRow = lvRecent; services.FillMin = Ui.P(96);

            var activity = new Card("Activity", "this session");
            feed = activity.Add(new FeedList());
            activity.FillRow = feed; activity.FillMin = Ui.P(150);
            p.AddRow(true, 7, services, 5, activity);
            return p;
        }

        void ServerButtons(FlowLayoutPanel f, bool large)
        {
            startButtons.Add(Btn(f, "Start", G.Play, BtnKind.Go, delegate { ServerCommand("start" + SyncArg(), "Start server"); }, large));
            Btn(f, "Stop", G.Stop, BtnKind.Normal, delegate { ServerCommand("stop", "Stop server"); }, large);
            Btn(f, "Restart", G.Restart, BtnKind.Normal, delegate { ServerCommand("restart" + SyncArg(), "Restart server"); }, large);
            Btn(f, "Status", G.Info, BtnKind.Normal, delegate { ServerCommand("status", "Server status"); }, large);
        }

        Page ServerPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Server", "Python services in services\\ · multiplayer runs With sync"));

            var svc = new Card("Services (dns · cdn · sync)", null);
            var f = svc.Add(Flow());
            chkSync.Margin = new Padding(0, 0, Ui.P(18), Ui.P(8));
            f.Controls.Add(chkSync);
            chkSync.CheckedChanged += delegate { if (chkSyncOverview.Checked != chkSync.Checked) chkSyncOverview.Checked = chkSync.Checked; };
            chkLan.Margin = new Padding(0, 0, Ui.P(18), Ui.P(8));
            f.Controls.Add(chkLan);
            chkLan.CheckedChanged += delegate { if (chkLanOverview.Checked != chkLan.Checked) chkLanOverview.Checked = chkLan.Checked; };
            ServerButtons(f, true);
            svc.Add(new Hint("Starts the three Python services in services\\ (127.0.0.1 only). Sync = the CloudCell replacement " +
                             "(gifts, cloud saves, racing codes). LAN mode (on Start / Restart) also lets phones and tablets on your " +
                             "home network connect to port 8780; sync and gifts stay on this PC. Edit a .py file, then Restart."));
            p.AddRow(false, 12, svc);

            var devCard = new Card("LAN devices", "devices on your network that reached the server");
            lvDevices.Columns.Add("Device", Ui.P(150));
            lvDevices.Columns.Add("Last seen", Ui.P(150));
            lvDevices.Columns.Add("Requests", Ui.P(90), HorizontalAlignment.Right);
            lvDevices.Columns.Add("Last request", Ui.P(260));
            lvDevices.Height = Ui.P(26) * 4 + Ui.P(14);
            devCard.Add(lvDevices);

            var detail = new Card("Service detail", "from PID files and listening ports, every 4 s");
            lvServices.BadgeColumn = 1;
            lvServices.LastMin = Ui.P(76);
            lvServices.Columns.Add("Service", Ui.P(186));
            lvServices.Columns.Add("State", Ui.P(92));
            lvServices.Columns.Add("Address", Ui.P(136));
            lvServices.Columns.Add("PID", Ui.P(60), HorizontalAlignment.Right);
            lvServices.Columns.Add("Up since", Ui.P(76));
            foreach (var s in svcs)
            {
                var it = new ListViewItem(s.Name);
                it.SubItems.Add("…"); it.SubItems.Add(s.Addr); it.SubItems.Add(""); it.SubItems.Add("");
                lvServices.Items.Add(it);
            }
            lvServices.Height = Ui.P(26) * 5 + Ui.P(14);
            detail.Add(lvServices);

            var help = new Card("Help", null);
            var hf = help.Add(Flow());
            hf.FlowDirection = FlowDirection.TopDown; hf.WrapContents = false;
            Btn(hf, "Open OVERVIEW.md", G.OpenFile, BtnKind.Normal, delegate { OpenForEdit(Path.Combine(root, "OVERVIEW.md")); });
            Btn(hf, "Open README.md", G.OpenFile, BtnKind.Normal, delegate { OpenForEdit(Path.Combine(root, "README.md")); });
            Btn(hf, "Open server folder", G.OpenFolder, BtnKind.Normal, delegate { Explore(root); });
            help.Add(new Hint("The full guide is OVERVIEW.md in the server folder; README.md has the short version."));
            p.AddRow(false, 8, detail, 4, help);
            p.AddRow(false, 12, devCard);
            return p;
        }

        // ------------------------------------------------------------------ multiplayer
        // Reads the tail of runtime\mp_udp.jsonl (one JSON object per UDP packet, written by mp_udp_logger.py):
        // who is connected, their racing names, and the server's notes (race start, countdown).
        Label mpState;
        readonly ThemedList lvMpPlayers = new ThemedList(), lvMpEvents = new ThemedList();
        readonly Toggle chkMpResults = new Toggle("Send race results (experimental)", true, Ui.P(32));

        Page MultiplayerPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Multiplayer", "real-time races · mp_udp_logger.py · UDP 60000-60002"));

            var srv = new Card("Multiplayer server", "starts with the server when With sync is on");
            mpState = new Hint("Checking…");
            srv.Add(mpState);
            var f = srv.Add(Flow());
            chkMpResults.Margin = new Padding(0, 0, Ui.P(18), Ui.P(8));
            f.Controls.Add(chkMpResults);
            chkMpResults.CheckedChanged += delegate { ApplyMpResults(); };
            ApplyMpResults();
            Btn(f, "Restart server", G.Restart, BtnKind.Normal, delegate { ServerCommand("restart" + SyncArg(), "Restart server"); });
            Btn(f, "Server output", G.Doc, BtnKind.Normal, delegate { ShowLog("mp.out.log"); });
            Btn(f, "Packet log", G.OpenFile, BtnKind.Normal, delegate { Explore(Path.Combine(root, "runtime")); });
            srv.Add(new Hint("How to race: open Online Multiplayer on both devices, choose a car, press GO on the emulator first, " +
                             "then on the phone. The race starts 8 s after the second player joins. The emulator's GO can fail " +
                             "(\"Unable to connect to game server\"): press Confirm, then GO again. Send race results = the " +
                             "server answers the end-of-race request so the results screen shows everyone's time; it takes " +
                             "effect on the next Start / Restart."));
            p.AddRow(false, 12, srv);

            var players = new Card("Players", "devices seen in the last 2 minutes");
            lvMpPlayers.Columns.Add("Player", Ui.P(180));
            lvMpPlayers.Columns.Add("Device", Ui.P(170));
            lvMpPlayers.Columns.Add("Connected to", Ui.P(150));
            lvMpPlayers.Columns.Add("Last packet", Ui.P(110));
            lvMpPlayers.Columns.Add("Packets", Ui.P(80), HorizontalAlignment.Right);
            lvMpPlayers.Height = Ui.P(26) * 4 + Ui.P(14);
            players.Add(lvMpPlayers);

            var events = new Card("Lobby and races", "latest first");
            lvMpEvents.Columns.Add("Time", Ui.P(150));
            lvMpEvents.Columns.Add("Event", Ui.P(520));
            events.Add(lvMpEvents); events.FillRow = lvMpEvents; events.FillMin = Ui.P(220);
            p.AddRow(false, 12, players);
            p.AddRow(true, 12, events);
            return p;
        }

        // ------------------------------------------------------------------ phone (real devices on USB)
        readonly ThemedCombo cboPhone = new ThemedCombo();
        Hint phoneState;

        Page PhonePage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Phone & tablet", "a real device on USB · phone.cmd · plays over Wi-Fi"));

            var dev = new Card("Device", "phones and tablets with USB debugging allowed; the emulator is left out");
            var f1 = dev.Add(Flow());
            cboPhone.Width = Ui.P(360);
            var box = new FieldBox("Device", cboPhone, Ui.P(360));
            f1.Controls.Add(box);
            var rb = Btn(f1, "Refresh", G.Restart, BtnKind.Chip, delegate { LoadPhones(); });
            rb.Margin = new Padding(0, Math.Max(0, box.Height - rb.Height), Ui.P(8), Ui.P(8));
            phoneState = new Hint("Looking for devices…");
            dev.Add(phoneState);
            p.AddRow(false, 12, dev);

            var setup = new Card("Set up", "keeps your progress");
            var f2 = setup.Add(Flow());
            Btn(f2, "Check phone", G.Info, BtnKind.Normal, delegate { PhoneCommand("status", "Check phone"); }, true);
            Btn(f2, "Set up phone", G.Check, BtnKind.Primary, delegate { PhoneCommand("setup", "Set up phone"); }, true);
            setup.Add(new Hint("Set up phone does the whole setup and skips steps that are already done: installs the game if " +
                               "it is missing, swaps in the RETR0 LAN client in place (progress kept), points the multiplayer " +
                               "server names on the device at this PC, starts the game once if its files are not unpacked yet, " +
                               "copies the server's edited res.zip, then starts the game and waits until it reaches this server " +
                               "(and copies its RETR0 username for the leaderboards). Takes a few minutes the first time."));
            setup.Add(new Hint("Before: start the server with sync and LAN mode on (Server page), and put the device on the same " +
                               "Wi-Fi. Needs root through adb (LineageOS: Developer options > Root access > ADB). Run it again " +
                               "after a game update or when this PC's network address changes. Afterwards the USB cable can be unplugged."));
            p.AddRow(false, 12, setup);

            var save = new Card("Save", "the game's progress on this device");
            var f3 = save.Add(Flow());
            Btn(f3, "Back up save", G.Down, BtnKind.Normal, delegate { PhoneCommand("save-backup", "Back up phone save"); }, true);
            Btn(f3, "Import save file…", G.OpenFile, BtnKind.Normal, delegate
            {
                using (var d = new OpenFileDialog
                {
                    Title = "Save to put on the device", CheckFileExists = true,
                    Filter = "RR3 saves (*.tar;*.dat;*.bak)|*.tar;*.dat;*.bak|All files (*.*)|*.*",
                    InitialDirectory = Path.Combine(root, "backups")
                })
                    if (d.ShowDialog(this) == DialogResult.OK) PhoneSaveImport(d.FileName, Path.GetFileName(d.FileName));
            }, true);
            Btn(f3, "Import save folder…", G.OpenFolder, BtnKind.Normal, delegate
            {
                using (var d = new FolderBrowserDialog { Description = "Folder that holds the save (a doc folder, or character.2.dat and the other *.2.dat files)" })
                    if (d.ShowDialog(this) == DialogResult.OK) PhoneSaveImport(d.SelectedPath, d.SelectedPath);
            }, true);
            Btn(f3, "Copy save from emulator", G.Copy, BtnKind.Normal, delegate { PhoneSaveImport("emulator", "the emulator"); }, true);
            Btn(f3, "Backups folder", G.OpenFolder, BtnKind.Chip, delegate
            {
                var s = SelectedPhoneQuiet();
                Explore(Path.Combine(root, "backups", s == null ? "" : "phone_" + s));
            }, true);
            save.Add(new Hint("Back up save copies doc\\ and the game's save backups to backups\\phone_<serial>\\saves as one .tar. " +
                              "Import replaces the device's save with a backup .tar, a doc folder, *.2.dat files, or the " +
                              "emulator's current save; every file is checked to be an RR3 save first, and the device's own save " +
                              "is archived in backups\\save_editor before it is replaced. The game is closed while copying."));
            p.AddRow(false, 12, save);

            var danger = new Card("Danger zone", null) { Danger = true };
            danger.Add(new DangerRow("Undo setup",
                "Puts the device's original APK, hosts file and res.zip back (copies are in backups\\phone_<serial>). Progress is kept.",
                new UiButton("Undo setup", G.Undo, BtnKind.DangerOutline, false))).Controls[0].Click += delegate
                {
                    var serial = SelectedPhone(); if (serial == null) return;
                    if (MessageBox.Show(this, "Put the original game APK, hosts file and res.zip back on " + serial + "?\n\n" +
                        "The device can't reach this server until you press Set up phone again. Your progress is kept.",
                        "RETR0 Server", MessageBoxButtons.YesNo, MessageBoxIcon.Question) == DialogResult.Yes)
                        PhoneCommand("undo", "Undo phone setup");
                };
            p.AddRow(false, 12, danger);
            return p;
        }

        sealed class PhoneItem
        {
            public string Serial, Model;
            public override string ToString() { return Model + "  ·  " + Serial; }
        }

        void LoadPhones()
        {
            phoneState.Text = "Looking for devices…";
            ThreadPool.QueueUserWorkItem(delegate
            {
                var list = new List<PhoneItem>();
                string s = RunCapture("adb", "devices -l", 8000);
                if (s != null)
                    foreach (var raw in s.Split('\n'))
                    {
                        var line = raw.Trim();
                        var m = Regex.Match(line, @"^(\S+)\s+device\b(.*)$");
                        if (!m.Success || m.Groups[1].Value.StartsWith("emulator-")) continue;
                        var mm = Regex.Match(m.Groups[2].Value, @"model:(\S+)");
                        list.Add(new PhoneItem { Serial = m.Groups[1].Value, Model = mm.Success ? mm.Groups[1].Value.Replace('_', ' ') : "device" });
                    }
                try
                {
                    BeginInvoke((Action)delegate
                    {
                        string keep = SelectedPhoneQuiet();
                        cboPhone.Items.Clear();
                        foreach (var d in list) cboPhone.Items.Add(d);
                        foreach (PhoneItem d in cboPhone.Items) if (d.Serial == keep) cboPhone.SelectedItem = d;
                        if (cboPhone.SelectedIndex < 0 && cboPhone.Items.Count > 0) cboPhone.SelectedIndex = 0;
                        phoneState.Text = s == null ? "adb did not answer. Is the Android SDK platform-tools adb on PATH?"
                            : list.Count == 0 ? "No phone or tablet found. Plug it in with USB, allow USB debugging on it, then press Refresh."
                            : list.Count + (list.Count == 1 ? " device" : " devices") + " on USB. Press Check phone to see what is set up.";
                    });
                }
                catch { }
            });
        }

        string SelectedPhoneQuiet() { var d = cboPhone.SelectedItem as PhoneItem; return d == null ? null : d.Serial; }

        string SelectedPhone()
        {
            var s = SelectedPhoneQuiet();
            if (s == null) Feed("No device chosen: plug one in and press Refresh", FeedKind.Bad);
            return s;
        }

        void PhoneSaveImport(string from, string label)
        {
            var serial = SelectedPhone(); if (serial == null) return;
            if (MessageBox.Show(this, "Replace the save on " + serial + " with the save from " + label + "?\n\n" +
                "The device's current save is archived first (backups\\save_editor), so it can be imported back.",
                "RETR0 Server", MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
            RunScript("phone.cmd", "save-import -From " + Q(from) + " -Serial " + serial, "Import save to phone");
        }

        void PhoneCommand(string cmd, string title)
        {
            var serial = SelectedPhone(); if (serial == null) return;
            RunScript("phone.cmd", cmd + " -Serial " + serial, title);
        }

        void ApplyMpResults()
        {   // inherited by retr0_server.cmd when the panel starts the server (read by the sync service)
            Environment.SetEnvironmentVariable("RETR0_MP_FINISH_REPLY", chkMpResults.Checked ? "1" : "0");   // service default is on
        }

        static string JStr(string line, string key)
        {
            int i = line.IndexOf("\"" + key + "\": \"");
            if (i < 0) return null;
            i += key.Length + 5;
            int j = line.IndexOf('"', i);
            return j < 0 ? null : line.Substring(i, j - i);
        }

        static byte[] Hex(string h)
        {
            if (h == null) return new byte[0];
            var b = new byte[h.Length / 2];
            for (int i = 0; i < b.Length; i++) b[i] = Convert.ToByte(h.Substring(i * 2, 2), 16);
            return b;
        }

        void LoadMp()
        {
            string path = Path.Combine(root, "runtime", "mp_udp.jsonl");
            var lines = new List<string>();
            try
            {
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    long start = Math.Max(0, fs.Length - 1500000);
                    fs.Seek(start, SeekOrigin.Begin);
                    using (var rd = new StreamReader(fs, Encoding.UTF8))
                    {
                        if (start > 0) rd.ReadLine();
                        string l; while ((l = rd.ReadLine()) != null) lines.Add(l);
                    }
                }
            }
            catch { }
            var names = new Dictionary<string, string>();
            var seen = new Dictionary<string, DateTime>();
            var count = new Dictionary<string, int>();
            var where = new Dictionary<string, string>();
            var ev = new List<string[]>();
            DateTime now = DateTime.Now;
            foreach (var l in lines)
            {
                string dir = JStr(l, "dir"), peer = JStr(l, "peer"), time = JStr(l, "time");
                if (dir == null || peer == null || time == null) continue;
                var pkt = Hex(JStr(l, "hex"));
                string ts = time.Replace("T", " ");
                if (dir == "note") { ev.Add(new[] { ts, Encoding.UTF8.GetString(pkt) }); continue; }
                if (!dir.EndsWith("in")) continue;
                string ip = peer.Substring(0, peer.LastIndexOf(':'));
                DateTime t; if (!DateTime.TryParse(ts, out t)) continue;
                seen[ip] = t; count[ip] = (count.ContainsKey(ip) ? count[ip] : 0) + 1;
                where[ip] = dir[0] == 'm' ? "master (60000)" : dir[0] == 'g' ? "game (60001)" : "lobby (60002)";
                if (pkt.Length > 11 && pkt[0] == 3)
                {
                    byte typ = pkt[10];
                    if (typ == 0x13 && pkt.Length > 12 && pkt.Length >= 12 + pkt[11])
                        names[ip] = Encoding.UTF8.GetString(pkt, 12, pkt[11]);
                    else if (typ == 0x24 && dir == "rin")
                        ev.Add(new[] { ts, (names.ContainsKey(ip) ? names[ip] : ip) + " joined the lobby" });
                    else if (typ == 0x0e && dir == "rin")
                        ev.Add(new[] { ts, (names.ContainsKey(ip) ? names[ip] : ip) + " finished the race" });
                }
                else if (pkt.Length == 9 && pkt[0] == 2 && dir == "rin")
                    ev.Add(new[] { ts, (names.ContainsKey(ip) ? names[ip] : ip) + " left the lobby" });
            }
            lvMpPlayers.BeginUpdate();
            lvMpPlayers.Items.Clear();
            foreach (var ip in seen.Keys.Where(k => (now - seen[k]).TotalMinutes < 2).OrderBy(k => k))
            {
                var it = new ListViewItem(names.ContainsKey(ip) ? names[ip] : "(no name yet)");
                it.SubItems.Add(ip == "127.0.0.1" ? "Emulator (127.0.0.1)" : ip);
                it.SubItems.Add(where[ip]);
                it.SubItems.Add(seen[ip].ToString("HH:mm:ss"));
                it.SubItems.Add(count[ip].ToString());
                lvMpPlayers.Items.Add(it);
            }
            if (lvMpPlayers.Items.Count == 0) lvMpPlayers.Items.Add(new ListViewItem("(nobody connected in the last 2 minutes)"));
            lvMpPlayers.EndUpdate();
            lvMpEvents.BeginUpdate();
            lvMpEvents.Items.Clear();
            for (int i = ev.Count - 1, n = 0; i >= 0 && n < 200; i--, n++)
            {
                var it = new ListViewItem(ev[i][0]);
                it.SubItems.Add(ev[i][1]);
                lvMpEvents.Items.Add(it);
            }
            if (lvMpEvents.Items.Count == 0) lvMpEvents.Items.Add(new ListViewItem("(no lobby activity in the recent log)"));
            lvMpEvents.EndUpdate();
        }

        string SyncArg() { return (chkSync.Checked ? " -WithSync" : "") + (chkLan.Checked ? " -Lan" : ""); }

        void ServerCommand(string args, string title)
        {
            lastServerCommand = DateTime.Now;
            RunScript("retr0_server.cmd", args, title);
        }

        Page ClientPage()
        {
            var p = new Page();
            emuPage = p;
            p.AddRow(false, 12, new PageTitle("Emulator & client", "adb · client.cmd"));
            serverBanner = new Banner("The server is not running. Start it first (Server, With sync) before pressing Play.");
            p.AddRow(false, 12, serverBanner);
            p.SetHidden(serverBanner, true);

            var play = new Card("Play", null);
            var f1 = play.Add(Flow());
            Btn(f1, "Play", G.Play, BtnKind.Primary, delegate { RunScript("client.cmd", "play", "Play"); }, true);
            Btn(f1, "Client status", G.Info, BtnKind.Normal, delegate { RunScript("client.cmd", "status", "Client status"); }, true);
            Btn(f1, "adb devices", G.Devices, BtnKind.Normal, delegate { RunExe("adb", "devices -l", "adb devices"); }, true);
            play.Add(new Hint("Play = check the emulator runs the RETR0 client, set adb reverse 8780, start the game. " +
                              "Start the server first (Server, With sync)."));
            p.AddRow(false, 12, play);

            var install = new Card("Install", "keeps your progress");
            var f2 = install.Add(Flow());
            Btn(f2, "Apply client", G.Check, BtnKind.Normal, delegate { RunScript("client.cmd", "apply", "Apply client"); });
            Btn(f2, "Fix after emulator restart", G.Repair, BtnKind.Normal, delegate { RunScript("client.cmd", "fix-reboot", "Fix after emulator restart"); });
            install.Add(new Hint("Apply = swap in the RETR0 client in place. After an emulator restart the swapped APK is gone " +
                                 "(data is kept): use Fix after emulator restart."));

            var ui = new Card("Username button text", null);
            var f3 = ui.Add(Flow());
            Btn(f3, "Apply button text", G.Check, BtnKind.Normal, delegate { RunScript("client.cmd", "ui-text", "Apply button text"); });
            Btn(f3, "Restore button text", G.Undo, BtnKind.Normal, delegate { RunScript("client.cmd", "ui-text-restore", "Restore button text"); });
            ui.Add(new Hint("Renames Settings > ENTER RACING CODE to \"Change Username (Restart Required)\" (edits two of the " +
                            "game's UI files on the emulator; originals kept in backups\\ui_text)."));
            p.AddRow(false, 6, install, 6, ui);

            var danger = new Card("Danger zone", null) { Danger = true };
            danger.Add(new DangerRow("Restore original",
                "Puts the original 14.0.1 APK back. The RETR0 client is removed until you Apply client again.",
                new UiButton("Restore original", G.Undo, BtnKind.DangerOutline, false))).Controls[0].Click += delegate
                {
                    if (MessageBox.Show(this, "Put the original 14.0.1 APK back?\n\nThe RETR0 client is removed until you press " +
                        "Apply client again. Your progress is kept.", "RETR0 Server", MessageBoxButtons.YesNo, MessageBoxIcon.Question) == DialogResult.Yes)
                        RunScript("client.cmd", "restore", "Restore original");
                };
            danger.Add(new DangerRow("New install (deletes data)",
                "Uninstalls the game and deletes its data and downloaded assets. Asks you to confirm, then opens a console that asks you to type YES.",
                new UiButton("New install...", G.Delete, BtnKind.Danger, false))).Controls[0].Click += delegate
                {
                    if (MessageBox.Show(this, "New install UNINSTALLS the game and deletes its data and downloaded assets.\n\n" +
                        "A console window opens and asks you to type YES. Continue?", "RETR0 Server",
                        MessageBoxButtons.YesNo, MessageBoxIcon.Warning) == DialogResult.Yes)
                        OpenConsole("client.cmd", "install-fresh");
                };
            p.AddRow(false, 12, danger);
            return p;
        }

        Page GiftsPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Gifts", "The game picks gifts up when it starts · send to one player, or to everyone"));

            var to = new Card("Send to", "applies to both gift types below");
            var tf = to.Add(Flow());
            cboTarget.Width = Ui.P(360);
            var toBox = new FieldBox("Player", cboTarget, Ui.P(360));
            tf.Controls.Add(toBox);
            txtTargetName.BorderStyle = BorderStyle.FixedSingle; txtTargetName.Font = Ui.Body;
            tf.Controls.Add(new FieldBox("...or username", txtTargetName, Ui.P(170)));
            var rp = Btn(tf, "Refresh players", G.Restart, BtnKind.Chip, delegate { LoadGifts(); });
            rp.Margin = new Padding(0, Math.Max(0, toBox.Height - rp.Height), Ui.P(8), Ui.P(8));
            to.Add(new Hint("A player is one game on one device. Their name appears once they set it with Settings > " +
                            "Enter Racing Code (\"NAME yourname\"); until then they show as the device model and address. " +
                            "Everyone = one copy for each player listed below."));
            lvPlayers.Columns.Add("Player", Ui.P(170));
            lvPlayers.Columns.Add("Device", Ui.P(190));
            lvPlayers.Columns.Add("Address", Ui.P(120));
            lvPlayers.Columns.Add("Last seen", Ui.P(130));
            lvPlayers.Columns.Add("Waiting gifts", Ui.P(96), HorizontalAlignment.Right);
            lvPlayers.Height = Ui.P(26) * 4 + Ui.P(14);
            lvPlayers.DoubleClick += delegate
            {
                if (lvPlayers.SelectedItems.Count == 0) return;
                string key = (string)lvPlayers.SelectedItems[0].Tag;
                foreach (var o in cboTarget.Items)
                    if (((TargetItem)o).Query == "&to=" + key) { cboTarget.SelectedItem = o; txtTargetName.Text = ""; }
            };
            var pc = new Card("Players", "double-click a player to send to them");
            pc.Add(lvPlayers);
            p.AddRow(false, 6, to, 6, pc);

            var cat = new Card("Catalogue gift", "store catalogue amounts only");
            var f = cat.Add(Flow());
            cboProduct.Width = Ui.P(340);
            foreach (var pr in Products) cboProduct.Items.Add(pr);
            cboProduct.SelectedIndex = 0;
            f.Controls.Add(cboProduct);
            var send = Btn(f, "Send gift", G.Send, BtnKind.Primary, delegate { SendGift(); });
            cboProduct.Margin = new Padding(0, Math.Max(0, (send.Height - cboProduct.Height) / 2), Ui.P(8), Ui.P(8));
            cat.Add(new Hint("Gold appears in Notifications (tap to claim); R$ and M$ are credited at once with a RETR0 popup."));

            var custom = new Card("Custom gift", "any amount, or cars by id");
            var cf = custom.Add(Flow());
            AddField(cf, "Gold", numGold, 1000000);
            AddField(cf, "R$", numMoney, 100000000);
            AddField(cf, "M$", numMDollars, 100000000);
            txtCars.BorderStyle = BorderStyle.FixedSingle; txtCars.Font = Ui.Body;
            txtMessage.BorderStyle = BorderStyle.FixedSingle; txtMessage.Font = Ui.Body;
            var carBox = new FieldBox("Car ids", txtCars, Ui.P(90));
            cf.Controls.Add(carBox);
            var pick = Btn(cf, "Choose cars...", G.Edit, BtnKind.Normal, delegate { ChooseCars(); });
            pick.Margin = new Padding(0, Math.Max(0, carBox.Height - pick.Height), Ui.P(10), Ui.P(8));
            var msgBox = new FieldBox("Message", txtMessage, Ui.P(170));
            cf.Controls.Add(msgBox);
            var sendCustom = Btn(cf, "Send custom gift", G.Send, BtnKind.Primary, delegate { SendCustomGift(); });
            sendCustom.Margin = new Padding(0, Math.Max(0, msgBox.Height - sendCustom.Height), Ui.P(8), Ui.P(8));
            custom.Add(new Hint("Credited at once with a RETR0 popup the next time the game starts. Choose cars... lists every " +
                                "car in your game (built from the game's own car files); or type car ids separated by commas. " +
                                "Leave a box at 0 to skip it."));
            p.AddRow(false, 5, cat, 7, custom);

            giftsCard = new Card("Gifts", "");
            var tb = giftsCard.Add(Flow());
            foreach (var k in new[] { "all", "pending", "delivered", "held" })
            {
                string key = k;
                var chip = Btn(tb, k, null, BtnKind.Chip, delegate { giftFilter = key; PopulateGifts(); });
                chip.Margin = new Padding(0, 0, Ui.P(6), Ui.P(8));
                giftChips[key] = chip;
            }
            var refresh = Btn(tb, "Refresh list", G.Restart, BtnKind.Chip, delegate { LoadGifts(); });
            refresh.Margin = new Padding(Ui.P(10), 0, 0, Ui.P(8));

            lvGifts.BadgeColumn = 1;
            foreach (var c in new[] { "Gift", "Status", "Product", "Reward", "Queued", "Delivered", "Source / note" })
                lvGifts.Columns.Add(c, c == "Reward" || c == "Source / note" ? Ui.P(220) : c == "Gift" || c == "Product" ? Ui.P(80) : Ui.P(130),
                                    c == "Gift" || c == "Product" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            giftsCard.Add(lvGifts); giftsCard.FillRow = lvGifts; giftsCard.FillMin = Ui.P(150);
            p.AddRow(true, 12, giftsCard);
            UpdateGiftChips();
            return p;
        }

        // ------------------------------------------------------------------ save editor
        // Everything is done by tools\save_editor\retr0_save_tool.py (one JSON object per command); this page only
        // collects input and shows the result. The tool edits copies in runtime\save_editor\work and archives the
        // device's saves in backups\save_editor before every push.
        readonly NumericUpDown numFame = new NumericUpDown(), numSeGold = new NumericUpDown(), numSeRs = new NumericUpDown(),
                               numSeMs = new NumericUpDown(), numDrive = new NumericUpDown(),
                               numLevel = new NumericUpDown(), numXp = new NumericUpDown();
        // Player level thresholds (XP needed to reach level L = LevelXp[L-1]); same table as retr0_save_editor.py (SV-30)
        static readonly int[] LevelXp = { 920, 1920, 3120, 4620, 6620, 9220, 12420, 16220, 20620, 25640, 30960, 36580, 42520,
            48800, 55440, 62460, 69900, 77780, 86120, 94960, 104320, 114240, 124740, 135860, 147640, 160120, 173340, 187340,
            201760, 216974 };
        static int LevelStart(int l) { return l <= 0 ? 0 : LevelXp[Math.Min(l, LevelXp.Length) - 1]; }
        readonly TextBox txtFieldFilter = new TextBox();
        readonly ThemedList lvFields = new ThemedList();
        StateLine seState; Hint seDetail; Card seFieldsCard;
        bool saveStatusLoaded, saveLoaded;
        Dictionary<string, object> saveSummary;

        Page SaveEditorPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Save editor", "Edits copies of the game's save · backs up the device's saves before every push"));

            var load = new Card("Save", "runtime\\save_editor\\work");
            seState = load.Add(new StateLine());
            seDetail = load.Add(new Hint("No save loaded yet."));
            var f = load.Add(Flow());
            Btn(f, "Pull from emulator", G.Down, BtnKind.Primary, delegate { SaveTool("pull", "Pull save from emulator", false, delegate { LoadSaveFields(); }); });
            Btn(f, "Import file...", G.OpenFile, BtnKind.Normal, delegate { ImportSaveFile(); });
            Btn(f, "Import folder...", G.OpenFolder, BtnKind.Normal, delegate { ImportSaveFolder(); });
            Btn(f, "Revert edits", G.Undo, BtnKind.Normal, delegate
            {
                if (Ask("Throw away the edits and reload the last imported save?")) SaveTool("revert", "Revert save edits");
            });
            Btn(f, "Open folder", G.OpenFolder, BtnKind.Chip, delegate
            {
                var d = Path.Combine(root, @"runtime\save_editor"); Directory.CreateDirectory(d); Explore(d);
            });
            load.Add(new Hint("Import takes a character.2.dat (or .bak), a folder with the game's doc\\ files, a backup .tar, " +
                              "the game's TempSaveGame.dat, or a cloud save from runtime\\sync_data\\cloudsave. The original is kept " +
                              "in runtime\\save_editor\\imports."));

            var quick = new Card("Quick edit", "character.2.dat");
            var qf = quick.Add(Flow());
            AddSaveField(qf, "Player level", numLevel, LevelXp.Length - 1);
            AddSaveField(qf, "XP", numXp, 2000000000);
            numLevel.ValueChanged += delegate
            {
                // keep XP inside the chosen level's band (start of the level when it was outside)
                int l = (int)numLevel.Value; long xp = (long)numXp.Value;
                if (xp < LevelStart(l) || xp >= LevelStart(l + 1)) SetNum(numXp, LevelStart(l));
            };
            AddSaveField(qf, "Fame Points", numFame, 2000000000);
            AddSaveField(qf, "Gold", numSeGold, 2000000000);
            AddSaveField(qf, "R$", numSeRs, 2000000000);
            AddSaveField(qf, "M$", numSeMs, 2000000000);
            AddSaveField(qf, "Drive points", numDrive, 1000);
            var apply = Btn(qf, "Save changes", G.Check, BtnKind.Primary, delegate { SaveQuickEdits(); });
            apply.Margin = new Padding(0, Ui.P(20), Ui.P(8), Ui.P(8));
            quick.Add(new Hint("Player level and XP are saved together. XP needed: level 1 = 920, 2 = 1,920, 3 = 3,120, " +
                               "4 = 4,620, 5 = 6,620, 6 = 9,220 (up to level 29). Fame Points is only the Profile's lifetime total. " +
                               "Currency changes keep the wallet totals consistent. Changes go to the work copy only: press Push to emulator to use them."));
            p.AddRow(false, 5, load, 7, quick);

            var push = new Card("Use the edited save", null);
            var pf = push.Add(Flow());
            Btn(pf, "Push to emulator", G.Send, BtnKind.Go, delegate { PushSave(); }, true);
            Btn(pf, "Export...", G.Copy, BtnKind.Normal, delegate { ExportSave(); }, true);
            push.Add(new Hint("Push stops the game, saves the emulator's current saves to backups\\save_editor, then copies the " +
                              "edited files into the game's doc\\ folder and its .depot backups. Start the game again afterwards."));
            p.AddRow(false, 12, push);
            p.AddRow(false, 12, CloudSavesCard());

            seFieldsCard = new Card("All values", "search, then double-click a value to change it");
            var sf = seFieldsCard.Add(Flow());
            txtFieldFilter.BorderStyle = BorderStyle.FixedSingle; txtFieldFilter.Font = Ui.Body; txtFieldFilter.Width = Ui.P(260);
            txtFieldFilter.KeyDown += (s, e) => { if (e.KeyCode == Keys.Enter) { e.SuppressKeyPress = true; LoadSaveFields(); } };
            var findBox = new FieldBox("Name contains (e.g. m_CurrencyWallet, m_garage, bestLap, Quest)", txtFieldFilter, Ui.P(360));
            sf.Controls.Add(findBox);
            var search = Btn(sf, "Search", G.Info, BtnKind.Normal, delegate { LoadSaveFields(); });
            search.Margin = new Padding(0, Math.Max(0, findBox.Height - search.Height), Ui.P(8), Ui.P(8));
            foreach (var c in new[] { "Name", "Value", "Type", "Inside", "Address" })
                lvFields.Columns.Add(c, c == "Name" ? Ui.P(330) : c == "Inside" ? Ui.P(230) : c == "Value" ? Ui.P(140) : Ui.P(110));
            lvFields.DoubleClick += delegate { EditSelectedField(); };
            seFieldsCard.Add(lvFields); seFieldsCard.FillRow = lvFields; seFieldsCard.FillMin = Ui.P(170);
            seFieldsCard.Add(new Hint("Protected values (type \"protected\") are decoded and re-encoded for you. Links to other " +
                                      "tables, text and raw data are read-only. Up to 400 results per search."));
            p.AddRow(true, 12, seFieldsCard);
            return p;
        }

        // ------------------------------------------------------------------ cloud saves (run 57)
        // Backups made with the game's Settings > Cloud Save > Backup To Cloud, kept by the sync service per player
        // (one game on one device). /retr0/admin/cloud_saves lists them; /retr0/admin/cloud_save copies one to another
        // player (that player's Restore To Device then gives it), picks which one a player restores, or deletes one
        // (the bytes move to runtime\sync_data\cloudsave_deleted).
        readonly ThemedList lvCloud = new ThemedList();
        readonly ThemedCombo cboCloudTo = new ThemedCombo();
        Card cloudCard;

        Card CloudSavesCard()
        {
            cloudCard = new Card("Cloud saves", "Backup To Cloud in the game · runtime\\sync_data\\cloudsave");
            var f = cloudCard.Add(Flow());
            cboCloudTo.Width = Ui.P(230);
            var toBox = new FieldBox("Copy to player", cboCloudTo, Ui.P(230));
            f.Controls.Add(toBox);
            foreach (var b in new[] {
                Btn(f, "Copy", G.Copy, BtnKind.Primary, delegate { CloudCopy(); }),
                Btn(f, "Restore this one", G.Check, BtnKind.Normal, delegate { CloudOffer(); }),
                Btn(f, "Open in editor", G.Edit, BtnKind.Normal, delegate { CloudOpen(); }),
                Btn(f, "Delete...", G.Delete, BtnKind.Normal, delegate { CloudDelete(); }),
                Btn(f, "Refresh", G.Restart, BtnKind.Normal, delegate { LoadCloudSaves(); }) })
                b.Margin = new Padding(0, Math.Max(0, toBox.Height - b.Height), Ui.P(8), Ui.P(8));
            foreach (var c in new[] { "#", "Player", "Device", "Backed up", "Size", "Save", "Restores", "From" })
                lvCloud.Columns.Add(c, c == "Save" ? Ui.P(300) : c == "Player" || c == "Device" ? Ui.P(130) : c == "Backed up" ? Ui.P(120) : Ui.P(64),
                                    c == "#" || c == "Size" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            lvCloud.Height = Ui.P(26) * 6 + Ui.P(14);
            lvCloud.DoubleClick += delegate { CloudOpen(); };
            Sortable(lvCloud);
            cloudCard.Add(lvCloud);
            cloudCard.Add(new Hint("To move a save to another device: on the first device press Backup To Cloud in the game " +
                                   "(Settings > Cloud Save), select that backup here, pick the other device's player and press Copy, then " +
                                   "on the other device open Cloud Save and press Restore To Device. \"Restores\" marks the backup each player gets."));
            return cloudCard;
        }

        static string CloudSummary(string s)
        {
            // The game's own summary, e.g. "G=747,M=842500,R=3634345,F=25640,E=10" (G gold, M M$, R R$; F and E kept as sent).
            var names = new Dictionary<string, string> { { "G", "Gold" }, { "M", "M$" }, { "R", "R$" } };
            return string.Join("  ", s.Split(',').Select(kv =>
            {
                var p = kv.Split(new[] { '=' }, 2); long n;
                if (p.Length == 2 && names.ContainsKey(p[0]) && long.TryParse(p[1], out n)) return names[p[0]] + " " + n.ToString("N0");
                return kv;
            }));
        }

        void LoadCloudSaves()
        {
            AdminGet("cloud_saves", (data, err) =>
            {
                var d = D(data);
                var saves = err != null ? new List<Dictionary<string, object>>() : A(Get(d, "saves", null)).Select(o => D(o)).ToList();
                var players = err != null ? new List<Dictionary<string, object>>() : A(Get(d, "players", null)).Select(o => D(o)).ToList();
                cloudCard.SetNote(err != null ? "could not load: " + err : saves.Count == 0
                    ? "no backups yet - press Backup To Cloud in the game (Settings > Cloud Save)" : saves.Count + " backups");
                long keep = lvCloud.SelectedItems.Count > 0 ? N((Dictionary<string, object>)lvCloud.SelectedItems[0].Tag, "id") : -1;
                lvCloud.BeginUpdate(); lvCloud.Items.Clear();
                foreach (var s in saves)
                {
                    string who = S(s, "username").Length > 0 ? S(s, "username") : "(no name)";
                    object from = Get(s, "copied_from", null);
                    var it = Row(N(s, "id").ToString(), who, S(s, "model"), When(N(s, "at")), (N(s, "size") / 1024) + " KB",
                                 CloudSummary(S(s, "summary")), Convert.ToBoolean(Get(s, "offered", false)) ? "Yes" : "",
                                 from == null ? "" : "copy of #" + from);
                    it.SubItems[0].Tag = N(s, "id"); it.SubItems[3].Tag = N(s, "at"); it.SubItems[4].Tag = N(s, "size");
                    it.Tag = s;
                    lvCloud.Items.Add(it);
                    if (N(s, "id") == keep) it.Selected = true;
                }
                lvCloud.EndUpdate();
                string pick = cboCloudTo.SelectedItem as string;
                cboCloudTo.Items.Clear();
                foreach (var pl in players)
                    cboCloudTo.Items.Add((S(pl, "username").Length > 0 ? S(pl, "username") : "(no name)") + " · " + S(pl, "model") + " · " + S(pl, "key"));
                if (pick != null && cboCloudTo.Items.Contains(pick)) cboCloudTo.SelectedItem = pick;
            });
        }

        Dictionary<string, object> CloudSelected()
        {
            if (lvCloud.SelectedItems.Count == 0) { Feed("Select a backup first", FeedKind.Info); return null; }
            return (Dictionary<string, object>)lvCloud.SelectedItems[0].Tag;
        }

        bool CloudPost(string query, string what)
        {
            try
            {
                using (var wc = new WebClient { Encoding = Encoding.UTF8 }) wc.UploadString(AdminBase + "cloud_save?" + query, "");
                Feed(what, FeedKind.Good);
                return true;
            }
            catch (WebException e)
            {
                string why = e.Message;
                if (e.Response != null)
                    try { using (var sr = new StreamReader(e.Response.GetResponseStream(), Encoding.UTF8)) { string b = sr.ReadToEnd(); if (b.Length > 0) why = b; } } catch { }
                else why += "  (is the server running with sync?)";
                Log("! cloud saves: " + why);
                MessageBox.Show(this, why, "Cloud saves", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return false;
            }
            finally { LoadCloudSaves(); }
        }

        void CloudCopy()
        {
            var s = CloudSelected(); if (s == null) return;
            var to = cboCloudTo.SelectedItem as string;
            if (to == null) { Feed("Pick the player to copy it to", FeedKind.Info); return; }
            string key = to.Substring(to.LastIndexOf(' ') + 1);
            if (key == S(s, "player")) { Feed("That backup already belongs to this player", FeedKind.Info); return; }
            CloudPost("action=copy&id=" + N(s, "id") + "&to=" + Uri.EscapeDataString(key),
                      "Copied backup #" + N(s, "id") + " to " + to.Split('·')[0].Trim() + " - press Restore To Device in that game");
        }

        void CloudOffer()
        {
            var s = CloudSelected(); if (s == null) return;
            CloudPost("action=offer&id=" + N(s, "id"), "Backup #" + N(s, "id") + " is now the one Restore To Device gives");
        }

        void CloudOpen()
        {
            var s = CloudSelected(); if (s == null) return;
            if (!File.Exists(S(s, "file"))) { Feed("The backup file is missing", FeedKind.Bad); return; }
            SaveTool("import " + Q(S(s, "file")), "Import cloud save #" + N(s, "id"), false, delegate { LoadSaveFields(); });
        }

        void CloudDelete()
        {
            var s = CloudSelected(); if (s == null) return;
            if (!Ask("Remove backup #" + N(s, "id") + " (" + S(s, "username") + ", " + When(N(s, "at")) + ")?\n\n" +
                     "The file is moved to runtime\\sync_data\\cloudsave_deleted, not erased.")) return;
            CloudPost("action=delete&id=" + N(s, "id"), "Removed backup #" + N(s, "id"));
        }

        static void AddSaveField(FlowLayoutPanel f, string label, NumericUpDown n, int max)
        {
            n.Maximum = max; n.Minimum = 0; n.ThousandsSeparator = true; n.Font = Ui.Body; n.BorderStyle = BorderStyle.FixedSingle;
            n.Increment = max > 1000 ? 100 : 1;
            f.Controls.Add(new FieldBox(label, n, Ui.P(max > 1000 ? 124 : 92)));
        }

        bool Ask(string text)
        {
            return MessageBox.Show(this, text, "Save editor", MessageBoxButtons.YesNo, MessageBoxIcon.Question) == DialogResult.Yes;
        }

        static string Q(string s) { return "\"" + s.Replace("\"", "") + "\""; }

        // Runs the save tool on a worker thread and hands its JSON back on the UI thread.
        void SaveTool(string args, string title, bool quiet = false, Action<Dictionary<string, object>> then = null)
        {
            RunJsonTool(@"tools\save_editor\retr0_save_tool.py", args, title, quiet, r => { ShowSaveResult(r, title, quiet); if (then != null) then(r); });
        }

        // Runs one of the package's Python tools that print a single JSON object ({"ok": true, ...}) on a worker
        // thread, and hands the object back on the UI thread. One command per tool at a time.
        readonly HashSet<string> busyTools = new HashSet<string>();

        void RunJsonTool(string relTool, string args, string title, bool quiet, Action<Dictionary<string, object>> done)
        {
            if (busyTools.Contains(relTool)) { Log("! still busy with the previous command (" + Path.GetFileName(relTool) + ")"); return; }
            string py = Path.Combine(root, @"python\Scripts\python.exe");
            string tool = Path.Combine(root, relTool);
            if (!File.Exists(py) || !File.Exists(tool)) { Log("! not installed: " + tool); return; }
            busyTools.Add(relTool);
            if (!quiet) { Log(""); Log("> " + title + "   [" + DateTime.Now.ToString("HH:mm:ss") + "]"); }
            ThreadPool.QueueUserWorkItem(delegate
            {
                string json = null, err = null;
                try
                {
                    var psi = new ProcessStartInfo(py, "-I " + Q(tool) + " --root " + Q(root) + " " + args)
                    {
                        WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
                        RedirectStandardOutput = true, RedirectStandardError = true,
                        StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
                    };
                    using (var proc = Process.Start(psi))
                    {
                        var errTask = proc.StandardError.ReadToEndAsync();
                        json = proc.StandardOutput.ReadToEnd();
                        if (!proc.WaitForExit(300000)) { try { proc.Kill(); } catch { } err = "timed out"; }
                        string e2 = errTask.Result;
                        if (e2.Trim().Length > 0 && err == null && json.Trim().Length == 0) err = e2.Trim();
                    }
                }
                catch (Exception e) { err = e.Message; }
                try
                {
                    BeginInvoke((Action)delegate
                    {
                        busyTools.Remove(relTool);
                        Dictionary<string, object> r = null;
                        try { if (err == null) r = (Dictionary<string, object>)new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.DeserializeObject(json.Trim()); }
                        catch { err = "unexpected output: " + json; }
                        if (r == null || !(r.ContainsKey("ok") && (bool)r["ok"]))
                        {
                            string msg = err ?? (r != null && r.ContainsKey("error") ? Convert.ToString(r["error"]) : "failed");
                            Log("! " + title + ": " + msg);
                            if (!quiet) { Feed(title + " failed", FeedKind.Bad); MessageBox.Show(this, msg, title, MessageBoxButtons.OK, MessageBoxIcon.Warning); }
                            return;
                        }
                        if (!quiet) { Log("< " + title + " done"); Feed(title + " done", FeedKind.Good); }
                        if (done != null) done(r);
                    });
                }
                catch { busyTools.Remove(relTool); }
            });
        }

        static long L(Dictionary<string, object> d, string k)
        {
            return d != null && d.ContainsKey(k) && d[k] != null ? Convert.ToInt64(d[k]) : 0;
        }

        void ShowSaveResult(Dictionary<string, object> r, string title, bool quiet)
        {
            if (r.ContainsKey("device_backup")) Log("  device saves backed up to " + r["device_backup"]);
            if (r.ContainsKey("pushed")) Log("  pushed: " + string.Join(", ", ((object[])r["pushed"]).Select(o => o.ToString())));
            if (r.ContainsKey("export_dir")) Log("  exported to " + r["export_dir"]);
            if (r.ContainsKey("imported")) Log("  imported: " + string.Join(", ", ((object[])r["imported"]).Select(o => o.ToString())));
            if (r.ContainsKey("pulled")) Log("  pulled: " + string.Join(", ", ((object[])r["pulled"]).Select(o => o.ToString())));
            if (r.ContainsKey("loaded"))
            {
                saveLoaded = (bool)r["loaded"];
                if (!saveLoaded)
                {
                    seState.Set(Theme.T.Dim, "No save loaded", "pull from the emulator or import a file");
                    seDetail.Text = "Nothing loaded yet.";
                }
                else
                {
                    var s = (Dictionary<string, object>)r["summary"]; saveSummary = s;
                    var gold = (Dictionary<string, object>)s["gold"]; var rs = (Dictionary<string, object>)s["rdollars"];
                    var ms = (Dictionary<string, object>)s["mdollars"];
                    int changes = ((object[])r["changes"]).Length;
                    seState.Set(changes > 0 ? Theme.T.Warn : Theme.T.Ok, "Loaded", Convert.ToString(r["source"]) +
                                (changes > 0 ? " · " + changes + " unsaved-to-device edit" + (changes == 1 ? "" : "s") : ""));
                    seDetail.Text = "Player level " + L(s, "driver_level") + " · XP " + L(s, "driver_xp").ToString("N0") +
                                    (s.ContainsKey("next_level_xp") ? " / " + L(s, "next_level_xp").ToString("N0") : "") +
                                    " · Fame Points " + L(s, "fame").ToString("N0") + " · Gold " + L(gold, "Balance").ToString("N0") +
                                    " · R$ " + L(rs, "Balance").ToString("N0") + " · M$ " + L(ms, "Balance").ToString("N0") +
                                    (s.ContainsKey("drive_points") ? " · Drive points " + L(s, "drive_points") + "/" + L(s, "drive_points_max") : "") +
                                    "\nFiles: " + string.Join(", ", ((object[])r["files"]).Select(o => o.ToString()));
                    SetNum(numLevel, L(s, "driver_level")); SetNum(numXp, L(s, "driver_xp"));
                    SetNum(numFame, L(s, "fame")); SetNum(numSeGold, L(gold, "Balance")); SetNum(numSeRs, L(rs, "Balance"));
                    SetNum(numSeMs, L(ms, "Balance")); SetNum(numDrive, L(s, "drive_points"));
                }
                seDetail.Parent.PerformLayout(); seDetail.Parent.Invalidate();
                pages["se"].PerformLayout();
            }
        }

        static void SetNum(NumericUpDown n, long v) { n.Value = Math.Max(n.Minimum, Math.Min(n.Maximum, v)); }

        void ImportSaveFile()
        {
            using (var d = new OpenFileDialog
            {
                Title = "Import an RR3 save", CheckFileExists = true,
                Filter = "RR3 saves (*.dat;*.bak;*.tar)|*.dat;*.bak;*.tar|All files (*.*)|*.*"
            })
            {
                if (d.ShowDialog(this) == DialogResult.OK) SaveTool("import " + Q(d.FileName), "Import save", false, delegate { LoadSaveFields(); });
            }
        }

        void ImportSaveFolder()
        {
            using (var d = new FolderBrowserDialog { Description = "Folder that holds the save (character.2.dat, or a doc folder)" })
            {
                if (d.ShowDialog(this) == DialogResult.OK) SaveTool("import " + Q(d.SelectedPath), "Import save folder", false, delegate { LoadSaveFields(); });
            }
        }

        void SaveQuickEdits()
        {
            if (!saveLoaded || saveSummary == null) { MessageBox.Show(this, "Load a save first (Pull from emulator or Import).", "Save editor"); return; }
            var s = saveSummary;
            var edits = new List<string>(); var parts = new List<string>();
            Action<string, string, NumericUpDown, long> add = (key, label, n, old) =>
            {
                if ((long)n.Value != old) { edits.Add(key + "=" + (long)n.Value); parts.Add(label + " " + old.ToString("N0") + " -> " + ((long)n.Value).ToString("N0")); }
            };
            bool levelChanged = (long)numLevel.Value != L(s, "driver_level") || (long)numXp.Value != L(s, "driver_xp");
            if (levelChanged)
            {
                int lv = (int)numLevel.Value; long xp = (long)numXp.Value;
                if (xp < LevelStart(lv) || xp >= LevelStart(lv + 1))
                {
                    MessageBox.Show(this, "Level " + lv + " needs XP from " + LevelStart(lv).ToString("N0") + " to " +
                                    (LevelStart(lv + 1) - 1).ToString("N0") + ".", "Save editor");
                    return;
                }
                edits.Add("level=" + lv); edits.Add("xp=" + xp);
                parts.Add("Player level " + L(s, "driver_level") + " (XP " + L(s, "driver_xp").ToString("N0") + ") -> " + lv +
                          " (XP " + xp.ToString("N0") + ")");
            }
            add("fame", "Fame Points", numFame, L(s, "fame"));
            add("gold", "Gold", numSeGold, L((Dictionary<string, object>)s["gold"], "Balance"));
            add("rdollars", "R$", numSeRs, L((Dictionary<string, object>)s["rdollars"], "Balance"));
            add("mdollars", "M$", numSeMs, L((Dictionary<string, object>)s["mdollars"], "Balance"));
            if (s.ContainsKey("drive_points")) add("drive_points", "Drive points", numDrive, L(s, "drive_points"));
            if (edits.Count == 0) { MessageBox.Show(this, "Nothing changed.", "Save editor"); return; }
            if (Ask("Change the work copy?\n\n" + string.Join("\n", parts)))
                SaveTool("set " + string.Join(" ", edits), "Save edits");
        }

        void PushSave()
        {
            if (!saveLoaded) { MessageBox.Show(this, "Load a save first.", "Save editor"); return; }
            if (Ask("Push the edited save to the emulator?\n\nThe game is stopped, its current saves are backed up to " +
                    "backups\\save_editor, then the edited files replace them."))
                SaveTool("push", "Push save to emulator");
        }

        void ExportSave()
        {
            if (!saveLoaded) { MessageBox.Show(this, "Load a save first.", "Save editor"); return; }
            using (var d = new FolderBrowserDialog { Description = "Empty folder to export the edited save files into" })
            {
                if (d.ShowDialog(this) == DialogResult.OK) SaveTool("export " + Q(d.SelectedPath), "Export save");
            }
        }

        void LoadSaveFields()
        {
            if (!saveLoaded) return;
            string filter = txtFieldFilter.Text.Trim();
            SaveTool("fields " + Q(filter), "Search values", true, r =>
            {
                lvFields.BeginUpdate();
                lvFields.Items.Clear();
                foreach (Dictionary<string, object> row in (object[])r["fields"])
                {
                    bool prot = (bool)row["protected"];
                    bool editable = row.ContainsKey("editable") && (bool)row["editable"];
                    string val = row.ContainsKey("value") && row["value"] != null ? Convert.ToString(row["value"], System.Globalization.CultureInfo.InvariantCulture) : "?";
                    var it = new ListViewItem(Convert.ToString(row["name"]));
                    it.SubItems.Add(val);
                    it.SubItems.Add((prot ? "protected " : "") + Convert.ToString(row["kind"]) + (editable ? "" : " (read-only)"));
                    it.SubItems.Add(Convert.ToString(row["table"]));
                    it.SubItems.Add(Convert.ToString(row["addr"]));
                    it.Tag = row;
                    if (!editable) it.ForeColor = Theme.T.Mut;
                    lvFields.Items.Add(it);
                }
                lvFields.EndUpdate();
                seFieldsCard.SetNote(Convert.ToInt64(r["count"]) + " values" + (filter.Length > 0 ? " matching \"" + filter + "\"" : ""));
            });
        }

        void EditSelectedField()
        {
            if (lvFields.SelectedItems.Count == 0) return;
            var row = (Dictionary<string, object>)lvFields.SelectedItems[0].Tag;
            string name = Convert.ToString(row["name"]);
            if (!(row.ContainsKey("editable") && (bool)row["editable"]))
            {
                MessageBox.Show(this, name + " is read-only here" + (row.ContainsKey("note") ? " (" + row["note"] + ")" : "") + ".", "Save editor");
                return;
            }
            string kind = Convert.ToString(row["kind"]);
            string cur = Convert.ToString(row["value"], System.Globalization.CultureInfo.InvariantCulture);
            string hint = kind == "bool" ? "true or false" : kind == "float" ? "a number (e.g. 0.5)" : "a whole number";
            string v = Prompt("Change value", name + "\n\nNew value (" + hint + "):", cur);
            if (v == null || v.Trim() == cur) return;
            SaveTool("set-field " + Q(Convert.ToString(row["addr"]) + "=" + v.Trim()), "Change " + name, false, delegate { LoadSaveFields(); });
        }

        string Prompt(string title, string text, string value)
        {
            using (var f = new Form
            {
                Text = title, FormBorderStyle = FormBorderStyle.FixedDialog, StartPosition = FormStartPosition.CenterParent,
                MinimizeBox = false, MaximizeBox = false, ShowInTaskbar = false, Font = Ui.Body,
                ClientSize = new Size(Ui.P(440), Ui.P(170)), BackColor = Theme.T.Card, ForeColor = Theme.T.Ink
            })
            {
                var l = new Label { Text = text, Location = new Point(Ui.P(14), Ui.P(12)), Size = new Size(Ui.P(412), Ui.P(70)) };
                var t = new TextBox { Text = value, Location = new Point(Ui.P(14), Ui.P(88)), Width = Ui.P(412),
                                      BorderStyle = BorderStyle.FixedSingle, BackColor = Theme.T.Input, ForeColor = Theme.T.Ink };
                var ok = new Button { Text = "OK", DialogResult = DialogResult.OK, Location = new Point(Ui.P(246), Ui.P(126)), Size = new Size(Ui.P(86), Ui.P(30)) };
                var cancel = new Button { Text = "Cancel", DialogResult = DialogResult.Cancel, Location = new Point(Ui.P(340), Ui.P(126)), Size = new Size(Ui.P(86), Ui.P(30)) };
                f.Controls.AddRange(new Control[] { l, t, ok, cancel });
                f.AcceptButton = ok; f.CancelButton = cancel;
                return f.ShowDialog(this) == DialogResult.OK ? t.Text : null;
            }
        }

        // ------------------------------------------------------------------ weekly time trials
        // services\local_service\wtt_publish.py does the work (JSON per command); this page picks series, weeks and
        // cars. Games pick a published schedule up through the asset updates sync (NW-104) on their next start.
        const string WttTool = @"services\local_service\wtt_publish.py";
        readonly ThemedList lvWttWeeks = new ThemedList(), lvWttCat = new ThemedList();
        readonly TextBox txtWttFilter = new TextBox();
        readonly DateTimePicker dtWttStart = new DateTimePicker();
        readonly NumericUpDown numWttDays = new NumericUpDown(), numWttFill = new NumericUpDown();
        readonly ThemedCombo cboWttCar = new ThemedCombo();
        StateLine wttState; Hint wttDetail; Card wttWeeksCard, wttCatCard;
        bool wttLoaded, wttAutoSync;
        readonly Toggle chkWttShuffle = new Toggle("Shuffle", true, Ui.P(32)), chkWttAuto = new Toggle("Top up automatically", false, Ui.P(32));
        List<Dictionary<string, object>> wttWeeks = new List<Dictionary<string, object>>(), wttCatalogue = new List<Dictionary<string, object>>();

        sealed class CarItem { public int Id; public string Name; public override string ToString() { return Id == 0 ? Name : Name + "  (#" + Id + ")"; } }

        Page TimeTrialPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Time trials", "Weekly Time Trials from the game's own series · games load a new schedule on their next start"));

            var st = new Card("Schedule source", "runtime\\wtt");
            wttState = st.Add(new StateLine());
            wttDetail = st.Add(new Hint("Not loaded yet."));
            var f = st.Add(Flow());
            Btn(f, "Import from emulator", G.Down, BtnKind.Normal, delegate { WttRun("import-base --from-device", "Import events.dat from emulator", r => WttRefresh(false)); });
            Btn(f, "Import from folder...", G.OpenFolder, BtnKind.Normal, delegate
            {
                using (var d = new FolderBrowserDialog { Description = "The game's files folder (or the folder that holds events.dat.nct)" })
                    if (d.ShowDialog(this) == DialogResult.OK) WttRun("import-base --from-folder " + Q(d.SelectedPath), "Import events.dat", r => WttRefresh(false));
            });
            Btn(f, "Publish", G.Send, BtnKind.Go, delegate
            {
                if (Ask2("Publish the schedule?\n\nEvery game that syncs with this server downloads the new schedule on its next " +
                        "start (about 14 MB; a game may need two or three starts to finish the download).", "Time trials"))
                    WttRun("publish", "Publish time trials", r => WttRefresh(false));
            });
            Btn(f, "Stop publishing", G.Stop, BtnKind.Normal, delegate { WttRun("unpublish", "Stop publishing time trials", r => WttRefresh(false)); });
            st.Add(new Hint("The schedule is built from your own events.dat (imported once). Publishing gives the listed series new " +
                            "dates; games that already downloaded a schedule keep it until a new one is published."));

            var fill = new Card("Fill weeks", null);
            var ff = fill.Add(Flow());
            numWttFill.Minimum = 1; numWttFill.Maximum = 200; numWttFill.Value = 12; numWttFill.Font = Ui.Body; numWttFill.BorderStyle = BorderStyle.FixedSingle;
            var fb = new FieldBox("Weeks from this Tuesday", numWttFill, Ui.P(150));
            ff.Controls.Add(fb);
            var fillBtn = Btn(ff, "Auto-fill", G.Restart, BtnKind.Normal, delegate
            {
                bool shuffle = chkWttShuffle.Checked;
                if (Ask2("Replace the schedule with " + numWttFill.Value + " back-to-back weeks (" +
                         (shuffle ? "random series" : "newest series first") + ")?", "Time trials"))
                    WttRun("rotate --weeks " + (int)numWttFill.Value + (shuffle ? " --shuffle" : ""), "Auto-fill time trials", r => WttRefresh(false));
            });
            fillBtn.Margin = new Padding(0, Math.Max(0, fb.Height - fillBtn.Height), Ui.P(8), Ui.P(8));
            var tf2 = fill.Add(Flow());
            chkWttShuffle.Margin = new Padding(0, 0, Ui.P(18), Ui.P(4));
            tf2.Controls.Add(chkWttShuffle);
            chkWttAuto.Margin = new Padding(0, 0, Ui.P(18), Ui.P(4));
            tf2.Controls.Add(chkWttAuto);
            chkWttAuto.CheckedChanged += delegate
            {
                if (wttAutoSync) return;
                WttRun("auto-config --enabled " + (chkWttAuto.Checked ? 1 : 0),
                       chkWttAuto.Checked ? "Turn on automatic time trials" : "Turn off automatic time trials", r => WttRefresh(true));
            };
            tips.SetToolTip(chkWttAuto, "The server adds 12 random weeks and publishes whenever fewer than 4 upcoming weeks are left");
            fill.Add(new Hint("Shuffle picks random series (each once before any repeats). Top up automatically: the server " +
                              "checks every 6 hours and, when fewer than 4 upcoming weeks are left, adds 12 random weeks and " +
                              "publishes. Weeks already published never change."));
            p.AddRow(false, 7, st, 5, fill);

            wttWeeksCard = new Card("Schedule", "");
            var wf = wttWeeksCard.Add(Flow());
            Btn(wf, "Remove selected", G.Delete, BtnKind.Chip, delegate { WttRemoveSelected(); }).Margin = new Padding(0, 0, Ui.P(6), Ui.P(8));
            Btn(wf, "Clear", G.Clear, BtnKind.Chip, delegate { if (Ask2("Remove every week from the schedule?", "Time trials")) WttSave(new List<Dictionary<string, object>>(), "Clear schedule"); });
            foreach (var c in new[] { "Week", "Ends", "State", "Series", "Car", "Tracks" })
                lvWttWeeks.Columns.Add(c, c == "Tracks" ? Ui.P(340) : c == "Car" ? Ui.P(220) : c == "Series" ? Ui.P(70) : Ui.P(110));
            lvWttWeeks.Height = Ui.P(26) * 7 + Ui.P(14);
            wttWeeksCard.Add(lvWttWeeks);
            p.AddRow(false, 12, wttWeeksCard);

            wttCatCard = new Card("Weekly time trials", "pick one, then Add to schedule");
            var cf = wttCatCard.Add(Flow());
            txtWttFilter.BorderStyle = BorderStyle.FixedSingle; txtWttFilter.Font = Ui.Body;
            txtWttFilter.TextChanged += delegate { WttFillCatalogue(); };
            cf.Controls.Add(new FieldBox("Search car or track", txtWttFilter, Ui.P(220)));
            dtWttStart.Format = DateTimePickerFormat.Short; dtWttStart.Font = Ui.Body; dtWttStart.Width = Ui.P(130);
            cf.Controls.Add(new FieldBox("Week starts (UTC)", dtWttStart, Ui.P(130)));
            numWttDays.Minimum = 1; numWttDays.Maximum = 31; numWttDays.Value = 7; numWttDays.Font = Ui.Body; numWttDays.BorderStyle = BorderStyle.FixedSingle;
            cf.Controls.Add(new FieldBox("Days", numWttDays, Ui.P(70)));
            cboWttCar.Width = Ui.P(260);
            var carBox = new FieldBox("Car (optional override)", cboWttCar, Ui.P(260));
            cf.Controls.Add(carBox);
            var add = Btn(cf, "Add to schedule", G.Check, BtnKind.Primary, delegate { WttAddSelected(); });
            add.Margin = new Padding(0, Math.Max(0, carBox.Height - add.Height), Ui.P(8), Ui.P(8));
            foreach (var c in new[] { "Series", "Car", "Tracks", "Stages", "EA ran it" })
                lvWttCat.Columns.Add(c, c == "Tracks" ? Ui.P(420) : c == "Car" ? Ui.P(230) : c == "EA ran it" ? Ui.P(110) : Ui.P(70));
            lvWttCat.DoubleClick += delegate { WttAddSelected(); };
            wttCatCard.Add(lvWttCat); wttCatCard.FillRow = lvWttCat; wttCatCard.FillMin = Ui.P(170);
            wttCatCard.Add(new Hint("Each weekly time trial is one car on a set of tracks (its stages). The car override swaps the car " +
                                    "in every stage; the tracks stay as EA set them. A series can be used once in a schedule."));
            p.AddRow(true, 12, wttCatCard);
            dtWttStart.Value = WttThisTuesday();
            return p;
        }

        bool Ask2(string text, string title)
        {
            return MessageBox.Show(this, text, title, MessageBoxButtons.YesNo, MessageBoxIcon.Question) == DialogResult.Yes;
        }

        static DateTime WttThisTuesday()
        {
            var t = DateTime.UtcNow.Date;
            return t.AddDays(-(((int)t.DayOfWeek - (int)DayOfWeek.Tuesday + 7) % 7));
        }

        static string UnixDate(long s) { return s <= 0 ? "" : new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddSeconds(s).ToString("yyyy-MM-dd"); }

        void WttRun(string args, string title, Action<Dictionary<string, object>> then, bool quiet = false)
        {
            RunJsonTool(WttTool, args, title, quiet, then);
        }

        void WttRefresh(bool quiet)
        {
            WttRun("status", "Time trial status", r =>
            {
                bool hasBase = r.ContainsKey("base") && (bool)r["base"];
                var ac = r.ContainsKey("auto_config") ? r["auto_config"] as Dictionary<string, object> : null;
                wttAutoSync = true;
                chkWttAuto.Checked = ac != null && ac.ContainsKey("enabled") && (bool)ac["enabled"];
                wttAutoSync = false;
                var pub = r.ContainsKey("published") ? r["published"] as Dictionary<string, object> : null;
                wttWeeks = r.ContainsKey("weeks") ? ((object[])r["weeks"]).Cast<Dictionary<string, object>>().ToList() : new List<Dictionary<string, object>>();
                if (!hasBase) { wttState.Set(Theme.T.Dim, "No events.dat yet", "import it from the emulator or a folder"); wttDetail.Text = "Nothing imported."; }
                else if (pub == null) { wttState.Set(Theme.T.Warn, "Not published", wttWeeks.Count + " week(s) in the schedule"); wttDetail.Text = "Games keep their current schedule until you publish."; }
                else
                {
                    wttState.Set(Theme.T.Ok, "Published", "version " + Convert.ToString(pub["version"]) + " · " + L(pub, "weeks") + " week(s)");
                    wttDetail.Text = "List " + Convert.ToString(pub["md5"]) + ". Games download it on their next start.";
                }
                wttDetail.Parent.PerformLayout(); wttDetail.Parent.Invalidate();
                WttFillWeeks();
                if (hasBase && wttCatalogue.Count == 0)
                    WttRun("catalogue", "Load time trial catalogue", c =>
                    {
                        wttCatalogue = ((object[])c["series"]).Cast<Dictionary<string, object>>().ToList();
                        WttFillCatalogue(); WttFillCars();
                    }, true);
                pages["wt"].PerformLayout();
            }, quiet);
        }

        void WttFillWeeks()
        {
            lvWttWeeks.BeginUpdate(); lvWttWeeks.Items.Clear();
            foreach (var w in wttWeeks)
            {
                var it = new ListViewItem(UnixDate(L(w, "start")));
                it.SubItems.Add(UnixDate(L(w, "end")));
                it.SubItems.Add(Convert.ToString(w["state"]));
                it.SubItems.Add(Convert.ToString(w["series"]));
                string car = w.ContainsKey("car") && w["car"] != null && L(w, "car") > 0 ? WttCarName((int)L(w, "car")) + " (override)"
                    : string.Join(", ", ((object[])w["cars"]).Select(o => o.ToString()));
                it.SubItems.Add(car);
                it.SubItems.Add(string.Join(", ", ((object[])w["tracks"]).Select(o => o.ToString())));
                it.Tag = w;
                if (Convert.ToString(w["state"]) == "past") it.ForeColor = Theme.T.Mut;
                lvWttWeeks.Items.Add(it);
            }
            lvWttWeeks.EndUpdate();
            wttWeeksCard.SetNote(wttWeeks.Count + " week(s)");
        }

        void WttFillCatalogue()
        {
            string q = txtWttFilter.Text.Trim().ToLowerInvariant();
            var used = new HashSet<long>(wttWeeks.Select(w => L(w, "series")));
            lvWttCat.BeginUpdate(); lvWttCat.Items.Clear();
            foreach (var c in wttCatalogue)
            {
                string cars = string.Join(", ", ((object[])c["cars"]).Cast<Dictionary<string, object>>().Select(x => Convert.ToString(x["name"])));
                string tracks = string.Join(", ", ((object[])c["tracks"]).Select(o => o.ToString()));
                if (q.Length > 0 && (cars + " " + tracks + " " + c["series"]).ToLowerInvariant().IndexOf(q, StringComparison.Ordinal) < 0) continue;
                var it = new ListViewItem(Convert.ToString(c["series"]));
                it.SubItems.Add(cars.Length > 0 ? cars : "(unknown)");
                it.SubItems.Add(tracks);
                it.SubItems.Add(L(c, "tiers").ToString());
                it.SubItems.Add(UnixDate(L(c, "original_start")));
                it.Tag = c;
                if (used.Contains(L(c, "series"))) it.ForeColor = Theme.T.Mut;
                lvWttCat.Items.Add(it);
            }
            lvWttCat.EndUpdate();
            wttCatCard.SetNote(lvWttCat.Items.Count + " of " + wttCatalogue.Count + " shown");
        }

        void WttFillCars()
        {
            cboWttCar.BeginUpdate(); cboWttCar.Items.Clear();
            cboWttCar.Items.Add(new CarItem { Id = 0, Name = "(the series' own car)" });
            try
            {
                var doc = (Dictionary<string, object>)new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.DeserializeObject(File.ReadAllText(CarsPath));
                foreach (Dictionary<string, object> c in (object[])doc["cars"])
                    cboWttCar.Items.Add(new CarItem { Id = Convert.ToInt32(c["id"]), Name = Convert.ToString(c["name"]) });
            }
            catch { }
            cboWttCar.SelectedIndex = 0;
            cboWttCar.EndUpdate();
        }

        string WttCarName(int id)
        {
            foreach (var o in cboWttCar.Items) if (((CarItem)o).Id == id) return ((CarItem)o).Name;
            return "car #" + id;
        }

        static Dictionary<string, object> WttWeek(long series, long start, long days, long car)
        {
            var d = new Dictionary<string, object> { { "series", series }, { "start", start }, { "days", days } };
            if (car > 0) d["car"] = car;
            return d;
        }

        List<Dictionary<string, object>> WttCurrent()
        {
            return wttWeeks.Select(w => WttWeek(L(w, "series"), L(w, "start"), w.ContainsKey("days") ? L(w, "days") : 7,
                                                 w.ContainsKey("car") && w["car"] != null ? L(w, "car") : 0)).ToList();
        }

        void WttAddSelected()
        {
            if (lvWttCat.SelectedItems.Count == 0) { MessageBox.Show(this, "Select a time trial in the list first.", "Time trials"); return; }
            var c = (Dictionary<string, object>)lvWttCat.SelectedItems[0].Tag;
            long series = L(c, "series");
            var weeks = WttCurrent();
            if (weeks.Any(w => L(w, "series") == series)) { MessageBox.Show(this, "Series " + series + " is already in the schedule.", "Time trials"); return; }
            long start = (long)(DateTime.SpecifyKind(dtWttStart.Value.Date, DateTimeKind.Utc) - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
            var car = cboWttCar.SelectedItem as CarItem;
            weeks.Add(WttWeek(series, start, (long)numWttDays.Value, car == null ? 0 : car.Id));
            WttSave(weeks, "Add time trial " + series);
            dtWttStart.Value = dtWttStart.Value.AddDays((double)numWttDays.Value);     // next free week, ready for the next pick
        }

        void WttRemoveSelected()
        {
            if (lvWttWeeks.SelectedItems.Count == 0) return;
            var drop = new HashSet<long>(lvWttWeeks.SelectedItems.Cast<ListViewItem>().Select(i => L((Dictionary<string, object>)i.Tag, "series")));
            WttSave(WttCurrent().Where(w => !drop.Contains(L(w, "series"))).ToList(), "Remove time trial week");
        }

        void WttSave(List<Dictionary<string, object>> weeks, string title)
        {
            string file = Path.Combine(root, @"runtime\wtt\schedule_edit.json");
            Directory.CreateDirectory(Path.GetDirectoryName(file));
            File.WriteAllText(file, new JavaScriptSerializer().Serialize(weeks));
            WttRun("set-schedule " + Q(file), title, r => { WttRefresh(true); WttFillCatalogue(); });
        }

        static void AddField(FlowLayoutPanel f, string label, NumericUpDown n, int max)
        {
            n.Maximum = max; n.Minimum = 0; n.ThousandsSeparator = true; n.Font = Ui.Body; n.BorderStyle = BorderStyle.FixedSingle;
            n.Increment = max >= 100000000 ? 10000 : 10;
            f.Controls.Add(new FieldBox(label, n, Ui.P(max >= 100000000 ? 118 : 92)));
        }

        // ================================================================== run 53: Store & sales, Store grants,
        // Players & leaderboards, Server settings. Data comes from the sync service's read-only admin views
        // (127.0.0.1:8781/retr0/admin/sales|times|players|server_variables) and from files in runtime\sync_data.
        // Nothing here contacts anything but this PC; no salt, token or device id is ever shown.
        const string AdminBase = "http://127.0.0.1:8781/retr0/admin/";
        static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
        string SyncData(string name) { return Path.Combine(root, "runtime", "sync_data", name); }

        // GET an admin view on a worker thread; done runs on the UI thread with the parsed JSON (or null and an error).
        void AdminGet(string view, Action<object, string> done)
        {
            ThreadPool.QueueUserWorkItem(delegate
            {
                object data = null; string err = null;
                try { using (var wc = new WebClient { Encoding = Encoding.UTF8 }) data = Json.DeserializeObject(wc.DownloadString(AdminBase + view)); }
                catch (WebException e) { err = e.Response == null ? "the sync service is not running (start the server With sync)" : e.Message; }
                catch (Exception e) { err = e.Message; }
                try { BeginInvoke((Action)delegate { done(data, err); }); } catch { }
            });
        }

        static object ReadJsonFile(string path)
        {
            try
            {
                if (!File.Exists(path)) return null;
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var sr = new StreamReader(fs, Encoding.UTF8)) return Json.DeserializeObject(sr.ReadToEnd());
            }
            catch { return null; }
        }

        static Dictionary<string, object> D(object o) { return o as Dictionary<string, object> ?? new Dictionary<string, object>(); }
        static IEnumerable<object> A(object o) { var e = o as IEnumerable; return e == null || o is string ? new object[0] : e.Cast<object>(); }
        static long N(Dictionary<string, object> d, string k) { try { return Convert.ToInt64(Get(d, k, 0)); } catch { return 0; } }
        static string S(Dictionary<string, object> d, string k) { return Convert.ToString(Get(d, k, "")); }
        static string Money(long v) { return v == 0 ? "" : v.ToString("N0"); }
        static string RaceTime(long ms) { return ms <= 0 ? "" : (ms / 60000) + ":" + ((ms / 1000) % 60).ToString("00") + "." + (ms % 1000).ToString("000"); }

        // Clickable column headers sort the list (numbers by value; a sub-item's Tag, when set, is the sort key).
        sealed class RowSorter : IComparer
        {
            readonly int col; readonly bool asc;
            public RowSorter(int col, bool asc) { this.col = col; this.asc = asc; }
            static object Key(ListViewItem it, int c)
            {
                if (c >= it.SubItems.Count) return "";
                var si = it.SubItems[c];
                if (si.Tag is IComparable) return si.Tag;
                double d;
                string t = si.Text.Replace(",", "").Trim();
                if (t.Length > 0 && double.TryParse(t, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out d)) return d;
                return si.Text;
            }
            public int Compare(object x, object y)
            {
                object a = Key((ListViewItem)x, col), b = Key((ListViewItem)y, col);
                int r = a.GetType() == b.GetType() ? ((IComparable)a).CompareTo(b)
                      : a is string ? 1 : b is string ? -1 : Convert.ToDouble(a).CompareTo(Convert.ToDouble(b));
                return asc ? r : -r;
            }
        }

        static void Sortable(ThemedList lv)
        {
            lv.HeaderStyle = ColumnHeaderStyle.Clickable;
            int last = -1; bool asc = true;
            lv.ColumnClick += (s, e) =>
            {
                asc = e.Column == last ? !asc : true; last = e.Column;
                lv.ListViewItemSorter = new RowSorter(e.Column, asc);
                lv.Sort();
            };
        }

        static ListViewItem Row(params string[] cells)
        {
            var it = new ListViewItem(cells.Length > 0 ? cells[0] ?? "" : "");
            for (int i = 1; i < cells.Length; i++) it.SubItems.Add(cells[i] ?? "");
            return it;
        }

        static TextBox SearchBox()
        {
            return new TextBox { BorderStyle = BorderStyle.FixedSingle, Font = Ui.Body };
        }

        // ------------------------------------------------------------------ car names (runtime\sync_data\cars.json)
        Dictionary<long, string> carNames;
        DateTime carNamesStamp;
        string CarName(long id)
        {
            try
            {
                string path = SyncData("cars.json");
                var stamp = File.Exists(path) ? File.GetLastWriteTimeUtc(path) : DateTime.MinValue;
                if (carNames == null || stamp != carNamesStamp)
                {
                    carNamesStamp = stamp;
                    carNames = new Dictionary<long, string>();
                    foreach (var c in A(Get(D(ReadJsonFile(path)), "cars", null)))
                    {
                        var cd = D(c);
                        carNames[N(cd, "id")] = S(cd, "name");
                    }
                }
            }
            catch { if (carNames == null) carNames = new Dictionary<long, string>(); }
            string n;
            return carNames.TryGetValue(id, out n) && n.Length > 0 ? n : "car #" + id;
        }

        // ------------------------------------------------------------------ store & sales
        StateLine salesState; Hint salesDetail, recSalesHint; Card salesCard, packsCard;
        readonly ThemedList lvSales = new ThemedList(), lvPacks = new ThemedList();
        readonly NumericUpDown numStoreSales = new NumericUpDown();
        readonly TextBox txtPackSearch = SearchBox();
        readonly ThemedCombo cboPackKind = new ThemedCombo();
        sealed class PackRow { public long Id, Rs, Gold, Ms; public string Name, Cars, Kind; }
        List<PackRow> allPacks = new List<PackRow>();
        Dictionary<string, object> lastSales;

        Page StorePage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Store & sales", "Weekly pack sales from the sync service · runtime\\sync_data\\packs.json, recpacks.json, sales.json"));

            salesCard = new Card("This week's sales", "");
            salesState = salesCard.Add(new StateLine());
            salesDetail = salesCard.Add(new Hint("Not loaded yet."));
            var f = salesCard.Add(Flow());
            Btn(f, "Refresh", G.Restart, BtnKind.Normal, delegate { LoadSales(); });
            Btn(f, "Reset to rotation", G.Undo, BtnKind.Normal, delegate { ResetSales(); });
            Btn(f, "Open sales.json", G.OpenFile, BtnKind.Normal, delegate
            {
                if (File.Exists(SyncData("sales.json"))) OpenForEdit(SyncData("sales.json"));
                else Feed("No sales.json - the weekly rotation is used", FeedKind.Info);
            });
            // How many pack sales the game gets each week (RETR0_PACK_SALES in config\panel.json, same as Server settings).
            var cf = salesCard.Add(Flow());
            numStoreSales.Minimum = 0; numStoreSales.Maximum = 40; numStoreSales.Font = Ui.Body; numStoreSales.BorderStyle = BorderStyle.FixedSingle;
            string cur; numStoreSales.Value = PanelEnv().TryGetValue("RETR0_PACK_SALES", out cur) ? Math.Min(40, int.Parse(cur)) : 40;
            var nb = new FieldBox("Pack sales per week (0-40)", numStoreSales, Ui.P(190));
            cf.Controls.Add(nb);
            var apply = Btn(cf, "Apply and restart server", G.Restart, BtnKind.Primary, delegate
            {
                numPackSales.Value = numStoreSales.Value;
                if (SavePanelEnv()) ServerCommand("restart" + SyncArg(), "Restart server (" + numStoreSales.Value + " pack sales)");
            });
            apply.Margin = new Padding(0, Math.Max(0, nb.Height - apply.Height), Ui.P(8), Ui.P(8));
            salesCard.Add(new Hint("Fewer sales make the game's store load faster. A new random set is picked every Monday 00:00 UTC; " +
                                   "games see the change on their next start."));
            foreach (var c in new[] { "Slot", "Pack", "R$", "Gold", "M$", "Name", "Cars" })
                lvSales.Columns.Add(c, c == "Cars" ? Ui.P(200) : c == "Name" ? Ui.P(260) : c == "Slot" || c == "Pack" ? Ui.P(60) : Ui.P(85),
                                    c == "Slot" || c == "Pack" || c == "R$" || c == "Gold" || c == "M$" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            lvSales.Height = Ui.P(26) * 8 + Ui.P(14);
            Sortable(lvSales);
            salesCard.Add(lvSales);

            var rec = new Card("Rec pack sales", "experimental");
            recSalesHint = rec.Add(new Hint("Not loaded yet."));
            rec.Add(new Hint("Rec (VIP) pack sales use the 33 adhoc store slots (10571-10603). They are off by default because " +
                             "the game's store did not show them in testing; the game's own Recommended Packs still offer rec packs " +
                             "(free with the RETR0 client). To try them: pin rec packs below, or set RETR0_REC_SALES on Server settings."));
            p.AddRow(false, 8, salesCard, 4, rec);

            packsCard = new Card("Pack browser", "select packs, then Pin");
            var pf = packsCard.Add(Flow());
            txtPackSearch.TextChanged += delegate { FillPacks(); };
            pf.Controls.Add(new FieldBox("Search name, car or id", txtPackSearch, Ui.P(240)));
            cboPackKind.Width = Ui.P(160);
            foreach (var k in new[] { "All packs", "Store packs", "Rec packs" }) cboPackKind.Items.Add(k);
            cboPackKind.SelectedIndex = 1;
            cboPackKind.SelectedIndexChanged += delegate { FillPacks(); };
            var kb = new FieldBox("Kind", cboPackKind, Ui.P(160));
            pf.Controls.Add(kb);
            var pin = Btn(pf, "Pin to this week's sales", G.Check, BtnKind.Primary, delegate { PinPacks(true); });
            pin.Margin = new Padding(0, Math.Max(0, kb.Height - pin.Height), Ui.P(8), Ui.P(8));
            var unpin = Btn(pf, "Unpin", G.Delete, BtnKind.Normal, delegate { PinPacks(false); });
            unpin.Margin = new Padding(0, Math.Max(0, kb.Height - unpin.Height), Ui.P(8), Ui.P(8));
            foreach (var c in new[] { "Id", "Kind", "R$", "Gold", "M$", "Name", "Cars" })
                lvPacks.Columns.Add(c, c == "Cars" ? Ui.P(320) : c == "Name" ? Ui.P(360) : c == "Kind" ? Ui.P(110) : c == "Id" ? Ui.P(80) : Ui.P(90),
                                    c == "Id" || c == "R$" || c == "Gold" || c == "M$" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            lvPacks.MultiSelect = true;
            Sortable(lvPacks);
            packsCard.Add(lvPacks); packsCard.FillRow = lvPacks; packsCard.FillMin = Ui.P(200);
            packsCard.Add(new Hint("Pinned packs replace the weekly rotation (up to 40 store packs, 33 rec packs). The game reads the " +
                                   "sales on its next start; no server restart is needed. sales.json is written through a temporary " +
                                   "file and the previous one is kept as sales.json.bak."));
            p.AddRow(true, 12, packsCard);
            return p;
        }

        void LoadSales(bool withCatalogue = true)
        {
            if (withCatalogue) LoadPackCatalogue();
            AdminGet("sales", (data, err) =>
            {
                lvSales.BeginUpdate(); lvSales.Items.Clear();
                if (err != null)
                {
                    lastSales = null;
                    salesState.Set(Theme.T.Mut, "Unknown", "");
                    salesDetail.Text = "Could not read the sales plan: " + err + ".";
                    recSalesHint.Text = "";
                    lvSales.EndUpdate(); UpdateOverviewStore();
                    return;
                }
                var d = D(data); lastSales = d;
                var sales = A(Get(d, "sales", null)).ToList(); var recs = A(Get(d, "rec_sales", null)).ToList();
                foreach (var s in sales.Concat(recs))
                {
                    var sd = D(s); var pk = D(Get(sd, "pack", null));
                    var it = Row(N(sd, "slot").ToString(), N(pk, "id").ToString(),
                                 Money(N(pk, "rs")), Money(N(pk, "gold")), Money(N(pk, "ms")), S(pk, "name"),
                                 string.Join(", ", A(Get(pk, "car_names", null)).Select(x => Convert.ToString(x))));
                    lvSales.Items.Add(it);
                }
                lvSales.EndUpdate();
                bool pinned = S(d, "source") == "sales.json";
                salesState.Set(sales.Count > 0 ? Theme.T.Ok : Theme.T.Warn, sales.Count + " pack sales" + (recs.Count > 0 ? " + " + recs.Count + " rec" : ""),
                               "until " + UnixDate(N(d, "end")) + " UTC");
                salesCard.SetNote(pinned ? "pinned in sales.json" : "weekly rotation");
                salesDetail.Text = (pinned ? "These are the packs pinned in sales.json. Reset to rotation goes back to a new random selection every week (Monday 00:00 UTC)."
                                           : "A different set of car packs every week (Monday 00:00 UTC), picked from packs.json. Pin packs below to choose them yourself.") +
                                   (S(d, "pack_sales_limit").Length > 0 ? " RETR0_PACK_SALES=" + S(d, "pack_sales_limit") + " limits the count." : "");
                long perWeek = N(d, "rec_sales_per_week");
                recSalesHint.Text = recs.Count > 0 ? "On: " + recs.Count + " rec pack sales this week (" + (perWeek > 0 ? "RETR0_REC_SALES=" + perWeek : "pinned in sales.json") + ")."
                                                   : "Off - rec packs are still offered by the game's own Recommended Packs.";
                UpdateOverviewStore();
            });
        }

        void LoadPackCatalogue()
        {
            var rows = new List<PackRow>();
            foreach (var file in new[] { "packs.json", "recpacks.json" })
                foreach (var o in A(Get(D(ReadJsonFile(SyncData(file))), "packs", null)))
                {
                    var pd = D(o);
                    var cars = A(Get(pd, "cars", null)).Select(c => Convert.ToInt64(c)).ToList();
                    if (cars.Count == 0) continue;     // the sync service only offers packs with cars
                    rows.Add(new PackRow
                    {
                        Id = N(pd, "id"), Kind = file == "packs.json" ? "store" : "rec", Name = S(pd, "name"),
                        Cars = string.Join(", ", cars.Select(c => CarName(c))), Rs = N(pd, "a"), Gold = N(pd, "b"), Ms = N(pd, "c")
                    });
                }
            allPacks = rows;
            FillPacks();
        }

        void FillPacks()
        {
            string q = txtPackSearch.Text.Trim().ToLowerInvariant();
            int kind = cboPackKind.SelectedIndex;
            var pinned = PinnedIds();
            var shown = allPacks.Where(r => (kind == 0 || (kind == 1) == (r.Kind == "store")) &&
                                            (q.Length == 0 || r.Name.ToLowerInvariant().Contains(q) || r.Cars.ToLowerInvariant().Contains(q) || r.Id.ToString() == q))
                                .Take(3000).ToList();
            lvPacks.BeginUpdate(); lvPacks.Items.Clear();
            foreach (var r in shown)
            {
                var it = Row(r.Id.ToString(), r.Kind + (pinned.Contains(r.Id) ? " · pinned" : ""), Money(r.Rs), Money(r.Gold), Money(r.Ms), r.Name, r.Cars);
                it.Tag = r;
                lvPacks.Items.Add(it);
            }
            lvPacks.EndUpdate();
            packsCard.SetNote(allPacks.Count == 0 ? "packs.json not found - run pack_catalogue.py"
                                                  : shown.Count + " of " + allPacks.Count + " packs · " + pinned.Count + " pinned");
        }

        HashSet<long> PinnedIds()
        {
            var d = D(ReadJsonFile(SyncData("sales.json")));
            var ids = new HashSet<long>();
            foreach (var k in new[] { "packs", "rec_packs" })
                foreach (var o in A(Get(d, k, null))) { try { ids.Add(Convert.ToInt64(o)); } catch { } }
            return ids;
        }

        void PinPacks(bool pin)
        {
            var sel = lvPacks.SelectedItems.Cast<ListViewItem>().Select(i => (PackRow)i.Tag).ToList();
            if (sel.Count == 0) { Feed("Select packs in the list first", FeedKind.Info); return; }
            var d = D(ReadJsonFile(SyncData("sales.json")));
            var store = A(Get(d, "packs", null)).Select(o => Convert.ToInt64(o)).ToList();
            var rec = A(Get(d, "rec_packs", null)).Select(o => Convert.ToInt64(o)).ToList();
            foreach (var r in sel)
            {
                var list = r.Kind == "store" ? store : rec;
                if (pin && !list.Contains(r.Id)) list.Add(r.Id);
                if (!pin) list.Remove(r.Id);
            }
            if (store.Count > 40 || rec.Count > 33)
            {
                MessageBox.Show(this, "The store has 40 sale slots for store packs and 33 for rec packs.\n\nPinned now: " +
                                store.Count + " store packs, " + rec.Count + " rec packs. Unpin some first.", "Store & sales",
                                MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }
            if (pin && rec.Count > 0 && sel.Any(r => r.Kind == "rec") &&
                !Ask2("Rec pack sales are experimental: the game's store did not show them in testing.\n\nPin anyway?", "Store & sales")) return;
            d["packs"] = store; d["rec_packs"] = rec;
            if (store.Count == 0) d.Remove("packs");
            if (rec.Count == 0) d.Remove("rec_packs");
            if (d.Count == 0) { ResetSales(true); return; }
            if (WriteSalesJson(Json.Serialize(d)))
                Feed((pin ? "Pinned " : "Unpinned ") + sel.Count + " pack(s) · " + store.Count + " store, " + rec.Count + " rec pinned", FeedKind.Good);
            LoadSales();
        }

        bool WriteSalesJson(string json)
        {
            string path = SyncData("sales.json"), tmp = path + ".tmp";
            try
            {
                File.WriteAllText(tmp, json, new UTF8Encoding(false));
                if (File.Exists(path)) File.Replace(tmp, path, path + ".bak");
                else File.Move(tmp, path);
                Log("  wrote " + path);
                return true;
            }
            catch (Exception e) { Log("! could not write sales.json: " + e.Message); Feed("Could not write sales.json", FeedKind.Bad); return false; }
        }

        void ResetSales(bool quiet = false)
        {
            string path = SyncData("sales.json");
            if (!File.Exists(path)) { if (!quiet) Feed("No sales.json - the weekly rotation is already used", FeedKind.Info); LoadSales(); return; }
            if (!quiet && !Ask2("Remove sales.json and go back to the weekly rotation?\n\nA copy is kept as sales.json.bak.", "Store & sales")) return;
            try
            {
                if (File.Exists(path + ".bak")) File.Delete(path + ".bak");
                File.Move(path, path + ".bak");
                Feed("Sales reset to the weekly rotation (old file: sales.json.bak)", FeedKind.Good);
            }
            catch (Exception e) { Log("! " + e.Message); Feed("Could not reset sales", FeedKind.Bad); }
            LoadSales();
        }

        // ------------------------------------------------------------------ store grants (client build)
        readonly ThemedList lvApks = new ThemedList(), lvGrants = new ThemedList();
        readonly Dictionary<string, string> apkHashes = new Dictionary<string, string>();
        Card apkCard;

        // What the RETR0 client build changes in the store (STORE_PRESERVATION_GRANTS.md, SP-21 to SP-25).
        static readonly string[,] GrantNotes =
        {
            { "Currency packs", "SP-22", "R$, M$ and Gold packages in the M$ / R$ / Gold tabs are awarded free on the device; nothing reaches Google Play." },
            { "Sale packs", "SP-24", "The 40 weekly pack sales (store slots 10426-10614) are granted free like any other store product." },
            { "Rec packs", "SP-25", "Recommended Packs (VIP rec packs) are granted free; the card stays listed after the grant." },
            { "LAN client catalogue", "SP-25", "The LAN client lists 97 extra SKUs (currency, sale and adhoc slots) so the store can show them without Google Play." },
            { "Store available", "run 52", "64-bit only: lets purchases work on an emulator with no Google account. Removed from 32-bit builds (it emptied the currency tabs on the K1)." },
        };

        Page GrantsPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Store grants", "Store preservation grants in the RETR0 client APK · client.cmd · phone.cmd"));

            var dev = new Card("Which build is installed", "prints sha256 <hash> -> <file name>");
            var f = dev.Add(Flow());
            Btn(f, "Emulator client status", G.Info, BtnKind.Normal, delegate { RunScript("client.cmd", "status", "Client status (emulator)"); });
            Btn(f, "Phone / tablet status", G.Info, BtnKind.Normal, delegate
            {
                PhoneCommand("status", "Phone status");
            });
            Btn(f, "Open APK folder", G.OpenFolder, BtnKind.Normal, delegate { Explore(Path.Combine(root, "client", "apk")); });
            dev.Add(new Hint("Match the printed sha256 with the list below. One APK holds both the 64-bit (arm64) and 32-bit (armv7) " +
                             "game library; the device picks one (the emulator runs 64-bit, the K1 tablet 32-bit). " +
                             "The LAN client is for phones and tablets that play over Wi-Fi."));

            var notes = new Card("What the client build changes", "free, local only");
            foreach (var c in new[] { "Grant", "Ref", "What it does" })
                lvGrants.Columns.Add(c, c == "What it does" ? Ui.P(300) : c == "Grant" ? Ui.P(150) : Ui.P(60));
            for (int i = 0; i < GrantNotes.GetLength(0); i++)
            {
                var it = Row(GrantNotes[i, 0], GrantNotes[i, 1], GrantNotes[i, 2]);
                it.ToolTipText = GrantNotes[i, 2];
                lvGrants.Items.Add(it);
            }
            lvGrants.Height = Ui.P(26) * (GrantNotes.GetLength(0) + 1) + Ui.P(14);
            notes.Add(lvGrants);
            p.AddRow(false, 5, dev, 7, notes);

            apkCard = new Card("Client builds", "client\\apk");
            var af = apkCard.Add(Flow());
            Btn(af, "Refresh", G.Restart, BtnKind.Chip, delegate { LoadApks(); });
            foreach (var c in new[] { "File", "Build", "Size", "Modified", "sha256" })
                lvApks.Columns.Add(c, c == "File" ? Ui.P(330) : c == "Build" ? Ui.P(200) : c == "sha256" ? Ui.P(150) : Ui.P(110),
                                   c == "Size" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            Sortable(lvApks);
            apkCard.Add(lvApks); apkCard.FillRow = lvApks; apkCard.FillMin = Ui.P(180);
            apkCard.Add(new Hint("Install a build from Emulator & client (emulator) or Phone & tablet (USB device). _signed files are " +
                                 "the installable ones; the others are the unsigned outputs of the build."));
            p.AddRow(true, 12, apkCard);
            return p;
        }

        static string ApkBuild(string name)
        {
            string n = name.ToLowerInvariant();
            string b = n.Contains("lan_client") ? "RETR0 LAN client" : n.Contains("retr0_client") ? "RETR0 client"
                     : n.Contains("store_grant_test") ? "store grant test" : n.Contains("original") ? "original (unchanged)" : "other";
            if (n.Contains("diag")) b += ", diagnostic";
            if (n.Contains("k1_")) b += ", K1 copy";
            if (n.Contains("_v0.")) b += ", old";
            return b + (n.Contains("signed") ? " · signed" : "");
        }

        void LoadApks()
        {
            string dir = Path.Combine(root, "client", "apk");
            lvApks.BeginUpdate(); lvApks.Items.Clear();
            var todo = new List<KeyValuePair<ListViewItem, FileInfo>>();
            try
            {
                foreach (var fi in new DirectoryInfo(dir).GetFiles("*.apk").OrderByDescending(x => x.LastWriteTimeUtc))
                {
                    string key = fi.FullName + "|" + fi.Length + "|" + fi.LastWriteTimeUtc.Ticks, h;
                    var it = Row(fi.Name, ApkBuild(fi.Name), (fi.Length / 1048576.0).ToString("0.0") + " MB",
                                 fi.LastWriteTime.ToString("yyyy-MM-dd HH:mm"), apkHashes.TryGetValue(key, out h) ? h : "…");
                    it.SubItems[2].Tag = fi.Length;
                    lvApks.Items.Add(it);
                    if (h == null) todo.Add(new KeyValuePair<ListViewItem, FileInfo>(it, fi));
                }
                apkCard.SetNote("client\\apk · " + lvApks.Items.Count + " files");
            }
            catch (Exception e) { apkCard.SetNote("client\\apk not readable: " + e.Message); }
            lvApks.EndUpdate();
            if (todo.Count == 0) return;
            ThreadPool.QueueUserWorkItem(delegate
            {
                foreach (var kv in todo)
                {
                    string h;
                    try
                    {
                        using (var sha = System.Security.Cryptography.SHA256.Create())
                        using (var fs = new FileStream(kv.Value.FullName, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                            h = BitConverter.ToString(sha.ComputeHash(fs)).Replace("-", "").ToLowerInvariant().Substring(0, 16) + "…";
                    }
                    catch { h = "unreadable"; }
                    var item = kv.Key; var fi = kv.Value;
                    try
                    {
                        BeginInvoke((Action)delegate
                        {
                            apkHashes[fi.FullName + "|" + fi.Length + "|" + fi.LastWriteTimeUtc.Ticks] = h;
                            if (item.ListView != null) item.SubItems[4].Text = h;
                        });
                    }
                    catch { }
                }
            });
        }

        // ------------------------------------------------------------------ assets (run 55)
        // services\local_service\asset_tool.py does the work (one JSON object per command). The packs are
        // cdn\rr3\live\<list>\<md5 of the list>.bin and the lists live in client\res.zip, which devices need a copy of
        // (ASSET_DOWNLOAD_PROTOCOL.md). Every res.zip change is backed up to backups\assets\res_zip first; replacing a
        // file in a pack writes a NEW pack and keeps the old one, so restoring a res.zip backup undoes it.
        const string AssetTool = @"services\local_service\asset_tool.py";
        readonly ThemedList lvCdnPacks = new ThemedList(), lvPackFiles = new ThemedList(), lvResFiles = new ThemedList();
        readonly TextBox txtCdnSearch = SearchBox(), txtPackFileSearch = SearchBox(), txtResSearch = SearchBox();
        readonly ThemedCombo cboAssetDevice = new ThemedCombo();
        Card cdnPacksCard, packFilesCard, resCard;
        List<Dictionary<string, object>> assetPacks = new List<Dictionary<string, object>>(), packFiles = new List<Dictionary<string, object>>(),
                                         resFiles = new List<Dictionary<string, object>>();
        string packFilesList = "";

        static string SizeText(long b)
        {
            if (b >= 1L << 30) return (b / (double)(1L << 30)).ToString("0.00") + " GB";
            if (b >= 1L << 20) return (b / (double)(1L << 20)).ToString("0.0") + " MB";
            if (b >= 1L << 10) return (b / 1024.0).ToString("0.0") + " KB";
            return b + " B";
        }

        UiButton SearchRow(Control f, FieldBox sb, params UiButton[] buttons)
        {
            foreach (var b in buttons) b.Margin = new Padding(0, Math.Max(0, sb.Height - b.Height), Ui.P(8), Ui.P(8));
            return buttons.Length > 0 ? buttons[0] : null;
        }

        // ------------------------------------------------------------------ APK patcher (2026-12-04, owner: "a panel within
        // the retro server .exe dedicated to .apk patching"). Builds the RETR0 client from the user's own RR3 14.0.1 APK
        // with tools\apk_patcher\retr0_patcher.py (the same script as the RETR0-Client patcher window). The APK is only read.
        readonly TextBox txtPatchApk = SearchBox(), txtPatchOut = SearchBox();
        readonly Toggle chkPatchLan = new Toggle("Also build the LAN client (RETR0 link)", true, Ui.P(32));
        const string PatcherTool = @"tools\apk_patcher\retr0_patcher.py";
        // Optional features (run 57; owner: "what options can we give the user to patch their game"). Names and defaults
        // match FEATURES in store_grant_patch\build_patch.py (`retr0_patcher.py features` lists them); all on = the
        // standard client, byte-identical to builds made before options existed.
        static readonly string[][] PatchFeatures = {
            new[] { "level4_fix", "Level 4 crash fix" },
            new[] { "time_trials", "Time Trials without a login" },
            new[] { "multiplayer", "Online Multiplayer (no login or 3G block, rating shown)" },
            new[] { "race_teams", "Race Teams without a login" },
            new[] { "store_available", "Store always available (64-bit)" },
            new[] { "unlimited_drive", "Unlimited Drive (gameplay change, 64-bit)" },
        };
        readonly List<Toggle> patchFeatureToggles = new List<Toggle>();
        readonly ThemedCombo cboPatchAbi = new ThemedCombo(), cboPatchSigned = new ThemedCombo();
        readonly TextBox txtPatchServer = SearchBox();
        static readonly string[] PatchAbiValues = { "both", "arm64", "armv7" };
        static readonly string[] PatchSignedValues = { "debug", "none" };
        static readonly System.Text.RegularExpressions.Regex PatchServerRx =
            new System.Text.RegularExpressions.Regex(@"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?::(\d{1,5}))?$");

        Page PatcherPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("APK patcher", "build the RETR0 client from your own Real Racing 3 14.0.1 APK · " + PatcherTool + " · nothing is downloaded"));

            string orig = Path.Combine(root, @"client\apk\rr3_14.0.1_original.apk");
            txtPatchApk.Text = File.Exists(orig) ? orig : "";
            txtPatchOut.Text = Path.Combine(root, @"client\apk\built");

            var card = new Card("Your APK", "always applied: server redirect, store grants and player name; the rest is chosen under Options");
            var f1 = card.Add(Flow());
            f1.Controls.Add(new FieldBox("Your RR3 14.0.1 APK (only read)", txtPatchApk, Ui.P(520)));
            Btn(f1, "Browse...", G.OpenFile, BtnKind.Normal, delegate
            {
                using (var d = new OpenFileDialog { Title = "Your Real Racing 3 14.0.1 APK", CheckFileExists = true, Filter = "APK (*.apk)|*.apk|All files (*.*)|*.*" })
                    if (d.ShowDialog(this) == DialogResult.OK) txtPatchApk.Text = d.FileName;
            });
            var f2 = card.Add(Flow());
            f2.Controls.Add(new FieldBox("Output folder", txtPatchOut, Ui.P(520)));
            Btn(f2, "Browse...", G.OpenFolder, BtnKind.Normal, delegate
            {
                using (var d = new FolderBrowserDialog { Description = "Folder for the built RETR0 client APKs" })
                    if (d.ShowDialog(this) == DialogResult.OK) txtPatchOut.Text = d.SelectedPath;
            });
            p.AddRow(false, 12, card);

            var opt = new Card("Options", "the defaults build the standard RETR0 client");
            var ff = opt.Add(Flow());
            foreach (var f in PatchFeatures)
            {
                var t = new Toggle(f[1], true, Ui.P(32)) { Tag = f[0] };
                patchFeatureToggles.Add(t);
                ff.Controls.Add(t);
            }
            var fo = opt.Add(Flow());
            cboPatchAbi.Items.AddRange(new object[] { "Both (64-bit and 32-bit devices)", "64-bit devices only (arm64)", "32-bit devices only (armv7)" });
            cboPatchAbi.SelectedIndex = 0; cboPatchAbi.Width = Ui.P(300);
            fo.Controls.Add(new FieldBox("Devices", cboPatchAbi, Ui.P(300)));
            cboPatchSigned.Items.AddRange(new object[] { "Debug key (installs on any device)", "None (in-place swap copies only)" });
            cboPatchSigned.SelectedIndex = 0; cboPatchSigned.Width = Ui.P(300);
            fo.Controls.Add(new FieldBox("Signed copies", cboPatchSigned, Ui.P(300)));
            var fl = opt.Add(Flow());
            fl.Controls.Add(chkPatchLan);
            fl.Controls.Add(new FieldBox("Server address (LAN client; empty = find it on the network)", txtPatchServer, Ui.P(360)));
            chkPatchLan.CheckedChanged += delegate { txtPatchServer.Enabled = chkPatchLan.Checked; };
            var fr = opt.Add(Flow());
            Btn(fr, "Reset to defaults", G.Repair, BtnKind.Normal, delegate
            {
                foreach (var t in patchFeatureToggles) t.Checked = true;
                cboPatchAbi.SelectedIndex = 0; cboPatchSigned.SelectedIndex = 0; chkPatchLan.Checked = true; txtPatchServer.Text = "";
            });
            opt.Add(new Hint("Unticking a feature leaves that change out of the game. Unlimited Drive is the only gameplay change; the others " +
                             "make features work without EA's login, Google Play or the level-4 crash. Server address: an IPv4 address with an " +
                             "optional port (for example 203.0.113.5:8780) built into the LAN client, which then connects there instead of " +
                             "searching the network; a retr0_server.txt on the device still wins. Signing with your own keystore is in the " +
                             "RETR0-Client patcher window and on the command line (retr0_patcher.py build --signed own)."));
            p.AddRow(false, 12, opt);

            var run = new Card("Build", "output appears in the log below");
            var f4 = run.Add(Flow());
            Btn(f4, "Check tools", G.Check, BtnKind.Normal, delegate { PatcherRun("check", "Check APK patcher tools"); });
            Btn(f4, "Build", G.Play, BtnKind.Primary, delegate { PatcherBuild(false); });
            Btn(f4, "Build and use for devices...", G.Send, BtnKind.Normal, delegate { PatcherBuild(true); });
            Btn(f4, "Open output folder", G.OpenFolder, BtnKind.Normal, delegate
            {
                if (Directory.Exists(txtPatchOut.Text)) Process.Start("explorer.exe", Q(txtPatchOut.Text));
                else MessageBox.Show(this, "The output folder does not exist yet.", "APK patcher");
            });
            run.Add(new Hint("Check tools lists what the build needs: a JDK, the Android SDK (build-tools, a platform), the NDK and, for the LAN " +
                             "client, apktool. Build writes rr3_14.0.1_retr0_client.apk and, with the LAN client, rr3_14.0.1_retr0_lan_client.apk, " +
                             "each with a _signed copy for a new install unless Signed copies is None. \"Use for devices\" also copies them into " +
                             "client\\apk (the old ones are kept in client\\apk\\before_<time>), where Phone & tablet set-up and the emulator's " +
                             "Apply client take them from."));
            p.AddRow(false, 12, run);
            return p;
        }

        /// <summary>The option arguments for retr0_patcher.py build, or null after telling the user what is wrong.</summary>
        string PatcherOptionArgs()
        {
            var sb = new System.Text.StringBuilder();
            if (!chkPatchLan.Checked) sb.Append(" --no-lan");
            var off = new List<string>();
            foreach (var t in patchFeatureToggles) if (!t.Checked) off.Add((string)t.Tag);
            if (off.Count > 0) sb.Append(" --without " + string.Join(",", off));
            string abi = PatchAbiValues[Math.Max(0, cboPatchAbi.SelectedIndex)];
            if (abi != "both") sb.Append(" --abi " + abi);
            string server = txtPatchServer.Text.Trim();
            if (chkPatchLan.Checked && server.Length > 0)
            {
                var m = PatchServerRx.Match(server);
                bool ok = m.Success;
                for (int i = 1; ok && i <= 4; i++) ok = int.Parse(m.Groups[i].Value) <= 255;
                if (ok && m.Groups[5].Success) { int port = int.Parse(m.Groups[5].Value); ok = port >= 1 && port <= 65535; }
                if (!ok)
                {
                    MessageBox.Show(this, "The server address must be an IPv4 address with an optional port, for example 203.0.113.5 or 203.0.113.5:8780.", "APK patcher");
                    return null;
                }
                sb.Append(" --server " + server);
            }
            string signed = PatchSignedValues[Math.Max(0, cboPatchSigned.SelectedIndex)];
            if (signed != "debug") sb.Append(" --signed " + signed);
            return sb.ToString();
        }

        void PatcherRun(string args, string title)
        {
            string py = Path.Combine(root, @"python\Scripts\python.exe");
            string tool = Path.Combine(root, PatcherTool);
            if (!File.Exists(py) || !File.Exists(tool)) { Log("! not installed: " + tool); return; }
            string apk = txtPatchApk.Text.Trim();
            if (args == "check" && apk.Length > 0) args += " --apk " + Q(apk);
            RunExe(py, "-u " + Q(tool) + " " + args, title);
        }

        void PatcherBuild(bool useForDevices)
        {
            string apk = txtPatchApk.Text.Trim(), outDir = txtPatchOut.Text.Trim();
            if (apk.Length == 0 || !File.Exists(apk)) { MessageBox.Show(this, "Choose your Real Racing 3 14.0.1 APK first.", "APK patcher"); return; }
            if (outDir.Length == 0) { MessageBox.Show(this, "Choose an output folder first.", "APK patcher"); return; }
            string opts = PatcherOptionArgs();
            if (opts == null) return;
            string args = "build --apk " + Q(apk) + " --out " + Q(outDir) + opts;
            if (useForDevices)
            {
                string dest = Path.Combine(root, @"client\apk");
                if (!Ask2("Build, then copy the new client APKs into\n" + dest + "?\n\nThe APKs there now are moved to client\\apk\\before_<time> first. " +
                          "Devices get the new client the next time you run set-up (Phone & tablet) or Apply client (emulator).", "APK patcher")) return;
                args += " --copy-to " + Q(dest);
            }
            PatcherRun(args, useForDevices ? "Build APK and use for devices" : "Build APK");
        }

        Page AssetsPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Assets", "CDN packs in cdn\\rr3\\live · their lists in client\\res.zip · asset_tool.py · devices need the new res.zip after a change"));

            cdnPacksCard = new Card("Packs", "");
            var f = cdnPacksCard.Add(Flow());
            txtCdnSearch.TextChanged += delegate { FillCdnPacks(); };
            var sb = new FieldBox("Search packs", txtCdnSearch, Ui.P(220)); f.Controls.Add(sb);
            SearchRow(f, sb,
                Btn(f, "Show files", G.OpenFolder, BtnKind.Primary, delegate { LoadPackFiles(); }),
                Btn(f, "Check pack", G.Check, BtnKind.Normal, delegate { VerifyPack(); }),
                Btn(f, "Turn off...", G.Stop, BtnKind.Normal, delegate { TogglePack(false); }),
                Btn(f, "Turn on", G.Play, BtnKind.Normal, delegate { TogglePack(true); }),
                Btn(f, "Refresh", G.Restart, BtnKind.Normal, delegate { LoadAssets(); }));
            foreach (var c in new[] { "Pack", "Files", "Size", "State", "Downloads", "Not found", "Last download", "Old versions" })
                lvCdnPacks.Columns.Add(c, c == "Pack" ? Ui.P(300) : c == "Last download" ? Ui.P(130) : Ui.P(80),
                                    c == "Files" || c == "Size" || c == "Downloads" || c == "Not found" || c == "Old versions" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            lvCdnPacks.Height = Ui.P(26) * 8 + Ui.P(14);
            lvCdnPacks.DoubleClick += delegate { LoadPackFiles(); };
            Sortable(lvCdnPacks);
            cdnPacksCard.Add(lvCdnPacks);
            cdnPacksCard.Add(new Hint("Downloads and Not found come from runtime\\recorder\\requests.jsonl. A pack that is turned off is moved to " +
                                   "cdn\\rr3\\disabled\\: games that still need it retry and then show a download error. Old versions are earlier " +
                                   "packs kept so a res.zip backup can be restored."));
            p.AddRow(false, 12, cdnPacksCard);

            packFilesCard = new Card("Files in the pack", "pick a pack and press Show files");
            var ff = packFilesCard.Add(Flow());
            txtPackFileSearch.TextChanged += delegate { FillPackFiles(); };
            var sb2 = new FieldBox("Search files", txtPackFileSearch, Ui.P(200)); ff.Controls.Add(sb2);
            SearchRow(ff, sb2,
                Btn(ff, "Extract...", G.Down, BtnKind.Normal, delegate { ExtractPackFile(); }),
                Btn(ff, "Replace...", G.Edit, BtnKind.Primary, delegate { ReplacePackFile(); }));
            foreach (var c in new[] { "File", "Size", "Stored", "Zipped" })
                lvPackFiles.Columns.Add(c, c == "File" ? Ui.P(330) : Ui.P(70), c == "File" || c == "Zipped" ? HorizontalAlignment.Left : HorizontalAlignment.Right);
            lvPackFiles.Height = Ui.P(26) * 9 + Ui.P(14);
            Sortable(lvPackFiles);
            packFilesCard.Add(lvPackFiles);
            packFilesCard.Add(new Hint("Replace writes a new pack and a new list into res.zip. Push res.zip to each device afterwards; the game then " +
                                       "downloads only the changed file."));

            resCard = new Card("res.zip", "client\\res.zip, copied into the game's files on each device");
            var rf = resCard.Add(Flow());
            txtResSearch.TextChanged += delegate { FillResFiles(); };
            var sb3 = new FieldBox("Search res.zip", txtResSearch, Ui.P(200)); rf.Controls.Add(sb3);
            SearchRow(rf, sb3,
                Btn(rf, "Extract...", G.Down, BtnKind.Normal, delegate { ExtractResFile(); }),
                Btn(rf, "Replace...", G.Edit, BtnKind.Primary, delegate { ReplaceResFile(); }),
                Btn(rf, "Restore backup...", G.Undo, BtnKind.Normal, delegate { RestoreRes(); }));
            foreach (var c in new[] { "File", "Size" })
                lvResFiles.Columns.Add(c, c == "File" ? Ui.P(330) : Ui.P(80), c == "File" ? HorizontalAlignment.Left : HorizontalAlignment.Right);
            lvResFiles.Height = Ui.P(26) * 9 + Ui.P(14);
            Sortable(lvResFiles);
            resCard.Add(lvResFiles);
            var df = resCard.Add(Flow());
            cboAssetDevice.Width = Ui.P(220);
            var dbox = new FieldBox("Device", cboAssetDevice, Ui.P(220)); df.Controls.Add(dbox);
            SearchRow(df, dbox,
                Btn(df, "Push res.zip", G.Send, BtnKind.Primary, delegate { PushRes(); }),
                Btn(df, "Find devices", G.Devices, BtnKind.Normal, delegate { LoadAssetDevices(); }));
            resCard.Add(new Hint("res.zip must keep the APK's length (a padding entry absorbs changes). Push stops the game, copies res.zip " +
                                 "into its files and checks the copy. Asset lists change only through the pack Replace."));
            p.AddRow(false, 6, packFilesCard, 6, resCard);
            return p;
        }

        void AssetRun(string args, string title, Action<Dictionary<string, object>> then, bool quiet = false)
        {
            RunJsonTool(AssetTool, args, title, quiet, then);
        }

        // packs, then res.zip, then `after` (the tool runs one command at a time)
        void LoadAssets(Action after = null)
        {
            AssetRun("packs", "Read packs", r =>
            {
                assetPacks = A(Get(r, "packs", null)).Select(o => D(o)).ToList();
                long total = assetPacks.Sum(x => N(x, "bytes"));
                int bad = assetPacks.Count(x => S(x, "state") != "ok");
                cdnPacksCard.SetNote(assetPacks.Count + " packs, " + SizeText(total) + (bad > 0 ? " · " + bad + " not ok" : " · all ok"));
                FillCdnPacks();
                AssetRun("res-list", "Read res.zip", r2 =>
                {
                    resFiles = A(Get(r2, "files", null)).Select(o => D(o)).ToList(); FillResFiles();
                    if (after != null) after();
                }, true);
            }, true);
            LoadAssetDevices();
        }

        void FillCdnPacks()
        {
            string q = txtCdnSearch.Text.Trim().ToLowerInvariant(), keep = SelectedCdnPack();
            lvCdnPacks.BeginUpdate(); lvCdnPacks.Items.Clear();
            foreach (var x in assetPacks)
            {
                string name = S(x, "list");
                if (q.Length > 0 && !name.ToLowerInvariant().Contains(q)) continue;
                var dl = D(Get(x, "downloads", null));
                string st = S(x, "state");
                var it = Row(name, N(x, "entries").ToString(), SizeText(N(x, "bytes")),
                             st == "ok" ? "On" : st == "disabled" ? "Off" : st, N(dl, "ok").ToString(), N(dl, "missing").ToString(),
                             S(dl, "last").Replace("T", " "), N(x, "old_versions").ToString());
                it.SubItems[1].Tag = N(x, "entries"); it.SubItems[2].Tag = N(x, "bytes"); it.SubItems[4].Tag = N(dl, "ok");
                it.SubItems[5].Tag = N(dl, "missing"); it.SubItems[7].Tag = N(x, "old_versions");
                if (st != "ok") it.ForeColor = st == "disabled" ? Theme.T.Mut : Color.IndianRed;
                it.Tag = name;
                lvCdnPacks.Items.Add(it);
                if (name == keep) it.Selected = true;
            }
            lvCdnPacks.EndUpdate();
        }

        string SelectedCdnPack() { return lvCdnPacks.SelectedItems.Count == 0 ? null : (string)lvCdnPacks.SelectedItems[0].Tag; }

        void VerifyPack()
        {
            string name = SelectedCdnPack(); if (name == null) { Feed("Select a pack first", FeedKind.Info); return; }
            AssetRun("verify " + name, "Check " + name, r =>
            {
                bool good = Convert.ToBoolean(Get(r, "good", false));
                string msg = good ? name + ": all " + N(r, "entries") + " files match their list (key, length, MD5)."
                                  : name + ": " + N(r, "bad_count") + " file(s) do not match" + (N(r, "extra_bytes") != 0 ? ", " + N(r, "extra_bytes") + " extra bytes" : "") + ".\n\n" +
                                    string.Join("\n", A(Get(r, "bad", null)).Select(o => D(o)).Take(15).Select(b => S(b, "path") + "  (" + S(b, "problem") + ")"));
                Log("  " + msg.Replace("\n", "\n  "));
                MessageBox.Show(this, msg, "Check pack", MessageBoxButtons.OK, good ? MessageBoxIcon.Information : MessageBoxIcon.Warning);
            });
        }

        void TogglePack(bool on)
        {
            string name = SelectedCdnPack(); if (name == null) { Feed("Select a pack first", FeedKind.Info); return; }
            if (!on && !Ask2("Turn off " + name + "?\n\nThe server stops offering it (the file moves to cdn\\rr3\\disabled\\). Games that have not " +
                             "downloaded it yet retry and then show a download error. Turn it on again to undo.", "Assets")) return;
            AssetRun((on ? "enable " : "disable ") + name, (on ? "Turn on " : "Turn off ") + name, r => LoadAssets());
        }

        void LoadPackFiles()
        {
            string name = SelectedCdnPack(); if (name == null) { Feed("Select a pack first", FeedKind.Info); return; }
            AssetRun("pack-files " + name, "Read " + name, r =>
            {
                packFilesList = name;
                packFiles = A(Get(r, "files", null)).Select(o => D(o)).ToList();
                packFilesCard.SetNote(name + " · " + N(r, "total") + " files");
                FillPackFiles();
            }, true);
        }

        void FillPackFiles()
        {
            string q = txtPackFileSearch.Text.Trim().ToLowerInvariant();
            lvPackFiles.BeginUpdate(); lvPackFiles.Items.Clear();
            foreach (var x in packFiles)
            {
                string path = S(x, "path");
                if (q.Length > 0 && !path.ToLowerInvariant().Contains(q)) continue;
                var it = Row(path, SizeText(N(x, "size")), SizeText(N(x, "stored")), Convert.ToBoolean(Get(x, "compressed", false)) ? "yes" : "");
                it.SubItems[1].Tag = N(x, "size"); it.SubItems[2].Tag = N(x, "stored");
                it.Tag = path;
                lvPackFiles.Items.Add(it);
            }
            lvPackFiles.EndUpdate();
        }

        string AskSavePath(string suggested)
        {
            using (var d = new SaveFileDialog { FileName = Path.GetFileName(suggested), Title = "Save a copy" })
                return d.ShowDialog(this) == DialogResult.OK ? d.FileName : null;
        }

        string AskOpenPath(string title)
        {
            using (var d = new OpenFileDialog { Title = title, CheckFileExists = true })
                return d.ShowDialog(this) == DialogResult.OK ? d.FileName : null;
        }

        void ExtractPackFile()
        {
            if (lvPackFiles.SelectedItems.Count == 0) { Feed("Select a file first", FeedKind.Info); return; }
            string path = (string)lvPackFiles.SelectedItems[0].Tag, out_ = AskSavePath(path.Replace('/', '\\'));
            if (out_ == null) return;
            AssetRun("pack-extract " + packFilesList + " " + Q(path) + " " + Q(out_), "Extract " + Path.GetFileName(path), r => Log("  saved " + out_));
        }

        void ReplacePackFile()
        {
            if (lvPackFiles.SelectedItems.Count == 0) { Feed("Select a file first", FeedKind.Info); return; }
            string path = (string)lvPackFiles.SelectedItems[0].Tag, src = AskOpenPath("New file for " + path);
            if (src == null) return;
            if (!Ask2("Replace " + path + " in " + packFilesList + " with\n" + src + "?\n\nA new pack and list are written; res.zip is backed up " +
                      "first and the old pack stays, so Restore backup undoes it. Then push res.zip to each device.", "Assets")) return;
            AssetRun("pack-replace " + packFilesList + " " + Q(path) + " " + Q(src), "Replace " + Path.GetFileName(path), r =>
            {
                Log("  new pack " + S(r, "new_pack") + " (old " + S(r, "old_pack") + " kept) · res.zip backup " + S(r, "backup") +
                    " · padding left " + SizeText(N(r, "padding_left")));
                LoadAssets(delegate { LoadPackFiles(); OfferPush(); });
            });
        }

        void FillResFiles()
        {
            string q = txtResSearch.Text.Trim().ToLowerInvariant();
            lvResFiles.BeginUpdate(); lvResFiles.Items.Clear();
            foreach (var x in resFiles)
            {
                string name = S(x, "name");
                if (q.Length > 0 && !name.ToLowerInvariant().Contains(q)) continue;
                var it = Row(name, SizeText(N(x, "size")));
                it.SubItems[1].Tag = N(x, "size"); it.Tag = name;
                lvResFiles.Items.Add(it);
            }
            lvResFiles.EndUpdate();
            resCard.SetNote(resFiles.Count + " files in client\\res.zip");
        }

        void ExtractResFile()
        {
            if (lvResFiles.SelectedItems.Count == 0) { Feed("Select a file first", FeedKind.Info); return; }
            string name = (string)lvResFiles.SelectedItems[0].Tag, out_ = AskSavePath(name.Replace('/', '\\'));
            if (out_ == null) return;
            AssetRun("res-extract " + Q(name) + " " + Q(out_), "Extract " + Path.GetFileName(name), r => Log("  saved " + out_));
        }

        void ReplaceResFile()
        {
            if (lvResFiles.SelectedItems.Count == 0) { Feed("Select a file first", FeedKind.Info); return; }
            string name = (string)lvResFiles.SelectedItems[0].Tag, src = AskOpenPath("New file for " + name);
            if (src == null) return;
            if (!Ask2("Replace " + name + " in res.zip with\n" + src + "?\n\nres.zip is backed up first. Then push it to each device.", "Assets")) return;
            AssetRun("res-replace " + Q(name) + " " + Q(src), "Replace " + Path.GetFileName(name), r =>
            {
                Log("  res.zip backup " + S(r, "backup") + " · padding left " + SizeText(N(r, "padding_left")));
                LoadAssets(OfferPush);
            });
        }

        void RestoreRes()
        {
            AssetRun("res-backups", "Read backups", r =>
            {
                var names = A(Get(r, "backups", null)).Select(o => S(D(o), "name")).ToList();
                if (names.Count == 0) { MessageBox.Show(this, "There are no res.zip backups yet.", "Assets"); return; }
                using (var f = new Form
                {
                    Text = "Restore res.zip", FormBorderStyle = FormBorderStyle.FixedDialog, StartPosition = FormStartPosition.CenterParent,
                    MinimizeBox = false, MaximizeBox = false, ShowInTaskbar = false, Font = Ui.Body,
                    ClientSize = new Size(Ui.P(440), Ui.P(300)), BackColor = Theme.T.Card, ForeColor = Theme.T.Ink
                })
                {
                    f.Controls.Add(new Label { Text = "Backups, newest first (each is res.zip as it was BEFORE that change):", Location = new Point(Ui.P(14), Ui.P(10)), AutoSize = true });
                    var lb = new ListBox { Location = new Point(Ui.P(14), Ui.P(34)), Size = new Size(Ui.P(412), Ui.P(210)), BackColor = Theme.T.Input, ForeColor = Theme.T.Ink };
                    lb.Items.AddRange(names.Cast<object>().ToArray()); lb.SelectedIndex = 0;
                    var ok = new Button { Text = "Restore", DialogResult = DialogResult.OK, Location = new Point(Ui.P(246), Ui.P(258)), Size = new Size(Ui.P(86), Ui.P(30)) };
                    var cancel = new Button { Text = "Cancel", DialogResult = DialogResult.Cancel, Location = new Point(Ui.P(340), Ui.P(258)), Size = new Size(Ui.P(86), Ui.P(30)) };
                    f.Controls.AddRange(new Control[] { lb, ok, cancel });
                    f.AcceptButton = ok; f.CancelButton = cancel;
                    if (f.ShowDialog(this) != DialogResult.OK || lb.SelectedItem == null) return;
                    string pick = (string)lb.SelectedItem;
                    AssetRun("res-restore " + Q(pick), "Restore " + pick, r2 => { Log("  current res.zip kept as " + S(r2, "backup")); LoadAssets(OfferPush); });
                }
            }, true);
        }

        void LoadAssetDevices()
        {
            ThreadPool.QueueUserWorkItem(delegate
            {
                string list = RunCapture("adb", "devices -l", 3000);
                var devs = new List<string>();
                if (list != null)
                    foreach (string line in list.Split('\n').Skip(1))
                    {
                        string[] f = line.Trim().Split(new[] { '\t', ' ' }, StringSplitOptions.RemoveEmptyEntries);
                        if (f.Length >= 2 && f[1] == "device")
                        {
                            string model = f.Where(x => x.StartsWith("model:")).Select(x => x.Substring(6).Replace('_', ' ')).FirstOrDefault() ?? "";
                            devs.Add(f[0] + (model.Length > 0 ? "  (" + model + ")" : ""));
                        }
                    }
                try
                {
                    BeginInvoke((Action)delegate
                    {
                        object keep = cboAssetDevice.SelectedItem;
                        cboAssetDevice.Items.Clear();
                        foreach (var d in devs) cboAssetDevice.Items.Add(d);
                        int i = keep != null ? cboAssetDevice.Items.IndexOf(keep) : -1;
                        if (cboAssetDevice.Items.Count > 0) cboAssetDevice.SelectedIndex = i >= 0 ? i : 0;
                    });
                }
                catch { }
            });
        }

        void PushRes()
        {
            if (cboAssetDevice.SelectedItem == null) { Feed("No device found (press Find devices)", FeedKind.Info); return; }
            string serial = ((string)cboAssetDevice.SelectedItem).Split(' ')[0];
            AssetRun("push-res " + serial, "Push res.zip to " + serial, r =>
                Log("  " + (Convert.ToBoolean(Get(r, "pushed", false)) ? "copied; start the game to pick it up" : S(r, "note"))));
        }

        // One push at a time (the tool runs one command at a time); a failure stops the chain and is shown.
        void PushEach(List<string> serials, int i)
        {
            if (i >= serials.Count) return;
            AssetRun("push-res " + serials[i], "Push res.zip to " + serials[i], r =>
            {
                Log("  " + serials[i] + ": " + (Convert.ToBoolean(Get(r, "pushed", false)) ? "copied" : S(r, "note")));
                PushEach(serials, i + 1);
            });
        }

        void OfferPush()
        {
            if (cboAssetDevice.Items.Count == 0) { Log("  push res.zip to each device before it plays (Assets > Push res.zip)"); return; }
            if (Ask2("res.zip changed. Push it to every connected device now?\n\n" + string.Join("\n", cboAssetDevice.Items.Cast<string>()) +
                     "\n\nThis stops the game on each one.", "Assets"))
                PushEach(cboAssetDevice.Items.Cast<string>().Select(d => d.Split(' ')[0]).ToList(), 0);
        }

        // ------------------------------------------------------------------ race teams (run 55)
        // The sync service keeps teams in runtime\sync_data\state.json "race_teams"; this page reads
        // /retr0/admin/race_teams and changes them through /retr0/admin/race_team (state.json is backed up to
        // runtime\sync_data\backups\race_teams before every change). Games see a change the next time they open Race Teams.
        readonly ThemedList lvRtTeams = new ThemedList(), lvRtMembers = new ThemedList(), lvRtPlayers = new ThemedList();
        Card rtTeamsCard, rtMembersCard, rtPlayersCard; Hint rtDetail;
        List<Dictionary<string, object>> rtTeams = new List<Dictionary<string, object>>(), rtPlayers = new List<Dictionary<string, object>>();
        long rtMax = 20;

        Page RaceTeamsPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Race Teams", "Teams the sync service keeps · runtime\\sync_data\\state.json · games see changes when they next open Race Teams"));

            rtTeamsCard = new Card("Teams", "");
            var f = rtTeamsCard.Add(Flow());
            Btn(f, "Edit...", G.Edit, BtnKind.Primary, delegate { RtEdit(); });
            Btn(f, "Delete team...", G.Delete, BtnKind.Normal, delegate { RtDelete(); });
            Btn(f, "Refresh", G.Restart, BtnKind.Normal, delegate { LoadRaceTeams(); });
            foreach (Control b in f.Controls) b.Margin = new Padding(0, 0, Ui.P(8), Ui.P(8));
            foreach (var c in new[] { "ID", "Name", "Tag", "Type", "Leader", "Members", "Wall posts", "Created" })
                lvRtTeams.Columns.Add(c, c == "Name" ? Ui.P(170) : c == "Leader" ? Ui.P(130) : c == "Created" ? Ui.P(120) : Ui.P(70),
                                      c == "ID" || c == "Members" || c == "Wall posts" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            lvRtTeams.Height = Ui.P(26) * 6 + Ui.P(14);
            lvRtTeams.SelectedIndexChanged += delegate { FillRtMembers(); };
            lvRtTeams.DoubleClick += delegate { RtEdit(); };
            Sortable(lvRtTeams);
            rtTeamsCard.Add(lvRtTeams);
            rtDetail = rtTeamsCard.Add(new Hint("Select a team to see its motto and description."));
            p.AddRow(false, 12, rtTeamsCard);

            rtMembersCard = new Card("Members", "of the selected team");
            var mf = rtMembersCard.Add(Flow());
            Btn(mf, "Make leader", G.Check, BtnKind.Normal, delegate { RtMember("leader"); });
            Btn(mf, "Remove from team", G.Delete, BtnKind.Normal, delegate { RtMember("remove"); });
            foreach (Control b in mf.Controls) b.Margin = new Padding(0, 0, Ui.P(8), Ui.P(8));
            foreach (var c in new[] { "ID", "Player", "Role" })
                lvRtMembers.Columns.Add(c, c == "Player" ? Ui.P(170) : Ui.P(70), c == "ID" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            lvRtMembers.Height = Ui.P(26) * 7 + Ui.P(14);
            Sortable(lvRtMembers);
            rtMembersCard.Add(lvRtMembers);
            rtMembersCard.Add(new Hint("Removing the leader hands the team to the next member; removing the last member deletes the team."));

            rtPlayersCard = new Card("Players", "every player with a Race Teams id");
            var pf = rtPlayersCard.Add(Flow());
            Btn(pf, "Add to selected team", G.Send, BtnKind.Primary, delegate { RtAdd(); });
            foreach (Control b in pf.Controls) b.Margin = new Padding(0, 0, Ui.P(8), Ui.P(8));
            foreach (var c in new[] { "ID", "Player", "Team" })
                lvRtPlayers.Columns.Add(c, c == "ID" ? Ui.P(50) : Ui.P(160), c == "ID" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            lvRtPlayers.Height = Ui.P(26) * 7 + Ui.P(14);
            lvRtPlayers.DoubleClick += delegate { RtAdd(); };
            Sortable(lvRtPlayers);
            rtPlayersCard.Add(lvRtPlayers);
            rtPlayersCard.Add(new Hint("A player on another team is moved. Players get a Race Teams id the first time their game opens Race Teams."));
            p.AddRow(false, 6, rtMembersCard, 6, rtPlayersCard);
            return p;
        }

        void LoadRaceTeams()
        {
            AdminGet("race_teams", (data, err) =>
            {
                var d = D(data);
                rtTeams = err != null ? new List<Dictionary<string, object>>() : A(Get(d, "teams", null)).Select(o => D(o)).ToList();
                rtPlayers = err != null ? new List<Dictionary<string, object>>() : A(Get(d, "players", null)).Select(o => D(o)).ToList();
                if (err == null && N(d, "max_members") > 0) rtMax = N(d, "max_members");
                rtTeamsCard.SetNote(err != null ? "could not load: " + err : rtTeams.Count == 0 ? "no teams yet - create one in the game" : rtTeams.Count + " teams");
                long keep = RtSelectedTeam();
                lvRtTeams.BeginUpdate(); lvRtTeams.Items.Clear();
                foreach (var t in rtTeams)
                {
                    var members = A(Get(t, "members", null)).Select(o => D(o)).ToList();
                    long leader = N(t, "leader"), created = N(t, "created");
                    string leaderName = members.Where(m => N(m, "id") == leader).Select(m => S(m, "name")).FirstOrDefault() ?? "";
                    bool priv = Convert.ToBoolean(Get(t, "private", false));
                    var it = Row(N(t, "id").ToString(), S(t, "name"), "[" + S(t, "tag") + "]", priv ? "Private" : "Public", leaderName,
                                 members.Count + "/" + rtMax, N(t, "wall_posts").ToString(), created > 0 ? When(created) : "");
                    it.SubItems[0].Tag = N(t, "id"); it.SubItems[5].Tag = (long)members.Count; it.SubItems[7].Tag = created;
                    it.Tag = t;
                    lvRtTeams.Items.Add(it);
                    if (N(t, "id") == keep) it.Selected = true;
                }
                lvRtTeams.EndUpdate();
                lvRtPlayers.BeginUpdate(); lvRtPlayers.Items.Clear();
                foreach (var pl in rtPlayers)
                {
                    object team = Get(pl, "team", null);
                    string tname = team == null ? "" : rtTeams.Where(t => N(t, "id") == Convert.ToInt64(team)).Select(t => S(t, "name") + " [" + S(t, "tag") + "]").FirstOrDefault() ?? "";
                    var it = Row(N(pl, "id").ToString(), S(pl, "name"), tname);
                    it.SubItems[0].Tag = N(pl, "id"); it.Tag = N(pl, "id");
                    lvRtPlayers.Items.Add(it);
                }
                lvRtPlayers.EndUpdate();
                FillRtMembers();
            });
        }

        long RtSelectedTeam() { return lvRtTeams.SelectedItems.Count == 0 ? -1 : N((Dictionary<string, object>)lvRtTeams.SelectedItems[0].Tag, "id"); }

        void FillRtMembers()
        {
            lvRtMembers.BeginUpdate(); lvRtMembers.Items.Clear();
            if (lvRtTeams.SelectedItems.Count == 0)
            {
                rtDetail.Text = "Select a team to see its motto and description.";
                rtMembersCard.SetNote("select a team");
            }
            else
            {
                var t = (Dictionary<string, object>)lvRtTeams.SelectedItems[0].Tag;
                rtDetail.Text = "Motto: \"" + S(t, "motto") + "\"    Description: " + (S(t, "description").Length > 0 ? S(t, "description") : "(none)");
                rtMembersCard.SetNote(S(t, "name") + " [" + S(t, "tag") + "]");
                long leader = N(t, "leader");
                foreach (var m in A(Get(t, "members", null)).Select(o => D(o)))
                {
                    var it = Row(N(m, "id").ToString(), S(m, "name"), N(m, "id") == leader ? "Leader" : "Member");
                    it.SubItems[0].Tag = N(m, "id"); it.Tag = N(m, "id");
                    lvRtMembers.Items.Add(it);
                }
            }
            lvRtMembers.EndUpdate();
            rtDetail.Invalidate();
        }

        // POST one change; returns true when the service accepted it (its refusal text is shown otherwise).
        bool RtPost(string query, string what)
        {
            try
            {
                using (var wc = new WebClient { Encoding = Encoding.UTF8 }) wc.UploadString(AdminBase + "race_team?" + query, "");
                Feed(what, FeedKind.Good);
                return true;
            }
            catch (WebException e)
            {
                string why = e.Message;
                if (e.Response != null)
                    try { using (var sr = new StreamReader(e.Response.GetResponseStream(), Encoding.UTF8)) { string b = sr.ReadToEnd(); if (b.Length > 0) why = b; } } catch { }
                else why += "  (is the server running with sync?)";
                Log("! race teams: " + why);
                MessageBox.Show(this, why, "Race Teams", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return false;
            }
            finally { LoadRaceTeams(); }
        }

        void RtEdit()
        {
            if (lvRtTeams.SelectedItems.Count == 0) { Feed("Select a team first", FeedKind.Info); return; }
            var t = (Dictionary<string, object>)lvRtTeams.SelectedItems[0].Tag;
            using (var f = new Form
            {
                Text = "Edit team", FormBorderStyle = FormBorderStyle.FixedDialog, StartPosition = FormStartPosition.CenterParent,
                MinimizeBox = false, MaximizeBox = false, ShowInTaskbar = false, Font = Ui.Body,
                ClientSize = new Size(Ui.P(460), Ui.P(330)), BackColor = Theme.T.Card, ForeColor = Theme.T.Ink
            })
            {
                int y = Ui.P(12);
                Func<string, string, int, bool, TextBox> field = (label, value, max, multi) =>
                {
                    f.Controls.Add(new Label { Text = label, Location = new Point(Ui.P(14), y), AutoSize = true });
                    var tb = new TextBox { Text = value, MaxLength = max, Multiline = multi, Location = new Point(Ui.P(120), y - Ui.P(3)),
                                           Size = new Size(Ui.P(326), multi ? Ui.P(80) : Ui.P(24)), ScrollBars = multi ? ScrollBars.Vertical : ScrollBars.None,
                                           BorderStyle = BorderStyle.FixedSingle, BackColor = Theme.T.Input, ForeColor = Theme.T.Ink };
                    f.Controls.Add(tb);
                    y += multi ? Ui.P(92) : Ui.P(36);
                    return tb;
                };
                var name = field("Name", S(t, "name"), 32, false);
                var tag = field("Tag", S(t, "tag"), 4, false);
                var motto = field("Motto", S(t, "motto"), 200, false);
                var desc = field("Description", S(t, "description"), 500, true);
                var priv = new CheckBox { Text = "Private team (players need an invite)", Checked = Convert.ToBoolean(Get(t, "private", false)),
                                          Location = new Point(Ui.P(120), y), AutoSize = true };
                f.Controls.Add(priv);
                var ok = new Button { Text = "Save", DialogResult = DialogResult.OK, Location = new Point(Ui.P(266), Ui.P(290)), Size = new Size(Ui.P(86), Ui.P(30)) };
                var cancel = new Button { Text = "Cancel", DialogResult = DialogResult.Cancel, Location = new Point(Ui.P(360), Ui.P(290)), Size = new Size(Ui.P(86), Ui.P(30)) };
                f.Controls.AddRange(new Control[] { ok, cancel });
                f.AcceptButton = ok; f.CancelButton = cancel;
                if (f.ShowDialog(this) != DialogResult.OK) return;
                RtPost("action=edit&team=" + N(t, "id") + "&name=" + Uri.EscapeDataString(name.Text) + "&tag=" + Uri.EscapeDataString(tag.Text) +
                       "&motto=" + Uri.EscapeDataString(motto.Text) + "&description=" + Uri.EscapeDataString(desc.Text) + "&private=" + (priv.Checked ? "1" : "0"),
                       "Saved team " + name.Text);
            }
        }

        void RtDelete()
        {
            if (lvRtTeams.SelectedItems.Count == 0) { Feed("Select a team first", FeedKind.Info); return; }
            var t = (Dictionary<string, object>)lvRtTeams.SelectedItems[0].Tag;
            int n = A(Get(t, "members", null)).Count();
            if (!Ask2("Delete team " + S(t, "name") + " [" + S(t, "tag") + "]?\n\nIts " + n + " member(s) will have no team. state.json is backed up first " +
                      "(runtime\\sync_data\\backups\\race_teams).", "Race Teams")) return;
            RtPost("action=delete&team=" + N(t, "id"), "Deleted team " + S(t, "name"));
        }

        void RtMember(string action)
        {
            if (lvRtTeams.SelectedItems.Count == 0 || lvRtMembers.SelectedItems.Count == 0) { Feed("Select a team and a member first", FeedKind.Info); return; }
            long team = RtSelectedTeam(), member = (long)lvRtMembers.SelectedItems[0].Tag;
            string who = lvRtMembers.SelectedItems[0].SubItems[1].Text;
            if (action == "remove" && !Ask2("Remove " + who + " from the team?", "Race Teams")) return;
            RtPost("action=" + action + "&team=" + team + "&member=" + member, action == "leader" ? who + " now leads the team" : "Removed " + who);
        }

        void RtAdd()
        {
            if (lvRtTeams.SelectedItems.Count == 0 || lvRtPlayers.SelectedItems.Count == 0) { Feed("Select a team and a player first", FeedKind.Info); return; }
            long team = RtSelectedTeam(), member = (long)lvRtPlayers.SelectedItems[0].Tag;
            string who = lvRtPlayers.SelectedItems[0].SubItems[1].Text, from = lvRtPlayers.SelectedItems[0].SubItems[2].Text;
            if (from.Length > 0 && !Ask2("Move " + who + " from " + from + " to the selected team?", "Race Teams")) return;
            RtPost("action=add&team=" + team + "&member=" + member, "Added " + who);
        }

        // ------------------------------------------------------------------ players & leaderboards
        readonly ThemedList lvAllPlayers = new ThemedList(), lvTimes = new ThemedList(), lvRatings = new ThemedList();
        readonly TextBox txtPlayerSearch = SearchBox();
        readonly ThemedCombo cboTimesEvent = new ThemedCombo();
        Card playersCard, timesCard, ratingsCard;
        List<Dictionary<string, object>> adminPlayers = new List<Dictionary<string, object>>(), adminTimes = new List<Dictionary<string, object>>();

        Page PlayersPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Players & leaderboards", "Players the sync service has seen · best race times · multiplayer ratings"));

            playersCard = new Card("Players", "");
            var f = playersCard.Add(Flow());
            txtPlayerSearch.TextChanged += delegate { FillAdminPlayers(); };
            var sb = new FieldBox("Search name, device or address", txtPlayerSearch, Ui.P(240));
            f.Controls.Add(sb);
            foreach (var b in new[] {
                Btn(f, "Rename...", G.Edit, BtnKind.Primary, delegate { RenamePlayer(); }),
                Btn(f, "Refresh", G.Restart, BtnKind.Normal, delegate { LoadPlayersPage(); }) })
                b.Margin = new Padding(0, Math.Max(0, sb.Height - b.Height), Ui.P(8), Ui.P(8));
            foreach (var c in new[] { "Player", "Device", "Address", "First seen", "Last seen", "Waiting gifts" })
                lvAllPlayers.Columns.Add(c, c == "Player" ? Ui.P(140) : c == "Device" ? Ui.P(150) : c == "Waiting gifts" ? Ui.P(70) : c == "Address" ? Ui.P(110) : Ui.P(115),
                                         c == "Waiting gifts" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            lvAllPlayers.Height = Ui.P(26) * 6 + Ui.P(14);
            lvAllPlayers.DoubleClick += delegate { RenamePlayer(); };
            Sortable(lvAllPlayers);
            playersCard.Add(lvAllPlayers);
            playersCard.Add(new Hint("A player is one game on one device. Rename sets the name the server shows on leaderboards and " +
                                     "in gifts (the same as the player typing NAME yourname as a Racing Code)."));

            ratingsCard = new Card("Multiplayer ratings", "mp_ratings.json · mp_names.json");
            foreach (var c in new[] { "#", "Player", "Racing name", "Rating" })
                lvRatings.Columns.Add(c, c == "#" ? Ui.P(30) : c == "Rating" ? Ui.P(60) : Ui.P(100),
                                      c == "#" || c == "Rating" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            lvRatings.Height = Ui.P(26) * 6 + Ui.P(14);
            Sortable(lvRatings);
            ratingsCard.Add(lvRatings);
            p.AddRow(false, 8, playersCard, 4, ratingsCard);

            timesCard = new Card("Best times", "");
            var tf = timesCard.Add(Flow());
            cboTimesEvent.Width = Ui.P(220);
            cboTimesEvent.SelectedIndexChanged += delegate { FillTimes(); };
            tf.Controls.Add(new FieldBox("Event", cboTimesEvent, Ui.P(220)));
            foreach (var c in new[] { "Event", "Rank", "Player", "Time", "Car", "PR", "Set" })
                lvTimes.Columns.Add(c, c == "Car" ? Ui.P(240) : c == "Player" ? Ui.P(170) : c == "Set" ? Ui.P(140) : Ui.P(80),
                                    c == "Rank" || c == "Time" || c == "PR" || c == "Event" ? HorizontalAlignment.Right : HorizontalAlignment.Left);
            Sortable(lvTimes);
            timesCard.Add(lvTimes); timesCard.FillRow = lvTimes; timesCard.FillMin = Ui.P(170);
            timesCard.Add(new Hint("Each player's best time per event, as uploaded at the end of a race (the game's leaderboards read the same list)."));
            p.AddRow(true, 12, timesCard);
            return p;
        }

        void LoadPlayersPage()
        {
            AdminGet("players", (data, err) =>
            {
                adminPlayers = err != null ? new List<Dictionary<string, object>>() : A(data).Select(o => D(o)).ToList();
                playersCard.SetNote(err != null ? "could not load: " + err : adminPlayers.Count + " players");
                FillAdminPlayers();
                LoadRatings();
                AdminGet("times", (tdata, terr) =>
                {
                    adminTimes = terr != null ? new List<Dictionary<string, object>>() : A(tdata).Select(o => D(o)).ToList();
                    timesCard.SetNote(terr != null ? "could not load: " + terr : adminTimes.Count == 0 ? "no times yet - finish a race to set one" : adminTimes.Count + " events");
                    object keep = cboTimesEvent.SelectedItem;
                    cboTimesEvent.Items.Clear();
                    cboTimesEvent.Items.Add("All events");
                    foreach (var ev in adminTimes) cboTimesEvent.Items.Add("Event " + N(ev, "event"));
                    int idx = keep != null ? cboTimesEvent.Items.IndexOf(keep) : -1;
                    cboTimesEvent.SelectedIndex = idx >= 0 ? idx : 0;
                    FillTimes();
                });
            });
        }

        string PlayerName(string key)
        {
            foreach (var pl in adminPlayers)
                if (S(pl, "key") == key) { string n = S(pl, "username"); return n.Length > 0 ? n : S(pl, "model") + " (no name)"; }
            return key.Length > 6 ? "player " + key.Substring(0, 6) : key;
        }

        void FillAdminPlayers()
        {
            string q = txtPlayerSearch.Text.Trim().ToLowerInvariant();
            lvAllPlayers.BeginUpdate(); lvAllPlayers.Items.Clear();
            foreach (var pl in adminPlayers)
            {
                string name = S(pl, "username"), model = S(pl, "model"), addr = S(pl, "address");
                if (q.Length > 0 && !(name + " " + model + " " + addr).ToLowerInvariant().Contains(q)) continue;
                long first = N(pl, "first_seen"), last = N(pl, "last_seen");
                var it = Row(name.Length > 0 ? name : "(no name)", model, addr, first > 0 ? When(first) : "",
                             last > 0 ? Ago(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddSeconds(last)) : "",
                             N(pl, "pending_gifts").ToString());
                it.SubItems[3].Tag = first; it.SubItems[4].Tag = -last;
                it.Tag = S(pl, "key");
                lvAllPlayers.Items.Add(it);
            }
            lvAllPlayers.EndUpdate();
        }

        void RenamePlayer()
        {
            if (lvAllPlayers.SelectedItems.Count == 0) { Feed("Select a player first", FeedKind.Info); return; }
            string key = (string)lvAllPlayers.SelectedItems[0].Tag;
            string cur = PlayerName(key);
            string name = Prompt("Rename player", "New name for " + cur + " (1-32 letters, digits, spaces, - _ .):", cur.EndsWith("(no name)") ? "" : cur);
            if (name == null) return;
            name = name.Trim();
            if (name.Length == 0 || name.Length > 32 || !Regex.IsMatch(name, @"^[\p{L}\p{N} _.\-]+$"))
            {
                MessageBox.Show(this, "Use 1-32 letters, digits, spaces, - _ or .", "Rename player", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }
            try
            {
                using (var wc = new WebClient { Encoding = Encoding.UTF8 })
                    wc.UploadString(AdminBase + "username?to=" + Uri.EscapeDataString(key) + "&name=" + Uri.EscapeDataString(name), "");
                Feed("Renamed " + cur + " to " + name, FeedKind.Good);
            }
            catch (WebException e)
            {
                Log("! rename refused: " + e.Message + (e.Response == null ? "  (is the server running with sync?)" : ""));
                Feed("Rename refused", FeedKind.Bad);
            }
            LoadPlayersPage();
        }

        void FillTimes()
        {
            int sel = cboTimesEvent.SelectedIndex;
            lvTimes.BeginUpdate(); lvTimes.Items.Clear();
            for (int i = 0; i < adminTimes.Count; i++)
            {
                if (sel > 0 && sel - 1 != i) continue;
                var ev = adminTimes[i];
                foreach (var r in A(Get(ev, "rows", null)).Select(o => D(o)))
                {
                    long ms = N(r, "ms"), at = N(r, "at");
                    string car = S(r, "car_name"); if (car.Length == 0) car = CarName(N(r, "car"));
                    double pr = 0; try { pr = Convert.ToDouble(Get(r, "pr", 0)); } catch { }
                    var it = Row(N(ev, "event").ToString(), N(r, "rank").ToString(), PlayerName(S(r, "player")), RaceTime(ms), car,
                                 pr > 0 ? pr.ToString("0.00") : "", at > 0 ? When(at) : "");
                    it.SubItems[3].Tag = ms; it.SubItems[6].Tag = at;
                    lvTimes.Items.Add(it);
                }
            }
            lvTimes.EndUpdate();
        }

        void LoadRatings()
        {
            var ratings = D(ReadJsonFile(SyncData("mp_ratings.json")));
            var names = D(ReadJsonFile(SyncData("mp_names.json")));
            lvRatings.BeginUpdate(); lvRatings.Items.Clear();
            int rank = 0;
            foreach (var kv in ratings.OrderByDescending(kv => { try { return Convert.ToInt64(kv.Value); } catch { return 0L; } }))
            {
                object rn; names.TryGetValue(kv.Key, out rn);
                long r = 0; try { r = Convert.ToInt64(kv.Value); } catch { }
                lvRatings.Items.Add(Row((++rank).ToString(), PlayerName(kv.Key), Convert.ToString(rn ?? ""), r.ToString()));
            }
            lvRatings.EndUpdate();
            ratingsCard.SetNote(rank == 0 ? "no multiplayer races yet" : rank + " players");
        }

        // ------------------------------------------------------------------ server settings
        // config\panel.json (owned by this panel): environment switches passed to the services when this panel
        // starts or restarts them. Services started some other way (retr0_server.cmd by hand) use their defaults.
        readonly NumericUpDown numPackSales = new NumericUpDown(), numRecSales = new NumericUpDown();
        readonly ThemedList lvVars = new ThemedList(), lvRecDefaults = new ThemedList(), lvIps = new ThemedList();
        Hint varsHint, envHint;
        static readonly string[] PanelEnvKeys = { "RETR0_PACK_SALES", "RETR0_REC_SALES" };
        static readonly string[,] RecDefaults =
        {
            { "RecPacksEnabled", "1", "rec packs are offered" },
            { "RecPacksMaxCurrentOffers", "3", "offers shown at once" },
            { "RecPackMaxPotentialOffers", "25", "offers the game picks from" },
            { "RecPacksOfferTimeout", "28800", "seconds an offer lasts (8 hours)" },
            { "RecPacksKeepOfferUntilSold", "1", "an offer stays until bought" },
            { "RecPackStreamTriggerPercent", "15", "progress (%) that triggers a new offer" },
        };
        string PanelJsonPath { get { return Path.Combine(root, "config", "panel.json"); } }

        Dictionary<string, string> PanelEnv()
        {
            var env = new Dictionary<string, string>();
            var d = D(Get(D(ReadJsonFile(PanelJsonPath)), "env", null));
            foreach (var k in PanelEnvKeys)
            {
                object v;
                if (d.TryGetValue(k, out v) && v != null && Regex.IsMatch(Convert.ToString(v), @"^\d{1,3}$")) env[k] = Convert.ToString(v);
            }
            return env;
        }

        Page SettingsPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Server settings", "Switches this panel passes to the services · config\\panel.json"));

            var env = new Card("Sales switches", "apply on Start / Restart from this panel");
            var f = env.Add(Flow());
            AddField(f, "Pack sales", numPackSales, 40);
            AddField(f, "Rec sales", numRecSales, 33);
            var cur = PanelEnv(); string v;
            numPackSales.Value = cur.TryGetValue("RETR0_PACK_SALES", out v) ? Math.Min(40, int.Parse(v)) : 40;
            numRecSales.Value = cur.TryGetValue("RETR0_REC_SALES", out v) ? Math.Min(33, int.Parse(v)) : 0;
            var f2 = env.Add(Flow());
            Btn(f2, "Save", G.Check, BtnKind.Primary, delegate { SavePanelEnv(); });
            Btn(f2, "Save and restart server", G.Restart, BtnKind.Normal, delegate { if (SavePanelEnv()) ServerCommand("restart" + SyncArg(), "Restart server"); });
            Btn(f2, "Defaults", G.Undo, BtnKind.Normal, delegate { numPackSales.Value = 40; numRecSales.Value = 0; });
            envHint = env.Add(new Hint(""));
            UpdateEnvHint();

            var net = new Card("Network", "for LAN mode");
            foreach (var c in new[] { "Address", "Adapter" }) lvIps.Columns.Add(c, c == "Address" ? Ui.P(120) : Ui.P(150));
            lvIps.Height = Ui.P(26) * 4 + Ui.P(14);
            net.Add(lvIps);
            var nf = net.Add(Flow());
            Btn(nf, "Refresh", G.Restart, BtnKind.Chip, delegate { LoadIps(); });
            Btn(nf, "Copy address", G.Copy, BtnKind.Chip, delegate
            {
                var it = lvIps.SelectedItems.Count > 0 ? lvIps.SelectedItems[0] : lvIps.Items.Count > 0 ? lvIps.Items[0] : null;
                if (it != null) try { Clipboard.SetText(it.Text); Feed("Copied " + it.Text, FeedKind.Info); } catch { }
            });
            net.Add(new Hint("LAN mode (Server page) lets phones and tablets on your home network reach this PC. They use the PC's " +
                             "Wi-Fi or Ethernet address listed here."));
            p.AddRow(false, 7, env, 5, net);

            var vars = new Card("Server variables", "read-only");
            foreach (var c in new[] { "Name", "Value" }) lvVars.Columns.Add(c, c == "Name" ? Ui.P(200) : Ui.P(120));
            lvVars.Height = Ui.P(26) * 4 + Ui.P(14);
            vars.Add(lvVars);
            varsHint = vars.Add(new Hint("Not loaded yet."));
            Btn(vars.Add(Flow()), "Refresh", G.Restart, BtnKind.Chip, delegate { LoadServerVars(); });

            var defs = new Card("Rec pack defaults", "the game's built-in values, for reference");
            foreach (var c in new[] { "Variable", "Default", "Meaning" })
                lvRecDefaults.Columns.Add(c, c == "Variable" ? Ui.P(220) : c == "Default" ? Ui.P(70) : Ui.P(200));
            for (int i = 0; i < RecDefaults.GetLength(0); i++) lvRecDefaults.Items.Add(Row(RecDefaults[i, 0], RecDefaults[i, 1], RecDefaults[i, 2]));
            defs.Add(lvRecDefaults); defs.FillRow = lvRecDefaults; defs.FillMin = Ui.P(190);
            p.AddRow(true, 5, vars, 7, defs);
            return p;
        }

        void UpdateEnvHint()
        {
            var cur = PanelEnv();
            envHint.Text = (cur.Count == 0 ? "Saved: nothing (the services use their defaults: 40 pack sales, rec sales off)."
                                           : "Saved: " + string.Join(", ", cur.Select(kv => kv.Key + "=" + kv.Value)) + ".") +
                           " Pack sales per week (RETR0_PACK_SALES, 0-40; 0 turns them off) and rec pack sales per week (RETR0_REC_SALES, 0-33). Rec pack sales are experimental (the store did not show them in testing).";
        }

        bool SavePanelEnv()
        {
            numStoreSales.Value = numPackSales.Value;
            try
            {
                var d = D(ReadJsonFile(PanelJsonPath));
                d["env"] = new Dictionary<string, object> { { "RETR0_PACK_SALES", ((int)numPackSales.Value).ToString() },
                                                            { "RETR0_REC_SALES", ((int)numRecSales.Value).ToString() } };
                Directory.CreateDirectory(Path.GetDirectoryName(PanelJsonPath));
                string tmp = PanelJsonPath + ".tmp";
                File.WriteAllText(tmp, Json.Serialize(d), new UTF8Encoding(false));
                if (File.Exists(PanelJsonPath)) File.Replace(tmp, PanelJsonPath, PanelJsonPath + ".bak"); else File.Move(tmp, PanelJsonPath);
                Feed("Saved server settings (apply on the next Start / Restart)", FeedKind.Good);
                UpdateEnvHint();
                return true;
            }
            catch (Exception e) { Log("! could not save config\\panel.json: " + e.Message); Feed("Could not save settings", FeedKind.Bad); return false; }
        }

        void LoadServerVars()
        {
            AdminGet("server_variables", (data, err) =>
            {
                lvVars.BeginUpdate(); lvVars.Items.Clear();
                var d = D(data);
                foreach (var kv in d.OrderBy(kv => kv.Key)) lvVars.Items.Add(Row(kv.Key, Convert.ToString(kv.Value)));
                lvVars.EndUpdate();
                varsHint.Text = err != null ? "Could not load: " + err + "."
                              : d.Count == 0 ? "None set: the game uses its built-in defaults (see the table on the right)."
                              : d.Count + " variables sent to the game at sync.";
            });
        }

        void LoadIps()
        {
            lvIps.BeginUpdate(); lvIps.Items.Clear();
            try
            {
                foreach (var ni in NetworkInterface.GetAllNetworkInterfaces())
                {
                    if (ni.OperationalStatus != OperationalStatus.Up || ni.NetworkInterfaceType == NetworkInterfaceType.Loopback) continue;
                    foreach (var ua in ni.GetIPProperties().UnicastAddresses)
                        if (ua.Address.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork)
                            lvIps.Items.Add(Row(ua.Address.ToString(), ni.Name));
                }
            }
            catch (Exception e) { Log("! network list: " + e.Message); }
            lvIps.EndUpdate();
        }

        // ------------------------------------------------------------------ overview: store & players card
        StateLine ovStore; Hint ovStoreHint;

        Card OverviewStoreCard()
        {
            var c = new Card("Store & players", null);
            ovStore = c.Add(new StateLine());
            ovStoreHint = c.Add(new Hint("Players seen in the last 24 h: … · Rec pack sales: …"));
            var f = c.Add(Flow());
            Btn(f, "Store & sales", G.Info, BtnKind.Normal, delegate { ShowPage("st"); });
            Btn(f, "Players", G.Devices, BtnKind.Normal, delegate { ShowPage("pl"); });
            return c;
        }

        void UpdateOverviewStore()
        {
            if (ovStore == null) return;
            if (lastSales == null) ovStore.Set(Theme.T.Mut, "Sales unknown", "start the server With sync");
            else
            {
                int n = A(Get(lastSales, "sales", null)).Count();
                ovStore.Set(n > 0 ? Theme.T.Ok : Theme.T.Warn, n + " pack sales", "until " + UnixDate(N(lastSales, "end")) + " UTC");
            }
            long day = (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds - 86400;
            int seen = players.Count(pl => pl.LastSeen >= day);
            int rec = lastSales == null ? 0 : A(Get(lastSales, "rec_sales", null)).Count();
            ovStoreHint.Text = "Players seen in the last 24 h: " + seen + " · Rec pack sales: " + (lastSales == null ? "unknown" : rec > 0 ? "on (" + rec + ")" : "off");
        }

        Page FilesPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Files", "Double-click a file to edit it (it never runs) · restart the server afterwards"));
            var card = new Card(null, null);
            var f = card.Add(Flow());
            foreach (var d in new[] { "services", "tools", "config", "runtime", "backups", @"client\apk" })
            {
                string dir = d;
                Btn(f, dir + "\\", G.Folder, BtnKind.Chip, delegate { Explore(Path.Combine(root, dir)); }).Margin = new Padding(0, 0, Ui.P(6), Ui.P(8));
            }
            txtFileFilter.Width = Ui.P(200); txtFileFilter.BorderStyle = BorderStyle.FixedSingle; txtFileFilter.Font = Ui.Body;
            txtFileFilter.Margin = new Padding(Ui.P(10), Math.Max(0, (Ui.P(30) - txtFileFilter.Height) / 2), 0, Ui.P(8));
            txtFileFilter.TextChanged += delegate { ApplyFileFilter(); };
            f.Controls.Add(txtFileFilter);

            lvFiles.TypeTags = true; lvFiles.MutedColumn = 3;
            lvFiles.Columns.Add("File", Ui.P(400)); lvFiles.Columns.Add("Size", Ui.P(80), HorizontalAlignment.Right);
            lvFiles.Columns.Add("Modified", Ui.P(140)); lvFiles.Columns.Add("What", Ui.P(320));
            lvFiles.DoubleClick += delegate
            {
                if (lvFiles.SelectedItems.Count > 0) OpenForEdit(Path.Combine(root, lvFiles.SelectedItems[0].Text));
            };
            fileMenu.Items.Add("Edit", null, delegate { if (lvFiles.SelectedItems.Count > 0) OpenForEdit(Path.Combine(root, lvFiles.SelectedItems[0].Text)); });
            fileMenu.Items.Add("Show in folder", null, delegate { if (lvFiles.SelectedItems.Count > 0) ShowInFolder(Path.Combine(root, lvFiles.SelectedItems[0].Text)); });
            fileMenu.Renderer = new MenuRenderer();
            lvFiles.ContextMenuStrip = fileMenu;
            card.Add(lvFiles); card.FillRow = lvFiles; card.FillMin = Ui.P(200);
            p.AddRow(true, 12, card);
            return p;
        }

        Page LogsPage()
        {
            var p = new Page();
            p.AddRow(false, 12, new PageTitle("Logs", "Read-only view of runtime\\ · open it in your editor for the whole file"));
            var card = new Card(null, null);
            var f = card.Add(Flow());
            cboLog.Width = Ui.P(220);
            foreach (var n in new[] { "sync.log", "cdn.out.log", "cdn.err.log", "sync.err.log", "dns.out.log", "dns.err.log" })
                cboLog.Items.Add(n);
            cboLog.SelectedIndex = 0;
            cboLog.SelectedIndexChanged += delegate { LoadLog(); };
            cboLog.Margin = new Padding(0, Math.Max(0, (Ui.P(32) - cboLog.Height) / 2), Ui.P(14), Ui.P(8));
            f.Controls.Add(cboLog);
            f.Controls.Add(chkFollow);
            txtHighlight.Width = Ui.P(180); txtHighlight.BorderStyle = BorderStyle.FixedSingle; txtHighlight.Font = Ui.Body;
            txtHighlight.Margin = new Padding(0, Math.Max(0, (Ui.P(32) - txtHighlight.Height) / 2), Ui.P(14), Ui.P(8));
            txtHighlight.TextChanged += delegate { LoadLog(); };
            f.Controls.Add(txtHighlight);
            chkWrap.CheckedChanged += delegate { logView.WordWrap = chkWrap.Checked; };
            f.Controls.Add(chkWrap);
            Btn(f, "Open in editor", G.Edit, BtnKind.Normal, delegate { OpenForEdit(Path.Combine(root, "runtime", cboLog.Text)); });

            logView.ReadOnly = true; logView.ScrollBars = RichTextBoxScrollBars.Both; logView.WordWrap = false; logView.DetectUrls = false;
            logView.BorderStyle = BorderStyle.None; logView.Font = Ui.MonoSmall;
            logView.BackColor = Theme.ConBg; logView.ForeColor = Theme.ConInk;
            var logBox = new Panel { BackColor = Theme.ConBg, Padding = new Padding(Ui.P(10), Ui.P(6), 0, 0) };
            logView.Dock = DockStyle.Fill;
            logBox.Controls.Add(logView);
            card.Add(logBox); card.FillRow = logBox; card.FillMin = Ui.P(200);
            logInfo.Font = Ui.Small; logInfo.Text = " ";
            card.Add(logInfo);
            p.AddRow(true, 12, card);
            return p;
        }

        // ------------------------------------------------------------------ theme
        void ApplyTheme(bool dark)
        {
            Theme.T = dark ? Theme.DarkTheme : Theme.LightTheme;
            ApplyColors();
            ApplyNativeTheme();
            Invalidate(true);
        }

        void ApplyColors()
        {
            var t = Theme.T;
            BackColor = t.Bg; ForeColor = t.Ink;
            header.BackColor = t.Hdr; header.ForeColor = t.Ink;
            rail.BackColor = t.Rail; rail.ForeColor = t.Ink;
            host.BackColor = t.Bg;
            split.BackColor = t.Line; split.Panel1.BackColor = t.Bg; split.Panel2.BackColor = t.Hdr;
            dockBar.BackColor = t.Hdr; dockBar.ForeColor = t.Ink;
            toast.BackColor = t.Card; toast.ForeColor = t.Ink;
            foreach (var p in pages.Values) { p.BackColor = t.Bg; p.ForeColor = t.Ink; }
            fileMenu.BackColor = t.Card; fileMenu.ForeColor = t.Ink;
            Walk(this);
        }

        static void Walk(Control parent)
        {
            var t = Theme.T;
            foreach (Control c in parent.Controls)
            {
                var card = c as Card;
                if (card != null) { card.BackColor = card.Danger ? Theme.Mix(t.Card, t.Bad, t.Dark ? 0.07 : 0.04) : t.Card; card.ForeColor = t.Ink; }
                else if (c is Hint) c.ForeColor = t.Mut;
                else if (c is TextBox || c is NumericUpDown || c is ComboBox) { c.BackColor = t.Input; c.ForeColor = t.Ink; }
                else if (c is ListView || c is ListBox) { c.BackColor = t.Card; c.ForeColor = t.Ink; }
                Walk(c);
            }
        }

        void ApplyNativeTheme()
        {
            if (!IsHandleCreated) return;
            bool dark = Theme.T.Dark;
            Native.DarkTitleBar(this, dark);
            foreach (Control c in new Control[] { lvGifts, lvFiles, lvServices, lvRecent, lvDevices, feed, output, logView })
                Native.Scrollbars(c, dark);
            foreach (var p in pages.Values) Native.Scrollbars(p, dark);
            Native.Cue(txtFileFilter, "Filter files…");
            Native.Cue(txtHighlight, "Highlight text…");
        }

        static Image LoadLogo()
        {
            try { return Image.FromStream(new MemoryStream(Convert.FromBase64String(LogoPng))); }   // the stream must stay open
            catch { return null; }
        }

        static Icon MakeIcon(Image logo)
        {
            if (logo == null) return null;
            try
            {
                var bmp = new Bitmap(64, 64);
                using (var g = Graphics.FromImage(bmp))
                {
                    g.Clear(Color.FromArgb(11, 14, 18));
                    g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                    float h = 62f * logo.Height / logo.Width;
                    g.DrawImage(logo, 1f, (64 - h) / 2f, 62f, h);
                }
                return Icon.FromHandle(bmp.GetHicon());
            }
            catch { return null; }
        }

        // ------------------------------------------------------------------ output dock
        void ToggleDock()
        {
            try
            {
                if (!dockCollapsed)
                {
                    dockSaved = split.SplitterDistance;
                    split.SplitterDistance = Math.Max(split.Panel1MinSize, split.Height - split.SplitterWidth - dockBar.Height);
                }
                else split.SplitterDistance = Math.Max(split.Panel1MinSize, Math.Min(dockSaved, split.Height - split.SplitterWidth - Ui.P(120)));
            }
            catch { }
            dockCollapsed = !dockCollapsed;
            btnCollapse.Text = dockCollapsed ? "Expand" : "Collapse";
            btnCollapse.Glyph = dockCollapsed ? G.Up : G.Down;
            btnCollapse.Fit();
        }

        void UpdateDock()
        {
            if (InvokeRequired) { try { BeginInvoke((Action)UpdateDock); } catch { } return; }
            bool busy = Thread.VolatileRead(ref running) > 0;
            dockBar.Busy = busy;
            dockBar.Status = busy ? "Running: " + lastStarted + (running > 1 ? "  (+" + (running - 1) + " more)" : "") : lastFinished;
            spinTimer.Enabled = busy;
            dockBar.Invalidate();
        }

        // ------------------------------------------------------------------ toast + activity
        void Feed(string text, FeedKind kind)
        {
            if (InvokeRequired) { try { BeginInvoke((Action<string, FeedKind>)Feed, text, kind); } catch { } return; }
            if (feed != null) feed.Push(new FeedItem { When = DateTime.Now, Text = text, Kind = kind });
        }

        void ShowToast(string title, string body, string log)
        {
            toast.Title = title; toast.Body = body; toastLog = log;
            PlaceToast();
            toast.Visible = true; toast.BringToFront(); toast.Invalidate();
            toastTimer.Stop(); toastTimer.Start();
        }

        void HideToast() { toastTimer.Stop(); toast.Visible = false; }

        void PlaceToast()
        {
            toast.Location = new Point(Math.Max(0, host.ClientSize.Width - toast.Width - Ui.P(18)),
                                       Math.Max(0, host.ClientSize.Height - toast.Height - Ui.P(18)));
        }

        void ShowLog(string name)
        {
            ShowPage("lg");
            int i = cboLog.Items.IndexOf(name);
            if (i >= 0 && cboLog.SelectedIndex != i) cboLog.SelectedIndex = i; else LoadLog();
        }

        // ------------------------------------------------------------------ status
        void RefreshStatus()
        {
            var listeners = IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners();
            var tcp = new HashSet<int>(listeners.Where(e => IPAddress.IsLoopback(e.Address) || e.Address.Equals(IPAddress.Any)).Select(e => e.Port));
            lanOn = listeners.Any(e => e.Port == 8780 && e.Address.Equals(IPAddress.Any));
            lanIps = lanOn ? string.Join(", ", PrivateIPv4()) : "";
            if (!modeSynced && AlivePid("cdn") > 0)
            {   // start the switches from what is actually running, so Restart keeps the same mode
                modeSynced = true;
                chkLan.Checked = lanOn;
                chkSync.Checked = AlivePid("sync") > 0;
            }
            var udp = new HashSet<int>(IPGlobalProperties.GetIPGlobalProperties().GetActiveUdpListeners()
                                       .Where(e => IPAddress.IsLoopback(e.Address) || e.Address.Equals(IPAddress.Any)).Select(e => e.Port));
            bool wasRunning = svcs[0].On && svcs[1].On;
            bool expected = (DateTime.Now - lastServerCommand).TotalSeconds < 30;
            var unexpected = new List<Svc>();
            foreach (var s in svcs)
            {
                int pid = AlivePid(s.Key);
                bool on = pid > 0 && (s.Key == "dns" ? udp.Contains(53) : s.Key == "mp" ? udp.Contains(60000)
                                                          : tcp.Contains(s.Key == "cdn" ? 8780 : 8781));
                if (on && (!s.On || s.Pid != pid))
                {
                    s.Since = DateTime.Now;
                    try { s.Since = Process.GetProcessById(pid).StartTime; } catch { }
                }
                if (statusKnown && s.On && !on && !expected) unexpected.Add(s);
                s.On = on; s.Pid = on ? pid : 0;
            }
            bool nowRunning = svcs[0].On && svcs[1].On;
            if (statusKnown && wasRunning && !nowRunning) { stoppedAt = DateTime.Now; if (unexpected.Count == 0) Feed("Server stopped", FeedKind.Quiet); }
            if (statusKnown && !wasRunning && nowRunning) Feed("Server running" + (svcs[2].On ? " with sync" : " without sync"), FeedKind.Good);
            foreach (var s in unexpected) Feed(s.Short + " stopped unexpectedly", FeedKind.Bad);
            if (unexpected.Count == 1)
                ShowToast(unexpected[0].Short + " stopped unexpectedly", DateTime.Now.ToString("HH:mm") + " · it was running a moment ago. " +
                          "See " + unexpected[0].Log + ".", unexpected[0].Log);
            else if (unexpected.Count > 1)
                ShowToast(unexpected.Count + " services stopped unexpectedly", DateTime.Now.ToString("HH:mm") + " · " +
                          string.Join(", ", unexpected.Select(s => s.Short)) + ". See their logs.", unexpected[0].Log);
            statusKnown = true;

            if (!adbBusy)
            {
                adbBusy = true;
                ThreadPool.QueueUserWorkItem(delegate
                {
                    // `adb get-state` fails when a phone and the emulator are both connected ("more than one
                    // device"), so read `adb devices` and prefer the emulator. With several devices, point this
                    // process's ANDROID_SERIAL at it so client.cmd and the save tools started from here use it too.
                    string list = RunCapture("adb", "devices", 3000);
                    var ready = new List<string>();
                    if (list != null)
                        foreach (string line in list.Split('\n').Skip(1))
                        {
                            string[] f = line.Trim().Split(new[] { '\t', ' ' }, StringSplitOptions.RemoveEmptyEntries);
                            if (f.Length >= 2 && f[1] == "device") ready.Add(f[0]);
                        }
                    string emu = ready.FirstOrDefault(d => d.StartsWith("emulator-"));
                    if (ready.Count > 1 && emu != null && string.IsNullOrEmpty(userSerial))
                        Environment.SetEnvironmentVariable("ANDROID_SERIAL", emu);
                    bool ok = emu != null || ready.Count == 1;
                    string text = list == null ? "no adb / no device"
                        : emu != null ? (ready.Count > 1 ? "device (" + emu + ", " + (ready.Count - 1) + " other)" : "device")
                        : ready.Count == 1 ? "device (" + ready[0] + ")"
                        : ready.Count > 1 ? "several devices, no emulator" : "no device";
                    try { BeginInvoke((Action)delegate { SetEmulator(ok, text); }); } catch { }
                    adbBusy = false;
                });
            }
            UpdateStatusViews();
            LoadGiftsIfChanged();
            if (currentPage == "sv") LoadDevices();
        }

        static IEnumerable<string> PrivateIPv4()
        {
            var list = new List<string>();
            try
            {
                foreach (var ni in NetworkInterface.GetAllNetworkInterfaces())
                {
                    if (ni.OperationalStatus != OperationalStatus.Up) continue;
                    foreach (var a in ni.GetIPProperties().UnicastAddresses)
                    {
                        if (a.Address.AddressFamily != System.Net.Sockets.AddressFamily.InterNetwork) continue;
                        var b = a.Address.GetAddressBytes();
                        if (b[0] == 10 || (b[0] == 192 && b[1] == 168) || (b[0] == 172 && b[1] >= 16 && b[1] <= 31)) list.Add(a.Address.ToString());
                    }
                }
            }
            catch { }
            return list;
        }

        // LAN devices: distinct non-loopback clients in the cdn service's request log (last 512 KB).
        void LoadDevices()
        {
            var seen = new Dictionary<string, string[]>();   // ip -> [last time, count, last request]
            string path = Path.Combine(root, @"runtime\recorder\requests.jsonl");
            try
            {
                string text;
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    long start = Math.Max(0, fs.Length - 512 * 1024);
                    fs.Seek(start, SeekOrigin.Begin);
                    using (var sr = new StreamReader(fs, Encoding.UTF8)) text = sr.ReadToEnd();
                }
                var js = new JavaScriptSerializer();
                foreach (var line in text.Split('\n'))
                {
                    if (line.Length < 2 || line[0] != '{') continue;
                    Dictionary<string, object> r;
                    try { r = (Dictionary<string, object>)js.DeserializeObject(line); } catch { continue; }
                    string ip = Convert.ToString(Get(r, "client", ""));
                    if (ip.Length == 0 || ip == "127.0.0.1" || ip == "::1") continue;
                    string[] v;
                    if (!seen.TryGetValue(ip, out v)) { v = new[] { "", "0", "" }; seen[ip] = v; }
                    v[0] = Convert.ToString(Get(r, "time", "")).Replace("T", " ");
                    v[1] = (int.Parse(v[1]) + 1).ToString();
                    v[2] = Convert.ToString(Get(r, "method", "")) + " " + Convert.ToString(Get(r, "path", "")) + " -> " + Convert.ToString(Get(r, "status", ""));
                }
            }
            catch { }
            lvDevices.BeginUpdate();
            lvDevices.Items.Clear();
            foreach (var kv in seen.OrderByDescending(x => x.Value[0]))
            {
                var it = new ListViewItem(kv.Key);
                it.SubItems.Add(kv.Value[0]); it.SubItems.Add(kv.Value[1]); it.SubItems.Add(kv.Value[2]);
                lvDevices.Items.Add(it);
            }
            if (seen.Count == 0)
            {
                var it = new ListViewItem(lanOn ? "none yet" : "LAN mode is off") { Name = "dim" };
                it.SubItems.Add(""); it.SubItems.Add(""); it.SubItems.Add("");
                lvDevices.Items.Add(it);
            }
            lvDevices.EndUpdate();
            lvDevices.FitLastColumn();
        }

        void SetEmulator(bool ok, string state)
        {
            if (emuKnown && ok != emuOn) Feed(ok ? "Emulator connected" : "Emulator disconnected", ok ? FeedKind.Good : FeedKind.Quiet);
            emuKnown = true; emuOn = ok; emuState = state;
            UpdateStatusViews();
        }

        int AlivePid(string name)
        {
            try
            {
                int pid = int.Parse(File.ReadAllText(Path.Combine(root, "runtime", name + ".pid")).Trim());
                return Process.GetProcessById(pid).HasExited ? 0 : pid;
            }
            catch { return 0; }
        }

        bool PidAlive(string name) { return AlivePid(name) > 0; }

        static string Ago(TimeSpan d)
        {
            if (d.TotalMinutes < 1) return "less than a minute";
            if (d.TotalHours < 1) return (int)d.TotalMinutes + " min";
            if (d.TotalDays < 1) return (int)d.TotalHours + " h " + d.Minutes + " min";
            return (int)d.TotalDays + " d " + d.Hours + " h";
        }

        void UpdateStatusViews()
        {
            var t = Theme.T;
            bool dns = svcs[0].On, cdn = svcs[1].On, sync = svcs[2].On, running = dns && cdn, any = dns || cdn || sync;
            DateTime since = running ? (svcs[0].Since < svcs[1].Since ? svcs[0].Since : svcs[1].Since) : DateTime.Now;
            string up = Ago(DateTime.Now - since);

            header.Known = statusKnown; header.EmuKnown = emuKnown;
            header.Lights[0] = dns; header.Lights[1] = cdn; header.Lights[2] = sync; header.Lights[3] = emuOn;
            string missing = string.Join(", ", svcs.Where(s => !s.On && (s.Key != "mp" || sync)).Select(s => s.Short));
            if (!statusKnown) { header.PillText = "Checking…"; header.PillDetail = ""; header.PillColor = t.Dim; }
            else if (running) { header.PillText = "Server running"; header.PillDetail = "· up " + up + (sync ? " · with sync" : " · without sync") + (lanOn ? " · LAN " + lanIps : ""); header.PillColor = t.Ok; }
            else if (any) { header.PillText = "Server partly running"; header.PillDetail = "· not running: " + missing; header.PillColor = t.Warn; }
            else { header.PillText = "Server stopped"; header.PillDetail = stoppedAt != DateTime.MinValue ? "· stopped " + stoppedAt.ToString("HH:mm") : ""; header.PillColor = t.Bad; }
            header.Invalidate();

            if (running) ovServer.Set(t.Ok, "Running", "since " + since.ToString("HH:mm") + " · up " + up + (sync ? " · with sync" : " · without sync") + (lanOn ? " · LAN " + lanIps : ""));
            else if (any) ovServer.Set(t.Warn, "Partly running", "not running: " + missing);
            else ovServer.Set(statusKnown ? t.Bad : t.Dim, statusKnown ? "Stopped" : "Checking…", statusKnown ? "Start it before playing" : "");
            ovEmu.Set(!emuKnown ? t.Dim : emuOn ? t.Ok : t.Bad, !emuKnown ? "Checking…" : emuOn ? "Connected" : "Not connected",
                      emuKnown ? "adb: " + emuState : "");

            tiles.Known = statusKnown;
            for (int i = 0; i < 3; i++)
            {
                var s = svcs[i];
                tiles.On[i] = s.On;
                string port = i == 1 ? ":8780" : i == 2 ? ":8781" : "";
                tiles.Detail[i] = s.On ? (port.Length > 0 ? port + " · " : "") + "pid " + s.Pid : (port.Length > 0 ? port + " closed" : "not running");
                var it = lvServices.Items[i];
                string state = !statusKnown ? "…" : s.On ? "running" : "stopped";
                string pid = s.On ? s.Pid.ToString() : "—", upSince = s.On ? s.Since.ToString("HH:mm") : "—";
                if (it.SubItems[1].Text != state) it.SubItems[1].Text = state;
                if (it.SubItems[3].Text != pid) it.SubItems[3].Text = pid;
                if (it.SubItems[4].Text != upSince) it.SubItems[4].Text = upSince;
            }
            {   // multiplayer row (not a tile)
                var s = svcs[3]; var it = lvServices.Items[3];
                string state = !statusKnown ? "…" : s.On ? "running" : sync ? "stopped" : "off (no sync)";
                if (it.SubItems[1].Text != state) it.SubItems[1].Text = state;
                it.SubItems[3].Text = s.On ? s.Pid.ToString() : "—";
                it.SubItems[4].Text = s.On ? s.Since.ToString("HH:mm") : "—";
                if (mpState != null)
                    mpState.Text = !statusKnown ? "Checking…" : s.On
                        ? "Running since " + s.Since.ToString("HH:mm") + " · pid " + s.Pid + " · UDP 60000 (master), 60001 (game), 60002 (lobby)" + (lanOn ? " · LAN " + lanIps : " · this PC only")
                        : sync ? "Stopped. Restart the server to start it." : "Off: multiplayer runs only With sync. Turn on With sync on the Server page, then Restart.";
            }
            tiles.On[3] = emuOn; tiles.Detail[3] = emuKnown ? "adb: " + emuState : "checking…";
            tiles.Invalidate();

            foreach (var b in startButtons) b.Kind = running ? BtnKind.Normal : BtnKind.Go;
            emuPage.SetHidden(serverBanner, !statusKnown || running);
        }

        // ------------------------------------------------------------------ running things
        void Log(string line)
        {
            if (InvokeRequired) { try { BeginInvoke((Action<string>)Log, line); } catch { } return; }
            Color c = Theme.ConInk;
            if (line.StartsWith("> ")) c = Theme.ConCmd;
            else if (line.StartsWith("! ")) c = Theme.ConErr;
            else if (line.StartsWith("< ")) c = line.Contains("(exit 0)") ? Theme.ConOk : Theme.ConErr;
            output.SelectionStart = output.TextLength;
            output.SelectionLength = 0;
            output.SelectionColor = c;
            output.AppendText(line + "\n");
            output.SelectionStart = output.TextLength;
            output.ScrollToCaret();
        }

        // Runs one of the package's .cmd wrappers (retr0_server.cmd, client.cmd) through cmd.exe.
        void RunScript(string script, string args, string title)
        {
            Start("cmd.exe", "/c \"\"" + Path.Combine(root, script) + "\" " + args + "\"", title);
        }

        void RunExe(string exe, string args, string title) { Start(exe, args, title); }

        void Start(string exe, string args, string title)
        {
            Log("");
            Log("> " + title + "   [" + DateTime.Now.ToString("HH:mm:ss") + "]");
            bool serverScript = args.IndexOf("retr0_server.cmd", StringComparison.OrdinalIgnoreCase) >= 0;
            var psi = new ProcessStartInfo(exe, args)
            {
                WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
            };
            // Server settings page (config\panel.json): switches for the services this panel starts.
            if (serverScript)
                foreach (var kv in PanelEnv()) { psi.EnvironmentVariables[kv.Key] = kv.Value; Log("  " + kv.Key + "=" + kv.Value); }
            try
            {
                var p = new Process { StartInfo = psi, EnableRaisingEvents = true };
                var clock = Stopwatch.StartNew();
                p.OutputDataReceived += (s, e) => { if (e.Data != null) Log(e.Data); };
                p.ErrorDataReceived += (s, e) => { if (e.Data != null && e.Data.Trim().Length > 0) Log("! " + e.Data); };
                // The server services inherit the output pipe and keep it open after the script ends, so "done" is
                // reported when the script process exits, not when its output closes.
                p.Exited += delegate
                {
                    int code = -1; try { code = p.ExitCode; } catch { }
                    double secs = clock.Elapsed.TotalSeconds;
                    Interlocked.Decrement(ref running);
                    if (serverScript) lastServerCommand = DateTime.Now;
                    Log("< " + title + " finished (exit " + code + ")   " + secs.ToString("0.0") + " s");
                    Feed(title + " finished · exit " + code + " · " + secs.ToString("0.0") + " s", code == 0 ? FeedKind.Good : FeedKind.Bad);
                    lastFinished = "Last: " + title + " · exit " + code + " · " + secs.ToString("0.0") + " s · " + DateTime.Now.ToString("HH:mm:ss");
                    UpdateDock();
                    try { BeginInvoke((Action)RefreshStatus); } catch { }
                };
                p.Start();
                Interlocked.Increment(ref running);
                lastStarted = title;
                UpdateDock();
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
            }
            catch (Exception e) { Log("! could not start " + exe + ": " + e.Message); Feed("Could not start " + title, FeedKind.Bad); }
        }

        // Interactive commands (install-fresh asks for YES) run in their own console window.
        void OpenConsole(string script, string args)
        {
            Feed("Opened console: " + script + " " + args, FeedKind.Info);
            Process.Start(new ProcessStartInfo("cmd.exe", "/k \"\"" + Path.Combine(root, script) + "\" " + args + "\"")
                { WorkingDirectory = root, UseShellExecute = true });
        }

        static string RunCapture(string exe, string args, int timeoutMs)
        {
            try
            {
                var p = Process.Start(new ProcessStartInfo(exe, args)
                    { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true });
                string s = p.StandardOutput.ReadToEnd();
                if (!p.WaitForExit(timeoutMs)) { try { p.Kill(); } catch { } return null; }
                return s;
            }
            catch { return null; }
        }

        void OpenForEdit(string path)
        {
            if (!File.Exists(path)) { Log("! not found: " + path); return; }
            // Never "open" a .py/.ps1/.cmd: that would RUN it. Use the "edit" verb, else Notepad.
            try { Process.Start(new ProcessStartInfo(path) { Verb = "edit", UseShellExecute = true }); }
            catch { Process.Start("notepad.exe", "\"" + path + "\""); }
        }

        void Explore(string dir)
        {
            if (!Directory.Exists(dir)) Directory.CreateDirectory(dir);
            Process.Start("explorer.exe", "\"" + dir + "\"");
        }

        static void ShowInFolder(string path) { Process.Start("explorer.exe", "/select,\"" + path + "\""); }

        // ------------------------------------------------------------------ gifts
        void SendCustomGift()
        {
            var query = new List<string>();
            var parts = new List<string>();
            if (numGold.Value > 0) { query.Add("gold=" + (long)numGold.Value); parts.Add(((long)numGold.Value).ToString("N0") + " Gold"); }
            if (numMoney.Value > 0) { query.Add("money=" + (long)numMoney.Value); parts.Add(((long)numMoney.Value).ToString("N0") + " R$"); }
            if (numMDollars.Value > 0) { query.Add("mdollars=" + (long)numMDollars.Value); parts.Add(((long)numMDollars.Value).ToString("N0") + " M$"); }
            foreach (var s in txtCars.Text.Split(new[] { ',', ';', ' ' }, StringSplitOptions.RemoveEmptyEntries))
            {
                int id;
                if (!int.TryParse(s.Trim(), out id) || id <= 0) { MessageBox.Show(this, "Car ids must be whole numbers, e.g. 383", "Custom gift"); return; }
                query.Add("car=" + id); parts.Add("car #" + id);
            }
            if (query.Count == 0) { MessageBox.Show(this, "Enter an amount or a car id first.", "Custom gift"); return; }
            if (txtMessage.Text.Trim().Length > 0) query.Add("message=" + Uri.EscapeDataString(txtMessage.Text.Trim()));
            if (MessageBox.Show(this, "Send " + string.Join(", ", parts) + "?\n\nCredited at once with a RETR0 popup the next " +
                "time the game starts.\n\nTo: " + Target().Label, "Custom gift", MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
            PostGift(string.Join("&", query), string.Join(", ", parts));
        }

        TargetItem Target()
        {
            string name = txtTargetName.Text.Trim();
            if (name.Length > 0) return new TargetItem { Query = "&to_name=" + Uri.EscapeDataString(name), Label = "the player named \"" + name + "\"" };
            return cboTarget.SelectedItem as TargetItem ?? new TargetItem { Query = "", Label = "the first game that connects" };
        }

        void PostGift(string query, string what)
        {
            var target = Target();
            query += target.Query; what += " to " + target.Label;
            Log("");
            Log("> Send gift: " + what);
            try
            {
                using (var wc = new WebClient())
                    Log("  queued: " + wc.UploadString("http://127.0.0.1:8781/retr0/admin/gift?" + query, ""));
                Feed("Gift sent: " + what, FeedKind.Accent);
            }
            catch (WebException e)
            {
                string body = "";
                if (e.Response != null) using (var sr = new StreamReader(e.Response.GetResponseStream())) body = sr.ReadToEnd();
                Log("! refused: " + e.Message + (body.Length > 0 ? " - " + body : "") +
                    (e.Response == null ? "  (is the server running with sync?)" : ""));
                Feed("Gift refused: " + what, FeedKind.Bad);
            }
            LoadGifts();
        }

        void SendGift()
        {
            var p = (Product)cboProduct.SelectedItem;
            if (MessageBox.Show(this, string.Format("Send {0:N0} {1} (product {2})?\n\nThe game receives it the next time it " +
                "starts. Gold: claim it from Notifications. R$/M$: credited at once with a popup.\n\nTo: " + Target().Label, p.Amount, p.Currency, p.Id),
                "Send gift", MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
            PostGift("product=" + p.Id, string.Format("{0:N0} {1} (product {2})", p.Amount, p.Currency, p.Id));
        }

        string GiftsPath { get { return Path.Combine(root, @"runtime\sync_data\state.json"); } }

        // Re-read state.json only when it changed (checked with the 4 s status refresh), for the badge and Overview.
        void LoadGiftsIfChanged()
        {
            try
            {
                var stamp = File.Exists(GiftsPath) ? File.GetLastWriteTimeUtc(GiftsPath) : DateTime.MinValue;
                if (stamp != giftStamp) LoadGifts(true);
            }
            catch { }
        }

        void LoadGifts() { LoadGifts(false); }

        void LoadGifts(bool quiet)
        {
            string path = GiftsPath;
            var rows = new List<GiftRow>();
            try
            {
                giftStamp = File.Exists(path) ? File.GetLastWriteTimeUtc(path) : DateTime.MinValue;
                string json;
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var sr = new StreamReader(fs)) json = sr.ReadToEnd();
                var state = (Dictionary<string, object>)new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.DeserializeObject(json);
                var prow = new List<PlayerRow>();
                object playersObj;
                if (state.TryGetValue("players", out playersObj) && playersObj is Dictionary<string, object>)
                    foreach (var kv in (Dictionary<string, object>)playersObj)
                    {
                        var pv = (Dictionary<string, object>)kv.Value;
                        prow.Add(new PlayerRow
                        {
                            Key = kv.Key, Name = Convert.ToString(Get(pv, "username", "")), Model = Convert.ToString(Get(pv, "model", "")),
                            Address = Convert.ToString(Get(pv, "address", "")), LastSeen = Convert.ToInt64(Get(pv, "last_seen", 0))
                        });
                    }
                object gl;
                if (state.TryGetValue("gifts", out gl) && ((Dictionary<string, object>)gl).ContainsKey("pending"))
                    foreach (Dictionary<string, object> g in (IEnumerable)((Dictionary<string, object>)gl)["pending"])
                    {
                        string t = Convert.ToString(Get(g, "target", ""));
                        foreach (var pr in prow) if (pr.Key == t) pr.Waiting++;
                    }
                players = prow.OrderByDescending(x => x.LastSeen).ToList();
                object giftsObj;
                if (state.TryGetValue("gifts", out giftsObj))
                {
                    var all = (Dictionary<string, object>)giftsObj;
                    var raw = new List<KeyValuePair<string, Dictionary<string, object>>>();
                    foreach (var status in new[] { "pending", "claimed", "held" })
                    {
                        object list;
                        if (all.TryGetValue(status, out list) && list is IEnumerable)
                            foreach (var g in (IEnumerable)list)
                                raw.Add(new KeyValuePair<string, Dictionary<string, object>>(status, (Dictionary<string, object>)g));
                    }
                    foreach (var kv in raw.OrderByDescending(x => Convert.ToInt64(Get(x.Value, "id", 0))))
                    {
                        var g = kv.Value;
                        string msg = Convert.ToString(Get(g, "message", ""));
                        string note = Convert.ToString(Get(g, "note", ""));
                        rows.Add(new GiftRow
                        {
                            Id = Convert.ToInt64(Get(g, "id", 0)),
                            Status = kv.Key == "claimed" ? "delivered" : kv.Key,
                            Product = Convert.ToString(Get(g, "product_id", "")),
                            Reward = msg.Length > 0 ? msg.Replace("Preservation grant: ", "")
                                : Convert.ToString(Get(g, "metadata", "")).Split(new[] { ", displayImage" }, StringSplitOptions.None)[0],
                            Queued = When(Get(g, "queued", null)),
                            Delivered = When(Get(g, "claimed", null)),
                            Note = "to " + PlayerLabel(Convert.ToString(Get(g, "target", "")), Convert.ToString(Get(g, "claimed_by", ""))) +
                                   " · " + Convert.ToString(Get(g, "source", "")) + (note.Length > 0 ? " - " + note : "")
                        });
                    }
                }
            }
            catch (FileNotFoundException) { }
            catch (DirectoryNotFoundException) { }
            catch (Exception e) { if (!quiet) Log("! could not read gifts: " + e.Message); return; }

            // activity feed: new gifts and status changes since the last read
            if (giftSeen != null)
                foreach (var g in rows)
                {
                    string old;
                    if (!giftSeen.TryGetValue(g.Id, out old)) Feed("Gift #" + g.Id + " queued · " + g.Reward, FeedKind.Accent);
                    else if (old != g.Status) Feed("Gift #" + g.Id + " " + g.Status + " · " + g.Reward, g.Status == "delivered" ? FeedKind.Good : FeedKind.Quiet);
                }
            giftSeen = rows.ToDictionary(g => g.Id, g => g.Status);
            gifts = rows;
            PopulateGifts();
            PopulatePlayers();
        }

        string PlayerLabel(string key, string claimedBy)
        {
            if (string.IsNullOrEmpty(key))
                return string.IsNullOrEmpty(claimedBy) ? "first game" : "first game (" + PlayerLabel(claimedBy, "") + ")";
            var p = players.FirstOrDefault(x => x.Key == key);
            if (p == null) return "player " + key;
            return p.Name.Length > 0 ? p.Name : (p.Model.Length > 0 ? p.Model : "player " + key) + (p.Address.Length > 0 ? " @ " + p.Address : "");
        }

        void PopulatePlayers()
        {
            lvPlayers.BeginUpdate();
            lvPlayers.Items.Clear();
            foreach (var p in players)
            {
                var it = new ListViewItem(p.Name.Length > 0 ? p.Name : "(no name yet)");
                it.SubItems.Add(p.Model);
                it.SubItems.Add(p.Address);
                it.SubItems.Add(When(p.LastSeen));
                it.SubItems.Add(p.Waiting.ToString());
                it.Tag = p.Key;
                if (p.Name.Length == 0) it.ForeColor = Theme.T.Mut;
                lvPlayers.Items.Add(it);
            }
            lvPlayers.EndUpdate();

            string keep = cboTarget.SelectedItem is TargetItem ? ((TargetItem)cboTarget.SelectedItem).Query : null;
            cboTarget.BeginUpdate();
            cboTarget.Items.Clear();
            cboTarget.Items.Add(new TargetItem { Query = "&to=all", Label = "Everyone (" + players.Count + " player" + (players.Count == 1 ? "" : "s") + ", one copy each)" });
            cboTarget.Items.Add(new TargetItem { Query = "", Label = "The first game that connects (old behaviour)" });
            foreach (var p in players)
                cboTarget.Items.Add(new TargetItem { Query = "&to=" + p.Key, Label = PlayerLabel(p.Key, "") + (p.Name.Length > 0 ? " · " + p.Model : "") });
            int idx = 0;
            for (int i = 0; i < cboTarget.Items.Count; i++) if (((TargetItem)cboTarget.Items[i]).Query == keep) idx = i;
            if (keep == null && players.Count == 1) idx = 2;          // only one player: send to them by default
            if (players.Count == 0 && keep == null) idx = 1;
            cboTarget.SelectedIndex = Math.Min(idx, cboTarget.Items.Count - 1);
            cboTarget.EndUpdate();
        }

        // ---- car picker: the list comes from runtime\sync_data\cars.json (tools: services\local_service\car_catalogue.py) ----
        string CarsPath { get { return Path.Combine(root, @"runtime\sync_data\cars.json"); } }

        void ChooseCars()
        {
            if (!File.Exists(CarsPath))
            {
                if (MessageBox.Show(this, "The car list has not been built yet.\n\nBuild it now from the game's car files on the " +
                    "emulator? (Only file names are read.)", "Choose cars", MessageBoxButtons.YesNo, MessageBoxIcon.Question) == DialogResult.Yes)
                    BuildCarList(true);
                return;
            }
            List<Dictionary<string, object>> cars;
            try
            {
                var doc = (Dictionary<string, object>)new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.DeserializeObject(File.ReadAllText(CarsPath));
                cars = ((object[])doc["cars"]).Cast<Dictionary<string, object>>().ToList();
            }
            catch (Exception e) { MessageBox.Show(this, "Could not read the car list: " + e.Message, "Choose cars"); return; }

            var chosen = new HashSet<int>();
            foreach (var s in txtCars.Text.Split(new[] { ',', ';', ' ' }, StringSplitOptions.RemoveEmptyEntries))
            { int id; if (int.TryParse(s.Trim(), out id)) chosen.Add(id); }

            using (var f = new Form
            {
                Text = "Choose cars (" + cars.Count + " in your game)", StartPosition = FormStartPosition.CenterParent, ShowInTaskbar = false,
                MinimizeBox = false, Font = Ui.Body, ClientSize = new Size(Ui.P(620), Ui.P(560)), BackColor = Theme.T.Card, ForeColor = Theme.T.Ink
            })
            {
                var search = new TextBox { Location = new Point(Ui.P(12), Ui.P(12)), Width = Ui.P(380), BorderStyle = BorderStyle.FixedSingle,
                                           BackColor = Theme.T.Input, ForeColor = Theme.T.Ink };
                var count = new Label { Location = new Point(Ui.P(404), Ui.P(14)), AutoSize = true, ForeColor = Theme.T.Mut };
                var list = new ListView { Location = new Point(Ui.P(12), Ui.P(46)), Size = new Size(Ui.P(596), Ui.P(452)), View = View.Details,
                                          CheckBoxes = true, FullRowSelect = true, HideSelection = false, BackColor = Theme.T.Card, ForeColor = Theme.T.Ink,
                                          Anchor = AnchorStyles.Top | AnchorStyles.Bottom | AnchorStyles.Left | AnchorStyles.Right };
                list.Columns.Add("Id", Ui.P(60), HorizontalAlignment.Right);
                list.Columns.Add("Car", Ui.P(500));
                var ok = new Button { Text = "Use selected", DialogResult = DialogResult.OK, Size = new Size(Ui.P(120), Ui.P(32)),
                                      Location = new Point(Ui.P(352), Ui.P(512)), Anchor = AnchorStyles.Bottom | AnchorStyles.Right };
                var cancel = new Button { Text = "Cancel", DialogResult = DialogResult.Cancel, Size = new Size(Ui.P(120), Ui.P(32)),
                                          Location = new Point(Ui.P(488), Ui.P(512)), Anchor = AnchorStyles.Bottom | AnchorStyles.Right };
                var rebuild = new Button { Text = "Rebuild list", Size = new Size(Ui.P(120), Ui.P(32)), Location = new Point(Ui.P(12), Ui.P(512)),
                                           Anchor = AnchorStyles.Bottom | AnchorStyles.Left };
                rebuild.Click += delegate { f.DialogResult = DialogResult.Retry; };
                bool filling = false;
                Action fill = delegate
                {
                    filling = true;
                    string q = search.Text.Trim().ToLowerInvariant();
                    list.BeginUpdate(); list.Items.Clear();
                    foreach (var c in cars)
                    {
                        int id = Convert.ToInt32(c["id"]); string name = Convert.ToString(c["name"]);
                        if (q.Length > 0 && name.ToLowerInvariant().IndexOf(q, StringComparison.Ordinal) < 0 && id.ToString() != q) continue;
                        var it = new ListViewItem(id.ToString()) { Tag = id, Checked = chosen.Contains(id) };
                        it.SubItems.Add(name);
                        list.Items.Add(it);
                    }
                    list.EndUpdate();
                    count.Text = list.Items.Count + " shown · " + chosen.Count + " chosen";
                    filling = false;
                };
                list.ItemChecked += (s, e) =>
                {
                    if (filling) return;
                    int id = (int)e.Item.Tag;
                    if (e.Item.Checked) chosen.Add(id); else chosen.Remove(id);
                    count.Text = list.Items.Count + " shown · " + chosen.Count + " chosen";
                };
                search.TextChanged += delegate { fill(); };
                f.Controls.AddRange(new Control[] { search, count, list, ok, cancel, rebuild });
                f.AcceptButton = ok; f.CancelButton = cancel;
                fill();
                var r = f.ShowDialog(this);
                if (r == DialogResult.Retry) { BuildCarList(true); return; }
                if (r != DialogResult.OK) return;
                if (chosen.Count > 20) { MessageBox.Show(this, "Choose at most 20 cars per gift.", "Choose cars"); return; }
                txtCars.Text = string.Join(", ", chosen.OrderBy(x => x));
            }
        }

        void BuildCarList(bool openAfter)
        {
            string py = Path.Combine(root, @"python\Scripts\python.exe");
            string tool = Path.Combine(root, @"services\local_service\car_catalogue.py");
            Log(""); Log("> Build car list from the emulator   [" + DateTime.Now.ToString("HH:mm:ss") + "]");
            ThreadPool.QueueUserWorkItem(delegate
            {
                string outp = RunCapture(py, "-I " + Q(tool) + " --out " + Q(CarsPath) + " --from-device", 90000) ?? "";
                try
                {
                    BeginInvoke((Action)delegate
                    {
                        bool ok = outp.Contains("\"ok\": true");
                        Log((ok ? "  " : "! ") + outp.Trim());
                        Feed(ok ? "Car list built" : "Car list failed", ok ? FeedKind.Good : FeedKind.Bad);
                        if (ok && openAfter) ChooseCars();
                        else if (!ok) MessageBox.Show(this, "Could not build the car list. Is the emulator running with the game installed?\n\n" + outp.Trim(), "Choose cars");
                    });
                }
                catch { }
            });
        }

        static ListViewItem GiftItem(GiftRow g, bool full)
        {
            var it = new ListViewItem(g.Id.ToString());
            it.SubItems.Add(g.Status);
            if (full) it.SubItems.Add(g.Product);
            it.SubItems.Add(g.Reward);
            it.SubItems.Add(g.Queued);
            if (full) { it.SubItems.Add(g.Delivered); it.SubItems.Add(g.Note); }
            it.ToolTipText = g.Reward + (g.Note.Length > 0 ? "\n" + g.Note : "");
            if (g.Status == "held") it.Name = "dim";
            return it;
        }

        void PopulateGifts()
        {
            lvGifts.BeginUpdate();
            lvGifts.Items.Clear();
            foreach (var g in gifts) if (giftFilter == "all" || g.Status == giftFilter) lvGifts.Items.Add(GiftItem(g, true));
            lvGifts.EndUpdate();
            lvGifts.FitLastColumn();
            lvRecent.BeginUpdate();
            lvRecent.Items.Clear();
            foreach (var g in gifts.Take(3)) lvRecent.Items.Add(GiftItem(g, false));
            lvRecent.EndUpdate();
            lvRecent.FitLastColumn();
            UpdateGiftChips();
        }

        void UpdateGiftChips()
        {
            int pending = gifts.Count(g => g.Status == "pending");
            foreach (var kv in giftChips)
            {
                int n = kv.Key == "all" ? gifts.Count : gifts.Count(g => g.Status == kv.Key);
                string text = char.ToUpper(kv.Key[0]) + kv.Key.Substring(1) + "  " + n;
                if (kv.Value.Text != text) { kv.Value.Text = text; kv.Value.Fit(); }
                kv.Value.Selected = kv.Key == giftFilter;
            }
            if (giftsCard != null) giftsCard.SetNote(gifts.Count + " total · " + pending + " pending");
            foreach (var n in rail.Items) if (n.Key == "gf") n.Badge = pending > 0 ? pending + " pending" : null;
        }

        static object Get(Dictionary<string, object> d, string k, object dflt)
        {
            object v; return d.TryGetValue(k, out v) && v != null ? v : dflt;
        }

        static string When(object unix)
        {
            if (unix == null) return "";
            try { return DateTimeOffset.FromUnixTimeSeconds(Convert.ToInt64(unix)).LocalDateTime.ToString("yyyy-MM-dd HH:mm"); }
            catch { return ""; }
        }

        // ------------------------------------------------------------------ files and logs
        static readonly Dictionary<string, string> About = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
        {
            { @"services\dns_logger.py", "dns service: logs every lookup, answers none" },
            { @"services\recorder_server.py", "cdn service: asset packs, /time, forwards sync" },
            { @"services\local_service\retr0_local_service.py", "sync service: CloudCell replacement, gifts" },
            { @"services\cloudcell_codec\cloudcell_codec.py", "protocol codec used by the sync service" },
            { @"retr0_server.ps1", "start / stop / status of the services" },
            { @"retr0_server.cmd", "wrapper the panel uses for retr0_server.ps1" },
            { @"client.ps1", "client on the emulator: apply, restore, play, ui-text, fix-reboot" },
            { @"client.cmd", "wrapper the panel uses for client.ps1" },
            { @"phone.ps1", "real phone/tablet on USB: status, setup, undo (LAN client, hosts, res.zip)" },
            { @"phone.cmd", "wrapper the panel uses for phone.ps1" },
            { @"tools\retr0_gui_patch.py", "username button text (client.ps1 ui-text)" },
            { @"config\rules_cdn_sync.json", "cdn routing rules (with sync)" },
            { @"config\rules_cdn.json", "cdn routing rules (assets only)" },
        };

        void LoadFiles()
        {
            fileRows.Clear();
            var files = new List<string>();
            foreach (var f in new[] { "retr0_server.ps1", "retr0_server.cmd", "client.ps1", "client.cmd", "phone.ps1", "phone.cmd", "play.cmd", "OVERVIEW.md", "README.md" })
                if (File.Exists(Path.Combine(root, f))) files.Add(f);
            foreach (var d in new[] { "services", "tools", "config" })
            {
                string dir = Path.Combine(root, d);
                if (!Directory.Exists(dir)) continue;
                foreach (var f in Directory.GetFiles(dir, "*", SearchOption.AllDirectories))
                {
                    string ext = Path.GetExtension(f).ToLowerInvariant();
                    if (f.Contains("__pycache__") || !new[] { ".py", ".ps1", ".cmd", ".json", ".md", ".s", ".c", ".ld", ".cs" }.Contains(ext)) continue;
                    files.Add(f.Substring(root.Length + 1));
                }
            }
            foreach (var rel in files)
            {
                var fi = new FileInfo(Path.Combine(root, rel));
                string what;
                fileRows.Add(new[] { rel, (fi.Length / 1024.0).ToString("0.0") + " KB", fi.LastWriteTime.ToString("yyyy-MM-dd HH:mm"),
                                     About.TryGetValue(rel, out what) ? what : "" });
            }
            ApplyFileFilter();
        }

        void ApplyFileFilter()
        {
            string q = txtFileFilter.Text.Trim();
            lvFiles.BeginUpdate();
            lvFiles.Items.Clear();
            foreach (var r in fileRows)
            {
                if (q.Length > 0 && r[0].IndexOf(q, StringComparison.OrdinalIgnoreCase) < 0 && r[3].IndexOf(q, StringComparison.OrdinalIgnoreCase) < 0) continue;
                var it = new ListViewItem(r[0]);
                it.SubItems.Add(r[1]); it.SubItems.Add(r[2]); it.SubItems.Add(r[3]);
                it.ToolTipText = r[3].Length > 0 ? r[0] + "\n" + r[3] : r[0];
                lvFiles.Items.Add(it);
            }
            lvFiles.EndUpdate();
            lvFiles.FitLastColumn();
        }

        void LoadLog()
        {
            string path = Path.Combine(root, "runtime", cboLog.Text);
            string text; bool found = false;
            try
            {
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    long start = Math.Max(0, fs.Length - 96 * 1024);
                    fs.Seek(start, SeekOrigin.Begin);
                    using (var sr = new StreamReader(fs, Encoding.UTF8)) text = sr.ReadToEnd();
                    if (start > 0) { int nl = text.IndexOf('\n'); if (nl >= 0) text = text.Substring(nl + 1); }
                    found = true;
                }
            }
            catch (FileNotFoundException) { text = "(no " + cboLog.Text + " yet)"; }
            catch (DirectoryNotFoundException) { text = "(no " + cboLog.Text + " yet)"; }
            catch (Exception e) { text = "could not read: " + e.Message; }

            if (found)
            {
                try
                {
                    var fi = new FileInfo(path);
                    logInfo.Text = cboLog.Text + " · " + (fi.Length >= 1048576 ? (fi.Length / 1048576.0).ToString("0.0") + " MB" : (fi.Length / 1024.0).ToString("0.0") + " KB") +
                                   (chkFollow.Checked ? " · following" : " · paused") + " · last change " + fi.LastWriteTime.ToString("HH:mm:ss") +
                                   (fi.Length > 96 * 1024 ? " · showing the last 96 KB" : "");
                }
                catch { }
            }
            else logInfo.Text = " ";

            string hi = txtHighlight.Text.Trim();
            string key = cboLog.Text + "\u0001" + hi + "\u0001" + text;
            if (key == lastLogKey) return;
            lastLogKey = key;
            logView.Rtf = LogRtf(text, hi);
            logView.SelectionStart = logView.TextLength;
            logView.ScrollToCaret();
        }

        // The log is shown as RTF so timestamps can be dimmed and highlighted text coloured in one fast update.
        static string LogRtf(string text, string hi)
        {
            var sb = new StringBuilder(text.Length + text.Length / 8 + 512);
            sb.Append(@"{\rtf1\ansi\deff0{\fonttbl{\f0\fmodern ").Append(Ui.MonoSmall.Name).Append(";}}");
            sb.Append(@"{\colortbl ;").Append(Rgb(Theme.ConInk)).Append(Rgb(Theme.ConDim)).Append(Rgb(Theme.ConWarn)).Append("}");
            sb.Append(@"\f0\fs").Append((int)Math.Round(Ui.MonoSmall.SizeInPoints * 2)).Append(@"\cf1 ");
            var lines = text.Replace("\r\n", "\n").Split('\n');
            for (int i = 0; i < lines.Length; i++)
            {
                string line = lines[i];
                int ts = StampLength(line);
                if (ts > 0) { sb.Append(@"\cf2 "); Esc(sb, line.Substring(0, ts)); sb.Append(@"\cf1 "); line = line.Substring(ts); }
                if (hi.Length == 0) Esc(sb, line);
                else
                {
                    int at = 0;
                    while (true)
                    {
                        int k = line.IndexOf(hi, at, StringComparison.OrdinalIgnoreCase);
                        if (k < 0) { Esc(sb, line.Substring(at)); break; }
                        Esc(sb, line.Substring(at, k - at));
                        sb.Append(@"\cf3\b "); Esc(sb, line.Substring(k, hi.Length)); sb.Append(@"\b0\cf1 ");
                        at = k + hi.Length;
                    }
                }
                if (i < lines.Length - 1) sb.Append(@"\par ");
            }
            sb.Append('}');
            return sb.ToString();
        }

        // "2026-11-20 13:14:13,245" at the start of a line
        static int StampLength(string s)
        {
            if (s.Length >= 23 && char.IsDigit(s[0]) && s[4] == '-' && s[7] == '-' && s[10] == ' ' && s[13] == ':' && s[16] == ':') return 23;
            return 0;
        }

        static string Rgb(Color c) { return @"\red" + c.R + @"\green" + c.G + @"\blue" + c.B + ";"; }

        static void Esc(StringBuilder sb, string s)
        {
            foreach (char ch in s)
            {
                if (ch == '\\' || ch == '{' || ch == '}') sb.Append('\\').Append(ch);
                else if (ch == '\t') sb.Append(@"\tab ");
                else if (ch == '\r') { }
                else if (ch < 128) sb.Append(ch);
                else sb.Append(@"\u").Append((int)(short)ch).Append('?');
            }
        }

        // ------------------------------------------------------------------ logo (RETRO, white on transparent, 264x176 PNG)
        const string LogoPng =
"iVBORw0KGgoAAAANSUhEUgAAAQgAAACwCAYAAADzGPBTAAAjWUlEQVR42u2debBlV3Xef+vc+153q1tSd0styRqQDEhgcIlSEmyDAsZAETA2nk" +
            "QRYipQlcIGAtjGwURQxCEOxi7ANnFiEspDAhlkW7HBQS5sLIxlMIMAgRACNWhArblRt6Qent57956VP8469O6tvc9w733z+qpOve433HvuOWd/" +
            "e43fAofD4XA4HI4tCVWVLt9zOBz9IJuIJIbB51ERGfntdTicIFDVc4EzAQ2+/YCI3O+32OGYHMVGdytUdTdwLjAA5oChHReo6i53NxyOyTHcBJ" +
            "9h3iyhY8BdRnqPA04BtgFH/TY7HFuXINQIYiQix81iKDdTfMXhcIKYHmKuhBODw8EWj0EkGUJE/ZY6HE4QDofDCcLhcDhBOBwOJwiHw+EE4XA4" +
            "nCAcDocThMPhcIJwOBwOJwiHw+EE4XA4nCAcDocThMPhcIJwOBxOEA6HwwnC4XA4QTgcDicI1t/sC4fDwdaVnFPVgkpCrnS1KIfDCaImhnngfC" +
            "pVaqm+pY8A9zhROBxuQVwAnAGMagsCONX+f7+7Gw7HFiUIcyu2A8vAAWCBamrWWcAOv2UOBx6kNBwXkWPAksvZOxxOEERzQ4tg1oUThMPhBPHd" +
            "aVk+68LhcIJwOBxOEA6HwwliBV0O9TiEw+EEQYYInBwcDicIh8PhBOFwOJwgZuReOBwOJwggqIFwOBxOEF2tCrcsHA4niNZUp8PhcIJwOBxOEP" +
            "3cCXczHA63IBwOhxOEw+FwgsADlA6HE8QK1kJ4mtPhcIJwOBxOEExcbu1uhsPhBOFwOJwgvJHL4XCCcDgcThB4p6fD4QThhOBwOEGw3mIOLlrr" +
            "cDhBeIDS4XCCcBfD4cCnezscjj7T7aVLseBqjaQcrnPLQab8+0JVC7vw0+pTSNA0prO4QfYwFEC5RtZjmfj3erBqy/r6qupgBs168T0s18vM15" +
            "oQ6vMJzks7/G3tAehKfZ7hJo031AvviIiUK+Hm2IM71YNmfzteo2s8zvx7rTGOrtF4JVzVmpxn9PoTk0L4/KjqPHA6sBPYbutzGBDkIrAAHAKO" +
            "hc+2kcXMiWKzEkQBHAeeo6ovs4teBjtIn/ddAO4HDgD3ANeLyO31gzUJUaiqiIiq6m7gtcAP2MKQVYi/KDAAvgX8rn2mXwSembHcdBXvcwl8Gn" +
            "i/iCzatXol8EJgbsLXL4FH7XMeAO6we3j/ahNjbC3Yoj7LjnOBPUYO2+zzDuwQ+1rYOS8BR1T1gH2mW0VkIfUem93FiP+vPQjiCPAq4GUzPreH" +
            "VPVG4M+Bq0Tkvpoo+uxGdiP/6wqcXx88E7gV+Jfr6N5fATwVeLWq/hvg3SvwHveq6g3Ah0TkqtUih4AYdgKPBy4C9hohCCdrnyzZc1wTxND+Pz" +
            "QS2QM80X73YVXdD3xJRG6bJVFs9iDlgjHu2C70LHa83cCz7XiLqv4B8D4ROdjlpqhqISKlql4C/JidW7nKGaX6IbzcjuV1ktGq79NPGjlcYddm" +
            "ZOcnMxoA/T3AOcBHVfV8M9cPxwt5lsRgFuN24PuAJwCnRWQwDCyGQeAmFwFRDIL7NDbLaGgk8xzgclW9BfiEiOwPnzcniLwlURPDYEYLq7RD7S" +
            "F7G/AKVX2LiPyxqkrHh+y0yHSUNQgAj4NrU6yT+1Wf13ywSAYzuH91vGdo1uVrgE8CZwP7VHUPcG9tqs+SHGzjuAR4irm744AUiugZGCSIoYiO" +
            "YfDv2m1eMLfkMuBpqvp54MMicngakthIg3N0HZ3LwG5SvbtdCFylqu8HhvZQtF3bMjIr18KFK1aZnPqe4yxjIWr37Cjwr4HrjBxGtmD3AJeo6t" +
            "4o3TgtOZwG/DDwg8AOs9aIyEESRBH/P3zuwvs2jEhjyV7/ecCvquozanKY5DMVXjU5sSR/eBNrongNcLWq7jA3Qnq81lqNFdB1vCHojIimDgAv" +
            "AK8DPgHsC1yaOs07BzxRVc8Ndv5pyOF84PnAeUYMsYUg0fdCS66IrIphQCbh34U/C4nimLkev6Cqr7AYWe/P5O3e0xNYSBRLwEvMmpgHZNqdyM" +
            "vWp7aS1O7PopHDJ6myBmV0HYrg9y+alCQCcrgY+KfmKo0TrsEgEVuIXQjJfB1Ef5eyLoaBK/NS4M22cfX6TE4Qs110cwFJvM9MO+8hYU2DnoUF" +
            "834e+DhwZhB7kWDRhWtiDHyvqp7RZ0EF5PAU4OlRIdog2vklshJC4hhmgpODiADagplzgTXxbOBtqnpKn8/kBDF7zJk5+RpVvcJcDb/Oa2NBDI" +
            "wcXg9ca5bDKDLTJTL3Q+K4uN51e5DDJcDTgszQIJGhKBKWwCAiktTPyMQtUpmP0OWYs9jL04ErLZvSKSZRbKAmLVnBdF/O3+3rB4c7BMB7VXVf" +
            "dS+mJgmdcdwgzshoz3JrXcH7XibcOJnAclgA3gD8FVVAchyRQZEJCtbl3adQpSQbF1MUc7jMzj/lBsSLepj4vkRugzS4EanzLhLvWxPFMXN7Xm" +
            "+kJ25B9A9mlfZ1FPxbe5JFbaY+DnhD15vRAWV0XtMco+CBG0efvUwc4e/0Jez478uW95ibsDdkHAQDF4A3An9plsNyoi9DEq5GeIyAs1R1T84s" +
            "D8jhdKqK2CKRvpZM7EGimANRdmJg12IY/F8bApep1GhIVLUl8RJV/Yku1q0TxMmBrEHCLBwGufnxBK/7KlU9U0TGMwhYFglzddJjDvgScE3iIS" +
            "wSxyCK+HchTA2KwAYNr10EPvPAdvxHLMDXh4TqzzUG3mSvc25wf4uEWzFIuBnxYntci3sxBP4xVRpTE5mK1MKVqL5jQFVReQpVpWRNkosBmZ9C" +
            "VT+znZMD5EXDNR4k4huPAq9X1UvaSGLogcXvmrOPADcnHvp54HwzUelRlVkvpAuAFwP/w76nU9QE3AR8O2jgmfTzzgG3A79J1Wfya1R5+qaak/" +
            "pvT6eqBuzznt+gajDq8vk/B7yjJxnXr3kPVen4B4D/Z5bDd+x6bbdDE25L0RCXKIEzVXWniBxryFicZwHqeEGGVoJEQcb6/evei4eBr1H1Vzxk" +
            "/3/UnsHdVGnL76UqRT/PXmMxkSEpEqQX/rs0onmjqv4SMM4V9w1d9v6kh/jyun4h0VDzY8Bb7QaNOl67epd9oRGETuFaDKgyI7+/Ap//lzoE4Q" +
            "ZmBT2fKhvQxW2qd+4rReTDffpVzNoqO8ZAlmyRfVxEXhUs3oej7tu9ZlFsD85NWr4WtkDPBI6F1ZH2dSdVheQ4sUhzCzUkjlOAg8Dnga+LyNHM" +
            "5z1YE6iqbgO+H3gBcKl9llHGoshZRQvAM4AfFZGP1N2g7mLkg5CSackuReQ+W5jPAW4Iqii7tJwL8E/Mj52252JgpdxzdUl3nyPuCbFD1lOWRV" +
            "UHPV2x2iIamdWAqs7Fu6GIjEXkIHCL7bq5xZNb2HszfTbfB+wKXIthxqwvomxDnV34e+APReR6ETla34/g3oRHYcS0KCJfBH4D+H1b7KdkPkeu" +
            "MnNg1+wVqrrLAuniBNHiFthFSi2weRG5k6rz8aEO5d/hDnseVeXe9KZO9YBq3QDU50gQX2k/KzuQy1RFXw3XNX6frq3zElzjOuZwjf1s1JBteN" +
            "TcKxKBRElUN9af+XSzQkLXYhdVV+Zy5DJIwwKt3dZl4GoRuVZEFoLFr9G9CY8ysmwRkWuBXwXuiogqzmCk0qCLwJOBF+YC6YXHIE5+hhoW4JKq" +
            "DkXkJtup2kxgCWIWO8xNWbdVjB3IRWcgjtOLxHr0sryJqv3+jA7ngLkeRzMByiITR9gRrJf6fZ9gO3equnGYyFjU5LAE/ImI3BIQQy9Nkfr3zW" +
            "27y+JItxlJpEq1i0zTVwn8tFX+PsaKcAui34KtL+BXJuh7OHdGJnhRS+lNcMgGjx2F9Rr11zcB/5eqhXvcQ/PxeLTgi0SmQxLVjwSR/4uiIGec" +
            "GZFMCfVHRORA3WU5JfGO7XUeBN5lQdkdgYWUI8GwPeCpwGUpK8IJYvViHPMzKCBatgdqKTBD+xy6Cao6NXjQ3wT8KVWGqZxQljBV3ZgrbAqv3V" +
            "mBUlkcWxhmKiR3AJ8WkW9Nq9MQWxNmSdwH/B6P7RZtSi+XZgU9L0Xmrmo9galstfZ9d8/vzGAHPkdVLwpy/X3Ljh80fQBZL6KtU1RavtnI4ZxE" +
            "DKDVzQhM8XhXJZEaLIJiLgKLcFtQUh1aDhoRDva79wGfqV2KGT+XYyOJz6rqtcCPU1VODjPp25AkxsDTrU/jePh8OEF0N+3nRGTZct4/GTwEXY" +
            "RZRlQ5+mnnl1xJlZIsJiyJPqqqvyUi/2mDkUSoBqXArwBX2S4+7no9AjWv3VT6D5pxK4pI+6MIq0jNTTk72GQlYc4PI0tlDvi8xbJkhQn0T4Ef" +
            "4UQ6V1pSn8sWTzkf2B8G4Ic+tPek1y600scXPVknX40cdlMV4eztKBNXm58PBhaETmFB7Ap2vklwBvA+Vf2SiHxqlmbuKlgMEpDkVWY5jOJdP8" +
            "iWpIKwpQXjLgkCdEWmL4Mo4HgssNq22TOgLT0d9SLcZvf/6yts3ZZ2T29T1S9S1UkczdRfFJHVtIuqtmJ/aIkVW7xAKnyKRiJS+/jjhO/+XOCv" +
            "qWohxh3Pqd75bgbut4dXZ9hc1vWozeOlQKx2I+lC1M/pvwX+p5HDONFCTZgOjLMjqnoG8I8C2bdBQ+1DGHOYBw4FFtfuIKsxzOg8hEHJeeDbIv" +
            "LoKlpuf9dS9h0eaud4MRu4klJWeKd6vKp+IFFuvMMu3A8E7kLR43wFuLb2EWcwAIYpFJoGM1RqWg2UwS79toAc4nswqGXjzPKL9Rq3A6fawi6C" +
            "ayEdFk9dZ3E/J+uJzkXuTdFAOAVVCnI15RO/YdbDDk5Oe8Yyg6G7cU68cXoM4sSiORt4dYeOxGGPMuOBmaZXrwN5t7WQt5s2GFw/yFcCHwyyFZ" +
            "IRfAlJIA4+xgpTRUPQLg4uHgYeCHb/+WjtFA0NWUOz3B5epWegfv1DwAO2uS1nZO4kIthzg5J6EZENlfLSVVg0o+gYR7L0wx6LrK6N/0hdELPO" +
            "/f31FhSuA3vvAv4oSmXGEflwZx5FbeWjoGVfMinNIpPmrO/5fushKQLSSHX+pginFhA6sorEKtbT8YCRWdGS1q2v52lxOt4tiNm5XKFVUQZSX+" +
            "/2y9q74hJbWL8OfMFM3zJTwJQS6kllJQYZoZjcz+vg4iGqDtFwk6rjDqNM52bYrTkM2rZXW/R3lEhzpq4bQRxi6IVSKx8jqfv3f0dEvmxmm1sP" +
            "/Yhi0QJtp0Yp46bOSxrchramrCKj1fAlERlFqUnNWCCDltdnjeaMFA0DeSRS0SrdglhZN2jZmPha4NfNVC43WOp3vWBXlEqUhI4DEUEUmaYpyZ" +
            "RRDyLLo/6dU4AbROTOaAAOURlz23wLoRKA2WUW5WqQa2kB8dMztR5kNDGW40Y3tyBWhhxuBl4pIsdnOUi1YaR920EUbC02WFl10fC5isQsiaKD" +
            "elVKJLYIFvQ3gS9k0pLLDTtxqklrF1XwdMWDxAGJ7aUSKyobrkX4HA3NnVrySsqVeZBLI4cbgJeKyN0zDkxqlPbTCTUb65JfNuAYRWlQfiJDHE" +
            "3EmZKE20GlGfH3DeS+GBVSFS0uxzaqKsVbVjH+cG5QLyINvShF8OzeV3eI1kVhPllrdgt3QNVV+DwRuXXGcQdNCJIMJzi2UUm6/UUHxab1NFs1" +
            "zjaleidySkpNC3eQcD++KCJ/l7l3GvTVjDIFUqn3BLh0BoVyffAcs4S0xZoiSAPfs5EKpXQNFrkmdquuA2F/Q0SuDGr+xysgqvsXwBeN7csJmr" +
            "Xuoxp5//AG6cWQ4OGVlnkWsSUxSMQmikz7cy12+7cickc4kTtzXg9RqThtjzonUy5Lrdz0RCrx2ztX6trXBGQyeM8PguXSkMEJ4w9fddHa/Hi2" +
            "QR8pusTfP8ukz4+uALnVcYOrReRDs5o6zcbJDklLijL0o+ej2RhN2YzYvbhAVb/dVmNgi+n+oJO0SGQKYtI6DXiuiPxRTv9xFhaXFTm9iEonc6" +
            "FhDkh4zFn84Wvx5uxByhO700PAHwN/FsxQaCtLlqAK7XLg3WY5rJSLtNM0G7fZ10mOjUQORUM5dGzhDalEYG41U3nY0MWYCiqOTQD2SS2j6err" +
            "d3dDgdQgMcTmUeDZqvrklZi2VmfLVHUP1RDpsqH8OzzU4i43AvfGbpATxAmCuE1E/rmI/IwVN9WDU7qSxDLwalX9F0HfxaxjMmoENLaGskkO3Y" +
            "D1JTk3ooiUpx8UkW+IyA1GEvPRc56afRIu4tIW8ZkNJFFfv2/aoh80xDnisXjzVHNSukx/7633aff2V6i6VRej9O0g09Jek+t1tahy+IwUW7Q5" +
            "K5UHHqjqTmPidwKfsRuqHcYBhqIiv6OqT6ilwJx/p4onSUM6MTkYJhC/vcksivmobiEXnKwLhXYCz7VhOE1uxkGq+RU7OhRKDYKejEuA11kQe2" +
            "qFr4Acxqr6GuDl5uYOG+aOhp99G1VJ9kdT98ofYB7TP6EismBm2tEeKcXaTN0H/KHpDrCGOpCbATkJuOxQmFpXUUSWqLRDBy3TwoqobXuZavbJ" +
            "sxoWcP0+N2TciZw7M2dWxw8Dv2AiROUEUv8YEQ4CnYufo1LZWogKwIqWEutTgU+KyO2ptPxWb9bK7RBDEbkReHugJtQ1U7Bso9bfahd7MGNZ/o" +
            "HtlNMexQayIKSFJOJ0aN2wdK+5AjsiwslN1C4CkvghVb04FS8IFtFXgXupshlFy1DdUKdygUrM5R2qemHt+tX3JUcWwWyMmhjGqnqqqr6TquN1" +
            "KcqgaOSWFYkuzgWq2RpsBtn71dqN61LV9wEf6zFMNhxI8lZVfYHV8c+KJI7bw7Q4RQyiPspVsm50imyZtNQzpHzr2Py+kSpCv60hezHIWCs/ai" +
            "P3ytTgIbNSrjM3Rhosk/j158z9eTrwblW9wt5nHAgUSSq4XAsa2fCkF1tg/Wft9eL2dmnI4ihVZuVjwGdzqfnhBrIWVrPIRANr4rXAZ811GCdm" +
            "I6TiEfWieL+qPsuiw7OoqvxBVT1kO+J4is82AL5lwbyVTB2Xdh0OzyAGERNATgkqbnseqerngBclYg+5NGhN8mcCP6Wq/yt+/gLS+BzwLB6ruz" +
            "BosCok2L13A79o7/MJ4B+Au0Xkkfgeq+opVPL+P0I1zvEyO6ejDV2bkiirxkjtYeA9TVkVL7VulxK/Q1XfTCVYMuogVkvgajze5mm+dEqTvo5v" +
            "vNaOWWCsqu+lknGbdb9ISA7/GbjOFut4wkKpskeXZkob4aCq3kSlCraciEvkpmQvU6U+7xSR61IkbwT0Z+b/DxP+f9GiXjWyBX4+8PPAK4EHVf" +
            "UuqsK2ur/nLOBC+709dk2OBxYJmQrJVOxhbLGH/xh0G4+dICaXEv+Qqv4zM+VGGfdME3n5ZeAKVX2jKUkPppjuHcZCZAaFVwOqlNjVInL9DPtG" +
            "6urSOeB3qeZHDkVkNEUlJQ2TuFNdnKmsw1eoKhnPCyzBoqEFWoLp2S9S1QMWyJNgQpfadduvqn8N/AxVx2aX2Zjhe4REMaTqo3hi1GlKIIBzJI" +
            "hr5IKPuc7XsRHMdcBvtXUbewyiWzxCgF+m0hUcNtRGaOL6joF3qurTjKUHU5ragwb9xC5HWNylVMNnZ3VtNRim+1+o1KDOmFJLs2l83CAhMJsl" +
            "e+DTRtpzCVm4IpGNKIL6hZeaiR9npupMx58DXza/PmWRDDM1EmFwdC64N0eBR8wNeMT+v5iYKVpkXK5U/AZOTBP/ZcvWNVqPxRbJp0+rcFSIyP" +
            "3AG4OeDW2oqSBSONoFfFBVT5sidjArXclUJd2siKFuYPqAkcO+Kc+1aOmWlISr0CTDdhC4PghYxorUqcar2hK8EPjpeDxdMHN0ZNmAeyxGpFGA" +
            "MhcwHDYETMPGvLlM1kUa3kOiGbF1D8+rReSmLg2FXgfR3dUYisg1ltkY9miWqgNelwLvWsXswWqPFqzdit8D/oOZsdK0cCcMUkqH6dlNBU5fpp" +
            "ruvSNKAxaZwb21j78IXK6qPxQH9QJX4zvAb9uuvzPhyhSZ8u8iM1m8aOlSLVomlIcZjbpP5fUi8vGmuIMTxORBvQJ4h/mzfUliTFVB97O26ww3" +
            "icxerX04B/wBlY7k3qB0WWcg9T9oUWzqTEJ27a+lyiBsS3R6FpkdvV5oL1fVs2OiD4bW3GHX4DvmbpQt5CORhqUkXJNBQueiyFSbxrGHkbkVQ+" +
            "DnROQq2+zGfQaSOFoe4qBC72HgdYE/qD1cgxL4bVW9wAJNxTqQj1Omn7Q9Z+b1vzdySMnLT1NJmWveyukbtCk+PwT8bRSLGEZfB4mFWlLJuP2r" +
            "ulI2M9nqVrsW+82SoiFOMGjIcuTiMdIw2yL8WWnv/wjwciOHQZ+A8UYRjFmt0XvS0dX4B+DXejR0EaTr9gHvp6q+G2/AWI5GEnvDgBx2N0TRp1" +
            "WRSg19KTLakq3zNqxS9itU6b5cADSOCczbxnAp8FOpUuyAJA5QDfv5qL3H9oRLM8iI7UpLJiSX2pWAGAYWIP4c8BIR+auuboVbEOmF0tUUrjs1" +
            "30slSzbXYxRf7Wq82AKej6xRdkZnYD3UMmX/PbAcBhnh2GmDlJIpk46Vtfp+/r+hmps6H/n+wwYNiqG5Jz+hqk9KxZQCkjgiIu+1gO2DRqBzic" +
            "HAgw6NaCmF7NjaKIPRgCXwHuDHReQrk5DDViAITSwGTZBB556JIGr9KFXR0pHo5rS9V10n8IKgW1RnOIeTDj8jKj6aJHBYxxzebuQgCWtMpnzG" +
            "pEGPskhkY4oJhsv8ZeBWSKZ9WxKzLLcBz8iRYE0cRhQfA94A/AlVv8Ru+/syEuYdZoKORUZij2BI0NDcie3ANUYMbxeR49MonBUbULeBnoNwQu" +
            "1FbShC+qaILNrF1I5Vll8D3hK9T+69wkU6AD5F1WYrUTBv2qCedhz+W/eX3NDRmqh/fpf9+38D/y7hVoSLqraulidUZj5mC6loSUcObGF0tsgC" +
            "V+NmqvqI3Qn3IrROBpH2xDaqdu/G9wisiXtF5D22qfwfqvLz0+wYRs+BZDaaMppdUUvb77Vr/GEqweSXicgX6savaQrghpuwQCqcfnRPsBiars" +
            "GNVKk5ehZQFcB/A55KNddzvuNueD1V/f0zqUqRz16Da3mMSkfzq10eovrnIvINaxK61R7OIojUpyLod4rIch8lq+D3brH32Neyuw+Br1MNrKXH" +
            "gqhTnx8zf/3ShrqEmJT+BvhU12sX6DbsB35TVT9I1fX7bOD7qeTr5oN7VCYqLsOCq5JKBe3L5upeIyI3Rc1k5aZTjzb//im2qPeLyFFVPZdK4/" +
            "+giNxW7zC2C+yj6t9/0NSkBXgyVR76HqoCl53BrMz485c2IOXhcEBKi+xYmFev/32ZMXnZcr1H9n5H7PNeBDwhGko7qdUgHayvulnrHhG5OfwM" +
            "E0icbWt5npYmLLGOrYm9mSa57/YWWBHUtM/ehYHbl9JQqAl+0TIVk0rDnURiltW62IjiYqomsT1U6cm6uGnJLKRDwB0WYL0F+Hp97+xazVQweb" +
            "hCQztSu8HMIuzRa2pm0QtVe/Rn+s6FjL92OY9JOyMtb37HOpiF2efeFkBZl+q2iZokSp77nt+DKz1sxtyBb69GE2CoBGXxrAPmrnwiOKddVMVc" +
            "Q3PTliw9m9tU1V57vF6G1fZ+2IKHTBp2nWEmzamBYEoR7MbDDKmUwA5VXQ5MstwuWyZ2Ys1YHKkmmNSY+SLzOqGvWUTiHmGaqki8hiQsAmmJz0" +
            "hL+7wkXq8tTSlBDwIt56HRM7AEHDAthYk3nhlsRI/522DRdl7oU77nSTt/IDNQWgD1aM4CCcilnPGIhZUhCFWdM9NoW4cKrzjirNH3UxHxkbkK" +
            "Tw6+Nw5ShynSOdt8uz5VgbQstj4umiQ+oyTIKiYBzSxaTbwmPeT521wTbSEWjUguF+jO/Z1S9aUQTMxmJRf/pIt2Day4cRdrfLWHQA9nKLl9YV" +
            "B/n9uhu/jQmvDHJSjdDQOB8w07fZ+cv/b4f5cuztTUqlS6syk92bZAuzzMTb+vLQs59/nKxOtIxhoLP0tpBP89LcFcxyqS4mpZEPO2Myyavzhq" +
            "eYhz9QHx19rHPWjmVhnl8MPXGgUR49sic7/PbtqHCKYhGjagBP20G8myEYRjg2A44xFpyyJy9wqw6ZJFcbv+/uIGWzjSEO+gpaW8yXoqWtyjNt" +
            "m8PtmuXCwjnP24fQPOXnWCmCEGqro3UVVYTJBmLYCHTNJrp1koZWqYDCYnLiKHbMHts4exjNJjmlHZaTsXaYgZNAUEhbyOQ2ohS0tRmLS8V448" +
            "lHY9iabf79vd2UQ+yomCJsdmJ4hgVuGiLcrHZ3LwmuhelMy/67+5haqUeS+VDNcocc51gPJh4JCdz75osrG27Ha0+P2S+XdTMK/o6NNLi0ujDd" +
            "eTRIxBEpV30sMF0kSGo4ubVUbvHb7/KPi7R6laoR1bxYKwXf4OKr2/YRSl15aCnjKhbrQ9+v/YHrJFqvLkMBC4narabhx9v5btWuCxTUapYOh4" +
            "itjENEHQXDxGGwKH2oF8+pZt6xTl77peg2yONSaIoKjoGLB/UrWkoDKx4EQlZXyuh62oJLRgzgw0COLOyYMicthv89q3jkfiKk4eWzQGMXXBiq" +
            "q2mdZxjrg1dtCldBpPd/nncLDRB+fkCGWSirmNlOHwRe9YPwTR96FcgaEr0lRw1dKLkZyQ5Q+2wzEjgpjlAkqQTWrxp2S3UhWGQ1XdHgUj5zJV" +
            "iwDbVHUb3WoAUlmOIjHZKS4j16iXosh0AMbnVnRIY9KS4uyq2iQdS8xzaclU38YxqhhP6ctoCxGEiXGeFcwO0A55fs083Kl22aYahIJ8/cCYKn" +
            "X5pGiEWCr9WA+sCXsxcnUHmqlxyFky2rBg434KmVDsRmbQ/i1TzDWVDhmbM+35ubuP1oNjAxOE7faPo8oKaLR7xurM0pLbb3ID2moNysSCDkeW" +
            "l0GNQ5nZEXNpQg2mSnU5n1TqUFr6K6QhzZiyjCbVfug64YtIiajLuWhDl+x2I989qnqvWxFbx4KY40RPxeGgCKnLw1O25Og16qVo26FKqqIagP" +
            "vtfMqG3XAc9GLc3lDQ1KcAqGvxUmoq+KbdVc3NOztoVXeC2CIE8d2iIRG5k/UTLV+mh67heujFaCKHhC6GNLhZXUq1m8qyu6SEu5SZhyS7oyWY" +
            "7NjkBIGq7uZEV2aXpqG4lLrrw6MNcYeHTM9wF5W4Z66PoQAWROQBO/dzLF5RtsRLpEEHoutilEzQUBraoqXlc7fN4pQOn4sWoRky4jY0iNTE1t" +
            "fxNZzt4VgDgqh983kqncScQpAkgoJxH0UxxZCcULR0mUpx+LxAICYlXHIEeMC0Kc6wXU4a2r5p6a9ock9SMZeypYch1WtChkTKTExFE+rH2iEI" +
            "2uQ+lS2xljITyymB+zz+sIUIwnbrA1SNUbQ0L7VpOTT1GzQ9fEI1iaiIYhYji0kcD2IUS2Yp7I7awWuie9B+v2sfQS4wmYvDlB1EZcqGhqjcNS" +
            "tb+i1mOXUsG4vxzIRjmPCdD6nq4RkoLE/0gJkF8JSE1uTQ3Ijbo98/g5NVj0Pl5sM5oU/HbIRe/Ups3UIpXeOJ0TlNx5BINJhVmEqzDkL1YLxE" +
            "2T+DY1P0YuR8+DALoJZO1C4NYP5AOxxsqtF7fSd8e7rN4dgiBDELURaHw7GJLQiHw+EE4XA4nCAcDocThMPhcIJwOBxOEA6HwwnC4XA4NjlBSD" +
            "Tjci3LxR0OJ4h1VnGpIqIiMp5AA9LhcLBxejGYQOB13oRiCirpPLceHI6tShBB89UjVFoRu+yo3YslKml2b9RyOLaqBSEiC6p6K5UMe9gFenA9" +
            "aFM6HE4Qa08SR6gk5xwOBx6kdDgcThAOh8MJwuFwOEE4HA4nCIfD4QThcDicIBwOhxOEw+FwbBSC8EYrh8MJwuFwOEE4HA4nCFZoSKzfJofDCS" +
            "I1Jau0Vu3Sb5XDgXdzGgZGEvtUdRE41UjCXSKHY4sTREkl9LIHOIsTilFCJQ7jcDjYwulEVR0AZ3NCOk6A4yJy0G+Zw+FwOBxuQfTLXri2pMPh" +
            "cDgcDofDsd7x/wEcH1aVo9a/ZAAAAABJRU5ErkJggg==";
    }
}
