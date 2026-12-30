import React, { useEffect, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Columns2,
  Pin,
  PinOff,
  Rows2,
  Terminal,
  Trash2,
  X,
  XCircle,
} from "lucide-react";
import { LiveRunOutput } from "../api";
import { StructuredOutputView } from "./StructuredOutputView";

export interface OutputPanelProps {
  output: LiveRunOutput | null;
  open: boolean;
  height: number;
  onToggleOpen: () => void;
  onClear: () => void;
}

function stepPinKey(st: any, idx: number): string {
  return st?.id ? String(st.id) : `idx_${idx}`;
}

export const OutputPanel: React.FC<OutputPanelProps> = ({
  output,
  open,
  height,
  onToggleOpen,
  onClear,
}) => {
  const [selectedIdx, setSelectedIdx] = useState<number>(0);
  const [pinnedKeys, setPinnedKeys] = useState<string[]>([]);
  const [gridCols, setGridCols] = useState<1 | 2>(2);

  const steps = output?.steps || [];
  const activeStep = steps[selectedIdx] || steps[0];

  // 运行完成后自动聚焦到首个失败步；全成功时优先聚焦最后一个有文本回复的 Agent / 子流程步，其次最后一步
  useEffect(() => {
    if (steps.length === 0) {
      setSelectedIdx(0);
      return;
    }
    const failIdx = steps.findIndex((st) => st.ok === false);
    if (failIdx >= 0) {
      setSelectedIdx(failIdx);
      return;
    }
    let replyIdx = -1;
    for (let i = steps.length - 1; i >= 0; i--) {
      const st = steps[i] as any;
      const act = st?.actual;
      const hasAgentText =
        typeof act?.text === "string" && act.text.trim().length > 0;
      const hasSubflowText =
        typeof act?.result?.text === "string" && act.result.text.trim().length > 0;
      if (hasAgentText || hasSubflowText) {
        replyIdx = i;
        break;
      }
    }
    setSelectedIdx(replyIdx >= 0 ? replyIdx : steps.length - 1);
  }, [output, steps.length]);

  const togglePin = (key: string) => {
    setPinnedKeys((prev) =>
      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]
    );
  };

  // Resolve pinned steps against the latest run output (preserves pins across re-runs by step id)
  const pinnedSteps = pinnedKeys
    .map((key) => {
      const idx = steps.findIndex((st, i) => stepPinKey(st, i) === key);
      return idx >= 0 ? { key, idx, step: steps[idx] } : null;
    })
    .filter(Boolean) as Array<{ key: string; idx: number; step: any }>;

  const renderStepCard = (st: any, key: string, isPinnedMode: boolean) => {
    const isOk = st.ok ?? true;
    const isPinned = pinnedKeys.includes(key);
    const val = st.meta?.body_json ?? st.actual ?? st.output ?? {};
    return (
      <div
        key={key}
        className="bg-white border border-zinc-200/80 rounded-xl overflow-hidden flex flex-col min-w-0"
      >
        <div className="px-3 py-1.5 bg-zinc-50/90 border-b border-zinc-200/70 flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 min-w-0">
            {isOk ? (
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
            ) : (
              <XCircle className="w-3.5 h-3.5 text-rose-500 shrink-0" />
            )}
            <span className="text-[11px] font-semibold text-zinc-800 truncate">
              {st.label || st.action}
            </span>
            {st.id && (
              <span className="text-[10px] font-mono text-zinc-400 shrink-0">#{st.id}</span>
            )}
            {st.branch && (
              <span className="px-1 py-0.5 rounded bg-zinc-200/70 text-[9px] font-mono text-zinc-600 shrink-0">
                {st.branch}
              </span>
            )}
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            {typeof st.duration_ms === "number" && (
              <span className="text-[10px] font-mono text-zinc-400">
                {st.duration_ms.toFixed(1)}ms
              </span>
            )}
            {isPinnedMode ? (
              <button
                type="button"
                title="取消固定"
                onClick={() => togglePin(key)}
                className="p-0.5 rounded text-zinc-400 hover:text-zinc-700 hover:bg-zinc-200/70"
              >
                <X className="w-3 h-3" />
              </button>
            ) : (
              <button
                type="button"
                title={isPinned ? "取消固定" : "固定此输出用于多路对比"}
                onClick={() => togglePin(key)}
                className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium transition-colors ${
                  isPinned
                    ? "bg-indigo-50 text-indigo-700 border border-indigo-200"
                    : "text-zinc-500 hover:text-zinc-800 hover:bg-zinc-200/60"
                }`}
              >
                {isPinned ? <PinOff className="w-2.5 h-2.5" /> : <Pin className="w-2.5 h-2.5" />}
                {isPinned ? "已固定" : "固定"}
              </button>
            )}
          </div>
        </div>
        <div className="p-2.5 overflow-auto max-h-[360px]">
          <StructuredOutputView
            value={val}
            metrics={st.metrics}
            charts={st.meta?.charts}
          views={st.views}
            attachments={st.attachments}
            meta={st.meta}
            savedFileUrls={st.saved_file_urls}
            error={st.error}
            branch={st.branch}
          />
        </div>
      </div>
    );
  };

  return (
    <div
      style={{ height: open ? `${height}px` : "32px" }}
      className="border-t border-zinc-200/80 bg-white flex flex-col shrink-0"
    >
      {/* Panel Header */}
      <div
        onClick={onToggleOpen}
        className="h-8 px-3 bg-zinc-50 border-b border-zinc-200/80 flex items-center justify-between cursor-pointer select-none shrink-0"
      >
        <div className="flex items-center gap-2 text-xs">
          <Terminal className="w-3.5 h-3.5 text-zinc-500" />
          <span className="font-semibold text-zinc-700">执行输出</span>
          {output && (
            <>
              <span className="text-zinc-300">|</span>
              <span className="font-mono text-[11px] text-zinc-600">{output.flow_id}.yaml</span>
              <span
                className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                  output.ok
                    ? "bg-emerald-50 text-emerald-700"
                    : "bg-rose-50 text-rose-700"
                }`}
              >
                {output.ok ? (
                  <CheckCircle2 className="w-3 h-3" />
                ) : (
                  <XCircle className="w-3 h-3" />
                )}
                {output.ok ? "完成" : "失败"}
              </span>
              {typeof output.duration_ms === "number" && (
                <span className="inline-flex items-center gap-0.5 text-[11px] text-zinc-400 font-mono">
                  <Clock className="w-3 h-3" />
                  {output.duration_ms.toFixed(1)}ms
                </span>
              )}
              <span className="text-[11px] text-zinc-400">{steps.length} 步</span>
            </>
          )}
          {pinnedSteps.length > 0 && (
            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200/80 text-[10px] font-medium">
              <Pin className="w-2.5 h-2.5" />
              已固定 {pinnedSteps.length}
            </span>
          )}
        </div>

        <div className="flex items-center gap-1">
          {pinnedSteps.length > 0 && open && (
            <>
              <button
                type="button"
                title={gridCols === 2 ? "切换为单列堆叠" : "切换为双列并排对比"}
                onClick={(e) => {
                  e.stopPropagation();
                  setGridCols((c) => (c === 2 ? 1 : 2));
                }}
                className="p-1 rounded hover:bg-zinc-200/70 text-zinc-500 hover:text-zinc-800"
              >
                {gridCols === 2 ? (
                  <Rows2 className="w-3.5 h-3.5" />
                ) : (
                  <Columns2 className="w-3.5 h-3.5" />
                )}
              </button>
              <button
                type="button"
                title="取消全部固定"
                onClick={(e) => {
                  e.stopPropagation();
                  setPinnedKeys([]);
                }}
                className="px-1.5 py-0.5 rounded hover:bg-zinc-200/70 text-[10px] text-zinc-500 hover:text-zinc-800"
              >
                取消固定
              </button>
            </>
          )}
          {output && open && (
            <button
              type="button"
              title="清空输出"
              onClick={(e) => {
                e.stopPropagation();
                onClear();
              }}
              className="p-1 rounded hover:bg-zinc-200/70 text-zinc-400 hover:text-zinc-700"
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          )}
          <button
            type="button"
            className="p-1 rounded hover:bg-zinc-200/70 text-zinc-500"
          >
            {open ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronUp className="w-3.5 h-3.5" />}
          </button>
        </div>
      </div>

      {/* Panel Body */}
      {open && (
        <div className="flex-1 min-h-0 flex overflow-hidden">
          {!output ? (
            <div className="flex-1 flex items-center justify-center text-xs text-zinc-400">
              点击上方「运行」按钮后，此处将实时展示每一步的执行输出（无需启用记录插件）
            </div>
          ) : (
            <>
              {/* Step list */}
              <div className="w-72 border-r border-zinc-200 overflow-y-auto divide-y divide-zinc-100 shrink-0">
                {output.error && (
                  <div className="px-3 py-2 text-xs text-rose-700 bg-rose-50">
                    {output.error}
                  </div>
                )}
                {steps.map((st, idx) => {
                  const isOk = st.ok ?? true;
                  const active = idx === selectedIdx;
                  const pKey = stepPinKey(st, idx);
                  const isPinned = pinnedKeys.includes(pKey);
                  return (
                    <div
                      key={`${st.id || idx}-${idx}`}
                      onClick={() => setSelectedIdx(idx)}
                      className={`group px-3 py-1.5 flex items-center gap-2 cursor-pointer text-xs ${
                        active ? "bg-zinc-100 text-zinc-900" : "hover:bg-zinc-50 text-zinc-700"
                      }`}
                    >
                      {isOk ? (
                        <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
                      ) : (
                        <XCircle className="w-3.5 h-3.5 text-rose-500 shrink-0" />
                      )}
                      <div className="min-w-0 flex-1">
                        <div className="truncate font-medium">
                          {st.label || st.action || `Step ${idx + 1}`}
                        </div>
                        <div className="text-[10px] font-mono text-zinc-400 truncate">
                          {st.branch ? `[${st.branch}] ` : ""}
                          {st.action}
                        </div>
                      </div>
                      {typeof st.duration_ms === "number" && (
                        <span className="text-[10px] font-mono text-zinc-400 shrink-0">
                          {st.duration_ms.toFixed(1)}ms
                        </span>
                      )}
                      <button
                        type="button"
                        title={isPinned ? "取消固定" : "固定对比此输出"}
                        onClick={(e) => {
                          e.stopPropagation();
                          togglePin(pKey);
                        }}
                        className={`p-1 rounded transition-colors shrink-0 ${
                          isPinned
                            ? "text-indigo-600 bg-indigo-50"
                            : "text-zinc-300 opacity-0 group-hover:opacity-100 hover:text-zinc-700 hover:bg-zinc-200/60"
                        }`}
                      >
                        <Pin className="w-3 h-3" />
                      </button>
                    </div>
                  );
                })}
              </div>

              {/* Right Side: Pinned Multi-Output Comparison Grid OR Single Active Step */}
              <div className="flex-1 overflow-auto p-3 bg-zinc-50/40">
                {pinnedSteps.length > 0 ? (
                  <div
                    className={`grid gap-3 ${
                      gridCols === 2 && pinnedSteps.length > 1
                        ? "grid-cols-1 xl:grid-cols-2"
                        : "grid-cols-1"
                    }`}
                  >
                    {pinnedSteps.map(({ key, step }) => renderStepCard(step, key, true))}
                  </div>
                ) : activeStep ? (
                  renderStepCard(activeStep, stepPinKey(activeStep, selectedIdx), false)
                ) : (
                  <div className="text-xs text-zinc-400">暂无步骤输出</div>
                )}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
};
