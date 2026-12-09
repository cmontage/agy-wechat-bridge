import { useEffect, useState } from "react";
import { Save } from "lucide-react";
import { api, PersonaPreset } from "../api";

interface Props {
  onSaved: () => void;
}

export function PersonaView({ onSaved }: Props) {
  const [personas, setPersonas] = useState<Record<string, PersonaPreset>>({});
  const [activePreset, setActivePreset] = useState("default_companion");
  const [botName, setBotName] = useState("");
  const [customPrompt, setCustomPrompt] = useState("");
  const [promptText, setPromptText] = useState("");
  const [model, setModel] = useState("gemini-4-hydrogen");
  const [effort, setEffort] = useState("");
  const [cliPath, setCliPath] = useState("agy");
  const [timeoutSec, setTimeoutSec] = useState(60);
  const [skipPermissions, setSkipPermissions] = useState(true);
  const [extraArgs, setExtraArgs] = useState("");
  const [proxy, setProxy] = useState("");
  const [toast, setToast] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    Promise.all([api.getConfig(), api.getPersonas()]).then(([cfg, ps]) => {
      setPersonas(ps);
      const p = cfg.persona || {};
      const key = p.active_preset || "default_companion";
      setActivePreset(key);
      setBotName(p.bot_name || "");
      setCustomPrompt(p.custom_prompt || "");
      setPromptText(key === "custom" ? p.custom_prompt || "" : ps[key]?.prompt || "");

      const agy = cfg.agy || {};
      setModel(agy.model || "gemini-4-hydrogen");
      setEffort(agy.effort || "");
      setCliPath(agy.cli_path || "agy");
      setTimeoutSec(agy.timeout_seconds ?? 60);
      setSkipPermissions(agy.skip_permissions ?? true);
      setExtraArgs(agy.extra_args || "");
      setProxy(agy.proxy || "");
    });
  }, []);

  const handlePresetChange = (key: string) => {
    setActivePreset(key);
    if (key === "custom") {
      setPromptText(customPrompt);
    } else {
      setPromptText(personas[key]?.prompt || "");
    }
  };

  const handleSave = async () => {
    if (saving) return;
    setSaving(true);
    setErrorMsg("");
    setToast("");
    try {
      const finalCustom = activePreset === "custom" ? promptText : customPrompt;
      setCustomPrompt(finalCustom);
      await api.updateConfigSection("persona", {
        bot_name: botName.trim(),
        active_preset: activePreset,
        custom_prompt: finalCustom,
      });
      await api.updateConfigSection("agy", {
        cli_path: cliPath.trim() || "agy",
        model: model.trim(),
        effort: effort.trim(),
        timeout_seconds: Number(timeoutSec) || 60,
        skip_permissions: skipPermissions,
        extra_args: extraArgs.trim(),
        proxy: proxy.trim(),
      });
      onSaved();
      setToast("已保存并同步至 GEMINI.md");
      setTimeout(() => setToast(""), 2500);
    } catch (err) {
      setErrorMsg(`保存失败: ${String(err)}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="flex flex-col gap-5 h-full view-fade-enter">
      <div className="flex items-start justify-between">
        <div>
          <div className="text-[12px] uppercase tracking-[0.14em] text-[#7c9cc4] font-medium">
            PERSONA & MODEL
          </div>
          <h1 className="text-2xl font-semibold text-white mt-0.5">聊天人设与 AGY 模型配置</h1>
          <p className="text-sm text-[#7c9cc4] mt-1">
            切换预设人设（含内置「贴吧老哥」）或自定义提示词，并覆盖机器人最高优先级名称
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
            {saving ? "保存中..." : "保存人设与模型"}
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 flex-1 min-h-0">
        <div className="glass-panel p-5 flex flex-col gap-4 lg:col-span-2 min-h-0">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <label className="block text-xs text-[#7c9cc4] mb-1.5">人设预设</label>
              <select
                value={activePreset}
                onChange={(e) => handlePresetChange(e.target.value)}
                className="glass-input w-full px-3.5 py-2 text-sm"
              >
                {Object.entries(personas).map(([k, v]) => (
                  <option key={k} value={k} className="bg-[#0b1322] text-white">
                    {v.name} ({k})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs text-[#7c9cc4] mb-1.5">最高优先级机器人名称（留空跟随人设）</label>
              <input
                value={botName}
                onChange={(e) => setBotName(e.target.value)}
                placeholder="例如：小皇 / 鲸鲸"
                className="glass-input w-full px-3.5 py-2 text-sm"
              />
            </div>
          </div>

          <div className="text-xs text-[#7c9cc4]">
            {personas[activePreset]?.description || "自定义完整系统提示词"}
          </div>

          <textarea
            value={promptText}
            onChange={(e) => {
              setPromptText(e.target.value);
              if (activePreset !== "custom") {
                setActivePreset("custom");
                setCustomPrompt(e.target.value);
              }
            }}
            className="glass-input flex-1 w-full p-4 text-sm leading-relaxed resize-none font-mono"
            placeholder="输入或编辑 System Prompt..."
          />
        </div>

        <div className="glass-panel p-5 flex flex-col gap-4">
          <h2 className="text-sm font-semibold text-white">Antigravity CLI 参数</h2>
          <div>
            <label className="block text-xs text-[#7c9cc4] mb-1">模型 (Model)</label>
            <input
              value={model}
              onChange={(e) => setModel(e.target.value)}
              className="glass-input w-full px-3.5 py-2 text-sm"
            />
          </div>
          <div>
            <label className="block text-xs text-[#7c9cc4] mb-1">推理强度 (Effort)</label>
            <select
              value={effort}
              onChange={(e) => setEffort(e.target.value)}
              className="glass-input w-full px-3.5 py-2 text-sm"
            >
              <option value="" className="bg-[#0b1322]">默认 (不指定)</option>
              <option value="low" className="bg-[#0b1322]">low</option>
              <option value="medium" className="bg-[#0b1322]">medium</option>
              <option value="high" className="bg-[#0b1322]">high</option>
            </select>
          </div>
          <div>
            <label className="block text-xs text-[#7c9cc4] mb-1">CLI 路径</label>
            <input
              value={cliPath}
              onChange={(e) => setCliPath(e.target.value)}
              className="glass-input w-full px-3.5 py-2 text-sm"
            />
          </div>
          <div>
            <label className="block text-xs text-[#7c9cc4] mb-1">超时秒数</label>
            <input
              type="number"
              value={timeoutSec}
              onChange={(e) => setTimeoutSec(Number(e.target.value))}
              className="glass-input w-full px-3.5 py-2 text-sm"
            />
          </div>
          <div>
            <label className="block text-xs text-[#7c9cc4] mb-1">附加参数</label>
            <input
              value={extraArgs}
              onChange={(e) => setExtraArgs(e.target.value)}
              placeholder="--foo bar"
              className="glass-input w-full px-3.5 py-2 text-sm"
            />
          </div>
          <div>
            <label className="block text-xs text-[#7c9cc4] mb-1">
              AGY 专用代理（留空自动探测，填 direct 禁用）
            </label>
            <input
              value={proxy}
              onChange={(e) => setProxy(e.target.value)}
              placeholder="例如 http://127.0.0.1:7890"
              className="glass-input w-full px-3.5 py-2 text-sm"
            />
          </div>
          <label className="flex items-center gap-2.5 text-sm text-white cursor-pointer pt-1">
            <input
              type="checkbox"
              checked={skipPermissions}
              onChange={(e) => setSkipPermissions(e.target.checked)}
              className="accent-[#e4b863] w-4 h-4"
            />
            启用 --dangerously-skip-permissions
          </label>
        </div>
      </div>
    </div>
  );
}
