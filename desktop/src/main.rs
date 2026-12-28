#![windows_subsystem = "windows"]

use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::env;
use std::ffi::OsStr;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::net::{SocketAddr, TcpStream};
use std::os::windows::ffi::OsStrExt;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use tao::dpi::{LogicalPosition, LogicalSize, PhysicalPosition, PhysicalSize};
use tao::event::{Event, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder};
use tao::platform::windows::WindowExtWindows;
use tao::window::WindowBuilder;
use wry::WebViewBuilderExtWindows;
use wry::{Rect, WebContext, WebView, WebViewBuilder};

use windows_sys::Win32::Foundation::{
    CloseHandle, GetLastError, BOOL, ERROR_ALREADY_EXISTS, HANDLE, HWND, INVALID_HANDLE_VALUE,
    LPARAM, WAIT_OBJECT_0,
};
use windows_sys::Win32::Graphics::Dwm::DwmSetWindowAttribute;
use windows_sys::Win32::Graphics::Gdi::CreateSolidBrush;
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows_sys::Win32::System::ProcessStatus::K32EmptyWorkingSet;
use windows_sys::Win32::System::Threading::{
    CreateEventW, CreateMutexW, GetCurrentProcess, GetCurrentProcessId, GetCurrentThreadId,
    OpenEventW, OpenProcess, SetEvent, TerminateProcess, WaitForMultipleObjects, EVENT_MODIFY_STATE,
    INFINITE, PROCESS_QUERY_INFORMATION, PROCESS_SET_QUOTA, PROCESS_TERMINATE,
};
use windows_sys::Win32::UI::Shell::ShellExecuteW;
use windows_sys::Win32::UI::WindowsAndMessaging::{
    BringWindowToTop, EnumWindows, GetForegroundWindow, GetWindowLongPtrW, GetWindowTextLengthW,
    GetWindowTextW, GetWindowThreadProcessId, IsHungAppWindow, IsIconic, IsWindow, IsWindowVisible,
    IsZoomed, LoadImageW, SendMessageTimeoutW, SendMessageW, SetClassLongPtrW, SetForegroundWindow,
    SetWindowLongPtrW, SetWindowPos, ShowWindow, GCLP_HBRBACKGROUND, GWL_EXSTYLE, ICON_BIG,
    ICON_SMALL, IMAGE_ICON, LR_DEFAULTSIZE, LR_LOADFROMFILE, SMTO_ABORTIFHUNG, SMTO_BLOCK,
    SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, SW_HIDE, SW_RESTORE,
    SW_SHOW, SW_SHOWMAXIMIZED, SW_SHOWNORMAL, WM_NULL, WM_SETICON, WS_EX_APPWINDOW, WS_EX_TOOLWINDOW,
};

#[link(name = "user32")]
extern "system" {
    fn AttachThreadInput(id_attach: u32, id_attach_to: u32, f_attach: BOOL) -> BOOL;
}

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const DETACHED_PROCESS: u32 = 0x0000_0008;
const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
const DWMWA_USE_IMMERSIVE_DARK_MODE: u32 = 20;
const DWMWA_BORDER_COLOR: u32 = 34;
const DWMWA_CAPTION_COLOR: u32 = 35;
const DWMWA_TEXT_COLOR: u32 = 36;
const MUTEX_NAME: &str = "Local\\NcodexDesktopAppSingleInstance";
const SHOW_EVENT_NAME: &str = "Local\\NcodexDesktopAppShowEvent";
const QUIT_EVENT_NAME: &str = "Local\\NcodexDesktopAppQuitEvent";

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
struct ThemeState {
    dark: bool,
    r: u8,
    g: u8,
    b: u8,
}

impl Default for ThemeState {
    fn default() -> Self {
        Self {
            dark: true,
            r: 0x15,
            g: 0x16,
            b: 0x19,
        }
    }
}

#[derive(Debug, Clone, Copy)]
enum UserEvent {
    Show,
    Quit,
    SetTheme(ThemeState),
}

#[derive(Debug, Default, Deserialize)]
struct UiJson {
    port: Option<u16>,
}

#[derive(Debug, Default, Deserialize)]
struct ConfigJson {
    port: Option<u16>,
    ui_port: Option<u16>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct WindowState {
    x: i32,
    y: i32,
    width: u32,
    height: u32,
    maximized: bool,
}

fn to_wide(s: &str) -> Vec<u16> {
    OsStr::new(s).encode_wide().chain(Some(0)).collect()
}

fn now_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn app_log(state_dir: &Path, msg: &str) {
    let _ = fs::create_dir_all(state_dir);
    let path = state_dir.join("desktop_app.log");
    if let Ok(meta) = fs::metadata(&path) {
        if meta.len() > 200_000 {
            let _ = fs::remove_file(&path);
        }
    }
    let pid = unsafe { GetCurrentProcessId() };
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(f, "[{} pid={}] {}", now_secs(), pid, msg);
    }
}

fn hwnd_file_path(state_dir: &Path) -> PathBuf {
    state_dir.join("desktop.hwnd")
}

