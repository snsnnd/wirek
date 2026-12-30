import React from "react";

export interface OutputViewSpec {
  schema_version?: number;
  kind: string;
  title?: string;
  data: any;
  fallback?: any;
  meta?: Record<string, any>;
}

export interface ViewRenderContext {
  onCopied?: (text: string) => void;
  /** Compact popup mode (below-node popup / detached output / pinned dock). */
  compact?: boolean;
}

export type ViewRenderer = React.FC<{ view: OutputViewSpec; ctx: ViewRenderContext }>;

interface RegisteredViewEntry {
  renderer: ViewRenderer;
  compactRenderer?: ViewRenderer;
}

const _viewRegistry = new Map<string, RegisteredViewEntry>();

export function registerViewRenderer(
  kind: string,
  renderer: ViewRenderer,
  options?: { compactRenderer?: ViewRenderer }
): void {
  const k = String(kind || "").trim();
  if (!k) return;
  _viewRegistry.set(k, { renderer, compactRenderer: options?.compactRenderer });
}

export function getViewRenderer(kind: string, compact = false): ViewRenderer | undefined {
  const entry = _viewRegistry.get(String(kind || "").trim());
  if (!entry) return undefined;
  return compact && entry.compactRenderer ? entry.compactRenderer : entry.renderer;
}

export function listRegisteredViewKinds(): string[] {
  return Array.from(_viewRegistry.keys());
}

class ViewErrorBoundary extends React.Component<
  { view: OutputViewSpec; children: React.ReactNode },
  { error: string | null }
> {
  constructor(props: { view: OutputViewSpec; children: React.ReactNode }) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(err: Error) {
    return { error: err?.message || "视图渲染失败" };
  }

  render() {
    if (this.state.error) {
      return (
        <div className="rounded-lg border border-amber-200 bg-amber-50/60 p-2.5 space-y-1.5 text-[11px]">
          <div className="font-medium text-amber-800">
            视图块 ({this.props.view.kind}) 渲染降级：{this.state.error}
          </div>
          <pre className="text-[10.5px] font-mono text-zinc-700 bg-white/90 border border-zinc-200 rounded p-2 overflow-auto max-h-48">
            {JSON.stringify(this.props.view.fallback ?? this.props.view.data, null, 2)}
          </pre>
        </div>
      );
    }
    return this.props.children;
  }
}

const KvViewRenderer: ViewRenderer = ({ view }) => {
  const items: Array<{ label: string; value: any; tone?: string }> = Array.isArray(view.data?.items)
    ? view.data.items
    : [];
  const toneColor = (tone?: string) => {
    if (tone === "emerald") return "text-emerald-700 bg-emerald-50 border-emerald-200/80";
    if (tone === "rose") return "text-rose-700 bg-rose-50 border-rose-200/80";
    if (tone === "amber") return "text-amber-700 bg-amber-50 border-amber-200/80";
    return "text-zinc-800 bg-white border-zinc-200/80";
  };
  return (
    <div className="grid grid-cols-[repeat(auto-fit,minmax(120px,1fr))] gap-1.5">
      {items.map((it, idx) => {
        const displayVal =
          typeof it.value === "object" && it.value !== null
            ? JSON.stringify(it.value)
            : String(it.value ?? "");
        const isLong = displayVal.length > 22 || displayVal.includes("\n");
        return (
          <div
            key={`${it.label}_${idx}`}
            className={`px-2.5 py-1.5 rounded-lg border ${toneColor(it.tone)} min-w-0 ${
              isLong ? "col-span-full" : ""
            }`}
          >
            <div className="text-[10px] text-zinc-400 truncate">{it.label}</div>
            <div
              className={`text-[11.5px] font-mono font-medium ${
                isLong ? "whitespace-pre-wrap break-words leading-relaxed mt-0.5" : "truncate"
              }`}
              title={displayVal}
            >
              {displayVal}
            </div>
          </div>
        );
      })}
    </div>
  );
};

