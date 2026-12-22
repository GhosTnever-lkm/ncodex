#![windows_subsystem = "windows"]

use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::ffi::c_void;
use std::io::{self, BufRead, Write};
use std::mem::{size_of, zeroed};
use std::ptr::{null, null_mut};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{BOOL, HWND, LPARAM, LRESULT, POINT, RECT, SIZE, WPARAM};
use windows_sys::Win32::Graphics::Gdi::{
    CreateCompatibleDC, CreateDIBSection, DeleteDC, DeleteObject, EnumDisplaySettingsW, GetDC,
    GetMonitorInfoW, MonitorFromPoint, ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER,
    BI_RGB, BLENDFUNCTION, DEVMODEW, DIB_RGB_COLORS, ENUM_CURRENT_SETTINGS, HBITMAP, HDC,
    MONITORINFOEXW, MONITOR_DEFAULTTONEAREST,
};
use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
use windows_sys::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetSystemMetrics,
    PeekMessageW, RegisterClassExW, SetWindowPos, ShowWindow, TranslateMessage, HWND_TOPMOST, MSG,
    PM_REMOVE, SM_CXSCREEN, SM_CYSCREEN, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_SHOWWINDOW,
    SW_HIDE, SW_SHOWNOACTIVATE, ULW_ALPHA, WNDCLASSEXW, WS_EX_LAYERED, WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_POPUP,
};

// ────────────────────────── Extra Win32 / WinMM / GDI+ FFI ──────────────────────────

const AC_SRC_OVER: u8 = 0x00;
const AC_SRC_ALPHA: u8 = 0x01;
const WDA_EXCLUDEFROMCAPTURE: u32 = 0x0000_0011;
const WM_DISPLAYCHANGE: u32 = 0x007E;
const VK_ESCAPE: i32 = 0x1B;
const VK_PAUSE: i32 = 0x13;
const DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2: isize = -4;

const UNIT_PIXEL: i32 = 2;
const LINE_CAP_ROUND: i32 = 2;
const LINE_JOIN_ROUND: i32 = 2;
const FONT_STYLE_REGULAR: i32 = 0;
const FONT_STYLE_BOLD: i32 = 1;
const STRING_ALIGN_NEAR: i32 = 0;
const STRING_ALIGN_CENTER: i32 = 1;
const SMOOTHING_ANTI_ALIAS: i32 = 4;
const TEXT_HINT_ANTI_ALIAS_GRID_FIT: i32 = 3;
const COMBINE_MODE_REPLACE: i32 = 0;

type GpPtr = *mut c_void;
type GpStatus = i32;
type Argb = u32;

#[repr(C)]
struct UpdateLayeredWindowInfo {
    cb_size: u32,
    hdc_dst: HDC,
    ppt_dst: *const POINT,
    psize: *const SIZE,
    hdc_src: HDC,
    ppt_src: *const POINT,
    cr_key: u32,
    pblend: *const BLENDFUNCTION,
    dw_flags: u32,
    prc_dirty: *const RECT,
}

#[repr(C)]
struct GdiplusStartupInput {
    gdiplus_version: u32,
    debug_event_callback: *const c_void,
    suppress_background_thread: BOOL,
    suppress_external_codecs: BOOL,
}

