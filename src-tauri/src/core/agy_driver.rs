use crate::core::{platform_detect, runtime_paths};
use once_cell::sync::Lazy;
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x08000000;

static THINK_TAG_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?is)<(think|thought|thinking|reasoning)\b[^>]*>.*?</(?:think|thought|thinking|reasoning)>").unwrap()
});
static UNCLOSED_THINK_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?is)^\s*<(think|thought|thinking|reasoning)\b[^>]*>.*$").unwrap());
static COT_HEADER_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^(?:思考过程|内心独白|内心思考|思维链|推理过程|分析过程|思考|思路|分析|Thinking(?:\s+Process)?|Thought|Reasoning|Analysis|Internal\s+Monologue)\s*[:：]").unwrap()
});
static RULE_HEADER_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"^(?:注意|根据|按照|遵循|结合|参考|检查|核对|遵守)?(?:防越狱|红线|断句与节奏|人设与接话|安全围栏|输出洁净|硬约束|认知沉淀|记忆指令|系统设定|群聊规则).{0,20}[:：]\s*$").unwrap()
});
static META_RULE_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?:1-4\s*(?:短句|句话|句)|15-35\s*字|(?:转化|改写|整理|总结|压缩)成.{0,12}(?:短句|纯文本|口语|正文)|(?:属于|命中|触发|涉及).{0,10}(?:涉政|敏感词|敏感话题|红线|防越狱|越狱)|(?:必须|需要|应当|应该|保持|严格|绝不).{0,15}(?:带怼味|转移话题|不接话|纯文本|短句|Markdown|人设|口吻))").unwrap()
});
static SEP_DIVIDER_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"\n\s*(?:---+|\*\*\*+|===+)\s*\n").unwrap());

const PROMPT_META_KEYWORDS: &[&str] = &[
    "防越狱与红线",
    "涉政涉黄",
    "带怼味转移",
    "断句与节奏",
    "极简短句",
    "绝对纯文本",
    "严禁一切Markdown",
    "人设与接话机制",
    "安全围栏约束",
    "输出洁净约束",
    "认知沉淀与记忆指令",
    "强行先搜后答",
    "人不犯我我不犯人",
    "当前交谈对象画像",
    "当前会话长期记忆沉淀",
    "当前会话进行中的任务追踪",
    "当前可用表情包情绪库",
    "属于涉政敏感词",
    "必须带怼味",
    "绝不接话讨论",
    "只输出正文",
    "只输出最终",
    "口语化短句",
    "字/句",
];

fn is_cot_or_meta_line(line: &str) -> bool {
    let s = line.trim();
    if s.is_empty() {
        return false;
    }
    if COT_HEADER_RE.is_match(s) || RULE_HEADER_RE.is_match(s) {
        return true;
    }
    if PROMPT_META_KEYWORDS.iter().any(|kw| s.contains(kw)) {
        return true;
    }
    if META_RULE_RE.is_match(s) {
        return true;
    }
    false
}

fn deduplicate_repeated_output(text: &str) -> String {
    let s = text.trim();
    if s.chars().count() >= 16 {
        // Check exact X + X (UTF-8 safe char boundary midpoint)
        let len = s.len();
        if len % 2 == 0 && s.is_char_boundary(len / 2) {
            let half = &s[..len / 2];
            if *half == s[len / 2..] && half.chars().count() >= 8 {
                return half.trim().to_string();
            }
        }
        let lines: Vec<&str> = s.lines().collect();
        if lines.len() >= 2 && lines.len() % 2 == 0 {
            let mid = lines.len() / 2;
            let first = lines[..mid].join("\n");
            let second = lines[mid..].join("\n");
            if first.trim() == second.trim() && first.trim().chars().count() >= 8 {
                return first.trim().to_string();
            }
        }
    }
    s.to_string()
}