fn wake_url_path(state_dir: &Path) -> PathBuf {
    state_dir.join("desktop.wake_url")
}

fn write_hwnd_file(state_dir: &Path, hwnd: HWND) {
    let pid = unsafe { GetCurrentProcessId() };
    let _ = fs::create_dir_all(state_dir);
    let _ = fs::write(hwnd_file_path(state_dir), format!("{}:{}", pid, hwnd as usize));
}

fn remove_hwnd_file(state_dir: &Path) {
    let _ = fs::remove_file(hwnd_file_path(state_dir));
}

fn read_hwnd_record(state_dir: &Path) -> Option<(u32, HWND)> {
    let raw = fs::read_to_string(hwnd_file_path(state_dir)).ok()?;
    let (pid_str, hwnd_str) = raw.trim().split_once(':')?;
    let pid: u32 = pid_str.parse().ok()?;
    let val: usize = hwnd_str.parse().ok()?;
    if pid <= 4 || val == 0 {
        return None;
    }
    let hwnd = val as HWND;
    if unsafe { IsWindow(hwnd) == 0 } {
        return None;
    }
    let mut owner_pid: u32 = 0;
    unsafe {
        GetWindowThreadProcessId(hwnd, &mut owner_pid);
    }
    if owner_pid != pid {
        return None;
    }
    Some((pid, hwnd))
}

fn read_live_hwnd(state_dir: &Path) -> Option<HWND> {
    read_hwnd_record(state_dir).map(|(_, hwnd)| hwnd)
}

fn is_hwnd_responsive(hwnd: HWND, timeout_ms: u32) -> bool {
    unsafe {
        if IsWindow(hwnd) == 0 || IsHungAppWindow(hwnd) != 0 {
            return false;
        }
        let mut res: usize = 0;
        SendMessageTimeoutW(
            hwnd,
            WM_NULL,
            0,
            0,
            SMTO_ABORTIFHUNG | SMTO_BLOCK,
            timeout_ms,
            &mut res,
        ) != 0
    }
}

fn terminate_process_tree(root_pid: u32) {
    unsafe {
        let my_pid = GetCurrentProcessId();
        if root_pid <= 4 || root_pid == my_pid {
            return;
        }
        let snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        let mut order = vec![root_pid];
        if snap != INVALID_HANDLE_VALUE && !snap.is_null() {
            let mut children: HashMap<u32, Vec<u32>> = HashMap::new();
            let mut pe: PROCESSENTRY32W = std::mem::zeroed();
            pe.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
            if Process32FirstW(snap, &mut pe) != 0 {
                loop {
                    children
                        .entry(pe.th32ParentProcessID)
                        .or_default()
                        .push(pe.th32ProcessID);
                    if Process32NextW(snap, &mut pe) == 0 {
                        break;
                    }
                }
            }
            CloseHandle(snap);

            let mut visited: HashSet<u32> = HashSet::new();
            visited.insert(root_pid);
            let mut i = 0;
            while i < order.len() {
                let pid = order[i];
                i += 1;
                if let Some(kids) = children.get(&pid) {
                    for &kid in kids {
                        if kid > 4 && kid != my_pid && visited.insert(kid) {
                            order.push(kid);
                        }
                    }
                }
            }
        }
        // Terminate descendants first, then root_pid
        for &pid in order.iter().rev() {
            let h = OpenProcess(PROCESS_TERMINATE, 0, pid);
            if !h.is_null() {
                let _ = TerminateProcess(h, 1);
                CloseHandle(h);
            }
        }
    }
}

fn signal_named_event(name: &str) -> bool {
    let w = to_wide(name);
    unsafe {
        let h = OpenEventW(EVENT_MODIFY_STATE, 0, w.as_ptr());
        if h.is_null() {
            return false;
        }
        let ok = SetEvent(h) != 0;
        CloseHandle(h);
        ok
    }
}

unsafe extern "system" fn enum_find_ncodex(hwnd: HWND, lparam: LPARAM) -> BOOL {
    if IsWindowVisible(hwnd) == 0 {
        return 1;
    }
    let len = GetWindowTextLengthW(hwnd);
    if len <= 0 || len > 512 {
        return 1;
    }
    let mut buf = vec![0u16; (len + 1) as usize];
    let got = GetWindowTextW(hwnd, buf.as_mut_ptr(), buf.len() as i32);
    if got > 0 {
        let title = String::from_utf16_lossy(&buf[..got as usize]).to_lowercase();
        if title == "ncodex"
            || title.starts_with("ncodex —")
            || title.starts_with("ncodex -")
            || title.starts_with("[пауза] ncodex")
        {
            let out_ptr = lparam as *mut HWND;
            if !out_ptr.is_null() {
                *out_ptr = hwnd;
            }
            return 0;
        }
    }
    1
}