#[repr(C)]
#[derive(Clone, Copy)]
struct PointF {
    x: f32,
    y: f32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct RectF {
    x: f32,
    y: f32,
    width: f32,
    height: f32,
}

#[link(name = "user32")]
extern "system" {
    fn SetProcessDpiAwarenessContext(value: isize) -> BOOL;
    fn SetProcessDPIAware() -> BOOL;
    fn SetWindowDisplayAffinity(hwnd: HWND, affinity: u32) -> BOOL;
    fn UpdateLayeredWindowIndirect(hwnd: HWND, info: *const UpdateLayeredWindowInfo) -> BOOL;
    fn UpdateLayeredWindow(
        hwnd: HWND,
        hdc_dst: HDC,
        ppt_dst: *const POINT,
        psize: *const SIZE,
        hdc_src: HDC,
        ppt_src: *const POINT,
        cr_key: u32,
        pblend: *const BLENDFUNCTION,
        dw_flags: u32,
    ) -> BOOL;
    fn GetCursorPos(lp_point: *mut POINT) -> BOOL;
    fn GetAsyncKeyState(vkey: i32) -> i16;
}

#[link(name = "shcore")]
extern "system" {
    fn SetProcessDpiAwareness(value: i32) -> i32;
}

#[link(name = "winmm")]
extern "system" {
    fn timeBeginPeriod(period: u32) -> u32;
    fn timeEndPeriod(period: u32) -> u32;
}

#[link(name = "gdiplus")]
extern "system" {
    fn GdiplusStartup(
        token: *mut usize,
        input: *const GdiplusStartupInput,
        output: *mut c_void,
    ) -> GpStatus;
    fn GdiplusShutdown(token: usize);
    fn GdipCreateFromHDC(hdc: HDC, graphics: *mut GpPtr) -> GpStatus;
    fn GdipDeleteGraphics(graphics: GpPtr) -> GpStatus;
    fn GdipSetSmoothingMode(graphics: GpPtr, mode: i32) -> GpStatus;
    fn GdipSetTextRenderingHint(graphics: GpPtr, mode: i32) -> GpStatus;
    fn GdipSetClipRect(
        graphics: GpPtr,
        x: f32,
        y: f32,
        w: f32,
        h: f32,
        combine_mode: i32,
    ) -> GpStatus;
    fn GdipResetClip(graphics: GpPtr) -> GpStatus;
    fn GdipGraphicsClear(graphics: GpPtr, color: Argb) -> GpStatus;
    fn GdipCreatePen1(color: Argb, width: f32, unit: i32, pen: *mut GpPtr) -> GpStatus;
    fn GdipSetPenStartCap(pen: GpPtr, cap: i32) -> GpStatus;
    fn GdipSetPenEndCap(pen: GpPtr, cap: i32) -> GpStatus;
    fn GdipSetPenLineJoin(pen: GpPtr, join: i32) -> GpStatus;
    fn GdipDeletePen(pen: GpPtr) -> GpStatus;
    fn GdipCreateSolidFill(color: Argb, brush: *mut GpPtr) -> GpStatus;
    fn GdipDeleteBrush(brush: GpPtr) -> GpStatus;
    fn GdipCreatePath(fill_mode: i32, path: *mut GpPtr) -> GpStatus;
    fn GdipDeletePath(path: GpPtr) -> GpStatus;
    fn GdipAddPathArc(
        path: GpPtr,
        x: f32,
        y: f32,
        w: f32,
        h: f32,
        start_angle: f32,
        sweep_angle: f32,
    ) -> GpStatus;
    fn GdipClosePathFigure(path: GpPtr) -> GpStatus;
    fn GdipFillPath(graphics: GpPtr, brush: GpPtr, path: GpPtr) -> GpStatus;
    fn GdipDrawPath(graphics: GpPtr, pen: GpPtr, path: GpPtr) -> GpStatus;
    fn GdipDrawEllipse(
        graphics: GpPtr,
        pen: GpPtr,
        x: f32,
        y: f32,
        w: f32,
        h: f32,
    ) -> GpStatus;
    fn GdipFillEllipse(
        graphics: GpPtr,
        brush: GpPtr,
        x: f32,
        y: f32,
        w: f32,
        h: f32,
    ) -> GpStatus;
    fn GdipFillRectangle(
        graphics: GpPtr,
        brush: GpPtr,
        x: f32,
        y: f32,
        w: f32,
        h: f32,
    ) -> GpStatus;
    fn GdipDrawLine(
        graphics: GpPtr,
        pen: GpPtr,
        x1: f32,
        y1: f32,
        x2: f32,
        y2: f32,
    ) -> GpStatus;
    fn GdipDrawBezier(
        graphics: GpPtr,
        pen: GpPtr,
        x1: f32,
        y1: f32,
        x2: f32,
        y2: f32,
        x3: f32,
        y3: f32,
        x4: f32,
        y4: f32,
    ) -> GpStatus;
    fn GdipFillPolygon(
        graphics: GpPtr,
        brush: GpPtr,
        points: *const PointF,
        count: i32,
        fill_mode: i32,
    ) -> GpStatus;
    fn GdipDrawPolygon(
        graphics: GpPtr,
        pen: GpPtr,
        points: *const PointF,
        count: i32,
    ) -> GpStatus;
    fn GdipCreateFontFamilyFromName(
        name: *const u16,
        collection: GpPtr,
        family: *mut GpPtr,
    ) -> GpStatus;
    fn GdipDeleteFontFamily(family: GpPtr) -> GpStatus;
    fn GdipCreateFont(
        family: GpPtr,
        em_size: f32,
        style: i32,
        unit: i32,
        font: *mut GpPtr,
    ) -> GpStatus;
    fn GdipDeleteFont(font: GpPtr) -> GpStatus;
    fn GdipCreateStringFormat(flags: i32, lang: u16, fmt: *mut GpPtr) -> GpStatus;
    fn GdipSetStringFormatAlign(fmt: GpPtr, align: i32) -> GpStatus;
    fn GdipSetStringFormatLineAlign(fmt: GpPtr, align: i32) -> GpStatus;
    fn GdipDeleteStringFormat(fmt: GpPtr) -> GpStatus;
    fn GdipDrawString(
        graphics: GpPtr,
        text: *const u16,
        len: i32,
        font: GpPtr,
        rect: *const RectF,
        fmt: GpPtr,
        brush: GpPtr,
    ) -> GpStatus;
    fn GdipMeasureString(
        graphics: GpPtr,
        text: *const u16,
        len: i32,
        font: GpPtr,
        layout_rect: *const RectF,
        fmt: GpPtr,
        bounding_box: *mut RectF,
        codepoints_fitted: *mut i32,
        lines_filled: *mut i32,
    ) -> GpStatus;
}

// ─────────────────────────────── Helpers ───────────────────────────────

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

fn trunc_chars(s: &str, max_chars: usize) -> String {
    if s.chars().count() <= max_chars {
        s.to_string()
    } else {
        s.chars().take(max_chars).collect()
    }
}

fn argb(a: i32, r: u8, g: u8, b: u8) -> Argb {
    let ac = a.clamp(0, 255) as u32;
    (ac << 24) | ((r as u32) << 16) | ((g as u32) << 8) | (b as u32)
}

fn hex_rgb(name: &str) -> (u8, u8, u8) {
    match name {
        "cyan" => (110, 158, 248),
        "indigo" => (139, 148, 242),
        "violet" => (167, 139, 250),
        "emerald" => (52, 184, 133),
        "amber" => (224, 165, 70),
        "red" => (229, 103, 103),
        "white" => (236, 238, 242),
        _ => (110, 158, 248),
    }
}

fn emit_json<T: Serialize>(v: &T) {
    if let Ok(line) = serde_json::to_string(v) {
        let mut out = io::stdout().lock();
        let _ = writeln!(out, "{line}");
        let _ = out.flush();
    }
}

fn init_dpi() {
    unsafe {
        if SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) == 0 {
            if SetProcessDpiAwareness(2) != 0 {
                let _ = SetProcessDPIAware();
            }
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct MonitorRect {
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
    hz: u32,
}

impl MonitorRect {
    fn width(&self) -> i32 {
        (self.right - self.left).max(1)
    }
    fn height(&self) -> i32 {
        (self.bottom - self.top).max(1)
    }
}

fn query_monitor_for_point(x: i32, y: i32) -> MonitorRect {
    unsafe {
        let hmon = MonitorFromPoint(POINT { x, y }, MONITOR_DEFAULTTONEAREST);
        if !hmon.is_null() {
            let mut mi: MONITORINFOEXW = zeroed();
            mi.monitorInfo.cbSize = size_of::<MONITORINFOEXW>() as u32;
            if GetMonitorInfoW(hmon, &mut mi.monitorInfo as *mut _ as *mut _) != 0 {
                let r = mi.monitorInfo.rcMonitor;
                let mut hz = 60u32;
                let mut dm: DEVMODEW = zeroed();
                dm.dmSize = size_of::<DEVMODEW>() as u16;
                if EnumDisplaySettingsW(mi.szDevice.as_ptr(), ENUM_CURRENT_SETTINGS, &mut dm) != 0
                    && dm.dmDisplayFrequency >= 30
                {
                    hz = dm.dmDisplayFrequency.clamp(60, 144);
                }
                return MonitorRect {
                    left: r.left,
                    top: r.top,
                    right: r.right,
                    bottom: r.bottom,
                    hz,
                };
            }
        }
        let w = GetSystemMetrics(SM_CXSCREEN).max(1280);
        let h = GetSystemMetrics(SM_CYSCREEN).max(720);
        MonitorRect {
            left: 0,
            top: 0,
            right: w,
            bottom: h,
            hz: 60,
        }
    }
}

fn get_cursor_pos() -> (i32, i32) {
    let mut pt = POINT { x: 0, y: 0 };
    unsafe {
        if GetCursorPos(&mut pt) != 0 {
            (pt.x, pt.y)
        } else {
            (
                GetSystemMetrics(SM_CXSCREEN) / 2,
                GetSystemMetrics(SM_CYSCREEN) / 2,
            )
        }
    }
}

// ─────────────────────────────── GDI+ RAII ───────────────────────────────

struct GpGraphics(GpPtr);
impl GpGraphics {
    fn from_hdc(hdc: HDC) -> Option<Self> {
        let mut g: GpPtr = null_mut();
        unsafe {
            if GdipCreateFromHDC(hdc, &mut g) == 0 && !g.is_null() {
                GdipSetSmoothingMode(g, SMOOTHING_ANTI_ALIAS);
                GdipSetTextRenderingHint(g, TEXT_HINT_ANTI_ALIAS_GRID_FIT);
                Some(Self(g))
            } else {
                None
            }
        }
    }
    fn clear(&self, color: Argb) {
        unsafe {
            GdipGraphicsClear(self.0, color);
        }
    }
    fn set_clip(&self, r: RECT) {
        unsafe {
            GdipSetClipRect(
                self.0,
                r.left as f32,
                r.top as f32,
                (r.right - r.left).max(0) as f32,
                (r.bottom - r.top).max(0) as f32,
                COMBINE_MODE_REPLACE,
            );
        }
    }
    fn reset_clip(&self) {
        unsafe {
            GdipResetClip(self.0);
        }
    }
}
impl Drop for GpGraphics {
    fn drop(&mut self) {
        unsafe {
            if !self.0.is_null() {
                GdipDeleteGraphics(self.0);
            }
        }
    }
}

struct GpPen(GpPtr);
impl GpPen {
    fn new(color: Argb, width: f32) -> Self {
        let mut p: GpPtr = null_mut();
        unsafe {
            GdipCreatePen1(color, width, UNIT_PIXEL, &mut p);
            if !p.is_null() {
                GdipSetPenStartCap(p, LINE_CAP_ROUND);
                GdipSetPenEndCap(p, LINE_CAP_ROUND);
                GdipSetPenLineJoin(p, LINE_JOIN_ROUND);
            }
        }
        Self(p)
    }
}
impl Drop for GpPen {
    fn drop(&mut self) {
        unsafe {
            if !self.0.is_null() {
                GdipDeletePen(self.0);
            }
        }
    }
}

struct GpBrush(GpPtr);
impl GpBrush {
    fn new(color: Argb) -> Self {
        let mut b: GpPtr = null_mut();
        unsafe {
            GdipCreateSolidFill(color, &mut b);
        }
        Self(b)
    }
}
impl Drop for GpBrush {
    fn drop(&mut self) {
        unsafe {
            if !self.0.is_null() {
                GdipDeleteBrush(self.0);
            }
        }
    }
}

struct GpPath(GpPtr);
impl GpPath {
    fn round_rect(x: f32, y: f32, w: f32, h: f32, r: f32) -> Self {
        let mut p: GpPtr = null_mut();
        unsafe {
            GdipCreatePath(0, &mut p);
            if !p.is_null() {
                let rad = r.clamp(1.0, (w * 0.5).min(h * 0.5).max(1.0));
                let d = rad * 2.0;
                GdipAddPathArc(p, x, y, d, d, 180.0, 90.0);
                GdipAddPathArc(p, x + w - d, y, d, d, 270.0, 90.0);
                GdipAddPathArc(p, x + w - d, y + h - d, d, d, 0.0, 90.0);
                GdipAddPathArc(p, x, y + h - d, d, d, 90.0, 90.0);
                GdipClosePathFigure(p);
            }
        }
        Self(p)
    }
}
impl Drop for GpPath {
    fn drop(&mut self) {
        unsafe {
            if !self.0.is_null() {
                GdipDeletePath(self.0);
            }
        }
    }
}

fn fill_round_rect(g: GpPtr, x: f32, y: f32, w: f32, h: f32, r: f32, color: Argb) {
    let path = GpPath::round_rect(x, y, w, h, r);
    if path.0.is_null() {
        return;
    }
    let br = GpBrush::new(color);
    unsafe {
        if !br.0.is_null() {
            GdipFillPath(g, br.0, path.0);
        }
    }
}

fn draw_round_rect(g: GpPtr, x: f32, y: f32, w: f32, h: f32, r: f32, color: Argb, width: f32) {
    let path = GpPath::round_rect(x, y, w, h, r);
    if path.0.is_null() {
        return;
    }
    let pen = GpPen::new(color, width);
    unsafe {
        if !pen.0.is_null() {
            GdipDrawPath(g, pen.0, path.0);
        }
    }
}

struct FontCache {
    family: GpPtr,
    hud: GpPtr,
    sub: GpPtr,
    tag: GpPtr,
    sf_left: GpPtr,
    sf_center: GpPtr,
}

impl FontCache {
    fn new() -> Self {
        unsafe {
            let mut family: GpPtr = null_mut();
            let segoe = wide("Segoe UI");
            GdipCreateFontFamilyFromName(segoe.as_ptr(), null_mut(), &mut family);
            if family.is_null() {
                let arial = wide("Arial");
                GdipCreateFontFamilyFromName(arial.as_ptr(), null_mut(), &mut family);
            }
            let mut hud: GpPtr = null_mut();
            let mut sub: GpPtr = null_mut();
            let mut tag: GpPtr = null_mut();
            if !family.is_null() {
                GdipCreateFont(family, 13.5, FONT_STYLE_BOLD, UNIT_PIXEL, &mut hud);
                GdipCreateFont(family, 11.0, FONT_STYLE_REGULAR, UNIT_PIXEL, &mut sub);
                GdipCreateFont(family, 11.5, FONT_STYLE_BOLD, UNIT_PIXEL, &mut tag);
            }
            let mut sf_left: GpPtr = null_mut();
            let mut sf_center: GpPtr = null_mut();
            GdipCreateStringFormat(0, 0, &mut sf_left);
            if !sf_left.is_null() {
                GdipSetStringFormatAlign(sf_left, STRING_ALIGN_NEAR);
                GdipSetStringFormatLineAlign(sf_left, STRING_ALIGN_CENTER);
            }
            GdipCreateStringFormat(0, 0, &mut sf_center);
            if !sf_center.is_null() {
                GdipSetStringFormatAlign(sf_center, STRING_ALIGN_CENTER);
                GdipSetStringFormatLineAlign(sf_center, STRING_ALIGN_CENTER);
            }
            Self {
                family,
                hud,
                sub,
                tag,
                sf_left,
                sf_center,
            }
        }
    }

    fn measure(&self, g: GpPtr, text: &str, font: GpPtr, sf: GpPtr) -> (f32, f32) {
        if text.is_empty() || font.is_null() {
            return (0.0, 0.0);
        }
        let w = wide(text);
        let layout = RectF {
            x: 0.0,
            y: 0.0,
            width: 900.0,
            height: 60.0,
        };
        let mut bounds = RectF::default();
        unsafe {
            GdipMeasureString(
                g,
                w.as_ptr(),
                -1,
                font,
                &layout,
                sf,
                &mut bounds,
                null_mut(),
                null_mut(),
            );
        }
        (bounds.width, bounds.height)
    }

    fn draw(&self, g: GpPtr, text: &str, x: f32, y: f32, w: f32, h: f32, font: GpPtr, sf: GpPtr, color: Argb) {
        if text.is_empty() || font.is_null() {
            return;
        }
        let ws = wide(text);
        let rc = RectF {
            x,
            y,
            width: w,
            height: h,
        };
        let br = GpBrush::new(color);
        unsafe {
            if !br.0.is_null() {
                GdipDrawString(g, ws.as_ptr(), -1, font, &rc, sf, br.0);
            }
        }
    }
}

impl Drop for FontCache {
    fn drop(&mut self) {
        unsafe {
            for f in [self.hud, self.sub, self.tag] {
                if !f.is_null() {
                    GdipDeleteFont(f);
                }
            }
            if !self.family.is_null() {
                GdipDeleteFontFamily(self.family);
            }
            for s in [self.sf_left, self.sf_center] {
                if !s.is_null() {
                    GdipDeleteStringFormat(s);
                }
            }
        }
    }
}

// ─────────────────────────────── Layered Window ───────────────────────────────

struct LayeredSurface {
    hwnd: HWND,
    scr_dc: HDC,
    mem_dc: HDC,
    dib: HBITMAP,
    old_bmp: *mut c_void,
    w: i32,
    h: i32,
    visible: bool,
    wda_ok: bool,
    initialized: bool,
}

impl LayeredSurface {
    fn new(class_name: &[u16], title: &str, x: i32, y: i32, w: i32, h: i32) -> Option<Self> {
        unsafe {
            let hinst = GetModuleHandleW(null());
            let title_w = wide(title);
            let ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE;
            let hwnd = CreateWindowExW(
                ex,
                class_name.as_ptr(),
                title_w.as_ptr(),
                WS_POPUP,
                x,
                y,
                w.max(1),
                h.max(1),
                null_mut(),
                null_mut(),
                hinst,
                null_mut(),
            );
            if hwnd.is_null() {
                return None;
            }
            let wda_ok = SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE) != 0;
            let scr_dc = GetDC(null_mut());
            let mem_dc = CreateCompatibleDC(scr_dc);
            let mut s = Self {
                hwnd,
                scr_dc,
                mem_dc,
                dib: null_mut(),
                old_bmp: null_mut(),
                w: 0,
                h: 0,
                visible: false,
                wda_ok,
                initialized: false,
            };
            s.resize_dib(w.max(1), h.max(1));
            Some(s)
        }
    }

    fn resize_dib(&mut self, w: i32, h: i32) {
        let w = w.max(1);
        let h = h.max(1);
        if self.w == w && self.h == h && !self.dib.is_null() {
            return;
        }
        unsafe {
            if !self.old_bmp.is_null() && !self.mem_dc.is_null() {
                SelectObject(self.mem_dc, self.old_bmp);
                self.old_bmp = null_mut();
            }
            if !self.dib.is_null() {
                DeleteObject(self.dib);
                self.dib = null_mut();
            }
            let mut bmi: BITMAPINFO = zeroed();
            bmi.bmiHeader.biSize = size_of::<BITMAPINFOHEADER>() as u32;
            bmi.bmiHeader.biWidth = w;
            bmi.bmiHeader.biHeight = -h;
            bmi.bmiHeader.biPlanes = 1;
            bmi.bmiHeader.biBitCount = 32;
            bmi.bmiHeader.biCompression = BI_RGB;
            let mut bits: *mut c_void = null_mut();
            let dib = CreateDIBSection(self.mem_dc, &bmi, DIB_RGB_COLORS, &mut bits, null_mut(), 0);
            if !dib.is_null() {
                self.old_bmp = SelectObject(self.mem_dc, dib);
                self.dib = dib;
                self.w = w;
                self.h = h;
                self.initialized = false;
            }
        }
    }

    fn show(&mut self) {
        if !self.visible {
            unsafe {
                ShowWindow(self.hwnd, SW_SHOWNOACTIVATE);
            }
            self.visible = true;
        }
    }

    fn hide(&mut self) {
        if self.visible {
            unsafe {
                ShowWindow(self.hwnd, SW_HIDE);
            }
            self.visible = false;
            self.initialized = false;
        }
    }

    fn ensure_topmost(&self) {
        if self.visible {
            unsafe {
                SetWindowPos(
                    self.hwnd,
                    HWND_TOPMOST,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                );
            }
        }
    }

    fn move_only(&self, x: i32, y: i32) {
        unsafe {
            SetWindowPos(
                self.hwnd,
                HWND_TOPMOST,
                x,
                y,
                0,
                0,
                SWP_NOSIZE | SWP_NOACTIVATE | if self.visible { SWP_SHOWWINDOW } else { 0 },
            );
        }
    }

    fn present_full(&mut self, x: i32, y: i32, alpha: u8) {
        let pt_dst = POINT { x, y };
        let sz = SIZE {
            cx: self.w,
            cy: self.h,
        };
        let pt_src = POINT { x: 0, y: 0 };
        let blend = BLENDFUNCTION {
            BlendOp: AC_SRC_OVER,
            BlendFlags: 0,
            SourceConstantAlpha: alpha,
            AlphaFormat: AC_SRC_ALPHA,
        };
        unsafe {
            UpdateLayeredWindow(
                self.hwnd,
                self.scr_dc,
                &pt_dst,
                &sz,
                self.mem_dc,
                &pt_src,
                0,
                &blend,
                ULW_ALPHA,
            );
        }
        self.initialized = true;
    }

    fn set_alpha_only(&self, alpha: u8) {
        if !self.initialized {
            return;
        }
        let blend = BLENDFUNCTION {
            BlendOp: AC_SRC_OVER,
            BlendFlags: 0,
            SourceConstantAlpha: alpha,
            AlphaFormat: AC_SRC_ALPHA,
        };
        unsafe {
            UpdateLayeredWindow(
                self.hwnd,
                null_mut(),
                null(),
                null(),
                null_mut(),
                null(),
                0,
                &blend,
                ULW_ALPHA,
            );
        }
    }

    fn present_dirty(&mut self, x: i32, y: i32, dirty: Option<RECT>) {
        if !self.initialized || dirty.is_none() {
            self.present_full(x, y, 255);
            return;
        }
        let d = dirty.unwrap();
        let clamped = RECT {
            left: d.left.clamp(0, self.w),
            top: d.top.clamp(0, self.h),
            right: d.right.clamp(0, self.w),
            bottom: d.bottom.clamp(0, self.h),
        };
        if clamped.right <= clamped.left || clamped.bottom <= clamped.top {
            return;
        }
        let pt_dst = POINT { x, y };
        let sz = SIZE {
            cx: self.w,
            cy: self.h,
        };
        let pt_src = POINT { x: 0, y: 0 };
        let blend = BLENDFUNCTION {
            BlendOp: AC_SRC_OVER,
            BlendFlags: 0,
            SourceConstantAlpha: 255,
            AlphaFormat: AC_SRC_ALPHA,
        };
        let info = UpdateLayeredWindowInfo {
            cb_size: size_of::<UpdateLayeredWindowInfo>() as u32,
            hdc_dst: self.scr_dc,
            ppt_dst: &pt_dst,
            psize: &sz,
            hdc_src: self.mem_dc,
            ppt_src: &pt_src,
            cr_key: 0,
            pblend: &blend,
            dw_flags: ULW_ALPHA,
            prc_dirty: &clamped,
        };
        unsafe {
            if UpdateLayeredWindowIndirect(self.hwnd, &info) == 0 {
                self.present_full(x, y, 255);
            }
        }
    }
}

impl Drop for LayeredSurface {
    fn drop(&mut self) {
        unsafe {
            if !self.old_bmp.is_null() && !self.mem_dc.is_null() {
                SelectObject(self.mem_dc, self.old_bmp);
            }
            if !self.dib.is_null() {
                DeleteObject(self.dib);
            }
            if !self.mem_dc.is_null() {
                DeleteDC(self.mem_dc);
            }
            if !self.scr_dc.is_null() {
                ReleaseDC(null_mut(), self.scr_dc);
            }
            if !self.hwnd.is_null() {
                DestroyWindow(self.hwnd);
            }
        }
    }
}

// ─────────────────────────────── IPC Protocol ───────────────────────────────

#[derive(Deserialize, Debug)]
#[serde(tag = "cmd", rename_all = "snake_case")]
enum Command {
    Config {
        enabled: Option<bool>,
        mode: Option<String>,
        speed: Option<String>,
        takeover_guard: Option<bool>,
        idle_timeout_sec: Option<f64>,
    },
    SessionBegin {
        mode: Option<String>,
        label: Option<String>,
        sub: Option<String>,
    },
    SessionTouch,
    SessionThinking {
        label: Option<String>,
    },
    SessionEnd,
    Hud {
        text: Option<String>,
        sub: Option<String>,
        cursor_label: Option<String>,
    },
    Move {
        x: i32,
        y: i32,
        label: Option<String>,
        speed: Option<String>,
        straight: Option<bool>,
        instant: Option<bool>,
    },
    Ripple {
        x: i32,
        y: i32,
        button: Option<String>,
        count: Option<u32>,
    },
    Highlight {
        x: i32,
        y: i32,
        w: i32,
        h: i32,
        label: Option<String>,
        color: Option<String>,
        duration: Option<f64>,
    },
    Arrow {
        to_x: i32,
        to_y: i32,
        from_x: Option<i32>,
        from_y: Option<i32>,
        label: Option<String>,
        color: Option<String>,
        duration: Option<f64>,
    },
    Badge {
        x: i32,
        y: i32,
        text: String,
        color: Option<String>,
        duration: Option<f64>,
    },
    DragGuard {
        active: bool,
        expected_x: Option<i32>,
        expected_y: Option<i32>,
    },
    Abort {
        reason: Option<String>,
    },
    Clear,
    Demo,
    Stats,
    Ping,
    Quit,
}

#[derive(Serialize)]
#[serde(tag = "event", rename_all = "snake_case")]
enum Event {
    Ready {
        hwnd: usize,
        wda_ok: bool,
        refresh_hz: u32,
        monitor: [i32; 4],
    },
    Abort {
        reason: String,
    },
    Stats {
        state: &'static str,
        fps: f32,
        frame_ms: f32,
        visible: bool,
        refresh_hz: u32,
        monitor: [i32; 4],
        demo_running: bool,
    },
    Pong,
}

// ─────────────────────────────── Visual State ───────────────────────────────

#[derive(Clone, Copy, PartialEq, Eq)]
enum OverlayState {
    Hidden,
    Active,
    Thinking,
    Aborted,
}

impl OverlayState {
    fn as_str(&self) -> &'static str {
        match self {
            Self::Hidden => "hidden",
            Self::Active => "active",
            Self::Thinking => "thinking",
            Self::Aborted => "aborted",
        }
    }
}

struct MoveAnim {
    sx: f32,
    sy: f32,
    c1x: f32,
    c1y: f32,
    c2x: f32,
    c2y: f32,
    tx: f32,
    ty: f32,
    start: Instant,
    duration: f32,
}

struct Ripple {
    x: f32,
    y: f32,
    start: Instant,
    dur: f32,
    color: (u8, u8, u8),
}

struct Highlight {
    x: f32,
    y: f32,
    w: f32,
    h: f32,
    label: String,
    color: (u8, u8, u8),
    start: Instant,
    end: Instant,
}

struct Arrow {
    x1: f32,
    y1: f32,
    x2: f32,
    y2: f32,
    label: String,
    color: (u8, u8, u8),
    end: Instant,
}

struct Badge {
    x: f32,
    y: f32,
    text: String,
    color: (u8, u8, u8),
    end: Instant,
}

struct DemoState {
    start: Instant,
    stage: u8,
    saved_enabled: bool,
    saved_mode: String,
}

fn speed_params(speed: &str) -> (f32, f32) {
    match speed {
        "instant" => (0.0, 0.0),
        "turbo" => (0.045, 0.115),
        "fast" => (0.085, 0.20),
        "normal" => (0.16, 0.34),
        "smooth" => (0.26, 0.50),
        _ => (0.085, 0.20),
    }
}

fn rect_union(a: Option<RECT>, b: RECT) -> Option<RECT> {
    Some(match a {
        None => b,
        Some(x) => RECT {
            left: x.left.min(b.left),
            top: x.top.min(b.top),
            right: x.right.max(b.right),
            bottom: x.bottom.max(b.bottom),
        },
    })
}

fn expand_rect(r: RECT, pad: i32) -> RECT {
    RECT {
        left: r.left - pad,
        top: r.top - pad,
        right: r.right + pad,
        bottom: r.bottom + pad,
    }
}

struct BorderStrips {
    top: LayeredSurface,
    bottom: LayeredSurface,
    left: LayeredSurface,
    right: LayeredSurface,
    painted_key: Option<(MonitorRect, (u8, u8, u8))>,
    last_alpha: u8,
}

const BORDER_THICK: i32 = 18;

impl BorderStrips {
    fn new(cls: &[u16], mon: MonitorRect) -> Option<Self> {
        Some(Self {
            top: LayeredSurface::new(cls, "NcodexBorderT", mon.left, mon.top, mon.width(), BORDER_THICK)?,
            bottom: LayeredSurface::new(
                cls,
                "NcodexBorderB",
                mon.left,
                mon.bottom - BORDER_THICK,
                mon.width(),
                BORDER_THICK,
            )?,
            left: LayeredSurface::new(cls, "NcodexBorderL", mon.left, mon.top, BORDER_THICK, mon.height())?,
            right: LayeredSurface::new(
                cls,
                "NcodexBorderR",
                mon.right - BORDER_THICK,
                mon.top,
                BORDER_THICK,
                mon.height(),
            )?,
            painted_key: None,
            last_alpha: 0,
        })
    }