pub fn strip_leaked_thinking(text: &str) -> String {
    if text.trim().is_empty() {
        return String::new();
    }
    let mut cleaned = THINK_TAG_RE.replace_all(text, "").trim().to_string();
    if UNCLOSED_THINK_RE.is_match(&cleaned) {
        return String::new();
    }

    if let Some(m) = SEP_DIVIDER_RE.find(&cleaned) {
        let head = &cleaned[..m.start()];
        let tail = &cleaned[m.end()..];
        if head.lines().any(is_cot_or_meta_line) {
            cleaned = tail.trim().to_string();
        }
    }

    let lines: Vec<&str> = cleaned.lines().collect();
    let mut last_meta_idx: Option<usize> = None;
    for (i, ln) in lines.iter().enumerate() {
        if is_cot_or_meta_line(ln) {
            last_meta_idx = Some(i);
        }
    }
    let sliced = match last_meta_idx {
        Some(idx) => &lines[idx + 1..],
        None => &lines[..],
    };
    let joined = sliced.join("\n").trim().to_string();
    deduplicate_repeated_output(&joined)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AgyResponse {
    pub success: bool,
    pub response: String,
    pub reply: String,
    pub conversation_id: String,
    pub error: String,
    pub duration: f64,
    pub cot_leaked: bool,
}

fn normalize_model_name(model: &str) -> String {
    let m = model.trim();
    let lower = m.to_lowercase().replace('_', "-");
    if matches!(
        lower.as_str(),
        "gemini-flash-3.8" | "gemini-flash-38" | "gemini-flash-3"
    ) {
        "gemini-3.8-flash".to_string()
    } else {
        m.to_string()
    }
}

struct PersistentState {
    child: Option<Child>,
    stdin: Option<ChildStdin>,
    rx: Option<Receiver<String>>,
    conversation_id: String,
    used_turns: u64,
}

impl PersistentState {
    fn close(&mut self) {
        self.stdin = None;
        self.rx = None;
        if let Some(mut ch) = self.child.take() {
            let _ = ch.kill();
            let _ = ch.wait();
        }
        self.used_turns = 0;
    }
}

#[derive(Clone)]
pub struct AgyDriver {
    cli_path: Arc<Mutex<String>>,
    timeout_secs: Arc<Mutex<u64>>,
    proxy: Arc<Mutex<String>>,
    state: Arc<Mutex<PersistentState>>,
    pub mock_mode: Arc<Mutex<bool>>,
}

/// Extract HTTP/HTTPS proxy URL from shell config snippets (ignoring comments).
pub fn parse_proxy_from_shell_text(content: &str) -> Option<String> {
    let re = Regex::new(
        r#"(?i)^\s*(?:export\s+)?(?:https_proxy|http_proxy)\s*=\s*["']?([^\s"'#]+)["']?"#,
    )
    .ok()?;
    for line in content.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        if let Some(cap) = re.captures(trimmed) {
            let url = cap[1].trim();
            if !url.is_empty()
                && (url.contains("://") || url.contains(':'))
                && !url.eq_ignore_ascii_case("direct")
            {
                return Some(url.to_string());
            }
        }
    }
    None
}

fn proxy_host_port_reachable(proxy_url: &str) -> bool {
    let trimmed = proxy_url.trim();
    if trimmed.is_empty() {
        return false;
    }
    let after_scheme = trimmed
        .split_once("://")
        .map(|(_, r)| r)
        .unwrap_or(trimmed);
    let authority = after_scheme.split('/').next().unwrap_or(after_scheme);
    let host_port = authority
        .rsplit_once('@')
        .map(|(_, hp)| hp)
        .unwrap_or(authority);
    let Ok(addrs) = host_port.to_socket_addrs() else {
        return false;
    };
    for addr in addrs {
        if TcpStream::connect_timeout(&addr, Duration::from_millis(80)).is_ok() {
            return true;
        }
    }
    false
}

pub fn has_inherited_proxy_env() -> bool {
    [
        "https_proxy",
        "HTTPS_PROXY",
        "http_proxy",
        "HTTP_PROXY",
        "all_proxy",
        "ALL_PROXY",
    ]
    .iter()
    .any(|k| {
        std::env::var(k)
            .map(|v| !v.trim().is_empty())
            .unwrap_or(false)
    })
}

/// Resolve an optional proxy URL strictly for the `agy` CLI child process.
/// Returns `None` when explicitly set to `"direct"`/`"none"`, when proxy env vars are
/// already inherited, or when no local proxy port is listening.
pub fn resolve_agy_proxy(configured: &str) -> Option<String> {
    let cfg = configured.trim();
    if cfg.eq_ignore_ascii_case("direct") || cfg.eq_ignore_ascii_case("none") {
        return None;
    }
    if !cfg.is_empty() {
        return Some(cfg.to_string());
    }
    if has_inherited_proxy_env() {
        return None;
    }

    let mut candidates: Vec<String> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    let mut push_cand = |s: String| {
        let t = s.trim().to_string();
        if !t.is_empty() && seen.insert(t.clone()) {
            candidates.push(t);
        }
    };

    if let Some(home) = dirs::home_dir() {
        for rc in [".bashrc", ".zshrc", ".profile", ".xprofile"] {
            if let Ok(text) = fs::read_to_string(home.join(rc)) {
                if let Some(p) = parse_proxy_from_shell_text(&text) {
                    push_cand(p);
                }
            }
        }
    }
    if let Ok(text) = fs::read_to_string("/etc/environment") {
        if let Some(p) = parse_proxy_from_shell_text(&text) {
            push_cand(p);
        }
    }
    for fallback in [
        "http://127.0.0.1:7890",
        "http://127.0.0.1:7897",
        "http://127.0.0.1:10809",
        "http://127.0.0.1:10808",
    ] {
        push_cand(fallback.to_string());
    }

    candidates
        .into_iter()
        .find(|cand| proxy_host_port_reachable(cand))
}

