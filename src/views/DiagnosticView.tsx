import { useEffect, useState } from "react";
import { Terminal, Send, KeyRound, Search, Sparkles, Copy, Check, RotateCcw } from "lucide-react";
import { api, PlatformInfo, copyTextSafe } from "../api";

export function DiagnosticView() {
  const [platform, setPlatform] = useState<PlatformInfo | null>(null);
  const [envLines, setEnvLines] = useState<string[]>(["点击下方按钮开始环境自检..."]);
  const [wechatDbDir, setWechatDbDir] = useState("");
  const [agyCliPath, setAgyCliPath] = useState("agy");
  const [copiedEnv, setCopiedEnv] = useState(false);
  const [copiedAgy, setCopiedAgy] = useState(false);
  const [sqlKeyInput, setSqlKeyInput] = useState("");
  const [busyCheck, setBusyCheck] = useState(false);
  const [busyImport, setBusyImport] = useState(false);
  const [busyExtract, setBusyExtract] = useState(false);
  const [busyRestartWechat, setBusyRestartWechat] = useState(false);
  const [confirmCleanRestart, setConfirmCleanRestart] = useState(false);
  const [confirmRestartPrompt, setConfirmRestartPrompt] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const [sendTarget, setSendTarget] = useState("文件传输助手");
  const [sendContent, setSendContent] = useState("这是一条 Antigravity 微信桥接测试消息");
  const [memeQuery, setMemeQuery] = useState("");
  const [memeInfo, setMemeInfo] = useState("未测试");
  const [emotions, setEmotions] = useState<string[]>([]);
  const [agyPrompt, setAgyPrompt] = useState("你好！请以极简一句话做个自我介绍。");
  const [agyOutput, setAgyOutput] = useState("");
  const [busyAgy, setBusyAgy] = useState(false);

  useEffect(() => {
    api.getPlatformInfo().then(setPlatform);
    api.getMemeEmotions().then(setEmotions);
    api.getConfig().then((cfg) => {
      const dbDir = cfg?.general?.wechat_db_dir;
      if (typeof dbDir === "string") {
        setWechatDbDir(dbDir);
      }
      const cli = cfg?.agy?.cli_path;
      if (typeof cli === "string" && cli.trim()) {
        setAgyCliPath(cli);
      }
    });
  }, []);

  const runCheck = async () => {
    setBusyCheck(true);
    setEnvLines(["正在检测平台、微信进程、SQLCipher 密钥与 AGY CLI..."]);
    try {
      const lines = await api.runEnvCheck();
      setEnvLines(lines);
    } catch (e) {
      setEnvLines([`✘ 环境自检调用失败: ${String(e)}`]);
    } finally {
      setBusyCheck(false);
    }
  };

  const handleSaveDbDir = async () => {
    try {
      const res = await api.setConfigValue("general", "wechat_db_dir", wechatDbDir.trim());
      setActionNotice({ ok: res.ok, text: res.ok ? "已保存自定义微信目录，正在自检..." : res.message });
      if (res.ok) {
        await runCheck();
      }
    } catch (e) {
      setActionNotice({ ok: false, text: `保存目录失败: ${String(e)}` });
    }
  };

  const handleSaveCliPath = async () => {
    const val = agyCliPath.trim() || "agy";
    setAgyCliPath(val);
    try {
      const res = await api.setConfigValue("agy", "cli_path", val);
      setActionNotice({ ok: res.ok, text: res.ok ? "已保存 AGY CLI 路径，正在自检..." : res.message });
      if (res.ok) {
        await runCheck();
      }
    } catch (e) {
      setActionNotice({ ok: false, text: `保存 CLI 路径失败: ${String(e)}` });
    }
  };

  const handleCopyEnv = async () => {
    const ok = await copyTextSafe(envLines.join("\n"));
    if (ok) {
      setCopiedEnv(true);
      setTimeout(() => setCopiedEnv(false), 1800);
    }
  };

  const handleCopyAgy = async () => {
    const ok = await copyTextSafe(agyOutput);
    if (ok) {
      setCopiedAgy(true);
      setTimeout(() => setCopiedAgy(false), 1800);
    }
  };

  const handleImportKey = async () => {
    if (!sqlKeyInput.trim() || busyImport) return;
    setBusyImport(true);
    setActionNotice({ ok: true, text: "正在校验并派生全部数据库密钥，请稍候..." });
    try {
      const res = await api.importSqlcipherKeys(sqlKeyInput);
      setActionNotice({ ok: res.ok, text: res.message });
      if (res.ok) {
        setSqlKeyInput("");
        await runCheck();
      }
    } catch (e) {
      setActionNotice({ ok: false, text: `导入异常: ${String(e)}` });
    } finally {
      setBusyImport(false);
    }
  };

  const handleExtractKey = async (allowRestart = false) => {
    if (busyExtract) return;
    setBusyExtract(true);
    setConfirmRestartPrompt(null);
    const pendingMsg = allowRestart
      ? "已重启微信并挂载内置 ptrace 断点，请在弹出的微信窗口中点击绿色「进入微信」按钮完成登录（最多等待 90 秒）..."
      : "正在检测本地密钥缓存与运行状态...";
    setActionNotice({ ok: true, text: pendingMsg });
    setEnvLines([pendingMsg]);
    try {
      const res = await api.extractSqlcipherKeys(allowRestart);
      if (!res.ok && res.needs_restart && !allowRestart) {
        setConfirmRestartPrompt(res.message);
        setActionNotice(null);
        setEnvLines([res.message]);
        return;
      }
      setActionNotice({ ok: res.ok, text: res.message });
      await runCheck();
    } catch (e) {
      setActionNotice({ ok: false, text: `提取异常: ${String(e)}` });
    } finally {
      setBusyExtract(false);
    }
  };

  const handleCleanRestartWechat = async () => {
    if (busyRestartWechat) return;
    setBusyRestartWechat(true);
    setConfirmCleanRestart(false);
    setActionNotice({ ok: true, text: "正在关闭现有微信并以无代理纯净环境重启..." });
    try {
      const res = await api.restartWechatClean();
      setActionNotice({ ok: res.ok, text: res.message });
      await runCheck();
    } catch (e) {
      setActionNotice({ ok: false, text: `纯净重启失败: ${String(e)}` });
    } finally {
      setBusyRestartWechat(false);
    }
  };

  const handleSendTest = async () => {
    try {
      const res = await api.testSendWechat(sendTarget.trim(), sendContent.trim());
      setActionNotice({ ok: res.ok, text: res.ok ? `测试发送成功: ${res.message}` : `测试发送失败: ${res.message}` });
    } catch (e) {
      setActionNotice({ ok: false, text: `发送测试异常: ${String(e)}` });
    }
  };

  const handleTestMeme = async () => {
    if (!memeQuery.trim()) return;
    const res = await api.testMemeQuery(memeQuery.trim());
    setEmotions(res.emotions);
    setMemeInfo(res.matched_path ? `匹配成功: ${res.matched_path}` : "未找到匹配的表情图片");
  };

  const handleTestAgy = async () => {
    if (!agyPrompt.trim()) return;
    setBusyAgy(true);
    setAgyOutput("正在调用 Antigravity CLI，请稍候...");
    try {
      const res = await api.testAgyCli(agyPrompt.trim());
      if (res.success) {
        setAgyOutput(
          `【调用成功 - 耗时 ${res.duration.toFixed(2)}s】\nConversation ID: ${res.conversation_id}\n\n${res.response}`
        );
      } else {
        setAgyOutput(`【调用失败 - 耗时 ${res.duration.toFixed(2)}s】\n${res.error}`);
      }
    } finally {
      setBusyAgy(false);
    }
  };

  const sendCardTitle =
    platform?.os_name === "linux"
      ? `测试真实发送 (Linux ${platform.display_server.toUpperCase()})`
      : "测试真实发送 (Windows 原生桌面)";

  return (
    <div className="flex flex-col gap-5 h-full view-fade-enter">
      <div>
        <div className="text-[12px] uppercase tracking-[0.14em] text-[#7c9cc4] font-medium">
          DIAGNOSTICS
        </div>
        <h1 className="text-2xl font-semibold text-white mt-0.5">系统诊断与自检测试</h1>
        <p className="text-sm text-[#7c9cc4] mt-1">
          检测操作系统与显示协议、管理 SQLCipher 数据库密钥、测试微信发送及 AGY CLI 连通性
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 flex-1 min-h-0">
        <div className="flex flex-col gap-4 overflow-y-auto pr-1">
          <div className="glass-panel p-5 flex flex-col gap-3">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-white">跨平台底座自检与密钥管理</h2>
              <div className="flex items-center gap-2">
                <button
                  onClick={handleCopyEnv}
                  className="btn-glass px-3 py-1.5 text-xs flex items-center gap-1"
                  title="复制自检输出"
                >
                  {copiedEnv ? (
                    <>
                      <Check className="w-3.5 h-3.5 text-emerald-400" />
                      已复制
                    </>
                  ) : (
                    <>
                      <Copy className="w-3.5 h-3.5" />
                      复制自检
                    </>
                  )}
                </button>
                <button
                  onClick={runCheck}
                  disabled={busyCheck}
                  className="btn-glass px-3.5 py-1.5 text-xs disabled:opacity-50"
                >
                  {busyCheck ? "检测中..." : "运行环境自检"}
                </button>
                {platform?.os_name === "linux" && (
                  <button
                    onClick={() => setConfirmCleanRestart((v) => !v)}
                    disabled={busyRestartWechat || busyExtract}
                    className="btn-glass px-3 py-1.5 text-xs flex items-center gap-1 disabled:opacity-50"
                    title="剥离 http_proxy / https_proxy / all_proxy 后重启微信，防止跨境双 IP 风控掉登录"
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                    {busyRestartWechat ? "重启中..." : "纯净重启微信"}
                  </button>
                )}
              </div>
            </div>
            {confirmCleanRestart && (
              <div className="rounded-xl border border-[#e4b863]/40 bg-[#e4b863]/10 p-3 flex flex-col gap-2 text-xs text-amber-100">
                <div className="leading-relaxed">
                  将以无代理纯净环境重启微信（剥离 7890 等代理环境变量，不影响 AGY CLI 代理）。若桥接服务正在运行，将自动同步停止；重启后请在微信窗口点击「登录 / 进入微信」并在手机确认，完成后请重新启动桥接。
                </div>
                <div className="flex items-center justify-end gap-2">
                  <button
                    onClick={() => setConfirmCleanRestart(false)}
                    disabled={busyRestartWechat}
                    className="btn-glass px-3 py-1 text-xs"
                  >
                    取消
                  </button>
                  <button
                    onClick={handleCleanRestartWechat}
                    disabled={busyRestartWechat}
                    className="btn-glass border-[#e4b863]/60 text-[#e4b863] px-3 py-1 text-xs font-medium"
                  >
                    确认纯净重启微信
                  </button>
                </div>
              </div>
            )}
            <div className="text-xs text-[#7c9cc4] whitespace-pre-wrap leading-relaxed bg-[#060a13]/60 rounded-xl p-3 border border-white/10 select-text cursor-text">
              {envLines.join("\n")}
            </div>
            {actionNotice && (
              <div
                className={`text-xs px-3 py-2 rounded-xl border select-text ${
                  actionNotice.ok
                    ? "bg-emerald-500/10 border-emerald-400/30 text-emerald-200"
                    : "bg-rose-500/10 border-rose-400/30 text-rose-200"
                }`}
              >
                {actionNotice.text}
              </div>
            )}
            <div className="flex gap-2">
              <input
                value={wechatDbDir}
                onChange={(e) => setWechatDbDir(e.target.value)}
                placeholder="自定义微信数据目录 (xwechat_files，留空自动探测)..."
                className="glass-input flex-1 px-3 py-1.5 text-xs"
              />
              <button onClick={handleSaveDbDir} className="btn-glass px-3 py-1.5 text-xs">
                保存目录
              </button>
            </div>
            <div className="flex gap-2">
              <input
                value={agyCliPath}
                onChange={(e) => setAgyCliPath(e.target.value)}
                placeholder="AGY CLI 路径 (如 agy 或 ~/.local/bin/agy)..."
                className="glass-input flex-1 px-3 py-1.5 text-xs"
              />
              <button onClick={handleSaveCliPath} className="btn-glass px-3 py-1.5 text-xs">
                保存 CLI
              </button>
            </div>
            <div className="flex gap-2">
              <input
                value={sqlKeyInput}
                onChange={(e) => setSqlKeyInput(e.target.value)}
                placeholder="粘贴 64/96位 hex、passphrase.json 或 all_keys.json..."
                className="glass-input flex-1 px-3 py-1.5 text-xs"
              />
              <button
                onClick={handleImportKey}
                disabled={busyImport || busyExtract}
                className="btn-glass px-3 py-1.5 text-xs flex items-center gap-1 disabled:opacity-50"
              >
                <KeyRound className="w-3.5 h-3.5" />
                {busyImport ? "校验中..." : "导入"}
              </button>
              <button
                onClick={() => handleExtractKey(false)}
                disabled={busyExtract || busyImport}
                className="btn-glass px-3 py-1.5 text-xs disabled:opacity-50"
              >
                {busyExtract ? "提取中..." : "自动提取"}
              </button>
            </div>
            {confirmRestartPrompt && (
              <div className="rounded-xl border border-[#e4b863]/40 bg-[#e4b863]/10 p-3 flex flex-col gap-2 text-xs text-amber-100">
                <div className="leading-relaxed select-text">{confirmRestartPrompt}</div>
                <div className="flex items-center justify-end gap-2">
                  <button
                    onClick={() => setConfirmRestartPrompt(null)}
                    disabled={busyExtract}
                    className="btn-glass px-3 py-1 text-xs"
                  >
                    取消
                  </button>
                  <button
                    onClick={() => handleExtractKey(true)}
                    disabled={busyExtract}
                    className="btn-glass border-[#e4b863]/60 text-[#e4b863] px-3 py-1 text-xs font-medium"
                  >
                    确认重启微信并捕获密钥
                  </button>
                </div>
              </div>
            )}
          </div>

          <div className="glass-panel p-5 flex flex-col gap-3">
            <h2 className="text-sm font-semibold text-white">{sendCardTitle}</h2>
            <input
              value={sendTarget}
              onChange={(e) => setSendTarget(e.target.value)}
              placeholder="聊天对象（如 文件传输助手）"
              className="glass-input px-3.5 py-2 text-xs"
            />
            <input
              value={sendContent}
              onChange={(e) => setSendContent(e.target.value)}
              placeholder="测试发送内容"
              className="glass-input px-3.5 py-2 text-xs"
            />
            <button onClick={handleSendTest} className="btn-glass px-4 py-2 text-xs flex items-center justify-center gap-1.5">
              <Send className="w-3.5 h-3.5" />
              发送测试消息
            </button>
          </div>

          <div className="glass-panel p-5 flex flex-col gap-2.5">
            <h2 className="text-sm font-semibold text-white">表情包关键词匹配测试</h2>
            <div className="flex gap-2">
              <input
                value={memeQuery}
                onChange={(e) => setMemeQuery(e.target.value)}
                placeholder="输入情绪关键词（如 开心 / 狗头）"
                className="glass-input flex-1 px-3.5 py-2 text-xs"
              />
              <button onClick={handleTestMeme} className="btn-glass px-3.5 py-2 text-xs flex items-center gap-1">
                <Search className="w-3.5 h-3.5" />
                匹配
              </button>
            </div>
            <div className="text-xs text-[#7c9cc4]">{memeInfo}</div>
            <div className="text-[11px] text-[#7c9cc4]/80">
              已识别情绪 ({emotions.length}): {emotions.join("、") || "无"}
            </div>
          </div>
        </div>

        <div className="glass-panel p-5 flex flex-col gap-3 min-h-0">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Terminal className="w-4 h-4 text-[#e4b863]" />
              <h2 className="text-sm font-semibold text-white">Antigravity (AGY) 独立执行测试</h2>
            </div>
            <button
              onClick={handleCopyAgy}
              disabled={!agyOutput}
              className="btn-glass px-3 py-1 text-xs flex items-center gap-1 disabled:opacity-40"
              title="复制 AGY 输出结果"
            >
              {copiedAgy ? (
                <>
                  <Check className="w-3.5 h-3.5 text-emerald-400" />
                  已复制
                </>
              ) : (
                <>
                  <Copy className="w-3.5 h-3.5" />
                  复制输出
                </>
              )}
            </button>
          </div>
          <textarea
            value={agyPrompt}
            onChange={(e) => setAgyPrompt(e.target.value)}
            rows={4}
            className="glass-input p-3 text-sm resize-none"
          />
          <button
            onClick={handleTestAgy}
            disabled={busyAgy}
            className="btn-champagne h-[38px] text-sm flex items-center justify-center gap-2"
          >
            <Sparkles className="w-4 h-4" />
            {busyAgy ? "执行中..." : "运行 AGY 测试"}
          </button>
          <pre className="flex-1 overflow-y-auto rounded-2xl bg-[#060a13]/85 border border-white/10 p-4 font-mono text-xs text-blue-100 whitespace-pre-wrap select-text cursor-text">
            {agyOutput || "输出响应结果将显示在这里..."}
          </pre>
        </div>
      </div>
    </div>
  );
}