    fn all_wda_ok(&self) -> bool {
        self.top.wda_ok && self.bottom.wda_ok && self.left.wda_ok && self.right.wda_ok
    }

    fn hide(&mut self) {
        self.top.hide();
        self.bottom.hide();
        self.left.hide();
        self.right.hide();
        self.last_alpha = 0;
    }

    fn ensure_topmost(&self) {
        self.top.ensure_topmost();
        self.bottom.ensure_topmost();
        self.left.ensure_topmost();
        self.right.ensure_topmost();
    }

    fn paint_and_show(&mut self, mon: MonitorRect, color: (u8, u8, u8), alpha: u8) {
        let key = (mon, color);
        if self.painted_key != Some(key) {
            let (r, gr, b) = color;
            self.top.resize_dib(mon.width(), BORDER_THICK);
            self.bottom.resize_dib(mon.width(), BORDER_THICK);
            self.left.resize_dib(BORDER_THICK, mon.height());
            self.right.resize_dib(BORDER_THICK, mon.height());

            // Top strip
            if let Some(g) = GpGraphics::from_hdc(self.top.mem_dc) {
                g.clear(0);
                for (y, th, a) in [(0.0, 4.0, 195), (4.0, 5.0, 82), (9.0, 8.0, 28)] {
                    let br = GpBrush::new(argb(a, r, gr, b));
                    unsafe { GdipFillRectangle(g.0, br.0, 0.0, y, mon.width() as f32, th); }
                }
            }
            // Bottom strip
            if let Some(g) = GpGraphics::from_hdc(self.bottom.mem_dc) {
                g.clear(0);
                let h = BORDER_THICK as f32;
                for (y, th, a) in [(h - 4.0, 4.0, 195), (h - 9.0, 5.0, 82), (h - 17.0, 8.0, 28)] {
                    let br = GpBrush::new(argb(a, r, gr, b));
                    unsafe { GdipFillRectangle(g.0, br.0, 0.0, y, mon.width() as f32, th); }
                }
            }
            // Left strip
            if let Some(g) = GpGraphics::from_hdc(self.left.mem_dc) {
                g.clear(0);
                for (x, tw, a) in [(0.0, 4.0, 195), (4.0, 5.0, 82), (9.0, 8.0, 28)] {
                    let br = GpBrush::new(argb(a, r, gr, b));
                    unsafe { GdipFillRectangle(g.0, br.0, x, 0.0, tw, mon.height() as f32); }
                }
            }
            // Right strip
            if let Some(g) = GpGraphics::from_hdc(self.right.mem_dc) {
                g.clear(0);
                let w = BORDER_THICK as f32;
                for (x, tw, a) in [(w - 4.0, 4.0, 195), (w - 9.0, 5.0, 82), (w - 17.0, 8.0, 28)] {
                    let br = GpBrush::new(argb(a, r, gr, b));
                    unsafe { GdipFillRectangle(g.0, br.0, x, 0.0, tw, mon.height() as f32); }
                }
            }

            self.top.show();
            self.bottom.show();
            self.left.show();
            self.right.show();
            self.top.present_full(mon.left, mon.top, alpha);
            self.bottom.present_full(mon.left, mon.bottom - BORDER_THICK, alpha);
            self.left.present_full(mon.left, mon.top, alpha);
            self.right.present_full(mon.right - BORDER_THICK, mon.top, alpha);
            self.painted_key = Some(key);
            self.last_alpha = alpha;
            return;
        }

        if !self.top.visible {
            self.top.show();
            self.bottom.show();
            self.left.show();
            self.right.show();
            self.top.present_full(mon.left, mon.top, alpha);
            self.bottom.present_full(mon.left, mon.bottom - BORDER_THICK, alpha);
            self.left.present_full(mon.left, mon.top, alpha);
            self.right.present_full(mon.right - BORDER_THICK, mon.top, alpha);
            self.last_alpha = alpha;
        } else if alpha.abs_diff(self.last_alpha) >= 2 {
            // GPU-composited alpha update — zero bitmap redraw/upload!
            self.top.set_alpha_only(alpha);
            self.bottom.set_alpha_only(alpha);
            self.left.set_alpha_only(alpha);
            self.right.set_alpha_only(alpha);
            self.last_alpha = alpha;
        }
    }
}

// ─────────────────────────────── Engine ───────────────────────────────

const CURSOR_W: i32 = 340;
const CURSOR_H: i32 = 92;
const HUD_W: i32 = 520;
const HUD_H: i32 = 60;

struct Engine {
    fonts: FontCache,
    mon: MonitorRect,
    cursor_win: LayeredSurface,
    hud_win: LayeredSurface,
    canvas_win: LayeredSurface,
    borders: BorderStrips,

