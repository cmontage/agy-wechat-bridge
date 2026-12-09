import { useEffect, useMemo, useState } from "react";
import { Save, UserPlus, Users, X, ChevronDown, ChevronRight } from "lucide-react";
import { api, ChatItem } from "../api";
import { ChatPickerModal } from "../components/ChatPickerModal";

export function RulesView() {
  const [masters, setMasters] = useState("");
  const [whitelist, setWhitelist] = useState("");
  const [blocklist, setBlocklist] = useState("");
  const [strangerOnly, setStrangerOnly] = useState(true);

  const [aliases, setAliases] = useState("");
  const [activeGroups, setActiveGroups] = useState("");
  const [showManualGroups, setShowManualGroups] = useState(false);
  const [knownChats, setKnownChats] = useState<ChatItem[]>([]);
  const [ctxCount, setCtxCount] = useState(6);
  const [replyInterval, setReplyInterval] = useState(30);
  const [maxPerHour, setMaxPerHour] = useState(6);
  const [diaryEnabled, setDiaryEnabled] = useState(true);
  const [diaryDir, setDiaryDir] = useState("");
  const [defaultDiaryDir, setDefaultDiaryDir] = useState("");

  const [memeEnabled, setMemeEnabled] = useState(true);
  const [memeProb, setMemeProb] = useState(35);
  const [repeatEnabled, setRepeatEnabled] = useState(true);
  const [repeatMode, setRepeatMode] = useState("random");
  const [proactiveEnabled, setProactiveEnabled] = useState(false);
  const [proactiveIntervalMin, setProactiveIntervalMin] = useState(30);

  const [pickerTarget, setPickerTarget] = useState<null | "masters" | "whitelist" | "groups">(null);
  const [toast, setToast] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    Promise.all([api.getConfig(), api.getRuntimePathsInfo()]).then(([cfg, paths]) => {
      setDefaultDiaryDir(paths.diary_dir);
      const p = cfg.permissions || {};
      setMasters((p.masters || []).join("\n"));
      setWhitelist((p.inbound_whitelist || []).join("\n"));
      setBlocklist((p.blocklist || []).join("\n"));
      setStrangerOnly(p.stranger_chat_only ?? true);

      const g = cfg.group_chat || {};
      setAliases((g.aliases || []).join("、"));
      setActiveGroups((g.active_groups || []).join("\n"));
      setCtxCount(g.context_history_count ?? 6);
      setReplyInterval(g.reply_interval_seconds ?? 30);
      setMaxPerHour(g.max_replies_per_hour ?? 6);
      setDiaryEnabled(g.diary_enabled ?? true);
      setDiaryDir(g.diary_dir || "");

      const rb = g.repeat_buster || {};
      setRepeatEnabled(rb.enabled ?? true);
      setRepeatMode(rb.mode || "random");

      const pc = g.proactive_chat || {};
      setProactiveEnabled(pc.enabled ?? false);
      setProactiveIntervalMin(pc.interval_minutes ?? 30);

      const m = cfg.memes || {};
      setMemeEnabled(m.enabled ?? true);
      setMemeProb(m.send_probability ?? 35);
    });
    api.listWechatChats().then(setKnownChats).catch(() => {});
  }, []);

  const splitLines = (s: string) =>
    s
      .split(/[\n,，]+/)
      .map((x) => x.trim())
      .filter(Boolean);

  const knownGroupsMap = useMemo(() => {
    const map = new Map<string, ChatItem>();
    for (const c of knownChats) {
      if (c.type === "group") {
        map.set(c.id, c);
      }
    }
    return map;
  }, [knownChats]);

  const activeGroupEntries = useMemo(() => splitLines(activeGroups), [activeGroups]);

  const removeGroupEntry = (target: string) => {
    setActiveGroups((prev) =>
      splitLines(prev)
        .filter((x) => x !== target)
        .join("\n")
    );
  };

  const handleSave = async () => {
    if (saving) return;
    setSaving(true);
    setErrorMsg("");
    setToast("");
    try {
      const cfg = await api.getConfig();
      const curGroup = cfg.group_chat || {};
      const curRb = curGroup.repeat_buster || {};

      await api.updateConfigSection("permissions", {
        masters: splitLines(masters),
        inbound_whitelist: splitLines(whitelist),
        blocklist: splitLines(blocklist),
        stranger_chat_only: strangerOnly,
      });
      await api.updateConfigSection("group_chat", {
        ...curGroup,
        aliases: aliases
          .split(/[、,，\n]+/)
          .map((x) => x.trim())
          .filter(Boolean),
        active_groups: splitLines(activeGroups),
        context_history_count: Number(ctxCount) || 6,
        reply_interval_seconds: Number(replyInterval) || 30,
        max_replies_per_hour: Number(maxPerHour) || 6,
        diary_enabled: diaryEnabled,
        diary_dir: diaryDir.trim(),
        proactive_chat: {
          ...(curGroup.proactive_chat || {}),
          enabled: proactiveEnabled,
          interval_minutes: Math.max(1, Number(proactiveIntervalMin) || 30),
        },
        repeat_buster: {
          ...curRb,
          enabled: repeatEnabled,
          mode: repeatMode,
        },
      });
      await api.updateConfigSection("memes", {
        ...(cfg.memes || {}),
        enabled: memeEnabled,
        send_probability: Number(memeProb) || 0,
      });
      setToast("全部规则已保存");
      setTimeout(() => setToast(""), 2500);
    } catch (err) {
      setErrorMsg(`保存失败: ${String(err)}`);
    } finally {
      setSaving(false);
    }
  };

  const appendPicked = (items: ChatItem[]) => {
    if (pickerTarget === "groups") {
      // Refresh known group metadata if listWechatChats was fetched inside the modal
      setKnownChats((prev) => {
        const byId = new Map(prev.map((c) => [c.id, c]));
        for (const item of items) byId.set(item.id, item);
        return Array.from(byId.values());
      });
      const pickedIds = items.map((i) => i.id);
      const knownIdOrName = new Set<string>();
      for (const c of knownChats) {
        if (c.type === "group") {
          knownIdOrName.add(c.id);
          if (c.name) knownIdOrName.add(c.name);
        }
      }
      for (const item of items) {
        knownIdOrName.add(item.id);
        if (item.name) knownIdOrName.add(item.name);
      }
      // Preserve any custom manual entries not in knownChats while replacing known picker selections
      const manualCustom = splitLines(activeGroups).filter((entry) => !knownIdOrName.has(entry));
      setActiveGroups(Array.from(new Set([...pickedIds, ...manualCustom])).join("\n"));
      return;
    }
    const ids = items.map((i) => i.id);
    if (pickerTarget === "masters") {
      setMasters((prev) => Array.from(new Set([...splitLines(prev), ...ids])).join("\n"));
    } else if (pickerTarget === "whitelist") {
      setWhitelist((prev) => Array.from(new Set([...splitLines(prev), ...ids])).join("\n"));
    }
  };

  return (
    <div className="flex flex-col gap-5 h-full view-fade-enter">
      <div className="flex items-start justify-between">
        <div>
          <div className="text-[12px] uppercase tracking-[0.14em] text-[#7c9cc4] font-medium">
            RULES & GUARDRAILS
          </div>
          <h1 className="text-2xl font-semibold text-white mt-0.5">回复规则、权限与群聊归档</h1>
          <p className="text-sm text-[#7c9cc4] mt-1">
            配置主人特权、白名单/黑名单、群聊唤醒防刷屏与每日 Markdown 日记保存目录
          </p>
        </div>
        <div className="flex items-center gap-3">
          {errorMsg && <span className="text-xs text-rose-400">{errorMsg}</span>}
          {toast && <span className="text-xs text-[#e4b863]">{toast}</span>}
          <button
            onClick={handleSave}
            disabled={saving}
            className="btn-champagne px-5 h-[38px] text-sm flex items-center gap-2 disabled:opacity-60 disabled:cursor-wait"
          >
            <Save className="w-4 h-4" />
            {saving ? "保存中..." : "保存全部规则"}
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 flex-1 overflow-y-auto pr-1">
        <div className="glass-panel p-5 flex flex-col gap-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">权限与安全围栏</h2>
            <button onClick={() => setPickerTarget("masters")} className="btn-glass px-3 py-1.5 text-xs flex items-center gap-1.5">
              <UserPlus className="w-3.5 h-3.5" />
              从微信选取主人
            </button>
          </div>
          <label className="text-xs text-[#7c9cc4]">主人名单（wxid 或昵称，每行一个）</label>
          <textarea
            value={masters}
            onChange={(e) => setMasters(e.target.value)}
            rows={3}
            className="glass-input p-3 text-xs font-mono"
          />
          <div className="flex items-center justify-between">
            <label className="text-xs text-[#7c9cc4]">
              私聊入站白名单（留空不限制私聊；群聊由右侧白名单独立管控）
            </label>
            <button onClick={() => setPickerTarget("whitelist")} className="btn-glass px-2.5 py-1 text-xs shrink-0">
              + 选取
            </button>
          </div>
          <textarea
            value={whitelist}
            onChange={(e) => setWhitelist(e.target.value)}
            rows={2}
            className="glass-input p-3 text-xs font-mono"
          />
          <label className="text-xs text-[#7c9cc4]">屏蔽名单（公众号 / 系统账号等）</label>
          <textarea
            value={blocklist}
            onChange={(e) => setBlocklist(e.target.value)}
            rows={2}
            className="glass-input p-3 text-xs font-mono"
          />
          <label className="flex items-center gap-2 text-sm text-white cursor-pointer">
            <input
              type="checkbox"
              checked={strangerOnly}
              onChange={(e) => setStrangerOnly(e.target.checked)}
              className="accent-[#e4b863] w-4 h-4"
            />
            非主人自动启用只读安全围栏（禁止执行本地高危操作）
          </label>
        </div>

        <div className="glass-panel p-5 flex flex-col gap-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">群聊策略、表情包与每日日记</h2>
            <button onClick={() => setPickerTarget("groups")} className="btn-glass px-3 py-1.5 text-xs flex items-center gap-1.5">
              <Users className="w-3.5 h-3.5" />
              选取白名单群聊
            </button>
          </div>
          <label className="text-xs text-[#7c9cc4]">群聊唤醒别名（顿号/逗号分隔）</label>
          <input
            value={aliases}
            onChange={(e) => setAliases(e.target.value)}
            className="glass-input px-3.5 py-2 text-xs"
          />
          <div className="flex items-center justify-between gap-2">
            <label className="text-xs text-[#7c9cc4]">
              群聊识别白名单（默认仅识别已选群聊，留空则不识别任何群）
            </label>
            <span
              className={`text-[11px] px-2 py-0.5 rounded-full border shrink-0 ${
                activeGroupEntries.length > 0
                  ? "bg-[#e4b863]/15 border-[#e4b863]/40 text-[#e4b863]"
                  : "bg-amber-500/10 border-amber-400/30 text-amber-200"
              }`}
            >
              {activeGroupEntries.length > 0
                ? `已选 ${activeGroupEntries.length} 个群`
                : "未选群聊 · 当前忽略全部群消息"}
            </span>
          </div>
          <div className="rounded-xl bg-[#060a13]/60 border border-white/10 p-2.5 flex flex-col gap-2">
            {activeGroupEntries.length === 0 ? (
              <div className="text-xs text-[#7c9cc4] py-2 px-1">
                当前未选中任何群聊，不会识别、记录或回复任何群消息。请点击右上角「选取白名单群聊」添加目标群聊。
              </div>
            ) : (
              <div className="flex flex-wrap gap-1.5 max-h-28 overflow-y-auto pr-1">
                {activeGroupEntries.map((entry) => {
                  const matched = knownGroupsMap.get(entry);
                  const displayName = matched?.name || entry;
                  const showId = matched && matched.name && matched.name !== entry;
                  return (
                    <span
                      key={entry}
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-white/[0.05] border border-white/15 text-xs text-white"
                    >
                      <Users className="w-3 h-3 text-[#e4b863] shrink-0" />
                      <span className="font-medium truncate max-w-[160px]">{displayName}</span>
                      {showId && (
                        <span className="text-[10px] font-mono text-[#7c9cc4]">{entry}</span>
                      )}
                      <button
                        type="button"
                        onClick={() => removeGroupEntry(entry)}
                        className="text-[#7c9cc4] hover:text-rose-300 transition ml-0.5"
                        title="移出群聊白名单"
                      >
                        <X className="w-3 h-3" />
                      </button>
                    </span>
                  );
                })}
              </div>
            )}
            <div className="pt-1 border-t border-white/10">
              <button
                type="button"
                onClick={() => setShowManualGroups((v) => !v)}
                className="text-[11px] text-[#7c9cc4] hover:text-white flex items-center gap-1"
              >
                {showManualGroups ? (
                  <ChevronDown className="w-3.5 h-3.5" />
                ) : (
                  <ChevronRight className="w-3.5 h-3.5" />
                )}
                手动编辑 / 兼容旧群名（每行一个 chatroom ID 或群名）
              </button>
              {showManualGroups && (
                <textarea
                  value={activeGroups}
                  onChange={(e) => setActiveGroups(e.target.value)}
                  rows={2}
                  placeholder="例如：47306937811@chatroom"
                  className="glass-input w-full p-2.5 text-xs font-mono mt-2"
                />
              )}
            </div>
          </div>
          <div className="grid grid-cols-3 gap-2.5">
            <div>
              <label className="text-[11px] text-[#7c9cc4]">上下文条数</label>
              <input
                type="number"
                value={ctxCount}
                onChange={(e) => setCtxCount(Number(e.target.value))}
                className="glass-input w-full px-3 py-1.5 text-xs mt-1"
              />
            </div>
            <div>
              <label className="text-[11px] text-[#7c9cc4]">冷却秒数</label>
              <input
                type="number"
                value={replyInterval}
                onChange={(e) => setReplyInterval(Number(e.target.value))}
                className="glass-input w-full px-3 py-1.5 text-xs mt-1"
              />
            </div>
            <div>
              <label className="text-[11px] text-[#7c9cc4]">每小时上限</label>
              <input
                type="number"
                value={maxPerHour}
                onChange={(e) => setMaxPerHour(Number(e.target.value))}
                className="glass-input w-full px-3 py-1.5 text-xs mt-1"
              />
            </div>
          </div>

          <div className="pt-2 border-t border-white/10 space-y-2">
            <label className="flex items-center gap-2 text-sm text-white cursor-pointer">
              <input
                type="checkbox"
                checked={diaryEnabled}
                onChange={(e) => setDiaryEnabled(e.target.checked)}
                className="accent-[#e4b863] w-4 h-4"
              />
              开启群聊每日日记自动归档
            </label>
            <input
              value={diaryDir}
              onChange={(e) => setDiaryDir(e.target.value)}
              placeholder={`留空默认保存在 ${defaultDiaryDir || "<data_dir>/data/diary"}`}
              className="glass-input w-full px-3.5 py-2 text-xs"
            />
          </div>

          <div className="pt-2 border-t border-white/10 flex flex-wrap items-center gap-4 text-xs">
            <label className="flex items-center gap-2 text-white cursor-pointer">
              <input
                type="checkbox"
                checked={memeEnabled}
                onChange={(e) => setMemeEnabled(e.target.checked)}
                className="accent-[#e4b863] w-4 h-4"
              />
              表情包 ({memeProb}%)
            </label>
            <input
              type="range"
              min={0}
              max={100}
              value={memeProb}
              onChange={(e) => setMemeProb(Number(e.target.value))}
              className="accent-[#e4b863] w-28"
            />
            <label className="flex items-center gap-2 text-white cursor-pointer">
              <input
                type="checkbox"
                checked={repeatEnabled}
                onChange={(e) => setRepeatEnabled(e.target.checked)}
                className="accent-[#e4b863] w-4 h-4"
              />
              复读打断
            </label>
            <select
              value={repeatMode}
              onChange={(e) => setRepeatMode(e.target.value)}
              className="glass-input px-2.5 py-1 text-xs"
            >
              <option value="random" className="bg-[#0b1322]">随机跟随/吐槽</option>
              <option value="roast_only" className="bg-[#0b1322]">仅吐槽</option>
              <option value="echo_only" className="bg-[#0b1322]">仅复读</option>
            </select>
          </div>

          <div className="pt-2 border-t border-white/10 flex flex-wrap items-center justify-between gap-3 text-xs">
            <label className="flex items-center gap-2 text-white cursor-pointer">
              <input
                type="checkbox"
                checked={proactiveEnabled}
                onChange={(e) => setProactiveEnabled(e.target.checked)}
                className="accent-[#e4b863] w-4 h-4"
              />
              群聊主动搭话（含 01:00–07:00 夜间静默与上下文识图）
            </label>
            <div className="flex items-center gap-1.5 text-[#7c9cc4]">
              <span>基础间隔</span>
              <input
                type="number"
                min={1}
                value={proactiveIntervalMin}
                onChange={(e) => setProactiveIntervalMin(Number(e.target.value))}
                className="glass-input w-16 px-2 py-1 text-xs text-center"
              />
              <span>分钟</span>
            </div>
          </div>
        </div>
      </div>

      <ChatPickerModal
        open={pickerTarget !== null}
        onClose={() => setPickerTarget(null)}
        onConfirm={appendPicked}
        mode={pickerTarget === "groups" ? "groups" : "contacts"}
        initialSelected={
          pickerTarget === "groups"
            ? activeGroupEntries
            : pickerTarget === "masters"
            ? splitLines(masters)
            : pickerTarget === "whitelist"
            ? splitLines(whitelist)
            : []
        }
        confirmLabel={pickerTarget === "groups" ? "应用群聊白名单" : "添加选中联系人"}
      />
    </div>
  );
}
