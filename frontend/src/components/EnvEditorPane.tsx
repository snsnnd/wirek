import React, { useEffect, useRef, useState } from "react";
import { Bot, Check, ChevronDown, ExternalLink, Eye, EyeOff, Lock, LogOut, Plus, RefreshCw, Save, ShieldCheck, SlidersHorizontal, Trash2 } from "lucide-react";
import { api, EnvDetail } from "../api";
import { Select } from "./Select";

export interface EnvEditorPaneProps {
  projectId: string;
  envName: string;
  isActiveRunEnv: boolean;
  onSetActiveRunEnv: (name: string) => void;
  fsTick?: { tick: number; changed: string[] };
  onDirtyChange?: (dirty: boolean) => void;
  onSaved: () => void;
  onDeleted: (name: string) => void;
}

interface VarRow {
  id: string;
  key: string;
  value: string;
}

const SECRET_RE = /(password|passwd|secret|token|api[_-]?key|authorization|cookie|private[_-]?key)/i;

const AI_CONFIG_KEYS = new Set([
  "llm_provider",
  "llm_model",
  "llm_api_key",
  "llm_base_url",
  "llm_temperature",
  "llm_max_tokens",
  "llm_timeout_s",
  "context_system_prompt",
  "context_auto_compact_tokens",
  "context_keep_recent",
  "context_compact_strategy",
  "context_compact_provider",
  "context_compact_model",
  "context_max_budget_tokens",
  "agent_control_default_harness",
  "agent_control_default_model",
  "agent_control_effort",
  "agent_control_permission_mode",
  "agent_control_timeout_s",
  "agent_control_max_runs_per_flow",
  "agent_control_max_budget_tokens",
  "agent_control_cli_paths",
  "agent_control_env",
]);

const AI_NUMERIC_KEYS = new Set([
  "llm_temperature",
  "llm_max_tokens",
  "llm_timeout_s",
  "context_auto_compact_tokens",
  "context_keep_recent",
  "context_max_budget_tokens",
  "agent_control_timeout_s",
  "agent_control_max_runs_per_flow",
  "agent_control_max_budget_tokens",
]);

const AI_JSON_KEYS = new Set([
  "agent_control_cli_paths",
  "agent_control_env",
]);

function parseScalar(raw: string): any {
  const s = raw.trim();
  if (s === "") return "";
  if (s === "true") return true;
  if (s === "false") return false;
  if (s === "null") return null;
  if (/^-?\d+(\.\d+)?$/.test(s)) return Number(s);
  if ((s.startsWith("{") && s.endsWith("}")) || (s.startsWith("[") && s.endsWith("]"))) {
    try {
      return JSON.parse(s);
    } catch {
      return raw;
    }
  }
  return raw;
}

function formatScalar(val: any): string {
  if (val === null || val === undefined) return "";
  if (typeof val === "object") return JSON.stringify(val);
  return String(val);
}