const TableViewRenderer: ViewRenderer = ({ view }) => {
  const cols: string[] = Array.isArray(view.data?.columns) ? view.data.columns : [];
  const rows: Array<Record<string, any>> = Array.isArray(view.data?.rows) ? view.data.rows : [];
  const total = typeof view.data?.total === "number" ? view.data.total : rows.length;
  return (
    <div className="space-y-1">
      <div className="text-[10px] text-zinc-400">
        共 {total} 行{rows.length < total ? `（当前展示前 ${rows.length} 行）` : ""} · {cols.length} 列
      </div>
      <div className="overflow-auto max-h-72 border border-zinc-200 rounded-lg bg-white">
        <table className="w-full text-[11px] font-mono border-collapse">
          <thead className="bg-zinc-50 sticky top-0">
            <tr>
              {cols.map((c) => (
                <th key={c} className="px-2 py-1.5 text-left font-semibold text-zinc-600 border-b border-zinc-200 whitespace-nowrap">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, 200).map((r, rIdx) => (
              <tr key={rIdx} className="border-b border-zinc-100 hover:bg-zinc-50/70">
                {cols.map((c) => (
                  <td key={c} className="px-2 py-1 text-zinc-700 whitespace-nowrap max-w-[240px] truncate">
                    {typeof r?.[c] === "object" ? JSON.stringify(r[c]) : String(r?.[c] ?? "")}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

const CodeViewRenderer: ViewRenderer = ({ view }) => {
  const content = String(view.data?.content ?? "");
  return (
    <pre className="text-[11px] font-mono leading-relaxed bg-zinc-950 text-zinc-100 rounded-lg p-2.5 overflow-auto max-h-72 whitespace-pre-wrap break-all">
      {content}
    </pre>
  );
};

const MarkdownViewRenderer: ViewRenderer = ({ view }) => {
  const content = String(view.data?.content ?? "");
  return (
    <div className="text-[11.5px] text-zinc-700 leading-relaxed whitespace-pre-wrap break-words bg-white border border-zinc-200/80 rounded-lg p-2.5">
      {content}
    </div>
  );
};

const MediaViewRenderer: ViewRenderer = ({ view }) => {
  const items: Array<{ url?: string; src?: string; name?: string; mime?: string }> = Array.isArray(view.data?.items)
    ? view.data.items
    : [];
  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
      {items.map((it, idx) => {
        const src = it.url || it.src || "";
        return (
          <div key={idx} className="border border-zinc-200 rounded-lg overflow-hidden bg-white">
            {src && (
              <img
                src={src}
                alt={it.name || `media_${idx + 1}`}
                className="w-full max-h-56 object-contain bg-zinc-50"
              />
            )}
            <div className="px-2 py-1 text-[10px] font-mono text-zinc-500 truncate border-t border-zinc-100">
              {it.name || src}
            </div>
          </div>
        );
      })}
    </div>
  );
};

const JsonViewRenderer: ViewRenderer = ({ view }) => (
  <pre className="text-[11px] font-mono text-zinc-700 bg-white border border-zinc-200/80 rounded-lg p-2.5 overflow-auto max-h-72">
    {JSON.stringify(view.data, null, 2)}
  </pre>
);


const NotifyMailboxViewRenderer: ViewRenderer = ({ view }) => {
  const recipient = String(view.data?.recipient || "*");
  const messages: Array<Record<string, any>> = Array.isArray(view.data?.messages) ? view.data.messages : [];
  const count = typeof view.data?.count === "number" ? view.data.count : messages.length;
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between text-[11px] px-2.5 py-1.5 rounded-lg bg-sky-50/80 border border-sky-200/80 text-sky-800">
        <span className="font-semibold">异步收件箱 · @{recipient}</span>
        <span className="font-mono text-[10.5px]">
          {count} 条消息{view.data?.unread_only ? "（仅未读）" : ""}
        </span>
      </div>
      {messages.length === 0 ? (
        <div className="text-[11px] text-zinc-400 px-2.5 py-3 text-center border border-dashed border-zinc-200 rounded-lg bg-zinc-50/50">
          暂无匹配消息
        </div>
      ) : (
        <div className="space-y-1.5 max-h-72 overflow-auto">
          {messages.map((m, idx) => (
            <div
              key={String(m.message_id || idx)}
              className="rounded-lg border border-zinc-200/90 bg-white p-2.5 space-y-1"
            >
              <div className="flex items-center justify-between gap-2 text-[11px]">
                <span className="font-semibold text-zinc-800 truncate">
                  {String(m.subject || "(无主题)")}
                </span>
                <span className="text-[10px] font-mono text-zinc-400 shrink-0">
                  {String(m.source || "mailbox")} → {Array.isArray(m.to) ? m.to.join(",") : "*"}
                </span>
              </div>
              <div className="text-[11px] text-zinc-600 whitespace-pre-wrap break-words leading-relaxed">
                {String(m.body || "")}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

const HarnessArbitrateViewRenderer: ViewRenderer = ({ view }) => {
  const d = view.data || {};
  const isPass = d.decision === "pass";
  const conflicts: Array<{ file: string; branches: string[] }> = Array.isArray(d.conflicts) ? d.conflicts : [];
  const passedList: string[] = Array.isArray(d.passed_branches) ? d.passed_branches : [];
  const failedList: string[] = Array.isArray(d.failed_branches) ? d.failed_branches : [];
  return (
    <div className="space-y-2">
      <div
        className={`flex items-center justify-between gap-2 px-2.5 py-2 rounded-lg border text-[11.5px] ${
          isPass
            ? "bg-emerald-50/80 border-emerald-200 text-emerald-800"
            : "bg-rose-50/80 border-rose-200 text-rose-800"
        }`}
      >
        <div className="font-semibold">
          {isPass ? "仲裁通过" : "仲裁未通过"} · {String(d.strategy || "all_pass")}
        </div>
        <div className="font-mono text-[10.5px]">
          {Number(d.passed_count ?? 0)}/{Number(d.total_count ?? 0)} 通过 · {Number(d.total_tokens ?? 0)} tok
        </div>
      </div>
      {d.reason && (
        <div className="text-[11px] text-zinc-700 bg-white border border-zinc-200/80 rounded-lg px-2.5 py-1.5">
          {String(d.reason)}
        </div>
      )}
      <div className="grid grid-cols-2 gap-1.5 text-[10.5px]">
        <div className="rounded-lg border border-emerald-200/70 bg-emerald-50/40 p-2">
          <div className="text-emerald-700 font-semibold mb-1">通过分支 ({passedList.length})</div>
          <div className="font-mono text-zinc-700 break-all">
            {passedList.length > 0 ? passedList.join(", ") : "无"}
          </div>
        </div>
        <div className="rounded-lg border border-rose-200/70 bg-rose-50/40 p-2">
          <div className="text-rose-700 font-semibold mb-1">失败分支 ({failedList.length})</div>
          <div className="font-mono text-zinc-700 break-all">
            {failedList.length > 0 ? failedList.join(", ") : "无"}
          </div>
        </div>
      </div>
      {conflicts.length > 0 && (
        <div className="rounded-lg border border-amber-300 bg-amber-50/70 p-2 space-y-1">
          <div className="text-[11px] font-semibold text-amber-800">
            检测到 {conflicts.length} 个跨分支文件冲突
          </div>
          {conflicts.map((c, i) => (
            <div key={`${c.file}_${i}`} className="text-[10.5px] font-mono text-amber-900">
              • {c.file} ← [{(c.branches || []).join(", ")}]
            </div>
          ))}
        </div>
      )}
      {d.selected?.name && (
        <div className="rounded-lg border border-indigo-200/80 bg-indigo-50/40 p-2 space-y-1">
          <div className="text-[10.5px] font-semibold text-indigo-800">
            选中胜出分支：{String(d.selected.name)}
            {d.selected.score !== null && d.selected.score !== undefined ? ` (score=${d.selected.score})` : ""}
          </div>
          {d.selected.text && (
            <div className="text-[11px] text-zinc-700 whitespace-pre-wrap break-words max-h-36 overflow-auto">
              {String(d.selected.text)}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

const HarnessGoalViewRenderer: ViewRenderer = ({ view }) => {
  const raw = view.data || {};
  const g = raw.goal !== undefined ? raw.goal : raw;
  if (!g || typeof g !== "object" || !g.objective) {
    return (
      <div className="text-[11px] text-zinc-400 px-2.5 py-3 text-center border border-dashed border-zinc-200 rounded-lg bg-zinc-50/50">
        当前未设定共享目标
      </div>
    );
  }
  const criteria: string[] = Array.isArray(g.acceptance_criteria) ? g.acceptance_criteria : [];
  const constraints: string[] = Array.isArray(g.constraints) ? g.constraints : [];
  return (
    <div className="space-y-2">
      <div className="rounded-lg border border-indigo-200/90 bg-indigo-50/60 px-2.5 py-2 space-y-1">
        <div className="text-[10px] font-semibold text-indigo-700">核心目标</div>
        <div className="text-[11.5px] font-medium text-zinc-900 leading-relaxed">
          {String(g.objective)}
        </div>
      </div>
      {criteria.length > 0 && (
        <div className="rounded-lg border border-emerald-200/80 bg-white p-2 space-y-1">
          <div className="text-[10px] font-semibold text-emerald-700">验收标准 ({criteria.length})</div>
          <ul className="space-y-1">
            {criteria.map((c, idx) => (
              <li key={idx} className="text-[11px] text-zinc-700 flex items-start gap-1.5 leading-snug">
                <span className="mt-1 w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0" />
                <span>{String(c)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {constraints.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {constraints.map((c, idx) => (
            <span
              key={idx}
              className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-amber-50 border border-amber-200/90 text-amber-800"
            >
              约束：{String(c)}
            </span>
          ))}
        </div>
      )}
    </div>
  );
};

const HarnessTodoViewRenderer: ViewRenderer = ({ view }) => {
  const d = view.data || {};
  const items: Array<Record<string, any>> = Array.isArray(d.items) ? d.items : [];
  const summary = (d.summary && typeof d.summary === "object" ? d.summary : {}) as Record<string, number>;
  const unlockedIds: string[] = Array.isArray(d.unlocked_ids) ? d.unlocked_ids : [];
  const claimed = d.claimed && typeof d.claimed === "object" ? d.claimed : null;

  const statusMeta = (st: string) => {
    if (st === "done") return { label: "已完成", cls: "bg-emerald-50 border-emerald-200 text-emerald-700", dot: "bg-emerald-500" };
    if (st === "in_progress") return { label: "进行中", cls: "bg-indigo-50 border-indigo-200 text-indigo-700", dot: "bg-indigo-500" };
    if (st === "blocked") return { label: "阻塞", cls: "bg-amber-50 border-amber-200 text-amber-800", dot: "bg-amber-500" };
    return { label: "待办", cls: "bg-zinc-100 border-zinc-200 text-zinc-600", dot: "bg-zinc-400" };
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2 flex-wrap px-2.5 py-1.5 rounded-lg bg-slate-50 border border-slate-200/90 text-[10.5px]">
        <span className="font-semibold text-zinc-700">任务板 · 共 {items.length} 项</span>
        <div className="flex items-center gap-1.5 font-mono text-[10px]">
          <span className="text-zinc-500">待办 {summary.pending ?? 0}</span>
          <span className="text-indigo-600">进行 {summary.in_progress ?? 0}</span>
          <span className="text-emerald-600">完成 {summary.done ?? 0}</span>
          <span className="text-amber-700">阻塞 {summary.blocked ?? 0}</span>
        </div>
      </div>

      {unlockedIds.length > 0 && (
        <div className="px-2.5 py-1 rounded-md bg-emerald-50 border border-emerald-200 text-[10.5px] text-emerald-800">
          已自动解锁：<span className="font-mono font-semibold">{unlockedIds.join(", ")}</span>
        </div>
      )}
      {claimed && claimed.id && (
        <div className="px-2.5 py-1 rounded-md bg-indigo-50 border border-indigo-200 text-[10.5px] text-indigo-800">
          已认领：<span className="font-mono font-semibold">{String(claimed.id)}</span>
          {claimed.owner ? ` → @${String(claimed.owner)}` : ""}
        </div>
      )}

      {items.length === 0 ? (
        <div className="text-[11px] text-zinc-400 px-2.5 py-3 text-center border border-dashed border-zinc-200 rounded-lg bg-zinc-50/50">
          暂无任务项
        </div>
      ) : (
        <div className="space-y-1.5 max-h-72 overflow-auto">
          {items.map((it, idx) => {
            const sm = statusMeta(String(it.status || "pending"));
            const deps: string[] = Array.isArray(it.depends_on) ? it.depends_on : [];
            const isHighlighted = unlockedIds.includes(String(it.id)) || claimed?.id === it.id;
            return (
              <div
                key={String(it.id || idx)}
                className={`rounded-lg border px-2.5 py-1.5 space-y-1 bg-white ${
                  isHighlighted ? "border-indigo-300 ring-1 ring-indigo-100" : "border-zinc-200/80"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${sm.dot}`} />
                    <span className="text-[11px] font-medium text-zinc-800 truncate">
                      {String(it.title || it.id || `task_${idx + 1}`)}
                    </span>
                  </div>
                  <div className="flex items-center gap-1 shrink-0">
                    {it.owner && (
                      <span className="text-[9.5px] font-mono text-zinc-500 bg-zinc-100 px-1.5 py-0.5 rounded">
                        @{String(it.owner)}
                      </span>
                    )}
                    <span className={`text-[9.5px] px-1.5 py-0.5 rounded border font-medium ${sm.cls}`}>
                      {sm.label}
                    </span>
                  </div>
                </div>
                {(deps.length > 0 || it.note) && (
                  <div className="flex items-center gap-2 flex-wrap text-[10px] text-zinc-500">
                    {deps.length > 0 && (
                      <span className="font-mono text-amber-700">依赖: {deps.join(", ")}</span>
                    )}
                    {it.note && (
                      <span className="truncate max-w-full" title={String(it.note)}>
                        备注: {String(it.note)}
                      </span>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};

// --- Compact Popup Renderers（固定输出浮窗 / 独立输出窗 / 看板精简核心视图） ---

const NotifyMailboxCompactRenderer: ViewRenderer = ({ view }) => {
  const messages: Array<Record<string, any>> = Array.isArray(view.data?.messages) ? view.data.messages : [];
  if (messages.length === 0) {
    return <div className="text-[10.5px] text-zinc-400 italic">暂无新消息</div>;
  }
  return (
    <div className="space-y-1.5">
      {messages.slice(0, 3).map((m, idx) => (
        <div key={String(m.message_id || idx)} className="bg-white border border-zinc-200/80 rounded-lg px-2.5 py-1.5 space-y-0.5">
          <div className="text-[11px] font-semibold text-zinc-800 truncate">
            {String(m.subject || "(无主题)")}
          </div>
          {m.body && (
            <div className="text-[10.5px] text-zinc-600 whitespace-pre-wrap break-words leading-snug line-clamp-4">
              {String(m.body)}
            </div>
          )}
        </div>
      ))}
      {messages.length > 3 && (
        <div className="text-[10px] text-zinc-400 text-right">还有 {messages.length - 3} 条…</div>
      )}
    </div>
  );
};

const HarnessArbitrateCompactRenderer: ViewRenderer = ({ view }) => {
  const d = view.data || {};
  const isPass = d.decision === "pass";
  const conflicts: Array<{ file: string; branches: string[] }> = Array.isArray(d.conflicts) ? d.conflicts : [];
  return (
    <div className="bg-white border border-zinc-200/80 rounded-lg px-2.5 py-1.5 space-y-1 text-[11px]">
      <div className="flex items-center justify-between gap-2">
        <span className={`inline-flex items-center gap-1 font-semibold ${isPass ? "text-emerald-700" : "text-rose-700"}`}>
          <span className={`w-1.5 h-1.5 rounded-full ${isPass ? "bg-emerald-500" : "bg-rose-500"}`} />
          {isPass ? "通过" : "未通过"}
        </span>
        <span className="font-mono text-[10px] text-zinc-500">
          {Number(d.passed_count ?? 0)}/{Number(d.total_count ?? 0)} · {String(d.strategy || "all_pass")}
        </span>
      </div>
      {conflicts.length > 0 && (
        <div className="space-y-0.5 pt-0.5 border-t border-zinc-100">
          {conflicts.slice(0, 3).map((c, i) => (
            <div key={`${c.file}_${i}`} className="text-[10px] font-mono text-amber-800 truncate" title={c.file}>
              冲突: {c.file}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

const HarnessGoalCompactRenderer: ViewRenderer = ({ view }) => {
  const raw = view.data || {};
  const g = raw.goal !== undefined ? raw.goal : raw;
  if (!g || typeof g !== "object" || !g.objective) {
    return <div className="text-[10.5px] text-zinc-400 italic">（未设定目标）</div>;
  }
  const criteria: string[] = Array.isArray(g.acceptance_criteria) ? g.acceptance_criteria : [];
  return (
    <div className="bg-white border border-zinc-200/80 rounded-lg px-2.5 py-2 space-y-1">
      <div className="text-[11px] font-medium text-zinc-900 leading-snug">
        {String(g.objective)}
      </div>
      {criteria.length > 0 && (
        <ul className="space-y-0.5 pt-0.5">
          {criteria.slice(0, 3).map((c, idx) => (
            <li key={idx} className="text-[10px] text-zinc-600 flex items-start gap-1.5 leading-snug">
              <span className="mt-1.5 w-1 h-1 rounded-full bg-emerald-500 shrink-0" />
              <span>{String(c)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};

const HarnessTodoCompactRenderer: ViewRenderer = ({ view }) => {
  const d = view.data || {};
  const items: Array<Record<string, any>> = Array.isArray(d.items) ? d.items : [];
  const dotOf = (st: string) =>
    st === "done"
      ? "bg-emerald-500"
      : st === "in_progress"
        ? "bg-indigo-500"
        : st === "blocked"
          ? "bg-amber-500"
          : "bg-zinc-400";
  if (items.length === 0) {
    return <div className="text-[10.5px] text-zinc-400 italic">（暂无任务）</div>;
  }
  return (
    <div className="bg-white border border-zinc-200/80 rounded-lg px-2.5 py-1.5 space-y-1">
      {items.map((it, idx) => {
        const st = String(it.status || "pending");
        return (
          <div key={String(it.id || idx)} className="flex items-center gap-1.5 text-[10.5px] min-w-0">
            <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${dotOf(st)}`} />
            <span
              className={`truncate ${st === "done" ? "text-zinc-400 line-through" : "text-zinc-800"}`}
              title={String(it.title || it.id || "")}
            >
              {String(it.title || it.id || `task_${idx + 1}`)}
            </span>
          </div>
        );
      })}
    </div>
  );
};

registerViewRenderer("kv", KvViewRenderer);
registerViewRenderer("notify_mailbox", NotifyMailboxViewRenderer, {
  compactRenderer: NotifyMailboxCompactRenderer,
});
registerViewRenderer("harness_arbitrate", HarnessArbitrateViewRenderer, {
  compactRenderer: HarnessArbitrateCompactRenderer,
});
registerViewRenderer("harness_goal", HarnessGoalViewRenderer, {
  compactRenderer: HarnessGoalCompactRenderer,
});
registerViewRenderer("harness_todo", HarnessTodoViewRenderer, {
  compactRenderer: HarnessTodoCompactRenderer,
});
registerViewRenderer("table", TableViewRenderer);
registerViewRenderer("code", CodeViewRenderer);
registerViewRenderer("markdown", MarkdownViewRenderer);
registerViewRenderer("media", MediaViewRenderer);
registerViewRenderer("json", JsonViewRenderer);

export const OutputViewsRenderer: React.FC<{
  views: OutputViewSpec[];
  ctx?: ViewRenderContext;
}> = ({ views, ctx = {} }) => {
  const isCompact = Boolean(ctx.compact);
  return (
    <div className={isCompact ? "space-y-1.5" : "space-y-2.5"}>
      {views.map((v, idx) => {
        const resolved = getViewRenderer(v.kind, isCompact);
        const Renderer = resolved || JsonViewRenderer;
        const effectiveView = resolved
          ? v
          : { ...v, data: v.fallback !== undefined ? v.fallback : v.data };
        return (
          <div key={`${v.kind}_${idx}`} className={isCompact ? "" : "space-y-1"}>
            {!isCompact && v.title && (
              <div className="flex items-center justify-between gap-2">
                <span className="text-[10.5px] font-semibold text-zinc-600">{v.title}</span>
                <span className="text-[9.5px] font-mono px-1.5 py-0.5 rounded bg-zinc-100 text-zinc-400">
                  {v.kind}
                </span>
              </div>
            )}
            <ViewErrorBoundary view={v}>
              <Renderer view={effectiveView} ctx={ctx} />
            </ViewErrorBoundary>
          </div>
        );
      })}
    </div>
  );
};
