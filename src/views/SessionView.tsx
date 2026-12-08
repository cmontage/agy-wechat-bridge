import { useEffect, useState } from "react";
import { RefreshCw, RotateCcw, Trash2, Link2 } from "lucide-react";
import { api, SessionEntry } from "../api";

export function SessionView() {
  const [sessions, setSessions] = useState<SessionEntry[]>([]);

  const reload = async () => {
    setSessions(await api.getSessions());
  };

  useEffect(() => {
    reload();
  }, []);

  const handleBind = async (s: SessionEntry) => {
    const cid = window.prompt(`为 [${s.chat_name}] 绑定 AGY Conversation ID:`, s.conversation_id);
    if (cid !== null) {
      await api.bindSession(s.chat_id, cid.trim());
      reload();
    }
  };

  return (
    <div className="flex flex-col gap-5 h-full view-fade-enter">
      <div className="flex items-start justify-between">
        <div>
          <div className="text-[12px] uppercase tracking-[0.14em] text-[#7c9cc4] font-medium">
            SESSION BINDINGS
          </div>
          <h1 className="text-2xl font-semibold text-white mt-0.5">会话绑定管理</h1>
          <p className="text-sm text-[#7c9cc4] mt-1">
            查看每个好友/群聊绑定的独立 Antigravity 会话 ID，支持重置或手动换绑
          </p>
        </div>
        <button onClick={reload} className="btn-champagne px-5 h-[38px] text-sm flex items-center gap-2">
          <RefreshCw className="w-4 h-4" />
          刷新列表
        </button>
      </div>

      <div className="glass-panel p-4 flex-1 overflow-y-auto">
        {sessions.length === 0 ? (
          <div className="text-center text-sm text-[#7c9cc4] py-16">暂无会话记录</div>
        ) : (
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="text-xs uppercase text-[#7c9cc4] border-b border-white/10">
                <th className="py-2.5 px-3">聊天对象</th>
                <th className="py-2.5 px-3">类型</th>
                <th className="py-2.5 px-3">Conversation ID</th>
                <th className="py-2.5 px-3">消息数</th>
                <th className="py-2.5 px-3 text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5">
              {sessions.map((s) => (
                <tr key={s.chat_id} className="hover:bg-white/[0.03]">
                  <td className="py-3 px-3">
                    <div className="font-medium text-white">{s.chat_name}</div>
                    <div className="text-xs text-[#7c9cc4] font-mono">{s.chat_id}</div>
                  </td>
                  <td className="py-3 px-3 text-xs text-[#7c9cc4]">
                    {s.chat_type === "group" ? "群聊" : "私聊"}
                  </td>
                  <td className="py-3 px-3 font-mono text-xs text-slate-300">
                    {s.conversation_id || <span className="text-[#7c9cc4]">未绑定 (新对话)</span>}
                  </td>
                  <td className="py-3 px-3 tabular-nums text-xs">{s.message_count}</td>
                  <td className="py-3 px-3 text-right space-x-2">
                    <button onClick={() => handleBind(s)} className="btn-glass px-2.5 py-1 text-xs inline-flex items-center gap-1">
                      <Link2 className="w-3.5 h-3.5" />
                      换绑
                    </button>
                    <button
                      onClick={() => api.resetSession(s.chat_id).then(reload)}
                      className="btn-glass px-2.5 py-1 text-xs inline-flex items-center gap-1"
                    >
                      <RotateCcw className="w-3.5 h-3.5" />
                      重置
                    </button>
                    <button
                      onClick={() => api.deleteSession(s.chat_id).then(reload)}
                      className="btn-glass px-2.5 py-1 text-xs text-rose-300 inline-flex items-center gap-1"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
