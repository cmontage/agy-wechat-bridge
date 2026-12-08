import { useEffect, useState } from "react";
import { listen } from "@tauri-apps/api/event";
import {
  Activity,
  Bot,
  Brain,
  ShieldCheck,
  Link2,
  Stethoscope,
  Sparkles,
} from "lucide-react";
import { api, BridgeStatus, MessageLogItem } from "./api";
import { DashboardView } from "./views/DashboardView";
import { PersonaView } from "./views/PersonaView";
import { CognitiveView } from "./views/CognitiveView";
import { RulesView } from "./views/RulesView";
import { SessionView } from "./views/SessionView";
import { DiagnosticView } from "./views/DiagnosticView";

type NavKey = "dashboard" | "persona" | "cognitive" | "rules" | "sessions" | "diagnostics";

const NAV_ITEMS: { key: NavKey; label: string; icon: typeof Activity }[] = [
  { key: "dashboard", label: "运行仪表盘", icon: Activity },
  { key: "persona", label: "聊天人设", icon: Bot },
  { key: "cognitive", label: "认知记忆", icon: Brain },
  { key: "rules", label: "回复规则", icon: ShieldCheck },
  { key: "sessions", label: "会话绑定", icon: Link2 },
  { key: "diagnostics", label: "系统诊断", icon: Stethoscope },
];

const INITIAL_STATUS: BridgeStatus = {
  is_running: false,
  wechat_connected: false,
  wechat_listening: false,
  my_wxid: "",
  my_nickname: "",
  dry_run: true,
  stats: {
    received_count: 0,
    processed_count: 0,
    replied_count: 0,
    ignored_count: 0,
    start_time: 0,
  },
};

export function App() {
  const [activeNav, setActiveNav] = useState<NavKey>("dashboard");
  const [status, setStatus] = useState<BridgeStatus>(INITIAL_STATUS);
  const [logs, setLogs] = useState<string[]>([]);
  const [messages, setMessages] = useState<MessageLogItem[]>([]);
  const [botName, setBotName] = useState("");
  const [osTag, setOsTag] = useState("Tauri v2 · Rust");

  const refreshStatus = async () => {
    try {
      const [st, cfg] = await Promise.all([api.getBridgeStatus(), api.getConfig()]);
      setStatus(st);
      setBotName((cfg.persona?.bot_name || "").trim());
    } catch {
      // ignore initial race
    }
  };

  useEffect(() => {
    refreshStatus();
    api.getLogs().then(setLogs).catch(() => {});
    api.getMessagesHistory().then(setMessages).catch(() => {});
    api
      .getPlatformInfo()
      .then((p) => setOsTag(`${p.os_name.toUpperCase()} · ${p.arch}`))
      .catch(() => {});

    const unLog = listen<string>("bridge-log", (e) => {
      setLogs((prev) => [...prev.slice(-399), e.payload]);
    });
    const unStatus = listen<BridgeStatus>("bridge-status", (e) => {
      setStatus(e.payload);
    });
    const unMsg = listen<MessageLogItem>("bridge-message", (e) => {
      setMessages((prev) => [...prev.slice(-199), e.payload]);
    });

    return () => {
      unLog.then((f) => f());
      unStatus.then((f) => f());
      unMsg.then((f) => f());
    };
  }, []);

  return (
    <div className="h-screen w-screen night-optical-backdrop flex overflow-hidden select-none">
      {/* Left Translucent Glass Sidebar */}
      <aside className="w-[228px] shrink-0 bg-white/[0.04] border-r border-white/10 flex flex-col px-3.5 py-5 gap-3">
        <div className="flex items-center gap-2.5 px-1">
          <div className="w-9 h-9 rounded-xl bg-[#e4b863]/15 border border-[#e4b863]/40 flex items-center justify-center text-[#e4b863]">
            <Sparkles className="w-4 h-4" />
          </div>
          <div>
            <div className="text-[15px] font-semibold text-white leading-tight">AGY 微信桥接</div>
            <div className="text-[10px] font-medium text-[#7c9cc4] tracking-[0.12em]">
              TAURI · RUST V2.1
            </div>
          </div>
        </div>

        <div
          className={`text-center text-xs font-medium px-3 py-1.5 rounded-2xl border ${
            botName
              ? "text-[#e4b863] bg-[#e4b863]/10 border-[#e4b863]/35"
              : "text-[#7c9cc4] bg-white/[0.05] border-white/10"
          }`}
        >
          {botName ? `当前身份 · ${botName}` : "当前身份 · 跟随人设"}
        </div>

        <nav className="flex-1 flex flex-col gap-1 mt-1">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = activeNav === item.key;
            return (
              <button
                key={item.key}
                onClick={() => setActiveNav(item.key)}
                className={`h-[42px] px-3.5 rounded-2xl flex items-center gap-3 text-sm font-medium border transition ${
                  active
                    ? "bg-white/[0.11] text-white border-[#e4b863]/45 shadow-[0_4px_16px_rgba(0,0,0,0.25)]"
                    : "bg-transparent text-[#7c9cc4] border-transparent hover:bg-white/[0.06] hover:text-white"
                }`}
              >
                <Icon className={`w-4 h-4 ${active ? "text-[#e4b863]" : ""}`} />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="text-center text-[11px] text-[#7c9cc4] py-1.5 px-3 rounded-xl bg-white/[0.04] border border-white/10">
          {osTag}
        </div>
      </aside>

      {/* Main Content */}
      <main className="flex-1 min-w-0 p-7 overflow-hidden">
        {activeNav === "dashboard" && (
          <DashboardView
            status={status}
            logs={logs}
            messages={messages}
            onRefresh={refreshStatus}
          />
        )}
        {activeNav === "persona" && <PersonaView onSaved={refreshStatus} />}
        {activeNav === "cognitive" && <CognitiveView />}
        {activeNav === "rules" && <RulesView />}
        {activeNav === "sessions" && <SessionView />}
        {activeNav === "diagnostics" && <DiagnosticView />}
      </main>
    </div>
  );
}

export default App;