fn set_taskbar_hidden(hwnd: HWND, hidden: bool) {
    unsafe {
        let mut ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE) as usize;
        if hidden {
            ex &= !(WS_EX_APPWINDOW as usize);
            ex |= WS_EX_TOOLWINDOW as usize;
        } else {
            ex &= !(WS_EX_TOOLWINDOW as usize);
            ex |= WS_EX_APPWINDOW as usize;
        }
        SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex as isize);
        SetWindowPos(
            hwnd,
            std::ptr::null_mut(),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        );
    }
}

fn focus_hwnd_mode(hwnd: HWND, prefer_maximized: bool) {
    unsafe {
        set_taskbar_hidden(hwnd, false);
        let iconic = IsIconic(hwnd) != 0;
        let cmd = if iconic {
            SW_RESTORE
        } else if prefer_maximized || IsZoomed(hwnd) != 0 {
            SW_SHOWMAXIMIZED
        } else {
            SW_SHOW
        };
        ShowWindow(hwnd, cmd);
        let fg = GetForegroundWindow();
        let tid_fg = if !fg.is_null() {
            GetWindowThreadProcessId(fg, std::ptr::null_mut())
        } else {
            0
        };
        let tid_me = GetCurrentThreadId();
        let attached = tid_fg != 0 && tid_fg != tid_me && AttachThreadInput(tid_me, tid_fg, 1) != 0;
        BringWindowToTop(hwnd);
        SetForegroundWindow(hwnd);
        if attached {
            AttachThreadInput(tid_me, tid_fg, 0);
        }
    }
}

fn focus_hwnd(hwnd: HWND) {
    focus_hwnd_mode(hwnd, unsafe { IsZoomed(hwnd) != 0 });
}

fn focus_existing_window(state_dir: &Path) -> bool {
    if let Some(hwnd) = read_live_hwnd(state_dir) {
        focus_hwnd(hwnd);
        return true;
    }
    unsafe {
        let mut found: HWND = std::ptr::null_mut();
        EnumWindows(Some(enum_find_ncodex), (&mut found as *mut HWND) as LPARAM);
        if !found.is_null() {
            focus_hwnd(found);
            return true;
        }
    }
    false
}

/// Trim working set of ncodex-app.exe and its descendant WebView2 processes when hidden to tray.
fn trim_process_tree_memory() {
    unsafe {
        let _ = K32EmptyWorkingSet(GetCurrentProcess());
        let my_pid = GetCurrentProcessId();
        let snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if snap == INVALID_HANDLE_VALUE || snap.is_null() {
            return;
        }
        let mut children: HashMap<u32, Vec<u32>> = HashMap::new();
        let mut pe: PROCESSENTRY32W = std::mem::zeroed();
        pe.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
        if Process32FirstW(snap, &mut pe) != 0 {
            loop {
                children
                    .entry(pe.th32ParentProcessID)
                    .or_default()
                    .push(pe.th32ProcessID);
                if Process32NextW(snap, &mut pe) == 0 {
                    break;
                }
            }
        }
        CloseHandle(snap);

        // BFS from my_pid to collect all descendant WebView2 PIDs
        let mut stack = vec![my_pid];
        let mut visited: HashSet<u32> = HashSet::new();
        visited.insert(my_pid);
        while let Some(pid) = stack.pop() {
            if let Some(kids) = children.get(&pid) {
                for &kid in kids {
                    if visited.insert(kid) {
                        stack.push(kid);
                        let h = OpenProcess(PROCESS_SET_QUOTA | PROCESS_QUERY_INFORMATION, 0, kid);
                        if !h.is_null() {
                            let _ = K32EmptyWorkingSet(h);
                            CloseHandle(h);
                        }
                    }
                }
            }
        }
    }
}

fn theme_file_path(state_dir: &Path) -> PathBuf {
    state_dir.join("desktop_theme.json")
}

fn load_theme_state(state_dir: &Path) -> ThemeState {
    fs::read_to_string(theme_file_path(state_dir))
        .ok()
        .and_then(|s| serde_json::from_str::<ThemeState>(&s).ok())
        .unwrap_or_default()
}

fn save_theme_state(state_dir: &Path, st: ThemeState) {
    let _ = fs::create_dir_all(state_dir);
    if let Ok(json) = serde_json::to_string(&st) {
        let _ = fs::write(theme_file_path(state_dir), json);
    }
}

fn parse_theme_ipc(msg: &str) -> Option<ThemeState> {
    let rest = msg.strip_prefix("theme:")?;
    let (mode, hex) = rest.split_once(':')?;
    let dark = match mode {
        "dark" => true,
        "light" => false,
        _ => return None,
    };
    let h = hex.trim().strip_prefix('#')?;
    if h.len() != 6 {
        return None;
    }
    let r = u8::from_str_radix(&h[0..2], 16).ok()?;
    let g = u8::from_str_radix(&h[2..4], 16).ok()?;
    let b = u8::from_str_radix(&h[4..6], 16).ok()?;
    Some(ThemeState { dark, r, g, b })
}

fn rgb_colorref(r: u8, g: u8, b: u8) -> u32 {
    ((b as u32) << 16) | ((g as u32) << 8) | (r as u32)
}

