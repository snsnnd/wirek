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
}

export type ViewRenderer = React.FC<{ view: OutputViewSpec; ctx: ViewRenderContext }>;

const _viewRegistry = new Map<string, ViewRenderer>();

export function registerViewRenderer(kind: string, renderer: ViewRenderer): void {
  const k = String(kind || "").trim();
  if (!k) return;
  _viewRegistry.set(k, renderer);
}

export function getViewRenderer(kind: string): ViewRenderer | undefined {
  return _viewRegistry.get(String(kind || "").trim());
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

registerViewRenderer("kv", KvViewRenderer);
registerViewRenderer("notify_mailbox", NotifyMailboxViewRenderer);
registerViewRenderer("harness_arbitrate", HarnessArbitrateViewRenderer);
registerViewRenderer("table", TableViewRenderer);
registerViewRenderer("code", CodeViewRenderer);
registerViewRenderer("markdown", MarkdownViewRenderer);
registerViewRenderer("media", MediaViewRenderer);
registerViewRenderer("json", JsonViewRenderer);

export const OutputViewsRenderer: React.FC<{
  views: OutputViewSpec[];
  ctx?: ViewRenderContext;
}> = ({ views, ctx = {} }) => (
  <div className="space-y-2.5">
    {views.map((v, idx) => {
      const Renderer = getViewRenderer(v.kind) || JsonViewRenderer;
      const effectiveView = getViewRenderer(v.kind)
        ? v
        : { ...v, data: v.fallback !== undefined ? v.fallback : v.data };
      return (
        <div key={`${v.kind}_${idx}`} className="space-y-1">
          {v.title && (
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