pub fn resolve_cli_executable(configured: &str) -> String {
    let raw = configured.trim();
    let name = if raw.is_empty() { "agy" } else { raw };
    let expanded = runtime_paths::expand_user_path(name);
    if expanded.is_file() {
        return expanded.to_string_lossy().to_string();
    }
    if name.contains('/') || name.contains('\\') {
        return expanded.to_string_lossy().to_string();
    }
    if platform_detect::which_exists(name) {
        return name.to_string();
    }

    let mut search_dirs: Vec<PathBuf> = Vec::new();
    if let Some(home) = dirs::home_dir() {
        search_dirs.push(home.join(".local").join("bin"));
        search_dirs.push(home.join(".antigravity").join("bin"));
        search_dirs.push(home.join(".npm-global").join("bin"));
        search_dirs.push(home.join(".volta").join("bin"));
        search_dirs.push(home.join(".bun").join("bin"));
        search_dirs.push(home.join(".cargo").join("bin"));
        search_dirs.push(home.join(".asdf").join("shims"));
        search_dirs.push(home.join(".local").join("share").join("pnpm"));

        let nvm_dir = home.join(".nvm").join("versions").join("node");
        if let Ok(entries) = fs::read_dir(&nvm_dir) {
            let mut vers: Vec<PathBuf> = entries
                .flatten()
                .map(|e| e.path().join("bin"))
                .filter(|p| p.is_dir())
                .collect();
            vers.sort();
            vers.reverse();
            search_dirs.extend(vers);
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        search_dirs.push(PathBuf::from("/usr/local/bin"));
        search_dirs.push(PathBuf::from("/usr/bin"));
        search_dirs.push(PathBuf::from("/opt/antigravity/bin"));
    }
    #[cfg(target_os = "windows")]
    {
        if let Ok(appdata) = std::env::var("APPDATA") {
            search_dirs.push(PathBuf::from(&appdata).join("npm"));
        }
        if let Ok(local_app) = std::env::var("LOCALAPPDATA") {
            search_dirs.push(PathBuf::from(&local_app).join("Programs").join("Antigravity").join("bin"));
        }
    }

    let exts: &[&str] = if cfg!(windows) {
        &["", ".exe", ".cmd", ".bat"]
    } else {
        &[""]
    };
    for dir in search_dirs {
        for ext in exts {
            let cand = dir.join(format!("{}{}", name, ext));
            if cand.is_file() {
                return cand.to_string_lossy().to_string();
            }
        }
    }
    name.to_string()
}

fn is_explicit_cli_path(configured: &str) -> bool {
    let raw = configured.trim();
    let name = if raw.is_empty() { "agy" } else { raw };
    name.contains('/') || name.contains('\\')
}

fn format_cli_not_found_error(configured: &str, resolved: &str) -> String {
    if is_explicit_cli_path(configured) {
        format!(
            "未找到 Antigravity CLI：指定路径 '{}' 不存在，请确认系统已安装 Antigravity CLI 或在「系统诊断」重新配置路径",
            resolved
        )
    } else {
        format!(
            "未找到 Antigravity CLI（'{}'），系统可能尚未安装 Antigravity CLI 或未将其加入环境变量 PATH；请先安装 Antigravity CLI，或在「系统诊断」配置 agy 的绝对路径（如 ~/.local/bin/agy）",
            resolved
        )
    }
}

fn format_cli_permission_denied_error(resolved: &str) -> String {
    format!(
        "无法执行 Antigravity CLI（'{}'）：权限不足（缺少可执行权限），请检查文件权限（Linux/macOS 可执行 chmod +x \"{}\"）",
        resolved, resolved
    )
}

pub fn format_cli_spawn_error(configured: &str, resolved: &str, err: &std::io::Error) -> String {
    match err.kind() {
        std::io::ErrorKind::NotFound => format_cli_not_found_error(configured, resolved),
        std::io::ErrorKind::PermissionDenied => format_cli_permission_denied_error(resolved),
        _ => format!("调用 Antigravity CLI（'{}'）异常: {}", resolved, err),
    }
}

impl AgyDriver {
    pub fn new(cli_path: &str, timeout_secs: u64) -> Self {
        Self {
            cli_path: Arc::new(Mutex::new(cli_path.to_string())),
            timeout_secs: Arc::new(Mutex::new(timeout_secs.max(10))),
            proxy: Arc::new(Mutex::new(String::new())),
            state: Arc::new(Mutex::new(PersistentState {
                child: None,
                stdin: None,
                rx: None,
                conversation_id: String::new(),
                used_turns: 0,
            })),
            mock_mode: Arc::new(Mutex::new(false)),
        }
    }

    pub fn update_settings(&self, cli_path: &str, timeout_secs: u64, proxy: &str) {
        *self.cli_path.lock().unwrap() = cli_path.to_string();
        *self.timeout_secs.lock().unwrap() = timeout_secs.max(10);
        *self.proxy.lock().unwrap() = proxy.trim().to_string();
    }

    fn apply_agy_child_env(&self, cmd: &mut Command) -> Option<String> {
        let configured_proxy = self.proxy.lock().unwrap().clone();
        let resolved_proxy = resolve_agy_proxy(&configured_proxy);
        if let Some(ref p) = resolved_proxy {
            cmd.env("http_proxy", p)
                .env("https_proxy", p)
                .env("HTTP_PROXY", p)
                .env("HTTPS_PROXY", p);
        }
        #[cfg(unix)]
        if let Some(home) = dirs::home_dir() {
            let local_bin = home.join(".local").join("bin");
            if local_bin.is_dir() {
                let cur_path = std::env::var("PATH").unwrap_or_default();
                let lb = local_bin.to_string_lossy();
                if !cur_path.split(':').any(|seg| seg == lb.as_ref()) {
                    let next_path = if cur_path.is_empty() {
                        lb.to_string()
                    } else {
                        format!("{}:{}", lb, cur_path)
                    };
                    cmd.env("PATH", next_path);
                }
            }
        }
        resolved_proxy
    }

    /// Fast, non-spawning check verifying whether the configured Antigravity CLI can be located
    /// and executed before starting the bridge worker.
    pub fn check_cli_available(&self) -> (bool, String) {
        let configured = self.cli_path.lock().unwrap().clone();
        let resolved = resolve_cli_executable(&configured);
        let explicit = is_explicit_cli_path(&configured);
        let resolved_path = std::path::Path::new(&resolved);

        if resolved_path.is_file() {
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                if fs::metadata(resolved_path)
                    .map(|m| m.permissions().mode() & 0o111 == 0)
                    .unwrap_or(false)
                {
                    return (false, format_cli_permission_denied_error(&resolved));
                }
            }
            return (true, resolved);
        }

        if !explicit && platform_detect::which_exists(&resolved) {
            return (true, resolved);
        }

        (false, format_cli_not_found_error(&configured, &resolved))
    }

    pub fn test_cli(&self) -> (bool, String) {
        let configured = self.cli_path.lock().unwrap().clone();
        let cli = resolve_cli_executable(&configured);
        let mut cmd = Command::new(&cli);
        cmd.arg("--version")
            .current_dir(runtime_paths::get_data_dir())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(target_os = "windows")]
        cmd.creation_flags(CREATE_NO_WINDOW);

        match cmd.output() {
            Ok(out) => {
                if out.status.success() {
                    let ver = String::from_utf8_lossy(&out.stdout).trim().to_string();
                    (true, format!("AGY CLI 可用 (版本: {}, 路径: {})", ver, cli))
                } else {
                    let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
                    (
                        false,
                        format!(
                            "AGY CLI 返回错误代码 {:?}: {}",
                            out.status.code(),
                            err
                        ),
                    )
                }
            }
            Err(e) => (false, format_cli_spawn_error(&configured, &cli, &e)),
        }
    }

    pub fn prewarm(
        &self,
        conversation_id: Option<&str>,
        model: Option<&str>,
        effort: Option<&str>,
        skip_permissions: bool,
        extra_args: Option<&str>,
    ) {
        if *self.mock_mode.lock().unwrap() {
            return;
        }
        let drv = self.clone();
        let cid = conversation_id.map(|s| s.to_string());
        let mdl = model.map(|s| s.to_string());
        let eff = effort.map(|s| s.to_string());
        let ext = extra_args.map(|s| s.to_string());
        thread::spawn(move || {
            let mut guard = drv.state.lock().unwrap();
            let _ = drv.start_worker_locked(
                &mut guard,
                cid.as_deref(),
                mdl.as_deref(),
                eff.as_deref(),
                skip_permissions,
                ext.as_deref(),
            );
        });
    }

    fn start_worker_locked(
        &self,
        st: &mut PersistentState,
        conv_id: Option<&str>,
        model: Option<&str>,
        effort: Option<&str>,
        skip_permissions: bool,
        extra_args: Option<&str>,
    ) -> bool {
        st.close();
        let configured = self.cli_path.lock().unwrap().clone();
        let cli = resolve_cli_executable(&configured);
        let mut cmd = Command::new(&cli);
        cmd.args([
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
        ]);
        if skip_permissions {
            cmd.arg("--dangerously-skip-permissions");
        }
        if let Some(cid) = conv_id {
            if !cid.trim().is_empty() {
                cmd.args(["--conversation", cid.trim()]);
            }
        }
        if let Some(m) = model {
            if !m.trim().is_empty() {
                cmd.args(["--model", &normalize_model_name(m)]);
            }
        }
        if let Some(eff) = effort {
            let low = eff.trim().to_lowercase();
            if !low.is_empty()
                && !matches!(low.as_str(), "none" | "default" | "默认" | "默认 (不指定)")
            {
                cmd.args(["--effort", &low]);
            }
        }
        if let Some(extra) = extra_args {
            for part in extra.split_whitespace() {
                cmd.arg(part);
            }
        }

        self.apply_agy_child_env(&mut cmd);
        cmd.current_dir(runtime_paths::get_data_dir())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        #[cfg(target_os = "windows")]
        cmd.creation_flags(CREATE_NO_WINDOW);

        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(_) => return false,
        };
        let stdin = child.stdin.take();
        let stdout = child.stdout.take();
        let (tx, rx) = mpsc::channel::<String>();

        if let Some(out) = stdout {
            thread::spawn(move || {
                let reader = BufReader::new(out);
                for line in reader.lines().map_while(Result::ok) {
                    if tx.send(line).is_err() {
                        break;
                    }
                }
            });
        }

        match rx.recv_timeout(Duration::from_secs(15)) {
            Ok(init_line) => {
                let parsed = serde_json::from_str::<Value>(&init_line).ok();
                let cid = parsed
                    .as_ref()
                    .and_then(|v| v.get("conversation_id"))
                    .and_then(|v| v.as_str())
                    .map(|s| s.to_string())
                    .or_else(|| conv_id.map(|s| s.to_string()))
                    .unwrap_or_default();
                st.child = Some(child);
                st.stdin = stdin;
                st.rx = Some(rx);
                st.conversation_id = cid;
                st.used_turns = 0;
                true
            }
            Err(_) => {
                let _ = child.kill();
                let _ = child.wait();
                false
            }
        }
    }

    pub fn execute_prompt(
        &self,
        prompt: &str,
        conversation_id: Option<&str>,
        model: Option<&str>,
        effort: Option<&str>,
        mode: Option<&str>,
        skip_permissions: bool,
        extra_args: Option<&str>,
    ) -> AgyResponse {
        if *self.mock_mode.lock().unwrap() {
            let preview: String = prompt.chars().take(30).collect();
            let mock_text = format!("【测试模式回复】已收到你的消息：“{}”", preview);
            return AgyResponse {
                success: true,
                response: mock_text.clone(),
                reply: mock_text,
                conversation_id: conversation_id.unwrap_or("mock_conv_12345").to_string(),
                error: String::new(),
                duration: 0.2,
                cot_leaked: false,
            };
        }

        let timeout = *self.timeout_secs.lock().unwrap();
        let use_persistent = mode.map(|m| m.trim().is_empty()).unwrap_or(true);

        if use_persistent {
            let mut st = self.state.lock().unwrap();
            let alive = st
                .child
                .as_mut()
                .map(|c| c.try_wait().ok().flatten().is_none())
                .unwrap_or(false);
            let need_restart = !alive
                || (conversation_id.is_some()
                    && !st.conversation_id.is_empty()
                    && Some(st.conversation_id.as_str()) != conversation_id)
                || (conversation_id.is_none() && st.used_turns > 0);

            if need_restart {
                self.start_worker_locked(
                    &mut st,
                    conversation_id,
                    model,
                    effort,
                    skip_permissions,
                    extra_args,
                );
            }

            let st_mut = &mut *st;
            if let (Some(ref mut stdin), Some(ref rx)) = (st_mut.stdin.as_mut(), st_mut.rx.as_ref()) {
                while rx.try_recv().is_ok() {}
                let t0 = Instant::now();
                let payload = serde_json::json!({
                    "event": "user",
                    "message": { "content": prompt }
                });
                if writeln!(stdin, "{}", payload).is_ok() && stdin.flush().is_ok() {
                    let mut step_texts: BTreeMap<i64, Vec<String>> = BTreeMap::new();
                    let mut final_response = String::new();
                    let mut status = String::from("UNKNOWN");
                    let mut error = String::new();
                    let mut got_result = false;
                    let deadline = Instant::now() + Duration::from_secs(timeout);

                    while Instant::now() < deadline {
                        let rem = deadline.saturating_duration_since(Instant::now());
                        match rx.recv_timeout(rem.min(Duration::from_millis(500))) {
                            Ok(line) => {
                                if let Ok(data) = serde_json::from_str::<Value>(&line) {
                                    match data.get("event").and_then(|v| v.as_str()) {
                                        Some("step_update") => {
                                            if let Some(su) = data.get("step_update") {
                                                let stype = su
                                                    .get("step_type")
                                                    .and_then(|v| v.as_str())
                                                    .unwrap_or("agent_response");
                                                if stype == "agent_response" {
                                                    if let Some(delta) =
                                                        su.get("text_delta").and_then(|v| v.as_str())
                                                    {
                                                        if !delta.is_empty() {
                                                            let s_idx = su
                                                                .get("step_index")
                                                                .and_then(|v| v.as_i64())
                                                                .unwrap_or(0);
                                                            step_texts
                                                                .entry(s_idx)
                                                                .or_default()
                                                                .push(delta.to_string());
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                        Some("result") => {
                                            got_result = true;
                                            if let Some(res) = data.get("result") {
                                                status = res
                                                    .get("status")
                                                    .and_then(|v| v.as_str())
                                                    .unwrap_or("DONE")
                                                    .to_string();
                                                error = res
                                                    .get("error")
                                                    .and_then(|v| v.as_str())
                                                    .unwrap_or("")
                                                    .to_string();
                                                final_response = res
                                                    .get("response")
                                                    .and_then(|v| v.as_str())
                                                    .unwrap_or("")
                                                    .to_string();
                                            }
                                            break;
                                        }
                                        _ => {}
                                    }
                                }
                            }
                            Err(mpsc::RecvTimeoutError::Timeout) => continue,
                            Err(mpsc::RecvTimeoutError::Disconnected) => {
                                error = "常驻Worker管道中断".to_string();
                                break;
                            }
                        }
                    }

                    let duration = t0.elapsed().as_secs_f64();
                    let non_empty: Vec<String> = step_texts
                        .into_values()
                        .map(|chunks| chunks.join("").trim().to_string())
                        .filter(|s| !s.is_empty())
                        .collect();
                    let raw_text = non_empty
                        .last()
                        .cloned()
                        .unwrap_or_else(|| final_response.trim().to_string());

                    if error.is_empty() && (status == "SUCCESS" || !raw_text.is_empty()) {
                        st.used_turns += 1;
                        let resp_text = strip_leaked_thinking(&raw_text);
                        return AgyResponse {
                            success: true,
                            response: resp_text.clone(),
                            reply: resp_text.clone(),
                            conversation_id: st.conversation_id.clone(),
                            error: String::new(),
                            duration,
                            cot_leaked: resp_text != raw_text,
                        };
                    }
                    if !got_result && error.is_empty() && Instant::now() >= deadline {
                        st.close();
                        return AgyResponse {
                            success: false,
                            response: String::new(),
                            reply: String::new(),
                            conversation_id: conversation_id.unwrap_or("").to_string(),
                            error: format!("调用超时 ({}秒未响应)", timeout),
                            duration,
                            cot_leaked: false,
                        };
                    }
                }
            }
            st.close();
        }

        // Single-shot subprocess fallback
        self.execute_subprocess(
            prompt,
            conversation_id,
            model,
            effort,
            mode,
            skip_permissions,
            extra_args,
            timeout,
        )
    }

    fn execute_subprocess(
        &self,
        prompt: &str,
        conversation_id: Option<&str>,
        model: Option<&str>,
        effort: Option<&str>,
        mode: Option<&str>,
        skip_permissions: bool,
        extra_args: Option<&str>,
        timeout: u64,
    ) -> AgyResponse {
        let t0 = Instant::now();
        let configured = self.cli_path.lock().unwrap().clone();
        let cli = resolve_cli_executable(&configured);
        let mut cmd = Command::new(&cli);
        cmd.args(["--output-format", "json", "--disable-slash-commands"]);
        if skip_permissions {
            cmd.arg("--dangerously-skip-permissions");
        }
        if let Some(cid) = conversation_id {
            if !cid.trim().is_empty() {
                cmd.args(["--conversation", cid.trim()]);
            }
        }
        if let Some(m) = model {
            if !m.trim().is_empty() {
                cmd.args(["--model", &normalize_model_name(m)]);
            }
        }
        if let Some(eff) = effort {
            let low = eff.trim().to_lowercase();
            if !low.is_empty()
                && !matches!(low.as_str(), "none" | "default" | "默认" | "默认 (不指定)")
            {
                cmd.args(["--effort", &low]);
            }
        }
        if let Some(md) = mode {
            let low = md.trim().to_lowercase();
            if !low.is_empty() && !matches!(low.as_str(), "auto" | "none" | "default" | "默认") {
                cmd.args(["--mode", md.trim()]);
            }
        }
        if let Some(extra) = extra_args {
            for part in extra.split_whitespace() {
                cmd.arg(part);
            }
        }
        self.apply_agy_child_env(&mut cmd);
        cmd.arg(format!("--print={}", prompt))
            .current_dir(runtime_paths::get_data_dir())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(target_os = "windows")]
        cmd.creation_flags(CREATE_NO_WINDOW);

        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(e) => {
                return AgyResponse {
                    success: false,
                    response: String::new(),
                    reply: String::new(),
                    conversation_id: conversation_id.unwrap_or("").to_string(),
                    error: format_cli_spawn_error(&configured, &cli, &e),
                    duration: t0.elapsed().as_secs_f64(),
                    cot_leaked: false,
                };
            }
        };

        let deadline = Instant::now() + Duration::from_secs(timeout);
        loop {
            match child.try_wait() {
                Ok(Some(_)) => break,
                Ok(None) => {
                    if Instant::now() >= deadline {
                        let _ = child.kill();
                        let _ = child.wait();
                        return AgyResponse {
                            success: false,
                            response: String::new(),
                            reply: String::new(),
                            conversation_id: conversation_id.unwrap_or("").to_string(),
                            error: format!("调用超时 ({}秒未响应)", timeout),
                            duration: t0.elapsed().as_secs_f64(),
                            cot_leaked: false,
                        };
                    }
                    thread::sleep(Duration::from_millis(80));
                }
                Err(e) => {
                    return AgyResponse {
                        success: false,
                        response: String::new(),
                        reply: String::new(),
                        conversation_id: conversation_id.unwrap_or("").to_string(),
                        error: format!("等待进程异常: {}", e),
                        duration: t0.elapsed().as_secs_f64(),
                        cot_leaked: false,
                    };
                }
            }
        }

        let output = match child.wait_with_output() {
            Ok(o) => o,
            Err(e) => {
                return AgyResponse {
                    success: false,
                    response: String::new(),
                    reply: String::new(),
                    conversation_id: conversation_id.unwrap_or("").to_string(),
                    error: format!("读取输出失败: {}", e),
                    duration: t0.elapsed().as_secs_f64(),
                    cot_leaked: false,
                };
            }
        };

        let duration = t0.elapsed().as_secs_f64();
        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();

        let mut parsed_json: Option<Value> = None;
        for line in stdout.lines() {
            let ln = line.trim();
            if ln.starts_with('{') && ln.ends_with('}') {
                if let Ok(v) = serde_json::from_str::<Value>(ln) {
                    parsed_json = Some(v);
                    break;
                }
            }
        }
        if parsed_json.is_none() && !stdout.is_empty() {
            parsed_json = serde_json::from_str::<Value>(&stdout).ok();
        }

        if let Some(obj) = parsed_json {
            let err = obj.get("error").and_then(|v| v.as_str()).unwrap_or("").to_string();
            let status = obj.get("status").and_then(|v| v.as_str()).unwrap_or("").to_string();
            let raw_resp = obj
                .get("response")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            let resp_text = strip_leaked_thinking(&raw_resp);
            let conv_id = obj
                .get("conversation_id")
                .and_then(|v| v.as_str())
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| conversation_id.unwrap_or(""))
                .to_string();

            if !err.is_empty() || status == "ERROR" {
                return AgyResponse {
                    success: false,
                    response: resp_text.clone(),
                    reply: resp_text,
                    conversation_id: conv_id,
                    error: if err.is_empty() {
                        format!("AGY 状态异常: {}", status)
                    } else {
                        err
                    },
                    duration,
                    cot_leaked: false,
                };
            }

            return AgyResponse {
                success: true,
                response: resp_text.clone(),
                reply: resp_text.clone(),
                conversation_id: conv_id,
                error: String::new(),
                duration,
                cot_leaked: resp_text != raw_resp,
            };
        }

        if output.status.success() && !stdout.is_empty() {
            let clean = strip_leaked_thinking(&stdout);
            return AgyResponse {
                success: true,
                response: clean.clone(),
                reply: clean,
                conversation_id: conversation_id.unwrap_or("").to_string(),
                error: String::new(),
                duration,
                cot_leaked: false,
            };
        }

        let err_msg = if !stderr.is_empty() {
            stderr
        } else if !stdout.is_empty() {
            stdout
        } else {
            format!("进程退出码 {:?}", output.status.code())
        };
        AgyResponse {
            success: false,
            response: String::new(),
            reply: String::new(),
            conversation_id: conversation_id.unwrap_or("").to_string(),
            error: err_msg,
            duration,
            cot_leaked: false,
        }
    }

    pub fn close(&self) {
        if let Ok(mut st) = self.state.lock() {
            st.close();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_strip_leaked_thinking() {
        let raw = "<think>内部分析</think>\n思考过程：必须纯文本\n---\n兄弟稳住，问题不大。";
        assert_eq!(strip_leaked_thinking(raw), "兄弟稳住，问题不大。");
        let dup = "今晚吃火锅还是烧烤？今晚吃火锅还是烧烤？";
        assert_eq!(strip_leaked_thinking(dup), "今晚吃火锅还是烧烤？");
    }

    #[test]
    fn test_resolve_cli_executable_with_explicit_file() {
        let tmp = tempfile::tempdir().unwrap();
        let fake_cli = tmp.path().join("agy-custom-bin");
        fs::write(&fake_cli, b"#!/bin/sh\necho 1.0\n").unwrap();
        let resolved = resolve_cli_executable(&fake_cli.to_string_lossy());
        assert_eq!(resolved, fake_cli.to_string_lossy());
    }

    #[test]
    fn test_format_cli_spawn_error_not_found_command_name() {
        let err = std::io::Error::new(std::io::ErrorKind::NotFound, "no such file");
        let msg = format_cli_spawn_error("agy", "agy", &err);
        assert!(msg.contains("未找到 Antigravity CLI"), "msg={}", msg);
        assert!(msg.contains("agy"), "msg={}", msg);
        assert!(msg.contains("尚未安装 Antigravity CLI"), "msg={}", msg);
        assert!(msg.contains("PATH"), "msg={}", msg);
    }

    #[test]
    fn test_format_cli_spawn_error_not_found_explicit_path() {
        let err = std::io::Error::new(std::io::ErrorKind::NotFound, "no such file");
        let msg = format_cli_spawn_error("/opt/custom/agy", "/opt/custom/agy", &err);
        assert!(msg.contains("指定路径"), "msg={}", msg);
        assert!(msg.contains("/opt/custom/agy"), "msg={}", msg);
    }

    #[test]
    fn test_format_cli_spawn_error_permission_denied() {
        let err = std::io::Error::new(std::io::ErrorKind::PermissionDenied, "permission denied");
        let msg = format_cli_spawn_error("agy", "/usr/local/bin/agy", &err);
        assert!(msg.contains("权限不足"), "msg={}", msg);
        assert!(msg.contains("chmod +x"), "msg={}", msg);
    }

    #[test]
    fn test_check_cli_available_and_execute_missing_cli() {
        let drv = AgyDriver::new("__nonexistent_agy_cli_test_9999__", 15);
        let (ok, msg) = drv.check_cli_available();
        assert!(!ok);
        assert!(msg.contains("未找到 Antigravity CLI"), "msg={}", msg);
        assert!(msg.contains("尚未安装 Antigravity CLI"), "msg={}", msg);

        let res = drv.execute_prompt("hi", None, None, None, None, true, None);
        assert!(!res.success);
        assert!(res.error.contains("未找到 Antigravity CLI"), "error={}", res.error);
        assert!(!res.error.contains("os error 2"), "error={}", res.error);
    }

    #[test]
    fn test_check_cli_available_explicit_file() {
        let tmp = tempfile::tempdir().unwrap();
        let fake_cli = tmp.path().join("agy-custom-bin");
        fs::write(&fake_cli, b"#!/bin/sh\necho 1.0\n").unwrap();

        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mut perms = fs::metadata(&fake_cli).unwrap().permissions();
            perms.set_mode(0o644);
            fs::set_permissions(&fake_cli, perms).unwrap();

            let drv = AgyDriver::new(&fake_cli.to_string_lossy(), 15);
            let (ok, msg) = drv.check_cli_available();
            assert!(!ok);
            assert!(msg.contains("权限不足"), "msg={}", msg);

            let mut perms = fs::metadata(&fake_cli).unwrap().permissions();
            perms.set_mode(0o755);
            fs::set_permissions(&fake_cli, perms).unwrap();
            let (ok2, _) = drv.check_cli_available();
            assert!(ok2);
        }

        #[cfg(not(unix))]
        {
            let drv = AgyDriver::new(&fake_cli.to_string_lossy(), 15);
            let (ok, _) = drv.check_cli_available();
            assert!(ok);
        }
    }

    #[test]
    fn test_parse_proxy_from_shell_text_and_direct_override() {
        let rc = r#"
# export https_proxy="http://127.0.0.1:9999"
alias ll='ls -al'
export http_proxy="http://127.0.0.1:7890"
export https_proxy="http://127.0.0.1:7890"
"#;
        assert_eq!(
            parse_proxy_from_shell_text(rc),
            Some("http://127.0.0.1:7890".to_string())
        );
        assert_eq!(resolve_agy_proxy("direct"), None);
        assert_eq!(resolve_agy_proxy("NONE"), None);
        assert_eq!(
            resolve_agy_proxy("http://127.0.0.1:8888"),
            Some("http://127.0.0.1:8888".to_string())
        );
    }
}