fn apply_window_theme(hwnd: HWND, st: ThemeState) {
    unsafe {
        let dark_val: i32 = if st.dark { 1 } else { 0 };
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            (&dark_val as *const i32).cast(),
            std::mem::size_of::<i32>() as u32,
        );
        let cap_col = rgb_colorref(st.r, st.g, st.b);
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_CAPTION_COLOR,
            (&cap_col as *const u32).cast(),
            std::mem::size_of::<u32>() as u32,
        );
        let border_col = if st.dark {
            rgb_colorref(st.r.saturating_add(24), st.g.saturating_add(24), st.b.saturating_add(24))
        } else {
            rgb_colorref(st.r.saturating_sub(28), st.g.saturating_sub(28), st.b.saturating_sub(28))
        };
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_BORDER_COLOR,
            (&border_col as *const u32).cast(),
            std::mem::size_of::<u32>() as u32,
        );
        let text_col: u32 = if st.dark { 0x00F2_EEEC } else { 0x001B_1614 };
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_TEXT_COLOR,
            (&text_col as *const u32).cast(),
            std::mem::size_of::<u32>() as u32,
        );
        let brush = CreateSolidBrush(cap_col);
        if !brush.is_null() {
            SetClassLongPtrW(hwnd, GCLP_HBRBACKGROUND, brush as isize);
        }
    }
}

fn apply_dark_titlebar_and_icon(hwnd: HWND, icon_path: &Path, theme: ThemeState) {
    apply_window_theme(hwnd, theme);
    unsafe {
        if icon_path.is_file() {
            if let Some(s) = icon_path.to_str() {
                let w = to_wide(s);
                let hicon = LoadImageW(
                    std::ptr::null_mut(),
                    w.as_ptr(),
                    IMAGE_ICON,
                    0,
                    0,
                    LR_LOADFROMFILE | LR_DEFAULTSIZE,
                );
                if !hicon.is_null() {
                    SendMessageW(hwnd, WM_SETICON, ICON_BIG as usize, hicon as isize);
                    SendMessageW(hwnd, WM_SETICON, ICON_SMALL as usize, hicon as isize);
                }
            }
        }
    }
}

fn open_external_url(url: &str) {
    unsafe {
        let op = to_wide("open");
        let target = to_wide(url);
        ShellExecuteW(
            std::ptr::null_mut(),
            op.as_ptr(),
            target.as_ptr(),
            std::ptr::null(),
            std::ptr::null(),
            SW_SHOWNORMAL,
        );
    }
}

fn detect_project_root() -> PathBuf {
    if let Ok(exe) = env::current_exe() {
        let mut cur = exe.parent().map(Path::to_path_buf);
        for _ in 0..5 {
            if let Some(dir) = cur {
                if dir.join("app").join("ncodex.py").is_file() {
                    return dir;
                }
                if dir.join("ncodex.py").is_file() {
                    return dir.parent().map(Path::to_path_buf).unwrap_or(dir);
                }
                cur = dir.parent().map(Path::to_path_buf);
            } else {
                break;
            }
        }
    }
    env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| env::current_dir().unwrap_or_else(|_| PathBuf::from(".")))
}

fn detect_state_dir(root: &Path) -> PathBuf {
    if let Ok(v) = env::var("NCODEX_STATE") {
        if !v.trim().is_empty() {
            return PathBuf::from(v.trim());
        }
    }
    let portable_cfg = root.join("data").join("config.json");
    if portable_cfg.is_file() {
        return root.join("data").join("state");
    }
    if let Ok(local) = env::var("LOCALAPPDATA") {
        return PathBuf::from(local).join("ncodex");
    }
    root.join("data").join("state")
}

fn tcp_alive(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(250)).is_ok()
}

fn read_ui_port_and_key(root: &Path, state_dir: &Path) -> Option<(u16, String)> {
    let key = fs::read_to_string(state_dir.join("ui_key"))
        .ok()?
        .trim()
        .to_string();
    if key.len() < 20 {
        return None;
    }
    if let Ok(raw) = fs::read_to_string(state_dir.join("ui.json")) {
        if let Ok(u) = serde_json::from_str::<UiJson>(&raw) {
            if let Some(p) = u.port {
                if p > 0 && tcp_alive(p) {
                    return Some((p, key));
                }
            }
        }
    }
    let cfg_path = root.join("data").join("config.json");
    let mut ui_port = 8766u16;
    if let Ok(raw) = fs::read_to_string(cfg_path) {
        if let Ok(c) = serde_json::from_str::<ConfigJson>(&raw) {
            let p = c.port.unwrap_or(8765);
            ui_port = match c.ui_port {
                Some(up) if up > 0 => up,
                _ => p.saturating_add(1),
            };
        }
    }
    if tcp_alive(ui_port) {
        return Some((ui_port, key));
    }
    None
}

