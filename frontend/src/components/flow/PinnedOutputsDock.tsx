import React from "react";
import { Node } from "@xyflow/react";
import { CheckCircle2, Columns2, Pin, Rows2, Trash2, X, XCircle } from "lucide-react";
import { FlowNodeData } from "../FlowNodeCard";
import { StructuredOutputView } from "../StructuredOutputView";

export interface PinnedOutputsDockProps {
  pinnedNodeIds: string[];
  pinnedCols: 1 | 2;
  onToggleCols: () => void;
  onClearAll: () => void;
  onClose: () => void;
  nodes: Node<FlowNodeData>[];
  nodeOutputs: Record<string, any>;
  onSelectNode: (nid: string) => void;
  onUnpinNode: (nid: string) => void;
  onCopied: (txt: string) => void;
}

export const PinnedOutputsDock: React.FC<PinnedOutputsDockProps> = ({
  pinnedNodeIds,
  pinnedCols,
  onToggleCols,
  onClearAll,
  onClose,
  nodes,
  nodeOutputs,
  onSelectNode,
  onUnpinNode,
  onCopied,
}) => (
  <div
    onClick={(e) => e.stopPropagation()}
    style={{
      width:
        pinnedCols === 2 && pinnedNodeIds.length > 1
          ? "min(820px, calc(100% - 24px))"
          : "min(430px, calc(100% - 24px))",
    }}
    className="absolute top-14 right-3 bottom-3 z-20 bg-white/95 backdrop-blur border border-zinc-200/90 rounded-2xl shadow-xl shadow-zinc-900/10 flex flex-col overflow-hidden"
  >
    <div className="px-3.5 py-2.5 bg-zinc-50/95 border-b border-zinc-200/80 flex items-center justify-between gap-2 shrink-0">
      <div className="flex items-center gap-2 min-w-0">
        <Pin className="w-3.5 h-3.5 text-indigo-600 shrink-0" />
        <span className="text-xs font-semibold text-zinc-900">固定输出看板</span>
        <span className="px-1.5 py-0.5 rounded-full bg-indigo-50 text-indigo-700 text-[10px] font-mono">
          {pinnedNodeIds.length}
        </span>
        <span className="text-[10px] text-zinc-400 truncate hidden sm:inline">
          运行流程时自动同步最新数据
        </span>
      </div>
      <div className="flex items-center gap-1 shrink-0">
        <button
          type="button"
          onClick={onToggleCols}
          title={pinnedCols === 2 ? "切换为单列堆叠" : "切换为双列并排对比"}
          className="p-1.5 rounded-md text-zinc-500 hover:text-zinc-800 hover:bg-zinc-200/60"
        >
          {pinnedCols === 2 ? (
            <Rows2 className="w-3.5 h-3.5" />
          ) : (
            <Columns2 className="w-3.5 h-3.5" />
          )}
        </button>
        <button
          type="button"
          onClick={onClearAll}
          title="清空全部固定项"
          className="p-1.5 rounded-md text-zinc-400 hover:text-rose-600 hover:bg-rose-50"
        >
          <Trash2 className="w-3.5 h-3.5" />
        </button>
        <button
          type="button"
          onClick={onClose}
          title="收起看板（保留固定列表）"
          className="p-1.5 rounded-md text-zinc-400 hover:text-zinc-700 hover:bg-zinc-200/60"
        >
          <X className="w-3.5 h-3.5" />
        </button>
      </div>
    </div>

    <div className="flex-1 overflow-y-auto p-3 bg-zinc-50/50">
      <div
        className={`grid gap-3 ${
          pinnedCols === 2 && pinnedNodeIds.length > 1
            ? "grid-cols-1 md:grid-cols-2"
            : "grid-cols-1"
        }`}
      >
        {pinnedNodeIds.map((nid) => {
          const nodeObj = nodes.find((n) => n.id === nid);
          const stepOut = nodeOutputs[nid];
          const isOk = stepOut ? (stepOut.ok ?? true) : null;
          return (
            <div
              key={nid}
              className="bg-white border border-zinc-200/80 rounded-xl shadow-xs flex flex-col overflow-hidden min-w-0"
            >
              <div className="px-3 py-2 bg-zinc-50/80 border-b border-zinc-200/70 flex items-center justify-between gap-2">
                <button
                  type="button"
                  onClick={() => onSelectNode(nid)}
                  title="点击定位并编辑该节点"
                  className="flex items-center gap-1.5 min-w-0 text-left hover:text-indigo-700"
                >
                  <span
                    className="w-2 h-2 rounded-full shrink-0"
                    style={{ backgroundColor: nodeObj?.data?.color || "#4f46e5" }}
                  />
                  <span className="text-[11px] font-semibold text-zinc-800 truncate">
                    {nodeObj?.data?.label || nodeObj?.data?.action || nid}
                  </span>
                  <span className="text-[10px] font-mono text-zinc-400 shrink-0">
                    #{nid}
                  </span>
                </button>
                <div className="flex items-center gap-1.5 shrink-0">
                  {isOk !== null && (
                    <span
                      className={`inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                        isOk
                          ? "bg-emerald-50 text-emerald-700"
                          : "bg-rose-50 text-rose-700"
                      }`}
                    >
                      {isOk ? (
                        <CheckCircle2 className="w-2.5 h-2.5" />
                      ) : (
                        <XCircle className="w-2.5 h-2.5" />
                      )}
                      {isOk ? "完成" : "失败"}
                    </span>
                  )}
                  {typeof stepOut?.duration_ms === "number" && (
                    <span className="text-[10px] font-mono text-zinc-400">
                      {stepOut.duration_ms.toFixed(1)}ms
                    </span>
                  )}
                  <button
                    type="button"
                    onClick={() => onUnpinNode(nid)}
                    title="取消固定"
                    className="p-0.5 rounded text-zinc-400 hover:text-zinc-700 hover:bg-zinc-200/70"
                  >
                    <X className="w-3 h-3" />
                  </button>
                </div>
              </div>
              <div className="p-2.5 overflow-auto max-h-[340px]">
                {!stepOut ? (
                  <div className="py-6 text-center text-[11px] text-zinc-400">
                    尚未运行，点击「运行」后自动刷新此节点输出
                  </div>
                ) : (
                  <StructuredOutputView
                    value={stepOut.meta?.body_json ?? stepOut.actual ?? stepOut.output ?? {}}
                    saveAs={nodeObj?.data?.save_as}
                    metrics={stepOut.metrics}
                    charts={stepOut.meta?.charts}
          views={stepOut.views}
                    attachments={stepOut.attachments}
                    meta={stepOut.meta}
                    savedFileUrls={stepOut.saved_file_urls}
                    error={stepOut.error}
                    branch={stepOut.branch}
                    nodeLabel={nodeObj?.data?.label || nodeObj?.data?.action}
                    compact
                    onCopied={onCopied}
                  />
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  </div>
);
