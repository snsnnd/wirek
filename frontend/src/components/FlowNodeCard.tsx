import React, { useEffect } from "react";
import { Handle, Position, NodeProps, useStore, useUpdateNodeInternals } from "@xyflow/react";
import { getPortTopStyle } from "../registries/portRegistry";
import { NodeDecorationBadge } from "../registries/nodeDecorationRegistry";
import { ArrowUpRight, CheckCircle2, Code2, GitBranch, Loader2, MoreHorizontal, Play, Terminal, XCircle } from "lucide-react";

export interface FlowNodeData extends Record<string, unknown> {
  label: string;
  action: string;
  color?: string;
  save_as?: string;
  params?: Record<string, any>;
  ports?: string[];
  top_ports?: string[];
  portLabels?: Record<string, string>;
  status?: "idle" | "running" | "ok" | "error";
  scriptName?: string;
  onJumpSubflow?: (flowId: string) => void;
  onJumpScript?: (scriptName: string) => void;
  hasOutput?: boolean;
  onOpenOutputOnly?: () => void;
  liveActivity?: string;
  flipX?: boolean;
  flipY?: boolean;
  isStart?: boolean;
  onOpenContextMenu?: (e: React.MouseEvent) => void;
  decorations?: NodeDecorationBadge[];
}