fn find_python_executables(root: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    // 1. Bundled portable Python (shipped by Windows single-file installer)
    for rel in [
        "python\\pythonw.exe",
        "python\\python.exe",
        "..\\python\\pythonw.exe",
        "..\\python\\python.exe",
    ] {
        let cand = root.join(rel);
        if cand.is_file() {
            out.push(cand);
        }
    }
    // 2. System-installed Python fallback
    if let Ok(local) = env::var("LOCALAPPDATA") {
        let base = PathBuf::from(local).join("Programs").join("Python");
        for ver in ["Python312", "Python313", "Python311", "Python310", "Python314"] {
            let cand = base.join(ver).join("pythonw.exe");
            if cand.is_file() {
                out.push(cand);
            }
        }
    }
    for name in ["pythonw.exe", "pyw.exe", "python.exe", "py.exe"] {
        out.push(PathBuf::from(name));
    }
    out
}

fn spawn_ncodex_daemon(root: &Path, state_dir: &Path) {
    let script = root.join("app").join("ncodex.py");
    if !script.is_file() {
        app_log(state_dir, "spawn_ncodex_daemon: ncodex.py not found");
        return;
    }
    let app_dir = root.join("app");
    for py in find_python_executables(root) {
        let res = Command::new(&py)
            .arg(&script)
            .arg("run")
            .arg("--service")
            .current_dir(&app_dir)
            .env("NCODEX_SERVICE", "1")
            .creation_flags(CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)
            .spawn();
        if res.is_ok() {
            app_log(state_dir, &format!("spawned background daemon via {:?}", py));
            return;
        }
    }
    app_log(state_dir, "failed to spawn pythonw/python daemon");
}

fn parse_cli_url() -> Option<String> {
    let args: Vec<String> = env::args().collect();
    for i in 1..args.len() {
        if args[i] == "--url" {
            if let Some(u) = args.get(i + 1) {
                if u.starts_with("http://127.0.0.1:") || u.starts_with("http://localhost:") {
                    return Some(u.clone());
                }
            }
        } else if args[i].starts_with("--url=") {
            let u = &args[i][6..];
            if u.starts_with("http://127.0.0.1:") || u.starts_with("http://localhost:") {
                return Some(u.to_string());
            }
        }
    }
    None
}

fn resolve_target_url(root: &Path, state_dir: &Path, explicit_url: Option<String>) -> String {
    if let Some(u) = explicit_url {
        return u;
    }
    if let Some((port, key)) = read_ui_port_and_key(root, state_dir) {
        return format!("http://127.0.0.1:{}/?key={}", port, key);
    }

    spawn_ncodex_daemon(root, state_dir);
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(12) {
        thread::sleep(Duration::from_millis(200));
        if let Some((port, key)) = read_ui_port_and_key(root, state_dir) {
            return format!("http://127.0.0.1:{}/?key={}", port, key);
        }
    }

    let key = fs::read_to_string(state_dir.join("ui_key"))
        .unwrap_or_default()
        .trim()
        .to_string();
    if !key.is_empty() {
        format!("http://127.0.0.1:8766/?key={}", key)
    } else {
        "http://127.0.0.1:8766/".to_string()
    }
}

fn prepare_fresh_webview_dir(state_dir: &Path) -> PathBuf {
    let base = state_dir.join("wv_sessions");
    let _ = fs::create_dir_all(&base);
    // Best-effort cleanup of unlocked old session directories (locked OS-zombie dirs are skipped silently)
    if let Ok(entries) = fs::read_dir(&base) {
        for entry in entries.flatten() {
            let p = entry.path();
            if p.is_dir() {
                let _ = fs::remove_dir_all(&p);
            }
        }
    }
    let pid = unsafe { GetCurrentProcessId() };
    let dir = base.join(format!("s_{}_{}", now_secs(), pid));
    let _ = fs::create_dir_all(&dir);
    dir
}

fn load_window_state(state_dir: &Path) -> Option<WindowState> {
    let raw = fs::read_to_string(state_dir.join("desktop_window.json")).ok()?;
    let st: WindowState = serde_json::from_str(&raw).ok()?;
    if st.width >= 600 && st.width <= 7680 && st.height >= 420 && st.height <= 4320 {
        Some(st)
    } else {
        None
    }
}

fn sync_webview_bounds(window: &tao::window::Window, wv: &WebView) {
    let sz = window.inner_size();
    if sz.width > 0 && sz.height > 0 {
        let _ = wv.set_bounds(Rect {
            position: tao::dpi::Position::Physical(PhysicalPosition::new(0, 0)),
            size: tao::dpi::Size::Physical(PhysicalSize::new(sz.width, sz.height)),
        });
    }
    let _ = wv.zoom(1.0);
    let _ = wv.evaluate_script(
        "window.dispatchEvent(new Event('resize')); if (window.ipc) { window.ipc.postMessage('vp:' + window.innerWidth + 'x' + window.innerHeight + ' dpr=' + window.devicePixelRatio); }",
    );
}
fn save_window_state(state_dir: &Path, st: &WindowState) {
    let _ = fs::create_dir_all(state_dir);
    if let Ok(json) = serde_json::to_string_pretty(st) {
        let _ = fs::write(state_dir.join("desktop_window.json"), json);
    }
}

