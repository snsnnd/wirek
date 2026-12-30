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

registerViewRenderer("kv", KvViewRenderer);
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
