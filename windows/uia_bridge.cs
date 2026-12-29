using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using UIAutomationClient;

/// <summary>
/// Small UI Automation bridge for the official Gemini desktop app.
///
/// Reads one JSON request per stdin line and writes one JSON reply per stdout line.
/// It only exposes generic primitives (window / snapshot / invoke / toggle / expand /
/// set_value / text). Everything that knows about Gemini lives in Python.
///
/// AutoSetFocus is off and no focus, mouse, keyboard or clipboard API is used, so the
/// target window is never raised.
/// </summary>
static class UiaBridge
{
    const int DWMWA_CLOAKED = 14;

    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsHungAppWindow(IntPtr h);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);
    [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr d);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr p);
    [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr h, int a, out int v, int cb);
    [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr v);
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] static extern bool IsWindow(IntPtr h);
    [StructLayout(LayoutKind.Sequential)] struct FLASHWINFO { public uint Size; public IntPtr Hwnd; public uint Flags, Count, Timeout; }
    [DllImport("user32.dll")] static extern bool FlashWindowEx(ref FLASHWINFO f);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint msg, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr h, uint cmd);
    [DllImport("user32.dll")] static extern int GetSystemMetrics(int i);
    [DllImport("user32.dll")] static extern bool GetWindowPlacement(IntPtr h, ref WINDOWPLACEMENT p);
    [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr h, int i);
    [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(POINT p);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, uint f);
    [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LASTINPUT i);
    [DllImport("shell32.dll")] static extern int SHGetPropertyStoreForWindow(IntPtr h, ref Guid iid, out IPropertyStore store);
    [DllImport("ole32.dll")] static extern int PropVariantClear(ref PROPVARIANT v);
    delegate bool EnumProc(IntPtr h, IntPtr p);

    const uint SWP_NOSIZE = 0x1, SWP_NOMOVE = 0x2, SWP_NOACTIVATE = 0x10, SWP_NOOWNERZORDER = 0x200;
    const int GWL_EXSTYLE = -20, WS_EX_TOPMOST = 0x8, PARK_STRIP = 2;
    static readonly IntPtr HWND_TOPMOST = new IntPtr(-1), HWND_NOTOPMOST = new IntPtr(-2);
    [StructLayout(LayoutKind.Sequential)] struct RECT { public int L, T, R, B; }
    [StructLayout(LayoutKind.Sequential)] struct POINT { public int X, Y; }
    [StructLayout(LayoutKind.Sequential)] struct LASTINPUT { public uint Size, Time; }
    [StructLayout(LayoutKind.Sequential)] struct WINDOWPLACEMENT { public int Length, Flags, ShowCmd; public POINT Min, Max; public RECT Normal; }
    [StructLayout(LayoutKind.Sequential)] struct PROPERTYKEY { public Guid Format; public uint Id; }
    [StructLayout(LayoutKind.Sequential)] struct PROPVARIANT { public ushort Type, R1, R2, R3; public IntPtr P1, P2; }
    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore
    {
        [PreserveSig] int GetCount(out uint n);
        [PreserveSig] int GetAt(uint i, out PROPERTYKEY k);
        [PreserveSig] int GetValue(ref PROPERTYKEY k, out PROPVARIANT v);
    }

    static IUIAutomation2 uia;
    static IUIAutomationCacheRequest cache;
    static readonly List<IUIAutomationElement> held = new List<IUIAutomationElement>();
    static readonly Dictionary<long, Dictionary<string, object>> parked = new Dictionary<long, Dictionary<string, object>>();
    static readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue, RecursionLimit = 64 };

    static int Main()
    {
        var stdin = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false));
        var stdout = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true, NewLine = "\n" };

        SetProcessDpiAwarenessContext(new IntPtr(-4)); // per-monitor v2, so window coordinates are real pixels
        uia = new CUIAutomation8();
        uia.AutoSetFocus = 0;
        uia.ConnectionTimeout = 20000;
        uia.TransactionTimeout = 20000;
        cache = uia.CreateCacheRequest();
        foreach (int p in new[] {
            UIA_PropertyIds.UIA_ControlTypePropertyId, UIA_PropertyIds.UIA_NamePropertyId,
            UIA_PropertyIds.UIA_AutomationIdPropertyId, UIA_PropertyIds.UIA_ClassNamePropertyId,
            UIA_PropertyIds.UIA_IsEnabledPropertyId, UIA_PropertyIds.UIA_IsOffscreenPropertyId,
            UIA_PropertyIds.UIA_BoundingRectanglePropertyId, UIA_PropertyIds.UIA_ValueValuePropertyId,
            UIA_PropertyIds.UIA_ToggleToggleStatePropertyId, UIA_PropertyIds.UIA_ExpandCollapseExpandCollapseStatePropertyId,
            UIA_PropertyIds.UIA_IsInvokePatternAvailablePropertyId, UIA_PropertyIds.UIA_SelectionItemIsSelectedPropertyId,
            UIA_PropertyIds.UIA_HelpTextPropertyId, UIA_PropertyIds.UIA_FullDescriptionPropertyId,
            UIA_PropertyIds.UIA_ScrollVerticallyScrollablePropertyId, UIA_PropertyIds.UIA_ScrollVerticalScrollPercentPropertyId })
            cache.AddProperty(p);

        string line;
        while ((line = stdin.ReadLine()) != null)
        {
            if (line.Trim().Length == 0) continue;
            object id = null;
            Dictionary<string, object> reply;
            try
            {
                var req = json.Deserialize<Dictionary<string, object>>(line);
                req.TryGetValue("id", out id);
                reply = Handle(req);
                if (!reply.ContainsKey("ok")) reply["ok"] = true;
            }
            catch (Exception ex)
            {
                reply = new Dictionary<string, object> { { "ok", false }, { "error", ex.GetType().Name + ": " + ex.Message } };
            }
            reply["id"] = id;
            stdout.WriteLine(json.Serialize(reply));
        }
        // The parent went away: never leave a window parked.
        foreach (var rec in new List<Dictionary<string, object>>(parked.Values)) try { Restore(rec); } catch { }
        return 0;
    }

    static Dictionary<string, object> Handle(Dictionary<string, object> r)
    {
        string cmd = Str(r, "cmd", "");
        switch (cmd)
        {
            case "windows": return Windows(Str(r, "process", "Gemini"));
            case "snapshot": return Snapshot(new IntPtr(Convert.ToInt64(r["hwnd"])), Bool(r, "all", false));
            case "invoke": ((IUIAutomationInvokePattern)Pattern(r, UIA_PatternIds.UIA_InvokePatternId)).Invoke(); return Ok();
            case "toggle": ((IUIAutomationTogglePattern)Pattern(r, UIA_PatternIds.UIA_TogglePatternId)).Toggle(); return Ok();
            case "select": ((IUIAutomationSelectionItemPattern)Pattern(r, UIA_PatternIds.UIA_SelectionItemPatternId)).Select(); return Ok();
            case "expand": ((IUIAutomationExpandCollapsePattern)Pattern(r, UIA_PatternIds.UIA_ExpandCollapsePatternId)).Expand(); return Ok();
            case "collapse": ((IUIAutomationExpandCollapsePattern)Pattern(r, UIA_PatternIds.UIA_ExpandCollapsePatternId)).Collapse(); return Ok();
            case "scroll":
                {
                    var sp = (IUIAutomationScrollPattern)Pattern(r, UIA_PatternIds.UIA_ScrollPatternId);
                    string dir = Str(r, "direction", "down").ToLowerInvariant();
                    if (dir != "top" && dir != "bottom" && dir != "up" && dir != "down")
                        throw new ArgumentException("unknown direction: " + dir);
                    if (sp.CurrentVerticallyScrollable == 0)
                        return new Dictionary<string, object> { { "percent", -1.0 }, { "scrollable", false } };
                    if (dir == "top") sp.SetScrollPercent(-1.0, 0.0);
                    else if (dir == "bottom") sp.SetScrollPercent(-1.0, 100.0);
                    else if (dir == "up") sp.Scroll(ScrollAmount.ScrollAmount_NoAmount, ScrollAmount.ScrollAmount_LargeDecrement);
                    else sp.Scroll(ScrollAmount.ScrollAmount_NoAmount, ScrollAmount.ScrollAmount_LargeIncrement);
                    double pct = sp.CurrentVerticalScrollPercent;
                    double safePct = double.IsNaN(pct) || double.IsInfinity(pct) ? -1.0 : Math.Round(pct, 2);
                    return new Dictionary<string, object> {
                        { "percent", safePct },
                        { "scrollable", sp.CurrentVerticallyScrollable != 0 } };
                }
            case "reveal": ((IUIAutomationScrollItemPattern)Pattern(r, UIA_PatternIds.UIA_ScrollItemPatternId)).ScrollIntoView(); return Ok();
            case "set_value": ((IUIAutomationValuePattern)Pattern(r, UIA_PatternIds.UIA_ValuePatternId)).SetValue(Str(r, "text", "")); return Ok();
            case "get_value":
                return new Dictionary<string, object> { { "value", ((IUIAutomationValuePattern)Pattern(r, UIA_PatternIds.UIA_ValuePatternId)).CurrentValue ?? "" } };
            case "text":
                {
                    var tp = (IUIAutomationTextPattern)Pattern(r, UIA_PatternIds.UIA_TextPatternId);
                    return new Dictionary<string, object> { { "text", tp.DocumentRange.GetText(-1) ?? "" } };
                }
            case "foreground": return Foreground();
            case "park": return Park(new IntPtr(Convert.ToInt64(r["hwnd"])), Bool(r, "dry", false));
            case "unpark":
                {
                    // The caller keeps the record too, so a fresh bridge can undo what a killed one left behind.
                    long h = Convert.ToInt64(r["hwnd"]); Dictionary<string, object> rec;
                    if (!parked.TryGetValue(h, out rec))
                    {
                        RECT rc;
                        if (!r.ContainsKey("x") || !GetWindowRect(new IntPtr(h), out rc) || rc.L < RightEdge() - 8) return Ok();
                        rec = r;
                    }
                    var done = Restore(rec);
                    if ((bool)done["ok"]) parked.Remove(h);
                    return done;
                }
            case "close": // ask a window to close and wait until it is gone
                {
                    IntPtr h = new IntPtr(Convert.ToInt64(r["hwnd"]));
                    PostMessage(h, 0x10, IntPtr.Zero, IntPtr.Zero); // WM_CLOSE
                    for (int n = 0; n < 60 && IsWindow(h); n++) Thread.Sleep(50);
                    return new Dictionary<string, object> { { "closed", !IsWindow(h) } };
                }
            case "flash": // blink the taskbar button until the person looks at the window; it is not raised
                {
                    var f = new FLASHWINFO { Size = (uint)Marshal.SizeOf(typeof(FLASHWINFO)), Hwnd = new IntPtr(Convert.ToInt64(r["hwnd"])), Flags = 0x2 | 0xC };
                    FlashWindowEx(ref f); // FLASHW_TRAY | FLASHW_TIMERNOFG
                    return Ok();
                }
            case "yield_focus": // give the foreground back to whatever was in front before this window opened
                {
                    IntPtr h = new IntPtr(Convert.ToInt64(r["hwnd"]));
                    if (GetForegroundWindow() == h) ShowWindow(h, 6); // SW_MINIMIZE activates the next window
                    return Ok();
                }
            default: throw new ArgumentException("unknown cmd: " + cmd);
        }
    }

    static Dictionary<string, object> Ok() { return new Dictionary<string, object>(); }

    static string Str(Dictionary<string, object> r, string k, string d) { object v; return r.TryGetValue(k, out v) && v != null ? v.ToString() : d; }
    static bool Bool(Dictionary<string, object> r, string k, bool d) { object v; return r.TryGetValue(k, out v) && v is bool ? (bool)v : d; }

    static object Pattern(Dictionary<string, object> r, int patternId)
    {
        int i = Convert.ToInt32(r["i"]);
        if (i < 0 || i >= held.Count) throw new ArgumentOutOfRangeException("i");
        object p = held[i].GetCurrentPattern(patternId);
        if (p == null) throw new InvalidOperationException("pattern not supported by element");
        return p;
    }

    static Dictionary<string, object> Foreground()
    {
        IntPtr h = GetForegroundWindow();
        uint pid; GetWindowThreadProcessId(h, out pid);
        var li = new LASTINPUT { Size = 8 };
        GetLastInputInfo(ref li);
        return new Dictionary<string, object> { { "hwnd", h.ToInt64() }, { "pid", (long)pid }, { "locked", Locked() }, { "idle_ms", (long)unchecked((uint)Environment.TickCount - li.Time) } };
    }

    /// <summary>Is the lock screen up? Then browsers paint nothing, and a page that was just opened stays empty.</summary>
    static bool Locked()
    {
        IntPtr d = OpenInputDesktop(0, false, 0x1); // DESKTOP_READOBJECTS; refused while the secure desktop is shown
        if (d == IntPtr.Zero) return true;
        CloseDesktop(d);
        return false;
    }

    /// <summary>True when some part of the window is on screen and not covered by another window.</summary>
    static bool Visible(IntPtr h)
    {
        int cloaked; DwmGetWindowAttribute(h, DWMWA_CLOAKED, out cloaked, 4);
        if (IsIconic(h) || cloaked != 0) return false;
        RECT r; GetWindowRect(h, out r);
        for (int gx = 1; gx < 12; gx++)
            for (int gy = 1; gy < 12; gy++)
            {
                var p = new POINT { X = r.L + (r.R - r.L) * gx / 12, Y = r.T + (r.B - r.T) * gy / 12 };
                if (GetAncestor(WindowFromPoint(p), 2) == h) return true;
            }
        return false;
    }

    static Dictionary<string, object> Windows(string process)
    {
        var pids = new HashSet<uint>();
        foreach (var p in Process.GetProcessesByName(process)) pids.Add((uint)p.Id);
        var list = new List<object>();
        EnumWindows((h, _) =>
        {
            uint pid; GetWindowThreadProcessId(h, out pid);
            if (!pids.Contains(pid) || !IsWindowVisible(h)) return true;
            var title = new StringBuilder(512); GetWindowText(h, title, 512);
            var cls = new StringBuilder(256); GetClassName(h, cls, 256);
            int cloaked; DwmGetWindowAttribute(h, DWMWA_CLOAKED, out cloaked, 4);
            RECT rc; GetWindowRect(h, out rc);
            list.Add(new Dictionary<string, object> {
                { "hwnd", h.ToInt64() }, { "pid", (long)pid }, { "title", title.ToString() }, { "class", cls.ToString() },
                { "aumid", AppId(h) }, { "minimized", IsIconic(h) }, { "cloaked", cloaked }, { "hung", IsHungAppWindow(h) }, { "w", rc.R - rc.L }, { "h", rc.B - rc.T } });
            return true;
        }, IntPtr.Zero);
        return new Dictionary<string, object> { { "windows", list }, { "running", pids.Count > 0 } };
    }

    /// <summary>The window's taskbar identity. Browsers put the profile folder in it, e.g. "….UserData.Profile3".</summary>
    static string AppId(IntPtr h)
    {
        Guid iid = typeof(IPropertyStore).GUID; IPropertyStore store;
        if (SHGetPropertyStoreForWindow(h, ref iid, out store) != 0 || store == null) return "";
        var key = new PROPERTYKEY { Format = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), Id = 5 }; // PKEY_AppUserModel_ID
        PROPVARIANT v;
        try
        {
            if (store.GetValue(ref key, out v) != 0) return "";
            string id = v.Type == 31 ? Marshal.PtrToStringUni(v.P1) : ""; // VT_LPWSTR
            PropVariantClear(ref v);
            return id ?? "";
        }
        finally { Marshal.ReleaseComObject(store); }
    }

    /// <summary>
    /// Chromium stops painting a window that is fully covered or minimized, which freezes menus and
    /// button states. Park keeps a 2px strip of it visible at the right edge of the desktop, without
    /// activating it. The reply holds everything Unpark needs to put the window back. With `dry` nothing
    /// moves yet, so the caller can store that record first.
    /// </summary>
    static Dictionary<string, object> Park(IntPtr h, bool dry)
    {
        if (!IsWindow(h)) throw new InvalidOperationException("window is gone");
        if (Visible(h) || parked.ContainsKey(h.ToInt64())) return new Dictionary<string, object> { { "parked", false } };
        bool wasMin = IsIconic(h), topmost = (GetWindowLong(h, GWL_EXSTYLE) & WS_EX_TOPMOST) != 0;
        IntPtr above = GetWindow(h, 3);
        while (above != IntPtr.Zero && !IsWindowVisible(above)) above = GetWindow(above, 3);
        if (wasMin && !dry) ShowWindow(h, 4); // SW_SHOWNOACTIVATE
        RECT rc; GetWindowRect(h, out rc);
        if (wasMin && dry)
        {
            var wp = new WINDOWPLACEMENT { Length = Marshal.SizeOf(typeof(WINDOWPLACEMENT)) };
            if (GetWindowPlacement(h, ref wp)) rc = wp.Normal;
        }
        int right = RightEdge();
        if (rc.L >= right - 8) { rc.L = 80; rc.T = 60; topmost = false; } // left behind by a killed run
        var rec = new Dictionary<string, object> { { "hwnd", h.ToInt64() }, { "x", rc.L }, { "y", rc.T }, { "minimized", wasMin }, { "topmost", topmost }, { "above", above.ToInt64() } };
        if (dry) return new Dictionary<string, object> { { "parked", true }, { "record", rec } };
        parked[h.ToInt64()] = rec;
        bool ok = SetWindowPos(h, HWND_TOPMOST, right - PARK_STRIP, Math.Max(rc.T, 0), 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER);
        return new Dictionary<string, object> { { "ok", ok }, { "parked", true }, { "record", rec } };
    }

    /// <summary>Right edge of the whole desktop, over all monitors.</summary>
    static int RightEdge() { return GetSystemMetrics(76) + GetSystemMetrics(78); }

    static Dictionary<string, object> Restore(Dictionary<string, object> r)
    {
        IntPtr h = new IntPtr(Convert.ToInt64(r["hwnd"])), above = new IntPtr(Convert.ToInt64(r["above"]));
        if (!IsWindow(h)) return new Dictionary<string, object> { { "ok", true } };
        uint f = SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER;
        bool ok = true;
        if (!(bool)r["topmost"])
        {
            // Fix the z-order while still off-screen, then move back, so it never flashes over other windows.
            bool usable = GetForegroundWindow() != h && above != IntPtr.Zero && IsWindow(above) && (GetWindowLong(above, GWL_EXSTYLE) & WS_EX_TOPMOST) == 0;
            ok = usable && SetWindowPos(h, above, 0, 0, 0, 0, f | SWP_NOMOVE) && (GetWindowLong(h, GWL_EXSTYLE) & WS_EX_TOPMOST) == 0
                || SetWindowPos(h, HWND_NOTOPMOST, 0, 0, 0, 0, f | SWP_NOMOVE);
        }
        ok = SetWindowPos(h, IntPtr.Zero, Convert.ToInt32(r["x"]), Convert.ToInt32(r["y"]), 0, 0, f | 0x4) && ok;
        if ((bool)r["minimized"] && GetForegroundWindow() != h) ShowWindow(h, 7); // SW_SHOWMINNOACTIVE
        return new Dictionary<string, object> { { "ok", ok } };
    }

    static Dictionary<string, object> Snapshot(IntPtr hwnd, bool all)
    {
        held.Clear();
        var sw = Stopwatch.StartNew();
        var root = uia.ElementFromHandle(hwnd);
        var found = root.FindAllBuildCache(TreeScope.TreeScope_Subtree, all ? uia.RawViewCondition : uia.ControlViewCondition, cache);
        var items = new List<object>(found.Length);
        for (int i = 0; i < found.Length; i++)
        {
            var el = found.GetElement(i);
            held.Add(el);
            var o = new Dictionary<string, object> { { "i", i } };
            o["type"] = TypeName(el.CachedControlType);
            Put(o, "name", el.CachedName);
            Put(o, "aid", el.CachedAutomationId);
            Put(o, "cls", el.CachedClassName);
            Put(o, "value", Prop(el, UIA_PropertyIds.UIA_ValueValuePropertyId) as string);
            Put(o, "help", Prop(el, UIA_PropertyIds.UIA_HelpTextPropertyId) as string);
            Put(o, "desc", Prop(el, UIA_PropertyIds.UIA_FullDescriptionPropertyId) as string);
            if (el.CachedIsEnabled == 0) o["disabled"] = true;
            if (el.CachedIsOffscreen != 0) o["offscreen"] = true;
            object t = Prop(el, UIA_PropertyIds.UIA_ToggleToggleStatePropertyId);
            if (t is int) o["toggle"] = (int)t;
            object x = Prop(el, UIA_PropertyIds.UIA_ExpandCollapseExpandCollapseStatePropertyId);
            if (x is int && (int)x != 3) o["expand"] = (int)x;
            object s = Prop(el, UIA_PropertyIds.UIA_SelectionItemIsSelectedPropertyId);
            if (s is bool) o["selected"] = (bool)s;
            object vs = Prop(el, UIA_PropertyIds.UIA_ScrollVerticallyScrollablePropertyId);
            if (vs is bool && (bool)vs)
            {
                o["scrollable"] = true;
                object pct = Prop(el, UIA_PropertyIds.UIA_ScrollVerticalScrollPercentPropertyId);
                if (pct is double && !double.IsInfinity((double)pct) && (double)pct >= 0.0) o["scroll_pct"] = Math.Round((double)pct, 2);
            }
            var rc = el.CachedBoundingRectangle;
            o["rect"] = new[] { rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top };
            items.Add(o);
        }
        return new Dictionary<string, object> { { "items", items }, { "ms", sw.ElapsedMilliseconds } };
    }

    static void Put(Dictionary<string, object> o, string k, string v) { if (!string.IsNullOrEmpty(v)) o[k] = v; }

    static object Prop(IUIAutomationElement el, int id)
    {
        object v = el.GetCachedPropertyValueEx(id, 1);
        return v == uia.ReservedNotSupportedValue ? null : v;
    }

    static string TypeName(int id)
    {
        string n;
        return Names.TryGetValue(id, out n) ? n : id.ToString();
    }

    static readonly Dictionary<int, string> Names = new Dictionary<int, string> {
        { 50000, "button" }, { 50002, "checkbox" }, { 50003, "combobox" }, { 50004, "edit" }, { 50005, "link" }, { 50006, "image" },
        { 50007, "listitem" }, { 50008, "list" }, { 50009, "menu" }, { 50011, "menuitem" }, { 50012, "progress" }, { 50013, "radio" },
        { 50018, "tab" }, { 50019, "tabitem" }, { 50020, "text" }, { 50021, "toolbar" }, { 50025, "custom" }, { 50026, "group" },
        { 50030, "document" }, { 50031, "splitbutton" }, { 50032, "window" }, { 50033, "pane" }, { 50036, "table" }, { 50038, "separator" } };
}