    // Config
    enabled: bool,
    mode: String,
    mouse_speed: String,
    takeover_guard: bool,
    idle_timeout: Duration,

    // State
    state: OverlayState,
    hud_text: String,
    hud_sub: String,
    cursor_label: String,
    cursor_pos: (f32, f32),
    last_activity: Instant,
    abort_until: Option<Instant>,
    move_anim: Option<MoveAnim>,
    trail: VecDeque<(f32, f32, Instant)>,
    ripples: Vec<Ripple>,
    highlights: Vec<Highlight>,
    arrows: Vec<Arrow>,
    badges: Vec<Badge>,
    demo: Option<DemoState>,

    // Takeover guard
    last_esc_down: bool,
    last_esc_at: Option<Instant>,
    drag_guard_active: bool,
    drag_expected: Option<(i32, i32)>,
    drag_jerk_hits: u32,

    // Dirty / Cache tracking
    prev_canvas_dirty: Option<RECT>,
    last_cursor_sig: Option<(String, &'static str, bool, bool, bool)>,
    last_hud_sig: Option<(String, String, &'static str, String, u8, MonitorRect)>,
    last_topmost_at: Instant,
    last_stats_at: Instant,
    hi_res_timer: bool,

    // Metrics
    boot_at: Instant,
    frame_ms: f32,
    fps_est: f32,
    frames_in_win: u32,
    fps_win_start: Instant,
    quit: bool,
}

unsafe extern "system" fn wnd_proc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    DefWindowProcW(hwnd, msg, wp, lp)
}

impl Engine {
    fn new() -> Option<Self> {
        let (cx, cy) = get_cursor_pos();
        let mon = query_monitor_for_point(cx, cy);
        let cls_name = wide(&format!("NcodexSkydiveOverlay_{}", std::process::id()));
        unsafe {
            let hinst = GetModuleHandleW(null());
            let mut wc: WNDCLASSEXW = zeroed();
            wc.cbSize = size_of::<WNDCLASSEXW>() as u32;
            wc.lpfnWndProc = Some(wnd_proc);
            wc.hInstance = hinst;
            wc.lpszClassName = cls_name.as_ptr();
            RegisterClassExW(&wc);
        }

        let cursor_win = LayeredSurface::new(&cls_name, "NcodexCursor", cx, cy, CURSOR_W, CURSOR_H)?;
        let hud_win = LayeredSurface::new(&cls_name, "NcodexHud", mon.left, mon.top + 12, HUD_W, HUD_H)?;
        let canvas_win = LayeredSurface::new(&cls_name, "NcodexCanvas", mon.left, mon.top, mon.width(), mon.height())?;
        let borders = BorderStrips::new(&cls_name, mon)?;

        let wda_ok = cursor_win.wda_ok && hud_win.wda_ok && canvas_win.wda_ok && borders.all_wda_ok();
        emit_json(&Event::Ready {
            hwnd: canvas_win.hwnd as usize,
            wda_ok,
            refresh_hz: mon.hz,
            monitor: [mon.left, mon.top, mon.right, mon.bottom],
        });

        let now = Instant::now();
        Some(Self {
            fonts: FontCache::new(),
            mon,
            cursor_win,
            hud_win,
            canvas_win,
            borders,
            enabled: true,
            mode: "control".into(),
            mouse_speed: "fast".into(),
            takeover_guard: true,
            idle_timeout: Duration::from_secs(15),
            state: OverlayState::Hidden,
            hud_text: "Ncodex управляет ПК".into(),
            hud_sub: "2×Esc или Pause — стоп".into(),
            cursor_label: String::new(),
            cursor_pos: (cx as f32, cy as f32),
            last_activity: now,
            abort_until: None,
            move_anim: None,
            trail: VecDeque::with_capacity(48),
            ripples: Vec::new(),
            highlights: Vec::new(),
            arrows: Vec::new(),
            badges: Vec::new(),
            demo: None,
            last_esc_down: false,
            last_esc_at: None,
            drag_guard_active: false,
            drag_expected: None,
            drag_jerk_hits: 0,
            prev_canvas_dirty: None,
            last_cursor_sig: None,
            last_hud_sig: None,
            last_topmost_at: now,
            last_stats_at: now,
            hi_res_timer: false,
            boot_at: now,
            frame_ms: 0.0,
            fps_est: 0.0,
            frames_in_win: 0,
            fps_win_start: now,
            quit: false,
        })
    }

    fn set_hi_res(&mut self, on: bool) {
        if on != self.hi_res_timer {
            unsafe {
                if on {
                    timeBeginPeriod(1);
                } else {
                    timeEndPeriod(1);
                }
            }
            self.hi_res_timer = on;
        }
    }

    fn switch_monitor_for(&mut self, x: i32, y: i32) {
        let nm = query_monitor_for_point(x, y);
        if nm != self.mon {
            self.mon = nm;
            self.canvas_win.resize_dib(nm.width(), nm.height());
            self.prev_canvas_dirty = None;
            self.last_hud_sig = None;
            self.borders.painted_key = None;
        }
    }

    fn default_hud_sub(&self) -> String {
        if self.mode == "guide" {
            "Режим подсказок · без кликов".into()
        } else {
            "2×Esc или Pause — стоп".into()
        }
    }