export const FlowNodeCard: React.FC<NodeProps> = ({ id, data, selected, dragging }) => {
  const d = data as FlowNodeData;
  const flipX = Boolean(d.flipX);
  const flipY = Boolean(d.flipY);
  const updateNodeInternals = useUpdateNodeInternals();
  useEffect(() => {
    updateNodeInternals(id);
  }, [id, flipX, flipY, updateNodeInternals]);
  const isConnecting = useStore((s: any) =>
    Boolean(s?.connection?.inProgress || s?.connectionClickStartHandle)
  );
  const forceShowPorts = Boolean(dragging || isConnecting);
  const portVisibility = `${forceShowPorts ? "opacity-100" : "opacity-0"} group-hover:opacity-100 transition-opacity`;
  const isSubflow = d.action === "control.call_flow";
  const subflowId = isSubflow ? String(d.params?.flow_id || "").trim() : "";
  const isScriptNode = d.action === "logic.script";
  const accent = isSubflow ? "#4f46e5" : d.color || "#3b82f6";
  const ports = d.ports && d.ports.length > 0 ? d.ports : ["out"];
  const topPorts = Array.isArray(d.top_ports) ? d.top_ports : [];

  const borderClass = selected
    ? isSubflow
      ? "border-indigo-500 ring-2 ring-indigo-200/80 shadow-md"
      : "border-slate-800 ring-2 ring-slate-200 shadow-md"
    : d.status === "running"
    ? "border-blue-400 ring-2 ring-blue-100 shadow-sm"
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
      className={`group relative min-w-[220px] max-w-[260px] rounded-xl border bg-white ${borderClass}`}
    >
      {/* 顶部挂载端口（能力 cap / 钩子 hook），底部留空给人工审批弹窗 */}
      {topPorts.length > 0 &&
        topPorts.map((port, idx) => {
          const rawPct = Math.round(((idx + 1) / (topPorts.length + 1)) * 100);
          const leftPct = flipX ? 100 - rawPct : rawPct;
          const lbl =
            d.portLabels?.[port] ||
            (port === "cap" ? "能力" : port === "hook" ? "钩子" : port);
          const isHook = port === "hook";
          const dotClass = isHook ? "!bg-amber-500" : "!bg-violet-600";
          const pillClass = isHook
            ? "bg-amber-50/95 border-amber-200 text-amber-700"
            : "bg-violet-50/95 border-violet-200 text-violet-700";
          const verticalLabelClass = flipY ? "top-full mt-1.5" : "bottom-full mb-1.5";
          return (
            <React.Fragment key={`top_${port}`}>
              <span
                style={{ left: `${leftPct}%` }}
                className={`pointer-events-none select-none absolute ${verticalLabelClass} -translate-x-1/2 px-1.5 py-0.5 rounded border shadow-xs text-[10px] font-medium leading-none whitespace-nowrap z-20 ${portVisibility} ${pillClass}`}
              >
                {lbl}
              </span>
              <Handle
                type="source"
                id={port}
                position={flipY ? Position.Bottom : Position.Top}
                style={{ left: `${leftPct}%` }}
                title={`${lbl} (${port})`}
                className={`!w-2.5 !h-2.5 ${dotClass} !border-2 !border-white ${portVisibility}`}
              />
            </React.Fragment>
          );
        })}

      <span
        style={{ top: "50%" }}
        className={`pointer-events-none select-none absolute ${flipX ? "left-full ml-2" : "right-full mr-2"} -translate-y-1/2 px-1.5 py-0.5 rounded bg-white/95 border border-zinc-200/90 shadow-sm text-[10px] font-medium leading-none whitespace-nowrap z-20 text-slate-600 ${portVisibility}`}
      >
        {d.portLabels?.["in"] || "输入"}
      </span>
      <Handle
        type="target"
        position={flipX ? Position.Right : Position.Left}
        className={`!w-2.5 !h-2.5 !bg-slate-400 !border-2 !border-white ${portVisibility}`}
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
              {d.isStart && (
                <span
                  title="启动节点：流程从此节点开始执行"
                  className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-700 border border-emerald-200 text-[10px] font-semibold shrink-0"
                >
                  <Play className="w-2.5 h-2.5 fill-current" />
                  启动
                </span>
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
            {d.hasOutput && d.onOpenOutputOnly && (
              <button
                type="button"
                title="单独打开节点输出"
                onClick={(e) => {
                  e.stopPropagation();
                  d.onOpenOutputOnly?.();
                }}
                className="p-1 rounded-md bg-violet-50/90 border border-violet-200 text-violet-600 hover:bg-violet-600 hover:text-white transition-colors"
              >
                <Terminal className="w-3 h-3" />
              </button>
            )}
            {d.status === "running" && <Loader2 className="w-4 h-4 text-blue-500 animate-spin" />}
            {d.status === "ok" && <CheckCircle2 className="w-4 h-4 text-emerald-500" />}
            {d.status === "error" && <XCircle className="w-4 h-4 text-rose-500" />}
            {d.onOpenContextMenu && (
              <button
                type="button"
                title="节点菜单（右键亦可打开）"
                onClick={(e) => {
                  e.stopPropagation();
                  d.onOpenContextMenu?.(e);
                }}
                className={`p-0.5 rounded-md text-slate-400 hover:text-slate-700 hover:bg-slate-100 transition-all ${
                  selected ? "opacity-100" : "opacity-0 group-hover:opacity-100"
                }`}
              >
                <MoreHorizontal className="w-3.5 h-3.5" />
              </button>
            )}
          </div>
        </div>

        {Array.isArray(d.decorations) && d.decorations.length > 0 && (
          <div className="mt-2 space-y-1">
            {d.decorations.map((dec) => (
              <button
                key={dec.id}
                type="button"
                title={dec.title || dec.label}
                onPointerDown={(e) => {
                  if (dec.onClick) e.stopPropagation();
                }}
                onMouseDown={(e) => {
                  if (dec.onClick) e.stopPropagation();
                }}
                onClick={(e) => {
                  if (!dec.onClick) return;
                  e.stopPropagation();
                  dec.onClick();
                }}
                className={`nodrag nopan w-full flex items-center justify-between gap-1.5 px-2 py-1 rounded-md border text-[10px] font-medium transition-colors ${
                  dec.onClick ? "cursor-pointer" : "cursor-default"
                } ${
                  dec.tone === "danger"
                    ? "bg-rose-50 border-rose-200 text-rose-700 hover:bg-rose-100"
                    : dec.tone === "warn"
                    ? "bg-amber-50 border-amber-200 text-amber-800 hover:bg-amber-100"
                    : dec.tone === "info"
                    ? "bg-sky-50 border-sky-200 text-sky-700 hover:bg-sky-100"
                    : dec.tone === "ok"
                    ? "bg-emerald-50/90 border-emerald-200 text-emerald-700 hover:bg-emerald-100"
                    : "bg-slate-50 border-slate-200 text-slate-500 hover:bg-slate-100"
                }`}
              >
                <span className="inline-flex items-center gap-1.5 truncate">
                  <span
                    className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                      dec.tone === "danger"
                        ? "bg-rose-500"
                        : dec.tone === "warn"
                        ? "bg-amber-500"
                        : dec.tone === "info"
                        ? "bg-sky-500"
                        : dec.tone === "ok"
                        ? "bg-emerald-500"
                        : "bg-slate-400"
                    }`}
                  />
                  <span className="truncate font-mono">{dec.label}</span>
                </span>
              </button>
            ))}
          </div>
        )}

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
        const lbl = d.portLabels?.[port] || (port === "out" ? "下一步" : port);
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
              className={`pointer-events-none select-none absolute ${flipX ? "right-full mr-2" : "left-full ml-2"} -translate-y-1/2 px-1.5 py-0.5 rounded bg-white/95 border border-zinc-200/90 shadow-sm text-[10px] font-medium leading-none whitespace-nowrap z-20 ${portVisibility} ${textClass}`}
            >
              {lbl}
            </span>
            <Handle
              type="source"
              id={port}
              position={flipX ? Position.Left : Position.Right}
              title={`${lbl} (${port})`}
              className={`!w-2.5 !h-2.5 ${dotClass} !border-2 !border-white ${portVisibility}`}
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
                className={`pointer-events-none select-none absolute ${flipX ? "right-full mr-2" : "left-full ml-2"} -translate-y-1/2 px-1.5 py-0.5 rounded bg-white/95 border border-zinc-200/90 shadow-sm text-[10px] font-medium leading-none whitespace-nowrap z-20 ${portVisibility} ${textClass}`}
              >
                {lbl}
              </span>
              <Handle
                type="source"
                id={port}
                position={flipX ? Position.Left : Position.Right}
                style={{ top: `${topPct}%` }}
                title={`${lbl} (${port})`}
                className={`!w-2.5 !h-2.5 ${dotClass} !border-2 !border-white ${portVisibility}`}
              />
            </React.Fragment>
          );
        })
      )}

    </div>
  );
};
