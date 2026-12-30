import React from "react";
import { Node } from "@xyflow/react";
import { Pin, PinOff, Terminal, X } from "lucide-react";
import { FlowNodeData } from "../FlowNodeCard";
import { LiveWorkingBanner } from "../AgentOutputPanel";
import { StructuredOutputView } from "../StructuredOutputView";

export interface DetachedOutputWindowProps {
  outNode: Node<FlowNodeData>;
  outStep: any;
  windowRef: React.RefObject<HTMLDivElement>;
  pos: { x: number; y: number } | null;
  onStartDrag: (e: React.MouseEvent) => void;
  isBelowPinned: boolean;
  onToggleBelowPin: () => void;
  onOpenProperties: () => void;
  onClose: () => void;
  tokenPinned: boolean;
  onTogglePinToken: () => void;
  onSendFollowUp: (txt: string) => void;
  onResetSession: () => void;
  onCopied: (txt: string) => void;
}

export const DetachedOutputWindow: React.FC<DetachedOutputWindowProps> = ({
  outNode,
  outStep,
  windowRef,
  pos,
  onStartDrag,
  isBelowPinned,
  onToggleBelowPin,
  onOpenProperties,
  onClose,
  tokenPinned,
  onTogglePinToken,
  onSendFollowUp,
  onResetSession,
  onCopied,
}) => (
  <div
    ref={windowRef}
    data-detached-output="true"
    onClick={(e) => e.stopPropagation()}
    style={{
      width: "min(440px, calc(100% - 364px))",
      minWidth: "260px",
      maxHeight: "calc(100% - 76px)",
      ...(pos
        ? { left: `${pos.x}px`, top: `${pos.y}px` }
        : { right: "16px", top: "56px" }),
    }}
    className="absolute z-30 bg-white/98 backdrop-blur-md border border-zinc-200/90 rounded-2xl shadow-2xl flex flex-col overflow-hidden"
  >
    <div
      onMouseDown={onStartDrag}
      title="按住标题栏拖动窗口（可上下左右移动）"
      className="px-3.5 py-2.5 bg-zinc-50/90 border-b border-zinc-200/80 flex items-center justify-between gap-2 shrink-0 cursor-move select-none"
    >
      <div className="flex items-center gap-2 min-w-0">
        <Terminal className="w-3.5 h-3.5 text-violet-600 shrink-0" />
        <div className="min-w-0">
          <div className="text-xs font-semibold text-zinc-900 truncate">
            {outNode.data.label || outNode.data.action} · 节点输出
          </div>
          <div className="text-[10px] font-mono text-zinc-400 truncate">
            {outNode.data.action} · #{outNode.id}
          </div>
        </div>
      </div>
      <div className="flex items-center gap-1 shrink-0">
        {outStep && (
          <span
            className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-semibold whitespace-nowrap ${
              (outStep.ok ?? true) ? "bg-emerald-50 text-emerald-700" : "bg-rose-50 text-rose-700"
            }`}
          >
            {(outStep.ok ?? true) ? "完成" : "失败"}
            {typeof outStep.duration_ms === "number" ? ` · ${outStep.duration_ms.toFixed(1)}ms` : ""}
          </span>
        )}
        <button
          type="button"
          title={
            isBelowPinned
              ? "取消节点下方固定"
              : "固定到节点下方实时查看"
          }
          onClick={onToggleBelowPin}
          className={`inline-flex items-center gap-0.5 px-1.5 py-1 rounded-md text-[10.5px] whitespace-nowrap transition-colors ${
            isBelowPinned
              ? "text-emerald-700 bg-emerald-50 hover:bg-emerald-100"
              : "text-zinc-500 hover:text-zinc-900 hover:bg-zinc-200/60"
          }`}
        >
          {isBelowPinned ? <PinOff className="w-3 h-3" /> : <Pin className="w-3 h-3" />}
          {isBelowPinned ? "取消固定" : "固定节点"}
        </button>
        <button
          type="button"
          title="打开该节点属性栏"
          onClick={onOpenProperties}
          className="px-1.5 py-1 rounded-md text-[10.5px] text-zinc-500 hover:text-zinc-900 hover:bg-zinc-200/60 whitespace-nowrap"
        >
          属性
        </button>
        <button
          type="button"
          title="关闭独立输出窗"
          onClick={onClose}
          className="p-1 rounded-md text-zinc-400 hover:text-zinc-700 hover:bg-zinc-200/60"
        >
          <X className="w-3.5 h-3.5" />
        </button>
      </div>
    </div>
    <div className="flex-1 overflow-auto p-3 bg-zinc-50/50">
      {!outStep && outNode.data.status === "running" ? (
        <div className="py-4">
          <LiveWorkingBanner label="正在执行当前节点，结果将实时更新..." />
        </div>
      ) : !outStep ? (
        <div className="h-44 flex flex-col items-center justify-center text-center text-[11px] text-zinc-400 gap-2">
          <Terminal className="w-5 h-5 text-zinc-300" />
          <div>尚未运行此节点</div>
        </div>
      ) : (
        <StructuredOutputView
          value={outStep.meta?.body_json ?? outStep.actual ?? outStep.output ?? {}}
          saveAs={outNode.data.save_as}
          metrics={outStep.metrics}
          charts={outStep.meta?.charts}
          views={outStep.views}
          attachments={outStep.attachments}
          meta={outStep.meta}
          savedFileUrls={outStep.saved_file_urls}
          error={outStep.error}
          branch={outStep.branch}
          tokenPinned={tokenPinned}
          onTogglePinToken={onTogglePinToken}
          isRunning={outNode.data.status === "running"}
          nodeLabel={outNode.data.label || outNode.data.action}
          templatePrompt={String(outNode.data.params?.prompt || "")}
          compact
          onSendFollowUp={onSendFollowUp}
          onResetSession={onResetSession}
          onCopied={onCopied}
        />
      )}
    </div>
  </div>
);
