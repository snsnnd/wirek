import React from "react";
import { X } from "lucide-react";
import { DataFilePreview, DataFileSummary, FlowDoc } from "../../api";
import { Select } from "../Select";
import { listFlowSettingsSections } from "../../registries/flowSettingsRegistry";

export interface FlowSettingsPopoverProps {
  projectId: string;
  flowDoc: FlowDoc | null;
  setFlowDoc: React.Dispatch<React.SetStateAction<FlowDoc | null>>;
  setDirty: React.Dispatch<React.SetStateAction<boolean>>;
  startNodeCount: number;
  dataFiles: DataFileSummary[];
  dataPreview: DataFilePreview | null;
  dataPreviewLoading: boolean;
  dataPreviewError: string;
  environments: Array<{ name: string; description?: string }>;
  varsDraft: string;
  setVarsDraft: React.Dispatch<React.SetStateAction<string>>;
  varsError: string;
  setVarsError: React.Dispatch<React.SetStateAction<string>>;
  sessionModeId?: string | null;
  onSessionVarsChange?: (nextVars: Record<string, any>) => void;
  onClose: () => void;
}

export const FlowSettingsPopover: React.FC<FlowSettingsPopoverProps> = ({
  projectId,
  flowDoc,
  setFlowDoc,
  setDirty,
  startNodeCount,
  dataFiles,
  dataPreview,
  dataPreviewLoading,
  dataPreviewError,
  environments,
  varsDraft,
  setVarsDraft,
  varsError,
  setVarsError,
  sessionModeId = null,
  onSessionVarsChange,
  onClose,
}) => (
  <div className="absolute top-14 left-3 z-30 w-88 max-h-[calc(100vh-120px)] overflow-y-auto bg-white border border-zinc-200 rounded-xl shadow-xl p-4 space-y-3">
    <div className="flex items-center justify-between">
      <div className="flex items-center gap-2 min-w-0">
        <div className="text-xs font-semibold text-zinc-900 shrink-0">
          {sessionModeId ? "会话参数覆盖" : "流程设置"}
        </div>
        {sessionModeId && (
          <span className="px-1.5 py-0.5 rounded bg-violet-50 border border-violet-200 text-violet-700 font-mono text-[10px] truncate max-w-[140px]">
            {sessionModeId}
          </span>
        )}
      </div>
      <button
        type="button"
        onClick={onClose}
        className="p-1 rounded hover:bg-zinc-100 text-zinc-400"
      >
        <X className="w-3.5 h-3.5" />
      </button>
    </div>
    {sessionModeId && (
      <div className="px-2.5 py-1.5 rounded-lg bg-violet-50/70 border border-violet-200/80 text-[10.5px] text-violet-800 leading-relaxed">
        当前处于会话模式：变量修改仅保存到 <span className="font-mono">{sessionModeId}</span>，不会改动 Flow 模板。如需修改共享流程，请直接点击左侧 <span className="font-mono">flows/</span>。
      </div>
    )}
    <div className="space-y-1.5">
      <label className="text-[11px] text-zinc-500">启动节点并发上限 (max_workers)</label>
      <div className="flex items-center gap-2">
        <input
          type="number"
          min={1}
          max={16}
          value={flowDoc?.max_workers ?? 4}
          onChange={(e) => {
            const mw = Math.max(1, Math.min(16, parseInt(e.target.value || "4", 10) || 4));
            setDirty(true);
            setFlowDoc((d) => (d ? { ...d, max_workers: mw } : d));
          }}
          className="w-20 px-2.5 py-1.5 text-xs font-mono border border-zinc-200 bg-white rounded-lg focus:outline-none focus:ring-1 focus:ring-indigo-500"
        />
        <span className="text-[10px] text-zinc-400">范围 1~16 · 已标记启动节点 {startNodeCount} 个</span>
      </div>
      <div className="text-[10px] text-zinc-400 leading-relaxed">
        右键节点选择「设为启动节点」，节点上会显示启动标记；未标记时默认从无上游连线的入口节点顺序执行。多个启动节点会自动并行，超出并发上限会弹窗提示并排队执行。
      </div>
    </div>
    <div className="space-y-1.5">
      <label className="text-[11px] text-zinc-500">运行模式 (mode)</label>
      <div className="grid grid-cols-3 gap-1 p-0.5 rounded-lg bg-zinc-100 border border-zinc-200/80">
        {(
          [
            { id: "once", label: "单次 once" },
            { id: "dataset", label: "数据表 dataset" },
            { id: "repeat", label: "重复 repeat" },
          ] as const
        ).map((opt) => {
          const active = (flowDoc?.mode || "once") === opt.id;
          return (
            <button
              key={opt.id}
              type="button"
              onClick={() => {
                setDirty(true);
                setFlowDoc((d) => {
                  if (!d) return d;
                  const next: FlowDoc = { ...d, mode: opt.id };
                  if (opt.id === "repeat" && !next.repeat) {
                    next.repeat = { count: 3, interval_ms: 0 };
                  }
                  return next;
                });
              }}
              className={`py-1 px-1.5 rounded-md text-[11px] font-medium transition-colors ${
                active
                  ? "bg-white text-zinc-900 shadow-sm"
                  : "text-zinc-500 hover:text-zinc-800"
              }`}
            >
              {opt.label}
            </button>
          );
        })}
      </div>

      {(flowDoc?.mode || "once") === "dataset" && (
        <div className="pt-1 space-y-1.5">
          <label className="text-[11px] text-zinc-500">
            数据表路径 (dataset_file)
          </label>
          {dataFiles.length > 0 && (
            <Select
              value={dataFiles.some((f) => f.dataset_file === (flowDoc?.dataset_file || "")) ? flowDoc?.dataset_file || "" : ""}
              onChange={(v) => {
                if (!v) return;
                setDirty(true);
                setFlowDoc((d) => (d ? { ...d, dataset_file: v } : d));
              }}
              ariaLabel="选择数据表文件"
              options={[
                { value: "", label: "选择项目 data/ 目录下的文件..." },
                ...dataFiles.map((f) => ({ value: f.dataset_file, label: f.name })),
              ]}
              className="w-full px-2 py-1.5 text-[11px] font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-sky-500/20 focus:border-sky-400"
            />
          )}
          <input
            value={flowDoc?.dataset_file || ""}
            onChange={(e) => {
              setDirty(true);
              setFlowDoc((d) => (d ? { ...d, dataset_file: e.target.value } : d));
            }}
            placeholder={`如 projects/${projectId}/data/cases.csv`}
            className="w-full px-2.5 py-1.5 text-[11px] font-mono border border-sky-200 bg-sky-50/30 rounded-md focus:outline-none focus:ring-1 focus:ring-sky-500"
          />
          {dataPreviewLoading && (
            <div className="text-[10.5px] text-zinc-400">正在预览数据表...</div>
          )}
          {dataPreviewError && (
            <div className="text-[10.5px] text-rose-600 bg-rose-50 border border-rose-200/80 rounded px-2 py-1 break-all">
              {dataPreviewError}
            </div>
          )}
          {dataPreview && !dataPreviewLoading && (
            <div className="text-[10.5px] text-sky-800 bg-sky-50/80 border border-sky-200/80 rounded-md px-2 py-1.5 space-y-1">
              <div className="font-medium">
                共 {dataPreview.total_rows} 行 · {dataPreview.columns.length} 列
              </div>
              {dataPreview.columns.length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {dataPreview.columns.slice(0, 10).map((col) => (
                    <code
                      key={col}
                      className="px-1 py-0.5 rounded bg-white border border-sky-200/70 font-mono text-[10px] text-sky-700"
                    >
                      {`{{${col}}}`}
                    </code>
                  ))}
                  {dataPreview.columns.length > 10 && (
                    <span className="text-[10px] text-sky-500">
                      +{dataPreview.columns.length - 10}
                    </span>
                  )}
                </div>
              )}
            </div>
          )}
          <div className="text-[10px] text-zinc-400 leading-relaxed">
            支持 .csv / .json / .yaml / .xlsx，运行时逐行把列名注入{" "}
            <code className="font-mono text-zinc-600">{"{{列名}}"}</code>。
            {!flowDoc?.dataset_file && Array.isArray(flowDoc?.dataset) && flowDoc.dataset.length > 0 && (
              <span className="text-sky-600">
                {" "}当前使用内联 dataset（{flowDoc.dataset.length} 行）。
              </span>
            )}
          </div>
        </div>
      )}

      {(flowDoc?.mode || "once") === "repeat" && (
        <div className="pt-1 grid grid-cols-2 gap-2">
          <div className="space-y-1">
            <label className="text-[11px] text-zinc-500">重复次数 (count)</label>
            <input
              type="number"
              min={1}
              value={flowDoc?.repeat?.count ?? 3}
              onChange={(e) => {
                const cnt = Math.max(1, parseInt(e.target.value || "1", 10) || 1);
                setDirty(true);
                setFlowDoc((d) =>
                  d ? { ...d, repeat: { ...(d.repeat || {}), count: cnt } } : d
                );
              }}
              className="w-full px-2.5 py-1.5 text-xs font-mono border border-amber-200 bg-amber-50/30 rounded-md focus:outline-none focus:ring-1 focus:ring-amber-500"
            />
          </div>
          <div className="space-y-1">
            <label className="text-[11px] text-zinc-500">间隔 ms (interval_ms)</label>
            <input
              type="number"
              min={0}
              value={flowDoc?.repeat?.interval_ms ?? 0}
              onChange={(e) => {
                const ms = Math.max(0, parseInt(e.target.value || "0", 10) || 0);
                setDirty(true);
                setFlowDoc((d) =>
                  d ? { ...d, repeat: { ...(d.repeat || {}), interval_ms: ms } } : d
                );
              }}
              className="w-full px-2.5 py-1.5 text-xs font-mono border border-amber-200 bg-amber-50/30 rounded-md focus:outline-none focus:ring-1 focus:ring-amber-500"
            />
          </div>
        </div>
      )}
    </div>
    <div className="space-y-1">
      <label className="text-[11px] text-zinc-500">流程默认环境 (default_env)</label>
      <Select
        value={flowDoc?.default_env || ""}
        onChange={(v) => {
          setDirty(true);
          setFlowDoc((d) => (d ? { ...d, default_env: v } : d));
        }}
        ariaLabel="流程默认环境"
        options={[
          { value: "", label: "不绑定（跟随右上角 / 父流程环境）" },
          ...environments.map((ev) => ({
            value: ev.name,
            label: `${ev.name}.yaml ${ev.description ? `(${ev.description})` : ""}`,
          })),
        ]}
        className="w-full px-2.5 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
      />
    </div>
    <div className="space-y-1">
      <label className="text-[11px] text-zinc-500">流程说明</label>
      <textarea
        rows={2}
        value={flowDoc?.description || ""}
        onChange={(e) => {
          setDirty(true);
          setFlowDoc((d) => (d ? { ...d, description: e.target.value } : d));
        }}
        placeholder="简述该流程的用途或输入输出约定..."
        className="w-full px-2.5 py-1.5 text-xs border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500 resize-none"
      />
    </div>
    <div className="space-y-1">
      <div className="flex items-center justify-between">
        <label className="text-[11px] text-zinc-500">
          {sessionModeId ? "会话变量 (vars JSON · 仅存本会话)" : "初始变量 (vars JSON)"}
        </label>
        {varsError && <span className="text-[10px] text-rose-500">{varsError}</span>}
      </div>
      <textarea
        rows={4}
        value={varsDraft}
        onChange={(e) => {
          const raw = e.target.value;
          setVarsDraft(raw);
          try {
            const parsed = raw.trim() ? JSON.parse(raw) : {};
            if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
              setVarsError("");
              if (sessionModeId && onSessionVarsChange) {
                onSessionVarsChange(parsed);
              } else {
                setDirty(true);
                setFlowDoc((d) => (d ? { ...d, vars: parsed } : d));
              }
            } else {
              setVarsError("需为 JSON 对象");
            }
          } catch {
            setVarsError("JSON 格式无效");
          }
        }}
        className="w-full px-2.5 py-1.5 text-[11px] font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
      />
    </div>
    {listFlowSettingsSections({ projectId, flowDoc, setFlowDoc, setDirty }).map((sec) => (
      <React.Fragment key={sec.id}>{sec.render({ projectId, flowDoc, setFlowDoc, setDirty })}</React.Fragment>
    ))}
  </div>
);
