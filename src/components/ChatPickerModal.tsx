import { useEffect, useState } from "react";
import { Search, X, Users, User, Check } from "lucide-react";
import { api, ChatItem } from "../api";

interface Props {
  open: boolean;
  onClose: () => void;
  onConfirm: (selected: ChatItem[]) => void;
  mode?: "all" | "groups" | "contacts";
  title?: string;
  initialSelected?: string[];
  confirmLabel?: string;
}

export function ChatPickerModal({
  open,
  onClose,
  onConfirm,
  mode = "all",
  title,
  initialSelected,
  confirmLabel,
}: Props) {
  const [chats, setChats] = useState<ChatItem[]>([]);
  const [query, setQuery] = useState("");
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());

  useEffect(() => {
    if (!open) return;
    setQuery("");
    const initSet = new Set(
      (initialSelected || []).map((s) => s.trim()).filter(Boolean)
    );
    api
      .listWechatChats()
      .then((all) => {
        setChats(all);
        if (initSet.size > 0) {
          const matched = new Set<string>();
          for (const c of all) {
            if (mode === "groups" && c.type !== "group") continue;
            if (mode === "contacts" && c.type === "group") continue;
            if (initSet.has(c.id) || (c.name && initSet.has(c.name))) {
              matched.add(c.id);
            }
          }
          setSelectedIds(matched);
        } else {
          setSelectedIds(new Set());
        }
      })
      .catch(() => {
        setChats([]);
        setSelectedIds(new Set());
      });
  }, [open, mode, initialSelected]);

  if (!open) return null;

  const scopedChats = chats.filter((c) => {
    if (mode === "groups") return c.type === "group";
    if (mode === "contacts") return c.type !== "group";
    return true;
  });

  const filtered = scopedChats.filter((c) => {
    const q = query.trim().toLowerCase();
    if (!q) return true;
    return (
      c.name.toLowerCase().includes(q) ||
      c.id.toLowerCase().includes(q) ||
      c.nickname.toLowerCase().includes(q) ||
      c.remark.toLowerCase().includes(q)
    );
  });

  const toggle = (id: string) => {
    const next = new Set(selectedIds);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setSelectedIds(next);
  };

  const defaultTitle =
    mode === "groups"
      ? "选择群聊识别白名单"
      : mode === "contacts"
      ? "从本地微信库选取联系人"
      : "从本地微信库选取好友或群聊";

  const emptyHint =
    mode === "groups"
      ? "未发现群聊（请先确认微信已连接、导入密钥，或在微信中打开过目标群聊）"
      : "未发现可选会话（请先确认微信已连接并导入密钥）";

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-6">
      <div className="glass-panel w-full max-w-xl p-6 flex flex-col gap-4 max-h-[80vh]">
        <div className="flex items-center justify-between">
          <div>
            <div className="text-[11px] uppercase tracking-[0.14em] text-[#7c9cc4]">
              {mode === "groups" ? "GROUP WHITELIST PICKER" : "WECHAT CHATS"}
            </div>
            <h3 className="text-lg font-semibold text-white">{title || defaultTitle}</h3>
            {scopedChats.length > 0 && (
              <div className="text-xs text-[#7c9cc4] mt-0.5">
                {mode === "groups"
                  ? `共发现 ${scopedChats.length} 个群聊（含通讯录与最近会话，按近期活跃排序）`
                  : `共发现 ${scopedChats.length} 个会话`}
              </div>
            )}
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
            placeholder={
              mode === "groups"
                ? "搜索群名称 / 备注 / chatroom ID..."
                : "搜索昵称 / 备注 / 群名 / wxid..."
            }
            className="glass-input w-full pl-10 pr-4 py-2 text-sm"
          />
        </div>

        <div className="flex-1 overflow-y-auto space-y-1.5 min-h-[220px] pr-1">
          {filtered.length === 0 ? (
            <div className="text-center text-sm text-[#7c9cc4] py-12">{emptyHint}</div>
          ) : (
            filtered.map((c) => {
              const checked = selectedIds.has(c.id);
              const showSubId = c.name !== c.id;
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
                    <div className="text-sm font-medium text-white truncate">
                      {c.name}
                      {c.type === "group" && c.name === c.id && (
                        <span className="ml-2 text-[11px] font-normal text-[#7c9cc4]">
                          未保存至通讯录
                        </span>
                      )}
                    </div>
                    <div className="text-xs text-[#7c9cc4] font-mono truncate">
                      {showSubId ? c.id : "chatroom"}
                    </div>
                  </div>
                  {checked && (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] bg-[#e4b863]/20 text-[#e4b863] border border-[#e4b863]/40 shrink-0">
                      <Check className="w-3 h-3" />
                      已选
                    </span>
                  )}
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
              onConfirm(scopedChats.filter((c) => selectedIds.has(c.id)));
              onClose();
            }}
            className="btn-champagne px-5 py-2 text-sm"
          >
            {confirmLabel || "确认选择"} ({selectedIds.size})
          </button>
        </div>
      </div>
    </div>
  );
}
