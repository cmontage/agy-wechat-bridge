import { useEffect, useState } from "react";
import { Plus, Trash2, RefreshCw } from "lucide-react";
import { api, MemoryEntry, TodoEntry, UserProfile } from "../api";

export function CognitiveView() {
  const [tab, setTab] = useState<"memories" | "profiles" | "todos">("memories");
  const [memories, setMemories] = useState<MemoryEntry[]>([]);
  const [profiles, setProfiles] = useState<UserProfile[]>([]);
  const [todos, setTodos] = useState<TodoEntry[]>([]);

  const [newChatId, setNewChatId] = useState("");
  const [newText, setNewText] = useState("");
  const [newExtra, setNewExtra] = useState("general");

  const reloadAll = async () => {
    const [m, p, t] = await Promise.all([
      api.listMemories(),
      api.listProfiles(),
      api.listTodos(),
    ]);
    setMemories(m);
    setProfiles(p);
    setTodos(t);
  };

  useEffect(() => {
    reloadAll();
  }, []);

  const handleQuickAdd = async () => {
    if (!newChatId.trim() || !newText.trim()) return;
    if (tab === "memories") {
      await api.saveMemory(null, newChatId.trim(), newText.trim(), newExtra.trim() || "general", 3);
    } else if (tab === "profiles") {
      const tags = newText
        .split(/[,，、\n]/)
        .map((s) => s.trim())
        .filter(Boolean);
      await api.saveProfile(newChatId.trim(), newExtra.trim(), tags);
    } else {
      await api.saveTodo(null, newChatId.trim(), newText.trim(), "pending");
    }
    setNewText("");
    reloadAll();
  };

  return (
    <div className="flex flex-col gap-5 h-full view-fade-enter">
      <div className="flex items-start justify-between">
        <div>
          <div className="text-[12px] uppercase tracking-[0.14em] text-[#7c9cc4] font-medium">
            COGNITIVE MEMORY
          </div>
          <h1 className="text-2xl font-semibold text-white mt-0.5">认知记忆、画像与待办</h1>
          <p className="text-sm text-[#7c9cc4] mt-1">
            管理 cognitive.db 中沉淀的长期事实、交谈对象画像标签与群聊 TODO 任务
          </p>
        </div>
        <button onClick={reloadAll} className="btn-glass px-4 h-[38px] text-sm flex items-center gap-2">
          <RefreshCw className="w-4 h-4" />
          刷新
        </button>
      </div>

      <div className="flex gap-2">
        {(
          [
            ["memories", `长期记忆 (${memories.length})`],
            ["profiles", `用户画像 (${profiles.length})`],
            ["todos", `任务待办 (${todos.length})`],
          ] as const
        ).map(([k, label]) => (
          <button
            key={k}
            onClick={() => setTab(k)}
            className={`px-4 py-2 text-sm rounded-2xl border transition ${
              tab === k
                ? "bg-[#e4b863]/15 border-[#e4b863]/50 text-[#e4b863] font-medium"
                : "bg-white/[0.04] border-white/10 text-[#7c9cc4] hover:text-white"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="glass-panel p-4 flex flex-wrap gap-2.5 items-center">
        <input
          value={newChatId}
          onChange={(e) => setNewChatId(e.target.value)}
          placeholder={tab === "profiles" ? "用户 wxid" : "会话 ID (如 xx@chatroom)"}
          className="glass-input px-3.5 py-2 text-sm w-48"
        />
        <input
          value={newExtra}
          onChange={(e) => setNewExtra(e.target.value)}
          placeholder={tab === "profiles" ? "昵称" : "分类 (如 约定/事实)"}
          className="glass-input px-3.5 py-2 text-sm w-40"
        />
        <input
          value={newText}
          onChange={(e) => setNewText(e.target.value)}
          placeholder={tab === "profiles" ? "特征标签（逗号分隔）" : "内容..."}
          className="glass-input px-3.5 py-2 text-sm flex-1 min-w-[200px]"
        />
        <button onClick={handleQuickAdd} className="btn-champagne px-4 h-[38px] text-sm flex items-center gap-1.5">
          <Plus className="w-4 h-4" />
          新增条目
        </button>
      </div>

      <div className="glass-panel p-4 flex-1 overflow-y-auto space-y-2">
        {tab === "memories" &&
          memories.map((m) => (
            <div
              key={m.id}
              className="rounded-xl bg-[#060a13]/60 border border-white/10 px-4 py-3 flex items-center justify-between gap-4"
            >
              <div className="min-w-0">
                <div className="text-xs text-[#7c9cc4] mb-0.5">
                  [{m.category}] · {m.chat_id} · 重要度 {m.importance}
                </div>
                <div className="text-sm text-white break-words">{m.content}</div>
              </div>
              <button
                onClick={() => api.deleteMemory(m.id).then(reloadAll)}
                className="btn-glass p-2 text-rose-300 shrink-0"
              >
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
          ))}

        {tab === "profiles" &&
          profiles.map((p) => (
            <div
              key={p.user_id}
              className="rounded-xl bg-[#060a13]/60 border border-white/10 px-4 py-3 flex items-center justify-between gap-4"
            >
              <div className="min-w-0">
                <div className="text-sm font-medium text-white">
                  {p.nickname || p.user_id}{" "}
                  <span className="text-xs text-[#7c9cc4]">({p.user_id})</span>
                </div>
                <div className="text-xs text-[#e4b863] mt-1">{p.tags.join(" · ")}</div>
              </div>
              <button
                onClick={() => api.deleteProfile(p.user_id).then(reloadAll)}
                className="btn-glass p-2 text-rose-300 shrink-0"
              >
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
          ))}

        {tab === "todos" &&
          todos.map((t) => (
            <div
              key={t.id}
              className="rounded-xl bg-[#060a13]/60 border border-white/10 px-4 py-3 flex items-center justify-between gap-4"
            >
              <div className="min-w-0">
                <div className="text-xs text-[#7c9cc4] mb-0.5">{t.chat_id}</div>
                <div className="text-sm text-white flex items-center gap-2">
                  <button
                    onClick={() =>
                      api
                        .saveTodo(
                          t.id,
                          t.chat_id,
                          t.task_text,
                          t.status === "completed" ? "pending" : "completed"
                        )
                        .then(reloadAll)
                    }
                    className={`px-2 py-0.5 rounded text-xs border ${
                      t.status === "completed"
                        ? "border-emerald-400/50 text-emerald-300"
                        : "border-[#e4b863]/50 text-[#e4b863]"
                    }`}
                  >
                    {t.status === "completed" ? "已完成" : "待办"}
                  </button>
                  <span className={t.status === "completed" ? "line-through text-[#7c9cc4]" : ""}>
                    {t.task_text}
                  </span>
                </div>
              </div>
              <button
                onClick={() => api.deleteTodo(t.id).then(reloadAll)}
                className="btn-glass p-2 text-rose-300 shrink-0"
              >
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
          ))}
      </div>
    </div>
  );
}
