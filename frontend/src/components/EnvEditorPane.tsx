import React, { useEffect, useRef, useState } from "react";
import { Eye, EyeOff, Lock, Plus, Save, Trash2 } from "lucide-react";
import { api, EnvDetail } from "../api";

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
  const [rows, setRows] = useState<VarRow[]>([]);
  const [resourcesText, setResourcesText] = useState("{}");
  const [resourcesErr, setResourcesErr] = useState("");
  const [revealSecrets, setRevealSecrets] = useState(false);
  const [dirty, setDirty] = useState(false);
  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState("");
  const [reloadNonce, setReloadNonce] = useState(0);

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((cur) => (cur === msg ? "" : cur)), 2500);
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
        setRows(
          entries.map(([k, v], idx) => ({
            id: `r_${idx}_${k}`,
            key: k,
            value: formatScalar(v),
          }))
        );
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
              placeholder="例如：研发联调环境 / 2号测试台架"
              className="w-full px-3 py-2 text-xs border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
            />
          </div>

          {/* Variables Table */}
          <div className="space-y-2.5">
            <div className="flex items-center justify-between">
              <div>
                <div className="text-xs font-semibold text-zinc-700">环境变量 (vars)</div>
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
                  暂无变量，点击右上角「添加变量」开始配置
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
