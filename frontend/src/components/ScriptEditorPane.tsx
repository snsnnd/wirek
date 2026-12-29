import React, { useEffect, useRef, useState } from "react";
import { AlertCircle, CheckCircle2, Save, Sparkles, Trash2 } from "lucide-react";
import { api, ScriptDetail, StepMeta } from "../api";
import { CodeEditor } from "./CodeEditor";
import { ResizeHandle } from "./ResizeHandle";

export interface ScriptEditorPaneProps {
  projectId: string;
  scriptName: string;
  atoms: StepMeta[];
  fsTick?: { tick: number; changed: string[] };
  onDirtyChange?: (dirty: boolean) => void;
  onSaved: () => void;
  onDeleted: (scriptName: string) => void;
}

export const ScriptEditorPane: React.FC<ScriptEditorPaneProps> = ({
  projectId,
  scriptName,
  atoms,
  fsTick,
  onDirtyChange,
  onSaved,
  onDeleted,
}) => {
  const [detail, setDetail] = useState<ScriptDetail | null>(null);
  const [content, setContent] = useState("");
  const [dirty, setDirty] = useState(false);
  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState("");
  const [reloadNonce, setReloadNonce] = useState(0);
  const [inspectorWidth, setInspectorWidth] = useState<number>(316);

  useEffect(() => {
    let alive = true;
    setDirty(false);
    api
      .getScript(projectId, scriptName)
      .then((d) => {
        if (!alive) return;
        setDetail(d);
        setContent(d.content || "");
      })
      .catch((err) => {
        if (alive) setToast(`加载失败: ${err.message}`);
      });
    return () => {
      alive = false;
    };
  }, [projectId, scriptName, reloadNonce]);

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((cur) => (cur === msg ? "" : cur)), 2500);
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const updated = await api.saveScript(projectId, scriptName, content, true);
      setDetail(updated);
      setDirty(false);
      onSaved();
      showToast(isPlainTextFile ? "文件已保存" : "脚本已保存并重新加载积木");
    } catch (err: any) {
      showToast(`保存失败: ${err.message}`);
    } finally {
      setSaving(false);
    }
  };

  const hasExplicitExt = /\.[0-9A-Za-z][0-9A-Za-z0-9_-]{0,15}$/.test(scriptName);
  const relPath =
    detail?.rel_path || (hasExplicitExt ? scriptName : `${scriptName}.py`);
  const isPlainTextFile = Boolean(detail && detail.language === "text" && !/^\.(py|sh|ps1|js|bat|cmd)$/i.test(detail.ext || ""));
  const scriptLang = detail?.language || (relPath.endsWith(".py") ? "python" : "text");
  const isPython = scriptLang === "python";

  useEffect(() => {
    if (!fsTick || fsTick.tick === 0) return;
    if (fsTick.changed.includes(`scripts/${relPath}`)) {
      if (!dirty) {
        setReloadNonce((n) => n + 1);
        showToast("已从磁盘同步最新脚本");
      } else {
        showToast("脚本已在外部更新（当前有未保存修改）");
      }
    }
  }, [fsTick, relPath, dirty]);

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
      await api.deleteScript(projectId, scriptName);
      onDeleted(scriptName);
    } catch (err: any) {
      showToast(`删除失败: ${err.message}`);
    }
  };

  const actionsMeta = (detail?.actions_meta && detail.actions_meta.length > 0) ? detail.actions_meta : atoms.filter((a) => (detail?.actions || []).includes(a.action));

  return (
    <div className="flex-1 min-h-0 flex overflow-hidden">
      {/* Center Code Editor */}
      <div className="flex-1 flex flex-col min-w-0 bg-white">
        <div className="px-4 py-2 border-b border-zinc-200/80 bg-zinc-50/60 flex items-center justify-between gap-2 shrink-0">
          <div className="flex items-center gap-2 text-xs min-w-0">
            <span className="font-mono text-zinc-600 truncate">scripts/{relPath}</span>
            <span className="px-1.5 py-0.5 rounded bg-zinc-200/70 text-zinc-600 text-[10px] font-mono uppercase">
              {scriptLang}
            </span>
            {dirty && (
              <span className="px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 text-[10px]">
                未保存
              </span>
            )}
            {detail?.syntax_error ? (
              <span className="inline-flex items-center gap-1 text-rose-600 text-[11px]">
                <AlertCircle className="w-3.5 h-3.5" />
                语法错误
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 text-emerald-600 text-[11px]">
                <CheckCircle2 className="w-3.5 h-3.5" />
                已就绪
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            {toast && (
              <span className="px-2 py-0.5 rounded bg-zinc-900 text-white text-[11px]">
                {toast}
              </span>
            )}
            <button
              type="button"
              onClick={handleDelete}
              className="p-1.5 rounded-md text-zinc-400 hover:text-rose-600 hover:bg-rose-50"
              title="删除脚本"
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
              {saving ? "保存中..." : "保存脚本"}
            </button>
          </div>
        </div>

        {detail?.syntax_error && (
          <div className="px-4 py-2 bg-rose-50 border-b border-rose-200 text-xs text-rose-700 font-mono">
            {detail.syntax_error}
          </div>
        )}

        <div className="flex-1 overflow-auto">
          <CodeEditor
            value={content}
            language={scriptLang}
            onChange={(val) => {
              setContent(val);
              setDirty(val !== (detail?.content || ""));
            }}
            onSave={() => saveRef.current()}
            height="100%"
          />
        </div>
      </div>

      <ResizeHandle
        direction="horizontal"
        invert
        value={inspectorWidth}
        min={240}
        max={500}
        onChange={setInspectorWidth}
      />

      {/* Right Exported @action Inspector */}
      <aside
        style={{ width: `${inspectorWidth}px` }}
        className="shrink-0 bg-zinc-50/50 flex flex-col overflow-hidden"
      >
        <div className="px-4 py-3 border-b border-zinc-200/80 bg-white flex items-center justify-between">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-zinc-800">
            <Sparkles className="w-3.5 h-3.5 text-amber-500" />
            导出积木 ({actionsMeta.length || detail?.actions?.length || 0})
          </div>
          <span className="text-[10px] font-mono text-zinc-400">@action</span>
        </div>

        <div className="flex-1 overflow-y-auto p-3 space-y-2.5">
          {actionsMeta.length > 0 ? (
            actionsMeta.map((act) => {
              const props = act.params_schema?.properties || {};
              const reqs = new Set(act.params_schema?.required || []);
              return (
                <div
                  key={act.action}
                  className="p-3 rounded-xl bg-white border border-zinc-200/90 shadow-sm space-y-2"
                >
                  <div>
                    <div className="text-xs font-semibold text-zinc-900">{act.label}</div>
                    <div className="text-[11px] font-mono text-indigo-600">{act.action}</div>
                    {act.description && (
                      <div className="text-[11px] text-zinc-500 mt-1">{act.description}</div>
                    )}
                  </div>
                  {Object.keys(props).length > 0 && (
                    <div className="pt-2 border-t border-zinc-100 space-y-1">
                      <div className="text-[10px] font-semibold text-zinc-400 uppercase">
                        参数 Schema
                      </div>
                      {Object.entries(props).map(([k, v]: [string, any]) => (
                        <div
                          key={k}
                          className="flex items-center justify-between text-[11px] font-mono"
                        >
                          <span className="text-zinc-700">
                            {k}
                            {reqs.has(k) ? <span className="text-rose-500">*</span> : null}
                          </span>
                          <span className="text-zinc-400">
                            {v?.type || "any"}
                            {v?.default !== undefined ? ` = ${JSON.stringify(v.default)}` : ""}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })
          ) : (
            <div className="p-4 text-center text-xs text-zinc-400 space-y-2">
              {isPython ? (
                <div>
                  使用 <code className="font-mono text-zinc-600">@action("ns.name")</code> 装饰函数即可自动注册为流程积木
                </div>
              ) : (
                <>
                  <div>在脚本头部注释声明 JSON 元数据即可自动注册为积木：</div>
                  <pre className="text-left text-[10px] font-mono bg-white border border-zinc-200 rounded-lg p-2 text-zinc-600 overflow-x-auto">
{scriptLang === "javascript"
  ? '// @action {"name":"ops.demo","params":{"x":"string"}}'
  : scriptLang === "batch"
  ? ':: @action {"name":"ops.demo","params":{"x":"string"}}'
  : '# @action {"name":"ops.demo","params":{"x":"string"}}'}
                  </pre>
                  <div className="text-[11px] text-zinc-400">
                    运行时通过 stdin 接收 JSON（同时提供 WIREK_PARAMS_JSON），stdout 输出 JSON
                  </div>
                </>
              )}
            </div>
          )}
        </div>
      </aside>
    </div>
  );
};
