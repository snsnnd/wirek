import React from "react";

export interface PendingDecisionState {
  jobId: string;
  prompt_id: string;
  node_id: string;
  title: string;
  message: string;
  options: Array<{ value: string; label: string; description?: string }>;
  allow_input: boolean;
  input_placeholder: string;
  confirm_label: string;
  reject_label: string;
}

export interface DecisionAnchorState {
  left: number;
  top: number;
  placement: "bottom" | "top" | "dock";
}

export interface ManualDecidePopoverProps {
  pendingDecision: PendingDecisionState;
  decisionAnchor: DecisionAnchorState;
  decisionChoice: string;
  setDecisionChoice: (val: string) => void;
  decisionComment: string;
  setDecisionComment: (val: string) => void;
  decisionSubmitting: boolean;
  onSubmit: (action: "confirm" | "reject") => void;
}

export const ManualDecidePopover: React.FC<ManualDecidePopoverProps> = ({
  pendingDecision,
  decisionAnchor,
  decisionChoice,
  setDecisionChoice,
  decisionComment,
  setDecisionComment,
  decisionSubmitting,
  onSubmit,
}) => (
  <div
    style={
      decisionAnchor.placement === "dock"
        ? undefined
        : { left: `${decisionAnchor.left}px`, top: `${decisionAnchor.top}px` }
    }
    className={`${
      decisionAnchor.placement === "dock" ? "absolute bottom-4 right-4" : "absolute"
    } z-40 w-[360px] max-h-[68vh] bg-white rounded-xl shadow-2xl border border-amber-300/90 overflow-hidden flex flex-col`}
  >
    <div className="px-3.5 py-2.5 bg-amber-50/85 border-b border-amber-200/80 flex items-center justify-between gap-2">
      <div className="flex items-center gap-2 min-w-0">
        <span className="w-2 h-2 rounded-full bg-amber-500 animate-pulse shrink-0" />
        <h3 className="text-xs font-semibold text-zinc-900 truncate">
          {pendingDecision.title}
        </h3>
      </div>
      <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 shrink-0">
        等待决策
      </span>
    </div>

    <div className="p-3.5 overflow-y-auto space-y-3">
      {pendingDecision.message && (
        <div className="text-[11.5px] text-zinc-700 whitespace-pre-wrap break-words leading-relaxed bg-zinc-50 border border-zinc-200/70 rounded-lg px-2.5 py-2 max-h-32 overflow-y-auto">
          {pendingDecision.message}
        </div>
      )}

      {pendingDecision.options.length > 0 && (
        <div className="space-y-1.5">
          {pendingDecision.options.map((opt) => {
            const selected = decisionChoice === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                onClick={() => setDecisionChoice(opt.value)}
                className={`w-full text-left px-2.5 py-2 rounded-lg border transition-all ${
                  selected
                    ? "bg-indigo-50/75 border-indigo-400 ring-1 ring-indigo-300"
                    : "bg-white border-zinc-200 hover:bg-zinc-50"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11.5px] font-medium text-zinc-900">{opt.label}</span>
                  <code className="text-[9.5px] font-mono text-zinc-400">{opt.value}</code>
                </div>
                {opt.description && (
                  <div className="text-[10.5px] text-zinc-500 mt-0.5 leading-snug">
                    {opt.description}
                  </div>
                )}
              </button>
            );
          })}
        </div>
      )}

      {pendingDecision.allow_input && (
        <textarea
          rows={2}
          value={decisionComment}
          onChange={(e) => setDecisionComment(e.target.value)}
          placeholder={pendingDecision.input_placeholder}
          className="w-full px-2.5 py-1.5 text-[11.5px] border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-indigo-500 resize-none"
        />
      )}
    </div>

    <div className="px-3.5 py-2.5 bg-zinc-50 border-t border-zinc-200 flex items-center justify-between gap-2">
      <button
        type="button"
        disabled={decisionSubmitting}
        onClick={() => onSubmit("reject")}
        className="px-2.5 py-1 rounded-md bg-white border border-rose-200 text-rose-700 text-[11px] font-medium hover:bg-rose-50 disabled:opacity-50"
      >
        {pendingDecision.reject_label}
      </button>
      <button
        type="button"
        disabled={decisionSubmitting}
        onClick={() => onSubmit("confirm")}
        className="px-3 py-1 rounded-md bg-zinc-900 text-white text-[11px] font-medium hover:bg-zinc-800 disabled:opacity-50"
      >
        {decisionSubmitting ? "提交中..." : pendingDecision.confirm_label}
      </button>
    </div>
  </div>
);
