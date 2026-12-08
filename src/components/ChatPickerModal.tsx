import { useEffect, useState } from "react";
import { Search, X, Users, User } from "lucide-react";
import { api, ChatItem } from "../api";

interface Props {
  open: boolean;
  onClose: () => void;
  onConfirm: (selected: ChatItem[]) => void;
}

export function ChatPickerModal({ open, onClose, onConfirm }: Props) {
  const [chats, setChats] = useState<ChatItem[]>([]);
  const [query, setQuery] = useState("");
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());

  useEffect(() => {
    if (!open) return;
    api.listWechatChats().then(setChats).catch(() => setChats([]));
    setSelectedIds(new Set());
    setQuery("");
  }, [open]);

  if (!open) return null;

  const filtered = chats.filter((c) => {
    const q = query.trim().toLowerCase();
    if (!q) return true;
    return (
      c.name.toLowerCase().includes(q) ||
      c.id.toLowerCase().includes(q) ||
      c.nickname.toLowerCase().includes(q)
    );
  });

  const toggle = (id: string) => {
    const next = new Set(selectedIds);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setSelectedIds(next);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-6">
      <div className="glass-panel w-full max-w-xl p-6 flex flex-col gap-4 max-h-[80vh]">
        <div className="flex items-center justify-between">
          <div>
            <div className="text-[11px] uppercase tracking-[0.14em] text-[#7c9cc4]">WECHAT CHATS</div>
            <h3 className="text-lg font-semibold text-white">从本地微信库选取好友或群聊</h3>
          </div>
          <button onClick={onClose} className="btn-glass p-2">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="relative">
          <Search className="w-4 h-4 text-[#7c9cc4] absolute left-3.5 top-3" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索昵称 / 备注 / 群名 / wxid..."
            className="glass-input w-full pl-10 pr-4 py-2 text-sm"
          />
        </div>

        <div className="flex-1 overflow-y-auto space-y-1.5 min-h-[220px] pr-1">
          {filtered.length === 0 ? (
            <div className="text-center text-sm text-[#7c9cc4] py-12">
              未发现可选会话（请先确认微信已连接并导入密钥）
            </div>
          ) : (
            filtered.map((c) => {
              const checked = selectedIds.has(c.id);
              return (
                <button
                  key={c.id}
                  onClick={() => toggle(c.id)}
                  className={`w-full text-left px-3.5 py-2.5 rounded-xl border transition flex items-center gap-3 ${
                    checked
                      ? "bg-[#e4b863]/15 border-[#e4b863]/50"
                      : "bg-white/[0.03] border-white/10 hover:bg-white/[0.07]"
                  }`}
                >
                  {c.type === "group" ? (
                    <Users className="w-4 h-4 text-[#e4b863] shrink-0" />
                  ) : (
                    <User className="w-4 h-4 text-[#7c9cc4] shrink-0" />
                  )}
                  <div className="flex-1 min-w-0">
                    <div className="text-sm font-medium text-white truncate">{c.name}</div>
                    <div className="text-xs text-[#7c9cc4] truncate">{c.id}</div>
                  </div>
                </button>
              );
            })
          )}
        </div>

        <div className="flex justify-end gap-2.5 pt-2 border-t border-white/10">
          <button onClick={onClose} className="btn-glass px-4 py-2 text-sm">
            取消
          </button>
          <button
            onClick={() => {
              onConfirm(chats.filter((c) => selectedIds.has(c.id)));
              onClose();
            }}
            className="btn-champagne px-5 py-2 text-sm"
          >
            添加选中项 ({selectedIds.size})
          </button>
        </div>
      </div>
    </div>
  );
}