    fn handle_cmd(&mut self, cmd: Command) {
        let now = Instant::now();
        match cmd {
            Command::Config {
                enabled,
                mode,
                speed,
                takeover_guard,
                idle_timeout_sec,
            } => {
                if let Some(e) = enabled {
                    self.enabled = e;
                    if !e && self.demo.is_none() {
                        self.clear_all();
                    }
                }
                if let Some(m) = mode {
                    if m == "control" || m == "guide" {
                        self.mode = m;
                    }
                }
                if let Some(s) = speed {
                    if matches!(s.as_str(), "instant" | "turbo" | "fast" | "normal" | "smooth") {
                        self.mouse_speed = s;
                    }
                }
                if let Some(g) = takeover_guard {
                    self.takeover_guard = g;
                }
                if let Some(sec) = idle_timeout_sec {
                    self.idle_timeout = Duration::from_secs_f64(sec.clamp(3.0, 120.0));
                }
            }
            Command::SessionBegin { mode, label, sub } => {
                if !self.enabled {
                    return;
                }
                if let Some(m) = mode {
                    if m == "control" || m == "guide" {
                        self.mode = m;
                    }
                }
                // Preserve existing cursor position & label on sticky resume!
                let was_hidden = self.state == OverlayState::Hidden || self.state == OverlayState::Aborted;
                if was_hidden {
                    let (px, py) = get_cursor_pos();
                    self.cursor_pos = (px as f32, py as f32);
                    self.switch_monitor_for(px, py);
                    self.last_esc_down = unsafe { (GetAsyncKeyState(VK_ESCAPE) as u16 & 0x8000) != 0 };
                    self.last_esc_at = None;
                    self.fps_win_start = now;
                    self.frames_in_win = 0;
                }
                self.state = OverlayState::Active;
                self.abort_until = None;
                self.last_activity = now;
                if let Some(l) = label {
                    if !l.is_empty() {
                        self.hud_text = trunc_chars(&l, 68);
                    }
                } else if was_hidden {
                    self.hud_text = if self.mode == "guide" {
                        "Ncodex показывает подсказки".into()
                    } else {
                        "Ncodex управляет ПК".into()
                    };
                }
                self.hud_sub = sub.unwrap_or_else(|| self.default_hud_sub());
            }
            Command::SessionTouch => {
                if self.enabled && self.state != OverlayState::Hidden && self.state != OverlayState::Aborted {
                    self.last_activity = now;
                }
            }
            Command::SessionThinking { label } => {
                if !self.enabled || self.state == OverlayState::Hidden || self.state == OverlayState::Aborted {
                    return;
                }
                self.state = OverlayState::Thinking;
                self.last_activity = now;
                self.drag_guard_active = false;
                self.drag_expected = None;
                self.hud_text = trunc_chars(&label.unwrap_or_else(|| "ИИ думает…".into()), 68);
                self.hud_sub = "Ожидание следующего шага · 2×Esc — стоп".into();
            }
            Command::SessionEnd => {
                if self.state != OverlayState::Aborted {
                    self.hide_all();
                }
            }
            Command::Hud {
                text,
                sub,
                cursor_label,
            } => {
                if !self.enabled {
                    return;
                }
                if let Some(t) = text {
                    if !t.is_empty() {
                        self.hud_text = trunc_chars(&t, 68);
                    }
                }
                if let Some(s) = sub {
                    self.hud_sub = trunc_chars(&s, 68);
                }
                if let Some(cl) = cursor_label {
                    self.cursor_label = trunc_chars(&cl, 32);
                }
                self.last_activity = now;
                if self.state == OverlayState::Thinking {
                    self.state = OverlayState::Active;
                }
            }
            Command::Move {
                x,
                y,
                label,
                speed,
                straight,
                instant,
            } => {
                if !self.enabled {
                    return;
                }
                self.switch_monitor_for(x, y);
                if self.state == OverlayState::Hidden || self.state == OverlayState::Thinking {
                    self.state = OverlayState::Active;
                    if self.hud_text.is_empty() || self.hud_text == "ИИ думает…" {
                        self.hud_text = if self.mode == "guide" {
                            "Ncodex показывает подсказки".into()
                        } else {
                            "Ncodex управляет ПК".into()
                        };
                        self.hud_sub = self.default_hud_sub();
                    }
                }
                self.last_activity = now;
                if let Some(l) = label {
                    if !l.is_empty() {
                        self.cursor_label = trunc_chars(&l, 32);
                    }
                }
                let (sx, sy) = self.cursor_pos;
                let tx = x as f32;
                let ty = y as f32;
                let dx = tx - sx;
                let dy = ty - sy;
                let dist = dx.hypot(dy);
                let eff_speed = speed.as_deref().unwrap_or(&self.mouse_speed);
                let (min_d, max_d) = speed_params(eff_speed);
                if instant.unwrap_or(false) || max_d <= 0.0 || dist < 3.0 {
                    self.move_anim = None;
                    self.cursor_pos = (tx, ty);
                    self.trail.push_back((tx, ty, now));
                } else {
                    let ratio = (dist / 1400.0).min(1.0);
                    let duration = min_d + (max_d - min_d) * ratio.powf(0.65);
                    let (c1x, c1y, c2x, c2y) = if straight.unwrap_or(false) {
                        (sx + dx * 0.33, sy + dy * 0.33, sx + dx * 0.67, sy + dy * 0.67)
                    } else {
                        let nx = -dy / dist;
                        let ny = dx / dist;
                        let sign = if ((x + sy as i32) & 1) == 0 { 1.0 } else { -1.0 };
                        let arc = (dist * 0.11).min(52.0) * sign;
                        (
                            sx + dx * 0.30 + nx * arc * 0.75,
                            sy + dy * 0.30 + ny * arc * 0.75,
                            sx + dx * 0.72 + nx * arc * 0.35,
                            sy + dy * 0.72 + ny * arc * 0.35,
                        )
                    };
                    self.move_anim = Some(MoveAnim {
                        sx,
                        sy,
                        c1x,
                        c1y,
                        c2x,
                        c2y,
                        tx,
                        ty,
                        start: now,
                        duration,
                    });
                }
            }
            Command::Ripple {
                x,
                y,
                button,
                count,
            } => {
                if !self.enabled {
                    return;
                }
                self.switch_monitor_for(x, y);
                let col = match button.as_deref().unwrap_or("left") {
                    "right" => hex_rgb("violet"),
                    "middle" => hex_rgb("amber"),
                    _ => hex_rgb("cyan"),
                };
                let cnt = count.unwrap_or(1).clamp(1, 3);
                for k in 0..cnt {
                    self.ripples.push(Ripple {
                        x: x as f32,
                        y: y as f32,
                        start: now + Duration::from_millis((k * 90) as u64),
                        dur: 0.50,
                        color: col,
                    });
                }
                self.cursor_pos = (x as f32, y as f32);
                self.last_activity = now;
                if self.state == OverlayState::Hidden || self.state == OverlayState::Thinking {
                    self.state = OverlayState::Active;
                }
            }
            Command::Highlight {
                x,
                y,
                w,
                h,
                label,
                color,
                duration,
            } => {
                if !self.enabled {
                    return;
                }
                self.switch_monitor_for(x + w / 2, y + h / 2);
                let dur = duration.unwrap_or(2.2).clamp(0.3, 30.0);
                self.highlights.push(Highlight {
                    x: x as f32,
                    y: y as f32,
                    w: (w as f32).max(16.0),
                    h: (h as f32).max(16.0),
                    label: trunc_chars(&label.unwrap_or_default(), 48),
                    color: hex_rgb(color.as_deref().unwrap_or("cyan")),
                    start: now,
                    end: now + Duration::from_secs_f64(dur),
                });
                if self.highlights.len() > 14 {
                    self.highlights.remove(0);
                }
                self.last_activity = now;
                if self.state == OverlayState::Hidden {
                    self.state = OverlayState::Active;
                }
            }
            Command::Arrow {
                to_x,
                to_y,
                from_x,
                from_y,
                label,
                color,
                duration,
            } => {
                if !self.enabled {
                    return;
                }
                self.switch_monitor_for(to_x, to_y);
                let (fx, fy) = match (from_x, from_y) {
                    (Some(a), Some(b)) => (a, b),
                    _ => {
                        let mid_x = self.mon.left + self.mon.width() / 2;
                        let mid_y = self.mon.top + self.mon.height() / 2;
                        let ox = if to_x > mid_x { -135 } else { 135 };
                        let oy = if to_y > mid_y { -95 } else { 95 };
                        (to_x + ox, to_y + oy)
                    }
                };
                let dur = duration.unwrap_or(4.5).clamp(0.5, 30.0);
                self.arrows.push(Arrow {
                    x1: fx as f32,
                    y1: fy as f32,
                    x2: to_x as f32,
                    y2: to_y as f32,
                    label: trunc_chars(&label.unwrap_or_default(), 56),
                    color: hex_rgb(color.as_deref().unwrap_or("emerald")),
                    end: now + Duration::from_secs_f64(dur),
                });
                if self.arrows.len() > 10 {
                    self.arrows.remove(0);
                }
                self.last_activity = now;
                if self.state == OverlayState::Hidden {
                    self.state = OverlayState::Active;
                }
            }
            Command::Badge {
                x,
                y,
                text,
                color,
                duration,
            } => {
                if !self.enabled || text.is_empty() {
                    return;
                }
                self.switch_monitor_for(x, y);
                let dur = duration.unwrap_or(1.5).clamp(0.4, 15.0);
                self.badges.push(Badge {
                    x: x as f32,
                    y: y as f32,
                    text: trunc_chars(&text, 52),
                    color: hex_rgb(color.as_deref().unwrap_or("indigo")),
                    end: now + Duration::from_secs_f64(dur),
                });
                if self.badges.len() > 8 {
                    self.badges.remove(0);
                }
                self.last_activity = now;
                if self.state == OverlayState::Hidden {
                    self.state = OverlayState::Active;
                }
            }
            Command::DragGuard {
                active,
                expected_x,
                expected_y,
            } => {
                self.drag_guard_active = active;
                self.drag_expected = match (expected_x, expected_y) {
                    (Some(x), Some(y)) if active => Some((x, y)),
                    _ => None,
                };
                self.drag_jerk_hits = 0;
            }
            Command::Abort { reason } => {
                self.trigger_abort(reason.unwrap_or_else(|| "остановлено".into()), false);
            }
            Command::Clear => {
                self.clear_all();
            }
            Command::Demo => {
                if self.demo.is_some() {
                    return;
                }
                let saved_enabled = self.enabled;
                let saved_mode = self.mode.clone();
                self.enabled = true;
                self.mode = "guide".into();
                self.state = OverlayState::Active;
                self.abort_until = None;
                self.hud_text = "Демо Skydive Overlay 2.0 (Rust Native)".into();
                self.hud_sub = format!("{} Hz · dirty-rect · 2×Esc — стоп", self.mon.hz);
                self.last_activity = now;
                self.fps_win_start = now;
                self.frames_in_win = 0;
                self.fps_est = 0.0;
                self.demo = Some(DemoState {
                    start: now,
                    stage: 0,
                    saved_enabled,
                    saved_mode,
                });
            }
            Command::Stats => {
                self.emit_stats();
            }
            Command::Ping => {
                emit_json(&Event::Pong);
            }
            Command::Quit => {
                self.quit = true;
            }
        }
    }

    fn clear_all(&mut self) {
        self.ripples.clear();
        self.highlights.clear();
        self.arrows.clear();
        self.badges.clear();
        self.trail.clear();
        self.move_anim = None;
        self.abort_until = None;
        self.drag_guard_active = false;
        self.drag_expected = None;
        if let Some(d) = self.demo.take() {
            self.enabled = d.saved_enabled;
            self.mode = d.saved_mode;
        }
        self.hide_all();
    }