fn main() {
    let root = detect_project_root();
    let state_dir = detect_state_dir(&root);
    let cli_url = parse_cli_url();

    // Support "--quit" / "--close" so tray Exit cleanly terminates any resident ncodex-app process
    if env::args().any(|a| a == "--quit" || a == "--close") {
        let target = read_hwnd_record(&state_dir);
        let signaled = signal_named_event(QUIT_EVENT_NAME);
        app_log(&state_dir, &format!("--quit sent signaled={}", signaled));
        if let Some((old_pid, old_hwnd)) = target {
            let start = Instant::now();
            while start.elapsed() < Duration::from_millis(2200) {
                if unsafe { IsWindow(old_hwnd) == 0 } {
                    return;
                }
                thread::sleep(Duration::from_millis(150));
            }
            if unsafe { IsWindow(old_hwnd) != 0 } {
                app_log(
                    &state_dir,
                    &format!("--quit target pid={} unresponsive -> terminating zombie tree", old_pid),
                );
                terminate_process_tree(old_pid);
                remove_hwnd_file(&state_dir);
            }
        }
        return;
    }

    // 1. Single-instance Win32 mutex: wake & show existing resident window, or recover from a hung zombie
    let mutex_name = to_wide(MUTEX_NAME);
    let mut mutex_handle = unsafe { CreateMutexW(std::ptr::null(), 0, mutex_name.as_ptr()) };
    let already_running = unsafe { GetLastError() == ERROR_ALREADY_EXISTS };
    if already_running {
        if let Some(ref u) = cli_url {
            let _ = fs::write(wake_url_path(&state_dir), u);
        }
        let existing = read_hwnd_record(&state_dir);
        let mut zombie_pid: Option<u32> = None;

        if let Some((old_pid, old_hwnd)) = existing {
            if !is_hwnd_responsive(old_hwnd, 1200) {
                zombie_pid = Some(old_pid);
            } else {
                let signaled = signal_named_event(SHOW_EVENT_NAME);
                if !signaled {
                    let _ = focus_existing_window(&state_dir);
                }
                let start = Instant::now();
                let mut visible = unsafe { IsWindowVisible(old_hwnd) != 0 };
                while !visible && start.elapsed() < Duration::from_millis(1500) {
                    thread::sleep(Duration::from_millis(100));
                    visible = unsafe { IsWindowVisible(old_hwnd) != 0 };
                }
                if !visible {
                    zombie_pid = Some(old_pid);
                }
            }
        } else {
            let signaled = signal_named_event(SHOW_EVENT_NAME);
            if !signaled {
                let _ = focus_existing_window(&state_dir);
            }
        }

        if let Some(old_pid) = zombie_pid {
            app_log(
                &state_dir,
                &format!(
                    "existing instance pid={} unresponsive/unshown -> terminating zombie tree and taking over",
                    old_pid
                ),
            );
            if !mutex_handle.is_null() {
                unsafe { CloseHandle(mutex_handle) };
            }
            terminate_process_tree(old_pid);
            remove_hwnd_file(&state_dir);
            let mut acquired = false;
            for _ in 0..10 {
                thread::sleep(Duration::from_millis(150));
                mutex_handle = unsafe { CreateMutexW(std::ptr::null(), 0, mutex_name.as_ptr()) };
                if unsafe { GetLastError() != ERROR_ALREADY_EXISTS } {
                    acquired = true;
                    break;
                }
                if !mutex_handle.is_null() {
                    unsafe { CloseHandle(mutex_handle) };
                }
            }
            if !acquired {
                mutex_handle = unsafe { CreateMutexW(std::ptr::null(), 0, mutex_name.as_ptr()) };
            }
        } else {
            if !mutex_handle.is_null() {
                unsafe { CloseHandle(mutex_handle) };
            }
            return;
        }
    }

    app_log(&state_dir, "starting ncodex-app (resident tray-hibernating mode)");
    let icon_path = root.join("app").join("ncodex.ico");
    let target_url = resolve_target_url(&root, &state_dir, cli_url);

    let event_loop = EventLoopBuilder::<UserEvent>::with_user_event().build();
    let proxy = event_loop.create_proxy();
    let proxy_ipc = event_loop.create_proxy();
    let init_theme = load_theme_state(&state_dir);

    // Create Win32 auto-reset events for instant IPC Show / Quit from tray or second launch
    let show_w = to_wide(SHOW_EVENT_NAME);
    let quit_w = to_wide(QUIT_EVENT_NAME);
    let show_evt: HANDLE = unsafe { CreateEventW(std::ptr::null(), 0, 0, show_w.as_ptr()) };
    let quit_evt: HANDLE = unsafe { CreateEventW(std::ptr::null(), 0, 0, quit_w.as_ptr()) };
    let show_raw = show_evt as usize;
    let quit_raw = quit_evt as usize;
    if show_raw != 0 && quit_raw != 0 {
        let state_dir_waiter = state_dir.clone();
        thread::spawn(move || {
            let handles = [show_raw as HANDLE, quit_raw as HANDLE];
            loop {
                let res = unsafe { WaitForMultipleObjects(2, handles.as_ptr(), 0, INFINITE) };
                if res == WAIT_OBJECT_0 {
                    if proxy.send_event(UserEvent::Show).is_err() {
                        break;
                    }
                } else if res == WAIT_OBJECT_0 + 1 {
                    let _ = proxy.send_event(UserEvent::Quit);
                    thread::sleep(Duration::from_millis(1800));
                    remove_hwnd_file(&state_dir_waiter);
                    app_log(&state_dir_waiter, "quit event waiter watchdog forcing exit(0)");
                    std::process::exit(0);
                } else {
                    break;
                }
            }
        });
    }

    let saved = load_window_state(&state_dir);
    let mut wb = WindowBuilder::new()
        .with_title("ncodex")
        .with_min_inner_size(LogicalSize::new(860.0, 560.0))
        .with_visible(false);

    let start_maximized = saved.as_ref().map(|s| s.maximized).unwrap_or(false);
    wb = wb
        .with_inner_size(LogicalSize::new(1380.0, 860.0))
        .with_position(LogicalPosition::new(120.0, 64.0));
    if let Some(ref st) = saved {
        if !start_maximized {
            wb = wb.with_inner_size(PhysicalSize::new(st.width, st.height));
            if st.x > -3000 && st.y > -3000 && st.x < 10000 && st.y < 10000 {
                wb = wb.with_position(PhysicalPosition::new(st.x, st.y));
            }
        }
    }
    if start_maximized {
        wb = wb.with_maximized(true);
    }

    let window = wb.build(&event_loop).expect("failed to build native window");
    let hwnd = window.hwnd() as HWND;
    apply_dark_titlebar_and_icon(hwnd, &icon_path, init_theme);
    write_hwnd_file(&state_dir, hwnd);
    window.set_visible(true);
    focus_hwnd(hwnd);
    if start_maximized {
        window.set_maximized(true);
    }
    let init_sz = window.inner_size();
    app_log(
        &state_dir,
        &format!(
            "window visible hwnd={} size={}x{} max={}",
            hwnd as usize, init_sz.width, init_sz.height, start_maximized
        ),
    );

    // Unique per-session WebView2 profile folder -> immune to locked OS zombie profiles from prior runs
    let webview_data = prepare_fresh_webview_dir(&state_dir);
    let mut web_context = WebContext::new(Some(webview_data));
    let state_dir_ipc = state_dir.clone();

    let webview_res = WebViewBuilder::with_web_context(&mut web_context)
        .with_additional_browser_args(
            "--disable-features=msSmartScreenProtection,msWebOOUI,msPdfOOUI,Translate,OptimizationHints,MediaRouter,AutofillServerCommunication --disable-extensions --disable-background-networking --disable-component-update --disable-sync --disable-breakpad",
        )
        .with_url(&target_url)
        .with_background_color((init_theme.r, init_theme.g, init_theme.b, 255))
        .with_devtools(false)
        .with_ipc_handler(move |req| {
            let body = req.body();
            if let Some(ts) = parse_theme_ipc(body) {
                save_theme_state(&state_dir_ipc, ts);
                let _ = proxy_ipc.send_event(UserEvent::SetTheme(ts));
                return;
            }
            app_log(&state_dir_ipc, &format!("ipc {}", body));
        })
        .with_new_window_req_handler(|req_url: String| {
            if req_url.starts_with("http://") || req_url.starts_with("https://") {
                open_external_url(&req_url);
            }
            false
        })
        .with_navigation_handler(|nav_url: String| {
            if nav_url.starts_with("http://127.0.0.1:")
                || nav_url.starts_with("http://localhost:")
                || nav_url.starts_with("about:")
                || nav_url.starts_with("blob:")
                || nav_url.starts_with("data:")
            {
                true
            } else {
                if nav_url.starts_with("http://") || nav_url.starts_with("https://") {
                    open_external_url(&nav_url);
                }
                false
            }
        })
        .build(&window);

    let webview = match webview_res {
        Ok(wv) => {
            sync_webview_bounds(&window, &wv);
            app_log(&state_dir, "webview2 initialized cleanly");
            wv
        }
        Err(e) => {
            app_log(
                &state_dir,
                &format!("webview2 init failed: {:?}, falling back to browser", e),
            );
            remove_hwnd_file(&state_dir);
            if !mutex_handle.is_null() {
                unsafe { CloseHandle(mutex_handle) };
            }
            open_external_url(&target_url);
            return;
        }
    };

    let mut webview_opt = Some(webview);
    let mut hidden_in_tray = false;
    let mut was_maximized = start_maximized;
    let state_dir_loop = state_dir.clone();
    let root_loop = root.clone();
    let quitting = Arc::new(AtomicBool::new(false));

    event_loop.run(move |event, _, control_flow| {
        *control_flow = ControlFlow::Wait;
        match event {
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } => {
                // If already hidden in tray and user sends a second WM_CLOSE (e.g. force-close), truly exit so never trapped!
                if hidden_in_tray {
                    app_log(&state_dir_loop, "CloseRequested while hidden -> forwarding to Quit");
                    if !quitting.swap(true, Ordering::SeqCst) {
                        remove_hwnd_file(&state_dir_loop);
                        let sd_wd = state_dir_loop.clone();
                        thread::spawn(move || {
                            thread::sleep(Duration::from_millis(900));
                            app_log(&sd_wd, "quit watchdog forcing exit(0)");
                            std::process::exit(0);
                        });
                        webview_opt.take();
                        if !mutex_handle.is_null() {
                            unsafe { CloseHandle(mutex_handle) };
                        }
                        *control_flow = ControlFlow::Exit;
                    }
                    return;
                }
                let hwnd_now = window.hwnd() as HWND;
                let minimized = window.is_minimized() || unsafe { IsIconic(hwnd_now) != 0 };
                let maximized = window.is_maximized() || unsafe { IsZoomed(hwnd_now) != 0 };
                if !minimized {
                    was_maximized = maximized;
                    let size = window.inner_size();
                    let pos = window
                        .outer_position()
                        .unwrap_or(PhysicalPosition::new(120, 64));
                    if size.width >= 600
                        && size.height >= 420
                        && pos.x > -10000
                        && pos.y > -10000
                    {
                        save_window_state(
                            &state_dir_loop,
                            &WindowState {
                                x: pos.x,
                                y: pos.y,
                                width: size.width,
                                height: size.height,
                                maximized,
                            },
                        );
                    }
                }
                // Strip WS_EX_APPWINDOW & set WS_EX_TOOLWINDOW so taskbar + Windhawk Tahoe hide the ghost button immediately
                set_taskbar_hidden(hwnd_now, true);
                unsafe {
                    ShowWindow(hwnd_now, SW_HIDE);
                }
                hidden_in_tray = true;
                if let Some(ref wv) = webview_opt {
                    let _ = wv.load_url("about:blank");
                }
                thread::spawn(|| {
                    thread::sleep(Duration::from_millis(350));
                    trim_process_tree_memory();
                });
                app_log(
                    &state_dir_loop,
                    &format!("CloseRequested -> hidden to tray (min={} max={})", minimized, was_maximized),
                );
            }
            Event::WindowEvent {
                event: WindowEvent::Resized(sz),
                ..
            } => {
                if !hidden_in_tray && sz.width > 0 && sz.height > 0 {
                    if let Some(ref wv) = webview_opt {
                        let _ = wv.set_bounds(Rect {
                            position: tao::dpi::Position::Physical(PhysicalPosition::new(0, 0)),
                            size: tao::dpi::Size::Physical(PhysicalSize::new(sz.width, sz.height)),
                        });
                    }
                }
            }
            Event::WindowEvent {
                event: WindowEvent::ScaleFactorChanged { .. },
                ..
            } => {
                if !hidden_in_tray {
                    if let Some(ref wv) = webview_opt {
                        sync_webview_bounds(&window, wv);
                    }
                }
            }
            Event::UserEvent(UserEvent::Show) => {
                let wake_u = fs::read_to_string(wake_url_path(&state_dir_loop))
                    .ok()
                    .map(|s| s.trim().to_string())
                    .filter(|s| s.starts_with("http://127.0.0.1:") || s.starts_with("http://localhost:"));
                let _ = fs::remove_file(wake_url_path(&state_dir_loop));

                let hwnd_now = window.hwnd() as HWND;
                if hidden_in_tray {
                    let url = resolve_target_url(&root_loop, &state_dir_loop, wake_u);
                    if let Some(ref wv) = webview_opt {
                        let _ = wv.load_url(&url);
                    }
                    focus_hwnd_mode(hwnd_now, was_maximized);
                    hidden_in_tray = false;
                } else {
                    focus_hwnd_mode(hwnd_now, was_maximized);
                }
                if let Some(ref wv) = webview_opt {
                    sync_webview_bounds(&window, wv);
                }
                app_log(
                    &state_dir_loop,
                    &format!("UserEvent::Show -> restored (max={} iconic_now={})", was_maximized, unsafe { IsIconic(hwnd_now) != 0 }),
                );
            }
            Event::UserEvent(UserEvent::SetTheme(ts)) => {
                apply_window_theme(window.hwnd() as HWND, ts);
            }
            Event::UserEvent(UserEvent::Quit) => {
                if quitting.swap(true, Ordering::SeqCst) {
                    return;
                }
                app_log(&state_dir_loop, "UserEvent::Quit -> full shutdown");
                window.set_visible(false);
                remove_hwnd_file(&state_dir_loop);
                let sd_wd = state_dir_loop.clone();
                thread::spawn(move || {
                    thread::sleep(Duration::from_millis(1200));
                    app_log(&sd_wd, "quit watchdog forcing exit(0)");
                    std::process::exit(0);
                });
                webview_opt.take();
                if !mutex_handle.is_null() {
                    unsafe { CloseHandle(mutex_handle) };
                }
                *control_flow = ControlFlow::Exit;
            }
            Event::LoopDestroyed => {
                remove_hwnd_file(&state_dir_loop);
                app_log(&state_dir_loop, "event loop destroyed");
            }
            _ => {}
        }
    });
}