export const EnvEditorPane: React.FC<EnvEditorPaneProps> = ({
  projectId,
  envName,
  isActiveRunEnv,
  onSetActiveRunEnv,
  fsTick,
  onDirtyChange,
  onSaved,
  onDeleted,
}) => {
  const [description, setDescription] = useState("");
  const [aiConfig, setAiConfig] = useState<Record<string, string>>({});
  const [rows, setRows] = useState<VarRow[]>([]);
  const [resourcesText, setResourcesText] = useState("{}");
  const [resourcesErr, setResourcesErr] = useState("");
  const [revealSecrets, setRevealSecrets] = useState(false);
  const [dirty, setDirty] = useState(false);
  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);
  const [saving, setSaving] = useState(false);
  const [fetchingModels, setFetchingModels] = useState(false);
  const [fetchedModels, setFetchedModels] = useState<Array<{ id: string; label: string }>>([]);
  const [modelDropdownOpen, setModelDropdownOpen] = useState(false);
  const [modelFetchMsg, setModelFetchMsg] = useState("");
  const modelPickerRef = useRef<HTMLDivElement | null>(null);
  const [toast, setToast] = useState("");
  const [reloadNonce, setReloadNonce] = useState(0);
  const [siwcStatus, setSiwcStatus] = useState<{
    authenticated: boolean;
    account?: { email?: string; name?: string };
    expires_in_s?: number;
  } | null>(null);
  const [siwcLoading, setSiwcLoading] = useState(false);
  const [siwcPending, setSiwcPending] = useState<{ authorize_url: string; state: string } | null>(null);
  const [siwcCallbackUrl, setSiwcCallbackUrl] = useState("");
  const [siwcMsg, setSiwcMsg] = useState("");
  const isSiwc = (aiConfig.llm_provider || "").trim().toLowerCase() === "openai_siwc";

  const refreshSiwcStatus = async () => {
    try {
      const resp = await fetch("/api/harness/auth/siwc/status");
      if (!resp.ok) return;
      const data = await resp.json();
      setSiwcStatus(data);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    if (isSiwc) {
      void refreshSiwcStatus();
    }
  }, [isSiwc]);

  const handleSiwcStart = async () => {
    setSiwcLoading(true);
    setSiwcMsg("");
    try {
      const resp = await fetch("/api/harness/auth/siwc/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data?.authorize_url) {
        setSiwcMsg(`发起授权失败: ${data?.detail || resp.statusText}`);
        return;
      }
      setSiwcPending({ authorize_url: String(data.authorize_url), state: String(data.state || "") });
      setSiwcCallbackUrl("");
      window.open(String(data.authorize_url), "_blank", "noopener,noreferrer");
      setSiwcMsg("已在新标签页打开授权页面；完成后将浏览器地址栏里的完整回调 URL 粘贴到下方。");
    } catch (err: any) {
      setSiwcMsg(`发起授权失败: ${err?.message || String(err)}`);
    } finally {
      setSiwcLoading(false);
    }
  };

  const handleSiwcComplete = async () => {
    if (!siwcCallbackUrl.trim()) {
      setSiwcMsg("请先粘贴授权完成后的完整回调 URL");
      return;
    }
    setSiwcLoading(true);
    setSiwcMsg("");
    try {
      const resp = await fetch("/api/harness/auth/siwc/callback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          callback_url: siwcCallbackUrl.trim(),
          state: siwcPending?.state || "",
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setSiwcMsg(`完成授权失败: ${data?.detail || resp.statusText}`);
        return;
      }
      setSiwcStatus(data);
      setSiwcPending(null);
      setSiwcCallbackUrl("");
      setSiwcMsg("ChatGPT 授权成功！正在获取可用模型...");
      void handleFetchModels();
    } catch (err: any) {
      setSiwcMsg(`完成授权失败: ${err?.message || String(err)}`);
    } finally {
      setSiwcLoading(false);
    }
  };

  const handleSiwcLogout = async () => {
    if (!window.confirm("确定退出当前本机 ChatGPT 订阅授权吗？")) return;
    setSiwcLoading(true);
    setSiwcMsg("");
    try {
      await fetch("/api/harness/auth/siwc/logout", { method: "POST" });
      setSiwcPending(null);
      setSiwcCallbackUrl("");
      setFetchedModels([]);
      await refreshSiwcStatus();
      setSiwcMsg("已退出登录");
    } catch (err: any) {
      setSiwcMsg(`退出失败: ${err?.message || String(err)}`);
    } finally {
      setSiwcLoading(false);
    }
  };

  useEffect(() => {
    if (!modelDropdownOpen) return;
    const onDocClick = (e: MouseEvent) => {
      if (modelPickerRef.current && !modelPickerRef.current.contains(e.target as Node)) {
        setModelDropdownOpen(false);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, [modelDropdownOpen]);

  const handleFetchModels = async () => {
    setFetchingModels(true);
    setModelFetchMsg("");
    try {
      const resp = await fetch("/api/harness/providers/models", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: aiConfig.llm_provider || "openai",
          base_url: aiConfig.llm_base_url || "",
          api_key: apiKeyMasked ? "" : (aiConfig.llm_api_key || ""),
          project_id: projectId,
          env_name: envName,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        const msg =
          resp.status === 404
            ? "后端未加载最新接口（请重启 wirek 服务后重试）"
            : data?.detail || resp.statusText;
        setModelFetchMsg(`获取失败: ${msg}`);
        return;
      }
      const list = Array.isArray(data?.models) ? data.models : [];
      setFetchedModels(list);
      setModelFetchMsg(`已获取 ${list.length} 个模型`);
      if (list.length > 0) setModelDropdownOpen(true);
    } catch (err: any) {
      setModelFetchMsg(`获取失败: ${err?.message || String(err)}`);
    } finally {
      setFetchingModels(false);
    }
  };

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((cur) => (cur === msg ? "" : cur)), 2500);
  };

  const updateAiField = (key: string, value: string) => {
    setAiConfig((prev) => ({ ...prev, [key]: value }));
    if (key === "llm_provider" || key === "llm_base_url") {
      setFetchedModels([]);
      setModelFetchMsg("");
    }
    setDirty(true);
  };

  useEffect(() => {
    let alive = true;
    setDirty(false);
    setResourcesErr("");
    api
      .getEnv(projectId, envName, revealSecrets)
      .then((d: EnvDetail) => {
        if (!alive) return;
        setDescription(d.description || "");
        const entries = Object.entries(d.vars || {});
        const nextAi: Record<string, string> = {};
        const nextRows: VarRow[] = [];
        entries.forEach(([k, v], idx) => {
          if (AI_CONFIG_KEYS.has(k)) {
            nextAi[k] = formatScalar(v);
          } else {
            nextRows.push({
              id: `r_${idx}_${k}`,
              key: k,
              value: formatScalar(v),
            });
          }
        });
        setAiConfig(nextAi);
        setRows(nextRows);
        setResourcesText(JSON.stringify(d.resources || {}, null, 2));
      })
      .catch((err) => {
        if (alive) showToast(`加载失败: ${err.message}`);
      });
    return () => {
      alive = false;
    };
  }, [projectId, envName, revealSecrets, reloadNonce]);

  const handleSave = async () => {
    let parsedResources: Record<string, any> = {};
    try {
      const obj = JSON.parse(resourcesText.trim() || "{}");
      if (typeof obj !== "object" || obj === null || Array.isArray(obj)) {
        setResourcesErr("resources 必须是 JSON 对象");
        return;
      }
      parsedResources = obj;
      setResourcesErr("");
    } catch (e: any) {
      setResourcesErr(`JSON 格式错误: ${e.message}`);
      return;
    }

    const varsObj: Record<string, any> = {};
    for (const key of AI_CONFIG_KEYS) {
      const raw = aiConfig[key];
      if (raw === undefined || raw === "") continue;
      if (raw === "__KEEP_SECRET__") {
        varsObj[key] = "__KEEP_SECRET__";
      } else if (AI_NUMERIC_KEYS.has(key)) {
        const num = Number(raw);
        varsObj[key] = Number.isFinite(num) ? num : raw;
      } else if (AI_JSON_KEYS.has(key)) {
        try {
          const parsed = JSON.parse(raw);
          if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            varsObj[key] = parsed;
          } else {
            showToast(`${key} 必须是 JSON 对象（例如 {"opencode": "/path/to/opencode"}）`);
            return;
          }
        } catch {
          showToast(`${key} 不是合法 JSON`);
          return;
        }
      } else {
        varsObj[key] = raw;
      }
    }
    for (const r of rows) {
      const k = r.key.trim();
      if (!k) continue;
      varsObj[k] = r.value === "__KEEP_SECRET__" ? "__KEEP_SECRET__" : parseScalar(r.value);
    }

    setSaving(true);
    try {
      await api.saveEnv(projectId, envName, {
        description,
        vars: varsObj,
        resources: parsedResources,
      });
      setDirty(false);
      onSaved();
      showToast("环境配置已保存");
    } catch (err: any) {
      showToast(`保存失败: ${err.message}`);
    } finally {
      setSaving(false);
    }
  };

  useEffect(() => {
    if (!fsTick || fsTick.tick === 0) return;
    if (fsTick.changed.some((c) => c === `environments/${envName}.yaml` || c === `environments/${envName}.yml`)) {
      if (!dirty) {
        setReloadNonce((n) => n + 1);
        showToast("已从磁盘同步最新环境配置");
      } else {
        showToast("环境文件已在外部更新（当前有未保存修改）");
      }
    }
  }, [fsTick, envName, dirty]);

  const saveRef = useRef(handleSave);
  saveRef.current = handleSave;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveRef.current();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const handleDelete = async () => {
    try {
      await api.deleteEnv(projectId, envName);
      onDeleted(envName);
    } catch (err: any) {
      showToast(`删除失败: ${err.message}`);
    }
  };

  const addRow = () => {
    setRows((prev) => [...prev, { id: `r_${Date.now()}`, key: "", value: "" }]);
    setDirty(true);
  };

  const apiKeyMasked = aiConfig.llm_api_key === "__KEEP_SECRET__";

  return (
    <div className="flex-1 min-h-0 flex flex-col bg-white overflow-hidden">
      {/* Top Bar */}
      <div className="px-4 py-2 border-b border-zinc-200/80 bg-zinc-50/70 flex items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2 text-xs min-w-0">
          <span className="font-mono text-zinc-700 truncate">environments/{envName}.yaml</span>
          {dirty && (
            <span className="px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 text-[10px]">
              未保存
            </span>
          )}
          {isActiveRunEnv ? (
            <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[10px] font-medium">
              当前运行环境
            </span>
          ) : (
            <button
              type="button"
              onClick={() => onSetActiveRunEnv(envName)}
              className="px-2 py-0.5 rounded-full bg-zinc-100 hover:bg-zinc-200 text-zinc-600 text-[10px] font-medium transition-colors"
            >
              设为运行环境
            </button>
          )}
        </div>

        <div className="flex items-center gap-2">
          {toast && (
            <span className="px-2 py-0.5 rounded bg-zinc-900 text-white text-[11px]">{toast}</span>
          )}
          <button
            type="button"
            onClick={() => setRevealSecrets((v) => !v)}
            title={revealSecrets ? "隐藏敏感字段" : "显示敏感字段"}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-zinc-200 bg-white text-xs text-zinc-600 hover:bg-zinc-50"
          >
            {revealSecrets ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
            {revealSecrets ? "隐藏密钥" : "显示密钥"}
          </button>
          <button
            type="button"
            onClick={handleDelete}
            title="删除环境"
            className="p-1.5 rounded-md text-zinc-400 hover:text-rose-600 hover:bg-rose-50"
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            disabled={saving}
            onClick={handleSave}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-zinc-900 text-white text-xs font-medium hover:bg-zinc-800 disabled:opacity-50"
          >
            <Save className="w-3.5 h-3.5" />
            {saving ? "保存中..." : "保存环境"}
          </button>
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 overflow-y-auto">
        <div className="max-w-3xl mx-auto px-8 py-6 space-y-6">
          {/* Description */}
          <div className="space-y-1.5">
            <label className="text-xs font-semibold text-zinc-700">环境说明</label>
            <input
              value={description}
              onChange={(e) => {
                setDescription(e.target.value);
                setDirty(true);
              }}
              placeholder="例如：研发联调环境 / DeepSeek 生产配置"
              className="w-full px-3 py-2 text-xs border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
            />
          </div>

          {/* AI Model & Context Defaults */}
          <div className="rounded-xl border border-indigo-200/80 bg-indigo-50/25 overflow-hidden">
            <div className="px-4 py-2.5 border-b border-indigo-100 bg-indigo-50/60 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Bot className="w-4 h-4 text-indigo-600" />
                <div>
                  <div className="text-xs font-semibold text-indigo-950">AI 模型与上下文默认配置</div>
                  <div className="text-[11px] text-indigo-700/80">
                    Agent / Model / Context 节点默认继承此处配置，节点内填写时优先覆盖
                  </div>
                </div>
              </div>
              <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-white border border-indigo-200 text-indigo-700 shrink-0">
                节点 &gt; 环境 &gt; 默认
              </span>
            </div>

            <div className="p-4 space-y-4 bg-white/80">
              {/* Model section */}
              <div className="space-y-2.5">
                <div className="text-[11px] font-semibold text-zinc-600 flex items-center gap-1.5">
                  <SlidersHorizontal className="w-3 h-3 text-indigo-500" />
                  默认模型 (LLM)
                </div>
                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                      <span>模型厂商</span>
                      <span className="text-[10px] font-mono text-zinc-400">llm_provider</span>
                    </label>
                    <Select
                      value={aiConfig.llm_provider ?? ""}
                      onChange={(v) => updateAiField("llm_provider", v)}
                      ariaLabel="模型厂商"
                      options={[
                        { value: "", label: "默认 (openai)" },
                        { value: "openai", label: "openai" },
                        { value: "openai_compatible", label: "openai_compatible（兼容 OpenAI / DeepSeek）" },
                        { value: "openai_siwc", label: "openai_siwc（ChatGPT 订阅）" },
                        { value: "anthropic", label: "anthropic" },
                        { value: "gemini", label: "gemini" },
                      ]}
                      className="w-full px-2.5 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
                    />
                  </div>
                  <div className="space-y-1 relative" ref={modelPickerRef}>
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between gap-2">
                      <span>模型名称</span>
                      <span className="inline-flex items-center gap-1.5">
                        <span className="text-[10px] font-mono text-zinc-400">llm_model</span>
                        <button
                          type="button"
                          onClick={() => void handleFetchModels()}
                          disabled={fetchingModels}
                          title="从当前厂商接口拉取可用模型列表"
                          className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-indigo-200 bg-indigo-50 text-[10px] font-medium text-indigo-700 hover:bg-indigo-100 disabled:opacity-60 transition-colors"
                        >
                          <RefreshCw className={`w-2.5 h-2.5 ${fetchingModels ? "animate-spin" : ""}`} />
                          {fetchingModels ? "获取中" : "获取模型"}
                        </button>
                      </span>
                    </label>
                    <div className="relative flex items-center">
                      <input
                        value={aiConfig.llm_model ?? ""}
                        onChange={(e) => updateAiField("llm_model", e.target.value)}
                        onFocus={() => {
                          if (fetchedModels.length > 0) setModelDropdownOpen(true);
                        }}
                        placeholder="点击右侧「获取模型」下拉选择，或直接输入"
                        className="w-full pl-2.5 pr-7 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                      />
                      {fetchedModels.length > 0 && (
                        <button
                          type="button"
                          onClick={() => setModelDropdownOpen((v) => !v)}
                          title="展开/收起已获取的模型列表"
                          className="absolute right-1 p-1 rounded text-zinc-400 hover:text-zinc-700 hover:bg-zinc-100"
                        >
                          <ChevronDown className={`w-3.5 h-3.5 transition-transform ${modelDropdownOpen ? "rotate-180" : ""}`} />
                        </button>
                      )}
                    </div>
                    {modelDropdownOpen && fetchedModels.length > 0 && (
                      <div className="absolute left-0 right-0 z-30 mt-1 max-h-56 overflow-y-auto rounded-lg border border-zinc-200 bg-white shadow-lg py-1">
                        {(() => {
                          const q = String(aiConfig.llm_model || "").trim().toLowerCase();
                          const exactMatch = fetchedModels.some((m) => m.id.toLowerCase() === q);
                          const filtered = !q || exactMatch
                            ? fetchedModels
                            : fetchedModels.filter(
                                (m) => m.id.toLowerCase().includes(q) || m.label.toLowerCase().includes(q)
                              );
                          if (filtered.length === 0) {
                            return <div className="px-2.5 py-2 text-[11px] text-zinc-400">无匹配模型（可直接使用输入值）</div>;
                          }
                          return filtered.map((m) => {
                            const active = (aiConfig.llm_model || "") === m.id;
                            return (
                              <button
                                key={m.id}
                                type="button"
                                onClick={() => {
                                  updateAiField("llm_model", m.id);
                                  setModelDropdownOpen(false);
                                }}
                                className={`w-full px-2.5 py-1.5 text-left text-xs font-mono flex items-center justify-between gap-2 transition-colors ${
                                  active
                                    ? "bg-indigo-50 text-indigo-700 font-medium"
                                    : "text-zinc-700 hover:bg-zinc-50"
                                }`}
                              >
                                <span className="truncate">{m.label}</span>
                                {active && <Check className="w-3.5 h-3.5 text-indigo-600 shrink-0" />}
                              </button>
                            );
                          });
                        })()}
                      </div>
                    )}
                    {modelFetchMsg && (
                      <div className={`text-[10px] ${modelFetchMsg.startsWith("获取失败") ? "text-rose-600" : "text-emerald-600"}`}>
                        {modelFetchMsg}
                      </div>
                    )}
                  </div>
                  {isSiwc ? (
                    <div className="col-span-2 rounded-xl border border-violet-200/90 bg-violet-50/40 p-3 space-y-2.5">
                      <div className="flex items-center justify-between gap-2 flex-wrap">
                        <div className="flex items-center gap-2 min-w-0">
                          <ShieldCheck
                            className={`w-4 h-4 shrink-0 ${
                              siwcStatus?.authenticated ? "text-emerald-600" : "text-amber-500"
                            }`}
                          />
                          <div className="min-w-0">
                            <div className="text-xs font-medium text-zinc-900">
                              ChatGPT 订阅授权
                              <span
                                className={`ml-2 px-1.5 py-0.5 rounded text-[10px] font-medium ${
                                  siwcStatus?.authenticated
                                    ? "bg-emerald-50 border border-emerald-200 text-emerald-700"
                                    : "bg-amber-50 border border-amber-200 text-amber-800"
                                }`}
                              >
                                {siwcStatus?.authenticated ? "已登录" : "未登录"}
                              </span>
                            </div>
                            {siwcStatus?.authenticated && siwcStatus.account?.email && (
                              <div className="text-[10.5px] font-mono text-zinc-500 truncate">
                                {siwcStatus.account.email}
                              </div>
                            )}
                          </div>
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <button
                            type="button"
                            disabled={siwcLoading}
                            onClick={() => void refreshSiwcStatus()}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-zinc-200 bg-white text-[11px] text-zinc-600 hover:bg-zinc-50 disabled:opacity-50"
                          >
                            <RefreshCw className={`w-3 h-3 ${siwcLoading ? "animate-spin" : ""}`} />
                            刷新
                          </button>
                          {siwcStatus?.authenticated ? (
                            <button
                              type="button"
                              disabled={siwcLoading}
                              onClick={() => void handleSiwcLogout()}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-rose-200 bg-white text-[11px] text-rose-600 hover:bg-rose-50 disabled:opacity-50"
                            >
                              <LogOut className="w-3 h-3" />
                              退出
                            </button>
                          ) : (
                            <button
                              type="button"
                              disabled={siwcLoading}
                              onClick={() => void handleSiwcStart()}
                              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-violet-600 text-white text-[11px] font-medium hover:bg-violet-700 disabled:opacity-50"
                            >
                              <ExternalLink className="w-3 h-3" />
                              登录 ChatGPT
                            </button>
                          )}
                        </div>
                      </div>

                      {siwcPending && (
                        <div className="pt-2 border-t border-violet-200/70 space-y-2">
                          <div className="flex items-center justify-between gap-2 text-[10.5px] text-zinc-600">
                            <span>未自动跳转可点击手动打开：</span>
                            <a
                              href={siwcPending.authorize_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 text-violet-700 hover:underline font-medium shrink-0"
                            >
                              打开授权页
                              <ExternalLink className="w-2.5 h-2.5" />
                            </a>
                          </div>
                          <div className="flex items-center gap-1.5">
                            <input
                              value={siwcCallbackUrl}
                              onChange={(e) => setSiwcCallbackUrl(e.target.value)}
                              placeholder="粘贴授权后地址栏里的完整回调 URL（http://127.0.0.1:...）"
                              className="flex-1 min-w-0 px-2.5 py-1.5 text-[11px] font-mono border border-violet-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-violet-500"
                            />
                            <button
                              type="button"
                              disabled={siwcLoading || !siwcCallbackUrl.trim()}
                              onClick={() => void handleSiwcComplete()}
                              className="shrink-0 px-2.5 py-1.5 rounded-md bg-zinc-900 text-white text-[11px] font-medium hover:bg-zinc-800 disabled:opacity-50"
                            >
                              完成授权
                            </button>
                          </div>
                        </div>
                      )}

                      {siwcMsg && (
                        <div
                          className={`text-[10.5px] ${
                            siwcMsg.includes("失败") ? "text-rose-600" : "text-violet-700"
                          }`}
                        >
                          {siwcMsg}
                        </div>
                      )}
                    </div>
                  ) : (
                    <>
                      <div className="space-y-1">
                        <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                          <span className="inline-flex items-center gap-1">
                            <Lock className="w-3 h-3 text-amber-500" />
                            API Key
                          </span>
                          <span className="text-[10px] font-mono text-zinc-400">llm_api_key</span>
                        </label>
                        <input
                          type={!revealSecrets ? "password" : "text"}
                          value={apiKeyMasked ? "" : (aiConfig.llm_api_key ?? "")}
                          placeholder={
                            apiKeyMasked ? "••••••••（已加密保留，输入新值可覆盖）" : "sk-...（留空则读取系统环境变量）"
                          }
                          onChange={(e) => updateAiField("llm_api_key", e.target.value)}
                          className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                        />
                      </div>
                      <div className="space-y-1">
                        <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                          <span>API Base URL</span>
                          <span className="text-[10px] font-mono text-zinc-400">llm_base_url</span>
                        </label>
                        <input
                          value={aiConfig.llm_base_url ?? ""}
                          onChange={(e) => updateAiField("llm_base_url", e.target.value)}
                          placeholder="https://api.openai.com/v1（可选）"
                          className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                        />
                      </div>
                    </>
                  )}
                </div>
                <div className="grid grid-cols-3 gap-3">
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                      <span>采样温度</span>
                      <span className="text-[10px] font-mono text-zinc-400">llm_temperature</span>
                    </label>
                    <input
                      type="number"
                      step="0.1"
                      value={aiConfig.llm_temperature ?? ""}
                      onChange={(e) => updateAiField("llm_temperature", e.target.value)}
                      placeholder="0.2"
                      className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                      <span>单次最大输出 Token</span>
                      <span className="text-[10px] font-mono text-zinc-400">llm_max_tokens</span>
                    </label>
                    <input
                      type="number"
                      value={aiConfig.llm_max_tokens ?? ""}
                      onChange={(e) => updateAiField("llm_max_tokens", e.target.value)}
                      placeholder="4096"
                      className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                      <span>单轮超时 (秒)</span>
                      <span className="text-[10px] font-mono text-zinc-400">llm_timeout_s</span>
                    </label>
                    <input
                      type="number"
                      value={aiConfig.llm_timeout_s ?? ""}
                      onChange={(e) => updateAiField("llm_timeout_s", e.target.value)}
                      placeholder="60"
                      className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                    />
                  </div>
                </div>
              </div>

              {/* Context & Compaction section */}
              <div className="pt-3 border-t border-zinc-100 space-y-2.5">
                <div className="text-[11px] font-semibold text-zinc-600">默认上下文与自动压缩 (Context)</div>
                <div className="space-y-1">
                  <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                    <span>默认系统提示词 (System Prompt)</span>
                    <span className="text-[10px] font-mono text-zinc-400">context_system_prompt</span>
                  </label>
                  <textarea
                    rows={2}
                    value={aiConfig.context_system_prompt ?? ""}
                    onChange={(e) => updateAiField("context_system_prompt", e.target.value)}
                    placeholder="所有 Agent / Model 节点默认继承的系统角色与全局约束（节点内可覆盖，且仅对当前节点生效）"
                    className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500 resize-y"
                  />
                </div>
                <div className="grid grid-cols-3 gap-3">
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                      <span>自动压缩阈值 (tokens)</span>
                      <span className="text-[10px] font-mono text-zinc-400">auto_compact</span>
                    </label>
                    <input
                      type="number"
                      value={aiConfig.context_auto_compact_tokens ?? ""}
                      onChange={(e) => updateAiField("context_auto_compact_tokens", e.target.value)}
                      placeholder="24000"
                      className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                      <span>保留最近消息条数</span>
                      <span className="text-[10px] font-mono text-zinc-400">keep_recent</span>
                    </label>
                    <input
                      type="number"
                      value={aiConfig.context_keep_recent ?? ""}
                      onChange={(e) => updateAiField("context_keep_recent", e.target.value)}
                      placeholder="8"
                      className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                      <span>总 Token 预算上限</span>
                      <span className="text-[10px] font-mono text-zinc-400">max_budget</span>
                    </label>
                    <input
                      type="number"
                      value={aiConfig.context_max_budget_tokens ?? ""}
                      onChange={(e) => updateAiField("context_max_budget_tokens", e.target.value)}
                      placeholder="120000"
                      className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                    />
                  </div>
                </div>
                <div className="grid grid-cols-3 gap-3">
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                      <span>默认压缩策略</span>
                      <span className="text-[10px] font-mono text-zinc-400">compact_strategy</span>
                    </label>
                    <Select
                      value={aiConfig.context_compact_strategy ?? ""}
                      onChange={(v) => updateAiField("context_compact_strategy", v)}
                      ariaLabel="默认压缩策略"
                      options={[
                        { value: "", label: "-- 默认 (hybrid) --" },
                        { value: "hybrid", label: "hybrid (规则+模型摘要)" },
                        { value: "rule", label: "rule (纯规则零成本)" },
                        { value: "llm", label: "llm (纯模型摘要)" },
                      ]}
                      className="w-full px-2.5 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                      <span>独立压缩厂商</span>
                      <span className="text-[10px] font-mono text-zinc-400">compact_provider</span>
                    </label>
                    <input
                      value={aiConfig.context_compact_provider ?? ""}
                      onChange={(e) => updateAiField("context_compact_provider", e.target.value)}
                      placeholder="留空同主模型"
                      className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                      <span>独立压缩模型</span>
                      <span className="text-[10px] font-mono text-zinc-400">compact_model</span>
                    </label>
                    <input
                      value={aiConfig.context_compact_model ?? ""}
                      onChange={(e) => updateAiField("context_compact_model", e.target.value)}
                      placeholder="例如 gpt-4o-mini（低成本）"
                      className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                    />
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* External CLI Agent Defaults (agent_control) */}
          <div className="rounded-xl border border-violet-200/80 bg-gradient-to-b from-violet-50/40 to-white overflow-hidden">
            <div className="px-4 py-2.5 bg-violet-50/60 border-b border-violet-100 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <SlidersHorizontal className="w-4 h-4 text-violet-600 shrink-0" />
                <div className="min-w-0">
                  <div className="text-xs font-semibold text-zinc-900">外部 CLI Agent 默认配置 (agent_control)</div>
                  <div className="text-[10.5px] text-zinc-500">
                    Claude Code / OpenCode (ACP) / Gemini / Codex 节点未显式填写时自动继承此处默认值
                  </div>
                </div>
              </div>
              <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-white border border-violet-200/80 text-violet-700 shrink-0">
                节点 &gt; 环境 &gt; 默认
              </span>
            </div>
            <div className="p-4 space-y-3">
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                <div className="space-y-1">
                  <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                    <span>默认后端</span>
                    <span className="text-[10px] font-mono text-zinc-400">default_harness</span>
                  </label>
                  <Select
                    value={aiConfig.agent_control_default_harness ?? ""}
                    onChange={(v) => updateAiField("agent_control_default_harness", v)}
                    ariaLabel="默认 Agent 后端"
                    options={[
                      { value: "", label: "-- 默认 (claude) --" },
                      { value: "claude", label: "claude" },
                      { value: "opencode", label: "opencode (ACP)" },
                      { value: "acp", label: "acp" },
                      { value: "gemini", label: "gemini" },
                      { value: "codex", label: "codex" },
                    ]}
                    className="w-full px-2.5 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-violet-500/20 focus:border-violet-400"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                    <span>默认模型</span>
                    <span className="text-[10px] font-mono text-zinc-400">default_model</span>
                  </label>
                  <input
                    value={aiConfig.agent_control_default_model ?? ""}
                    onChange={(e) => updateAiField("agent_control_default_model", e.target.value)}
                    placeholder="留空沿用 CLI 默认"
                    className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-violet-500"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                    <span>推理力度</span>
                    <span className="text-[10px] font-mono text-zinc-400">effort</span>
                  </label>
                  <Select
                    value={aiConfig.agent_control_effort ?? ""}
                    onChange={(v) => updateAiField("agent_control_effort", v)}
                    ariaLabel="默认推理力度"
                    options={[
                      { value: "", label: "-- 默认 --" },
                      { value: "low", label: "low" },
                      { value: "medium", label: "medium" },
                      { value: "high", label: "high" },
                    ]}
                    className="w-full px-2.5 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-violet-500/20 focus:border-violet-400"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                    <span>权限模式</span>
                    <span className="text-[10px] font-mono text-zinc-400">permission_mode</span>
                  </label>
                  <Select
                    value={aiConfig.agent_control_permission_mode ?? ""}
                    onChange={(v) => updateAiField("agent_control_permission_mode", v)}
                    ariaLabel="默认权限模式"
                    options={[
                      { value: "", label: "-- 默认 --" },
                      { value: "default", label: "default" },
                      { value: "acceptEdits", label: "acceptEdits" },
                      { value: "plan", label: "plan" },
                      { value: "bypassPermissions", label: "bypassPermissions" },
                    ]}
                    className="w-full px-2.5 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-violet-500/20 focus:border-violet-400"
                  />
                </div>
              </div>
              <div className="grid grid-cols-3 gap-3">
                <div className="space-y-1">
                  <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                    <span>默认超时 (秒)</span>
                    <span className="text-[10px] font-mono text-zinc-400">timeout_s</span>
                  </label>
                  <input
                    type="number"
                    value={aiConfig.agent_control_timeout_s ?? ""}
                    onChange={(e) => updateAiField("agent_control_timeout_s", e.target.value)}
                    placeholder="300"
                    className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-violet-500"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                    <span>单流调用上限</span>
                    <span className="text-[10px] font-mono text-zinc-400">max_runs</span>
                  </label>
                  <input
                    type="number"
                    value={aiConfig.agent_control_max_runs_per_flow ?? ""}
                    onChange={(e) => updateAiField("agent_control_max_runs_per_flow", e.target.value)}
                    placeholder="0 (不限)"
                    className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-violet-500"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                    <span>单流 Token 预算</span>
                    <span className="text-[10px] font-mono text-zinc-400">max_budget</span>
                  </label>
                  <input
                    type="number"
                    value={aiConfig.agent_control_max_budget_tokens ?? ""}
                    onChange={(e) => updateAiField("agent_control_max_budget_tokens", e.target.value)}
                    placeholder="0 (不限)"
                    className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-violet-500"
                  />
                </div>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                <div className="space-y-1">
                  <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                    <span>CLI 可执行路径覆盖 (JSON)</span>
                    <span className="text-[10px] font-mono text-zinc-400">cli_paths</span>
                  </label>
                  <input
                    value={aiConfig.agent_control_cli_paths ?? ""}
                    onChange={(e) => updateAiField("agent_control_cli_paths", e.target.value)}
                    placeholder='{"opencode": "/home/aaa/.opencode/bin/opencode"}'
                    className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-violet-500"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[11px] text-zinc-600 flex items-center justify-between">
                    <span>透传环境变量 / 代理 (JSON)</span>
                    <span className="text-[10px] font-mono text-zinc-400">env</span>
                  </label>
                  <input
                    value={aiConfig.agent_control_env ?? ""}
                    onChange={(e) => updateAiField("agent_control_env", e.target.value)}
                    placeholder='{"HTTPS_PROXY": "http://127.0.0.1:7890"}'
                    className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-violet-500"
                  />
                </div>
              </div>
            </div>
          </div>

          {/* Variables Table */}
          <div className="space-y-2.5">
            <div className="flex items-center justify-between">
              <div>
                <div className="text-xs font-semibold text-zinc-700">其他环境变量 (vars)</div>
                <div className="text-[11px] text-zinc-400 mt-0.5">
                  流程中可通过 <code className="font-mono text-zinc-600">{"{{变量名}}"}</code> 或{" "}
                  <code className="font-mono text-zinc-600">ctx.vars</code> 读取
                </div>
              </div>
              <button
                type="button"
                onClick={addRow}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-zinc-200 bg-white text-xs font-medium text-zinc-700 hover:bg-zinc-50"
              >
                <Plus className="w-3.5 h-3.5" />
                添加变量
              </button>
            </div>

            <div className="border border-zinc-200/90 rounded-xl overflow-hidden divide-y divide-zinc-100">
              <div className="grid grid-cols-[1fr_1.4fr_36px] bg-zinc-50 px-3 py-2 text-[11px] font-medium text-zinc-500">
                <span>变量名</span>
                <span>值</span>
                <span />
              </div>
              {rows.length === 0 ? (
                <div className="px-4 py-6 text-center text-xs text-zinc-400">
                  暂无自定义变量，点击右上角「添加变量」开始配置
                </div>
              ) : (
                rows.map((row) => {
                  const isSecret = SECRET_RE.test(row.key);
                  const isMasked = row.value === "__KEEP_SECRET__";
                  return (
                    <div
                      key={row.id}
                      className="grid grid-cols-[1fr_1.4fr_36px] items-center gap-2 px-3 py-2 bg-white"
                    >
                      <div className="relative flex items-center">
                        {isSecret && (
                          <Lock className="w-3 h-3 text-amber-500 absolute left-2 pointer-events-none" />
                        )}
                        <input
                          value={row.key}
                          onChange={(e) => {
                            const v = e.target.value;
                            setRows((prev) =>
                              prev.map((r) => (r.id === row.id ? { ...r, key: v } : r))
                            );
                            setDirty(true);
                          }}
                          placeholder="变量名"
                          className={`w-full py-1.5 text-xs font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-zinc-400 ${
                            isSecret ? "pl-7 pr-2" : "px-2.5"
                          }`}
                        />
                      </div>
                      <input
                        type={isSecret && !revealSecrets ? "password" : "text"}
                        value={isMasked ? "" : row.value}
                        placeholder={isMasked ? "••••••••（已加密保留，输入新值可覆盖）" : "变量值"}
                        onChange={(e) => {
                          const v = e.target.value;
                          setRows((prev) =>
                            prev.map((r) => (r.id === row.id ? { ...r, value: v } : r))
                          );
                          setDirty(true);
                        }}
                        className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-zinc-400"
                      />
                      <button
                        type="button"
                        onClick={() => {
                          setRows((prev) => prev.filter((r) => r.id !== row.id));
                          setDirty(true);
                        }}
                        className="p-1.5 rounded text-zinc-400 hover:text-rose-600 hover:bg-rose-50 justify-self-center"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  );
                })
              )}
            </div>
          </div>

          {/* Resources JSON */}
          <div className="space-y-2">
            <div>
              <div className="text-xs font-semibold text-zinc-700">资源配置 (resources)</div>
              <div className="text-[11px] text-zinc-400 mt-0.5">
                可选，配置不同环境下的连接资源（JSON 格式）
              </div>
            </div>
            <textarea
              rows={6}
              value={resourcesText}
              onChange={(e) => {
                setResourcesText(e.target.value);
                setDirty(true);
              }}
              spellCheck={false}
              className="w-full p-3 text-xs font-mono bg-zinc-50/70 border border-zinc-200 rounded-xl focus:outline-none focus:ring-1 focus:ring-zinc-400"
            />
            {resourcesErr && <div className="text-xs text-rose-600">{resourcesErr}</div>}
          </div>
        </div>
      </div>
    </div>
  );
};