    fn hide_all(&mut self) {
        self.state = OverlayState::Hidden;
        self.cursor_win.hide();
        self.hud_win.hide();
        self.canvas_win.hide();
        self.borders.hide();
        self.prev_canvas_dirty = None;
        self.last_cursor_sig = None;
        self.last_hud_sig = None;
        self.fps_est = 0.0;
        self.set_hi_res(false);
    }

    fn trigger_abort(&mut self, reason: String, emit: bool) {
        if let Some(d) = self.demo.take() {
            self.enabled = d.saved_enabled;
            self.mode = d.saved_mode;
        }
        self.state = OverlayState::Aborted;
        self.abort_until = Some(Instant::now() + Duration::from_millis(1600));
        self.hud_text = format!("Управление перехвачено ({reason})");
        self.hud_sub = "Действия ИИ мгновенно остановлены".into();
        self.drag_guard_active = false;
        self.drag_expected = None;
        self.move_anim = None;
        if emit {
            emit_json(&Event::Abort { reason });
        }
    }

    fn poll_takeover(&mut self, now: Instant) {
        if !self.takeover_guard || self.state == OverlayState::Hidden || self.state == OverlayState::Aborted {
            return;
        }
        unsafe {
            if (GetAsyncKeyState(VK_PAUSE) as u16 & 0x8000) != 0 {
                self.trigger_abort("Pause/Break".into(), true);
                return;
            }
            let esc_down = (GetAsyncKeyState(VK_ESCAPE) as u16 & 0x8000) != 0;
            if esc_down && !self.last_esc_down {
                if let Some(prev) = self.last_esc_at {
                    if now.duration_since(prev) <= Duration::from_millis(500) {
                        self.last_esc_at = None;
                        self.last_esc_down = true;
                        self.trigger_abort("2×Esc".into(), true);
                        return;
                    }
                }
                self.last_esc_at = Some(now);
            }
            self.last_esc_down = esc_down;
        }

        // Physical mouse jerk check ONLY during active hardware drag!
        if self.drag_guard_active {
            if let Some((ex, ey)) = self.drag_expected {
                let (px, py) = get_cursor_pos();
                let dist = ((px - ex) as f32).hypot((py - ey) as f32);
                if dist > 72.0 {
                    self.drag_jerk_hits += 1;
                    if self.drag_jerk_hits >= 2 {
                        self.trigger_abort("перехват мышью".into(), true);
                    }
                } else {
                    self.drag_jerk_hits = 0;
                }
            }
        }
    }

    fn step_demo(&mut self, now: Instant) {
        let Some(ref mut d) = self.demo else {
            return;
        };
        let t = now.duration_since(d.start).as_secs_f32();
        let ml = self.mon.left;
        let mt = self.mon.top;
        let mw = self.mon.width();
        let mh = self.mon.height();

        if d.stage == 0 {
            d.stage = 1;
            let p1 = (ml + (mw as f32 * 0.28) as i32, mt + (mh as f32 * 0.34) as i32);
            self.handle_cmd(Command::Move {
                x: p1.0,
                y: p1.1,
                label: Some("Наведение (UIA)".into()),
                speed: Some("normal".into()),
                straight: Some(false),
                instant: Some(false),
            });
            self.handle_cmd(Command::Highlight {
                x: p1.0 - 90,
                y: p1.1 - 26,
                w: 180,
                h: 52,
                label: Some("Подсветка без захвата мыши".into()),
                color: Some("cyan".into()),
                duration: Some(2.6),
            });
            self.handle_cmd(Command::Ripple {
                x: p1.0,
                y: p1.1,
                button: Some("left".into()),
                count: Some(1),
            });
        } else if d.stage == 1 && t >= 1.15 {
            d.stage = 2;
            let p2 = (ml + (mw as f32 * 0.68) as i32, mt + (mh as f32 * 0.40) as i32);
            self.hud_text = "Стрелка-подсказка (Guide)".into();
            self.handle_cmd(Command::Move {
                x: p2.0,
                y: p2.1,
                label: Some("Стрелка-подсказка".into()),
                speed: Some("fast".into()),
                straight: Some(false),
                instant: Some(false),
            });
            self.handle_cmd(Command::Highlight {
                x: p2.0 - 95,
                y: p2.1 - 28,
                w: 190,
                h: 56,
                label: Some("Нажми сюда".into()),
                color: Some("emerald".into()),
                duration: Some(2.5),
            });
            self.handle_cmd(Command::Arrow {
                to_x: p2.0 - 95,
                to_y: p2.1,
                from_x: Some(p2.0 - 230),
                from_y: Some(p2.1 - 95),
                label: Some("Векторная подсказка".into()),
                color: Some("emerald".into()),
                duration: Some(2.5),
            });
        } else if d.stage == 2 && t >= 2.35 {
            d.stage = 3;
            let p3 = (ml + mw / 2, mt + (mh as f32 * 0.64) as i32);
            self.hud_text = "Двойной клик и липкий режим".into();
            self.handle_cmd(Command::Move {
                x: p3.0,
                y: p3.1,
                label: Some("Двойной клик".into()),
                speed: Some("turbo".into()),
                straight: Some(false),
                instant: Some(false),
            });
            self.handle_cmd(Command::Ripple {
                x: p3.0,
                y: p3.1,
                button: Some("right".into()),
                count: Some(2),
            });
            self.handle_cmd(Command::Badge {
                x: p3.0,
                y: p3.1 - 36,
                text: "Готово! Твоя мышь не тронута".into(),
                color: Some("violet".into()),
                duration: Some(1.6),
            });
        } else if d.stage == 3 && t >= 4.0 {
            let saved_en = d.saved_enabled;
            let saved_md = d.saved_mode.clone();
            self.demo = None;
            self.enabled = saved_en;
            self.mode = saved_md;
            self.clear_all();
        }
    }

    fn update_animations(&mut self, now: Instant) {
        // Advance Bezier cursor animation
        if let Some(ref anim) = self.move_anim {
            let elapsed = now.duration_since(anim.start).as_secs_f32();
            let u = (elapsed / anim.duration).clamp(0.0, 1.0);
            let t = 1.0 - (1.0 - u).powf(3.2);
            let mt = 1.0 - t;
            let cx = mt * mt * mt * anim.sx
                + 3.0 * mt * mt * t * anim.c1x
                + 3.0 * mt * t * t * anim.c2x
                + t * t * t * anim.tx;
            let cy = mt * mt * mt * anim.sy
                + 3.0 * mt * mt * t * anim.c1y
                + 3.0 * mt * t * t * anim.c2y
                + t * t * t * anim.ty;
            self.cursor_pos = (cx, cy);
            self.trail.push_back((cx, cy, now));
            if u >= 1.0 {
                self.cursor_pos = (anim.tx, anim.ty);
                self.move_anim = None;
            }
        }

        // Prune expired effects
        self.ripples.retain(|r| {
            let age = now.saturating_duration_since(r.start).as_secs_f32();
            now < r.start || age <= r.dur
        });
        self.highlights.retain(|h| now <= h.end);
        self.arrows.retain(|a| now <= a.end);
        self.badges.retain(|b| now <= b.end);
        while let Some((_, _, ts)) = self.trail.front() {
            if now.duration_since(*ts) > Duration::from_millis(280) {
                self.trail.pop_front();
            } else {
                break;
            }
        }

        // State timeouts
        match self.state {
            OverlayState::Aborted => {
                if self.abort_until.map_or(true, |u| now >= u) {
                    self.hide_all();
                }
            }
            OverlayState::Thinking => {
                if now.duration_since(self.last_activity) >= self.idle_timeout {
                    self.hide_all();
                }
            }
            OverlayState::Active => {
                // Safety auto-hide if caller dies mid-session
                if self.demo.is_none() && now.duration_since(self.last_activity) >= Duration::from_secs(90) {
                    self.hide_all();
                }
            }
            OverlayState::Hidden => {}
        }
    }

    fn has_canvas_effects(&self) -> bool {
        self.trail.len() >= 2
            || !self.ripples.is_empty()
            || !self.highlights.is_empty()
            || !self.arrows.is_empty()
            || !self.badges.is_empty()
    }

    fn is_animating(&self) -> bool {
        self.move_anim.is_some()
            || self.has_canvas_effects()
            || self.state == OverlayState::Aborted
            || self.demo.is_some()
    }

    fn render(&mut self, now: Instant) {
        if self.state == OverlayState::Hidden {
            return;
        }
        let t0 = Instant::now();
        let phase = (now.duration_since(self.boot_at).as_secs_f32() * 4.2).sin();

        let (accent_name, alpha_scale) = match self.state {
            OverlayState::Aborted => {
                let rem = self
                    .abort_until
                    .map_or(0.0, |u| u.saturating_duration_since(now).as_secs_f32());
                ("red", (rem / 0.5).clamp(0.0, 1.0))
            }
            OverlayState::Thinking => (if self.mode == "guide" { "emerald" } else { "cyan" }, 0.36),
            OverlayState::Active => (if self.mode == "guide" { "emerald" } else { "cyan" }, 1.0),
            OverlayState::Hidden => return,
        };
        let accent = hex_rgb(accent_name);

        // 1. Border strips — GPU-composited SourceConstantAlpha pulse!
        let pulse = 0.68 + 0.32 * phase;
        let border_alpha = (255.0 * pulse * alpha_scale).round().clamp(0.0, 255.0) as u8;
        self.borders.paint_and_show(self.mon, accent, border_alpha);

        // 2. HUD Pill — redraw ONLY on text/mode/state/monitor/dot-pulse step change!
        let pulse_bucket = ((phase + 1.0) * 4.0).round().clamp(0.0, 8.0) as u8;
        let hud_sig = (
            self.hud_text.clone(),
            self.hud_sub.clone(),
            self.state.as_str(),
            self.mode.clone(),
            pulse_bucket,
            self.mon,
        );
        if self.last_hud_sig.as_ref() != Some(&hud_sig) || !self.hud_win.visible {
            self.paint_hud(accent, alpha_scale, pulse_bucket);
            self.last_hud_sig = Some(hud_sig);
        }

        // 3. Cursor Window — move via SetWindowPos (0.03 ms); redraw ONLY on label/state/flip change!
        let (cx, cy) = self.cursor_pos;
        let flip_x = cx > (self.mon.right - 260) as f32;
        let flip_y = cy > (self.mon.bottom - 72) as f32;
        let is_thinking = self.state == OverlayState::Thinking;
        let cur_sig = (
            self.cursor_label.clone(),
            self.state.as_str(),
            self.mode == "guide",
            flip_x,
            flip_y,
        );
        let cur_x = if flip_x {
            cx.round() as i32 - (CURSOR_W - 26)
        } else {
            cx.round() as i32 - 26
        };
        let cur_y = if flip_y {
            cy.round() as i32 - (CURSOR_H - 22)
        } else {
            cy.round() as i32 - 22
        };

        if self.last_cursor_sig.as_ref() != Some(&cur_sig) || !self.cursor_win.visible {
            self.paint_cursor(accent, is_thinking, flip_x, flip_y, cur_x, cur_y);
            self.last_cursor_sig = Some(cur_sig);
        } else {
            self.cursor_win.move_only(cur_x, cur_y);
        }

        // 4. Canvas Window — dirty-rect UpdateLayeredWindowIndirect; hidden immediately when empty!
        if self.has_canvas_effects() {
            if !self.canvas_win.visible {
                self.canvas_win.show();
                self.prev_canvas_dirty = None;
            }
            self.paint_canvas(now, accent);
        } else if self.canvas_win.visible {
            self.canvas_win.hide();
            self.prev_canvas_dirty = None;
        }

        // Periodic Z-order safety re-assert every 250ms
        if now.duration_since(self.last_topmost_at) >= Duration::from_millis(250) {
            self.borders.ensure_topmost();
            self.hud_win.ensure_topmost();
            self.canvas_win.ensure_topmost();
            self.cursor_win.ensure_topmost();
            self.last_topmost_at = now;
        }

        self.frame_ms = t0.elapsed().as_secs_f32() * 1000.0;
        self.frames_in_win += 1;
        let win_dt = now.duration_since(self.fps_win_start).as_secs_f32();
        if win_dt >= 0.4 && self.fps_est == 0.0 {
            self.fps_est = self.frames_in_win as f32 / win_dt;
        }
        if win_dt >= 0.8 {
            self.fps_est = self.frames_in_win as f32 / win_dt;
            self.frames_in_win = 0;
            self.fps_win_start = now;
        }
        if self.frames_in_win == 2 || now.duration_since(self.last_stats_at) >= Duration::from_millis(1000) {
            self.emit_stats();
            self.last_stats_at = now;
        }
    }

