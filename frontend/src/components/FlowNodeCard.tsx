import React from "react";
import { Handle, Position, NodeProps } from "@xyflow/react";
import { ArrowUpRight, CheckCircle2, Code2, GitBranch, Loader2, XCircle } from "lucide-react";

export interface FlowNodeData extends Record<string, unknown> {
  label: string;
  action: string;
  color?: string;
  save_as?: string;
  params?: Record<string, any>;
  ports?: string[];
  portLabels?: Record<string, string>;
  status?: "idle" | "running" | "ok" | "error";
  scriptName?: string;
  onJumpSubflow?: (flowId: string) => void;
  onJumpScript?: (scriptName: string) => void;
}

export const FlowNodeCard: React.FC<NodeProps> = ({ data, selected }) => {
  const d = data as FlowNodeData;
  const isSubflow = d.action === "control.call_flow";
  const subflowId = isSubflow ? String(d.params?.flow_id || "").trim() : "";
  const isScriptNode = d.action === "logic.script";
  const accent = isSubflow ? "#4f46e5" : d.color || "#3b82f6";
  const ports = d.ports && d.ports.length > 0 ? d.ports : ["out"];

  const borderClass = selected
    ? isSubflow
      ? "border-indigo-500 ring-2 ring-indigo-200/80 shadow-md"
      : "border-slate-800 ring-2 ring-slate-200 shadow-md"
    : d.status === "error"
    ? "border-rose-400 shadow-sm"
    : d.status === "ok"
    ? "border-emerald-400 shadow-sm"
    : isSubflow
    ? "border-indigo-200 hover:border-indigo-400 shadow-sm"
    : "border-slate-200 hover:border-slate-300 shadow-sm";

  return (
    <div
      style={{
        boxShadow: selected
          ? `inset 0 0 0 1px ${accent}55, inset 0 0 22px -2px ${accent}33`
          : `inset 0 0 0 1px ${accent}2e, inset 0 0 18px -4px ${accent}26`,
      }}
      className={`group min-w-[220px] max-w-[260px] rounded-xl border transition-all bg-white ${borderClass}`}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!w-2.5 !h-2.5 !bg-slate-400 !border-2 !border-white"
      />



      <div className="px-3 py-2.5">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5">
              {isSubflow && (
                <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-700 text-[10px] font-semibold shrink-0">
                  <GitBranch className="w-2.5 h-2.5" />
                  子流程
                </span>
              )}
              {isScriptNode && (
                <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 text-[10px] font-semibold shrink-0">
                  <Code2 className="w-2.5 h-2.5" />
                  脚本
                </span>
              )}
              {!isSubflow && !isScriptNode && (
                <span
                  className="w-2 h-2 rounded-full shrink-0"
                  style={{ backgroundColor: accent }}
                />
              )}
              <div className="text-[13px] font-semibold text-slate-900 truncate">
                {d.label || d.action}
              </div>
            </div>

            {isSubflow ? (
              <div className="text-[11px] font-mono text-indigo-600 truncate mt-1">
                {subflowId ? `${subflowId}.yaml` : "未选择子流程"}
              </div>
            ) : (
              <div className="text-[11px] font-mono text-slate-400 truncate mt-0.5">
                {d.action}
              </div>
            )}
          </div>

          <div className="flex items-center gap-1 shrink-0 mt-0.5">
            {isSubflow && subflowId && d.onJumpSubflow && (
              <button
                type="button"
                title={`打开子流程 ${subflowId}.yaml`}
                onClick={(e) => {
                  e.stopPropagation();
                  d.onJumpSubflow?.(subflowId);
                }}
                className="p-1 rounded-md bg-white/90 border border-indigo-200 text-indigo-600 hover:bg-indigo-600 hover:text-white transition-colors"
              >
                <ArrowUpRight className="w-3 h-3" />
              </button>
            )}
            {!isSubflow && d.scriptName && d.onJumpScript && (
              <button
                type="button"
                title={`跳转到 scripts/${d.scriptName}.py`}
                onClick={(e) => {
                  e.stopPropagation();
                  d.onJumpScript?.(d.scriptName!);
                }}
                className="p-1 rounded-md bg-amber-50 border border-amber-200 text-amber-700 hover:bg-amber-600 hover:text-white transition-colors"
              >
                <ArrowUpRight className="w-3 h-3" />
              </button>
            )}
            {d.status === "running" && <Loader2 className="w-4 h-4 text-blue-500 animate-spin" />}
            {d.status === "ok" && <CheckCircle2 className="w-4 h-4 text-emerald-500" />}
            {d.status === "error" && <XCircle className="w-4 h-4 text-rose-500" />}
          </div>
        </div>

        {d.save_as && (
          <div className="mt-2 pt-1.5 border-t border-slate-100 flex items-center justify-between text-[11px]">
            <span className="text-slate-400 font-mono text-[10px]">var</span>
            <code className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 font-mono text-[10px]">
              {d.save_as}
            </code>
          </div>
        )}
      </div>

      {ports.length === 1 ? (() => {
        const port = ports[0];
        const lbl = d.portLabels?.[port] || (port === "out" ? "下一步" : port === "always" ? "顺序" : port);
        const isOkPort = port === "pass" || port === "true" || port === "done";
        const isFailPort = port === "fail" || port === "false";
        const dotClass = isOkPort
          ? "!bg-emerald-500"
          : isFailPort
          ? "!bg-rose-400"
          : "!bg-slate-400";
        const textClass = isOkPort
          ? "text-emerald-600"
          : isFailPort
          ? "text-rose-500"
          : "text-slate-600";
        return (
          <>
            <span
              style={{ top: "50%" }}
              className={`pointer-events-none select-none absolute left-full ml-2 -translate-y-1/2 px-1.5 py-0.5 rounded bg-white/95 border border-zinc-200/90 shadow-sm text-[10px] font-medium leading-none whitespace-nowrap opacity-0 group-hover:opacity-100 transition-opacity z-20 ${textClass}`}
            >
              {lbl}
            </span>
            <Handle
              type="source"
              id={port}
              position={Position.Right}
              title={`${lbl} (${port})`}
              className={`!w-2.5 !h-2.5 ${dotClass} !border-2 !border-white`}
            />
          </>
        );
      })() : (
        ports.map((port, idx) => {
          const topPct = Math.round(((idx + 1) / (ports.length + 1)) * 100);
          const lbl = d.portLabels?.[port] || port;
          const isOkPort = port === "pass" || port === "true" || port === "done";
          const isFailPort = port === "fail" || port === "false";
          const dotClass = isOkPort
            ? "!bg-emerald-500"
            : isFailPort
            ? "!bg-rose-400"
            : "!bg-indigo-500";
          const textClass = isOkPort
            ? "text-emerald-600"
            : isFailPort
            ? "text-rose-500"
            : "text-indigo-600";
          return (
            <React.Fragment key={port}>
              <span
                style={{ top: `${topPct}%` }}
                className={`pointer-events-none select-none absolute left-full ml-2 -translate-y-1/2 px-1.5 py-0.5 rounded bg-white/95 border border-zinc-200/90 shadow-sm text-[10px] font-medium leading-none whitespace-nowrap opacity-0 group-hover:opacity-100 transition-opacity z-20 ${textClass}`}
              >
                {lbl}
              </span>
              <Handle
                type="source"
                id={port}
                position={Position.Right}
                style={{ top: `${topPct}%` }}
                title={`${lbl} (${port})`}
                className={`!w-2.5 !h-2.5 ${dotClass} !border-2 !border-white`}
              />
            </React.Fragment>
          );
        })
      )}
    </div>
  );
};
