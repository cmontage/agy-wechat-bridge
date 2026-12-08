import { useState } from "react";
import { Play, Square, Activity, MessageSquare, CheckCircle2, ShieldAlert, Copy, Check } from "lucide-react";
import { api, BridgeStatus, MessageLogItem, copyTextSafe } from "../api";

interface Props {
  status: BridgeStatus;
  logs: string[];
  messages: MessageLogItem[];
  onRefresh: () => void;
}

export function DashboardView({ status, logs, messages, onRefresh }: Props) {
  const [copiedLogs, setCopiedLogs] = useState(false);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");

  const handleCopyLogs = async () => {
    const ok = await copyTextSafe(logs.join("\n"));
    if (ok) {
      setCopiedLogs(true);
      setTimeout(() => setCopiedLogs(false), 1800);
    }
  };
  const toggleBridge = async () => {
    if (busy) return;
    setBusy(true);
    setActionError("");
    try {
      if (status.is_running) {
        await api.stopBridge();
      } else {
        const res = await api.startBridge();
        if (!res.ok) {
          setActionError(`无法启动桥接服务：${res.message}`);
        }
      }
      onRefresh();
    } catch (err) {
      setActionError(`操作失败：${String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const toggleDryRun = async () => {
    try {
      await api.setConfigValue("general", "dry_run", !status.dry_run);
      onRefresh();
    } catch (err) {
      setActionError(`切换模式失败：${String(err)}`);
    }
  };

  const tiles = [
    { label: "RECEIVED", value: status.stats.received_count, icon: MessageSquare, accent: false },
    { label: "PROCESSED", value: status.stats.processed_count, icon: Activity, accent: false },
    { label: "REPLIED", value: status.stats.replied_count, icon: CheckCircle2, accent: true },
    { label: "IGNORED", value: status.stats.ignored_count, icon: ShieldAlert, accent: false },
  ];

  return (
    <div className="flex flex-col gap-5 h-full view-fade-enter">
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="text-[12px] uppercase tracking-[0.14em] text-[#7c9cc4] font-medium">
            OVERVIEW & LIVE TELEMETRY
          </div>
          <h1 className="text-2xl font-semibold text-white mt-0.5">运行仪表盘</h1>
          <p className="text-sm text-[#7c9cc4] mt-1">
            {status.wechat_connected
              ? `微信已连接 · ${status.my_nickname || status.my_wxid}`
              : "等待连接本地微信 4.x SQLCipher 数据库"}
          </p>
        </div>

        <div className="flex items-center gap-3 shrink-0">
          <button
            onClick={toggleDryRun}
            className={`btn-glass px-4 h-[38px] text-sm font-medium flex items-center gap-2 ${
              status.dry_run ? "border-[#e4b863]/45 text-[#e4b863]" : "text-[#7c9cc4]"
            }`}
          >
            <span
              className={`w-2 h-2 rounded-full ${
                status.dry_run ? "bg-[#e4b863]" : "bg-emerald-400"
              }`}
            />
            {status.dry_run ? "试运行模式 (不真发)" : "实盘自动回复中"}
          </button>

          <button
            onClick={toggleBridge}
            disabled={busy}
            className="btn-champagne px-5 h-[38px] text-sm flex items-center gap-2 disabled:opacity-60 disabled:cursor-wait"
          >
            {status.is_running ? (
              <>
                <Square className="w-4 h-4 fill-current" />
                {busy ? "停止中..." : "停止桥接服务"}
              </>
            ) : (
              <>
                <Play className="w-4 h-4 fill-current" />
                {busy ? "启动中..." : "启动桥接服务"}
              </>
            )}
          </button>
        </div>
      </div>

      {actionError && (
        <div className="glass-panel px-4 py-2.5 border border-rose-400/40 bg-rose-500/10 flex items-center justify-between gap-3 text-xs text-rose-200 select-text">
          <span className="break-all">{actionError}</span>
          <button
            onClick={() => setActionError("")}
            className="btn-glass px-2.5 py-1 text-[11px] shrink-0"
          >
            关闭
          </button>
        </div>
      )}

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        {tiles.map((t) => {
          const Icon = t.icon;
          return (
            <div key={t.label} className="glass-tile px-5 py-4 flex flex-col gap-1">
              <div className="flex items-center justify-between">
                <span className="text-[11px] uppercase tracking-[0.14em] text-[#7c9cc4] font-medium">
                  {t.label}
                </span>
                <Icon className={`w-4 h-4 ${t.accent ? "text-[#e4b863]" : "text-[#7c9cc4]"}`} />
              </div>
              <div
                className={`text-3xl font-semibold tabular-nums ${
                  t.accent ? "text-[#e4b863]" : "text-white"
                }`}
              >
                {t.value}
              </div>
            </div>
          );
        })}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 flex-1 min-h-0">
        <div className="glass-panel p-5 flex flex-col min-h-0">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-semibold text-white">最近消息流</h2>
            <span className="text-xs text-[#7c9cc4]">{messages.length} 条</span>
          </div>
          <div className="flex-1 overflow-y-auto space-y-2 pr-1 select-text cursor-text">
            {messages.length === 0 ? (
              <div className="text-sm text-[#7c9cc4] py-8 text-center">暂无收发记录</div>
            ) : (
              messages
                .slice()
                .reverse()
                .map((m, idx) => (
                  <div
                    key={idx}
                    className="rounded-xl bg-[#060a13]/65 border border-white/10 px-3.5 py-2.5 text-xs"
                  >
                    <div className="flex items-center justify-between text-[#7c9cc4] mb-1">
                      <span className="font-medium text-white/90">
                        {m.direction === "out" ? "📤 " : "📥 "}
                        {m.chat} · {m.sender}
                      </span>
                      <span>{m.time}</span>
                    </div>
                    <div className="text-slate-200 break-words">{m.content}</div>
                  </div>
                ))
            )}
          </div>
        </div>

        <div className="glass-panel p-5 flex flex-col min-h-0">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-semibold text-white">实时诊断日志</h2>
            <div className="flex items-center gap-2">
              <span className="text-xs text-[#7c9cc4]">bridge.log</span>
              <button
                onClick={handleCopyLogs}
                disabled={logs.length === 0}
                className="btn-glass px-2.5 py-1 text-[11px] flex items-center gap-1 disabled:opacity-40"
                title="复制全部诊断日志"
              >
                {copiedLogs ? (
                  <>
                    <Check className="w-3 h-3 text-emerald-400" />
                    已复制
                  </>
                ) : (
                  <>
                    <Copy className="w-3 h-3" />
                    复制日志
                  </>
                )}
              </button>
            </div>
          </div>
          <div className="flex-1 overflow-y-auto rounded-2xl bg-[#060a13]/85 border border-white/10 p-3.5 font-mono text-xs text-blue-100/90 space-y-1 select-text cursor-text">
            {logs.length === 0 ? (
              <div className="text-[#7c9cc4]">等待日志输出...</div>
            ) : (
              logs.map((ln, idx) => (
                <div key={idx} className="whitespace-pre-wrap break-all leading-relaxed">
                  {ln}
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