    fn paint_hud(&mut self, color: (u8, u8, u8), alpha_scale: f32, pulse_bucket: u8) {
        let (r, gr, b) = color;
        let fade = if self.state == OverlayState::Thinking {
            0.88
        } else {
            alpha_scale.max(0.25)
        };
        if let Some(g) = GpGraphics::from_hdc(self.hud_win.mem_dc) {
            g.clear(0);
            let (tw1, _) = self.fonts.measure(g.0, &self.hud_text, self.fonts.hud, self.fonts.sf_left);
            let (tw2, _) = self.fonts.measure(g.0, &self.hud_sub, self.fonts.sub, self.fonts.sf_left);
            let pw = (tw1.max(tw2) + 58.0).clamp(260.0, (HUD_W - 8) as f32);
            let ph = 44.0;
            let px = (HUD_W as f32 - pw) * 0.5;
            let py = 6.0;

            fill_round_rect(g.0, px, py, pw, ph, 22.0, argb((232.0 * fade) as i32, 15, 16, 19));
            draw_round_rect(g.0, px, py, pw, ph, 22.0, argb((210.0 * fade) as i32, r, gr, b), 1.6);

            let dot_r = 4.0 + (pulse_bucket as f32 / 8.0) * 1.6;
            let br = GpBrush::new(argb((255.0 * fade) as i32, r, gr, b));
            unsafe {
                GdipFillEllipse(g.0, br.0, px + 18.0 - dot_r, py + ph * 0.5 - dot_r, dot_r * 2.0, dot_r * 2.0);
            }
            self.fonts.draw(
                g.0,
                &self.hud_text,
                px + 34.0,
                py + 4.0,
                pw - 48.0,
                20.0,
                self.fonts.hud,
                self.fonts.sf_left,
                argb((252.0 * fade) as i32, 236, 238, 242),
            );
            self.fonts.draw(
                g.0,
                &self.hud_sub,
                px + 34.0,
                py + 23.0,
                pw - 48.0,
                16.0,
                self.fonts.sub,
                self.fonts.sf_left,
                argb((190.0 * fade) as i32, 158, 164, 176),
            );
        }
        self.hud_win.show();
        let hx = self.mon.left + (self.mon.width() - HUD_W) / 2;
        let hy = self.mon.top + 10;
        self.hud_win.present_full(hx, hy, 255);
    }

    fn paint_cursor(
        &mut self,
        color: (u8, u8, u8),
        is_thinking: bool,
        flip_x: bool,
        flip_y: bool,
        win_x: i32,
        win_y: i32,
    ) {
        let (r, gr, b) = color;
        let tip_x = if flip_x { (CURSOR_W - 26) as f32 } else { 26.0 };
        let tip_y = if flip_y { (CURSOR_H - 22) as f32 } else { 22.0 };
        let fade = if is_thinking { 0.72 } else { 1.0 };

        if let Some(g) = GpGraphics::from_hdc(self.cursor_win.mem_dc) {
            g.clear(0);
            // Halo glow
            let halo = GpBrush::new(argb((65.0 * fade) as i32, r, gr, b));
            unsafe {
                GdipFillEllipse(g.0, halo.0, tip_x - 15.0, tip_y - 15.0, 30.0, 30.0);
            }
            // Stylized pointer polygon
            let pts = [
                PointF { x: tip_x, y: tip_y },
                PointF { x: tip_x + 3.5, y: tip_y + 20.5 },
                PointF { x: tip_x + 9.2, y: tip_y + 14.2 },
                PointF { x: tip_x + 18.0, y: tip_y + 13.0 },
            ];
            let glow_pen = GpPen::new(argb((125.0 * fade) as i32, r, gr, b), 4.6);
            let fill = GpBrush::new(argb((248.0 * fade) as i32, r, gr, b));
            let outline = GpPen::new(argb((255.0 * fade) as i32, 255, 255, 255), 1.8);
            unsafe {
                GdipDrawPolygon(g.0, glow_pen.0, pts.as_ptr(), 4);
                GdipFillPolygon(g.0, fill.0, pts.as_ptr(), 4, 0);
                GdipDrawPolygon(g.0, outline.0, pts.as_ptr(), 4);
            }
            // Action pill beside cursor
            let tag = if is_thinking {
                "Ncodex · думает…".to_string()
            } else if !self.cursor_label.is_empty() {
                format!("Ncodex · {}", self.cursor_label)
            } else {
                "Ncodex AI".to_string()
            };
            let (tw, _) = self.fonts.measure(g.0, &tag, self.fonts.tag, self.fonts.sf_left);
            let pw = (tw + 18.0).clamp(74.0, (CURSOR_W - 58) as f32);
            let ph = 22.0;
            let px = if flip_x { tip_x - pw - 10.0 } else { tip_x + 20.0 };
            let py = if flip_y { tip_y - ph - 8.0 } else { tip_y + 16.0 };
            fill_round_rect(g.0, px, py, pw, ph, 11.0, argb((230.0 * fade) as i32, 21, 22, 25));
            draw_round_rect(g.0, px, py, pw, ph, 11.0, argb((220.0 * fade) as i32, r, gr, b), 1.4);
            self.fonts.draw(
                g.0,
                &tag,
                px + 8.0,
                py,
                pw - 16.0,
                ph,
                self.fonts.tag,
                self.fonts.sf_center,
                argb((252.0 * fade) as i32, 236, 238, 242),
            );
        }
        self.cursor_win.show();
        self.cursor_win.present_full(win_x, win_y, 255);
    }

    fn paint_canvas(&mut self, now: Instant, accent: (u8, u8, u8)) {
        let ox = self.mon.left as f32;
        let oy = self.mon.top as f32;
        let mw = self.mon.width();
        let mh = self.mon.height();

        let mut cur_dirty: Option<RECT> = None;
        let mut mark = |l: f32, t: f32, r: f32, b: f32| {
            let rc = expand_rect(
                RECT {
                    left: (l.floor() as i32).clamp(0, mw),
                    top: (t.floor() as i32).clamp(0, mh),
                    right: (r.ceil() as i32).clamp(0, mw),
                    bottom: (b.ceil() as i32).clamp(0, mh),
                },
                10,
            );
            cur_dirty = rect_union(cur_dirty, rc);
        };

        // Precompute union dirty rect
        if self.trail.len() >= 2 {
            let (mut l, mut t, mut r, mut b) = (f32::MAX, f32::MAX, f32::MIN, f32::MIN);
            for (px, py, _) in &self.trail {
                let lx = *px - ox;
                let ly = *py - oy;
                l = l.min(lx);
                t = t.min(ly);
                r = r.max(lx);
                b = b.max(ly);
            }
            mark(l - 6.0, t - 6.0, r + 6.0, b + 6.0);
        }
        for hl in &self.highlights {
            let hx = hl.x - ox;
            let hy = hl.y - oy;
            mark(hx - 14.0, hy - 42.0, hx + hl.w + 200.0, hy + hl.h + 42.0);
        }
        for ar in &self.arrows {
            let x1 = ar.x1 - ox;
            let y1 = ar.y1 - oy;
            let x2 = ar.x2 - ox;
            let y2 = ar.y2 - oy;
            mark(x1.min(x2) - 180.0, y1.min(y2) - 70.0, x1.max(x2) + 180.0, y1.max(y2) + 70.0);
        }
        for rp in &self.ripples {
            let rx = rp.x - ox;
            let ry = rp.y - oy;
            mark(rx - 46.0, ry - 46.0, rx + 46.0, ry + 46.0);
        }
        for bd in &self.badges {
            let bx = bd.x - ox;
            let by = bd.y - oy;
            mark(bx - 210.0, by - 40.0, bx + 210.0, by + 16.0);
        }

        let update_rect = match (self.prev_canvas_dirty, cur_dirty) {
            (Some(p), Some(c)) => rect_union(Some(p), c),
            (Some(p), None) => Some(p),
            (None, Some(c)) => Some(c),
            (None, None) => None,
        };
        let Some(ur) = update_rect else {
            return;
        };
        let clamped = RECT {
            left: ur.left.clamp(0, mw),
            top: ur.top.clamp(0, mh),
            right: ur.right.clamp(0, mw),
            bottom: ur.bottom.clamp(0, mh),
        };

        if let Some(g) = GpGraphics::from_hdc(self.canvas_win.mem_dc) {
            if self.canvas_win.initialized {
                g.set_clip(clamped);
            }
            g.clear(0);

            // Highlights
            for hl in &self.highlights {
                let rem = hl.end.saturating_duration_since(now).as_secs_f32();
                let fade = (rem / 0.35).clamp(0.0, 1.0);
                let (r, gr, b) = hl.color;
                let hx = hl.x - ox;
                let hy = hl.y - oy;
                let pulse = 0.78 + 0.22 * (now.duration_since(hl.start).as_secs_f32() * 6.5).sin();
                draw_round_rect(g.0, hx - 4.0, hy - 4.0, hl.w + 8.0, hl.h + 8.0, 10.0, argb((65.0 * fade * pulse) as i32, r, gr, b), 6.0);
                fill_round_rect(g.0, hx, hy, hl.w, hl.h, 7.0, argb((36.0 * fade) as i32, r, gr, b));
                draw_round_rect(g.0, hx, hy, hl.w, hl.h, 7.0, argb((238.0 * fade) as i32, r, gr, b), 2.4);

                if !hl.label.is_empty() {
                    let (tw, _) = self.fonts.measure(g.0, &hl.label, self.fonts.tag, self.fonts.sf_left);
                    let pw = (tw + 20.0).max(56.0);
                    let ph = 24.0;
                    let px = hx.clamp(8.0, (mw as f32 - pw - 8.0).max(8.0));
                    let py = if hy - ph - 8.0 > 58.0 { hy - ph - 8.0 } else { hy + hl.h + 8.0 };
                    fill_round_rect(g.0, px, py, pw, ph, 7.0, argb((228.0 * fade) as i32, 21, 22, 25));
                    draw_round_rect(g.0, px, py, pw, ph, 7.0, argb((205.0 * fade) as i32, r, gr, b), 1.4);
                    self.fonts.draw(g.0, &hl.label, px + 8.0, py, pw - 16.0, ph, self.fonts.tag, self.fonts.sf_center, argb((252.0 * fade) as i32, 248, 250, 252));
                }
            }

            // Curved Vector Arrows
            for ar in &self.arrows {
                let rem = ar.end.saturating_duration_since(now).as_secs_f32();
                let fade = (rem / 0.45).clamp(0.0, 1.0);
                let (r, gr, b) = ar.color;
                let x1 = ar.x1 - ox;
                let y1 = ar.y1 - oy;
                let x2 = ar.x2 - ox;
                let y2 = ar.y2 - oy;
                let dx = x2 - x1;
                let dy = y2 - y1;
                let dist = dx.hypot(dy).max(1.0);
                let nx = -dy / dist;
                let ny = dx / dist;
                let bow = (dist * 0.22).min(48.0);
                let mx = (x1 + x2) * 0.5 + nx * bow;
                let my = (y1 + y2) * 0.5 + ny * bow;
                let c1x = x1 + (2.0 / 3.0) * (mx - x1);
                let c1y = y1 + (2.0 / 3.0) * (my - y1);
                let c2x = x2 + (2.0 / 3.0) * (mx - x2);
                let c2y = y2 + (2.0 / 3.0) * (my - y2);

                let gp = GpPen::new(argb((85.0 * fade) as i32, r, gr, b), 8.0);
                let mp = GpPen::new(argb((245.0 * fade) as i32, r, gr, b), 3.0);
                unsafe {
                    GdipDrawBezier(g.0, gp.0, x1, y1, c1x, c1y, c2x, c2y, x2, y2);
                    GdipDrawBezier(g.0, mp.0, x1, y1, c1x, c1y, c2x, c2y, x2, y2);
                }
                let ang = (y2 - c2y).atan2(x2 - c2x);
                let head = 15.0f32;
                let a1 = ang + std::f32::consts::PI * 0.82;
                let a2 = ang - std::f32::consts::PI * 0.82;
                let pts = [
                    PointF { x: x2, y: y2 },
                    PointF { x: x2 + a1.cos() * head, y: y2 + a1.sin() * head },
                    PointF { x: x2 + a2.cos() * head, y: y2 + a2.sin() * head },
                ];
                let hb = GpBrush::new(argb((252.0 * fade) as i32, r, gr, b));
                unsafe {
                    GdipFillPolygon(g.0, hb.0, pts.as_ptr(), 3, 0);
                }
                if !ar.label.is_empty() {
                    let (tw, _) = self.fonts.measure(g.0, &ar.label, self.fonts.tag, self.fonts.sf_left);
                    let pw = (tw + 22.0).max(72.0);
                    let ph = 26.0;
                    let px = (x1 - pw * 0.5).clamp(8.0, (mw as f32 - pw - 8.0).max(8.0));
                    let py = (y1 - ph * 0.5).clamp(60.0, (mh as f32 - ph - 8.0).max(60.0));
                    fill_round_rect(g.0, px, py, pw, ph, 8.0, argb((232.0 * fade) as i32, 21, 22, 25));
                    draw_round_rect(g.0, px, py, pw, ph, 8.0, argb((220.0 * fade) as i32, r, gr, b), 1.6);
                    self.fonts.draw(g.0, &ar.label, px + 8.0, py, pw - 16.0, ph, self.fonts.tag, self.fonts.sf_center, argb((255.0 * fade) as i32, 248, 250, 252));
                }
            }

            // Ripples
            for rp in &self.ripples {
                if now < rp.start {
                    continue;
                }
                let p = now.duration_since(rp.start).as_secs_f32() / rp.dur;
                if p >= 1.0 {
                    continue;
                }
                let ease = 1.0 - (1.0 - p).powf(2.5);
                let rad = 6.0 + 34.0 * ease;
                let a = (238.0 * (1.0 - p)) as i32;
                let (r, gr, b) = rp.color;
                let rx = rp.x - ox;
                let ry = rp.y - oy;
                let pen = GpPen::new(argb(a, r, gr, b), 2.8 * (1.0 - p * 0.5));
                unsafe {
                    GdipDrawEllipse(g.0, pen.0, rx - rad, ry - rad, rad * 2.0, rad * 2.0);
                }
                if p < 0.35 {
                    let br = GpBrush::new(argb((205.0 * (1.0 - p / 0.35)) as i32, r, gr, b));
                    unsafe {
                        GdipFillEllipse(g.0, br.0, rx - 5.0, ry - 5.0, 10.0, 10.0);
                    }
                }
            }

            // Floating Badges
            for bd in &self.badges {
                let rem = bd.end.saturating_duration_since(now).as_secs_f32();
                let fade = (rem / 0.35).clamp(0.0, 1.0);
                let (r, gr, b) = bd.color;
                let bx = bd.x - ox;
                let by = bd.y - oy;
                let (tw, _) = self.fonts.measure(g.0, &bd.text, self.fonts.tag, self.fonts.sf_left);
                let pw = (tw + 22.0).max(70.0);
                let ph = 26.0;
                let px = (bx - pw * 0.5).clamp(8.0, (mw as f32 - pw - 8.0).max(8.0));
                let py = (by - ph).clamp(60.0, (mh as f32 - ph - 8.0).max(60.0));
                fill_round_rect(g.0, px, py, pw, ph, 8.0, argb((230.0 * fade) as i32, 21, 22, 25));
                draw_round_rect(g.0, px, py, pw, ph, 8.0, argb((215.0 * fade) as i32, r, gr, b), 1.5);
                self.fonts.draw(g.0, &bd.text, px + 8.0, py, pw - 16.0, ph, self.fonts.tag, self.fonts.sf_center, argb((252.0 * fade) as i32, 248, 250, 252));
            }

            // Comet Trail
            let n = self.trail.len();
            if n >= 2 {
                let (r, gr, b) = accent;
                for i in 1..n {
                    let (x0, y0, _) = self.trail[i - 1];
                    let (x1, y1, ts1) = self.trail[i];
                    let age = (1.0 - now.duration_since(ts1).as_secs_f32() / 0.28).clamp(0.0, 1.0);
                    let frac = i as f32 / n as f32;
                    let a = (155.0 * age * frac) as i32;
                    if a > 4 {
                        let pen = GpPen::new(argb(a, r, gr, b), 1.4 + 3.4 * frac);
                        unsafe {
                            GdipDrawLine(g.0, pen.0, x0 - ox, y0 - oy, x1 - ox, y1 - oy);
                        }
                    }
                }
            }

            g.reset_clip();
        }

        self.canvas_win.present_dirty(self.mon.left, self.mon.top, Some(clamped));
        self.prev_canvas_dirty = cur_dirty;
    }

    fn emit_stats(&self) {
        let fms = if self.frame_ms > 0.0 {
            ((self.frame_ms * 100.0).round() / 100.0).max(0.01)
        } else {
            0.0
        };
        emit_json(&Event::Stats {
            state: self.state.as_str(),
            fps: (self.fps_est * 10.0).round() / 10.0,
            frame_ms: fms,
            visible: self.state != OverlayState::Hidden,
            refresh_hz: self.mon.hz,
            monitor: [self.mon.left, self.mon.top, self.mon.right, self.mon.bottom],
            demo_running: self.demo.is_some(),
        });
    }
}

// ─────────────────────────────── Main Loop ───────────────────────────────

fn pump_messages() {
    unsafe {
        let mut msg: MSG = zeroed();
        while PeekMessageW(&mut msg, null_mut(), 0, 0, PM_REMOVE) != 0 {
            if msg.message == WM_DISPLAYCHANGE {
                // handled on next monitor query
            }
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
}

fn spawn_stdin_reader(tx: Sender<Option<Command>>) {
    std::thread::Builder::new()
        .name("stdin-ipc".into())
        .spawn(move || {
            let stdin = io::stdin();
            let lock = stdin.lock();
            for line in lock.lines() {
                match line {
                    Ok(s) => {
                        let trimmed = s.trim();
                        if trimmed.is_empty() {
                            continue;
                        }
                        if let Ok(cmd) = serde_json::from_str::<Command>(trimmed) {
                            let is_quit = matches!(cmd, Command::Quit);
                            if tx.send(Some(cmd)).is_err() || is_quit {
                                break;
                            }
                        }
                    }
                    Err(_) => break,
                }
            }
            let _ = tx.send(None); // EOF -> clean self-exit!
        })
        .ok();
}

fn run_loop(rx: Receiver<Option<Command>>) {
    let mut gdi_token: usize = 0;
    let si = GdiplusStartupInput {
        gdiplus_version: 1,
        debug_event_callback: null(),
        suppress_background_thread: 0,
        suppress_external_codecs: 0,
    };
    unsafe {
        if GdiplusStartup(&mut gdi_token, &si, null_mut()) != 0 {
            return;
        }
    }

    if let Some(mut engine) = Engine::new() {
        while !engine.quit {
            pump_messages();

            // Drain queued commands immediately
            if engine.state == OverlayState::Hidden {
                // 0.00% CPU when hidden — block until a command arrives!
                match rx.recv_timeout(Duration::from_millis(500)) {
                    Ok(Some(cmd)) => engine.handle_cmd(cmd),
                    Ok(None) | Err(RecvTimeoutError::Disconnected) => break,
                    Err(RecvTimeoutError::Timeout) => continue,
                }
            }
            while let Ok(item) = rx.try_recv() {
                match item {
                    Some(cmd) => engine.handle_cmd(cmd),
                    None => {
                        engine.quit = true;
                        break;
                    }
                }
            }
            if engine.quit {
                break;
            }

            let now = Instant::now();
            engine.poll_takeover(now);
            engine.step_demo(now);
            engine.update_animations(now);

            if engine.state == OverlayState::Hidden {
                continue;
            }

            let animating = engine.is_animating();
            engine.set_hi_res(animating);
            engine.render(now);

            // Adaptive frame pacing: native refresh rate (60-144Hz) when animating, ~12Hz while stationary thinking/active!
            let target_ms = if animating {
                (1000.0 / engine.mon.hz as f32).clamp(6.9, 16.6)
            } else {
                80.0
            };
            let spent_ms = now.elapsed().as_secs_f32() * 1000.0;
            let sleep_ms = (target_ms - spent_ms).max(1.0);
            match rx.recv_timeout(Duration::from_secs_f32(sleep_ms / 1000.0)) {
                Ok(Some(cmd)) => engine.handle_cmd(cmd),
                Ok(None) | Err(RecvTimeoutError::Disconnected) => break,
                Err(RecvTimeoutError::Timeout) => {}
            }
        }
        engine.hide_all();
    }

    unsafe {
        GdiplusShutdown(gdi_token);
    }
}

fn main() {
    init_dpi();
    let (tx, rx) = mpsc::channel();
    spawn_stdin_reader(tx);
    run_loop(rx);
}
